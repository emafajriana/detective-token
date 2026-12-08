#!/usr/bin/env python3
"""Detective Token — genealogy / "silsilah" (step 4, INVESTIGATE layer).

For every confirmed case in the detector's `cases` table this builds a
case file: who the pool was (base/quote token, symbols, DEX), when it
was born, what its birth looked like (first days of trading, from a
birth-window OHLCV fetch), how it lived (peak daily volume) and when it
died. Case files are persisted three ways: a `case_features` row, a
per-case JSON file under cases/, and — via the matcher below — family
groupings in `families` / `family_links`.

The matcher scores every pair of cases on shared signals (same base
token, same base symbol, same DEX, same quote, similar peak-volume
band, close birth dates, similar name style, similar early-volume
shape — and, since step 7, a shared creator wallet resolved on-chain
by devtrack.py, the one signal that alone proves a link). Pairs at
or above LINK_MIN_SCORE become links; connected components of links
with at least two members become "families" — candidate
serial-launcher clusters. The worked example in today's
data: three ANSEM pools (two Orca ANSEM/SOL, one Raydium-CLMM
ANSEM/USDC) share one base token and group into one family.

The birth-flag half of the locked scope also lives here:
`score_birth_match(birth_features, families)` scores a newborn pool's
birth features against known family signatures and flags ONLY on a
strong match (same base token as a dead family, or a high combined
signal score). It is importable and has a CLI (`birth-check`), but is
deliberately NOT wired into the poller cron in this step.

API use is modest and cached: one pool-detail call per case per run
(current reserve + token addresses), and one birth-window OHLCV call
per case EVER (the summary is cached in case_features and reused).
Auth is inherited from poller.py, exactly as in detect.py; the key
value is never printed or logged.

Usage:
  python3 genealogy.py once
  python3 genealogy.py birth-check <pool_address>

Standard library only.
"""
import argparse
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (auth, api_get, open_db, exceptions)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(REPO_DIR, "cases")

POOL_PATH = "/api/v3/onchain/networks/solana/pools/{addr}"
OHLCV_PATH = "/api/v3/onchain/networks/solana/pools/{addr}/ohlcv/day"

# Days of history fetched for a case's birth window (one API call,
# candles strictly before created_at + this many days).
BIRTH_WINDOW_DAYS = 100

# ---------------------------------------------------------------------------
# Family matching — signal weights. A link needs LINK_MIN_SCORE points.
# Same base token dominates: pools of one token are one family almost
# by definition. Everything else is corroboration.
# ---------------------------------------------------------------------------

W_SAME_BASE_TOKEN = 5.0
W_SAME_BASE_SYMBOL = 3.0
W_SAME_DEX = 1.0
W_SAME_QUOTE_SYMBOL = 1.0
W_SAME_PEAK_BAND = 1.0
W_ADJACENT_PEAK_BAND = 0.5
W_BIRTH_WITHIN_14D = 1.0
W_BIRTH_WITHIN_45D = 0.5
W_SAME_NAME_STYLE = 0.5
W_SIMILAR_EARLY_SHAPE = 1.0
LINK_MIN_SCORE = 4.0

# Creator-wallet signal (step 7, devtrack.py): two cases whose token
# or pool was created by the SAME wallet share a launcher with near
# certainty, so this signal alone clears LINK_MIN_SCORE. The evidence
# is asymmetric by design: DIFFERENT creator wallets add nothing and
# never subtract — serial launchers use many wallets, so different
# wallets do not prove different devs.
W_SAME_CREATOR = 6.0

# First-funder signal (step 21, fundtrack.py): two cases whose creator
# wallets were FIRST FUNDED by the same wallet share a funding source
# one hop up the chain. That is real corroboration — serial launchers
# who rotate creator wallets often fund them from one place — but it
# is weaker than a shared creator: first funders are frequently
# intermediaries (exchanges, launchpad infra, shared services), so a
# shared funder does NOT prove a shared dev. Weight 3.0 is chosen
# deliberately BELOW LINK_MIN_SCORE (4.0): this signal can never link
# two cases on its own; it only counts combined with at least one
# other (soft) signal. Same asymmetry as creators: different funders
# add nothing and never subtract.
W_SAME_FIRST_FUNDER = 3.0

# Hub guard for the funder signal: a first funder that funded MANY
# distinct creator wallets is an intermediary (exchange, launchpad
# funding wallet, shared service), not one dev's pot — the same
# false-family trap as high-degree creator wallets (cf. the Raydium
# launch-infra wallet among pool creators). Observed distribution
# when the signal was added (71 creator wallets, 63 funders): 59
# funders funded exactly 1 wallet, 3 funded exactly 2, and one —
# 5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9 — funded 6. Funders
# above this cap are excluded from the signal entirely.
FUNDER_HUB_MAX_WALLETS = 2

