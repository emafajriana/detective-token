#!/usr/bin/env python3
"""Detective Token — death / resurrection detection (step 2).

Two legs, because our own archive is only hours old:

  Leg A (own snapshots) reads the time series the poller has stored in
  the snapshots table and classifies every tracked pool as active,
  fading or dead. Death here means a *sustained* collapse — several
  consecutive quiet polls spanning real time — never a single quiet
  poll. What this leg can see today is limited: most pools have one
  snapshot, and a pool with one quiet snapshot is "fading", not dead.
  As the archive grows this leg becomes the primary detector.

  Leg B (OHLCV history) asks the CoinGecko onchain API for daily OHLCV
  candles of the oldest pools we track. A pool that traded for real,
  then went near-zero for days, then trades again is a resurrection
  with a full paper trail — this is the leg that can find real cases
  while our own archive is young. It only sees the candle window the
  API returns (100 daily candles), and only for pools old enough to
  have a history worth reading.

  Step 3 widens leg B's candidate intake. Step 2 could only check
  pools the poller had already archived, and the poller's intake
  (new_pools + trending_pools) almost never surfaces old, quiet
  pools — corpses don't trend. Before the OHLCV checks, an intake
  step now walks the token-level pool lists of the oldest tokens we
  know (GET /onchain/networks/solana/tokens/<token>/pools) and
  records every pool aged >= HIST_MIN_AGE_DAYS that the archive has
  never seen into a history_candidates table; leg B then checks
  those alongside the archive pools. (The general /pools listing was
  tested as an alternative source and rejected: it only sorts by
  24h volume descending, and even page 30's quietest pool still did
  ~$86k of volume in 24h — the firehose never reaches the graveyard
  within any sane page budget. See BUILD-STEP3.md.)

Results are persisted in two new tables (pool_states, cases) in the
same SQLite database the poller writes. The poller's tables are never
altered. Every case row carries its evidence as JSON: the numbers
before/after, the timestamps, and the endpoint the numbers came from.
No case without evidence.

Auth is inherited from poller.py (same GRAVEYARD_AUTH switch, same
api_get, same politeness: sleeps between calls, clean stop on 429).

Usage:
  python3 detect.py once

Standard library only.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (auth, api_get, open_db, exceptions)

# ---------------------------------------------------------------------------
# Thresholds — leg A (own snapshots; polls land roughly every 30 minutes,
# snapshot volume/tx figures are trailing-24h values at poll time)
# ---------------------------------------------------------------------------

# A snapshot counts as ACTIVE when the pool did at least this much
# trailing-24h volume, or this many trades: real trading happened.
SNAP_ACTIVE_VOLUME_USD = 100.0
SNAP_ACTIVE_TX = 20

# A snapshot counts as QUIET when trailing-24h volume and trades are
# both under these: for practical purposes nothing traded.
SNAP_QUIET_VOLUME_USD = 10.0
SNAP_QUIET_TX = 3

# Death must be sustained: at least this many consecutive quiet
# snapshots, spanning at least this many minutes, so one quiet
# half-hour (or one missed poll) can never mark a pool dead.
DEAD_MIN_CONSEC_SNAPSHOTS = 4
DEAD_MIN_SPAN_MIN = 90

# ...and the reserve left in the pool at the end of the quiet run must
# be under this. Above it, enough liquidity remains that a single
# buyer can restart trading; we do not write the pool off yet.
DEAD_MAX_RESERVE_USD = 1000.0

# ---------------------------------------------------------------------------
# Thresholds — leg B (CoinGecko daily OHLCV history)
# ---------------------------------------------------------------------------

# Only pools at least this old are worth a history call: younger pools
# cannot show a multi-day death in daily candles yet.
HIST_MIN_AGE_DAYS = 7

# Hard cap on history calls per run, oldest pools first. Keeps a run
# far below the shared Analyst key's limits (500 RPM / 500k a month).
# Step 15 raised the leg-B caps (30 -> 60 here, 30 -> 150 for intake
# candidates, 20 -> 40 seed tokens) on measured usage: a saturated
# old-cap run cost 118 calls (60 intake + 58 OHLCV); the poller costs
# 4 calls/cycle. Worst case at the new caps is 330 calls per detect
# run; at the detector cron's ~12 runs/day plus the poller that
# projects to ~125k calls/month — 25% of the 500k Analyst quota,
# half the 50% ceiling, with headroom for genealogy and manual runs.
HIST_MAX_POOLS = 60

# Daily candles requested per pool (the API's max useful window here).
HIST_CANDLES = 100

# A day with total volume under this is a dead day — for a pool that
# once traded thousands a day, under $100 is indistinguishable from 0.
HIST_QUIET_DAY_VOLUME_USD = 100.0

# A dead stretch must last at least this many consecutive days to
# count as a death: shorter gaps are quiet weekends, not funerals.
HIST_DEAD_STRETCH_DAYS = 5

# Before its dead stretch, the pool must have had at least one day at
# or above this volume: it genuinely lived. (Stops late first trades
# of stillborn pools from being misread as resurrections.)
HIST_LIVED_VOLUME_USD = 5000.0

# The revival day must reach this volume: a real return of trading,
# not a couple of dust trades on a corpse.
HIST_REVIVED_VOLUME_USD = 5000.0

OHLCV_PATH = "/api/v3/onchain/networks/solana/pools/{addr}/ohlcv/day"
SNAPSHOT_SOURCE = "local snapshots table (poller, CoinGecko new_pools + trending_pools)"

# ---------------------------------------------------------------------------
# Step 3 — widening leg B's candidate intake (token-level pool lists)
# ---------------------------------------------------------------------------

# Seed tokens per intake run: the oldest base tokens in the archive
# (by their earliest pool). Their *other* pools — on other DEXes,
# created long ago, never trending — are the candidates step 2 missed.
CANDIDATE_SEED_TOKENS = 40

# Pages of a token's pool list scanned per seed (20 pools per page).
CANDIDATE_TOKEN_PAGES = 3

# Extra OHLCV checks per run for intake-discovered pools, on top of
# the HIST_MAX_POOLS archive pools. Candidates are checked in
# rotation — never-checked first, then least-recently checked, oldest
# first within each group — so the discovered backlog drains over
# successive runs instead of the same oldest few being re-checked
# forever (history_candidates.last_checked_at tracks this).
HIST_MAX_NEW_POOLS = 150

TOKEN_POOLS_PATH = "/api/v3/onchain/networks/solana/tokens/{token}/pools"

# Quote staples are never seeds: their pool lists are effectively the
# whole network's top pools (wrapped SOL alone has thousands), all
# high-volume — the opposite of the graveyard population.
SEED_EXCLUDED_TOKENS = {
    "So11111111111111111111111111111111111111112",    # wrapped SOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}

# ---------------------------------------------------------------------------
# Storage — new tables only; poller tables are never altered.
# ---------------------------------------------------------------------------

DETECT_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_states (
    pool_address      TEXT PRIMARY KEY,
    state             TEXT NOT NULL,
    state_since       TEXT,
    computed_at       TEXT NOT NULL,
    snapshots_seen    INTEGER NOT NULL,
    span_hours        REAL,
    latest_volume_usd REAL,
    latest_reserve_usd REAL,
    latest_tx_h24     INTEGER,
    peak_volume_usd   REAL,
    ever_active       INTEGER NOT NULL DEFAULT 0,
    evidence_json     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_address TEXT NOT NULL,
    kind         TEXT NOT NULL,
    source       TEXT NOT NULL,
    detected_at  TEXT NOT NULL,
    dead_from    TEXT,
    dead_to      TEXT,
    revived_at   TEXT,
    dedup_key    TEXT NOT NULL UNIQUE,
    evidence_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_pool ON cases (pool_address);
CREATE TABLE IF NOT EXISTS detect_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS history_candidates (
    pool_address    TEXT PRIMARY KEY,
    pool_created_at TEXT,
    source          TEXT NOT NULL,
    discovered_at   TEXT NOT NULL,
    name            TEXT,
    dex_id          TEXT,
    base_token      TEXT,
    quote_token     TEXT,
    base_symbol     TEXT,
    quote_symbol    TEXT,
    last_checked_at TEXT
);
"""


