#!/usr/bin/env python3
"""Detective Token — snapshot / polling engine (v1, PATROL layer).

One cycle fetches Solana onchain pool data from the CoinGecko API
(new pools, pages 1-3, plus trending pools, page 1) and stores a
point-in-time snapshot of every pool seen into a local SQLite database.
Repeated cycles build the time series that the later layers use to mark
pools dead and detect resurrections.

Auth (two modes, selected by the GRAVEYARD_AUTH env var, default "auto"):
  - "surrogate": the key lives in the registered connection
    custom.coingecko and is attached by the dynamic_credentials helper;
    the key value is never seen by this process.
  - "env":       the key is read from the COINGECKO_API_KEY environment
    variable and sent as the x-cg-pro-api-key header. This is how judges
    run it (see .env.example). The value is never printed or logged.
  - "auto":      surrogate when the helper is importable, env otherwise.

Usage:
  python3 poller.py once
  python3 poller.py loop --interval-min 30

Standard library only.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE_URL = "https://pro-api.coingecko.com"
HOST = "pro-api.coingecko.com"
NETWORK = "solana"
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "data", "graveyard.db")
SLEEP_BETWEEN_CALLS_S = 1.5

# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

_surrogate = None
try:
    sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
    from dynamic_credentials import add_surrogate_to_request, read_json_response
    _surrogate = (add_surrogate_to_request, read_json_response)
except Exception:
    _surrogate = None


def auth_mode():
    mode = os.environ.get("GRAVEYARD_AUTH", "auto").strip().lower()
    if mode == "auto":
        if _surrogate is not None:
            return "surrogate"
        if os.environ.get("COINGECKO_API_KEY"):
            return "env"
        return "none"
    return mode


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


class RateLimited(Exception):
    def __init__(self, body):
        super().__init__("HTTP 429")
        self.body = body


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def api_get(path, params, mode):
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    if mode == "surrogate":
        add_fn, _ = _surrogate
        add_fn(request, "custom.coingecko", allowed_hosts=[HOST])
    elif mode == "env":
        key = os.environ.get("COINGECKO_API_KEY", "")
        if not key:
            raise ApiError(0, "COINGECKO_API_KEY is not set")
        request.add_header("x-cg-pro-api-key", key)
    else:
        raise ApiError(0, "no auth available: surrogate helper not importable "
                          "and COINGECKO_API_KEY not set")
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            if mode == "surrogate":
                return response.status, _surrogate[1](response)
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:500]
        if e.code == 429:
            raise RateLimited(body)
        raise ApiError(e.code, body)

# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS pools (
    address         TEXT PRIMARY KEY,
    base_token      TEXT,
    quote_token     TEXT,
    base_symbol     TEXT,
    quote_symbol    TEXT,
    name            TEXT,
    dex_id          TEXT,
    pool_created_at TEXT,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_address     TEXT NOT NULL,
    snapshot_at      TEXT NOT NULL,
    source           TEXT NOT NULL,
    reserve_in_usd   REAL,
    volume_usd_h24   REAL,
    tx_h24_buys      INTEGER,
    tx_h24_sells     INTEGER,
    base_price_usd   REAL
);
CREATE INDEX IF NOT EXISTS idx_snap_pool_time
    ON snapshots (pool_address, snapshot_at);
CREATE TABLE IF NOT EXISTS poll_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
"""


def utcnow_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def open_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    # Concurrency hardening (step 11): every process that shares this
    # DB (poller, detector, devtrack, genealogy, brief, analysis,
    # dashboard) connects through here. WAL mode lets readers and the
    # one writer proceed concurrently instead of locking each other
    # out; it is persistent on the DB file, and re-asserting it here
    # is a no-op once set. busy_timeout makes a writer wait for a
    # sibling's transaction instead of dying with 'database is
    # locked' (the 2026-12-04 patrol failure).
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn


def commit_retry(conn, attempts=3, delay_s=2.0):
    """Commit, riding out a transient 'database is locked' from a
    sibling process with a bounded retry, so a patrol/detector
    overlap degrades to a pause, never a failed cycle. The
    transaction stays open across a failed commit, so retrying the
    commit itself is safe."""
    for attempt in range(attempts):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or attempt == attempts - 1:
                raise
            time.sleep(delay_s)


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def strip_network(resource_id):
    """Relationship ids look like 'solana_<address>'; keep the address."""
    if not resource_id:
        return None
    prefix = NETWORK + "_"
    return resource_id[len(prefix):] if resource_id.startswith(prefix) else resource_id