# Birth-flag: a newborn is flagged when it IS a known dead family's
# token (same base token), or its combined signal score against a
# family signature reaches this bar. Anything weaker is recorded in
# the score but does not raise a flag — the locked scope says flag
# ONLY on a strong match.
BIRTH_FLAG_MIN_SCORE = 4.0

GENEALOGY_SCHEMA = """
CREATE TABLE IF NOT EXISTS case_features (
    case_id       INTEGER PRIMARY KEY,
    pool_address  TEXT NOT NULL,
    computed_at   TEXT NOT NULL,
    features_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS family_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id_a   INTEGER NOT NULL,
    case_id_b   INTEGER NOT NULL,
    score       REAL NOT NULL,
    signals_json TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    UNIQUE (case_id_a, case_id_b)
);
CREATE TABLE IF NOT EXISTS families (
    family_id       TEXT PRIMARY KEY,
    member_case_ids TEXT NOT NULL,
    signature_json  TEXT NOT NULL,
    computed_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS genealogy_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    note        TEXT
);
"""


def parse_ts(text):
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


def volume_band(volume):
    """Log10 band label for a USD volume, e.g. 41245.17 -> '1e4-1e5'.
    Returns (band_index, label); (None, None) when unknown."""
    if volume is None or volume <= 0:
        return None, None
    idx = int(math.floor(math.log10(volume)))
    return idx, f"1e{idx}-1e{idx + 1}"


def name_style(symbol):
    """Coarse style class of a token symbol: casing + digit use."""
    if not symbol:
        return None
    if symbol.isupper():
        case = "upper"
    elif symbol.islower():
        case = "lower"
    else:
        case = "mixed"
    digits = "digits" if any(c.isdigit() for c in symbol) else "alpha"
    return f"{case}-{digits}-len{len(symbol)}"


def candidate_columns(conn):
    """Column names of history_candidates (empty set if the table does
    not exist yet). The base_token / quote_token columns were added
    after the first intake runs, so identity lookups must tolerate
    their absence on an un-migrated DB."""
    return {r[1] for r in conn.execute(
        "PRAGMA table_info(history_candidates)")}

# ---------------------------------------------------------------------------
# Feature extraction
# ---------------------------------------------------------------------------

def load_case_rows(conn):
    """Every case joined with whatever identity data we already hold:
    the archive pools row when the poller knows the pool, else the
    history_candidates row the intake recorded."""
    rows = []
    for row in conn.execute(
            "SELECT id, pool_address, kind, source, detected_at,"
            " dead_from, dead_to, revived_at, evidence_json"
            " FROM cases ORDER BY id"):
        case = dict(zip(
            ["id", "pool_address", "kind", "source", "detected_at",
             "dead_from", "dead_to", "revived_at", "evidence_json"], row))
        case["evidence"] = json.loads(case.pop("evidence_json"))
        addr = case["pool_address"]
        pool = conn.execute(
            "SELECT base_token, quote_token, base_symbol, quote_symbol,"
            " name, dex_id, pool_created_at FROM pools WHERE address = ?",
            (addr,)).fetchone()
        if pool:
            case["identity"] = dict(zip(
                ["base_token", "quote_token", "base_symbol",
                 "quote_symbol", "name", "dex_id", "pool_created_at"],
                pool))
            case["identity_source"] = "pools table (poller archive)"
        else:
            # The intake records the pool's OWN base/quote token
            # addresses (from the CoinGecko pool relationships) in
            # history_candidates. The candidate_origin seed token is
            # NEVER used as the base token: a token's pool list also
            # contains pools where that token is only the QUOTE asset,
            # and filing those under the seed misattributes the death
            # to the quote token. Unknown base mint stays None (the
            # pool-detail enrichment in build_features may still fill
            # it from the pool's own relationships).
            cols = candidate_columns(conn)
            bt = "base_token" if "base_token" in cols else "NULL"
            qt = "quote_token" if "quote_token" in cols else "NULL"
            cand = conn.execute(
                f"SELECT {bt}, {qt}, base_symbol, quote_symbol, name,"
                " dex_id, pool_created_at FROM history_candidates"
                " WHERE pool_address = ?", (addr,)).fetchone()
            case["identity"] = {
                "base_token": cand[0] if cand else None,
                "quote_token": cand[1] if cand else None,
                "base_symbol": cand[2] if cand else None,
                "quote_symbol": cand[3] if cand else None,
                "name": cand[4] if cand else None,
                "dex_id": cand[5] if cand else None,
                "pool_created_at": (cand[6] if cand else None)
                or case["evidence"].get("pool_created_at"),
            }
            case["identity_source"] = (
                "history_candidates table (detector intake); base/quote "
                "token from the pool's recorded base_token/quote_token")
        rows.append(case)
    return rows