def ensure_candidate_columns(conn):
    """history_candidates may already exist from an earlier run
    without the rotation column or the base/quote token columns;
    add any missing column in place."""
    cols = {r[1] for r in conn.execute(
        "PRAGMA table_info(history_candidates)")}
    if not cols:
        return
    for col in ("last_checked_at", "base_token", "quote_token"):
        if col not in cols:
            conn.execute("ALTER TABLE history_candidates"
                         f" ADD COLUMN {col} TEXT")
    poller.commit_retry(conn)


def parse_ts(text):
    """Parse the ISO timestamps we store ('...Z'); None on failure."""
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None


def fmt_ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def round2(value):
    return None if value is None else round(float(value), 2)

# ---------------------------------------------------------------------------
# Leg A — classify pools from our own snapshots
# ---------------------------------------------------------------------------

def snapshot_class(volume, tx_total):
    """Classify one snapshot: 'active', 'quiet', or 'fading' (between)."""
    volume = volume or 0.0
    tx_total = tx_total or 0
    if volume >= SNAP_ACTIVE_VOLUME_USD or tx_total >= SNAP_ACTIVE_TX:
        return "active"
    if volume < SNAP_QUIET_VOLUME_USD and tx_total < SNAP_QUIET_TX:
        return "quiet"
    return "fading"


