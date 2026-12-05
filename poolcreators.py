#!/usr/bin/env python3
"""Detective Token — fading-pool creator resolution + early
warning (step 16, INVESTIGATE layer).

Firli's framing of the product's core advantage (2026-12-05):
"inti kelebihan project ini kan kita bs track token dengan
filter (black list wallet dev yg sering deploy ngerug token)" —
we track tokens through one filter: the blacklist of dev wallets
whose deployed tokens repeatedly die. Steps 7/10 resolved creator
wallets for confirmed CASES only, and step 15 built the blacklist
from them. This step aims the same machinery at the pools the
detector currently classifies as FADING — the pre-death
population — so a fading token whose creator already has a death
record is flagged BEFORE it becomes a case, not after.

Two halves:

  RESOLVE — for every pool currently classified 'fading' in
  pool_states, resolve the token creator (per unique mint, reused
  across that mint's pools) and the pool creator, stored in the
  new `pool_creators` table. Resolution is devtrack.py's
  Helius-first discipline verbatim (indexed parsed history,
  oldest-first, creation-candidate filter, fee-payer + pump.fun
  cross-check, refusal on ambiguity — method `helius_create`).
  The public-RPC paging fallback is NOT used here: at 1.6k+
  pools it would take days and mostly reproduce the
  history-too-deep wall; an unresolved slot records the Helius
  verdict honestly instead. `case_creators` is never touched.

  EXPORT — `early_warning.json` in the repo root, rebuilt
  deterministically from pool_creators + blacklist +
  case_creators: every resolved fading pool whose token or pool
  creator already appears in the blacklist or in case_creators
  (a "flagged" pool — its dev already has a death record), and
  the watchlist devs: creator wallets behind >= 3 fading tokens
  that are NOT blacklisted. Watchlist entries are labelled
  watchlist everywhere — their tokens are fading, not confirmed
  deaths, and nothing here calls them blacklist or rugs.

Naming honesty (project rule): a flag means the creator wallet
is tied to a confirmed death case in our archive. A watchlist
dev is only a wallet whose tokens keep fading. Neither is
evidence of a rug pull, and the copy says so.

Usage:
  python3 poolcreators.py once                 # resolve + export
  python3 poolcreators.py resolve [--shard K --of N]
  python3 poolcreators.py export               # export only

Standard library only. Helius access is exclusively through
devtrack's connector-surrogate client; no key value ever enters
this process.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller    # noqa: E402  (open_db, commit_retry, utcnow_iso)
import devtrack  # noqa: E402  (HeliusClient, resolve_creator_helius)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
EARLY_WARNING_JSON_PATH = os.path.join(REPO_DIR, "early_warning.json")

POOL_CREATORS_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_creators (
    pool_address         TEXT PRIMARY KEY,
    token_mint           TEXT,
    token_creator        TEXT,
    token_creator_method TEXT,
    token_creator_tx     TEXT,
    pool_creator         TEXT,
    pool_creator_method  TEXT,
    pool_creator_tx      TEXT,
    resolved_at          TEXT
);
CREATE TABLE IF NOT EXISTS pool_creator_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
"""

# Slot verdicts a re-run may retry; anything else stored is final
# (mirrors devtrack's is_finished convention).
TRANSIENT_METHODS = {
    "unresolved-helius-error", "unresolved-rpc", "unresolved-error",
}

WATCHLIST_MIN_FADING = 3


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def load_fading_targets(conn):
    """Fading pools in coverage order: highest last-seen reserve
    first (NULL reserves last), pool address as tie-break so the
    order is deterministic."""
    return conn.execute(
        "SELECT ps.pool_address, p.base_token, p.base_symbol,"
        " ps.latest_reserve_usd"
        " FROM pool_states ps JOIN pools p"
        " ON p.address = ps.pool_address"
        " WHERE ps.state = 'fading'"
        " ORDER BY (ps.latest_reserve_usd IS NULL),"
        " ps.latest_reserve_usd DESC, ps.pool_address").fetchall()


def load_existing(conn):
    rows = {}
    for row in conn.execute(
            "SELECT pool_address, token_mint, token_creator,"
            " token_creator_method, token_creator_tx, pool_creator,"
            " pool_creator_method, pool_creator_tx, resolved_at"
            " FROM pool_creators"):
        rows[row[0]] = dict(zip(
            ["pool_address", "token_mint", "token_creator",
             "token_creator_method", "token_creator_tx",
             "pool_creator", "pool_creator_method",
             "pool_creator_tx", "resolved_at"], row))
    return rows


def row_is_final(row):
    return row["token_creator_method"] not in TRANSIENT_METHODS \
        and row["pool_creator_method"] not in TRANSIENT_METHODS