def snapshot_birth_features(conn, addr):
    """Birth features from our own snapshots, when the poller saw the
    pool young: first reserve (the closest thing to an initial
    liquidity reading we hold) and first volume."""
    row = conn.execute(
        "SELECT snapshot_at, reserve_in_usd, volume_usd_h24"
        " FROM snapshots WHERE pool_address = ?"
        " ORDER BY snapshot_at, id LIMIT 1", (addr,)).fetchone()
    if not row:
        return None
    band_idx, band_label = volume_band(row[1])
    return {
        "first_snapshot_at": row[0],
        "first_reserve_usd": round2(row[1]),
        "first_reserve_band": band_label,
        "first_volume_usd_h24": round2(row[2]),
        "source": "snapshots table (poller, CoinGecko new_pools + "
                  "trending_pools)",
    }


def fetch_pool_detail(addr, mode):
    """One pool-detail call: current reserve + token addresses.
    Returns (detail_dict, endpoint) or (None, endpoint)."""
    path = POOL_PATH.format(addr=addr)
    endpoint = "GET https://pro-api.coingecko.com" + path
    _, payload = poller.api_get(path, {}, mode)
    data = payload.get("data") or {}
    attrs = data.get("attributes") or {}
    rels = data.get("relationships") or {}

    def rel_id(name):
        return poller.strip_network(
            ((rels.get(name) or {}).get("data") or {}).get("id"))

    return {
        "base_token": rel_id("base_token"),
        "quote_token": rel_id("quote_token"),
        "dex_id": rel_id("dex"),
        "reserve_in_usd_now": poller.to_float(attrs.get("reserve_in_usd")),
        "volume_usd_h24_now": poller.to_float(
            (attrs.get("volume_usd") or {}).get("h24")),
        "pool_created_at": attrs.get("pool_created_at"),
    }, endpoint


def fetch_birth_window(addr, created_dt, mode):
    """Daily candles for the pool's first BIRTH_WINDOW_DAYS: one call
    with before_timestamp = created + window (verified live: the API
    returns the candles strictly before that timestamp). Returns
    (candles ascending [{ts, volume}], endpoint)."""
    path = OHLCV_PATH.format(addr=addr)
    before = int((created_dt + timedelta(days=BIRTH_WINDOW_DAYS)).timestamp())
    endpoint = ("GET https://pro-api.coingecko.com" + path
                + f"?aggregate=1&limit=100&currency=usd"
                + f"&before_timestamp={before}")
    _, payload = poller.api_get(
        path, {"aggregate": 1, "limit": 100, "currency": "usd",
               "before_timestamp": before}, mode)
    raw = ((payload.get("data") or {}).get("attributes") or {}
           ).get("ohlcv_list") or []
    candles = []
    for row in raw:
        if not row or len(row) < 6:
            continue
        dt = datetime.fromtimestamp(row[0], tz=timezone.utc)
        candles.append({"ts": fmt_ts(dt), "dt": dt,
                        "volume": poller.to_float(row[5])})
    candles.sort(key=lambda c: c["dt"])
    return candles, endpoint


def summarise_birth_window(candles, created_dt):
    """Early-volume shape from the birth-window candles: how fast it
    started, how front-loaded the first month was, when it peaked."""
    if not candles:
        return None
    vols = [(c["volume"] or 0.0) for c in candles]
    first7 = vols[:7]
    first30 = vols[:30]
    peak_idx = max(range(len(vols)), key=lambda i: vols[i])
    sum7, sum30 = sum(first7), sum(first30)
    return {
        "window_days": len(candles),
        "window_first_day": candles[0]["ts"],
        "window_last_day": candles[-1]["ts"],
        "first_day_volume_usd": round2(vols[0]),
        "first_7d_total_volume_usd": round2(sum7),
        "first_7d_avg_daily_volume_usd": round2(sum7 / len(first7)),
        "front_load_ratio_7d_of_30d": (
            round(sum7 / sum30, 3) if sum30 > 0 else None),
        "peak_day_within_window": candles[peak_idx]["ts"],
        "peak_daily_volume_in_window_usd": round2(vols[peak_idx]),
        "days_from_birth_to_window_peak": (
            candles[peak_idx]["dt"] - created_dt).days
        if created_dt else None,
    }