def quiet_run_qualifies(run):
    """A run of consecutive quiet snapshots is a dead stretch only if it
    is sustained in count AND in wall-clock span, and the reserve left
    at the end of the run is dust. `run` is a list of snapshot dicts."""
    if len(run) < DEAD_MIN_CONSEC_SNAPSHOTS:
        return False
    span_min = (run[-1]["dt"] - run[0]["dt"]).total_seconds() / 60.0
    if span_min < DEAD_MIN_SPAN_MIN:
        return False
    reserve = run[-1]["reserve_in_usd"]
    if reserve is not None and reserve >= DEAD_MAX_RESERVE_USD:
        return False
    return True


def load_series(conn):
    """All snapshots grouped by pool, oldest first. Archive pools
    only: step 20's revisit pass also stores readings for case pools
    (which are not archive pools), and those readings must not mint
    snapshot-source states or duplicate cases here — leg B owns the
    case pools. On pre-step-20 data this filter changes nothing:
    every snapshot address was already an archive pool."""
    series = {}
    rows = conn.execute(
        "SELECT pool_address, snapshot_at, reserve_in_usd, volume_usd_h24,"
        " tx_h24_buys, tx_h24_sells FROM snapshots"
        " WHERE pool_address IN (SELECT address FROM pools)"
        " ORDER BY pool_address, snapshot_at, id")
    for addr, ts, reserve, volume, buys, sells in rows:
        dt = parse_ts(ts)
        if dt is None:
            continue
        tx_total = (buys or 0) + (sells or 0)
        series.setdefault(addr, []).append({
            "ts": ts, "dt": dt, "reserve_in_usd": reserve,
            "volume_usd_h24": volume, "tx_total": tx_total,
            "class": snapshot_class(volume, tx_total),
        })
    return series


def analyse_series(snaps):
    """Walk one pool's snapshots. Returns (state, state_since, events)
    where events are dicts describing death / resurrection stretches."""
    events = []
    i, n = 0, len(snaps)
    state, state_since = None, None
    seen_active = False
    while i < n:
        if snaps[i]["class"] == "quiet":
            j = i
            while j < n and snaps[j]["class"] == "quiet":
                j += 1
            run = snaps[i:j]
            if quiet_run_qualifies(run):
                dead_from, dead_to = run[0]["ts"], run[-1]["ts"]
                if seen_active:
                    events.append({
                        "kind": "death", "dead_from": dead_from,
                        "dead_to": dead_to, "revived_at": None,
                        "run": run, "was_active": True})
                if j < n and snaps[j]["class"] == "active":
                    events.append({
                        "kind": "resurrection", "dead_from": dead_from,
                        "dead_to": dead_to, "revived_at": snaps[j]["ts"],
                        "run": run, "revival_snap": snaps[j],
                        "was_active": seen_active})
                    state, state_since = "active", snaps[j]["ts"]
                    seen_active = True
                else:
                    state, state_since = "dead", dead_from
                i = j
                continue
            # Quiet but not a proven dead stretch: pool is fading.
            state, state_since = "fading", run[0]["ts"]
            i = j
            continue
        cls = snaps[i]["class"]
        if cls == "active":
            seen_active = True
        if state != cls:
            state, state_since = cls, snaps[i]["ts"]
        i += 1
    return state, state_since, events


