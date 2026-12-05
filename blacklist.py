#!/usr/bin/env python3
"""Detective Token — dev blacklist + creator-token expansion (step 15).

Firli's direction (2026-12-05): the database must grow with tokens
that died / rugged, and the dev wallets behind them must be tracked
in a blacklist. This module makes the blacklist a first-class,
rebuildable artifact and then expands it: for every blacklisted
wallet it enumerates the OTHER tokens that wallet created, so the
pre-buy warning (step 14's search layer) can fire on a live token
whose only crime so far is its creator.

Two halves:

  BUILD (pure SQL, no API calls) — the `blacklist` table is rebuilt
  from case_creators + cases + families on every run: one row per
  creator wallet tied to at least one case, with its role(s)
  (token_creator / pool_creator / both), the case ids, the family
  labels, the death count and the first/last death dates. The same
  data is exported to blacklist.json in the repo root for the
  dashboard / search layer to consume. Rebuilds are deterministic:
  same source tables in, same rows out. Facts are never hand-edited
  here; if a row is wrong, the fix belongs in the source tables.

  EXPAND (Helius, via the custom.helius connector — the transport
  devtrack.py already uses) — for each blacklisted wallet, its own
  parsed history is scanned with the CREATE / TOKEN_MINT type
  filters for transactions it paid for. Candidate mints are pulled
  from tokenTransfers and from creation-shaped instructions
  (pump.fun create: accounts[0]; token-program initializeMint /
  initializeMint2: accounts[0]). A candidate is only stored after
  devtrack's own mint-side resolver (helius_creation_for) proves
  the wallet really created that mint — enumeration proposes,
  confirmation decides. Confirmed tokens land in `creator_tokens`
  with their creation time, whether the mint is already in our
  archive, and whether it is itself a case. The live, non-case
  tokens of blacklisted devs are the warning layer's ammunition.

Naming honesty (project rule): a blacklisted wallet is a wallet
tied to a *case* — a pool whose death (or death + revival) our
detector proved from volume history. Nothing here calls a wallet
or a token a "rug"; that word needs evidence we do not collect.

Usage:
  python3 blacklist.py once

Standard library only.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller    # noqa: E402  (open_db, commit_retry, utcnow_iso)
import devtrack  # noqa: E402  (HeliusClient, creation machinery)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
BLACKLIST_JSON_PATH = os.path.join(REPO_DIR, "blacklist.json")

# ---------------------------------------------------------------------------
# Expansion bounds — per wallet, per run. Enumeration pages are
# parsed-history pages of 100 txs; confirmations are mint-side
# resolver calls (devtrack caps those itself). Gentle pacing comes
# from devtrack.HeliusClient.
# ---------------------------------------------------------------------------

ENUM_TYPES = ("CREATE", "TOKEN_MINT")
ENUM_PAGE_CAP = 5        # result pages per type filter per wallet
ENUM_REQUEST_CAP = 12    # total requests per type filter, incl.
                         # 404-continuation hops
CONFIRM_CAP = 40         # candidate confirmations per wallet per run

# Accounts that appear in creation instructions but are never the
# mint: programs, sysvars, and the pump.fun program's own accounts
# are filtered by the instruction-shape rules below; this set is the
# extra safety net for tokenTransfers / account harvesting.
NON_MINT_ACCOUNTS = {
    "11111111111111111111111111111111",                    # system
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",         # token
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",         # token-2022
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",        # ATA
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",          # pump.fun
    "SysvarRent111111111111111111111111111111111",
    "SysvarC1ock11111111111111111111111111111111",
    "ComputeBudget111111111111111111111111111111",
    # Quote staples: no blacklisted wallet created these, and busy
    # wallets propose them constantly via tokenTransfers — excluding
    # them only saves doomed confirmation calls.
    "So11111111111111111111111111111111111111112",    # wrapped SOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {ch: i for i, ch in enumerate(_B58_ALPHABET)}


def b58decode(text):
    """Minimal base58 decoder (instruction-data discriminators)."""
    if not text:
        return b""
    num = 0
    for ch in text:
        if ch not in _B58_INDEX:
            return b""
        num = num * 58 + _B58_INDEX[ch]
    body = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\x00" * pad + body


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_from_unix(ts):
    if not ts:
        return None
    try:
        return fmt_ts(datetime.fromtimestamp(int(ts), tz=timezone.utc))
    except (ValueError, OverflowError, OSError):
        return None

# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

BLACKLIST_SCHEMA = """
CREATE TABLE IF NOT EXISTS blacklist (
    wallet         TEXT PRIMARY KEY,
    roles          TEXT NOT NULL,
    case_ids       TEXT NOT NULL,
    family_labels  TEXT NOT NULL,
    case_count     INTEGER NOT NULL,
    death_count    INTEGER NOT NULL,
    first_death_at TEXT,
    last_death_at  TEXT,
    built_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS creator_tokens (
    creator_wallet TEXT NOT NULL,
    token_mint     TEXT NOT NULL,
    created_at     TEXT,
    creation_tx    TEXT,
    in_archive     INTEGER NOT NULL DEFAULT 0,
    is_case        INTEGER NOT NULL DEFAULT 0,
    enumerated_at  TEXT NOT NULL,
    PRIMARY KEY (creator_wallet, token_mint)
);
CREATE TABLE IF NOT EXISTS blacklist_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
"""

# ---------------------------------------------------------------------------
# Build — blacklist table + JSON export, from source tables only
# ---------------------------------------------------------------------------

def load_case_families(conn):
    """case_id -> sorted list of family labels it belongs to."""
    out = {}
    for family_id, members in conn.execute(
            "SELECT family_id, member_case_ids FROM families"):
        try:
            case_ids = json.loads(members)
        except ValueError:
            continue
        for case_id in case_ids:
            out.setdefault(int(case_id), []).append(family_id)
    return {k: sorted(v) for k, v in out.items()}


def build_blacklist(conn, built_at):
    """Rebuild the blacklist table from case_creators + cases +
    families. Returns the row dicts (also what the JSON export
    carries). Deterministic: rows are a pure function of the
    source tables."""
    case_families = load_case_families(conn)
    cases = {}
    for row in conn.execute(
            "SELECT id, kind, dead_from, dead_to FROM cases"):
        cases[row[0]] = {"kind": row[1], "dead_from": row[2],
                         "dead_to": row[3]}
    wallets = {}
    for case_id, tok_w, pool_w in conn.execute(
            "SELECT case_id, token_creator, pool_creator"
            " FROM case_creators"):
        for wallet, role in ((tok_w, "token_creator"),
                             (pool_w, "pool_creator")):
            if not wallet:
                continue
            entry = wallets.setdefault(wallet, {
                "roles": set(), "case_ids": set(), "families": set()})
            entry["roles"].add(role)
            entry["case_ids"].add(int(case_id))
            entry["families"].update(case_families.get(int(case_id), []))
    rows = []
    for wallet in sorted(wallets):
        entry = wallets[wallet]
        case_ids = sorted(entry["case_ids"])
        death_dates_from, death_dates_to = [], []
        death_count = 0
        for case_id in case_ids:
            case = cases.get(case_id)
            if not case:
                continue
            if case["kind"] == "death":
                death_count += 1
            if case["dead_from"]:
                death_dates_from.append(case["dead_from"])
            if case["dead_to"]:
                death_dates_to.append(case["dead_to"])
            elif case["dead_from"]:
                death_dates_to.append(case["dead_from"])
        rows.append({
            "wallet": wallet,
            "roles": sorted(entry["roles"]),
            "case_ids": case_ids,
            "family_labels": sorted(entry["families"]),
            "case_count": len(case_ids),
            "death_count": death_count,
            "first_death_at": min(death_dates_from) if death_dates_from
                              else None,
            "last_death_at": max(death_dates_to) if death_dates_to
                             else None,
        })
    conn.execute("DELETE FROM blacklist")
    for row in rows:
        conn.execute(
            "INSERT INTO blacklist (wallet, roles, case_ids,"
            " family_labels, case_count, death_count, first_death_at,"
            " last_death_at, built_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (row["wallet"], json.dumps(row["roles"]),
             json.dumps(row["case_ids"]),
             json.dumps(row["family_labels"]), row["case_count"],
             row["death_count"], row["first_death_at"],
             row["last_death_at"], built_at))
    poller.commit_retry(conn)
    return rows


def archive_sets(conn):
    """(archive mints, case mints) for creator_tokens flagging.
    Archive mints = every base token the poller archived; case
    mints = the token_mint of every case with resolved creators,
    plus the base token of any case pool that sits in the archive."""
    archive_mints = {r[0] for r in conn.execute(
        "SELECT DISTINCT base_token FROM pools"
        " WHERE base_token IS NOT NULL")}
    case_mints = {r[0] for r in conn.execute(
        "SELECT DISTINCT token_mint FROM case_creators"
        " WHERE token_mint IS NOT NULL")}
    for (pool_addr,) in conn.execute("SELECT pool_address FROM cases"):
        row = conn.execute(
            "SELECT base_token FROM pools WHERE address = ?",
            (pool_addr,)).fetchone()
        if row and row[0]:
            case_mints.add(row[0])
    return archive_mints, case_mints


def load_creator_tokens(conn):
    out = {}
    for row in conn.execute(
            "SELECT creator_wallet, token_mint, created_at,"
            " creation_tx, in_archive, is_case FROM creator_tokens"
            " ORDER BY creator_wallet, token_mint"):
        out.setdefault(row[0], []).append({
            "token_mint": row[1], "created_at": row[2],
            "creation_tx": row[3], "in_archive": bool(row[4]),
            "is_case": bool(row[5])})
    return out


def export_json(conn, rows, generated_at):
    """blacklist.json in the repo root: the blacklist rows exactly
    as built, plus each wallet's enumerated creator_tokens — the
    file the dashboard / search layer consumes in a later step."""
    tokens = load_creator_tokens(conn)
    payload = {
        "generated_at": generated_at,
        "source": "blacklist.py (cases + case_creators + families"
                  " + creator_tokens in data/graveyard.db)",
        "wallet_count": len(rows),
        "blacklist": rows,
        "creator_tokens": {
            wallet: tokens.get(wallet, []) for wallet in
            (r["wallet"] for r in rows)},
    }
    tmp_path = BLACKLIST_JSON_PATH + ".tmp"
    with open(tmp_path, "w") as fh:
        json.dump(payload, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp_path, BLACKLIST_JSON_PATH)
    return BLACKLIST_JSON_PATH

# ---------------------------------------------------------------------------
# Expand — enumerate + confirm other tokens of blacklisted wallets
# ---------------------------------------------------------------------------

def candidate_mints_from_tx(tx, wallet):
    """Candidate created mints in one parsed tx the wallet paid
    for. Sources: tokenTransfers (mint field), pump.fun create
    instructions (accounts[0] is the mint), and token-program
    initializeMint / initializeMint2 instructions (accounts[0]).
    Candidates are proposals only — confirmation decides."""
    found = set()
    for transfer in tx.get("tokenTransfers") or []:
        mint = transfer.get("mint")
        if mint:
            found.add(mint)
    for ix in devtrack.helius_instructions(tx):
        accounts = ix.get("accounts") or []
        if not accounts:
            continue
        program = ix.get("programId")
        if program == devtrack.PUMPFUN_PROGRAM_ID:
            found.add(accounts[0])
        elif program in (devtrack.TOKEN_PROGRAM_ID,
                         devtrack.TOKEN2022_PROGRAM_ID):
            raw = b58decode(ix.get("data") or "")
            if raw and raw[0] in (0, 20):   # InitializeMint / 2
                found.add(accounts[0])
    return {m for m in found
            if m and m != wallet and m not in NON_MINT_ACCOUNTS}


def _helper_history_page(helper_path, address, params):
    """One parsed-history page by invoking the connector helper
    directly (the same subprocess protocol devtrack's connector
    transport uses). Returns (status, payload): status is the HTTP
    status int or None on transport failure; payload is the decoded
    JSON body (a list of parsed txs, or the error dict). Raises
    devtrack.HeliusError on auth failure or transport failure.

    This exists because the type-filtered endpoint answers a
    no-match search window with HTTP 404 whose BODY carries the
    continuation signature — a payload devtrack's client raises on
    instead of returning (its dict-continuation path only sees
    HTTP-200 bodies). Enumeration must follow those continuations,
    so it drives the helper itself."""
    argv = [sys.executable, helper_path, "history", address]
    for key, flag in devtrack.HeliusClient._PARAM_FLAGS:
        if params.get(key) is not None:
            argv += [flag, str(params[key])]
    time.sleep(devtrack.HELIUS_SLEEP_S)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=120)
    except (subprocess.SubprocessError, OSError) as e:
        raise devtrack.HeliusError(
            f"transport error: {type(e).__name__}")
    status = None
    for line in proc.stderr.splitlines():
        if line.startswith("http_status:"):
            try:
                status = int(line.split(":", 1)[1])
            except ValueError:
                status = None
    if status in (401, 403) or proc.returncode == 3:
        raise devtrack.HeliusAuthError(f"HTTP {status or 401}")
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        if status is None:
            raise devtrack.HeliusError("transport error: HelperError")
        payload = None
    return status, payload


def wallet_history_pages(client, wallet, tx_type):
    """Yield result pages of the wallet's parsed history under one
    type filter, newest first, following BOTH the normal signature
    cursor and the 404 continuation signatures, bounded by
    ENUM_PAGE_CAP result pages and ENUM_REQUEST_CAP total
    requests. A 404 without a continuation signature simply ends
    the scan (no matches in range)."""
    helper = client._helper_path
    cursor = None
    requests = 0
    pages = 0
    while requests < ENUM_REQUEST_CAP and pages < ENUM_PAGE_CAP:
        params = {"type": tx_type, "limit": devtrack.HELIUS_PAGE_LIMIT}
        if cursor:
            params["before-signature"] = cursor
            params["before"] = cursor
        requests += 1
        if client.via_connector:
            status, payload = _helper_history_page(helper, wallet,
                                                   params)
        else:
            # Dormant direct transport: devtrack's own pager (its
            # continuation handling covers the HTTP-200 shape).
            for page in devtrack._helius_pages(client, wallet,
                                               params):
                yield page
                pages += 1
            return
        if status == 404 or isinstance(payload, dict):
            cont = devtrack._continuation_signature(payload) \
                if payload is not None else None
            if cont and cont != cursor:
                cursor = cont
                continue
            return
        if status is not None and status != 200:
            raise devtrack.HeliusError(f"HTTP {status}")
        if not payload:
            return
        yield payload
        pages += 1
        last_sig = payload[-1].get("signature")
        if len(payload) < devtrack.HELIUS_PAGE_LIMIT or not last_sig \
                or last_sig == cursor:
            return
        cursor = last_sig


def enumerate_candidates(client, wallet):
    """Scan the wallet's own parsed history (CREATE, then
    TOKEN_MINT) for creation-shaped transactions it paid for.
    Returns (candidate mint set, pages fetched, partial) — a hard
    API failure mid-scan keeps the candidates gathered so far and
    reports partial=True instead of discarding the wallet."""
    candidates = set()
    pages = 0
    partial = False
    for tx_type in ENUM_TYPES:
        try:
            for page in wallet_history_pages(client, wallet, tx_type):
                pages += 1
                for tx in page:
                    if tx.get("feePayer") != wallet:
                        continue
                    candidates |= candidate_mints_from_tx(tx, wallet)
        except devtrack.HeliusAuthError:
            raise
        except devtrack.HeliusError as e:
            print(f"  expand: wallet {wallet} {tx_type} scan cut "
                  f"short ({e}); keeping partial results")
            partial = True
    return candidates, pages, partial


def expand_creators(conn, client, wallets, enumerated_at):
    """Enumerate + confirm other tokens for each blacklisted
    wallet. Returns a stats dict. One wallet's failure never kills
    the run (except an auth failure, which disables Helius for
    everyone — that stops the expansion cleanly)."""
    archive_mints, case_mints = archive_sets(conn)
    already = {(r[0], r[1]) for r in conn.execute(
        "SELECT creator_wallet, token_mint FROM creator_tokens")}
    stats = {"wallets": 0, "wallets_errored": 0, "wallets_partial": 0,
             "candidates": 0, "confirmed_new": 0, "confirmed_total": 0,
             "alive_tokens": 0, "stopped": ""}
    for wallet in wallets:
        if client.disabled:
            stats["stopped"] = "helius auth failure; expansion stopped"
            break
        stats["wallets"] += 1
        try:
            candidates, _pages, partial = enumerate_candidates(
                client, wallet)
        except devtrack.HeliusAuthError:
            stats["stopped"] = "helius auth failure; expansion stopped"
            break
        if partial:
            stats["wallets_partial"] = \
                stats.get("wallets_partial", 0) + 1
        # A mint has exactly one creator: skip anything already
        # confirmed under ANY wallet, not just this one.
        confirmed_mints = {m for (_w, m) in already}
        fresh = sorted(c for c in candidates
                       if (wallet, c) not in already
                       and c not in confirmed_mints)
        stats["candidates"] += len(fresh)
        confirmed_here = 0
        for mint in fresh:
            if confirmed_here >= CONFIRM_CAP:
                print(f"  expand: wallet {wallet} hit the "
                      f"{CONFIRM_CAP}-confirmation cap; "
                      f"{len(fresh) - CONFIRM_CAP} candidates deferred")
                break
            try:
                tx, creator = devtrack.helius_creation_for(client, mint)
            except devtrack.HeliusAuthError:
                stats["stopped"] = ("helius auth failure; "
                                    "expansion stopped")
                break
            except devtrack.HeliusError as e:
                print(f"  expand: confirm {mint} failed ({e})")
                continue
            if creator != wallet or tx is None:
                continue
            in_archive = mint in archive_mints
            is_case = mint in case_mints
            conn.execute(
                "INSERT OR IGNORE INTO creator_tokens"
                " (creator_wallet, token_mint, created_at, creation_tx,"
                " in_archive, is_case, enumerated_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (wallet, mint, ts_from_unix(tx.get("timestamp")),
                 tx.get("signature"), 1 if in_archive else 0,
                 1 if is_case else 0, enumerated_at))
            poller.commit_retry(conn)
            already.add((wallet, mint))
            confirmed_here += 1
            stats["confirmed_new"] += 1
            if not is_case:
                stats["alive_tokens"] += 1
        if stats["stopped"]:
            break
    stats["confirmed_total"] = conn.execute(
        "SELECT COUNT(*) FROM creator_tokens").fetchone()[0]
    return stats

# ---------------------------------------------------------------------------
# Run orchestration
# ---------------------------------------------------------------------------

def run_blacklist(conn):
    started = poller.utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO blacklist_runs (started_at, status)"
        " VALUES (?, 'running')", (started,)).lastrowid
    poller.commit_retry(conn)
    rows = build_blacklist(conn, started)
    wallets = [r["wallet"] for r in rows]

    client = None
    if devtrack.helius_connector_ok():
        client = devtrack.HeliusClient(
            helper_path=devtrack.helius_helper_path())
    elif devtrack.helius_api_key():
        # Positional on purpose: HeliusClient's first parameter is
        # the env key (dormant direct transport).
        client = devtrack.HeliusClient(devtrack.helius_api_key())
    expand_stats = None
    if client is not None:
        expand_stats = expand_creators(conn, client, wallets, started)
    else:
        print("  expand: Helius not configured (no connector, no"
              " env key) — blacklist built, expansion skipped")
    export_json(conn, rows, started)

    status = "ok"
    notes = [f"wallets={len(rows)}"]
    if expand_stats:
        notes.append(
            f"candidates={expand_stats['candidates']} "
            f"confirmed_new={expand_stats['confirmed_new']} "
            f"confirmed_total={expand_stats['confirmed_total']} "
            f"alive_tokens={expand_stats['alive_tokens']} "
            f"helius_calls={client.calls}")
        if expand_stats["stopped"]:
            status = "partial"
            notes.append(expand_stats["stopped"])
    conn.execute(
        "UPDATE blacklist_runs SET finished_at = ?, status = ?,"
        " note = ? WHERE id = ?",
        (poller.utcnow_iso(), status, " | ".join(notes), run_id))
    poller.commit_retry(conn)
    return {"started_at": started, "status": status,
            "rows": rows, "expand": expand_stats,
            "helius_calls": client.calls if client else 0}


def print_summary(s):
    rows = s["rows"]
    print(f"blacklist built (UTC): {s['started_at']}")
    print(f"  blacklisted wallets: {len(rows)}")
    both = sum(1 for r in rows if len(r["roles"]) == 2)
    tok = sum(1 for r in rows if r["roles"] == ["token_creator"])
    pool = sum(1 for r in rows if r["roles"] == ["pool_creator"])
    print(f"    token_creator only:  {tok}")
    print(f"    pool_creator only:   {pool}")
    print(f"    both roles:          {both}")
    print(f"  total death ties:      "
          f"{sum(r['death_count'] for r in rows)}")
    ex = s["expand"]
    if ex:
        print("expansion (Helius):")
        print(f"  wallets scanned:     {ex['wallets']} "
              f"(errored: {ex['wallets_errored']}, "
              f"partial: {ex.get('wallets_partial', 0)})")
        print(f"  candidates proposed: {ex['candidates']}")
        print(f"  confirmed new:       {ex['confirmed_new']}")
        print(f"  confirmed total:     {ex['confirmed_total']}")
        print(f"  of which not cases:  {ex['alive_tokens']}")
        print(f"  Helius calls:        {s['helius_calls']}")
        if ex["stopped"]:
            print(f"  stopped:             {ex['stopped']}")
    print(f"export:                {BLACKLIST_JSON_PATH}")
    print(f"status:                {s['status']}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token dev blacklist")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="rebuild the blacklist and expand"
                                " creator tokens once")
    args = parser.parse_args(argv)

    conn = poller.open_db()
    try:
        conn.executescript(BLACKLIST_SCHEMA)
        poller.commit_retry(conn)
        summary = run_blacklist(conn)
        print_summary(summary)
        return 0 if summary["status"] == "ok" else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
