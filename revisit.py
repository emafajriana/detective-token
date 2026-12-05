#!/usr/bin/env python3
"""Detective Token — revisit pass (step 20, PATROL layer).

The poller's sweep only ever sees the new/trending feeds, so a pool
leaves the feeds after one sighting and is never read again: before
this step 98.3% of archived pools held exactly ONE snapshot, which
starved every downstream layer that needs a series (leg-A death
stretches, the step-19 resurrection-watch charts).

This pass re-reads SPECIFIC pools by address through the CoinGecko
onchain multi-pool endpoint (up to BATCH addresses per call) and
appends a fresh snapshot row (source "revisit") for each one the API
still returns. Priority order per cycle:

  (a) resurrection-watch pools — the dashboard/analysis watch list
      (pool_states fading/dead, loudest latest volume first);
  (b) every case pool (deaths + resurrections);
  (c) early-warning flagged pools (early_warning.json);
  (d) a rotating slice of 'fading' pools, oldest last reading first,
      so coverage spreads across the whole fading population over
      successive cycles.

Pools already in the archive get the normal poller.store_pool
upsert. Case pools are NOT archive pools (they live in history
candidates), so their readings are appended as snapshot rows only —
no pools-table row is created for them, and detect.py's leg A only
classifies archive pools, so a case pool's revisit readings can
never mint a duplicate snapshot-source case.

A pool the API no longer returns is itself a signal: the attempt is
recorded in revisit_log with outcome 'gone'. Batch failures are
recorded as 'error' and never abort the pass (a 429 stops it —
poking a rate-limited API helps no one).

Budget: priorities are ~60 pools (2 calls) and the fading slice is
240 pools (8 calls) -> 10 calls per 30-minute cycle, ~480/day,
~14.4k/month on top of the sweep's ~5.8k/month — sized against the
Analyst plan's 500k calls/month in BUILD-STEP20.md.

The pass is driven by poller.run_cycle (after the sweep, only when
the sweep succeeded) and can also run standalone:

  python3 revisit.py once

Standard library only.
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (auth, api_get, open_db, store_pool, ...)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
MULTI_PATH = "/api/v3/onchain/networks/solana/pools/multi/{addrs}"
EARLY_WARNING_PATH = os.path.join(REPO_DIR, "early_warning.json")

BATCH = 30            # documented multi-pool cap per call
WATCH_LIMIT = 6       # mirrors dashboard.py's resurrection watch
FADING_SLICE = 240    # rotating fading pools per cycle (8 calls)

REVISIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS revisit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_address TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    outcome      TEXT NOT NULL,
    note         TEXT
);
CREATE INDEX IF NOT EXISTS idx_revisit_pool_time
    ON revisit_log (pool_address, attempted_at);
"""


def ensure_schema(conn):
    conn.executescript(REVISIT_SCHEMA)


# ---------------------------------------------------------------------------
# Target selection
# ---------------------------------------------------------------------------

def watch_addresses(conn):
    """(a) The resurrection watch: same definition the dashboard and
    analysis use — classified quiet pools closest to the floor."""
    return [r[0] for r in conn.execute(
        "SELECT pool_address FROM pool_states"
        " WHERE state IN ('fading', 'dead')"
        " AND latest_volume_usd IS NOT NULL"
        " ORDER BY latest_volume_usd DESC LIMIT ?", (WATCH_LIMIT,))]


def case_addresses(conn):
    """(b) Every case pool (deaths + resurrections), oldest case first."""
    return [r[0] for r in conn.execute(
        "SELECT pool_address FROM cases GROUP BY pool_address"
        " ORDER BY MIN(id)")]