def run_leg_a(conn, detected_at):
    """Classify every pool from local snapshots; persist states + cases.
    Returns (state_counts, new_deaths, new_resurrections)."""
    series = load_series(conn)
    counts = {"active": 0, "fading": 0, "dead": 0}
    new_deaths = new_resurrections = 0
    for addr in sorted(series):
        snaps = series[addr]
        state, state_since, events = analyse_series(snaps)
        counts[state] = counts.get(state, 0) + 1
        latest = snaps[-1]
        peak_volume = max((s["volume_usd_h24"] or 0.0) for s in snaps)
        ever_active = any(s["class"] == "active" for s in snaps)
        span_hours = (snaps[-1]["dt"] - snaps[0]["dt"]).total_seconds() / 3600.0
        evidence = {
            "source": SNAPSHOT_SOURCE,
            "snapshots_seen": len(snaps),
            "span_hours": round(span_hours, 2),
            "first_snapshot_at": snaps[0]["ts"],
            "latest_snapshot_at": latest["ts"],
            "latest_volume_usd_h24": round2(latest["volume_usd_h24"]),
            "latest_reserve_usd": round2(latest["reserve_in_usd"]),
            "latest_tx_h24": latest["tx_total"],
            "peak_volume_usd_h24": round2(peak_volume),
            "ever_active": ever_active,
            "thresholds": {
                "active_volume_usd": SNAP_ACTIVE_VOLUME_USD,
                "active_tx": SNAP_ACTIVE_TX,
                "quiet_volume_usd": SNAP_QUIET_VOLUME_USD,
                "quiet_tx": SNAP_QUIET_TX,
                "dead_min_consec_snapshots": DEAD_MIN_CONSEC_SNAPSHOTS,
                "dead_min_span_min": DEAD_MIN_SPAN_MIN,
                "dead_max_reserve_usd": DEAD_MAX_RESERVE_USD,
            },
        }
        conn.execute(
            "INSERT INTO pool_states (pool_address, state, state_since,"
            " computed_at, snapshots_seen, span_hours, latest_volume_usd,"
            " latest_reserve_usd, latest_tx_h24, peak_volume_usd,"
            " ever_active, evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(pool_address) DO UPDATE SET state=excluded.state,"
            " state_since=excluded.state_since,"
            " computed_at=excluded.computed_at,"
            " snapshots_seen=excluded.snapshots_seen,"
            " span_hours=excluded.span_hours,"
            " latest_volume_usd=excluded.latest_volume_usd,"
            " latest_reserve_usd=excluded.latest_reserve_usd,"
            " latest_tx_h24=excluded.latest_tx_h24,"
            " peak_volume_usd=excluded.peak_volume_usd,"
            " ever_active=excluded.ever_active,"
            " evidence_json=excluded.evidence_json",
            (addr, state, state_since, detected_at, len(snaps),
             round(span_hours, 2), round2(latest["volume_usd_h24"]),
             round2(latest["reserve_in_usd"]), latest["tx_total"],
             round2(peak_volume), 1 if ever_active else 0,
             json.dumps(evidence, sort_keys=True)))
        for ev in events:
            run = ev["run"]
            ev_evidence = {
                "source": SNAPSHOT_SOURCE,
                "dead_from": ev["dead_from"], "dead_to": ev["dead_to"],
                "revived_at": ev["revived_at"],
                "quiet_snapshots_in_stretch": len(run),
                "stretch_span_hours": round(
                    (run[-1]["dt"] - run[0]["dt"]).total_seconds() / 3600.0, 2),
                "reserve_usd_at_stretch_end": round2(run[-1]["reserve_in_usd"]),
                "max_volume_usd_h24_in_stretch": round2(max(
                    (s["volume_usd_h24"] or 0.0) for s in run)),
                "pool_was_active_before": ev["was_active"],
            }
            if ev["kind"] == "resurrection":
                snap = ev["revival_snap"]
                ev_evidence["revival_volume_usd_h24"] = round2(
                    snap["volume_usd_h24"])
                ev_evidence["revival_reserve_usd"] = round2(
                    snap["reserve_in_usd"])
                ev_evidence["revival_tx_h24"] = snap["tx_total"]
            dedup = "|".join(["snapshots", addr, ev["kind"],
                              ev["dead_from"], ev["revived_at"] or ""])
            cur = conn.execute(
                "INSERT OR IGNORE INTO cases (pool_address, kind, source,"
                " detected_at, dead_from, dead_to, revived_at, dedup_key,"
                " evidence_json) VALUES (?,?,?,?,?,?,?,?,?)",
                (addr, ev["kind"], "snapshots", detected_at,
                 ev["dead_from"], ev["dead_to"], ev["revived_at"], dedup,
                 json.dumps(ev_evidence, sort_keys=True)))
            if cur.rowcount:
                if ev["kind"] == "death":
                    new_deaths += 1
                else:
                    new_resurrections += 1
    poller.commit_retry(conn)
    return counts, new_deaths, new_resurrections