def parse_pool(item, included_tokens):
    attrs = item.get("attributes") or {}
    rels = item.get("relationships") or {}

    def rel_id(name):
        data = (rels.get(name) or {}).get("data") or {}
        return data.get("id")

    base_token = strip_network(rel_id("base_token"))
    quote_token = strip_network(rel_id("quote_token"))
    dex_id = rel_id("dex")

    base_symbol = included_tokens.get(base_token)
    quote_symbol = included_tokens.get(quote_token)
    name = attrs.get("name")
    if (not base_symbol or not quote_symbol) and name and " / " in name:
        parts = [p.strip() for p in name.split(" / ", 1)]
        if len(parts) == 2:
            base_symbol = base_symbol or parts[0]
            quote_symbol = quote_symbol or parts[1]

    tx = (attrs.get("transactions") or {}).get("h24") or {}
    vol = (attrs.get("volume_usd") or {}).get("h24")

    pool = {
        "address": attrs.get("address"),
        "base_token": base_token,
        "quote_token": quote_token,
        "base_symbol": base_symbol,
        "quote_symbol": quote_symbol,
        "name": name,
        "dex_id": dex_id,
        "pool_created_at": attrs.get("pool_created_at"),
    }
    snapshot = {
        "reserve_in_usd": to_float(attrs.get("reserve_in_usd")),
        "volume_usd_h24": to_float(vol),
        "tx_h24_buys": to_int(tx.get("buys")),
        "tx_h24_sells": to_int(tx.get("sells")),
        "base_price_usd": to_float(attrs.get("base_token_price_usd")),
    }
    return pool, snapshot


def store_pool(conn, pool, snapshot, seen_at, source):
    """Upsert the pool row; append a snapshot. Returns True if pool is new."""
    cur = conn.execute("SELECT 1 FROM pools WHERE address = ?",
                       (pool["address"],))
    is_new = cur.fetchone() is None
    if is_new:
        conn.execute(
            "INSERT INTO pools (address, base_token, quote_token, base_symbol,"
            " quote_symbol, name, dex_id, pool_created_at, first_seen_at,"
            " last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (pool["address"], pool["base_token"], pool["quote_token"],
             pool["base_symbol"], pool["quote_symbol"], pool["name"],
             pool["dex_id"], pool["pool_created_at"], seen_at, seen_at))
    else:
        conn.execute(
            "UPDATE pools SET last_seen_at = ?,"
            " base_symbol = COALESCE(base_symbol, ?),"
            " quote_symbol = COALESCE(quote_symbol, ?),"
            " name = COALESCE(name, ?), dex_id = COALESCE(dex_id, ?),"
            " pool_created_at = COALESCE(pool_created_at, ?)"
            " WHERE address = ?",
            (seen_at, pool["base_symbol"], pool["quote_symbol"], pool["name"],
             pool["dex_id"], pool["pool_created_at"], pool["address"]))
    conn.execute(
        "INSERT INTO snapshots (pool_address, snapshot_at, source,"
        " reserve_in_usd, volume_usd_h24, tx_h24_buys, tx_h24_sells,"
        " base_price_usd) VALUES (?,?,?,?,?,?,?,?)",
        (pool["address"], seen_at, source, snapshot["reserve_in_usd"],
         snapshot["volume_usd_h24"], snapshot["tx_h24_buys"],
         snapshot["tx_h24_sells"], snapshot["base_price_usd"]))
    return is_new

# --------------------------------------------------------------------------
# Poll cycle
# --------------------------------------------------------------------------

def fetch_page(path, page, mode):
    _, payload = api_get(path, {"page": page}, mode)
    items = payload.get("data") or []
    included_tokens = {}
    for inc in payload.get("included") or []:
        if inc.get("type") == "token":
            addr = strip_network(inc.get("id"))
            symbol = (inc.get("attributes") or {}).get("symbol")
            if addr and symbol:
                included_tokens[addr] = symbol
    return items, included_tokens


