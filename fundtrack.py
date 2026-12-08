#!/usr/bin/env python3
"""Detective Token — first-funder layer (step 21, INVESTIGATE).

Serial launchers rotate wallets, so the creator signal (step 7)
goes blind the moment a dev deploys from a fresh wallet. What a
fresh wallet cannot hide is its first funding: before a creator
wallet can pay its first fee, some other wallet must send it
SOL. This module resolves, for every creator wallet in
`case_creators`, that FIRST FUNDER — the source account of the
earliest inbound native-SOL transfer in the wallet's indexed
history — and stores it in the new `creator_funders` table.

Method, mirroring devtrack's Helius discipline: parsed history
via the connector surrogate, oldest-first pages (sort-order=asc),
each page verified ascending before it is trusted; the first
transaction (in slot/timestamp order) carrying a native transfer
INTO the wallet from a different account, amount > 0, is the
evidence; its signature is stored. No public-RPC fallback: at
wallet scale the indexed path is the only honest one, and a
wallet whose history cannot prove a funder records an
`unresolved-*` verdict instead of a guess.

What a first funder is NOT: proof that two creators are the same
person. Funders include exchanges, faucets, friends, and other
intermediaries; one dev can also be funded from many sources.
genealogy.py therefore weights the shared-first-funder signal at
3.0 — below LINK_MIN_SCORE, so it can only corroborate, never
link alone. Different funders add nothing and never subtract:
the asymmetry is structural, as with the creator signal.

Usage:
  python3 fundtrack.py once     # resolve first funders for all
                                # case-creator wallets

Standard library only. Helius access is exclusively through
devtrack's connector-surrogate client; no key value ever enters
this process.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller    # noqa: E402  (open_db, commit_retry, utcnow_iso)
import devtrack  # noqa: E402  (HeliusClient, _helius_pages, errors)

FUNDERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS creator_funders (
    creator_wallet TEXT PRIMARY KEY,
    first_funder   TEXT,
    evidence_tx    TEXT,
    method         TEXT NOT NULL,
    resolved_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fundtrack_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
"""

METHOD_OK = "helius_first_transfer"

# Verdicts a re-run may retry; a stored funder is final and is
# never erased or overwritten (monotonic, mirrors devtrack).
TRANSIENT_METHODS = {
    "unresolved-helius-error", "unresolved-no-inbound",
    "unresolved-not-ascending",
}


def load_creator_wallets(conn):
    """Distinct non-null creator wallets from case_creators,
    token creators first, then pool creators; deterministic
    order within each role."""
    wallets = []
    seen = set()
    for role in ("token_creator", "pool_creator"):
        for (w,) in conn.execute(
                f"SELECT DISTINCT {role} FROM case_creators"
                f" WHERE {role} IS NOT NULL ORDER BY {role}"):
            if w not in seen:
                seen.add(w)
                wallets.append(w)
    return wallets


def load_existing(conn):
    return {w: (f, tx, m) for w, f, tx, m in conn.execute(
        "SELECT creator_wallet, first_funder, evidence_tx, method"
        " FROM creator_funders")}


def first_inbound_transfer(client, wallet):
    """Walk the wallet's parsed history oldest-first and return
    (funder, signature) of the earliest inbound native transfer,
    or (None, verdict) when the walk cannot prove one.

    Pages must come back ascending (slot, timestamp); a page
    that ignores the requested order ends the walk untrusted —
    the same refusal devtrack applies to creation candidates.
    """
    saw_any_tx = False
    try:
        for page in devtrack._helius_pages(
                client, wallet, {"sort-order": "asc"}):
            if not devtrack._page_is_ascending(page):
                return None, "unresolved-not-ascending"
            for tx in page:
                saw_any_tx = True
                for tr in tx.get("nativeTransfers") or []:
                    if (tr.get("toUserAccount") == wallet
                            and tr.get("fromUserAccount")
                            and tr.get("fromUserAccount") != wallet
                            and (tr.get("amount") or 0) > 0):
                        return tr["fromUserAccount"], \
                            tx.get("signature")
    except devtrack.HeliusAuthError:
        return None, "unresolved-helius-auth"
    except devtrack.HeliusError as e:
        print(f"  funder {wallet}: {e}")
        return None, "unresolved-helius-error"
    if not saw_any_tx:
        return None, "unresolved-helius-empty"
    return None, "unresolved-no-inbound"