def build_features(conn, case, mode, cached, stats):
    """Assemble one case's feature dict. `cached` is the previous
    case_features row (or None): the birth-window summary is reused
    from it so the OHLCV birth call happens once per case, ever."""
    ident = case["identity"]
    ev = case["evidence"]
    created_dt = parse_ts(ident.get("pool_created_at"))
    peak = ev.get("lived_peak_daily_volume_usd")
    peak_idx, peak_label = volume_band(peak)

    detail, detail_endpoint = None, None
    if mode != "none":
        try:
            stats["api_calls"] += 1
            detail, detail_endpoint = fetch_pool_detail(
                case["pool_address"], mode)
        except poller.RateLimited:
            stats["stop_note"] = "HTTP 429 during pool-detail enrichment"
            detail = None
        except poller.ApiError as e:
            print(f"  detail: {case['pool_address']} skipped "
                  f"(HTTP {e.status})")
            detail = None
        time.sleep(poller.SLEEP_BETWEEN_CALLS_S)
    if detail:
        # The pool-detail response carries the pool's OWN base/quote
        # token relationships — authoritative pool data — so it
        # overwrites any stored base/quote token, not just fills gaps.
        for key in ("base_token", "quote_token"):
            if detail.get(key):
                ident[key] = detail[key]
        for key in ("dex_id", "pool_created_at"):
            if not ident.get(key) and detail.get(key):
                ident[key] = detail[key]
        if created_dt is None:
            created_dt = parse_ts(ident.get("pool_created_at"))

    birth_window = (cached or {}).get("birth_window")
    birth_source = (cached or {}).get("birth_window_source")
    if birth_window is None and created_dt is not None and mode != "none" \
            and not stats["stop_note"]:
        try:
            stats["api_calls"] += 1
            candles, endpoint = fetch_birth_window(
                case["pool_address"], created_dt, mode)
            birth_window = summarise_birth_window(candles, created_dt)
            birth_source = endpoint
        except poller.RateLimited:
            stats["stop_note"] = "HTTP 429 during birth-window fetch"
        except poller.ApiError as e:
            print(f"  birth window: {case['pool_address']} skipped "
                  f"(HTTP {e.status})")
        time.sleep(poller.SLEEP_BETWEEN_CALLS_S)

    dead_from = parse_ts(case["dead_from"])
    features = {
        "case_id": case["id"],
        "pool_address": case["pool_address"],
        "kind": case["kind"],
        "identity": ident,
        "identity_source": case["identity_source"],
        "name_style": name_style(ident.get("base_symbol")),
        "birth": {
            "pool_created_at": ident.get("pool_created_at"),
            "created_hour_utc": created_dt.hour if created_dt else None,
            "created_weekday": (created_dt.strftime("%A")
                                if created_dt else None),
        },
        "birth_snapshot": snapshot_birth_features(conn,
                                                  case["pool_address"]),
        "birth_window": birth_window,
        "birth_window_source": birth_source,
        "life": {
            "peak_daily_volume_usd": peak,
            "peak_day": ev.get("lived_peak_day"),
            "peak_volume_band": peak_label,
            "peak_volume_band_index": peak_idx,
        },
        "death": {
            "dead_from": case["dead_from"],
            "dead_to": case["dead_to"],
            "dead_days": ev.get("dead_days"),
            "max_daily_volume_usd_in_stretch":
                ev.get("max_daily_volume_usd_in_stretch"),
            "revived_at": case["revived_at"],
            "revival_daily_volume_usd":
                ev.get("revival_daily_volume_usd"),
        },
        "pool_now": ({
            "reserve_in_usd": round2(detail["reserve_in_usd_now"]),
            "volume_usd_h24": round2(detail["volume_usd_h24_now"]),
            "source": detail_endpoint,
        } if detail else None),
        "detected_at": case["detected_at"],
        "case_source": ev.get("source"),
    }
    return features

# ---------------------------------------------------------------------------
# Family matching
# ---------------------------------------------------------------------------