def run_cycle(conn, mode):
    """One polling cycle. Returns a summary dict."""
    started = utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO poll_runs (started_at, status) VALUES (?, 'running')",
        (started,)).lastrowid
    commit_retry(conn)

    seen = {}          # address -> (pool, snapshot, source); last write wins
    sources = {}       # address -> set of sources it appeared in
    status, note = "ok", ""
    try:
        plan = [("/api/v3/onchain/networks/solana/new_pools", p, "new_pools")
                for p in (1, 2, 3)]
        plan.append(("/api/v3/onchain/networks/solana/trending_pools", 1,
                     "trending_pools"))
        first_call = True
        for path, page, source in plan:
            if not first_call:
                time.sleep(SLEEP_BETWEEN_CALLS_S)
            first_call = False
            items, included_tokens = fetch_page(path, page, mode)
            for item in items:
                pool, snapshot = parse_pool(item, included_tokens)
                if not pool["address"]:
                    continue
                seen[pool["address"]] = (pool, snapshot)
                sources.setdefault(pool["address"], set()).add(source)
    except RateLimited as e:
        status, note = "rate_limited", ("HTTP 429 body: " + e.body)[:400]
    except ApiError as e:
        status = "api_error"
        note = (f"HTTP {e.status} body: " + str(e.body))[:400]
    except Exception as e:  # network etc. — record and end the cycle cleanly
        status, note = "error", (type(e).__name__ + ": " + str(e))[:400]

    new_added = 0
    snapshots_written = 0
    cycle_ts = utcnow_iso()
    for address, (pool, snapshot) in seen.items():
        source = "+".join(sorted(sources[address]))
        if store_pool(conn, pool, snapshot, cycle_ts, source):
            new_added += 1
        snapshots_written += 1

    # Revisit pass (step 20): re-read the watch / case / flagged pools
    # and a rotating slice of fading pools by address, so pools the
    # feeds have dropped keep gaining readings. Failure-isolated both
    # ways: it runs only after a successful sweep (never pokes an API
    # that just failed), and any failure inside it is recorded in the
    # run note without changing the cycle's status or exit code.
    revisit_summary = None
    if status == "ok":
        try:
            import revisit
            revisit_summary = revisit.run_revisit(conn, mode,
                                                  skip=set(seen))
            rnote = (f"revisit: {revisit_summary['ok']} ok,"
                     f" {revisit_summary['gone']} gone,"
                     f" {revisit_summary['errors']} err,"
                     f" {revisit_summary['calls']} calls")
            if revisit_summary["stopped"]:
                rnote += f" stopped={revisit_summary['stopped']}"
            note = (note + "; " if note else "") + rnote
        except Exception as e:  # isolation: never break the cycle
            note = ((note + "; " if note else "")
                    + "revisit failed: "
                    + (type(e).__name__ + ": " + str(e))[:200])

    conn.execute(
        "UPDATE poll_runs SET finished_at = ?, status = ?, note = ?"
        " WHERE id = ?",
        (utcnow_iso(), status, note, run_id))
    commit_retry(conn)

    return {
        "started_at": started,
        "auth_mode": mode,
        "status": status,
        "note": note,
        "pools_seen": len(seen),
        "new_pools_added": new_added,
        "snapshots_written": snapshots_written,
        "revisit": revisit_summary,
    }


def print_summary(summary):
    print(f"cycle started (UTC): {summary['started_at']}")
    print(f"auth mode:           {summary['auth_mode']}")
    print(f"status:              {summary['status']}")
    if summary["note"]:
        print(f"note:                {summary['note']}")
    print(f"pools seen:          {summary['pools_seen']}")
    print(f"new pools added:     {summary['new_pools_added']}")
    print(f"snapshots written:   {summary['snapshots_written']}")
    rev = summary.get("revisit")
    if rev:
        print(f"revisit:             {rev['ok']} ok, {rev['gone']} gone,"
              f" {rev['errors']} errors, {rev['calls']} calls,"
              f" {rev['targets']} targets")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Detective Token poller")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="run a single polling cycle")
    loop_p = sub.add_parser("loop", help="repeat polling cycles")
    loop_p.add_argument("--interval-min", type=float, default=30.0)
    args = parser.parse_args(argv)

    mode = auth_mode()
    conn = open_db()
    try:
        if args.command == "once":
            summary = run_cycle(conn, mode)
            print_summary(summary)
            return 0 if summary["status"] == "ok" else 1
        while True:
            summary = run_cycle(conn, mode)
            print_summary(summary)
            print(f"sleeping {args.interval_min} min...\n", flush=True)
            time.sleep(args.interval_min * 60)
    except KeyboardInterrupt:
        print("interrupted, exiting")
        return 130
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