def shard_targets(targets, shard, of):
    """Partition by MINT (stride over mints ordered by their best
    pool reserve, which is the targets order): every pool of one
    mint lands in one shard, so the per-mint token resolution is
    never duplicated across shards, and each shard holds a mix of
    high- and low-reserve pools."""
    if of <= 1:
        return targets
    mint_order = []
    seen = set()
    for t in targets:
        if t[1] not in seen:
            seen.add(t[1])
            mint_order.append(t[1])
    mine = {m for i, m in enumerate(mint_order) if i % of == shard}
    return [t for t in targets if t[1] in mine]


def upsert_pool_row(conn, row):
    conn.execute(
        "INSERT INTO pool_creators (pool_address, token_mint,"
        " token_creator, token_creator_method, token_creator_tx,"
        " pool_creator, pool_creator_method, pool_creator_tx,"
        " resolved_at) VALUES (?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(pool_address) DO UPDATE SET"
        " token_mint=excluded.token_mint,"
        " token_creator=excluded.token_creator,"
        " token_creator_method=excluded.token_creator_method,"
        " token_creator_tx=excluded.token_creator_tx,"
        " pool_creator=excluded.pool_creator,"
        " pool_creator_method=excluded.pool_creator_method,"
        " pool_creator_tx=excluded.pool_creator_tx,"
        " resolved_at=excluded.resolved_at",
        (row["pool_address"], row["token_mint"], row["token_creator"],
         row["token_creator_method"], row["token_creator_tx"],
         row["pool_creator"], row["pool_creator_method"],
         row["pool_creator_tx"], row["resolved_at"]))
    poller.commit_retry(conn)


def resolve_fading(conn, client, shard=0, of=1):
    """Resolve creators for the fading set. Returns a stats dict.
    Stops cleanly (status 'partial') if Helius disables itself on
    an auth failure; everything committed so far stays."""
    started = poller.utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO pool_creator_runs (started_at, status)"
        " VALUES (?, 'running')", (started,)).lastrowid
    poller.commit_retry(conn)

    targets = load_fading_targets(conn)
    total_fading = len(targets)
    targets = shard_targets(targets, shard, of)
    existing = load_existing(conn)
    # Seed the mint cache from rows an earlier run already stored:
    # a mint's token verdict is shared by all its pools.
    mint_cache = {}
    for row in existing.values():
        if row["token_mint"] and row["token_mint"] not in mint_cache:
            mint_cache[row["token_mint"]] = {
                "wallet": row["token_creator"],
                "method": row["token_creator_method"],
                "tx": row["token_creator_tx"]}
    stats = {"fading_total": total_fading, "targeted": len(targets),
             "skipped_final": 0, "attempted": 0,
             "pools_both": 0, "pools_token": 0, "pools_pool": 0,
             "pools_none": 0, "mints_resolved": 0,
             "mints_attempted": 0, "stopped": ""}
    t0 = time.time()
    for i, (pool_addr, mint, _sym, _res) in enumerate(targets):
        if client.disabled:
            stats["stopped"] = "helius auth failure; run stopped"
            break
        old = existing.get(pool_addr)
        if old and row_is_final(old):
            stats["skipped_final"] += 1
            continue
        stats["attempted"] += 1
        if mint in mint_cache:
            tok = mint_cache[mint]
        else:
            stats["mints_attempted"] += 1
            res = devtrack.resolve_creator_helius(client, mint)
            tok = {"wallet": res["wallet"], "method": res["method"],
                   "tx": res["tx"]}
            mint_cache[mint] = tok
            if res["wallet"]:
                stats["mints_resolved"] += 1
            if res["method"] == "unresolved-helius-auth":
                stats["stopped"] = ("helius auth failure; "
                                    "run stopped")
        pool_res = devtrack.resolve_creator_helius(client, pool_addr)
        row = {
            "pool_address": pool_addr, "token_mint": mint,
            "token_creator": tok["wallet"],
            "token_creator_method": tok["method"],
            "token_creator_tx": tok["tx"],
            "pool_creator": pool_res["wallet"],
            "pool_creator_method": pool_res["method"],
            "pool_creator_tx": pool_res["tx"],
            "resolved_at": poller.utcnow_iso(),
        }
        # Monotonic guard (devtrack's rule): never erase a wallet
        # an earlier run resolved with a fresh unresolved.
        if old:
            for slot in ("token_creator", "pool_creator"):
                if not row[slot] and old[slot]:
                    row[slot] = old[slot]
                    row[slot + "_method"] = old[slot + "_method"]
                    row[slot + "_tx"] = old[slot + "_tx"]
        upsert_pool_row(conn, row)
        existing[pool_addr] = row
        if row["token_creator"] and row["pool_creator"]:
            stats["pools_both"] += 1
        elif row["token_creator"]:
            stats["pools_token"] += 1
        elif row["pool_creator"]:
            stats["pools_pool"] += 1
        else:
            stats["pools_none"] += 1
        if stats["stopped"]:
            break
        if (i + 1) % 100 == 0:
            print(f"  shard {shard}/{of}: {i + 1}/{len(targets)}"
                  f" targets, {stats['attempted']} attempted,"
                  f" helius calls {client.calls},"
                  f" {time.time() - t0:.0f}s", flush=True)
    status = "partial" if stats["stopped"] else "ok"
    note = (f"shard={shard}/{of} fading_total={total_fading} "
            f"targeted={stats['targeted']} "
            f"skipped_final={stats['skipped_final']} "
            f"attempted={stats['attempted']} "
            f"both={stats['pools_both']} token_only="
            f"{stats['pools_token']} pool_only={stats['pools_pool']} "
            f"none={stats['pools_none']} mints_attempted="
            f"{stats['mints_attempted']} mints_resolved="
            f"{stats['mints_resolved']} helius_calls={client.calls}")
    if stats["stopped"]:
        note += " | " + stats["stopped"]
    conn.execute(
        "UPDATE pool_creator_runs SET finished_at = ?, status = ?,"
        " note = ? WHERE id = ?",
        (poller.utcnow_iso(), status, note, run_id))
    poller.commit_retry(conn)
    stats["status"] = status
    stats["helius_calls"] = client.calls
    return stats