def pair_score(a, b):
    """Score two case-feature dicts. Returns (score, [signal, ...])."""
    score, signals = 0.0, []
    ia, ib = a["identity"], b["identity"]
    if ia.get("base_token") and ia["base_token"] == ib.get("base_token"):
        score += W_SAME_BASE_TOKEN
        signals.append("same_base_token")
    elif ia.get("base_symbol") and ia["base_symbol"] == ib.get("base_symbol"):
        score += W_SAME_BASE_SYMBOL
        signals.append("same_base_symbol")
    if ia.get("dex_id") and ia["dex_id"] == ib.get("dex_id"):
        score += W_SAME_DEX
        signals.append("same_dex")
    if ia.get("quote_symbol") and ia["quote_symbol"] == ib.get("quote_symbol"):
        score += W_SAME_QUOTE_SYMBOL
        signals.append("same_quote_symbol")
    pa, pb = a["life"]["peak_volume_band_index"], b["life"]["peak_volume_band_index"]
    if pa is not None and pb is not None:
        if pa == pb:
            score += W_SAME_PEAK_BAND
            signals.append("same_peak_volume_band")
        elif abs(pa - pb) == 1:
            score += W_ADJACENT_PEAK_BAND
            signals.append("adjacent_peak_volume_band")
    da = parse_ts(a["birth"]["pool_created_at"])
    db = parse_ts(b["birth"]["pool_created_at"])
    if da and db:
        gap = abs((da - db).days)
        if gap <= 14:
            score += W_BIRTH_WITHIN_14D
            signals.append(f"births_{gap}d_apart")
        elif gap <= 45:
            score += W_BIRTH_WITHIN_45D
            signals.append(f"births_{gap}d_apart")
    if a["name_style"] and a["name_style"] == b["name_style"]:
        score += W_SAME_NAME_STYLE
        signals.append("same_name_style")
    fa = (a.get("birth_window") or {}).get("front_load_ratio_7d_of_30d")
    fb = (b.get("birth_window") or {}).get("front_load_ratio_7d_of_30d")
    if fa is not None and fb is not None and abs(fa - fb) <= 0.15:
        score += W_SIMILAR_EARLY_SHAPE
        signals.append("similar_early_volume_shape")
    # Creator wallets (devtrack.py, step 7): a shared resolved wallet
    # — token creator or pool creator, same-kind or cross-kind — is
    # the hardest signal we have. Different wallets add NOTHING here:
    # the asymmetry is mandatory (see W_SAME_CREATOR).
    ca, cb = a.get("creators") or {}, b.get("creators") or {}
    matched = []
    for kind_a, kind_b, label in (
            ("token_creator", "token_creator", "token_creator"),
            ("pool_creator", "pool_creator", "pool_creator"),
            ("token_creator", "pool_creator", "token_vs_pool_creator"),
            ("pool_creator", "token_creator", "pool_vs_token_creator")):
        wa, wb = ca.get(kind_a), cb.get(kind_b)
        if wa and wb and wa == wb:
            matched.append(label)
    if matched:
        score += W_SAME_CREATOR
        signals.append("same_creator_wallet:" + "+".join(matched))
    # First funders (fundtrack.py, step 21): the first funder of each
    # case's creator wallets, attached as feats["funders"]. A shared
    # funder is corroboration only — W_SAME_FIRST_FUNDER sits below
    # LINK_MIN_SCORE, so it can never create a link alone (see the
    # weight's comment). Different funders add nothing.
    fa_set = set(a.get("funders") or [])
    fb_set = set(b.get("funders") or [])
    if fa_set and fb_set and fa_set & fb_set:
        score += W_SAME_FIRST_FUNDER
        signals.append("same_first_funder")
    return score, signals