def run_fundtrack(conn, client):
    started = poller.utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO fundtrack_runs (started_at, status)"
        " VALUES (?, 'running')", (started,)).lastrowid
    poller.commit_retry(conn)
    stats = {"wallets": 0, "skipped_final": 0, "resolved": 0,
             "unresolved": {}, "stopped": ""}
    status, note = "ok", ""
    try:
        wallets = load_creator_wallets(conn)
        existing = load_existing(conn)
        stats["wallets"] = len(wallets)
        for wallet in wallets:
            if client.disabled:
                stats["stopped"] = "helius auth failure; run stopped"
                status = "partial"
                break
            old = existing.get(wallet)
            if old and old[0]:
                stats["skipped_final"] += 1
                continue
            if old and old[2] not in TRANSIENT_METHODS:
                stats["skipped_final"] += 1
                continue
            funder, extra = first_inbound_transfer(client, wallet)
            if funder:
                method, evidence = METHOD_OK, extra
                stats["resolved"] += 1
            else:
                method, evidence = extra, None
                stats["unresolved"][method] = \
                    stats["unresolved"].get(method, 0) + 1
            conn.execute(
                "INSERT INTO creator_funders (creator_wallet,"
                " first_funder, evidence_tx, method, resolved_at)"
                " VALUES (?,?,?,?,?)"
                " ON CONFLICT(creator_wallet) DO UPDATE SET"
                " first_funder=excluded.first_funder,"
                " evidence_tx=excluded.evidence_tx,"
                " method=excluded.method,"
                " resolved_at=excluded.resolved_at"
                " WHERE creator_funders.first_funder IS NULL",
                (wallet, funder, evidence, method,
                 poller.utcnow_iso()))
            # Commit per wallet: never hold a write transaction
            # across the next wallet's network calls (step 11).
            poller.commit_retry(conn)
    finally:
        conn.execute(
            "UPDATE fundtrack_runs SET finished_at=?, status=?,"
            " note=? WHERE id=?",
            (poller.utcnow_iso(), status,
             note or stats["stopped"], run_id))
        poller.commit_retry(conn)
    stats["status"] = status
    stats["helius_calls"] = client.calls
    return stats


def print_summary(s):
    print(f"wallets targeted:  {s['wallets']}")
    print(f"  skipped (final): {s['skipped_final']}")
    print(f"  resolved:        {s['resolved']}")
    for method, n in sorted(s["unresolved"].items()):
        print(f"  {method}: {n}")
    print(f"Helius calls:      {s['helius_calls']}")
    if s["stopped"]:
        print(f"stopped:           {s['stopped']}")
    print(f"status:            {s['status']}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token first-funder tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="resolve first funders for all"
                                " case-creator wallets")
    args = parser.parse_args(argv)

    conn = poller.open_db()
    try:
        conn.execute("PRAGMA busy_timeout = 120000")
        conn.executescript(FUNDERS_SCHEMA)
        poller.commit_retry(conn)
        if devtrack.helius_connector_ok():
            client = devtrack.HeliusClient(
                helper_path=devtrack.helius_helper_path())
            print("Helius path: configured (connector custom.helius)")
        elif devtrack.helius_api_key():
            client = devtrack.HeliusClient(devtrack.helius_api_key())
            print("Helius path: configured (api-key redacted)")
        else:
            print("Helius path: not configured — cannot resolve")
            return 1
        stats = run_fundtrack(conn, client)
        print_summary(stats)
        return 0 if stats["status"] == "ok" else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