# ---------------------------------------------------------------------------
# Leg B — resurrection / death patterns in CoinGecko daily OHLCV history
# ---------------------------------------------------------------------------

def pick_seed_tokens(conn, now):
    """Base tokens that already have at least one pool old enough for
    leg B, oldest first — the tokens whose *other* pools (other DEXes,
    created long ago, never seen by the poller) are worth discovering.
    Quote staples are excluded (see SEED_EXCLUDED_TOKENS)."""
    cutoff = now - timedelta(days=HIST_MIN_AGE_DAYS)
    rows = conn.execute(
        "SELECT base_token, MIN(pool_created_at) AS earliest FROM pools"
        " WHERE base_token IS NOT NULL AND pool_created_at IS NOT NULL"
        " GROUP BY base_token ORDER BY earliest ASC")
    seeds = []
    for token, earliest in rows:
        if token in SEED_EXCLUDED_TOKENS:
            continue
        earliest_dt = parse_ts(earliest)
        if earliest_dt is None or earliest_dt > cutoff:
            continue
        seeds.append(token)
        if len(seeds) >= CANDIDATE_SEED_TOKENS:
            break
    return seeds


def fetch_token_pools(token, page, mode):
    """One page of a token's pool list, parsed the way the poller
    parses listing pages (same included-token symbol resolution)."""
    _, payload = poller.api_get(
        TOKEN_POOLS_PATH.format(token=token), {"page": page}, mode)
    items = payload.get("data") or []
    included_tokens = {}
    for inc in payload.get("included") or []:
        if inc.get("type") == "token":
            addr = poller.strip_network(inc.get("id"))
            symbol = (inc.get("attributes") or {}).get("symbol")
            if addr and symbol:
                included_tokens[addr] = symbol
    return [poller.parse_pool(item, included_tokens)[0] for item in items]