def group_families(links):
    """Connected components over the link pairs; components of >= 2
    cases are families. Returns [{member_case_ids, pairs}]."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _score, _signals in links:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for a, b, score, signals in links:
        groups.setdefault(find(a), []).append((a, b, score, signals))
    families = []
    for pairs in groups.values():
        members = sorted({c for pair in pairs for c in pair[:2]})
        if len(members) >= 2:
            families.append({"member_case_ids": members, "pairs": pairs})
    families.sort(key=lambda f: f["member_case_ids"])
    return families


def family_signature(family, by_id):
    """The shared-signal summary of one family: what its members have
    in common — this is what newborn pools are scored against."""
    members = [by_id[cid] for cid in family["member_case_ids"]]
    signal_counts = {}
    for _a, _b, _s, signals in family["pairs"]:
        for sig in signals:
            key = "births_close_together" if sig.startswith("births_") \
                else sig
            signal_counts[key] = signal_counts.get(key, 0) + 1
    base_tokens = {m["identity"].get("base_token") for m in members}
    base_tokens.discard(None)
    token_creators = sorted({(m.get("creators") or {}).get(
        "token_creator") for m in members} - {None})
    pool_creators = sorted({(m.get("creators") or {}).get(
        "pool_creator") for m in members} - {None})
    return {
        "member_count": len(members),
        "base_tokens": sorted(base_tokens),
        "token_creators": token_creators,
        "pool_creators": pool_creators,
        "creator_wallets": sorted(set(token_creators)
                                  | set(pool_creators)),
        "base_symbols": sorted({m["identity"].get("base_symbol")
                                for m in members} - {None}),
        "dex_ids": sorted({m["identity"].get("dex_id")
                           for m in members} - {None}),
        "quote_symbols": sorted({m["identity"].get("quote_symbol")
                                 for m in members} - {None}),
        "peak_volume_bands": sorted({m["life"]["peak_volume_band"]
                                     for m in members} - {None}),
        "name_styles": sorted({m["name_style"] for m in members} - {None}),
        "birth_span": {
            "earliest": min(m["birth"]["pool_created_at"] for m in members),
            "latest": max(m["birth"]["pool_created_at"] for m in members),
        },
        "link_signals": signal_counts,
    }

# ---------------------------------------------------------------------------
# Birth-flag — the locked scope's newborn check (NOT wired into poller)
# ---------------------------------------------------------------------------

def newborn_features(pool_row, first_snapshot=None, creator_wallets=None):
    """Build the birth-feature dict score_birth_match expects from a
    pools-table row (dict with base_token/base_symbol/quote_symbol/
    dex_id/pool_created_at) plus optionally the pool's first snapshot
    (dict with reserve_in_usd / volume_usd_h24) and any creator
    wallets resolved for the newborn (devtrack.py, step 7)."""
    feats = {
        "base_token": pool_row.get("base_token"),
        "base_symbol": pool_row.get("base_symbol"),
        "quote_symbol": pool_row.get("quote_symbol"),
        "dex_id": pool_row.get("dex_id"),
        "pool_created_at": pool_row.get("pool_created_at"),
        "name_style": name_style(pool_row.get("base_symbol")),
        "first_reserve_band": None,
        "front_load_ratio_7d_of_30d": None,
        "creator_wallets": list(creator_wallets or []),
    }
    if first_snapshot:
        _idx, label = volume_band(first_snapshot.get("reserve_in_usd"))
        feats["first_reserve_band"] = label
    return feats


def score_birth_match(birth, families):
    """Score one newborn's birth features against known families.

    `families` is a list of dicts {family_id, signature} as persisted
    in the families table. Returns {flagged, best_family_id,
    best_score, reasons}: flagged is True ONLY on a strong match —
    the newborn's base token belongs to a dead family, or the combined
    signal score reaches BIRTH_FLAG_MIN_SCORE. Weaker similarities are
    reported in the score but never raise the flag."""
    best = {"flagged": False, "best_family_id": None, "best_score": 0.0,
            "reasons": []}
    for fam in families:
        sig = fam["signature"]
        score, reasons = 0.0, []
        hard = False
        if birth.get("base_token") and \
                birth["base_token"] in sig.get("base_tokens", []):
            score += W_SAME_BASE_TOKEN
            reasons.append("base token belongs to this dead family")
            hard = True
        elif birth.get("base_symbol") and \
                birth["base_symbol"] in sig.get("base_symbols", []):
            score += W_SAME_BASE_SYMBOL
            reasons.append("same base symbol as family members")
        # Creator-wallet hard match (devtrack.py, step 7): a newborn
        # created by a wallet that created a family member was, with
        # near certainty, launched by the same dev. Asymmetric as
        # everywhere else: no overlap simply adds nothing.
        fam_creators = sig.get("creator_wallets", [])
        if fam_creators and any(
                w in fam_creators
                for w in birth.get("creator_wallets") or []):
            score += W_SAME_CREATOR
            reasons.append("creator wallet created a member of "
                           "this dead family")
            hard = True
        if birth.get("dex_id") and birth["dex_id"] in sig.get("dex_ids", []):
            score += W_SAME_DEX
            reasons.append("born on a DEX the family used")
        if birth.get("quote_symbol") and \
                birth["quote_symbol"] in sig.get("quote_symbols", []):
            score += W_SAME_QUOTE_SYMBOL
            reasons.append("same quote token as family members")
        if birth.get("name_style") and \
                birth["name_style"] in sig.get("name_styles", []):
            score += W_SAME_NAME_STYLE
            reasons.append("same symbol style as family members")
        if score > best["best_score"]:
            best = {"flagged": hard or score >= BIRTH_FLAG_MIN_SCORE,
                    "best_family_id": fam["family_id"],
                    "best_score": score, "reasons": reasons}
    return best

# ---------------------------------------------------------------------------
# Run orchestration
# ---------------------------------------------------------------------------

def load_families(conn):
    return [{"family_id": fid, "signature": json.loads(sig)}
            for fid, sig in conn.execute(
                "SELECT family_id, signature_json FROM families"
                " ORDER BY family_id")]


def run_genealogy(conn, mode):
    started = poller.utcnow_iso()
    run_id = conn.execute(
        "INSERT INTO genealogy_runs (started_at, status)"
        " VALUES (?, 'running')", (started,)).lastrowid
    conn.commit()
    stats = {"api_calls": 0, "stop_note": ""}
    status, note = "ok", ""

    cases = load_case_rows(conn)
    cached = {}
    for cid, fj in conn.execute(
            "SELECT case_id, features_json FROM case_features"):
        try:
            cached[cid] = json.loads(fj)
        except ValueError:
            pass

    # Creator wallets resolved by devtrack.py (step 7), attached to
    # each case's features so pair_score can use the signal and the
    # case files keep the field. Absent table = no creators known.
    creators_by_case = {}
    if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='case_creators'").fetchone():
        for row in conn.execute(
                "SELECT case_id, token_mint, token_creator,"
                " token_creator_method, token_creator_tx,"
                " pool_creator, pool_creator_method, pool_creator_tx,"
                " resolved_at FROM case_creators"):
            creators_by_case[row[0]] = dict(zip(
                ["case_id", "token_mint", "token_creator",
                 "token_creator_method", "token_creator_tx",
                 "pool_creator", "pool_creator_method",
                 "pool_creator_tx", "resolved_at"], row))

    # First funders resolved by fundtrack.py (step 21): map each
    # creator wallet to its first funder, then attach to each case
    # the funders of its two creator wallets. Absent table (or an
    # unresolved wallet) = no funder known for that case.
    funders_by_wallet = {}
    if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='creator_funders'").fetchone():
        raw_funders = {}
        for wallet, funder in conn.execute(
                "SELECT creator_wallet, first_funder"
                " FROM creator_funders"):
            if funder:
                raw_funders[wallet] = funder
        wallets_per_funder = {}
        for funder in raw_funders.values():
            wallets_per_funder[funder] = \
                wallets_per_funder.get(funder, 0) + 1
        funders_by_wallet = {
            wallet: funder for wallet, funder in raw_funders.items()
            if wallets_per_funder[funder] <= FUNDER_HUB_MAX_WALLETS}

    features = []
    for case in cases:
        feats = build_features(conn, case, mode, cached.get(case["id"]),
                               stats)
        feats["creators"] = creators_by_case.get(case["id"])
        case_funders = set()
        creators = feats["creators"] or {}
        for kind in ("token_creator", "pool_creator"):
            wallet = creators.get(kind)
            if wallet and wallet in funders_by_wallet:
                case_funders.add(funders_by_wallet[wallet])
        feats["funders"] = sorted(case_funders)
        features.append(feats)
        conn.execute(
            "INSERT INTO case_features (case_id, pool_address,"
            " computed_at, features_json) VALUES (?,?,?,?)"
            " ON CONFLICT(case_id) DO UPDATE SET"
            " pool_address=excluded.pool_address,"
            " computed_at=excluded.computed_at,"
            " features_json=excluded.features_json",
            (case["id"], case["pool_address"], started,
             json.dumps(feats, sort_keys=True)))
        # Commit per case: build_features may call the API for the
        # next case, and a write transaction must not stay open
        # across a network call (step 11).
        conn.commit()
    conn.commit()

    by_id = {f["case_id"]: f for f in features}
    links = []
    for i, a in enumerate(features):
        for b in features[i + 1:]:
            score, signals = pair_score(a, b)
            if score >= LINK_MIN_SCORE:
                links.append((a["case_id"], b["case_id"], score, signals))
    conn.execute("DELETE FROM family_links")
    conn.execute("DELETE FROM families")
    for a_id, b_id, score, signals in links:
        conn.execute(
            "INSERT INTO family_links (case_id_a, case_id_b, score,"
            " signals_json, computed_at) VALUES (?,?,?,?,?)",
            (a_id, b_id, score, json.dumps(signals), started))
    families = group_families(links)
    family_of = {}
    for idx, fam in enumerate(families, start=1):
        fam_id = f"FAM-{idx:03d}"
        fam["family_id"] = fam_id
        sig = family_signature(fam, by_id)
        fam["signature"] = sig
        for cid in fam["member_case_ids"]:
            family_of[cid] = fam_id
        conn.execute(
            "INSERT INTO families (family_id, member_case_ids,"
            " signature_json, computed_at) VALUES (?,?,?,?)",
            (fam_id, json.dumps(fam["member_case_ids"]),
             json.dumps(sig, sort_keys=True), started))
    conn.commit()

    os.makedirs(CASES_DIR, exist_ok=True)
    for feats in features:
        case_file = dict(feats)
        case_file["family_id"] = family_of.get(feats["case_id"])
        case_file["generated_at"] = started
        path = os.path.join(CASES_DIR, f"case-{feats['case_id']}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(case_file, fh, indent=2, sort_keys=True)
            fh.write("\n")

    if stats["stop_note"]:
        status, note = "rate_limited", stats["stop_note"]
    conn.execute(
        "UPDATE genealogy_runs SET finished_at = ?, status = ?, note = ?"
        " WHERE id = ?", (poller.utcnow_iso(), status, note, run_id))
    conn.commit()
    return {
        "started_at": started, "auth_mode": mode, "status": status,
        "note": note, "cases": len(features), "api_calls": stats["api_calls"],
        "links": len(links), "families": families,
    }


def print_summary(s):
    print(f"genealogy started (UTC): {s['started_at']}")
    print(f"auth mode:               {s['auth_mode']}")
    print(f"cases profiled:          {s['cases']}")
    print(f"API calls this run:      {s['api_calls']}")
    print(f"family links (>= {LINK_MIN_SCORE}):   {s['links']}")
    print(f"families found:          {len(s['families'])}")
    for fam in s["families"]:
        sig = fam["signature"]
        print(f"  {fam['family_id']}: cases {fam['member_case_ids']} "
              f"symbols={sig['base_symbols']} dexes={sig['dex_ids']} "
              f"births {sig['birth_span']['earliest'][:10]}.."
              f"{sig['birth_span']['latest'][:10]}")
    print(f"status:                  {s['status']}")
    if s["note"]:
        print(f"note:                    {s['note']}")


def cmd_birth_check(conn, address):
    row = conn.execute(
        "SELECT address, base_token, quote_token, base_symbol,"
        " quote_symbol, name, dex_id, pool_created_at FROM pools"
        " WHERE address = ?", (address,)).fetchone()
    if not row:
        print(f"pool {address} is not in the archive (pools table); "
              "birth-check scores pools the poller has recorded")
        return 1
    pool_row = dict(zip(
        ["address", "base_token", "quote_token", "base_symbol",
         "quote_symbol", "name", "dex_id", "pool_created_at"], row))
    snap = conn.execute(
        "SELECT reserve_in_usd, volume_usd_h24 FROM snapshots"
        " WHERE pool_address = ? ORDER BY snapshot_at, id LIMIT 1",
        (address,)).fetchone()
    first_snapshot = ({"reserve_in_usd": snap[0],
                       "volume_usd_h24": snap[1]} if snap else None)
    birth = newborn_features(pool_row, first_snapshot)
    # Creator resolution via the devtrack helpers (step 7): a newborn
    # whose creator wallet created a family member is a hard match.
    # Best-effort — an unresolved lookup just leaves the list empty.
    try:
        import devtrack
        client = devtrack.RpcClient(devtrack.rpc_url())
        pool_res = devtrack.resolve_pool_creator(client, address)
        if pool_res.get("wallet"):
            birth["creator_wallets"].append(pool_res["wallet"])
            print(f"creator:     pool created by {pool_res['wallet']}"
                  f" ({pool_res['method']})")
        else:
            print(f"creator:     pool creator {pool_res['status']}")
        if pool_row["base_token"]:
            tok_res = devtrack.resolve_token_creator(
                client, pool_row["base_token"])
            if tok_res.get("wallet"):
                birth["creator_wallets"].append(tok_res["wallet"])
                print(f"creator:     token created by "
                      f"{tok_res['wallet']} ({tok_res['method']})")
            else:
                print(f"creator:     token creator {tok_res['status']}")
    except Exception as e:  # RPC trouble must not break the check
        print(f"creator:     lookup skipped ({e})")
    families = load_families(conn)
    verdict = score_birth_match(birth, families)
    print(f"pool:        {address} "
          f"({pool_row['base_symbol']} / {pool_row['quote_symbol']}, "
          f"{pool_row['dex_id']}, created {pool_row['pool_created_at']})")
    print(f"families:    {len(families)} known")
    print(f"best match:  {verdict['best_family_id']} "
          f"(score {verdict['best_score']})")
    for reason in verdict["reasons"]:
        print(f"  - {reason}")
    print(f"FLAGGED:     {'YES — strong family match' if verdict['flagged'] else 'no'}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token genealogy")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="profile all cases and rebuild families")
    bc = sub.add_parser("birth-check",
                        help="score one archived pool's birth features "
                             "against known families")
    bc.add_argument("pool_address")
    args = parser.parse_args(argv)

    conn = poller.open_db()
    try:
        conn.executescript(GENEALOGY_SCHEMA)
        conn.commit()
        if args.command == "birth-check":
            return cmd_birth_check(conn, args.pool_address)
        mode = poller.auth_mode()
        summary = run_genealogy(conn, mode)
        print_summary(summary)
        return 0 if summary["status"] == "ok" else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