def flagged_addresses():
    """(c) Early-warning flagged pools, from poolcreators.py's export.
    A missing/unreadable export means no flagged tier this cycle."""
    try:
        with open(EARLY_WARNING_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    return [e["pool_address"] for e in data.get("flagged_pools") or []
            if e.get("pool_address")]


def fading_slice(conn, exclude, limit):
    """(d) Fading pools ordered by oldest last reading first, so the
    slice rotates through the whole fading population over time."""
    rows = conn.execute(
        "SELECT ps.pool_address FROM pool_states ps"
        " WHERE ps.state = 'fading'"
        " ORDER BY (SELECT MAX(s.snapshot_at) FROM snapshots s"
        "           WHERE s.pool_address = ps.pool_address) ASC,"
        "          ps.pool_address ASC"
        " LIMIT ?", (limit + len(exclude),))
    return [r[0] for r in rows if r[0] not in exclude][:limit]


def build_targets(conn):
    """Ordered, de-duplicated [(address, tier)] for one cycle."""
    targets, seen = [], set()
    for tier, addrs in (("watch", watch_addresses(conn)),
                        ("case", case_addresses(conn)),
                        ("flagged", flagged_addresses())):
        for addr in addrs:
            if addr not in seen:
                seen.add(addr)
                targets.append((addr, tier))
    for addr in fading_slice(conn, seen, FADING_SLICE):
        seen.add(addr)
        targets.append((addr, "fading"))
    return targets


# ---------------------------------------------------------------------------
# Fetch + store
# ---------------------------------------------------------------------------

def fetch_batch(addrs, mode):
    """One multi-pool call. Returns {address: (pool, snapshot)}."""
    _, payload = poller.api_get(
        MULTI_PATH.format(addrs=",".join(addrs)),
        {"include": "base_token,quote_token,dex"}, mode)
    included_tokens = {}
    for inc in payload.get("included") or []:
        if inc.get("type") == "token":
            addr = poller.strip_network(inc.get("id"))
            symbol = (inc.get("attributes") or {}).get("symbol")
            if addr and symbol:
                included_tokens[addr] = symbol
    found = {}
    for item in payload.get("data") or []:
        pool, snapshot = poller.parse_pool(item, included_tokens)
        if pool["address"]:
            found[pool["address"]] = (pool, snapshot)
    return found


def store_reading(conn, pool, snapshot, ts):
    """Archive pools get the full upsert; non-archive pools (cases)
    get a snapshot row only — see the module docstring."""
    cur = conn.execute("SELECT 1 FROM pools WHERE address = ?",
                       (pool["address"],))
    if cur.fetchone() is not None:
        poller.store_pool(conn, pool, snapshot, ts, "revisit")
    else:
        conn.execute(
            "INSERT INTO snapshots (pool_address, snapshot_at, source,"
            " reserve_in_usd, volume_usd_h24, tx_h24_buys, tx_h24_sells,"
            " base_price_usd) VALUES (?,?,?,?,?,?,?,?)",
            (pool["address"], ts, "revisit", snapshot["reserve_in_usd"],
             snapshot["volume_usd_h24"], snapshot["tx_h24_buys"],
             snapshot["tx_h24_sells"], snapshot["base_price_usd"]))


def log_attempts(conn, addrs, ts, outcome, note=""):
    conn.executemany(
        "INSERT INTO revisit_log (pool_address, attempted_at, outcome,"
        " note) VALUES (?,?,?,?)",
        [(a, ts, outcome, note) for a in addrs])


def run_revisit(conn, mode, skip=frozenset()):
    """One revisit pass. `skip` holds addresses the current cycle's
    sweep already snapshotted (no point reading them twice in the
    same minute). Returns a summary dict; never raises for API or
    per-batch failures — the caller isolates the whole pass anyway."""
    ensure_schema(conn)
    poller.commit_retry(conn)
    targets = [(a, t) for a, t in build_targets(conn) if a not in skip]
    summary = {"targets": len(targets), "calls": 0, "ok": 0,
               "gone": 0, "errors": 0, "stopped": ""}
    first_call = True
    for i in range(0, len(targets), BATCH):
        batch = targets[i:i + BATCH]
        addrs = [a for a, _ in batch]
        if not first_call:
            time.sleep(poller.SLEEP_BETWEEN_CALLS_S)
        first_call = False
        ts = poller.utcnow_iso()
        try:
            found = fetch_batch(addrs, mode)
        except poller.RateLimited:
            summary["errors"] += len(addrs)
            summary["stopped"] = "rate_limited"
            log_attempts(conn, addrs, ts, "error", "HTTP 429")
            poller.commit_retry(conn)
            break
        except Exception as e:  # ApiError or network: log, move on
            summary["errors"] += len(addrs)
            log_attempts(conn, addrs, ts, "error",
                         (type(e).__name__ + ": " + str(e))[:200])
            poller.commit_retry(conn)
            continue
        summary["calls"] += 1
        gone = []
        for addr, _tier in batch:
            if addr in found:
                pool, snapshot = found[addr]
                store_reading(conn, pool, snapshot, ts)
                summary["ok"] += 1
            else:
                gone.append(addr)
                summary["gone"] += 1
        if gone:
            log_attempts(conn, gone, ts, "gone",
                         "absent from multi-pool response")
        poller.commit_retry(conn)
    return summary


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv != ["once"]:
        print("usage: python3 revisit.py once")
        return 2
    conn = poller.open_db()
    try:
        summary = run_revisit(conn, poller.auth_mode())
    finally:
        conn.close()
    print(f"revisit: {summary['ok']} ok, {summary['gone']} gone, "
          f"{summary['errors']} errors, {summary['calls']} calls, "
          f"{summary['targets']} targets"
          + (f", stopped: {summary['stopped']}" if summary["stopped"]
             else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