def run_candidate_intake(conn, mode, detected_at):
    """Discover old pools the poller never saw, via token pool lists.

    For each seed token, pages through its pool list and records every
    pool that is at least HIST_MIN_AGE_DAYS old and unknown to both the
    archive and the candidates table into history_candidates. Stops
    cleanly on HTTP 429 (recorded in the stats), like the poller.
    Returns a stats dict.

    A token's pool list contains every pool TOUCHING that token —
    including pools where the seed is only the QUOTE asset. The
    source string records provenance only (which list surfaced the
    pool); the candidate's base/quote token addresses are recorded
    from the pool's own data (parse_pool's base_token / quote_token
    relationships), never assumed from the seed."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=HIST_MIN_AGE_DAYS)
    seeds = pick_seed_tokens(conn, now)
    known = {r[0] for r in conn.execute("SELECT address FROM pools")}
    known |= {r[0] for r in conn.execute(
        "SELECT pool_address FROM history_candidates")}
    stats = {"seeds": 0, "api_calls": 0, "pools_scanned": 0,
             "new_candidates": 0, "candidates_total": 0, "stop_note": ""}
    first_call = True
    for token in seeds:
        if stats["stop_note"]:
            break
        stats["seeds"] += 1
        for page in range(1, CANDIDATE_TOKEN_PAGES + 1):
            if not first_call:
                time.sleep(poller.SLEEP_BETWEEN_CALLS_S)
            first_call = False
            try:
                stats["api_calls"] += 1
                pools = fetch_token_pools(token, page, mode)
            except poller.RateLimited as e:
                stats["stop_note"] = ("HTTP 429 on candidate intake "
                                      f"after {stats['api_calls']} calls; "
                                      f"body: {e.body}")[:400]
                break
            except poller.ApiError as e:
                # One bad token must not kill the intake.
                print(f"  intake: token {token} page {page} skipped "
                      f"(HTTP {e.status})")
                break
            if not pools:
                break
            stats["pools_scanned"] += len(pools)
            for pool in pools:
                addr = pool["address"]
                if not addr or addr in known:
                    continue
                created_dt = parse_ts(pool["pool_created_at"])
                if created_dt is None or created_dt > cutoff:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO history_candidates"
                    " (pool_address, pool_created_at, source,"
                    " discovered_at, name, dex_id, base_token,"
                    " quote_token, base_symbol, quote_symbol)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (addr, pool["pool_created_at"],
                     f"token_pools:{token}", detected_at, pool["name"],
                     pool["dex_id"], pool["base_token"],
                     pool["quote_token"], pool["base_symbol"],
                     pool["quote_symbol"]))
                known.add(addr)
                stats["new_candidates"] += 1
            # Commit per page: a write transaction must never stay
            # open across the next page's API call (step 11).
            poller.commit_retry(conn)
    poller.commit_retry(conn)
    stats["candidates_total"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates").fetchone()[0]
    return stats


def pick_history_candidates(conn, now):
    """Pools old enough for daily candles to show a death, oldest first.
    Returns (address, pool_created_at, origin) triples: archive pools
    (origin 'archive', capped at HIST_MAX_POOLS), then intake-discovered
    candidates (origin = the intake source string, capped at
    HIST_MAX_NEW_POOLS), never the same pool twice."""
    rows = conn.execute(
        "SELECT address, pool_created_at FROM pools"
        " WHERE pool_created_at IS NOT NULL ORDER BY pool_created_at ASC")
    out, seen = [], set()
    for addr, created in rows:
        created_dt = parse_ts(created)
        if created_dt is None:
            continue
        if (now - created_dt) >= timedelta(days=HIST_MIN_AGE_DAYS):
            out.append((addr, created, "archive"))
            seen.add(addr)
        if len(out) >= HIST_MAX_POOLS:
            break
    extra = 0
    rows = conn.execute(
        "SELECT pool_address, pool_created_at, source"
        " FROM history_candidates"
        " ORDER BY (last_checked_at IS NOT NULL), last_checked_at,"
        " pool_created_at ASC")
    for addr, created, source in rows:
        if extra >= HIST_MAX_NEW_POOLS:
            break
        if addr in seen:
            continue
        created_dt = parse_ts(created)
        if created_dt is None:
            continue
        if (now - created_dt) >= timedelta(days=HIST_MIN_AGE_DAYS):
            out.append((addr, created, source))
            seen.add(addr)
            extra += 1
    return out


def analyse_candles(candles):
    """Walk daily candles (ascending, dicts with dt/volume). Emits events:
    a resurrection when a qualifying dead stretch is followed by a revival
    day; a death when a qualifying dead stretch runs to the last candle."""
    events = []
    lived_peak, lived_peak_day = 0.0, None
    stretch = []            # current run of quiet days (after having lived)
    for candle in candles:
        volume = candle["volume"] or 0.0
        if volume >= HIST_LIVED_VOLUME_USD and volume > lived_peak:
            lived_peak, lived_peak_day = volume, candle["ts"]
        if volume < HIST_QUIET_DAY_VOLUME_USD and lived_peak > 0.0:
            stretch.append(candle)
            continue
        if stretch:
            if (len(stretch) >= HIST_DEAD_STRETCH_DAYS
                    and volume >= HIST_REVIVED_VOLUME_USD):
                events.append({
                    "kind": "resurrection", "stretch": list(stretch),
                    "revived_at": candle["ts"],
                    "revival_volume": volume,
                    "lived_peak": lived_peak,
                    "lived_peak_day": lived_peak_day})
            stretch = []
        # A non-quiet day also refreshes the lived peak baseline.
        if volume >= HIST_LIVED_VOLUME_USD:
            lived_peak = max(lived_peak, volume)
    if len(stretch) >= HIST_DEAD_STRETCH_DAYS:
        events.append({
            "kind": "death", "stretch": list(stretch), "revived_at": None,
            "revival_volume": None, "lived_peak": lived_peak,
            "lived_peak_day": lived_peak_day})
    return events


def pool_base_identity(conn, addr):
    """The pool's ACTUAL base token (mint, symbol) as recorded in pool
    data: the archive pools row when the poller knows the pool, else
    the base_token / base_symbol the intake recorded from the pool's
    own CoinGecko relationships. (None, None) when neither source
    knows the base mint — callers must not guess one (e.g. from the
    candidate's seed token, which may be the pool's QUOTE asset)."""
    row = conn.execute(
        "SELECT base_token, base_symbol FROM pools WHERE address = ?",
        (addr,)).fetchone()
    if row and row[0]:
        return row[0], row[1]
    cols = {r[1] for r in conn.execute(
        "PRAGMA table_info(history_candidates)")}
    if "base_token" in cols:
        row = conn.execute(
            "SELECT base_token, base_symbol FROM history_candidates"
            " WHERE pool_address = ?", (addr,)).fetchone()
        if row and row[0]:
            return row[0], row[1]
    return None, None


def run_leg_b(conn, mode, detected_at):
    """Fetch daily OHLCV for the oldest pools; persist history cases.
    Returns (checked, api_calls, new_deaths, new_resurrections,
    stop_note, checked_candidates, skipped_unknown_base) where
    checked_candidates counts the pools that came from the step-3
    intake rather than the archive, and skipped_unknown_base counts
    case events NOT filed because the pool's actual base token could
    not be determined from pool data (a case is filed only under its
    pool's base token, never under the seed that surfaced the pool).
    Stops cleanly on HTTP 429, like the poller does."""
    now = datetime.now(timezone.utc)
    candidates = pick_history_candidates(conn, now)
    checked = api_calls = 0
    checked_candidates = 0
    new_deaths = new_resurrections = 0
    skipped_unknown_base = 0
    stop_note = ""
    for idx, (addr, created, origin) in enumerate(candidates):
        if idx:
            time.sleep(poller.SLEEP_BETWEEN_CALLS_S)
        path = OHLCV_PATH.format(addr=addr)
        try:
            api_calls += 1
            _, payload = poller.api_get(
                path, {"aggregate": 1, "limit": HIST_CANDLES,
                       "currency": "usd"}, mode)
        except poller.RateLimited as e:
            stop_note = ("HTTP 429 on leg B after "
                         f"{checked} pools; body: {e.body}")[:400]
            break
        except poller.ApiError as e:
            # One bad pool (e.g. no OHLCV for it) must not kill the leg.
            print(f"  leg B: {addr} skipped (HTTP {e.status})")
            continue
        checked += 1
        if origin != "archive":
            checked_candidates += 1
            conn.execute(
                "UPDATE history_candidates SET last_checked_at = ?"
                " WHERE pool_address = ?", (detected_at, addr))
            poller.commit_retry(conn)
        raw = ((payload.get("data") or {}).get("attributes") or {}
               ).get("ohlcv_list") or []
        candles = []
        for row in raw:
            if not row or len(row) < 6:
                continue
            dt = datetime.fromtimestamp(row[0], tz=timezone.utc)
            candles.append({"dt": dt, "ts": fmt_ts(dt),
                            "volume": poller.to_float(row[5])})
        candles.sort(key=lambda c: c["dt"])
        if not candles:
            continue
        endpoint = ("GET https://pro-api.coingecko.com" + path
                    + f"?aggregate=1&limit={HIST_CANDLES}&currency=usd")
        base_token, base_symbol = pool_base_identity(conn, addr)
        for ev in analyse_candles(candles):
            if base_token is None:
                skipped_unknown_base += 1
                print(f"  leg B: {addr} {ev['kind']} case skipped — "
                      "pool base token unknown (not recorded in pools "
                      "or history_candidates); refusing to file it "
                      "under the candidate seed token")
                continue
            stretch = ev["stretch"]
            dead_from, dead_to = stretch[0]["ts"], stretch[-1]["ts"]
            evidence = {
                "source": endpoint,
                "candidate_origin": origin,
                "base_token": base_token,
                "base_symbol": base_symbol,
                "pool_created_at": created,
                "candle_window": {"first": candles[0]["ts"],
                                  "last": candles[-1]["ts"],
                                  "days": len(candles)},
                "lived_peak_daily_volume_usd": round2(ev["lived_peak"]),
                "lived_peak_day": ev["lived_peak_day"],
                "dead_from": dead_from, "dead_to": dead_to,
                "dead_days": len(stretch),
                "max_daily_volume_usd_in_stretch": round2(max(
                    (c["volume"] or 0.0) for c in stretch)),
                "revived_at": ev["revived_at"],
                "revival_daily_volume_usd": round2(ev["revival_volume"]),
                "thresholds": {
                    "quiet_day_volume_usd": HIST_QUIET_DAY_VOLUME_USD,
                    "dead_stretch_days": HIST_DEAD_STRETCH_DAYS,
                    "lived_volume_usd": HIST_LIVED_VOLUME_USD,
                    "revived_volume_usd": HIST_REVIVED_VOLUME_USD,
                },
            }
            dedup = "|".join(["ohlcv_history", addr, ev["kind"],
                              dead_from, ev["revived_at"] or ""])
            cur = conn.execute(
                "INSERT OR IGNORE INTO cases (pool_address, kind, source,"
                " detected_at, dead_from, dead_to, revived_at, dedup_key,"
                " evidence_json) VALUES (?,?,?,?,?,?,?,?,?)",
                (addr, ev["kind"], "ohlcv_history", detected_at,
                 dead_from, dead_to, ev["revived_at"], dedup,
                 json.dumps(evidence, sort_keys=True)))
            if cur.rowcount:
                if ev["kind"] == "death":
                    new_deaths += 1
                else:
                    new_resurrections += 1
        # Commit per candidate: the write transaction must not stay
        # open across the next candidate's API call (step 11).
        poller.commit_retry(conn)
    poller.commit_retry(conn)
    return (checked, api_calls, new_deaths, new_resurrections, stop_note,
            checked_candidates, skipped_unknown_base)

# ---------------------------------------------------------------------------
# Run orchestration
# ---------------------------------------------------------------------------

def run_detect(conn, mode):
    started = poller.utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO detect_runs (started_at, status) VALUES (?, 'running')",
        (started,)).lastrowid
    poller.commit_retry(conn)
    status, note = "ok", ""
    counts, a_deaths, a_res = run_leg_a(conn, started)
    intake = run_candidate_intake(conn, mode, started)
    (checked, api_calls, b_deaths, b_res, stop_note,
     checked_candidates, b_skipped) = run_leg_b(conn, mode, started)
    stop_notes = [n for n in (intake["stop_note"], stop_note) if n]
    if stop_notes:
        status, note = "rate_limited", " | ".join(stop_notes)
    if b_skipped:
        skip_note = (f"skipped {b_skipped} leg-B case(s): pool base "
                     "token unknown, not filed under the seed token")
        note = " | ".join(n for n in (note, skip_note) if n)
    total_cases = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    total_res = conn.execute(
        "SELECT COUNT(*) FROM cases WHERE kind = 'resurrection'"
    ).fetchone()[0]
    conn.execute(
        "UPDATE detect_runs SET finished_at = ?, status = ?, note = ?"
        " WHERE id = ?",
        (poller.utcnow_iso(), status, note, run_id))
    poller.commit_retry(conn)
    return {
        "started_at": started, "auth_mode": mode, "status": status,
        "note": note, "counts": counts,
        "a_deaths": a_deaths, "a_res": a_res,
        "intake_seeds": intake["seeds"],
        "intake_calls": intake["api_calls"],
        "intake_scanned": intake["pools_scanned"],
        "intake_new": intake["new_candidates"],
        "candidates_total": intake["candidates_total"],
        "b_checked": checked, "api_calls": api_calls,
        "b_checked_candidates": checked_candidates,
        "b_deaths": b_deaths, "b_res": b_res,
        "b_skipped": b_skipped,
        "total_cases": total_cases, "total_res": total_res,
    }


def print_summary(s):
    print(f"detect started (UTC): {s['started_at']}")
    print(f"auth mode:            {s['auth_mode']}")
    print("leg A (own snapshots):")
    c = s["counts"]
    print(f"  pools classified:   {sum(c.values())} "
          f"(active {c.get('active', 0)}, fading {c.get('fading', 0)}, "
          f"dead {c.get('dead', 0)})")
    print(f"  new death cases:    {s['a_deaths']}")
    print(f"  new resurrections:  {s['a_res']}")
    print("leg B intake (token pool lists):")
    print(f"  seed tokens:        {s['intake_seeds']} "
          f"(API calls: {s['intake_calls']})")
    print(f"  pools scanned:      {s['intake_scanned']}")
    print(f"  new candidates:     {s['intake_new']} "
          f"(known total: {s['candidates_total']})")
    print("leg B (OHLCV history):")
    print(f"  pools checked:      {s['b_checked']} "
          f"(API calls: {s['api_calls']}; "
          f"from intake: {s['b_checked_candidates']})")
    print(f"  new death cases:    {s['b_deaths']}")
    print(f"  new resurrections:  {s['b_res']}")
    print(f"  cases skipped:      {s['b_skipped']} "
          "(pool base token unknown)")
    print(f"cases in DB total:    {s['total_cases']} "
          f"(resurrections: {s['total_res']})")
    print(f"status:               {s['status']}")
    if s["note"]:
        print(f"note:                 {s['note']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Detective Token detector")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="run both detection legs once")
    args = parser.parse_args(argv)

    mode = poller.auth_mode()
    conn = poller.open_db()
    try:
        conn.executescript(DETECT_SCHEMA)
        poller.commit_retry(conn)
        ensure_candidate_columns(conn)
        summary = run_detect(conn, mode)
        print_summary(summary)
        return 0 if summary["status"] == "ok" else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