# ---------------------------------------------------------------------------
# Early-warning export — pure function of pool_creators + blacklist
# + case_creators (+ cases/pools for labels). Deterministic: same
# source tables in, same payload out (generated_at aside).
# ---------------------------------------------------------------------------

def case_label(conn, case_id):
    """Human label for a case: 'SYMBOL (case N)' from the case's
    stored identity, falling back to the case pool's archive name,
    then to the bare case id."""
    row = conn.execute(
        "SELECT features_json FROM case_features WHERE case_id = ?",
        (case_id,)).fetchone()
    if row:
        try:
            ident = json.loads(row[0]).get("identity") or {}
        except ValueError:
            ident = {}
        sym = ident.get("base_symbol")
        if sym:
            return f"{sym} (case {case_id})"
    row = conn.execute(
        "SELECT p.name FROM cases c JOIN pools p"
        " ON p.address = c.pool_address WHERE c.id = ?",
        (case_id,)).fetchone()
    if row and row[0]:
        return f"{row[0]} (case {case_id})"
    return f"case {case_id}"


def load_death_wallets(conn):
    """wallet -> {'in': [...], 'case_ids': set} over the blacklist
    table and case_creators (the two death-record sources)."""
    out = {}
    for wallet, case_ids_json in conn.execute(
            "SELECT wallet, case_ids FROM blacklist"):
        entry = out.setdefault(wallet, {"in": set(), "case_ids": set()})
        entry["in"].add("blacklist")
        try:
            entry["case_ids"].update(
                int(c) for c in json.loads(case_ids_json))
        except ValueError:
            pass
    for case_id, tok_w, pool_w in conn.execute(
            "SELECT case_id, token_creator, pool_creator"
            " FROM case_creators"):
        for wallet in (tok_w, pool_w):
            if not wallet:
                continue
            entry = out.setdefault(
                wallet, {"in": set(), "case_ids": set()})
            entry["in"].add("case_creators")
            entry["case_ids"].add(int(case_id))
    return out


def build_early_warning(conn, generated_at):
    """The early_warning payload. Also returns the summary counts
    the CLI prints. A pool counts as covered when it is in
    pool_creators AND still classified fading at export time."""
    death_wallets = load_death_wallets(conn)
    blacklist_wallets = {r[0] for r in conn.execute(
        "SELECT wallet FROM blacklist")}
    fading_now = {r[0] for r in conn.execute(
        "SELECT pool_address FROM pool_states"
        " WHERE state = 'fading'")}
    symbols = {}
    for addr, sym in conn.execute(
            "SELECT address, base_symbol FROM pools"):
        symbols[addr] = sym
    labels = {}

    def label(case_id):
        if case_id not in labels:
            labels[case_id] = case_label(conn, case_id)
        return labels[case_id]

    flagged = []
    by_creator = {}   # wallet -> set of fading mints (watchlist)
    covered = 0
    for row in conn.execute(
            "SELECT pool_address, token_mint, token_creator,"
            " pool_creator FROM pool_creators"
            " ORDER BY pool_address"):
        pool_addr, mint, tok_w, pool_w = row
        if pool_addr not in fading_now:
            continue
        covered += 1
        for wallet in {tok_w, pool_w} - {None}:
            by_creator.setdefault(wallet, set()).add(mint)
        for wallet, role in ((tok_w, "token_creator"),
                             (pool_w, "pool_creator")):
            if not wallet or wallet not in death_wallets:
                continue
            hit = death_wallets[wallet]
            case_ids = sorted(hit["case_ids"])
            flagged.append({
                "pool_address": pool_addr,
                "token_mint": mint,
                "token_symbol": symbols.get(pool_addr),
                "matched_wallet": wallet,
                "matched_role": role,
                "matched_in": sorted(hit["in"]),
                "linked_case_ids": case_ids,
                "linked_cases": [label(c) for c in case_ids],
            })
    flagged.sort(key=lambda f: (f["pool_address"],
                                f["matched_role"]))
    watchlist = []
    for wallet in sorted(by_creator):
        if wallet in blacklist_wallets:
            continue
        mints = sorted(m for m in by_creator[wallet] if m)
        if len(mints) >= WATCHLIST_MIN_FADING:
            watchlist.append({
                "wallet": wallet,
                "fading_token_count": len(mints),
                "token_mints": mints,
            })
    watchlist.sort(key=lambda w: (-w["fading_token_count"],
                                  w["wallet"]))
    payload = {
        "generated_at": generated_at,
        "source": "poolcreators.py (pool_creators + blacklist +"
                  " case_creators in data/graveyard.db)",
        "fading_pools_resolved": covered,
        "flagged_count": len({f["pool_address"] for f in flagged}),
        "flagged_pool_entries": len(flagged),
        "flagged_pools": flagged,
        "watchlist_dev_count": len(watchlist),
        "watchlist_devs": watchlist,
    }
    return payload


def export_early_warning(conn, generated_at):
    payload = build_early_warning(conn, generated_at)
    tmp_path = EARLY_WARNING_JSON_PATH + ".tmp"
    with open(tmp_path, "w") as fh:
        json.dump(payload, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp_path, EARLY_WARNING_JSON_PATH)
    return payload


# ---------------------------------------------------------------------------
# Run orchestration
# ---------------------------------------------------------------------------

def make_helius_client():
    if devtrack.helius_connector_ok():
        return devtrack.HeliusClient(
            helper_path=devtrack.helius_helper_path())
    if devtrack.helius_api_key():
        return devtrack.HeliusClient(devtrack.helius_api_key())
    return None


def print_resolve_summary(s):
    print(f"resolve: fading pools in DB: {s['fading_total']}")
    print(f"  targeted this run:   {s['targeted']}")
    print(f"  skipped (final):     {s['skipped_final']}")
    print(f"  attempted:           {s['attempted']}")
    print(f"  both creators:       {s['pools_both']}")
    print(f"  token creator only:  {s['pools_token']}")
    print(f"  pool creator only:   {s['pools_pool']}")
    print(f"  neither resolved:    {s['pools_none']}")
    print(f"  mints attempted:     {s['mints_attempted']}"
          f" (resolved {s['mints_resolved']})")
    print(f"  Helius calls:        {s['helius_calls']}")
    print(f"  status:              {s['status']}"
          + (f" — {s['stopped']}" if s["stopped"] else ""))


def print_export_summary(p):
    print(f"early warning export: {EARLY_WARNING_JSON_PATH}")
    print(f"  fading pools covered: {p['fading_pools_resolved']}")
    print(f"  flagged pools:        {p['flagged_count']}"
          f" ({p['flagged_pool_entries']} wallet matches)")
    print(f"  watchlist devs:       {p['watchlist_dev_count']}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token fading-pool creator"
                    " resolution + early warning")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="resolve fading-pool creators,"
                                " then export early_warning.json")
    p_res = sub.add_parser("resolve", help="resolve only")
    p_res.add_argument("--shard", type=int, default=0)
    p_res.add_argument("--of", type=int, default=1)
    sub.add_parser("export", help="export early_warning.json only")
    args = parser.parse_args(argv)

    conn = poller.open_db()
    try:
        conn.execute("PRAGMA busy_timeout = 120000")
        conn.executescript(POOL_CREATORS_SCHEMA)
        poller.commit_retry(conn)
        rc = 0
        if args.command in ("once", "resolve"):
            client = make_helius_client()
            if client is None:
                print("Helius not configured (no connector, no"
                      " env key) — resolution impossible")
                return 1
            shard = getattr(args, "shard", 0)
            of = getattr(args, "of", 1)
            stats = resolve_fading(conn, client, shard, of)
            print_resolve_summary(stats)
            if stats["status"] != "ok":
                rc = 1
        if args.command in ("once", "export"):
            payload = export_early_warning(
                conn, poller.utcnow_iso())
            print_export_summary(payload)
        return rc
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
