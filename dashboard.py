#!/usr/bin/env python3
"""Detective Token — dashboard generator (step 6, demo surface).

Renders the project dashboard as one static, self-contained HTML
file: dashboard.html in the repo root. The design is Draft A —
"Graveyard" (dark theme, tombstone case cards, a dashed family
plot, a quiet resurrection watch), picked by Firli on 2026-12-05
from the three drafts in dashboard-drafts/.

Every number on the page is read from the local database at
generation time — nothing is hardcoded. The database is opened
READ-ONLY: the dashboard is a display surface and must never write
to the archive the patrol, detector and genealogy maintain. The
HTML carries its own CSS inline and makes zero external requests,
so it renders identically offline (the CoinGecko attribution in
the footer is plain text, as in brief.py / analysis.py).

Sections degrade honestly with the data: with zero resurrections
the watch still renders with its "not yet risen" verdict; the
analysis-headlines section appears only when analysis.py has
produced a file (the same guarded hook brief.py uses); a family
plot renders per family in the families table, or an explicit
"no family yet" note when there are none.

Step 13 adds a token CA search box: the page embeds ONE compact
record per pools-table row (completeness is the point — every
archived pool must be findable; fields are kept small instead)
plus a case overlay keyed by pool address, because the confirmed
case pools live in the detector's candidate set, not in pools.
The search itself is client-side JavaScript over that embedded
index — the page still makes zero external requests.

Step 14 turns the search into a pre-buy warning check. When a CA
misses the archive, the page can fall back to a live lookup through
a tiny Cloudflare Worker (worker/lookup-worker.js, outside this
repo) that holds the CoinGecko Pro key server-side — the key never
reaches the page — and returns the token, its pools and its
creator (dev) wallet. The fallback is OFF until LOOKUP_ENDPOINT
below is filled with the deployed Worker URL; with it empty the
page behaves exactly as in step 13. Either way, a result whose
token is a confirmed case / family member, or whose creator also
created a case token, renders a prominent warning banner; a live
token with a clean creator gets a neutral note that explicitly
says the clean record is NOT a safety guarantee. Searched tokens
are never written into the archive — the lookup is read-only.

Step 17 makes every case card (graves and risen alike) clickable:
it opens a detail panel for that case — full mint and pool
addresses, the stored life/death facts, the creator wallets with
blacklist/watchlist badges, the family members (clicking one swaps
the panel to that case) and a chart. The chart is an inline SVG
drawn at generation time from the key points the archive actually
stores for the case (first-day volume, birth-window peak, lifetime
peak, quiet-stretch maximum at death, revival day, latest reading).
The detector archives summary points, not a daily series — the
chart says so, and no series is fabricated. All panels are
pre-rendered into the page by this generator, so the 3-hourly
refresh keeps the feature with zero external requests.

Step 16 adds an "Early warning" section: poolcreators.py resolves
the creator wallets of the pools the detector currently calls
FADING (the pre-death population), and the section reports how
many are resolved, how many are FLAGGED (their token or pool
creator already created a confirmed death case — the blacklist
filter, aimed forward), and how many WATCHLIST devs stand behind
three or more fading tokens without being blacklisted. Fading is
not dead and a watchlist is not a blacklist; the copy says so.

Step 24 makes the search results and the Early Warning rows
clickable into the same detail overlay the cases use. A non-case
pool opens a generic panel: identity, venue, detector state, the
resolved creator wallets with their archive badges, the creator's
confirmed cases (chips that swap to that case's own panel), and a
LIVE daily chart — the panel asks the step-14 Worker for the
pool's daily OHLCV (a `?pool=` route added in this step) and
draws the volume series in the browser. Case pools in the search
keep opening their step-17 case panels. Until Firli redeploys the
Worker with the new route, the chart area degrades to a plain
"live chart unavailable" note and the rest of the panel works.
Each Early Warning row opens a panel with the fading pool's
identity, the dev wallet IN FULL (the rows print it in full too,
monospaced and wrapping) with a copy button, and the dev's
confirmed case list, each entry clicking through to that case's
panel.

Step 25 extends the live chart to the two remaining panel
types. Case panels gain a "Live chart — CoinGecko" section
BELOW the archived key-points chart, which stays untouched and
is now labeled "Death anatomy — archived summary points"; the
Early Warning flag panels gain the same live section for the
flagged pool. All panels share one loader (loadChartInto in the
search script, reached from openDetail via
ArchiveSearch.loadLiveChartInto): pre-rendered panels carry a
.livechart slot with the pool address in data-pool, and the
chart is fetched when the panel opens. The step-24 bar layout
also changed from time-proportional x positions to equal slots,
so a sparse series (a pool only days old) no longer pushes its
newest bar off the right edge of the chart.

Step 27 redesigns the live chart renderer to the approved
chart draft (Firli, 2026-12-09): closing price (line) and
volume (bars) move into two stacked panels sharing one date
axis instead of one overlaid plot; both panels gain compact
value labels and faint gridlines, and a pointer crosshair
(mouse + touch, no scroll interference) shows the day's date,
close and volume in a tooltip. The archived "Death anatomy"
summary chart in case panels is untouched.

Step 28 switches the live chart's timeframe from daily to
HOURLY (Firli, 2026-12-09: "tf 1h aj" — fetch-on-open stays,
only the timeframe changes). The loader asks the Worker for
`?pool=<addr>&tf=1h`; the Worker serves the hourly series and
echoes `tf` in its response. The renderer adapts to the
RESPONSE's tf: hourly payloads get date+hour axis ticks and
tooltips, and if the still-deployed old Worker answers with
daily data (no tf field), the chart renders with daily labels
exactly as before — the page never labels daily data hourly.
The Worker redeploy is Firli's manual step (same click-path
as step 24); until then the live chart honestly shows daily
data, and it flips to 1H automatically after the redeploy.

Step 26 ports the approved UI draft's cosmetics (Firli,
2026-12-09) into this generator: a moonlit graveyard hero —
a cratered full moon with its glow, stars, low fog, tombstone
silhouettes and the detective's red string — numbered section
heads, a numbers ledger with a state-proportion bar, and the
draft's noir palette and type hierarchy across every card,
row and panel. VISUAL ONLY: every section, embed and script
behaves exactly as in step 25. The page still makes zero
external requests — the scene is inline SVG/CSS and the
display type is a system font stack, no webfonts.

Usage:
  python3 dashboard.py once

Standard library only. No API calls.
"""
import argparse
import html
import json
import os
import random
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (DB_PATH, utcnow_iso)
import brief  # noqa: E402  (latest_analysis_headlines)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_PATH = os.path.join(REPO_DIR, "dashboard.html")
BANGKOK = timezone(timedelta(hours=7))

ATTRIBUTION = ("Data: CoinGecko API (onchain, Solana) — "
               "https://www.coingecko.com")

# The detector's quiet-day bar (detect.py; also stored in every
# case's evidence thresholds). The watch measures distance to it:
# a quiet pool back above it has a pulse.
QUIET_DAY_USD = 100.0
WATCH_LIMIT = 6  # closest quiet pools shown, as in Draft A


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


def money(value):
    if value is None:
        return "—"
    return f"${value:,.2f}"


def day(text):
    return text[:10] if text else "—"


def esc(value):
    return html.escape(str(value), quote=True)


def short_addr(address):
    if not address or len(address) <= 12:
        return address or "—"
    return f"{address[:6]}…{address[-4:]}"


def join_and(items):
    """['a'] -> 'a'; ['a','b'] -> 'a and b'; ['a','b','c'] ->
    'a, b and c' — the listing style Draft A uses."""
    items = [str(i) for i in items]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def band_range_label(bands):
    """Genealogy peak-volume bands ('1e4-1e5') as one compact range
    ('$10k–$1M'); None when the bands do not parse."""
    los, his = [], []
    for band in bands or []:
        try:
            lo_s, hi_s = band.split("-")
            los.append(float(lo_s))
            his.append(float(hi_s))
        except (ValueError, AttributeError):
            return None
    if not los:
        return None

    def compact(v):
        if v >= 1_000_000:
            return f"${v / 1_000_000:g}M"
        if v >= 1_000:
            return f"${v / 1_000:g}k"
        return f"${v:g}"

    return f"{compact(min(los))}–{compact(max(his))}"


def open_db_ro():
    """The archive, read-only: sqlite URI mode=ro, so this display
    tool can never create, migrate or write the database."""
    conn = sqlite3.connect(f"file:{poller.DB_PATH}?mode=ro",
                           uri=True)
    # The DB lives in WAL mode (set by poller.open_db), so this
    # reader runs alongside the writer via the -wal/-shm files;
    # busy_timeout is connection-local and still worth setting.
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def gather(conn, now_utc):
    """All numbers the dashboard prints, each read once from the DB."""
    g = {"generated_at": poller.utcnow_iso()}
    gen_dt = parse_ts(g["generated_at"]) or now_utc
    g["generated_local"] = gen_dt.astimezone(BANGKOK).strftime(
        "%Y-%m-%d %H:%M")
    g["pools_total"] = conn.execute(
        "SELECT COUNT(*) FROM pools").fetchone()[0]
    g["snapshots_total"] = conn.execute(
        "SELECT COUNT(*) FROM snapshots").fetchone()[0]
    g["candidates_total"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates").fetchone()[0]
    g["candidates_checked"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates"
        " WHERE last_checked_at IS NOT NULL").fetchone()[0]
    g["candidates_remaining"] = \
        g["candidates_total"] - g["candidates_checked"]
    g["latest_poll"] = conn.execute(
        "SELECT started_at, status FROM poll_runs ORDER BY id DESC"
        " LIMIT 1").fetchone()
    g["state_counts"] = {}
    g["states_computed_at"] = None
    try:
        for state, n in conn.execute(
                "SELECT state, COUNT(*) FROM pool_states"
                " GROUP BY state"):
            g["state_counts"][state] = n
        g["states_computed_at"] = conn.execute(
            "SELECT MAX(computed_at) FROM pool_states").fetchone()[0]
    except sqlite3.OperationalError:
        pass  # detector has not run yet on a fresh DB

    cases = []
    for row in conn.execute(
            "SELECT id, pool_address, kind, source, detected_at,"
            " dead_from, dead_to, revived_at, evidence_json FROM cases"
            " ORDER BY dead_from"):
        case = dict(zip(
            ["id", "pool_address", "kind", "source", "detected_at",
             "dead_from", "dead_to", "revived_at", "evidence"], row))
        case["evidence"] = json.loads(case["evidence"])
        ev = case["evidence"]
        feats_row = conn.execute(
            "SELECT features_json FROM case_features WHERE case_id = ?",
            (case["id"],)).fetchone()
        case["features"] = json.loads(feats_row[0]) if feats_row else {}
        ident = case["features"].get("identity") or {}
        case["name"] = ident.get("name")
        case["dex_id"] = ident.get("dex_id")
        if not case["name"] or not case["dex_id"]:
            fallback = conn.execute(
                "SELECT name, dex_id FROM history_candidates"
                " WHERE pool_address = ?",
                (case["pool_address"],)).fetchone() or conn.execute(
                "SELECT name, dex_id FROM pools WHERE address = ?",
                (case["pool_address"],)).fetchone()
            if fallback:
                case["name"] = case["name"] or fallback[0]
                case["dex_id"] = case["dex_id"] or fallback[1]
        case["name"] = case["name"] or case["pool_address"]
        case["birth"] = (ident.get("pool_created_at")
                          or ev.get("pool_created_at"))
        life = case["features"].get("life") or {}
        case["peak_volume"] = (life.get("peak_daily_volume_usd")
                               or ev.get("lived_peak_daily_volume_usd"))
        case["peak_day"] = (life.get("peak_day")
                            or ev.get("lived_peak_day"))
        death = case["features"].get("death") or {}
        case["dead_days"] = (death.get("dead_days")
                             if death.get("dead_days") is not None
                             else ev.get("dead_days"))
        case["quiet_max"] = (
            death.get("max_daily_volume_usd_in_stretch")
            if death.get("max_daily_volume_usd_in_stretch") is not None
            else ev.get("max_daily_volume_usd_in_stretch"))
        thresholds = ev.get("thresholds") or {}
        case["floor"] = thresholds.get("quiet_day_volume_usd") \
            or QUIET_DAY_USD
        pool_now = case["features"].get("pool_now") or {}
        case["latest_volume"] = pool_now.get("volume_usd_h24")
        dead_dt = parse_ts(case["dead_from"])
        case["days_dead"] = (
            (gen_dt.date() - dead_dt.date()).days if dead_dt else None)
        # Step 17 detail data: identity extras, creators, and the
        # chart key points — every point a value the archive
        # actually stored for this case (see module docstring).
        case["mint"] = ident.get("base_token")
        case["quote_symbol"] = ident.get("quote_symbol")
        crow = conn.execute(
            "SELECT token_mint, token_creator, pool_creator"
            " FROM case_creators WHERE case_id = ?",
            (case["id"],)).fetchone()
        case["creators"] = (
            {"token_mint": crow[0], "token_creator": crow[1],
             "pool_creator": crow[2]} if crow else {})
        if not case["mint"]:
            case["mint"] = case["creators"].get("token_mint")
        bw = case["features"].get("birth_window") or {}
        pts = {}

        def add_point(date_text, value, label):
            if not date_text or value is None:
                return
            d = date_text[:10]
            if d in pts:
                if value > pts[d][0]:
                    pts[d] = (value, pts[d][1] + " · " + label)
            else:
                pts[d] = (float(value), label)

        add_point(bw.get("window_first_day"),
                  bw.get("first_day_volume_usd"), "first day")
        add_point(bw.get("peak_day_within_window"),
                  bw.get("peak_daily_volume_in_window_usd"),
                  "early peak")
        add_point(case["peak_day"], case["peak_volume"],
                  "lifetime peak")
        add_point(case["dead_from"], case["quiet_max"],
                  "death begins (quiet-stretch max)")
        add_point(case["revived_at"],
                  ev.get("revival_daily_volume_usd"), "revival day")
        add_point(case["dead_to"], case["latest_volume"],
                  "latest reading")
        case["chart_points"] = sorted(
            (d, v, lbl) for d, (v, lbl) in pts.items())
        cases.append(case)
    g["cases"] = cases
    g["deaths"] = [c for c in cases if c["kind"] == "death"]
    g["resurrections"] = [c for c in cases
                          if c["kind"] == "resurrection"]

    # Families: membership (for the tombstone tags), the plot
    # narrative inputs, and archive recurrence counts — the same
    # counts analysis.py computes (pools sharing a family base
    # token, and pools sharing only the symbol).
    g["families"] = []
    g["family_of"] = {}
    try:
        fam_rows = conn.execute(
            "SELECT family_id, member_case_ids, signature_json"
            " FROM families ORDER BY family_id").fetchall()
    except sqlite3.OperationalError:
        fam_rows = []
    by_id = {c["id"]: c for c in cases}
    for fid, members_json, sig_json in fam_rows:
        members = json.loads(members_json)
        sig = json.loads(sig_json)
        member_cases = [by_id[m] for m in members if m in by_id]
        member_addrs = [c["pool_address"] for c in member_cases]
        link_rows = conn.execute(
            "SELECT case_id_a, case_id_b, score, signals_json"
            " FROM family_links WHERE case_id_a IN"
            f" ({','.join('?' * len(members))}) AND case_id_b IN"
            f" ({','.join('?' * len(members))})"
            " ORDER BY score DESC", members + members).fetchall() \
            if members else []
        links = [{"a": a, "b": b, "score": s,
                  "signals": json.loads(sj or "[]")}
                 for a, b, s, sj in link_rows]
        scores = [l["score"] for l in links]
        tokens = sig.get("base_tokens") or []
        symbols = sig.get("base_symbols") or []
        token_hits = symbol_only_hits = 0
        if tokens:
            ph = ",".join("?" * len(tokens))
            token_hits = sum(
                1 for (addr,) in conn.execute(
                    f"SELECT address FROM pools WHERE base_token"
                    f" IN ({ph})", tokens)
                if addr not in member_addrs)
        if symbols:
            ph = ",".join("?" * len(symbols))
            token_set = set(tokens)
            symbol_only_hits = sum(
                1 for addr, tok in conn.execute(
                    f"SELECT address, base_token FROM pools"
                    f" WHERE base_symbol IN ({ph})", symbols)
                if addr not in member_addrs and tok not in token_set)
        g["families"].append({
            "family_id": fid, "members": members, "signature": sig,
            "member_cases": member_cases, "scores": scores,
            "links": links,
            "token_hits": token_hits,
            "symbol_only_hits": symbol_only_hits})
        for cid in members:
            g["family_of"][cid] = fid

    # Resurrection watch: classified quiet pools closest to the
    # floor (last stored readings), plus the loudest grave.
    # Step 19: each watch entry also carries everything its detail
    # panel prints — identity, mint, reserve, quiet-since, the
    # detector thresholds from its own evidence row, and the
    # pool's stored patrol snapshot series (the chart's only data;
    # most pools hold a single reading, which the panel says
    # plainly instead of drawing a chart).
    g["watch"] = []
    try:
        for row in conn.execute(
                "SELECT ps.pool_address, ps.state,"
                " ps.latest_volume_usd, ps.latest_reserve_usd,"
                " ps.state_since, ps.peak_volume_usd,"
                " ps.evidence_json, p.name, p.dex_id,"
                " p.base_token, p.pool_created_at"
                " FROM pool_states ps"
                " LEFT JOIN pools p ON p.address = ps.pool_address"
                " WHERE ps.state IN ('fading', 'dead')"
                " AND ps.latest_volume_usd IS NOT NULL"
                " ORDER BY ps.latest_volume_usd DESC LIMIT ?",
                (WATCH_LIMIT,)):
            (addr, state, vol, reserve, state_since, peak_vol,
             ev_json, pname, dex_id, mint, created) = row
            try:
                thresholds = (json.loads(ev_json or "{}")
                              .get("thresholds") or {})
            except ValueError:
                thresholds = {}
            series = []
            readings = 0
            for ts, svol in conn.execute(
                    "SELECT snapshot_at, volume_usd_h24"
                    " FROM snapshots WHERE pool_address = ?"
                    " ORDER BY snapshot_at, id", (addr,)):
                readings += 1
                if svol is not None:
                    series.append((ts, float(svol)))
            g["watch"].append({
                "pool_address": addr,
                "name": pname if pname else addr,
                "dex_id": dex_id,
                "mint": mint,
                "created": created,
                "state": state, "volume": vol,
                "reserve": reserve,
                "state_since": state_since,
                "quiet_label": quiet_label(state_since, gen_dt),
                "peak_volume": peak_vol,
                "thresholds": thresholds,
                "series": series,
                "readings": readings})
    except sqlite3.OperationalError:
        pass
    case_vols = [c for c in g["deaths"]
                 if c["latest_volume"] is not None]
    g["loudest_grave"] = max(
        case_vols, key=lambda c: c["latest_volume"], default=None)
    watched = [w["volume"] for w in g["watch"]] + [
        c["latest_volume"] for c in case_vols]
    g["watch_max"] = max(watched) if watched else None
    g["watch_any_above_floor"] = any(
        v >= QUIET_DAY_USD for v in watched)

    # ---- Early warning (step 16) ------------------------------
    # poolcreators.py resolves creators for the fading pools; a
    # fading pool is FLAGGED when its token or pool creator is
    # already tied to a confirmed case (blacklist table or
    # case_creators). Watchlist devs: non-blacklisted wallets
    # behind >= 3 distinct fading mints. Same definitions as
    # poolcreators.build_early_warning. Guarded like the other
    # optional tables: absent on a DB poolcreators has not
    # visited yet.
    g["early"] = None
    g["blacklist_wallets"] = set()
    g["watchlist_wallets"] = set()
    g["wallet_cases"] = {}
    try:
        death_wallets = {}
        for wallet, case_ids_json in conn.execute(
                "SELECT wallet, case_ids FROM blacklist"):
            entry = death_wallets.setdefault(
                wallet, {"in": set(), "case_ids": set()})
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
                entry = death_wallets.setdefault(
                    wallet, {"in": set(), "case_ids": set()})
                entry["in"].add("case_creators")
                entry["case_ids"].add(int(case_id))
        blacklist_wallets = {r[0] for r in conn.execute(
            "SELECT wallet FROM blacklist")}
        fading_now = {r[0] for r in conn.execute(
            "SELECT pool_address FROM pool_states"
            " WHERE state = 'fading'")}
        case_names = {c["id"]: c["name"] for c in cases}
        flagged = []
        by_creator = {}
        covered = 0
        for pool_addr, mint, tok_w, pool_w in conn.execute(
                "SELECT pool_address, token_mint, token_creator,"
                " pool_creator FROM pool_creators"
                " ORDER BY pool_address"):
            if pool_addr not in fading_now:
                continue
            covered += 1
            for wallet in {tok_w, pool_w} - {None}:
                by_creator.setdefault(wallet, set()).add(mint)
            ident = conn.execute(
                "SELECT name, base_symbol, quote_symbol, dex_id"
                " FROM pools WHERE address = ?",
                (pool_addr,)).fetchone()
            for wallet, role in ((tok_w, "token creator"),
                                 (pool_w, "pool creator")):
                if not wallet or wallet not in death_wallets:
                    continue
                hit = death_wallets[wallet]
                flagged.append({
                    "pool_address": pool_addr,
                    "name": ident[0] if ident else pool_addr,
                    "symbol": ident[1] if ident else None,
                    "quote": ident[2] if ident else None,
                    "dex": ident[3] if ident else None,
                    "state": "fading",
                    "wallet": wallet, "role": role,
                    "case_names": [case_names.get(
                                   c, "a token that already died")
                                   for c in
                                   sorted(hit["case_ids"])],
                })
        watchlist = [w for w, mints in by_creator.items()
                     if w not in blacklist_wallets
                     and len({m for m in mints if m}) >= 3]
        g["blacklist_wallets"] = set(blacklist_wallets)
        g["watchlist_wallets"] = set(watchlist)
        # Step 24: each flagged dev's confirmed cases, for the
        # Early Warning detail panels (symbol + dead-since per
        # case, clicking through to the case's own panel).
        case_by_id = {c["id"]: c for c in cases}
        g["wallet_cases"] = {}
        for wallet, hit in death_wallets.items():
            entries = []
            for cid in sorted(hit["case_ids"]):
                c = case_by_id.get(cid)
                if c is None:
                    continue
                entries.append({
                    "id": cid,
                    "name": case_names.get(
                        cid, "a token that already died"),
                    "symbol": (c["features"].get("identity")
                               or {}).get("base_symbol"),
                    "dead_from": (c["dead_from"] or "")[:10]
                                 or None,
                    "kind": c["kind"],
                })
            if entries:
                g["wallet_cases"][wallet] = entries
        g["early"] = {"resolved": covered, "flagged": flagged,
                      "flagged_pools": len({f["pool_address"]
                                             for f in flagged}),
                      "watchlist_devs": len(watchlist)}
    except sqlite3.OperationalError:
        pass  # poolcreators.py has not run on this DB yet

    # Analysis headlines, computed from the archive at
    # generation time (same figures analysis.py headlines, so
    # this section can never lag the stats section above it —
    # the file-based hook went stale between analysis runs).
    date_str = gen_dt.astimezone(BANGKOK).strftime("%Y-%m-%d")
    sc = g["state_counts"]
    classified = sum(sc.get(k, 0)
                     for k in ("active", "fading", "dead"))
    bullets = []
    if classified:
        bullets.append(
            f"Latest archive classification: "
            f"active {sc.get('active', 0):,}, "
            f"fading {sc.get('fading', 0):,}, "
            f"dead {sc.get('dead', 0):,} of {classified:,} "
            f"classified pools.")
    # Same peak bands as analysis.py peak_band().
    bands = [("< $10,000", 0, 10_000),
             ("$10,000\u2013$100,000", 10_000, 100_000),
             ("> $100,000", 100_000, float("inf"))]
    band_counts = [
        (label, sum(1 for c in g["deaths"]
                    if c["peak_volume"] is not None
                    and (c["peak_volume"] < hi if lo == 0 else
                         lo <= c["peak_volume"] <= hi
                         if hi != float("inf") else
                         c["peak_volume"] > lo)))
        for label, lo, hi in bands]
    if g["deaths"]:
        top_label, top_n = max(band_counts, key=lambda b: b[1])
        bullets.append(
            f"Of {len(g['deaths'])} confirmed deaths and "
            f"{len(g['resurrections'])} resurrections, the fullest "
            f"peak band is {top_label} ({top_n} cases).")
    if g["families"]:
        bullets.append(
            f"Known families: {len(g['families'])}; archived pools "
            f"outside the cases sharing a family base token: "
            f"{sum(f['token_hits'] for f in g['families'])} "
            f"(symbol only: "
            f"{sum(f['symbol_only_hits'] for f in g['families'])}). "
            f"These are counts, not per-pool flags.")
    if g["watch_max"] is not None:
        if g["watch_max"] >= QUIET_DAY_USD:
            bullets.append(
                f"Resurrection watch: the loudest quiet pool "
                f"traded {money(g['watch_max'])}/24h — back above "
                f"the {money(QUIET_DAY_USD)}/day death floor, "
                f"worth watching.")
        else:
            bullets.append(
                f"Resurrection watch: the loudest quiet pool "
                f"traded {money(g['watch_max'])}/24h — still under "
                f"the {money(QUIET_DAY_USD)}/day death floor.")
    if g["candidates_total"]:
        pct = (100.0 * g["candidates_checked"]
               / g["candidates_total"])
        bullets.append(
            f"History-candidate backlog: "
            f"{g['candidates_checked']:,} of "
            f"{g['candidates_total']:,} checked ({pct:.0f}%), "
            f"{g['candidates_remaining']:,} remaining.")
    g["analysis"] = (f"{date_str}.en.md", bullets) if bullets else None

    # ---- Token CA search index (step 13) ------------------------
    # One compact record per pools-table row: [pool address, base
    # mint, base symbol, quote symbol, dex, pool created date,
    # latest detector state]. Case facts ride in an overlay keyed
    # by pool address (the case pools are NOT in pools — they come
    # from the detector's history candidates), carrying everything
    # the search result card prints: kind, death/revival dates,
    # family, and the resolved creator wallets.
    g["search_pools"] = [
        list(row) for row in conn.execute(
            "SELECT p.address, p.base_token, p.base_symbol,"
            " p.quote_symbol, p.dex_id,"
            " substr(p.pool_created_at, 1, 10), s.state"
            " FROM pools p LEFT JOIN pool_states s"
            " ON s.pool_address = p.address"
            " ORDER BY p.base_token, p.address")]
    g["search_cases"] = {}
    for case in cases:
        crow = conn.execute(
            "SELECT token_mint, token_creator, pool_creator"
            " FROM case_creators WHERE case_id = ?",
            (case["id"],)).fetchone()
        ident = case["features"].get("identity") or {}
        g["search_cases"][case["pool_address"]] = {
            "id": case["id"],
            "k": case["kind"],
            "df": (case["dead_from"] or "")[:10] or None,
            "ra": (case["revived_at"] or "")[:10] or None,
            "f": g["family_of"].get(case["id"]),
            "m": (crow[0] if crow else None)
                 or ident.get("base_token"),
            "tc": crow[1] if crow else None,
            "pc": crow[2] if crow else None,
            "s": ident.get("base_symbol"),
            "q": ident.get("quote_symbol"),
            "d": case["dex_id"],
            "c": (case["birth"] or "")[:10] or None,
        }

    # ---- Creator warning data (step 22) -------------------------
    # Step 14's creator warning only fired on the live-lookup
    # path (archive misses): the search index carried no creator
    # wallets for non-case pools, so a tracked token whose
    # creator is a known serial deployer (e.g. Poppy, created by
    # the blacklisted CLAUDIA/ACTG dev) rendered with no warning
    # at all. Two blobs close the gap:
    #  * search_pool_creators: pool address -> [token creator,
    #    pool creator] for every tracked pool poolcreators.py
    #    has resolved, so an archive hit can name its creators.
    #  * creator_warn: wallet -> warning context for every
    #    wallet tied to a confirmed case (case_creators union
    #    blacklist — the same union the early-warning section
    #    uses): case count, death count, a family label, and
    #    example case symbols for the banner text.
    g["search_pool_creators"] = {}
    try:
        for pool_addr, tok_w, pool_w in conn.execute(
                "SELECT pool_address, token_creator, pool_creator"
                " FROM pool_creators"):
            if tok_w or pool_w:
                g["search_pool_creators"][pool_addr] = [tok_w, pool_w]
    except sqlite3.OperationalError:
        pass  # poolcreators.py has not run on this DB yet
    warn = {}
    try:
        for wallet, case_ids_json, fam_json in conn.execute(
                "SELECT wallet, case_ids, family_labels"
                " FROM blacklist"):
            entry = warn.setdefault(
                wallet, {"case_ids": set(), "families": []})
            try:
                entry["case_ids"].update(
                    int(c) for c in json.loads(case_ids_json))
            except ValueError:
                pass
            try:
                for fam in json.loads(fam_json):
                    if fam and fam not in entry["families"]:
                        entry["families"].append(fam)
            except ValueError:
                pass
    except sqlite3.OperationalError:
        pass  # blacklist.py has not run on this DB yet
    for case in cases:
        for wallet in (case["creators"].get("token_creator"),
                       case["creators"].get("pool_creator")):
            if not wallet:
                continue
            entry = warn.setdefault(
                wallet, {"case_ids": set(), "families": []})
            entry["case_ids"].add(case["id"])
            fam = g["family_of"].get(case["id"])
            if fam and fam not in entry["families"]:
                entry["families"].append(fam)
    kind_of = {c["id"]: c["kind"] for c in cases}
    symbol_of = {c["id"]: (c["features"].get("identity") or {}).get(
        "base_symbol") or c["name"] for c in cases}
    dead_from_of = {c["id"]: (c["dead_from"] or "")[:10] or None
                    for c in cases}
    g["creator_warn"] = {}
    for wallet, entry in warn.items():
        ids = sorted(entry["case_ids"])
        if not ids:
            continue
        symbols = []
        for cid in ids:
            sym = symbol_of.get(cid)
            if sym and sym not in symbols:
                symbols.append(sym)
        g["creator_warn"][wallet] = {
            "n": len(ids),
            "d": sum(1 for cid in ids
                     if kind_of.get(cid) == "death"),
            "f": entry["families"][0] if entry["families"] else None,
            "s": symbols[:3],
            # Step 24: the wallet's confirmed cases, compact —
            # the generic pool panel and the Early Warning panel
            # list them as entries that open the case's panel.
            "cl": [{"i": cid, "s": symbol_of.get(cid),
                    "d": dead_from_of.get(cid),
                    "k": kind_of.get(cid)} for cid in ids],
        }
    return g


CSS = """
:root {
  --bg:#070a08; --bg2:#0b100c; --panel:#10160f; --panel2:#141c13;
  --line:#263324; --line2:#34452f;
  --bone:#e9e6d8; --dim:#a9b3a0; --faint:#77836e;
  --acid:#9fe870; --acid-dim:#5f9e46;
  --amber:#f2c14e; --red:#e4573d; --red-deep:#8e2f22;
  --moon:#f4efdc; --radius:14px;
  --disp:"Oswald","Arial Narrow","Liberation Sans Narrow",Impact,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
}
* { box-sizing:border-box; }
html { scroll-behavior:smooth; }
body { margin:0; background:radial-gradient(1100px 520px at 85% -120px, #1a2a1c 0%, transparent 60%), radial-gradient(800px 500px at -10% 30%, #101a10 0%, transparent 55%), var(--bg); color:var(--bone); font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif; line-height:1.55; }
:focus-visible { outline:2px solid var(--acid); outline-offset:2px; }
.wrap { max-width:1120px; margin:0 auto; padding:20px 20px 72px; }

/* ---------- hero: the moonlit graveyard ---------- */
.hero { position:relative; overflow:hidden; border:1px solid var(--line2); border-radius:20px; min-height:340px; background:linear-gradient(180deg,#0a141f 0%,#0c1a16 46%,#0d1710 78%,#090f0a 100%); }
.stars { position:absolute; inset:0; pointer-events:none; }
.stars i { position:absolute; border-radius:50%; background:#e8ecd9; }
.moon { position:absolute; top:34px; right:56px; width:128px; height:128px; border-radius:50%; background:radial-gradient(circle at 34% 38%, rgba(160,155,130,.55) 0 9px, transparent 10px), radial-gradient(circle at 62% 58%, rgba(160,155,130,.5) 0 13px, transparent 14px), radial-gradient(circle at 48% 74%, rgba(160,155,130,.45) 0 7px, transparent 8px), radial-gradient(circle at 72% 30%, rgba(160,155,130,.4) 0 6px, transparent 7px), radial-gradient(circle at 38% 34%, #fffbe9 0%, var(--moon) 52%, #d9d2b4 100%); box-shadow:0 0 42px 10px rgba(244,239,220,.35), 0 0 130px 46px rgba(244,239,220,.16); }
.moon::after { content:""; position:absolute; left:-46px; right:-30px; bottom:16px; height:26px; border-radius:999px; background:rgba(16,26,28,.55); filter:blur(7px); }
.hero-ground { position:absolute; left:0; right:0; bottom:0; width:100%; height:118px; display:block; }
.fog { position:absolute; left:-6%; right:-6%; bottom:8px; height:64px; pointer-events:none; background:radial-gradient(46% 90% at 22% 70%, rgba(220,228,205,.16), transparent 70%), radial-gradient(52% 90% at 72% 60%, rgba(220,228,205,.13), transparent 70%); filter:blur(6px); }
.string { position:absolute; z-index:1; left:0; right:0; top:0; width:100%; height:100%; pointer-events:none; opacity:.8; }
.hero-inner { position:relative; z-index:2; padding:44px 44px 118px; max-width:720px; }
.case-tag { display:inline-flex; gap:8px; align-items:center; font-family:var(--mono); font-size:.75rem; letter-spacing:.16em; color:var(--acid); border:1px solid var(--line2); border-radius:999px; padding:5px 12px; background:rgba(7,10,8,.55); margin-bottom:18px; }
.case-tag .dot { width:7px; height:7px; border-radius:50%; background:var(--acid); box-shadow:0 0 8px var(--acid); flex:0 0 auto; }
.hero h1 { font-family:var(--disp); font-weight:700; text-transform:uppercase; font-size:clamp(44px,7.5vw,76px); line-height:.98; letter-spacing:.01em; margin:0 0 16px; color:var(--bone); text-shadow:0 2px 24px rgba(0,0,0,.6); }
.hero h1 .shift { color:var(--acid); }
.tagline { font-size:1.06rem; color:#cfd6c2; max-width:56ch; margin:0 0 22px; }
.layers { display:flex; flex-wrap:wrap; align-items:center; gap:8px; font-family:var(--mono); font-size:.78rem; letter-spacing:.18em; color:var(--dim); }
.layers span { border:1px solid var(--line2); border-radius:6px; padding:5px 10px; background:rgba(7,10,8,.55); }
.layers .arr { border:0; background:none; padding:0; color:var(--red); letter-spacing:0; }

/* ---------- sections ---------- */
section { margin-top:44px; }
.sec-head { display:flex; align-items:baseline; gap:14px; border-bottom:1px solid var(--line); padding-bottom:10px; margin-bottom:18px; }
.sec-head .no { font-family:var(--mono); color:var(--red); font-size:.82rem; letter-spacing:.1em; }
.sec-head .hint { margin-left:auto; color:var(--faint); font-size:.82rem; text-align:right; }
h2 { font-family:var(--disp); font-weight:600; text-transform:uppercase; letter-spacing:.04em; font-size:clamp(22px,3.4vw,30px); margin:0; color:var(--bone); }

/* ---------- tiles (early-warning stats) ---------- */
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-top:16px; }
.tile { background:var(--panel); border:1px solid var(--line); border-radius:var(--radius); padding:16px 18px; }
.tile-num { font-family:var(--disp); font-size:2rem; font-weight:600; line-height:1.1; color:var(--bone); }
.tile-label { font-family:var(--mono); color:var(--acid); font-size:.68rem; text-transform:uppercase; letter-spacing:.14em; margin-top:4px; }
.tile-sub { color:var(--faint); font-size:.82rem; margin-top:6px; }
.tiles.ew .tile:nth-child(2) .tile-num { color:var(--amber); }
.tiles.ew .tile:nth-child(2) .tile-label { color:var(--amber); }

/* ---------- numbers ledger ---------- */
.ledger { border:1px solid var(--line2); border-radius:var(--radius); overflow:hidden; background:var(--panel); }
.ledger-row { display:grid; grid-template-columns:1fr auto; gap:6px 18px; align-items:baseline; padding:16px 20px; border-bottom:1px solid var(--line); }
.ledger-row .what { color:var(--dim); font-size:.92rem; }
.ledger-row .what b { color:var(--bone); display:block; font-size:.98rem; }
.ledger-row .num { font-family:var(--disp); font-size:clamp(24px,4vw,34px); font-weight:600; text-align:right; overflow-wrap:anywhere; }
.ledger-row .num small { font-size:.95rem; color:var(--faint); font-family:var(--mono); }
.num .acid { color:var(--acid); } .num .amber { color:var(--amber); } .num .red { color:#ff9c85; }
.states { display:flex; height:10px; border-radius:6px; overflow:hidden; margin:4px 20px 18px; border:1px solid var(--line); }
.states i { display:block; }
.states .a { background:var(--acid-dim); } .states .f { background:var(--amber); } .states .d { background:var(--red-deep); }

/* ---------- grave cards ---------- */
.stones { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:14px; margin-top:18px; }
.stone { background:linear-gradient(180deg,#1a211a 0%,#12180f 70%); border:1px solid var(--line2); border-radius:120px 120px 12px 12px; padding:34px 20px 20px; text-align:center; box-shadow:0 6px 18px rgba(0,0,0,.45); position:relative; }
.stone::after { content:""; position:absolute; left:14px; right:14px; bottom:10px; height:8px; border-radius:50%; background:radial-gradient(50% 100% at 50% 50%, rgba(159,232,112,.14), transparent 70%); pointer-events:none; }
.rip { font-family:var(--mono); letter-spacing:.35em; font-size:.75rem; color:var(--faint); text-transform:uppercase; }
.stone .rip { font-size:.7rem; letter-spacing:.42em; margin-bottom:12px; }
.stone h3 { margin:.45rem 0 .1rem; color:var(--bone); font-family:var(--disp); font-weight:600; font-size:1.3rem; letter-spacing:.03em; }
.stone.risen { border-color:var(--acid-dim); background:linear-gradient(180deg,#1d2a17,#121a0f 70%); }
.stone.risen .rip { color:var(--acid); }
.famtag { background:var(--panel); color:var(--acid); border:1px solid var(--line2); border-radius:5px; padding:2px 8px; font-family:var(--mono); font-size:.68rem; letter-spacing:.12em; vertical-align:middle; }
.dates { color:var(--dim); font-family:var(--mono); font-size:.8rem; margin:.55rem 0 .7rem; }
.stone dl { margin:0; text-align:left; font-size:.88rem; }
.stone dt { color:var(--faint); font-family:var(--mono); font-size:.68rem; text-transform:uppercase; letter-spacing:.12em; margin-top:.5rem; }
.stone dd { margin:0; color:var(--bone); }
.dim { color:var(--faint); }
.addr { margin-top:.8rem; font-family:var(--mono); font-size:.75rem; color:var(--faint); }
.stone.clickable { cursor:pointer; }
.stone.clickable:hover, .stone.clickable:focus { border-color:var(--acid-dim); outline:none; }
.stone .hint { margin-top:.7rem; color:var(--acid); font-size:.8rem; font-weight:600; letter-spacing:.02em; }

/* ---------- family plots ---------- */
.plot { background:var(--panel); border:1px dashed var(--line2); border-radius:var(--radius); padding:26px 28px 22px; margin-bottom:20px; }
.plot h3 { margin:0 0 .55rem; color:var(--bone); font-family:var(--disp); font-weight:600; font-size:1.35rem; letter-spacing:.03em; line-height:1.4; }
.plot p { color:var(--dim); margin:.45rem 0; line-height:1.6; }
.famwhy { color:#cfd6c2; }
.famfacts { color:var(--dim); }
.famnote { color:var(--faint); font-size:.92rem; }
.plot .blocklabel { color:var(--faint); font-family:var(--mono); font-size:.7rem; text-transform:uppercase; letter-spacing:.14em; margin:18px 0 0; }
.plot .famchips { margin:10px 0 2px; gap:9px; }
.strength { display:grid; grid-template-columns:repeat(auto-fit,minmax(128px,1fr)); gap:10px; margin:10px 0 4px; }
.strength .cell { background:#0a0f0a; border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
.strength .num { font-family:var(--disp); font-size:1.3rem; font-weight:600; color:var(--bone); }
.strength .lab { color:var(--acid); font-family:var(--mono); font-size:.68rem; text-transform:uppercase; letter-spacing:.12em; margin-top:2px; }
.strength .sub { color:var(--faint); font-size:.78rem; margin-top:3px; line-height:1.45; }
.strongest { color:var(--dim); }
.plot details { margin-top:16px; border-top:1px dashed var(--line2); padding-top:12px; }
.plot summary { cursor:pointer; color:var(--acid); font-size:.9rem; }
.techlabel { color:var(--faint); font-family:var(--mono); font-size:.7rem; text-transform:uppercase; letter-spacing:.14em; margin:16px 0 0; }
.legend { margin:8px 0 4px; }
.legend .lrow { display:flex; gap:10px; margin:.35rem 0; color:var(--dim); font-size:.92rem; line-height:1.55; }
.legend .lband { flex:0 0 62px; color:var(--bone); font-weight:700; font-variant-numeric:tabular-nums; }
.scorebreak { margin:8px 0; max-width:560px; }
.scorebreak .row { display:flex; justify-content:space-between; gap:16px; padding:5px 0; border-bottom:1px solid var(--line); font-size:.92rem; color:var(--dim); }
.scorebreak .pts { color:#cfd6c2; font-variant-numeric:tabular-nums; white-space:nowrap; }
.scorebreak .total { font-weight:700; color:var(--bone); border-bottom:none; }
.scoregrid { display:flex; flex-wrap:wrap; gap:5px; margin:8px 0 4px; }
.scorecell { background:var(--panel2); border:1px solid var(--line); border-radius:5px; padding:1px 7px; font-family:var(--mono); font-size:.75rem; color:var(--dim); font-variant-numeric:tabular-nums; }

/* ---------- watch lists (early warning + resurrection watch) ---------- */
.watch { list-style:none; margin:14px 0 0; padding:0; }
.watch li { display:flex; justify-content:space-between; align-items:center; gap:12px; padding:14px 18px; border:1px solid var(--line); border-radius:10px; margin-bottom:10px; background:var(--panel); flex-wrap:wrap; }
.watch.warnlist li { border-left:3px solid var(--amber); }
.watch li.clickable { cursor:pointer; }
.watch li.clickable:hover, .watch li.clickable:focus { border-color:var(--line2); background:var(--panel2); outline:none; }
.wname { font-family:var(--disp); font-weight:600; font-size:1.1rem; letter-spacing:.03em; color:var(--bone); }
.whint { color:var(--acid); font-size:.82rem; font-weight:600; letter-spacing:.02em; }
.watch.warnlist .whint { color:var(--amber); }
.waddr { font-family:var(--mono); font-size:.8rem; color:var(--dim); word-break:break-all; overflow-wrap:anywhere; }
.wvol { color:var(--dim); font-variant-numeric:tabular-nums; font-size:.92rem; }

/* ---------- headlines ---------- */
.headlines { color:var(--dim); }
.headlines li { margin-bottom:.5rem; }

/* ---------- search ---------- */
.searchbox { margin-top:16px; background:var(--panel); border:1px solid var(--line2); border-radius:var(--radius); padding:10px; }
.searchbox input { width:100%; padding:12px 14px; background:#0a0f0a; border:1px solid var(--line); border-radius:9px; color:var(--bone); font-size:.92rem; font-family:var(--mono); }
.searchbox input::placeholder { color:var(--faint); }
.searchbox input:focus { outline:none; border-color:var(--acid-dim); }
#ca-results { margin-top:14px; }
.hit { background:linear-gradient(180deg,var(--panel2),var(--panel)); border:1px solid var(--line2); border-radius:var(--radius); padding:18px 20px; margin-bottom:12px; }
.hit h3 { margin:0 0 .3rem; color:var(--bone); font-family:var(--disp); font-weight:600; font-size:1.45rem; letter-spacing:.03em; }
.mintline { color:var(--dim); font-size:.88rem; }
.mintline details { display:inline-block; margin-left:6px; }
.mintline summary { cursor:pointer; color:var(--acid); font-size:.8rem; }
.mintline code { word-break:break-all; }
.mono { font-family:var(--mono); font-size:.82rem; }
.poollist { list-style:none; margin:10px 0 0; padding:0; }
.poollist li { padding:9px 8px; border-top:1px solid var(--line); border-radius:6px; }
.poollist li.clickable { cursor:pointer; }
.poollist li.clickable:hover, .poollist li.clickable:focus { background:var(--panel2); outline:none; }
.poolhint { color:var(--acid); font-size:.8rem; font-weight:600; letter-spacing:.02em; }
.badge { font-family:var(--mono); border-radius:5px; padding:3px 8px; font-size:.68rem; font-weight:600; letter-spacing:.14em; text-transform:uppercase; margin-left:6px; vertical-align:middle; }
.b-active { background:#22401a; color:var(--acid); }
.b-fading { background:#4a3a12; color:var(--amber); }
.b-dead { background:#4a1f16; color:#ff9c85; }
.b-risen { background:#22401a; color:var(--acid); border:1px solid var(--acid-dim); }
.b-none { background:#232823; color:var(--faint); }
.b-blacklist { background:#4a1f16; color:#ff9c85; border:1px solid var(--red-deep); }
.b-watchlist { background:#4a3a12; color:var(--amber); border:1px solid #6b5620; }
.casefacts { margin-top:6px; font-size:.86rem; color:var(--dim); }
.warnbanner { border-radius:var(--radius); padding:14px 18px; margin:0 0 14px; font-size:.95rem; line-height:1.5; border:1px solid; }
.warnbanner.red { background:rgba(228,87,61,.1); border-color:#6e3325; color:#f3c4b8; }
.warnbanner.amber { background:rgba(242,193,78,.09); border-color:#6b5620; color:#f0dca8; }
.warnbanner strong { letter-spacing:.03em; }
.neutralnote { margin-top:10px; font-size:.88rem; line-height:1.5; color:#cfe8c2; background:rgba(159,232,112,.06); border:1px solid #33512a; border-radius:12px; padding:12px 14px; }

/* ---------- footer ---------- */
footer { margin-top:52px; border-top:1px solid var(--line); padding:18px 0 30px; color:var(--faint); font-size:.85rem; }
footer .mono { font-size:.78rem; }
footer a { color:var(--dim); text-decoration:none; }
footer a:hover { text-decoration:underline; }

/* ---------- detail overlay & panels ---------- */
#detail-overlay { position:fixed; inset:0; background:rgba(4,6,4,.82); z-index:50; overflow-y:auto; padding:26px 14px 40px; }
#detail-overlay[hidden] { display:none; }
.detail-panel { max-width:680px; margin:0 auto; background:linear-gradient(180deg,var(--panel2),var(--panel)); border:1px solid var(--line2); border-radius:18px; padding:26px 28px 22px; box-shadow:0 12px 40px rgba(0,0,0,.6); }
.detail-panel[hidden] { display:none; }
.detail-panel h3 { margin:.2rem 0 .1rem; color:var(--bone); font-family:var(--disp); font-weight:600; font-size:1.6rem; letter-spacing:.03em; }
.detail-close { float:right; background:var(--panel); color:var(--bone); border:1px solid var(--line2); border-radius:9px; padding:6px 13px; cursor:pointer; font-size:.85rem; min-height:36px; }
.detail-close:hover { border-color:var(--acid-dim); color:var(--acid); }
.detail-panel dl { margin:0; font-size:.92rem; }
.detail-panel dt { color:var(--faint); font-family:var(--mono); font-size:.68rem; text-transform:uppercase; letter-spacing:.14em; margin-top:.6rem; }
.detail-panel dd { margin:0; color:var(--bone); }
.addrrow { font-family:var(--mono); font-size:.8rem; word-break:break-all; color:#cfd6c2; }
.copybtn { background:#1d2f16; color:var(--acid); border:1px solid var(--acid-dim); border-radius:7px; padding:2px 10px; margin-left:8px; cursor:pointer; font-family:var(--mono); font-size:.7rem; vertical-align:middle; }
.copybtn:hover { background:#263d1c; }
.chartbox { position:relative; margin-top:14px; background:#0a0f0a; border:1px solid var(--line); border-radius:12px; padding:14px 12px 8px; }
.chartbox svg { width:100%; height:auto; display:block; }
.chartcap { color:var(--faint); font-size:.8rem; margin:.45rem 2px .2rem; }
.chartbox svg.livesvg { touch-action:pan-y; cursor:crosshair; }
.chartlegend { display:flex; gap:16px; flex-wrap:wrap; font-family:var(--mono); font-size:.72rem; letter-spacing:.06em; color:var(--faint); margin:0 2px 8px; }
.chartlegend .cl-item { display:inline-flex; align-items:center; }
.chartlegend .sw-line { display:inline-block; width:20px; border-top:3px solid #f4efdc; border-radius:2px; margin-right:7px; }
.chartlegend .sw-bar { display:inline-block; width:11px; height:12px; background:#5f9e46; border-radius:1px; margin-right:7px; }
.charttip { position:absolute; z-index:5; pointer-events:none; background:#1b2115; border:1px solid #46543a; border-radius:8px; padding:8px 11px; font-family:var(--mono); font-size:.74rem; line-height:1.55; color:var(--dim); white-space:nowrap; box-shadow:0 8px 24px rgba(0,0,0,.55); }
.charttip .d { color:var(--bone); font-weight:700; }
.charttip b { color:var(--bone); }
.chartlabel { color:var(--acid); font-family:var(--mono); font-size:.72rem; letter-spacing:.16em; text-transform:uppercase; margin:16px 2px -8px; }
.famchips { margin-top:6px; display:flex; flex-wrap:wrap; gap:8px; }
.famchip { background:var(--panel); color:var(--dim); border:1px solid var(--line2); border-radius:999px; padding:6px 14px; cursor:pointer; font-family:var(--mono); font-size:.8rem; }
.famchip:hover { color:var(--bone); border-color:var(--acid-dim); }
.famchip.current { background:#22401a; color:var(--acid); border-color:var(--acid-dim); cursor:default; }


/* ---------- virtual scroll graves + per-case page ---------- */
.vbox { height:480px; overflow-y:auto; border:1px solid var(--line2); border-radius:14px; background:rgba(0,0,0,.25); position:relative; margin-top:18px; }
.vinner { position:relative; }
.vrow { position:absolute; left:0; right:0; display:flex; gap:14px; align-items:center; padding:0 18px; border-bottom:1px solid var(--line); font-family:var(--mono); font-size:.85rem; color:var(--dim); cursor:pointer; overflow:hidden; white-space:nowrap; }
.vrow:hover, .vrow:focus { background:var(--panel2); outline:none; }
.vrow b { font-family:var(--disp); font-size:17px; color:var(--bone); text-transform:uppercase; letter-spacing:.03em; }
.vrow .vname { min-width:170px; overflow:hidden; text-overflow:ellipsis; }
.vstat { font-family:var(--mono); color:var(--acid); font-size:.8rem; margin-top:8px; }
.case-top { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:10px; }
.case-top a { color:var(--acid); text-decoration:none; font-size:.9rem; }
.case-url { font-family:var(--mono); font-size:.78rem; color:var(--faint); word-break:break-all; }
.case-hero { display:grid; grid-template-columns:240px 1fr; gap:20px; margin:16px 0; }
.case-tomb { background:linear-gradient(180deg,#1a2418,#10160f); border:1px solid var(--line2); border-radius:120px 120px 14px 14px; text-align:center; padding:40px 18px 24px; }
.case-tomb h4 { font-family:var(--disp); font-size:1.5rem; margin:.3rem 0; text-transform:uppercase; color:var(--bone); }
.case-tomb .big { font-family:var(--disp); font-size:1.3rem; color:var(--moon); margin-top:12px; }
.verdict { border-left:4px solid var(--red); background:rgba(228,87,61,.06); border-radius:0 12px 12px 0; padding:12px 16px; margin:16px 0; color:#e8dfc2; }
.verdict.risen { border-left-color:var(--acid); background:rgba(159,232,112,.06); }
.verdict h4, .apibox h4 { font-family:var(--disp); letter-spacing:.14em; text-transform:uppercase; color:var(--acid); margin:0 0 8px; font-size:.95rem; }
.apibox { margin:16px 0; }
.apibox pre { background:#0a0f0a; border:1px solid var(--line); border-radius:10px; padding:14px; overflow-x:auto; white-space:pre-wrap; word-break:break-all; font-family:var(--mono); font-size:.82rem; color:#cfe3b8; }
.apibox .apihead { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap; }
.apibox .apihead .copybtn { margin-left:0; }
.case-actions { display:flex; gap:10px; flex-wrap:wrap; margin:14px 0; }
.case-actions button { background:var(--acid); color:#0a1405; border:0; border-radius:10px; padding:10px 18px; font-weight:700; cursor:pointer; }
.case-actions button.ghost { background:transparent; color:var(--acid); border:1px solid var(--acid-dim); }
.case-nav { display:flex; justify-content:space-between; gap:12px; margin-top:22px; }
.case-nav a { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 18px; flex:1; color:var(--dim); text-decoration:none; }
.case-nav a:last-child { text-align:right; }
.case-nav b { color:var(--bone); }
@media (max-width:760px) { .case-hero { grid-template-columns:1fr; } .vrow .vhide { display:none; } .vrow .vname { min-width:120px; } }

@media (max-width:760px) {
  .wrap { padding:14px 14px 64px; }
  .hero-inner { padding:30px 22px 104px; }
  .moon { width:76px; height:76px; top:18px; right:16px; }
  .case-tag { max-width:calc(100% - 84px); font-size:.66rem; letter-spacing:.1em; }
  .tagline { font-size:.97rem; }
  .sec-head .hint { display:none; }
  .ledger-row { grid-template-columns:1fr; padding:14px 16px; }
  .ledger-row .num { text-align:left; font-size:24px; }
  .tiles { grid-template-columns:1fr; }
  .detail-panel { padding:20px 18px 16px; }
}
@media (prefers-reduced-motion:reduce) { html { scroll-behavior:auto; } }
"""


# Step 26: the hero scene artwork. Inline SVG only — the page
# keeps making zero external requests. The ground silhouette is
# drawn once and stretched by the browser (preserveAspectRatio
# "none"); the red string is the detective's evidence board
# crossing the hero behind the title.
HERO_STRING_SVG = (
    '<svg class="string" viewBox="0 0 1120 360" '
    'preserveAspectRatio="none" aria-hidden="true">'
    '<path d="M40,318 L330,96 L640,238 L1010,60" fill="none" '
    'stroke="#c63f2a" stroke-width="1.6" opacity=".55"/>'
    '<circle cx="40" cy="318" r="4" fill="#e4573d"/>'
    '<circle cx="330" cy="96" r="4" fill="#e4573d"/>'
    '<circle cx="640" cy="238" r="4" fill="#e4573d"/>'
    '<circle cx="1010" cy="60" r="4" fill="#e4573d"/></svg>')

HERO_GROUND_SVG = (
    '<svg class="hero-ground" viewBox="0 0 1120 118" '
    'preserveAspectRatio="none" aria-hidden="true">'
    '<path d="M0,78 Q220,44 470,66 T1120,58 L1120,118 L0,118 Z" '
    'fill="#060906"/>'
    '<g fill="#0a0f0a" stroke="#22301f" stroke-width="1.5">'
    '<path d="M86,86 v-34 a15,15 0 0 1 30,0 v34 Z"/>'
    '<path d="M150,92 v-24 a11,11 0 0 1 22,0 v24 Z"/>'
    '<path d="M742,88 v-30 a14,14 0 0 1 28,0 v30 Z"/>'
    '<path d="M822,94 v-20 a10,10 0 0 1 20,0 v20 Z"/>'
    '<path d="M972,90 v-38 a16,16 0 0 1 32,0 v38 Z"/></g>'
    '<g stroke="#0a0f0a" stroke-width="5" stroke-linecap="round">'
    '<path d="M560,96 V52 M544,64 h32"/>'
    '<path d="M1062,98 V62 M1050,72 h24"/></g></svg>')

# Step 14: live-lookup endpoint. The dashboard search is
# archive-first; when a CA misses the archive, the page may ask a
# tiny Cloudflare Worker (worker/lookup-worker.js in the project
# folder, NOT in this repo) that holds the CoinGecko Pro key
# server-side and answers with live token + pools + creator data.
# EMPTY = fallback disabled and the page behaves exactly as in
# step 13. After Firli deploys the Worker and sends its
# workers.dev URL, paste it here and regenerate + republish.
LOOKUP_ENDPOINT = "https://detective-token-lookup.xfirlix.workers.dev"

# Client-side CA search (step 13; warning layer + live-lookup
# fallback added in step 14). The two JSON blobs, the candidate
# count and the lookup endpoint are substituted in render();
# everything else is fixed. ArchiveSearch is a top-level var on
# purpose: the same functions the page runs can be exercised
# headlessly in node against the rendered file. All dynamic
# values pass through esc() before they reach innerHTML.
SEARCH_JS = r"""
var DT_POOLS = __POOLS_JSON__;
var DT_CASES = __CASES_JSON__;
var DT_POOL_CREATORS = __POOL_CREATORS_JSON__;
var DT_CREATOR_WARN = __CREATOR_WARN_JSON__;
var DT_WATCHLIST = __WATCHLIST_JSON__;
var DT_CANDS = __CANDS__;
var DT_LOOKUP_ENDPOINT = __LOOKUP_ENDPOINT__;
var ArchiveSearch = (function () {
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
    });
  }
  function short(a) {
    return (!a || a.length <= 12) ? (a || "—") : a.slice(0, 6) + "…" + a.slice(-4);
  }
  function badge(rec) {
    if (rec.k === "resurrection") return '<span class="badge b-risen">resurrected</span>';
    if (rec.k === "death") return '<span class="badge b-dead">dead</span>';
    if (rec.st === "active") return '<span class="badge b-active">active</span>';
    if (rec.st === "fading") return '<span class="badge b-fading">fading</span>';
    return '<span class="badge b-none">unclassified</span>';
  }
  function collect() {
    var recs = [], seen = {};
    DT_POOLS.forEach(function (r) {
      var rec = {p: r[0], m: r[1], s: r[2], q: r[3], d: r[4], c: r[5], st: r[6]};
      var pcx = DT_POOL_CREATORS[rec.p];
      if (pcx) { rec.tc = pcx[0]; rec.pc = pcx[1]; }
      var cs = DT_CASES[rec.p];
      if (cs) { rec.k = cs.k; rec.df = cs.df; rec.ra = cs.ra; rec.f = cs.f; rec.cid = cs.id;
                if (cs.tc) rec.tc = cs.tc;
                if (cs.pc) rec.pc = cs.pc; }
      recs.push(rec); seen[rec.p] = 1;
    });
    Object.keys(DT_CASES).forEach(function (addr) {
      if (seen[addr]) return;
      var cs = DT_CASES[addr];
      recs.push({p: addr, m: cs.m, s: cs.s, q: cs.q, d: cs.d, c: cs.c, st: null,
                 k: cs.k, df: cs.df, ra: cs.ra, f: cs.f, tc: cs.tc, pc: cs.pc, cid: cs.id});
    });
    return recs;
  }
  var ALL = collect();
  // Step 14: creator wallets of the confirmed cases (token + pool
  // creators from DT_CASES), for the warning check — a token whose
  // creator also created a case token inherits the warning.
  var CREATORS = {};
  Object.keys(DT_CASES).forEach(function (addr) {
    var cs = DT_CASES[addr];
    [cs.tc, cs.pc].forEach(function (w) {
      if (!w) return;
      if (!CREATORS[w] || (!CREATORS[w].f && cs.f)) {
        CREATORS[w] = {s: cs.s, f: cs.f, k: cs.k};
      }
    });
  });
  // Step 24: clickable pool cards. Every rendered pool line
  // registers a normalized record here; the click opens the
  // generic detail panel (detail-pool) inside the shared overlay.
  // Case pools do not register — they open their pre-rendered
  // step-17 case panels via openDetail(caseId), unchanged.
  var WATCHSET = {};
  (DT_WATCHLIST || []).forEach(function (w) { WATCHSET[w] = 1; });
  var REG = [];
  function reg(o) { REG.push(o); return REG.length - 1; }
  function walletBadgeJs(w) {
    if (!w) return "";
    if (DT_CREATOR_WARN[w]) {
      return ' <span class="badge b-blacklist">blacklist — death record</span>';
    }
    if (WATCHSET[w]) {
      return ' <span class="badge b-watchlist">watchlist dev</span>';
    }
    return "";
  }
  function addrRowJs(label, address) {
    if (!address) {
      return "<dt>" + esc(label) + '</dt><dd><span class="dim">not resolved</span></dd>';
    }
    return "<dt>" + esc(label) + '</dt><dd><span class="addrrow">' + esc(address) +
      '</span><button class="copybtn" data-copy="' + esc(address) +
      '" onclick="copyText(this)">copy</button></dd>';
  }
  function walletRowJs(label, wallet) {
    if (!wallet) {
      return "<dt>" + esc(label) + '</dt><dd><span class="dim">not resolved</span></dd>';
    }
    return "<dt>" + esc(label) + '</dt><dd><span class="addrrow">' + esc(wallet) +
      "</span>" + walletBadgeJs(wallet) +
      '<button class="copybtn" data-copy="' + esc(wallet) +
      '" onclick="copyText(this)">copy</button></dd>';
  }
  function casesRowJs(label, wallet) {
    var info = wallet ? DT_CREATOR_WARN[wallet] : null;
    if (!info || !info.cl || !info.cl.length) return "";
    var chips = info.cl.map(function (ce) {
      var txt = (ce.s || "token") +
        (ce.k === "resurrection"
          ? " — died " + (ce.d || "—") + ", rose again"
          : " — dead since " + (ce.d || "—"));
      return '<button class="famchip" onclick="openDetail(' + ce.i + ')">' +
        esc(txt) + "</button>";
    }).join("");
    return "<dt>" + esc(label) + '</dt><dd><div class="famchips">' +
      chips + "</div></dd>";
  }
  var chartSeq = 0;
  function chartUnavailable(box) {
    box.innerHTML = '<p class="chartcap">Live chart unavailable — ' +
      "the lookup Worker may need its update deployed, or " +
      "CoinGecko holds no series for this pool yet.</p>";
  }
  // Step 27: the live chart, redesigned to the approved draft
  // (artifact detective-token-chart-draft, approved by Firli
  // 2026-12-09). Closing price (line, top) and volume (bars,
  // bottom) live in two stacked panels sharing one date axis —
  // never overlaid. Both panels carry compact value labels and
  // faint gridlines; a pointer crosshair (mouse + touch) shows
  // the day's date, close and volume in a tooltip.
  var CH_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  function fmtDateFull(ts) {
    var d = new Date(ts * 1000);
    return d.getUTCDate() + " " + CH_MONTHS[d.getUTCMonth()] +
      " " + d.getUTCFullYear();
  }
  function fmtDateShort(ts) {
    var d = new Date(ts * 1000);
    return d.getUTCDate() + " " + CH_MONTHS[d.getUTCMonth()];
  }
  // Step 28: hourly variants — axis ticks and tooltips carry
  // the hour so a 1H series is never read as daily.
  function fmtHour(ts) {
    var h = new Date(ts * 1000).getUTCHours();
    return (h < 10 ? "0" : "") + h + ":00";
  }
  function fmtDateHourFull(ts) {
    return fmtDateFull(ts) + " " + fmtHour(ts);
  }
  function fmtDateHourShort(ts) {
    return fmtDateShort(ts) + " " + fmtHour(ts);
  }
  function fmtPrice(v) {
    if (!isFinite(v)) return "—";
    if (v >= 1) return "$" + v.toFixed(2);
    var dp = v >= 0.01 ? 4 : v >= 0.0001 ? 6 : 8;
    var s = v.toFixed(dp);
    // Trim padding zeros: $0.000150 reads as $0.00015, and a
    // micro price's axis ticks stay short ($0.000001, not
    // $0.00000100).
    s = s.replace(/0+$/, "").replace(/\.$/, "");
    return "$" + (s === "" ? "0" : s);
  }
  function fmtVolC(v) {
    if (!isFinite(v)) return "—";
    if (v >= 1e6) {
      return "$" + (v / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
    }
    if (v >= 1e3) return "$" + Math.round(v / 1e3) + "K";
    return "$" + Math.round(v);
  }
  function niceTicks(max, n) {
    if (!(max > 0)) return [0, 1];
    var step = Math.pow(10, Math.floor(Math.log10(max / n)));
    var cand = [1, 2, 2.5, 5, 10], i;
    for (i = 0; i < cand.length; i++) {
      if (max / (step * cand[i]) <= n) { step *= cand[i]; break; }
    }
    var ticks = [], v;
    for (v = 0; v < max; v += step) ticks.push(v);
    ticks.push(v);
    return ticks;
  }
  function drawChart(box, series, tf) {
    // Step 28: tf comes from the Worker's response ("1h" or
    // "1d"); a missing/unknown tf means the deployed Worker is
    // still the step-24 one and the series is daily — render
    // it as daily, never mislabel.
    var hourly = tf === "1h";
    var rows = (series || []).filter(function (r) {
      return r && isFinite(Number(r[0])) && isFinite(Number(r[5]));
    }).map(function (r) {
      return [Number(r[0]), Number(r[4]), Number(r[5])];
    }).sort(function (a, b) { return a[0] - b[0]; });
    if (rows.length < 1) { chartUnavailable(box); return; }
    var n = rows.length;
    var W = 560, GUT = 66, PR = 8, PT = 6;
    var PH = 112, GAP = 30, VH = 54, XH = 18;
    var H = PT + PH + GAP + VH + XH;
    var plotW = W - GUT - PR;
    var pMax = 0, vMax = 0;
    rows.forEach(function (r) {
      if (r[1] > pMax) pMax = r[1];
      if (r[2] > vMax) vMax = r[2];
    });
    var pTicks = niceTicks(pMax, 4), vTicks = niceTicks(vMax, 3);
    var pTop = pTicks[pTicks.length - 1];
    var vTop = vTicks[vTicks.length - 1];
    function X(i) {
      return GUT + (n === 1 ? plotW / 2 : i / (n - 1) * plotW);
    }
    function PY(v) { return PT + PH - (v / pTop) * PH; }
    function VY(v) { return PT + PH + GAP + VH - (v / vTop) * VH; }
    var parts = [];
    parts.push('<div class="chartlegend">' +
      '<span class="cl-item"><span class="sw-line"></span>' +
      "Price (close)</span>" +
      '<span class="cl-item"><span class="sw-bar"></span>' +
      "Volume</span></div>");
    parts.push('<svg class="livesvg" viewBox="0 0 ' + W + " " + H +
      '" xmlns="http://www.w3.org/2000/svg" role="img">');
    var seenPL = {};
    pTicks.forEach(function (v) {
      parts.push('<line x1="' + GUT + '" x2="' + (GUT + plotW) +
        '" y1="' + PY(v).toFixed(1) + '" y2="' + PY(v).toFixed(1) +
        '" stroke="#22301f" stroke-width="1"/>');
      var pl = fmtPrice(v);
      if (seenPL[pl]) return;  // micro prices can round alike
      seenPL[pl] = 1;
      parts.push('<text x="' + (GUT - 6) + '" y="' +
        (PY(v) + 3).toFixed(1) + '" text-anchor="end" ' +
        'fill="#77836e" font-size="9.5">' + esc(pl) + "</text>");
    });
    var seenVL = {};
    vTicks.forEach(function (v) {
      parts.push('<line x1="' + GUT + '" x2="' + (GUT + plotW) +
        '" y1="' + VY(v).toFixed(1) + '" y2="' + VY(v).toFixed(1) +
        '" stroke="#22301f" stroke-width="1"/>');
      // No volume "$0" label: it sat in the panel gap against
      // the price axis and read as part of it.
      if (v === 0) return;
      var vl = fmtVolC(v);
      if (seenVL[vl]) return;
      seenVL[vl] = 1;
      parts.push('<text x="' + (GUT - 6) + '" y="' +
        (VY(v) + 3).toFixed(1) + '" text-anchor="end" ' +
        'fill="#77836e" font-size="9.5">' + esc(vl) + "</text>");
    });
    // Bars sit on the shared index axis (rows are evenly spaced
    // candles, so index spacing is candle spacing); the width cap
    // keeps a lone candle's bar from stretching across the plot.
    var bw = Math.min(Math.max(plotW / Math.max(n, 1) * 0.72, 1.2), 64);
    rows.forEach(function (r, i) {
      var bh = (r[2] / vTop) * VH;
      parts.push('<rect class="vbar" data-i="' + i + '" x="' +
        (X(i) - bw / 2).toFixed(1) + '" y="' + VY(r[2]).toFixed(1) +
        '" width="' + bw.toFixed(1) + '" height="' +
        Math.max(bh, r[2] > 0 ? 1 : 0).toFixed(1) +
        '" fill="#5f9e46" opacity="0.8"/>');
    });
    if (n > 1) {
      var area = "M" + X(0).toFixed(1) + "," + PY(0).toFixed(1);
      var line = "";
      rows.forEach(function (r, i) {
        area += " L" + X(i).toFixed(1) + "," + PY(r[1]).toFixed(1);
        line += (i ? " L" : "M") + X(i).toFixed(1) + "," +
          PY(r[1]).toFixed(1);
      });
      area += " L" + X(n - 1).toFixed(1) + "," + PY(0).toFixed(1) + " Z";
      parts.push('<path d="' + area + '" fill="rgba(244,239,220,0.06)"/>');
      parts.push('<path d="' + line + '" fill="none" stroke="#f4efdc" ' +
        'stroke-width="1.6" stroke-linejoin="round" opacity="0.9"/>');
    } else {
      parts.push('<circle cx="' + X(0).toFixed(1) + '" cy="' +
        PY(rows[0][1]).toFixed(1) + '" r="3.5" fill="#0a0f0a" ' +
        'stroke="#f4efdc" stroke-width="2"/>');
    }
    var axisLabel = hourly ? fmtDateHourShort : fmtDateShort;
    // At most five date labels, each with room to breathe;
    // the final label is added only when it clears the
    // previous one by a full label width (hourly labels are
    // wider), so dates never collide at the right edge.
    var maxLabels = hourly ? 4 : 5;
    var step = Math.max(1, Math.ceil(n / maxLabels)), li;
    var lastLabelX = -1e9;
    for (li = 0; li < n; li += step) {
      parts.push('<text x="' + X(li).toFixed(1) + '" y="' + (H - 5) +
        '" text-anchor="' + (li === 0 ? "start" : "middle") +
        '" fill="#77836e" font-size="9.5">' +
        esc(axisLabel(rows[li][0])) + "</text>");
      lastLabelX = X(li);
    }
    if (n > 1 && (n - 1) % step !== 0 &&
        X(n - 1) - lastLabelX > (hourly ? 92 : 72)) {
      parts.push('<text x="' + X(n - 1).toFixed(1) + '" y="' + (H - 5) +
        '" text-anchor="end" fill="#77836e" font-size="9.5">' +
        esc(axisLabel(rows[n - 1][0])) + "</text>");
    }
    parts.push('<line class="xhair" x1="0" x2="0" y1="' + PT +
      '" y2="' + (PT + PH + GAP + VH) + '" stroke="#9fe870" ' +
      'stroke-width="1" stroke-dasharray="3 3" opacity="0"/>');
    parts.push('<circle class="xdot" r="4" fill="#0a0f0a" ' +
      'stroke="#f4efdc" stroke-width="2" opacity="0"/>');
    parts.push('<rect class="hitrect" x="' + GUT + '" y="0" width="' +
      plotW + '" height="' + H + '" fill="transparent"/>');
    parts.push("</svg>");
    parts.push('<div class="charttip" hidden></div>');
    box.innerHTML = parts.join("") +
      (hourly
        ? '<p class="chartcap">Hourly close price (top) and ' +
          "trading volume (bottom), last ~200 hours — live " +
          "from CoinGecko at the moment this panel opened. " +
          "Data: CoinGecko API.</p>"
        : '<p class="chartcap">Daily close price (top) and ' +
          "trading volume (bottom), last " + n +
          (n === 1 ? " day" : " days") +
          " — live from CoinGecko at the moment this panel " +
          "opened. Data: CoinGecko API.</p>");
    wireChartTip(box, rows,
      {W: W, GUT: GUT, plotW: plotW, X: X, PY: PY, hourly: hourly});
  }
  // Step 27: crosshair + tooltip wiring for one drawn live chart.
  // Pointer events only — no preventDefault, and the svg carries
  // touch-action:pan-y, so vertical panel scrolling on mobile is
  // untouched while horizontal moves (and plain taps) track.
  function wireChartTip(box, rows, g) {
    var svg = box.querySelector("svg.livesvg");
    var tip = box.querySelector(".charttip");
    if (!svg || !tip) return;
    var hit = svg.querySelector(".hitrect");
    var cross = svg.querySelector(".xhair");
    var dot = svg.querySelector(".xdot");
    var bars = svg.querySelectorAll(".vbar");
    var n = rows.length;
    function hide() {
      tip.hidden = true;
      if (cross) cross.setAttribute("opacity", "0");
      if (dot) dot.setAttribute("opacity", "0");
      for (var j = 0; j < bars.length; j++) {
        bars[j].setAttribute("fill", "#5f9e46");
      }
    }
    function move(ev) {
      var r = svg.getBoundingClientRect();
      if (!r.width) return;
      var x = (ev.clientX - r.left) * (g.W / r.width);
      var i = n === 1 ? 0 : Math.round((x - g.GUT) / g.plotW * (n - 1));
      i = Math.max(0, Math.min(n - 1, i));
      var row = rows[i], px = g.X(i);
      if (cross) {
        cross.setAttribute("x1", px);
        cross.setAttribute("x2", px);
        cross.setAttribute("opacity", "1");
      }
      if (dot) {
        dot.setAttribute("cx", px);
        dot.setAttribute("cy", g.PY(row[1]));
        dot.setAttribute("opacity", "1");
      }
      for (var j = 0; j < bars.length; j++) {
        bars[j].setAttribute("fill", j === i ? "#9fe870" : "#5f9e46");
      }
      tip.innerHTML = '<span class="d">' +
        esc(g.hourly ? fmtDateHourFull(row[0]) : fmtDateFull(row[0])) +
        "</span><br>Close&nbsp;&nbsp;<b>" + esc(fmtPrice(row[1])) +
        "</b><br>Volume&nbsp;<b>" + esc(fmtVolC(row[2])) + "</b>";
      tip.hidden = false;
      var br = box.getBoundingClientRect();
      var tx = ev.clientX - br.left + 14;
      var ty = ev.clientY - br.top - 12;
      if (tx + tip.offsetWidth > br.width - 6) {
        tx = ev.clientX - br.left - tip.offsetWidth - 14;
      }
      tip.style.left = Math.max(4, tx) + "px";
      tip.style.top = Math.max(4, ty) + "px";
    }
    if (hit) {
      hit.addEventListener("pointermove", move);
      hit.addEventListener("pointerdown", move);
      hit.addEventListener("pointerleave", hide);
      hit.addEventListener("pointercancel", hide);
    }
  }
  // Step 25: one shared live-chart loader for every panel type.
  // The step-24 generic pool panel passes its #pool-chart box;
  // pre-rendered case and flag panels carry a .livechart slot
  // with a data-pool attribute, and openDetail() routes them
  // through ArchiveSearch.loadLiveChartInto below. chartSeq is
  // shared, so a load started for a panel the reader has already
  // left can never write into the panel now on screen.
  function loadChartInto(box, poolAddr) {
    if (!box) return;
    var my = ++chartSeq;
    var boxId = box.id;
    if (!DT_LOOKUP_ENDPOINT) {
      box.innerHTML = '<p class="chartcap">Live chart unavailable — ' +
        "no lookup endpoint is configured for this page.</p>";
      return;
    }
    box.innerHTML = '<p class="chartcap">Loading live hourly chart…</p>';
    // Step 28: ask the Worker for the hourly series. The Worker
    // echoes the timeframe it actually served in `tf`, and
    // drawChart renders by that — so while the deployed Worker
    // is still the daily one, the chart honestly stays daily.
    var url = DT_LOOKUP_ENDPOINT.replace(/\/+$/, "") +
      "/?pool=" + encodeURIComponent(poolAddr) + "&tf=1h";
    var ctrl = (typeof AbortController !== "undefined")
      ? new AbortController() : null;
    var timer = ctrl
      ? setTimeout(function () { ctrl.abort(); }, 12000) : null;
    fetch(url, ctrl ? {signal: ctrl.signal} : {})
      .then(function (resp) {
        if (!resp.ok) throw new Error("http " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        if (timer) clearTimeout(timer);
        if (my !== chartSeq) return;
        var b2 = document.getElementById(boxId);
        if (b2) drawChart(b2, data && data.series, data && data.tf);
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        if (my !== chartSeq) return;
        var b3 = document.getElementById(boxId);
        if (b3) chartUnavailable(b3);
      });
  }
  function loadChart(poolAddr) {
    loadChartInto(document.getElementById("pool-chart"), poolAddr);
  }
  function loadLiveChartInto(box) {
    if (!box) return;
    loadChartInto(box, box.getAttribute("data-pool"));
  }
  function openPool(idx) {
    var o = REG[idx];
    var panel = document.getElementById("detail-pool");
    if (!o || !panel) return;
    var h = '<button class="detail-close" onclick="closeDetail()">✕ close</button>';
    h += '<div class="rip">POOL RECORD</div>';
    h += "<h3>" + esc(o.name || "Unknown token") + (o.badgeHtml || "") + "</h3><dl>";
    h += addrRowJs("Token mint (CA)", o.m);
    h += addrRowJs("Pool address", o.p);
    if (o.d) h += "<dt>Venue</dt><dd>" + esc(o.d) + "</dd>";
    if (o.c) h += "<dt>Pool created</dt><dd>" + esc(o.c) + "</dd>";
    if (o.state) h += "<dt>Detector state</dt><dd>" + esc(o.state) + "</dd>";
    if (o.extra) h += o.extra;
    h += "</dl>";
    h += '<div class="chartbox" id="pool-chart"></div>';
    h += "<dl>";
    h += walletRowJs("Token creator", o.tc);
    h += casesRowJs("Token creator's confirmed cases", o.tc);
    h += walletRowJs("Pool creator", o.pc);
    h += casesRowJs("Pool creator's confirmed cases", o.pc);
    h += "</dl>";
    panel.innerHTML = h;
    openDetail("pool");
    loadChart(o.p);
  }
  function emptyState(q, extra) {
    var h = '<div class="hit"><h3>Not in the archive yet</h3><p>No archived pool matches <span class="mono">' +
      esc(q) + "</span>. The archive covers every Solana pool the patrol has recorded since 2 Dec 2026 (" +
      DT_POOLS.length.toLocaleString("en-US") + " pools and counting), plus " +
      DT_CANDS.toLocaleString("en-US") + " older pools the detector is working through as history candidates. " +
      "A token with no pool in either set has not been seen by the patrol.</p>";
    if (extra) h += '<p class="dim">' + esc(extra) + "</p>";
    return h + "</div>";
  }
  function groupSignals(g) {
    var sig = {kind: null, df: null, ra: null, family: null};
    g.pools.forEach(function (rec) {
      if (rec.k && !sig.kind) { sig.kind = rec.k; sig.df = rec.df; sig.ra = rec.ra; }
      if (rec.f && !sig.family) sig.family = rec.f;
    });
    return sig;
  }
  function archiveBanner(sig) {
    var bits = [];
    if (sig.kind === "death") {
      bits.push("it is a confirmed death in our archive (dead since " + esc(sig.df || "—") + ")");
    } else if (sig.kind === "resurrection") {
      bits.push("it is a confirmed resurrection in our archive — it was dead from " +
        esc(sig.df || "—") + " and came back " + esc(sig.ra || "—") + ", and a token that died once can die again");
    }
    if (sig.family) {
      bits.push('it belongs to <span class="famtag">' + esc(sig.family) +
        "</span>, a family of related dead tokens in our archive");
    }
    if (!bits.length) return "";
    return '<div class="warnbanner red"><strong>WARNING — before you buy:</strong> ' +
      "this token has a death record in our archive: " + bits.join("; ") +
      ". Think twice before putting money into a token with this history.</div>";
  }
  // Step 22: creator warning for archive hits. A tracked token
  // that is not itself a case still inherits a warning when one
  // of its resolved creator wallets (the DT_POOL_CREATORS
  // export) is tied to confirmed cases (DT_CREATOR_WARN) — the
  // same check renderLive() runs for archive misses. The worst
  // matching wallet (most deaths, then most cases) speaks for
  // the group.
  function creatorSignals(g) {
    var best = null;
    g.pools.forEach(function (rec) {
      [rec.tc, rec.pc].forEach(function (w) {
        if (!w) return;
        var info = DT_CREATOR_WARN[w];
        if (!info) return;
        if (!best || info.d > best.info.d ||
            (info.d === best.info.d && info.n > best.info.n)) {
          best = {wallet: w, info: info};
        }
      });
    });
    return best;
  }
  function creatorBanner(hit) {
    var info = hit.info;
    var syms = (info.s && info.s.length) ? info.s : ["another token"];
    var named = syms.slice(0, 2).map(function (s) {
      return esc(s);
    }).join(" and ");
    var record;
    if (info.d > 0) {
      record = " — " + info.d +
        (info.d === 1 ? " confirmed death" : " confirmed deaths") +
        " in our archive";
      if (info.n > info.d) {
        record += " (" + info.n + " confirmed cases in total)";
      }
    } else {
      record = " — " + info.n +
        (info.n === 1 ? " confirmed case" : " confirmed cases") +
        " in our archive (a token that died and came back)";
    }
    var famBit = info.f
      ? ' (family <span class="famtag">' + esc(info.f) + "</span>)" : "";
    return '<div class="warnbanner amber"><strong>WARNING — ' +
      "before you buy:</strong> this token's developer has a " +
      "death record in our archive: the same creator wallet " +
      '<span class="mono" title="' + esc(hit.wallet) + '">' +
      esc(short(hit.wallet)) + "</span> also created " + named +
      record + famBit + ". A developer whose token died before " +
      "can let another one die — think twice before buying.</div>";
  }
  function score(rec, q, ql) {
    if (rec.m && rec.m === q) return 0;
    if (rec.p === q) return 1;
    if (rec.m && rec.m.indexOf(q) === 0) return 2;
    if (rec.s && rec.s.toLowerCase() === ql) return 3;
    if (rec.p.indexOf(q) !== -1 || (rec.m && rec.m.indexOf(q) !== -1)) return 4;
    if (rec.s && rec.s.toLowerCase().indexOf(ql) !== -1) return 5;
    return -1;
  }
  function search(qRaw) {
    var q = (qRaw || "").trim();
    if (q.length < 2) return {query: q, groups: [], total: 0, tooShort: true};
    var ql = q.toLowerCase(), hits = [];
    ALL.forEach(function (rec) {
      var s = score(rec, q, ql);
      if (s >= 0) hits.push({s: s, rec: rec});
    });
    hits.sort(function (a, b) { return a.s - b.s; });
    var groups = [], byKey = {};
    hits.forEach(function (h) {
      var key = h.rec.m || ("pool:" + h.rec.p);
      if (!byKey[key]) {
        byKey[key] = {mint: h.rec.m, symbol: h.rec.s, best: h.s, pools: []};
        groups.push(byKey[key]);
      }
      if (h.s < byKey[key].best) byKey[key].best = h.s;
      if (!byKey[key].symbol && h.rec.s) byKey[key].symbol = h.rec.s;
      byKey[key].pools.push(h.rec);
    });
    groups.forEach(function (g) {
      g.pools.sort(function (a, b) {
        var ka = a.k ? 0 : 1, kb = b.k ? 0 : 1;
        if (ka !== kb) return ka - kb;
        return a.p < b.p ? -1 : (a.p > b.p ? 1 : 0);
      });
    });
    groups.sort(function (a, b) { return a.best - b.best; });
    return {query: q, groups: groups, total: hits.length, tooShort: false};
  }
  function poolLine(rec) {
    var clickAttrs, hint;
    if (rec.k && rec.cid) {
      clickAttrs = ' class="clickable" role="button" tabindex="0" onclick="openDetail(' +
        rec.cid + ')" onkeydown="if(event.key===\'Enter\')openDetail(' + rec.cid + ')"';
      hint = ' <span class="poolhint">full record + chart ›</span>';
    } else {
      var oi = reg({name: (rec.s || "?") + " / " + (rec.q || "?"), m: rec.m, p: rec.p,
                    d: rec.d, c: rec.c, state: rec.st, tc: rec.tc, pc: rec.pc,
                    badgeHtml: " " + badge(rec)});
      clickAttrs = ' class="clickable" role="button" tabindex="0" onclick="ArchiveSearch.openPool(' +
        oi + ')" onkeydown="if(event.key===\'Enter\')ArchiveSearch.openPool(' + oi + ')"';
      hint = ' <span class="poolhint">details + live chart ›</span>';
    }
    var h = "<li" + clickAttrs + '><span class="mono" title="' + esc(rec.p) + '">' + esc(short(rec.p)) + "</span> " + badge(rec) + hint +
      '<br><span class="dim">' + esc(rec.s || "?") + " / " + esc(rec.q || "?") + " · " +
      esc(rec.d || "unknown venue") + (rec.c ? " · pool created " + esc(rec.c) : "") + "</span>";
    if (rec.k) {
      h += '<div class="casefacts">';
      if (rec.k === "resurrection") {
        h += "Confirmed resurrection — dead since " + esc(rec.df || "—") + ", rose again " + esc(rec.ra || "—") + ".";
      } else {
        h += "Confirmed death — dead since " + esc(rec.df || "—") + ".";
      }
      if (rec.f) h += ' Family: <span class="famtag">' + esc(rec.f) + "</span>.";
      if (rec.tc) h += '<br>Token creator: <span class="mono" title="' + esc(rec.tc) + '">' + esc(short(rec.tc)) + "</span>";
      if (rec.pc) h += '<br>Pool creator: <span class="mono" title="' + esc(rec.pc) + '">' + esc(short(rec.pc)) + "</span>";
      h += "</div>";
    } else if (rec.tc || rec.pc) {
      // Step 23 follow-up: collect() also merges the resolved
      // creators from DT_POOL_CREATORS into non-case records —
      // show them on the card instead of leaving it silent about
      // who created the token (the banner already names them).
      h += '<div class="casefacts">';
      if (rec.tc) h += 'Token creator: <span class="mono" title="' + esc(rec.tc) + '">' + esc(short(rec.tc)) + "</span>";
      if (rec.pc) h += (rec.tc ? '<br>' : '') + 'Pool creator: <span class="mono" title="' + esc(rec.pc) + '">' + esc(short(rec.pc)) + "</span>";
      h += "</div>";
    }
    return h + "</li>";
  }
  function render(qRaw) {
    REG = [];
    var r = search(qRaw);
    if (r.tooShort) {
      return '<p class="dim">Paste a full token CA for an exact match, or type at least 2 characters of a symbol or address.</p>';
    }
    if (!r.groups.length) {
      return emptyState(r.query, "");
    }
    var LIMIT = 40, shown = 0, truncated = false, parts = [], topBanner = "";
    r.groups.forEach(function (g, gi) {
      if (shown >= LIMIT) { truncated = true; return; }
      var poolsHtml = "";
      g.pools.forEach(function (rec) {
        if (shown < LIMIT) { poolsHtml += poolLine(rec); shown++; }
        else { truncated = true; }
      });
      var banner = archiveBanner(groupSignals(g));
      if (!banner) {
        var chit = creatorSignals(g);
        if (chit) banner = creatorBanner(chit);
      }
      var head = '<div class="hit">';
      if (banner && gi === 0) topBanner = banner;
      if (banner && gi > 0) head += banner;
      head += "<h3>" + esc(g.symbol || "Unknown token") + "</h3>";
      if (g.mint) {
        head += '<div class="mintline">Mint <span class="mono" title="' + esc(g.mint) + '">' + esc(short(g.mint)) +
          '</span> <details><summary>full CA</summary><code class="mono">' + esc(g.mint) + "</code></details></div>";
      }
      parts.push(head + '<ul class="poollist">' + poolsHtml + "</ul></div>");
    });
    var note = '<p class="dim">' + r.total + (r.total === 1 ? " matching pool" : " matching pools") + " in the archive.</p>";
    if (truncated) note += '<p class="dim">Showing the first ' + LIMIT + " — paste the full CA for an exact match.</p>";
    return topBanner + note + parts.join("");
  }
  function renderMiss(qRaw, note) {
    return emptyState((qRaw || "").trim(), note || "");
  }
  function moneyJs(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    if (!isFinite(n)) return null;
    return "$" + n.toLocaleString("en-US",
      {maximumFractionDigits: n < 1 ? 6 : 2});
  }
  function renderLive(data) {
    REG = [];
    var t = (data && data.token) || {}, pools = (data && data.pools) || [];
    var parts = [];
    // Warning signals first: the token itself a case (defensive —
    // the archive normally catches those before any live lookup),
    // or its creator also created a token in our case archive.
    var caseCs = null;
    if (t.address) {
      Object.keys(DT_CASES).forEach(function (addr) {
        if (DT_CASES[addr].m === t.address) caseCs = DT_CASES[addr];
      });
    }
    var hit = t.creator ? CREATORS[t.creator] : null;
    if (caseCs) {
      parts.push(archiveBanner({kind: caseCs.k, df: caseCs.df,
        ra: caseCs.ra, family: caseCs.f}));
    } else if (hit) {
      var what = hit.k === "resurrection"
        ? "a confirmed resurrection" : "a confirmed death";
      var famBit = hit.f
        ? ' (family <span class="famtag">' + esc(hit.f) + "</span>)" : "";
      parts.push('<div class="warnbanner amber"><strong>WARNING — ' +
        "before you buy:</strong> this token's developer has a " +
        "death record in our archive: the same creator wallet also " +
        "created " + esc(hit.s || "another token") + ", " + what +
        famBit + ". A developer whose token died before can let " +
        "another one die — think twice before buying.</div>");
    }
    var head = '<div class="hit"><h3>' + esc(t.symbol || "Unknown token");
    if (t.name && t.name !== t.symbol) {
      head += ' <span class="dim">— ' + esc(t.name) + "</span>";
    }
    head += "</h3>";
    head += '<p class="dim" style="margin:.2rem 0 .4rem">Live lookup ' +
      "via CoinGecko — not in the archive yet.</p>";
    if (t.address) {
      head += '<div class="mintline">Mint <span class="mono" title="' +
        esc(t.address) + '">' + esc(short(t.address)) +
        '</span> <details><summary>full CA</summary><code class="mono">' +
        esc(t.address) + "</code></details></div>";
    }
    if (t.creator) {
      head += '<div class="mintline">Creator (dev wallet) ' +
        '<span class="mono" title="' + esc(t.creator) + '">' +
        esc(short(t.creator)) +
        '</span> <details><summary>full wallet</summary>' +
        '<code class="mono">' + esc(t.creator) +
        "</code></details></div>";
    } else {
      head += '<div class="mintline">Creator (dev wallet): could ' +
        "not be resolved from public data.</div>";
    }
    var stats = [];
    var pr = moneyJs(t.price_usd); if (pr) stats.push("price " + pr);
    var rs = moneyJs(t.total_reserve_in_usd);
    if (rs) stats.push("total pool reserve " + rs);
    var mc = moneyJs(t.market_cap_usd);
    if (mc) stats.push("market cap " + mc);
    if (stats.length) {
      head += '<p class="dim" style="margin:.35rem 0 0">' +
        stats.join(" · ") + "</p>";
    }
    var poolsHtml = "";
    pools.forEach(function (p) {
      var rv = moneyJs(p.reserve_usd), vv = moneyJs(p.volume_24h_usd);
      var liveBits = [];
      if (rv) liveBits.push("reserve " + rv);
      if (vv) liveBits.push("24h volume " + vv);
      var oi = reg({name: p.name || (t.symbol || "Unknown token"), m: t.address,
        p: p.address, d: p.dex,
        c: p.pool_created_at ? String(p.pool_created_at).slice(0, 10) : null,
        state: "live lookup — not in the archive yet",
        tc: t.creator, pc: null,
        extra: liveBits.length
          ? "<dt>Live reading</dt><dd>" + liveBits.join(" · ") + "</dd>" : ""});
      poolsHtml += '<li class="clickable" role="button" tabindex="0" onclick="ArchiveSearch.openPool(' +
        oi + ')" onkeydown="if(event.key===\'Enter\')ArchiveSearch.openPool(' + oi +
        ')"><span class="mono" title="' + esc(p.address || "") +
        '">' + esc(short(p.address)) + '</span><br><span class="dim">' +
        esc(p.name || "?") + (p.dex ? " · " + esc(p.dex) : "") +
        (rv ? " · reserve " + rv : "") +
        (vv ? " · 24h volume " + vv : "") +
        (p.pool_created_at
          ? " · pool created " + esc(String(p.pool_created_at).slice(0, 10))
          : "") + '</span> <span class="poolhint">details + live chart ›</span></li>';
    });
    var card = head + (poolsHtml
      ? '<ul class="poollist">' + poolsHtml + "</ul>"
      : '<p class="dim">No pools listed on CoinGecko for this token.</p>');
    if (!caseCs && !hit) {
      if (t.creator) {
        card += '<div class="neutralnote">No death record found for ' +
          "this token or its creator in our archive. <strong>This " +
          "is not a safety guarantee</strong> — the archive only " +
          "covers what the patrol has recorded, and a clean record " +
          "here says nothing about a token's contract, liquidity " +
          "or team. Always do your own research before buying.</div>";
      } else {
        card += '<div class="neutralnote">The creator check could ' +
          "not be run for this token, so there is no creator " +
          "verdict either way. <strong>Unknown is not the same as " +
          "safe</strong> — and even a clean record in our archive " +
          "would not be a safety guarantee. Always do your own " +
          "research before buying.</div>";
      }
    }
    parts.push(card + "</div>");
    return parts.join("");
  }
  return {search: search, render: render, renderLive: renderLive,
          renderMiss: renderMiss, count: ALL.length, openPool: openPool,
          loadLiveChartInto: loadLiveChartInto};
})();
(function () {
  var input = document.getElementById("ca-q"), out = document.getElementById("ca-results");
  if (!input || !out) return;
  var seq = 0;
  function looksLikeMint(q) {
    return /^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(q);
  }
  function go() {
    var my = ++seq;
    out.innerHTML = ArchiveSearch.render(input.value);
    // Live-lookup fallback (step 14): only on an archive miss, only
    // for a full mint-shaped query, only when an endpoint is set.
    var r = ArchiveSearch.search(input.value);
    if (r.tooShort || r.groups.length) return;
    var q = (input.value || "").trim();
    if (!DT_LOOKUP_ENDPOINT || !looksLikeMint(q)) return;
    out.innerHTML = ArchiveSearch.renderMiss(q, "") +
      '<p class="dim">Checking CoinGecko live for this CA…</p>';
    var url = DT_LOOKUP_ENDPOINT.replace(/\/+$/, "") +
      "/?ca=" + encodeURIComponent(q);
    var ctrl = (typeof AbortController !== "undefined")
      ? new AbortController() : null;
    var timer = ctrl
      ? setTimeout(function () { ctrl.abort(); }, 9000) : null;
    fetch(url, ctrl ? {signal: ctrl.signal} : {})
      .then(function (resp) {
        if (!resp.ok) throw new Error("http " + resp.status);
        return resp.json();
      })
      .then(function (data) {
        if (timer) clearTimeout(timer);
        if (my !== seq) return; // a newer keystroke owns the pane
        if (data && data.found) {
          out.innerHTML = ArchiveSearch.renderLive(data);
        } else {
          out.innerHTML = ArchiveSearch.renderMiss(q,
            "The live CoinGecko lookup was also tried — no token " +
            "found there for this CA either.");
        }
      })
      .catch(function () {
        if (timer) clearTimeout(timer);
        if (my !== seq) return;
        out.innerHTML = ArchiveSearch.renderMiss(q,
          "The live CoinGecko lookup is unavailable right now, so " +
          "only the archive was checked.");
      });
  }
  input.addEventListener("input", go);
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); go(); }
  });
})();
"""


# Step 17: case-detail overlay controls. Plain top-level
# functions like ArchiveSearch, so the rendered script stays
# exercisable headlessly. Panels are pre-rendered by detail_panel()
# and only shown/hidden here — no data is built client-side.
DETAIL_JS = r"""
function openCase(id) {
  var h = "#case/" + id;
  if (location.hash === h) { openDetail(id); }
  else { location.hash = h; }
}
function openDetail(id) {
  var ov = document.getElementById("detail-overlay");
  if (!ov) return;
  var panels = ov.querySelectorAll(".detail-panel");
  for (var i = 0; i < panels.length; i++) panels[i].hidden = true;
  var p = document.getElementById("detail-" + id);
  if (!p) return;
  p.hidden = false;
  ov.hidden = false;
  ov.scrollTop = 0;
  document.body.style.overflow = "hidden";
  if (/^\d+$/.test(String(id)) && location.hash !== "#case/" + id) {
    history.replaceState(null, "", "#case/" + id);
  }
  var slot = p.querySelector(".livechart");
  if (slot && window.ArchiveSearch && ArchiveSearch.loadLiveChartInto) {
    ArchiveSearch.loadLiveChartInto(slot);
  }
}
function closeDetail() {
  var ov = document.getElementById("detail-overlay");
  if (ov) ov.hidden = true;
  document.body.style.overflow = "";
  if (/^#case\//.test(location.hash)) {
    history.replaceState(null, "", location.pathname + location.search);
  }
}
function routeCase() {
  var m = location.hash.match(/^#case\/(\d+)$/);
  if (m) { openDetail(m[1]); }
  else {
    var ov = document.getElementById("detail-overlay");
    if (ov && !ov.hidden) closeDetail();
  }
}
window.addEventListener("hashchange", routeCase);
function copyText(btn) {
  var t = btn.getAttribute("data-copy") || "";
  function done() {
    var old = btn.textContent;
    btn.textContent = "copied";
    setTimeout(function () { btn.textContent = old; }, 1200);
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(t).then(done, done);
  } else {
    var ta = document.createElement("textarea");
    ta.value = t;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e) {}
    document.body.removeChild(ta);
    done();
  }
}
function copyCaseLink(btn) {
  btn.setAttribute("data-copy", location.href);
  copyText(btn);
}
function shareCase(btn) {
  var text = btn.getAttribute("data-share") || "";
  window.open("https://x.com/intent/post?text=" +
    encodeURIComponent(text + " " + location.href), "_blank");
}
document.addEventListener("keydown", function (e) {
  if (e.key === "Escape") closeDetail();
});
(function () {
  var ov = document.getElementById("detail-overlay");
  if (ov) {
    ov.addEventListener("click", function (e) {
      if (e.target === ov) closeDetail();
    });
  }
  routeCase();
})();
/* Virtual scroll: render only the visible grave rows. */
(function () {
  function escH(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];
    });
  }
  var RH = 56;
  document.querySelectorAll(".vbox[data-vlist]").forEach(function (box) {
    var dataEl = document.getElementById("vdata-" + box.getAttribute("data-vlist"));
    if (!dataEl) return;
    var rows = JSON.parse(dataEl.textContent);
    var inner = box.querySelector(".vinner");
    var stat = document.getElementById("vstat-" + box.getAttribute("data-vlist"));
    inner.style.height = (rows.length * RH) + "px";
    function render() {
      var st = box.scrollTop;
      var start = Math.max(0, Math.floor(st / RH) - 2);
      var end = Math.min(rows.length, Math.ceil((st + box.clientHeight) / RH) + 2);
      var h = "";
      for (var i = start; i < end; i++) {
        var c = rows[i];
        h += '<div class="vrow" role="button" tabindex="0" data-case="' + c.id +
          '" style="top:' + (i * RH) + 'px;height:' + RH + 'px">' +
          '<span style="color:var(--faint)">#' + c.id + '</span>' +
          '<span class="vname"><b>' + escH(c.name) + '</b>' +
          (c.fam ? ' <span class="famtag">' + escH(c.fam) + '</span>' : '') + '</span>' +
          '<span class="vhide">' + escH(c.birth) + ' — ' + escH(c.dead) + '</span>' +
          '<span class="vhide">peak ' + escH(c.peak) + '</span>' +
          '<span>' + escH(c.status) + '</span>' +
          '<span class="whint" style="margin-left:auto">case ›</span></div>';
      }
      inner.innerHTML = h;
      if (stat) stat.textContent = rows.length + " cases · only " +
        (end - start) + " rows rendered (virtual scroll)";
    }
    box.addEventListener("scroll", render);
    box.addEventListener("click", function (e) {
      var r = e.target.closest(".vrow");
      if (r) openCase(r.getAttribute("data-case"));
    });
    box.addEventListener("keydown", function (e) {
      var r = e.target.closest(".vrow");
      if (r && e.key === "Enter") openCase(r.getAttribute("data-case"));
    });
    render();
  });
})();
"""


def tile(num, label, sub):
    return (f'<div class="tile"><div class="tile-num">{esc(num)}</div>'
            f'<div class="tile-label">{esc(label)}</div>'
            f'<div class="tile-sub">{esc(sub)}</div></div>')


def stone(case, family_of):
    fam = family_of.get(case["id"])
    famtag = (f' <span class="famtag">{esc(fam)}</span>' if fam
              else "")
    rows = []
    if case["dex_id"]:
        rows.append(("Venue", esc(case["dex_id"])))
    if case["peak_volume"] is not None:
        rows.append((
            "Peak daily volume",
            f'{money(case["peak_volume"])} <span class="dim">on '
            f'{esc(day(case["peak_day"]))}</span>'))
    if case["kind"] == "resurrection":
        ev = case["evidence"]
        rows.append((
            "Dead since",
            f'{esc(day(case["dead_from"]))} · '
            f'{esc(case["dead_days"])} days under '
            f'{money(case["floor"])}/day'))
        rows.append((
            "Rose again",
            f'{esc(day(case["revived_at"]))} · '
            f'{money(ev.get("revival_daily_volume_usd"))} in a day'))
    else:
        dead_since = esc(day(case["dead_from"]))
        if case["days_dead"] is not None:
            dead_since += f' · {case["days_dead"]} days dead'
        rows.append(("Dead since", dead_since))
        if case["dead_days"] is not None:
            rows.append((
                "Quiet stretch",
                f'{case["dead_days"]} days under '
                f'{money(case["floor"])}/day (max '
                f'{money(case["quiet_max"])}/day)'))
    if case["latest_volume"] is not None:
        rows.append(("Latest reading",
                     f'{money(case["latest_volume"])}/24h'))
    dl = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows)
    risen = case["kind"] == "resurrection"
    return (
        f'<article class="stone clickable{" risen" if risen else ""}"'
        f' role="button" tabindex="0" data-case="{case["id"]}"'
        f' onclick="openCase({case["id"]})"'
        f' onkeydown="if(event.key===\'Enter\')openCase({case["id"]})">\n'
        f'<div class="rip">{"RISEN" if risen else "R.I.P."}</div>\n'
        f'<h3>{esc(case["name"])}{famtag}</h3>\n'
        f'<div class="dates">{esc(day(case["birth"]))} — '
        f'{esc(day(case["dead_from"]))}</div>\n'
        f"<dl>\n{dl}\n</dl>\n"
        f'<div class="addr" title="{esc(case["pool_address"])}">'
        f'{esc(short_addr(case["pool_address"]))}</div>\n'
        f'<div class="hint">Tap for chart &amp; full record</div>\n'
        f"</article>")


def svg_chart(case):
    """Key-points chart as inline SVG, drawn from the points the
    archive stored for this case (case['chart_points']). Linear
    scale: a dead token's flatline near zero is the true shape.
    Returns '' when fewer than two points exist."""
    pts = case.get("chart_points") or []
    if len(pts) < 2:
        return ""
    W, H = 560, 190
    PL, PR, PT, PB = 8, 8, 20, 36
    dates = [parse_ts(d + "T00:00:00Z") for d, _, _ in pts]
    t0, t1 = dates[0], dates[-1]
    span = max((t1 - t0).total_seconds(), 86400.0)
    vmax = max(v for _, v, _ in pts) * 1.12 or 1.0
    floor = case.get("floor") or QUIET_DAY_USD

    def X(dt):
        return PL + (W - PL - PR) * ((dt - t0).total_seconds() / span)

    def Y(v):
        return PT + (H - PT - PB) * (1 - v / vmax)

    parts = [f'<svg viewBox="0 0 {W} {H}" '
             f'xmlns="http://www.w3.org/2000/svg" role="img">']
    if 0 < floor < vmax:
        fy = Y(floor)
        parts.append(
            f'<line x1="{PL}" y1="{fy:.1f}" x2="{W - PR}" '
            f'y2="{fy:.1f}" stroke="#5f9e46" stroke-width="1" '
            f'stroke-dasharray="5 4"/>'
            f'<text x="{PL + 2}" y="{fy + 12:.1f}" fill="#77836e" '
            f'font-size="9" text-anchor="start">death floor '
            f'{esc(money(floor))}/day</text>')
    coords = " ".join(f"{X(dt):.1f},{Y(v):.1f}"
                      for dt, (_, v, _) in zip(dates, pts))
    parts.append(f'<polyline points="{coords}" fill="none" '
                 f'stroke="#9fe870" stroke-width="2"/>')
    placed = []
    peak_v = max(v for _, v, _ in pts)
    for i, (dt, (d, v, _lbl)) in enumerate(zip(dates, pts)):
        x, y = X(dt), Y(v)
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" '
            f'fill="#cfe3b8"/>')
        # Label collision guard: skip a value label that would
        # sit on an already-placed one (peak and last point
        # always keep theirs); clamp anchors at the edges so
        # labels never run off the chart.
        ly = y - 8
        if ly < 10:
            ly = y + 16
        clash = any(abs(x - px) < 76 and abs(ly - py) < 14
                    for px, py in placed)
        if clash and v != peak_v and i != len(pts) - 1:
            continue
        anchor = ("start" if x < PL + 44 else
                  "end" if x > W - PR - 44 else "middle")
        parts.append(
            f'<text x="{x:.1f}" y="{ly:.1f}" fill="#d9dcc9" '
            f'font-size="10" text-anchor="{anchor}">'
            f'{esc(money(v))}</text>')
        placed.append((x, ly))
    parts.append(
        f'<text x="{PL}" y="{H - 6}" fill="#77836e" font-size="9">'
        f'{esc(pts[0][0])}</text>'
        f'<text x="{W - PR}" y="{H - 6}" fill="#77836e" '
        f'font-size="9" text-anchor="end">{esc(pts[-1][0])}</text>')
    parts.append("</svg>")
    legend = " · ".join(f"{esc(d)}: {esc(lbl)}"
                        for d, _v, lbl in pts)
    return (f'<div class="chartbox">{"".join(parts)}'
            f'<p class="chartcap">Daily volume, key points only — '
            f'the detector archives these stored summary points, '
            f'not a full daily series. Points: {legend}.</p></div>')


def wallet_badges(wallet, g):
    if not wallet:
        return ""
    out = ""
    if wallet in (g.get("blacklist_wallets") or set()):
        out += (' <span class="badge b-blacklist">blacklist — '
                'death record</span>')
    elif wallet in (g.get("watchlist_wallets") or set()):
        out += (' <span class="badge b-watchlist">watchlist dev'
                '</span>')
    return out


def detail_panel(case, g, prev_case=None, next_case=None):
    fam_id = g["family_of"].get(case["id"])
    famtag = (f' <span class="famtag">{esc(fam_id)}</span>'
              if fam_id else "")
    kind_badge = ('<span class="badge b-risen">resurrected</span>'
                  if case["kind"] == "resurrection"
                  else '<span class="badge b-dead">dead</span>')
    creators = case.get("creators") or {}

    def addr_row(label, address):
        if not address:
            return (f"<dt>{esc(label)}</dt>"
                    f'<dd><span class="dim">not resolved</span></dd>')
        return (f"<dt>{esc(label)}</dt><dd>"
                f'<span class="addrrow">{esc(address)}</span>'
                f'<button class="copybtn" data-copy="'
                f'{esc(address)}" onclick="copyText(this)">copy'
                f"</button></dd>")

    def wallet_row(label, wallet):
        if not wallet:
            return (f"<dt>{esc(label)}</dt>"
                    f'<dd><span class="dim">not resolved</span></dd>')
        return (f"<dt>{esc(label)}</dt><dd>"
                f'<span class="addrrow">{esc(wallet)}</span>'
                f"{wallet_badges(wallet, g)}"
                f'<button class="copybtn" data-copy="'
                f'{esc(wallet)}" onclick="copyText(this)">copy'
                f"</button></dd>")

    rows = []
    if case["dex_id"]:
        rows.append(("Venue", esc(case["dex_id"])))
    rows.append(("Pool created", esc(day(case["birth"]))))
    if case["peak_volume"] is not None:
        rows.append(("Peak daily volume",
                     f'{money(case["peak_volume"])} '
                     f'<span class="dim">on '
                     f'{esc(day(case["peak_day"]))}</span>'))
    ev = case["evidence"]
    if case["kind"] == "resurrection":
        rows.append(("Quiet window",
                     f'{esc(day(case["dead_from"]))} — '
                     f'{esc(day(case["dead_to"]))} · '
                     f'{esc(case["dead_days"])} days under '
                     f'{money(case["floor"])}/day (max '
                     f'{money(case["quiet_max"])}/day)'))
        rows.append(("Rose again",
                     f'{esc(day(case["revived_at"]))} · '
                     f'{money(ev.get("revival_daily_volume_usd"))} '
                     f'in a day'))
    else:
        dead_since = esc(day(case["dead_from"]))
        if case["days_dead"] is not None:
            dead_since += f' · {case["days_dead"]} days dead'
        rows.append(("Dead since", dead_since))
        if case["dead_days"] is not None:
            rows.append(("Quiet stretch",
                         f'{case["dead_days"]} days under '
                         f'{money(case["floor"])}/day (max '
                         f'{money(case["quiet_max"])}/day)'))
    if case["latest_volume"] is not None:
        rows.append(("Latest reading",
                     f'{money(case["latest_volume"])}/24h'))
    rows.append(("Detected at", esc(day(case["detected_at"]))))
    dl = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows)

    fam_html = ""
    fam = next((f for f in g["families"]
                if f["family_id"] == fam_id), None)
    if fam and len(fam["member_cases"]) > 1:
        chips = []
        for m in fam["member_cases"]:
            if m["id"] == case["id"]:
                chips.append(
                    f'<span class="famchip current">'
                    f'{esc(m["name"])} (this one)</span>')
            else:
                chips.append(
                    f'<button class="famchip" '
                    f'onclick="openCase({m["id"]})">'
                    f'{esc(m["name"])}</button>')
        fam_html = (f"<dt>Family {esc(fam_id)} — "
                    f'{len(fam["member_cases"])} pools</dt>'
                    f'<dd><div class="famchips">'
                    f'{"".join(chips)}</div></dd>')
    elif fam_id:
        fam_html = (f"<dt>Family</dt><dd>{esc(fam_id)} — the only "
                    f"pool in its family so far</dd>")

    chart = svg_chart(case)
    if chart:
        # Step 25: the archived key-points chart gets its own
        # label, so it is never confused with the live chart
        # below it. The chart itself (svg_chart) is unchanged.
        chart = ('<p class="chartlabel">Death anatomy — archived '
                 'summary points</p>\n' + chart)
    else:
        chart = ('<p class="chartcap">No chart for this pool — '
                 'fewer than two stored volume points exist in '
                 'the archive.</p>')
    # Step 25: live chart for this case's pool, below the
    # archived chart. The slot carries the pool address and the
    # shared step-24 loader fills it when the panel opens
    # (openDetail triggers on .livechart slots).
    live_chart = (
        '<p class="chartlabel">Live chart — CoinGecko</p>\n'
        f'<div class="chartbox livechart" '
        f'id="live-chart-{case["id"]}" '
        f'data-pool="{esc(case["pool_address"])}">'
        '<p class="chartcap">The live chart loads when '
        'this panel opens.</p></div>')
    # Per-case page extras (Firli-approved layout 2026-12-12):
    # verdict from real fields, pre-buy API snippet, share/copy,
    # prev/next nav. Hash route #case/<id> makes it shareable.
    risen = case["kind"] == "resurrection"
    if risen:
        verdict = (
            f'This pool died on {day(case["dead_from"])} and rose '
            f'again on {day(case["revived_at"])} with '
            f'{money(ev.get("revival_daily_volume_usd"))} in a day. '
            f'A resurrection is not a clean bill of health — the '
            f'death record stays in the archive.')
    else:
        verdict = (
            f'This pool has been dead since '
            f'{day(case["dead_from"])}'
            + (f' ({case["days_dead"]} days)' if case["days_dead"]
               is not None else "")
            + (f', after peaking at {money(case["peak_volume"])}/day'
               f' on {day(case["peak_day"])}'
               if case["peak_volume"] is not None else "")
            + '. If its creator wallet launches a new token, this '
              'case is the record to check first.')
    api_target = (f'?ca={case["mint"]}' if case.get("mint")
                  else f'?pool={case["pool_address"]}')
    api_html = ""
    if LOOKUP_ENDPOINT:
        curl_cmd = f'curl "{LOOKUP_ENDPOINT}/{api_target}"'
        api_html = (
            '<div class="apibox"><div class="apihead">'
            '<h4>Check before you buy (API)</h4>'
            f'<button class="copybtn" data-copy="{esc(curl_cmd)}" '
            'onclick="copyText(this)">copy</button></div>'
            f'<pre>{esc(curl_cmd)}</pre>'
            '<p class="chartcap">Wallets, bots and AI agents '
            'can query this token before a transaction and get its '
            'archive status.</p></div>')
    share_text = (
        f'{case["name"]}: case #{case["id"]} in the Detective '
        f'Token archive — '
        + (f'rose again {day(case["revived_at"])}' if risen
           else f'dead since {day(case["dead_from"])}') + '.')
    nav_html = '<div class="case-nav">'
    if prev_case:
        nav_html += (f'<a href="#case/{prev_case["id"]}">'
                     f'← Previous case<br><b>'
                     f'{esc(prev_case["name"])}</b></a>')
    else:
        nav_html += '<a href="#" onclick="closeDetail();return false">← Back to the graves</a>'
    if next_case:
        nav_html += (f'<a href="#case/{next_case["id"]}">'
                     f'Next case →<br><b>'
                     f'{esc(next_case["name"])}</b></a>')
    else:
        nav_html += '<a href="#" onclick="closeDetail();return false">Back to the graves →</a>'
    nav_html += "</div>"
    big = (f'rose {day(case["revived_at"])}' if risen else
           (f'{case["days_dead"]} days dead'
            if case["days_dead"] is not None else "dead"))
    return (
        f'<div class="detail-panel" id="detail-{case["id"]}" '
        f'hidden>\n'
        f'<div class="case-top"><a href="#" '
        f'onclick="closeDetail();return false">'
        f'← Back to the graves</a>'
        f'<span class="case-url">#case/{case["id"]}</span></div>\n'
        f'<button class="detail-close" '
        f'onclick="closeDetail()">✕ close</button>\n'
        f'<div class="rip">'
        f'{"RISEN" if risen else "R.I.P."}'
        f'</div>\n'
        f'<h3>{esc(case["name"])}{famtag} {kind_badge}</h3>\n'
        f'<p class="chartcap">Case #{case["id"]}'
        + (f' · {esc(case["dex_id"])} pool' if case["dex_id"]
           else "")
        + '</p>\n'
        f'<div class="case-hero"><div class="case-tomb">'
        f'<div class="rip">{"RISEN" if risen else "R . I . P ."}</div>'
        f'<h4>{esc(case["name"])}</h4>'
        f'<div class="dates">{esc(day(case["birth"]))} — '
        f'{esc(day(case["dead_from"]))}</div>'
        f'<div class="big">{esc(big)}</div></div>'
        f'<div>{chart}</div></div>\n'
        f"{live_chart}\n"
        f"<dl>\n"
        f'{addr_row("Token mint (CA)", case.get("mint"))}\n'
        f'{addr_row("Pool address", case["pool_address"])}\n'
        f"{dl}\n</dl>\n"
        f"<dl>\n"
        f'{wallet_row("Token creator", creators.get("token_creator"))}\n'
        f'{wallet_row("Pool creator", creators.get("pool_creator"))}\n'
        f"{fam_html}\n</dl>\n"
        f'<div class="verdict{" risen" if risen else ""}">'
        f'<h4>Detective verdict</h4><p>{esc(verdict)}</p></div>\n'
        f"{api_html}\n"
        f'<div class="case-actions">'
        f'<button onclick="copyCaseLink(this)">Copy case link</button>'
        f'<button class="ghost" data-share="{esc(share_text)}" '
        f'onclick="shareCase(this)">Share to X</button></div>\n'
        f"{nav_html}\n"
        f"</div>")


# ---------------------------------------------------------------------------
# Step 19: resurrection-watch detail panels. A watch row opens the
# same overlay as a grave card (openDetail('watch-<n>')), with the
# pool's identity, its last stored readings, why the detector is
# watching it, and a chart drawn ONLY from the patrol snapshots
# actually stored for that pool — never interpolated. Most pools
# hold a single reading (the patrol sees each new pool briefly),
# so the panel usually shows the stats with a plain note that a
# chart needs at least two readings; the chart appears on its own
# once the patrol stores more.

def quiet_label(state_since, gen_dt):
    """Span from state_since to generation time in plain words
    ('under an hour', 'about 5 hours', 'about 3 days'); None when
    either timestamp is missing or the span is negative."""
    since = parse_ts(state_since)
    if since is None or gen_dt is None:
        return None
    hours = (gen_dt - since).total_seconds() / 3600.0
    if hours < 0:
        return None
    if hours < 1:
        return "under an hour"
    if hours < 24:
        return f"about {hours:.0f} hours"
    days = hours / 24.0
    if days < 2:
        return "about a day"
    return f"about {days:.0f} days"


def svg_watch_chart(w):
    """Patrol-snapshot chart as inline SVG: 24h volume at each
    stored snapshot for this watch pool, in time order, with the
    death floor dashed in. Linear scale, like the case charts.
    Returns '' when fewer than two stored volume readings exist —
    the caller prints the too-few-readings note instead."""
    pts = w.get("series") or []
    if len(pts) < 2:
        return ""
    W, H = 560, 190
    PL, PR, PT, PB = 8, 8, 20, 36
    dates = [parse_ts(ts) for ts, _ in pts]
    if any(d is None for d in dates):
        return ""
    t0, t1 = dates[0], dates[-1]
    span = max((t1 - t0).total_seconds(), 60.0)
    vmax = max(v for _, v in pts) * 1.12 or 1.0
    floor = QUIET_DAY_USD

    def X(dt):
        return PL + (W - PL - PR) * ((dt - t0).total_seconds() / span)

    def Y(v):
        return PT + (H - PT - PB) * (1 - v / vmax)

    def stamp(ts):
        return ts[:16].replace("T", " ")

    parts = [f'<svg viewBox="0 0 {W} {H}" '
             f'xmlns="http://www.w3.org/2000/svg" role="img">']
    if 0 < floor < vmax:
        fy = Y(floor)
        parts.append(
            f'<line x1="{PL}" y1="{fy:.1f}" x2="{W - PR}" '
            f'y2="{fy:.1f}" stroke="#5f9e46" stroke-width="1" '
            f'stroke-dasharray="5 4"/>'
            f'<text x="{PL + 2}" y="{fy + 12:.1f}" fill="#77836e" '
            f'font-size="9" text-anchor="start">death floor '
            f'{esc(money(floor))}/day</text>')
    coords = " ".join(f"{X(dt):.1f},{Y(v):.1f}"
                      for dt, (_, v) in zip(dates, pts))
    parts.append(f'<polyline points="{coords}" fill="none" '
                 f'stroke="#9fe870" stroke-width="2"/>')
    # Dots: every reading when there are few, otherwise first,
    # last and the peak — the line itself always uses all points.
    if len(pts) <= 40:
        dot_idx = set(range(len(pts)))
    else:
        peak_i = max(range(len(pts)), key=lambda i: pts[i][1])
        dot_idx = {0, len(pts) - 1, peak_i}
    for i in sorted(dot_idx):
        dt, (ts, v) = dates[i], pts[i]
        x, y = X(dt), Y(v)
        parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" '
            f'fill="#cfe3b8"/>')
        if i in (0, len(pts) - 1) or v == max(
                vv for _, vv in pts):
            anchor = ("start" if x < PL + 44 else
                      "end" if x > W - PR - 44 else "middle")
            ly = y - 8 if y - 8 >= 10 else y + 16
            parts.append(
                f'<text x="{x:.1f}" y="{ly:.1f}" '
                f'fill="#d9dcc9" font-size="10" '
                f'text-anchor="{anchor}">{esc(money(v))}</text>')
    parts.append(
        f'<text x="{PL}" y="{H - 6}" fill="#77836e" font-size="9">'
        f'{esc(stamp(pts[0][0]))}</text>'
        f'<text x="{W - PR}" y="{H - 6}" fill="#77836e" '
        f'font-size="9" text-anchor="end">'
        f'{esc(stamp(pts[-1][0]))}</text>')
    parts.append("</svg>")
    return (f'<div class="chartbox">{"".join(parts)}'
            f'<p class="chartcap">24h volume at each patrol '
            f'snapshot — {len(pts)} stored readings, '
            f'{esc(stamp(pts[0][0]))} to {esc(stamp(pts[-1][0]))} '
            f'UTC. Drawn only from readings the patrol actually '
            f'stored; nothing is filled in between them.</p></div>')


def watch_panel(w, idx):
    """One resurrection-watch detail panel, in the step-17
    overlay. The pair name is the only identifier shown; the
    panel id (detail-watch-<idx>) is internal wiring."""
    state_badge = ('<span class="badge b-dead">dead</span>'
                   if w["state"] == "dead"
                   else '<span class="badge b-fading">fading</span>')

    def addr_row(label, address):
        if not address:
            return (f"<dt>{esc(label)}</dt>"
                    f'<dd><span class="dim">not resolved</span></dd>')
        return (f"<dt>{esc(label)}</dt><dd>"
                f'<span class="addrrow">{esc(address)}</span>'
                f'<button class="copybtn" data-copy="'
                f'{esc(address)}" onclick="copyText(this)">copy'
                f"</button></dd>")

    rows = []
    if w["dex_id"]:
        rows.append(("Venue", esc(w["dex_id"])))
    rows.append(("Pool created", esc(day(w["created"]))))
    latest = f'{money(w["volume"])}/24h volume'
    if w["reserve"] is not None:
        latest += f' · {money(w["reserve"])} pool reserve'
    rows.append(("Latest reading", latest))
    if w["peak_volume"] is not None:
        rows.append(("Highest reading we stored",
                     f'{money(w["peak_volume"])}/24h'))
    if w["state_since"]:
        quiet = esc(day(w["state_since"]))
        if w["quiet_label"]:
            quiet += f' · {esc(w["quiet_label"])} now'
        rows.append(("Quiet since", quiet))
    rows.append(("Patrol readings stored",
                 f'{w["readings"]:,}'))
    dl = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows)

    th = w["thresholds"] or {}
    need_n = th.get("dead_min_consec_snapshots") or 4
    need_min = th.get("dead_min_span_min") or 90
    dead_reserve = th.get("dead_max_reserve_usd") or 1000
    pct = 100.0 * w["volume"] / QUIET_DAY_USD
    if w["state"] == "dead":
        why = (
            f"The detector has already classified this pool dead "
            f"from its own patrol readings — quiet readings in a "
            f"row, spanning at least {need_min:.0f} minutes, with "
            f"the pool reserve under {money(dead_reserve)}. It is "
            f"not one of the confirmed records above (those come "
            f"from the long-history check), and it stays on the "
            f"watch for one reason: a dead pool that starts "
            f"trading again is exactly a resurrection. Its latest "
            f"reading is {money(w['volume'])}/24h — {pct:.0f}% of "
            f"the {money(QUIET_DAY_USD)}/day line.")
    else:
        why = (
            f"The detector calls a pool fading when its trading "
            f"has gone quiet but death is not proven yet. This "
            f"watch lists the quiet pools closest to the "
            f"{money(QUIET_DAY_USD)}/day line: under that line a "
            f"pool counts as quiet, and it is only called dead "
            f"after at least {need_n:.0f} quiet patrol readings "
            f"in a row spanning {need_min:.0f} minutes or more, "
            f"with its pool reserve under {money(dead_reserve)}. "
            f"{w['name']} last read {money(w['volume'])}/24h — "
            f"{pct:.0f}% of the line — so it sits near the top of "
            f"the watch: climb back above the line and hold, and "
            f"it becomes a resurrection candidate; stay quiet "
            f"across enough readings, and it becomes a grave.")

    series = w["series"]
    if len(series) >= 2:
        earlier = [v for _, v in series[:-1]]
        base = sum(earlier) / len(earlier)
        last_v = series[-1][1]
        if base > 0:
            change = 100.0 * (last_v - base) / base
            trend = (f"Latest reading {money(last_v)}/24h against "
                     f"a {money(base)}/24h average over the "
                     f"{len(earlier)} earlier readings — "
                     f"{'up' if change >= 0 else 'down'} "
                     f"{abs(change):.0f}%.")
        else:
            trend = (f"The earlier readings averaged "
                     f"{money(base)}/24h; the latest is "
                     f"{money(last_v)}/24h.")
    elif w["readings"]:
        trend = ("Only one patrol reading is stored for this pool "
                 "so far, so there is no trend to show yet.")
    else:
        trend = ("No patrol reading is stored for this pool yet, "
                 "so there is no trend to show.")
    chart = svg_watch_chart(w)
    if not chart:
        chart = ('<p class="chartcap">No chart yet — the patrol '
                 'has stored only '
                 f'{w["readings"]} reading'
                 f'{"s" if w["readings"] != 1 else ""} for this '
                 'pool, and a chart needs at least two. One will '
                 'appear here on its own once more readings '
                 'land.</p>')
    return (
        f'<div class="detail-panel" id="detail-watch-{idx}" '
        f'hidden>\n'
        f'<button class="detail-close" '
        f'onclick="closeDetail()">✕ close</button>\n'
        f'<div class="rip">ON THE WATCH</div>\n'
        f'<h3>{esc(w["name"])} {state_badge}</h3>\n'
        f"<dl>\n"
        f'{addr_row("Token mint (CA)", w["mint"])}\n'
        f'{addr_row("Pool address", w["pool_address"])}\n'
        f"{dl}\n</dl>\n"
        f'<p style="color:#b9bfa9;line-height:1.55">'
        f'{esc(why)}</p>\n'
        f"{chart}\n"
        f'<dl>\n<dt>Recent trend</dt><dd>{esc(trend)}</dd>\n'
        f"</dl>\n"
        f"</div>")


# ---------------------------------------------------------------------------
# Step 24: Early Warning detail panels. A flagged row opens the
# same overlay (openDetail('flag-<n>')) with the fading pool's
# identity, the dev wallet in full with a copy button and its
# archive badges, and the dev's confirmed cases — each a chip
# that swaps the overlay to that case's step-17 panel.

def flag_panel(f, idx, g):
    def addr_row(label, address):
        if not address:
            return (f"<dt>{esc(label)}</dt>"
                    f'<dd><span class="dim">not resolved</span></dd>')
        return (f"<dt>{esc(label)}</dt><dd>"
                f'<span class="addrrow">{esc(address)}</span>'
                f'<button class="copybtn" data-copy="'
                f'{esc(address)}" onclick="copyText(this)">copy'
                f"</button></dd>")

    rows = []
    pair = f["name"]
    if f["symbol"] or f["quote"]:
        pair = f'{f["symbol"] or "?"} / {f["quote"] or "?"}'
    rows.append(("Pair", esc(pair)))
    if f["dex"]:
        rows.append(("Venue", esc(f["dex"])))
    rows.append(("Detector state",
                 "fading — volume collapsing, death not proven"))
    dl = "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows)

    wallet = f["wallet"]
    wallet_dd = (
        f'<span class="addrrow">{esc(wallet)}</span>'
        f"{wallet_badges(wallet, g)}"
        f'<button class="copybtn" data-copy="{esc(wallet)}" '
        f'onclick="copyText(this)">copy</button>')
    role_note = (f'Flagged as this pool\'s {esc(f["role"])} — '
                 f'this wallet already has a death record in the '
                 f'archive.')

    chips = []
    for entry in g["wallet_cases"].get(wallet, []):
        if entry["kind"] == "resurrection":
            txt = (f'{entry["name"]} — died '
                   f'{entry["dead_from"] or "—"}, rose again')
        else:
            txt = (f'{entry["name"]} — dead since '
                   f'{entry["dead_from"] or "—"}')
        chips.append(
            f'<button class="famchip" '
            f'onclick="openDetail({entry["id"]})">'
            f'{esc(txt)}</button>')
    cases_html = ""
    if chips:
        cases_html = (
            f"<dt>This dev's confirmed cases — tap one for its "
            f"full record</dt>"
            f'<dd><div class="famchips">{"".join(chips)}</div></dd>')
    # Step 25: live chart for the flagged pool, same
    # shared loader as the case panels (openDetail triggers on
    # .livechart slots when the panel opens).
    live_chart = (
        '<p class="chartlabel">Live chart — CoinGecko</p>\n'
        f'<div class="chartbox livechart" '
        f'id="live-chart-flag-{idx}" '
        f'data-pool="{esc(f["pool_address"])}">'
        '<p class="chartcap">The live chart loads when '
        'this panel opens.</p></div>')
    return (
        f'<div class="detail-panel" id="detail-flag-{idx}" '
        f'hidden>\n'
        f'<button class="detail-close" '
        f'onclick="closeDetail()">✕ close</button>\n'
        f'<div class="rip">EARLY WARNING</div>\n'
        f'<h3>{esc(f["name"])} '
        f'<span class="badge b-fading">fading</span></h3>\n'
        f"<dl>\n"
        f'{addr_row("Pool address", f["pool_address"])}\n'
        f"{dl}\n</dl>\n"
        f"{live_chart}\n"
        f"<dl>\n"
        f'<dt>Dev wallet ({esc(f["role"])})</dt><dd>{wallet_dd}'
        f'<div class="dim" style="margin-top:.3rem">'
        f'{role_note}</div></dd>\n'
        f"{cases_html}\n</dl>\n"
        f"</div>")


# ---------------------------------------------------------------------------
# Step 18: plain-language family plots. Everything below is derived
# at build time from the family signature + family_links rows — no
# per-family text is written by hand, so the section stays truthful
# when genealogy re-runs and families change shape.
#
# Link-score bands (the reader-facing legend). Genealogy links a
# pair at LINK_MIN_SCORE = 4.0; the strongest links observed in the
# archive reach ~16.5 (same creator +6 and same token +5 dominate).
#   >= 14  Almost certain — almost certainly the same hand
#   >= 10  Strong
#   >=  7  Moderate
#   >=  4  Weak — just above the grouping threshold
# ---------------------------------------------------------------------------

SCORE_BANDS = [
    (14.0, "Almost certain", "14 +",
     "almost certainly the same hand behind both pools"),
    (10.0, "Strong", "10 – 14",
     "a strong link — several hard-to-fake traits in common"),
    (7.0, "Moderate", "7 – 10",
     "a moderate link — real traits in common, not conclusive "
     "on its own"),
    (4.0, "Weak", "4 – 7",
     "a weak link — just above the 4.0 minimum a pair needs to "
     "count as linked at all"),
]


def score_band(score):
    for lo, label, _rng, _gloss in SCORE_BANDS:
        if score >= lo:
            return label
    return SCORE_BANDS[-1][1]


def signal_points(sig):
    """Points one recorded link signal contributed, mirroring
    genealogy.py's weights — used only to explain, in words, how
    a stored link score was built. None for a signal this
    explainer does not know."""
    if sig.startswith("same_creator_wallet:"):
        return 6.0
    m = re.fullmatch(r"births_(\d+)d_apart", sig or "")
    if m:
        return 1.0 if int(m.group(1)) <= 14 else 0.5
    return {
        "same_base_token": 5.0,
        "same_base_symbol": 3.0,
        "same_dex": 1.0,
        "same_quote_symbol": 1.0,
        "same_peak_volume_band": 1.0,
        "adjacent_peak_volume_band": 0.5,
        "same_name_style": 0.5,
        "similar_early_volume_shape": 1.0,
    }.get(sig)


def signal_phrase(sig):
    """One recorded link signal, in plain words."""
    if sig.startswith("same_creator_wallet:"):
        kinds = sig.split(":", 1)[1].split("+")
        made = []
        if "token_creator" in kinds:
            made.append("both tokens")
        if "pool_creator" in kinds:
            made.append("both pools")
        cross = any(k in kinds for k in
                    ("token_vs_pool_creator",
                     "pool_vs_token_creator"))
        if made and cross:
            return ("the same wallet created " + join_and(made)
                    + ", and it also created one pool's token "
                      "and the other pool itself")
        if made:
            return "the same wallet created " + join_and(made)
        if cross:
            return ("the same wallet created one pool's token "
                    "and the other pool itself")
        return "the same creator wallet was involved in both"
    m = re.fullmatch(r"births_(\d+)d_apart", sig or "")
    if m:
        gap = int(m.group(1))
        if gap == 0:
            return "launched on the same day"
        return (f"launched {gap} day"
                f"{'s' if gap != 1 else ''} apart")
    return {
        "same_base_token": "built on the very same token",
        "same_base_symbol": "share the same token symbol",
        "same_dex": "launched on the same exchange",
        "same_quote_symbol":
            "traded against the same partner token",
        "same_peak_volume_band":
            "peaked in the same daily-volume range",
        "adjacent_peak_volume_band":
            "peaked in neighbouring daily-volume ranges",
        "same_name_style": "their names follow the same style",
        "similar_early_volume_shape":
            "their first days of trading rose and fell alike",
    }.get(sig, sig.replace("_", " "))


# Signature link-signal keys grouped for the "why they're grouped"
# line, in tie-break order (hardest evidence first).
_SIGNAL_GROUPS = [
    ("creator", "the same creator wallets keep showing up"),
    ("base_token", "the same token underneath them"),
    ("births", "they were launched close together"),
    ("dex", "the same exchange"),
    ("shape", "their early trading patterns look alike"),
    ("peak", "their peaks landed in the same volume range"),
    ("quote", "the same trading partner"),
    ("symbol", "the same token symbol"),
    ("name", "the same naming style"),
]


def _signal_group(key):
    if key.startswith("same_creator_wallet"):
        return "creator"
    return {
        "same_base_token": "base_token",
        "same_base_symbol": "symbol",
        "births_close_together": "births",
        "same_dex": "dex",
        "similar_early_volume_shape": "shape",
        "same_peak_volume_band": "peak",
        "adjacent_peak_volume_band": "peak",
        "same_quote_symbol": "quote",
        "same_name_style": "name",
    }.get(key)


def why_grouped(sig):
    counts = sig.get("link_signals") or {}
    agg = {}
    for key, n in counts.items():
        grp = _signal_group(key)
        if grp:
            agg[grp] = agg.get(grp, 0) + n
    if not agg:
        return ""
    order = {g: i for i, (g, _p) in enumerate(_SIGNAL_GROUPS)}
    phrases = dict(_SIGNAL_GROUPS)
    top = sorted(agg.items(),
                 key=lambda kv: (-kv[1], order[kv[0]]))[:3]
    return ("Why they're grouped: mostly linked by "
            + " · ".join(phrases[g] for g, _n in top) + ".")


def span_phrase(first, last):
    """Elapsed time between two datetimes, in plain words."""
    if not first or not last:
        return ""
    d = (last - first).total_seconds() / 86400.0
    if d < 1:
        return "on the same day"
    if d <= 2:
        return "within 2 days"
    if d <= 21:
        return f"{round(d)} days apart"
    if d <= 60:
        return f"{round(d / 7)} weeks apart"
    if d <= 550:
        return f"{round(d / 30.44)} months apart"
    return f"{d / 365.25:.1f} years apart"


def month_year(dt):
    return dt.strftime("%b %Y") if dt else "—"


def family_headline(fam, members):
    sig = fam["signature"]
    n = len(fam["members"])
    deaths = [c for c in members if c["kind"] == "death"]
    risen = [c for c in members if c["kind"] == "resurrection"]
    if n > 1 and len(deaths) == n:
        outcome = "all dead" if n > 2 else "both dead"
    elif n > 1 and len(risen) == n:
        outcome = ("all back from the dead" if n > 2
                   else "both back from the dead")
    elif deaths and risen:
        outcome = (f"{len(deaths)} dead, {len(risen)} back from "
                   f"the dead")
    else:
        outcome = ""
    if n == 1:
        return "One pool, a family of one"
    tokens = sig.get("base_tokens") or []
    token_creators = sig.get("token_creators") or []
    creator_wallets = sig.get("creator_wallets") or []
    span = sig.get("birth_span") or {}
    launched = span_phrase(parse_ts(span.get("earliest")),
                           parse_ts(span.get("latest")))
    if len(tokens) == 1 and len(token_creators) == 1:
        tail = " · ".join(
            x for x in (f"launched {launched}" if launched else "",
                        outcome) if x)
        return (f"{n} pools, one token, one creator"
                + (f" — {tail}" if tail else ""))
    if n >= 10 and (len(tokens) > 1 or len(creator_wallets) > 3):
        head = (f"{n} pools woven into one web — several clusters "
                f"chained together by shared creator wallets and "
                f"tokens, not one single developer")
        return head + (f" · {outcome}" if outcome else "")
    if len(tokens) == 1:
        trait = "all built on one token"
    elif len(token_creators) == 1:
        trait = "one creator wallet behind them all"
    elif len(sig.get("base_symbols") or []) == 1:
        trait = "all sharing one token symbol"
    else:
        trait = "linked by shared wallets, tokens and timing"
    bits = [trait]
    if launched:
        bits.append(f"launched {launched}")
    head = f"{n} pools, one family — " + ", ".join(bits)
    return head + (f" · {outcome}" if outcome else "")


def family_facts(fam, members):
    sig = fam["signature"]
    bits = []
    span = sig.get("birth_span") or {}
    first = parse_ts(span.get("earliest"))
    last = parse_ts(span.get("latest"))
    if first and last:
        if first.date() == last.date():
            bits.append(f"All launched on {day(span['earliest'])}.")
        elif (first.year, first.month) == (last.year, last.month):
            bits.append(f"Launched in {month_year(first)}.")
        else:
            bits.append(f"Launched between {month_year(first)} "
                        f"and {month_year(last)}.")
    deaths = [c for c in members if c["kind"] == "death"]
    if deaths:
        d0 = parse_ts(min(c["dead_from"] for c in deaths))
        d1 = parse_ts(max(c["dead_from"] for c in deaths))
        if d0 and d1 and (d0.year, d0.month) == (d1.year, d1.month):
            bits.append(f"They died in {month_year(d0)}.")
        elif d0 and d1:
            bits.append(f"They died between {month_year(d0)} and "
                        f"{month_year(d1)}.")
    band_label = band_range_label(sig.get("peak_volume_bands"))
    if band_label:
        bits.append(f"Their busiest days saw {band_label} of "
                    f"trading.")
    return " ".join(bits)


def member_chips(members):
    chips = "".join(
        f'<button class="famchip" onclick="openDetail({c["id"]})">'
        f'{esc(c["name"])}</button>' for c in members)
    return ('<p class="blocklabel">The pools in this family — '
            'tap one for its full record</p>'
            f'<div class="famchips">{chips}</div>')


def strength_summary(fam, by_id):
    links = fam.get("links") or []
    if not links:
        return ""
    counts = {label: 0 for _lo, label, _r, _g in SCORE_BANDS}
    for l in links:
        counts[score_band(l["score"])] += 1
    cells = []
    for _lo, label, _rng, gloss in SCORE_BANDS:
        if counts[label]:
            cells.append(
                f'<div class="cell"><div class="num">'
                f'{counts[label]}</div><div class="lab">'
                f'{esc(label)}</div><div class="sub">'
                f'{esc(gloss)}</div></div>')
    top = links[0]
    a = by_id.get(top["a"], {}).get("name", "one pool")
    b = by_id.get(top["b"], {}).get("name", "another pool")
    strongest = (
        f'<p class="strongest">Strongest link: <b>{esc(a)}</b> ↔ '
        f'<b>{esc(b)}</b> — score {top["score"]:g} '
        f'({esc(score_band(top["score"]).lower())}).</p>')
    return ('<p class="blocklabel">How strong are the links?</p>'
            f'<div class="strength">{"".join(cells)}</div>'
            + strongest)


def link_breakdown(link, by_id):
    """The worked example: how the family's strongest link score
    is built, from the signals recorded for that pair in
    family_links. Point values are shown only when the known
    weights add back up to the stored score — never invented."""
    a = by_id.get(link["a"], {}).get("name", "one pool")
    b = by_id.get(link["b"], {}).get("name", "another pool")
    rows, total, known = [], 0.0, True
    for sig in link["signals"]:
        pts = signal_points(sig)
        if pts is None:
            known = False
            continue
        total += pts
        rows.append((signal_phrase(sig), pts))
    rows.sort(key=lambda r: -r[1])
    out = ['<p class="techlabel">How the strongest link is '
           'built</p>',
           f'<p><b>{esc(a)}</b> ↔ <b>{esc(b)}</b> — score '
           f'{link["score"]:g}:</p>']
    if known and abs(total - link["score"]) <= 0.01:
        body = "".join(
            f'<div class="row"><span>{esc(phrase)}</span>'
            f'<span class="pts">+{pts:g}</span></div>'
            for phrase, pts in rows)
        body += (f'<div class="row total"><span>Total</span>'
                 f'<span class="pts">{link["score"]:g}</span></div>')
        out.append(f'<div class="scorebreak">{body}</div>')
        out.append(
            '<p>These are the signals recorded for this pair when '
            'the family tree was computed — the points above are '
            'exactly what the score is made of.</p>')
    else:
        phrases = join_and([signal_phrase(s)
                            for s in link["signals"]])
        out.append(f"<p>What the two pools share: {esc(phrases)}"
                   f".</p>")
    return "".join(out)


def family_technical(fam, by_id):
    links = fam.get("links") or []
    if not links:
        return ""
    legend_rows = "".join(
        f'<div class="lrow"><span class="lband">{esc(rng)}</span>'
        f'<span><b>{esc(label)}</b> — {esc(gloss)}.</span></div>'
        for _lo, label, rng, gloss in SCORE_BANDS)
    legend = (
        '<p class="techlabel">What the scores mean</p>'
        '<p>Every pair of pools in a family gets a <b>link '
        'score</b>: points for what the two pools share. The same '
        'creator wallet is worth the most (+6), then the same '
        'token (+5), the same symbol (+3), and +1 or +0.5 for '
        'smaller matches — the same exchange, a similar peak, a '
        'similar start in life. A pair needs at least <b>4.0</b> '
        'to count as linked at all.</p>'
        f'<div class="legend">{legend_rows}</div>')
    grid = "".join(
        f'<span class="scorecell">{l["score"]:g}</span>'
        for l in links)
    scores = (
        f'<p class="techlabel">Every link score in this family '
        f'({len(links)} linked pairs)</p>'
        f'<div class="scoregrid">{grid}</div>')
    return ("<details><summary>Technical details — link scores, "
            "and how the strongest one is built</summary>"
            + legend + link_breakdown(links[0], by_id) + scores
            + "</details>")


def recurrence_note(fam):
    th, sh = fam["token_hits"], fam["symbol_only_hits"]
    if th == 0 and sh == 0:
        return ("No other pool in the archive runs on this "
                "family's token or shares its symbol.")
    bits = []
    if th:
        bits.append(f"{th} other "
                    f"{'pool runs' if th == 1 else 'pools run'} "
                    f"on this family's token")
    if sh:
        bits.append(f"{sh} more only share its symbol")
    return ("In the wider archive, " + " and ".join(bits) + ". "
            "They are counted, not flagged — a pool is only "
            "flagged when its own match is strong.")


def family_plot(fam):
    members = fam["member_cases"]
    by_id = {c["id"]: c for c in members}
    parts = ['<div class="plot">']
    parts.append(
        f"<h3>{esc(family_headline(fam, members))}</h3>")
    why = why_grouped(fam["signature"])
    if why:
        parts.append(f'<p class="famwhy">{esc(why)}</p>')
    facts = family_facts(fam, members)
    if facts:
        parts.append(f'<p class="famfacts">{esc(facts)}</p>')
    if members:
        parts.append(member_chips(members))
    parts.append(strength_summary(fam, by_id))
    parts.append(
        f'<p class="famnote">{esc(recurrence_note(fam))}</p>')
    parts.append(family_technical(fam, by_id))
    parts.append(
        f'<p class="addr">Family record {esc(fam["family_id"])}'
        f'</p>')
    parts.append("</div>")
    return "\n".join(p for p in parts if p)


def plain_bullet(line):
    """An analysis markdown bullet as plain dashboard text: drop
    the '- ' marker and any **bold** / `code` markers."""
    text = line.strip()
    if text.startswith("- "):
        text = text[2:]
    return text.replace("**", "").replace("`", "").strip()



def virtual_list(cases, family_of, list_id):
    """Virtual-scrolled case list: rows ship as JSON, the browser
    renders only the visible slice (see DETAIL_JS)."""
    rows = []
    for c in cases:
        if c["kind"] == "resurrection":
            status = f'rose {day(c["revived_at"])}'
        elif c["days_dead"] is not None:
            status = f'{c["days_dead"]} days dead'
        else:
            status = "dead"
        rows.append({
            "id": c["id"], "name": c["name"],
            "fam": family_of.get(c["id"]) or "",
            "birth": day(c["birth"]), "dead": day(c["dead_from"]),
            "peak": money(c["peak_volume"])
                    if c["peak_volume"] is not None else "—",
            "status": status})
    data = json.dumps(rows, separators=(",", ":"),
                      ensure_ascii=True).replace("</", "<\\/")
    return (f'<script type="application/json" id="vdata-{list_id}">'
            f'{data}</script>'
            f'<div class="vbox" data-vlist="{list_id}">'
            f'<div class="vinner"></div></div>'
            f'<div class="vstat" id="vstat-{list_id}"></div>')


def render(g):
    sc = g["state_counts"]
    deaths, resurrections = g["deaths"], g["resurrections"]
    L = []
    _sec = [0]

    def sec_head(title_html, hint=""):
        """Step 26: numbered section head, draft style. The
        counter keeps the numbers sequential even when a
        section (risen, analysis) is conditional."""
        _sec[0] += 1
        head = (f'<div class="sec-head"><span class="no">'
                f'{_sec[0]:02d}</span><h2>{title_html}</h2>')
        if hint:
            head += f'<span class="hint">{esc(hint)}</span>'
        return head + "</div>"
    L.append("<!DOCTYPE html>")
    L.append('<html lang="en">')
    L.append("<head>")
    L.append('<meta charset="utf-8">')
    L.append('<meta name="viewport" content="width=device-width, '
             'initial-scale=1">')
    L.append('<meta name="color-scheme" content="dark">')
    L.append("<title>Detective Token — the Solana pool "
             "graveyard</title>")
    L.append(f"<style>{CSS}</style>")
    L.append("</head>")
    L.append("<body>")
    L.append('<div class="wrap">')
    # Step 26 hero: the moonlit graveyard. Stars are placed by a
    # seeded RNG, so the sky is identical on every regeneration
    # and the scene stays fully static — no script, no requests.
    rng = random.Random(20261209)
    star_bits = []
    for _ in range(64):
        sz = 3 if rng.random() < 0.15 else 2
        star_bits.append(
            f'<i style="left:{rng.uniform(0, 100):.1f}%;'
            f'top:{rng.uniform(0, 60):.1f}%;width:{sz}px;'
            f'height:{sz}px;opacity:{rng.uniform(0.3, 0.95):.2f}">'
            f'</i>')
    L.append('<header class="hero">')
    L.append(f'<div class="stars" aria-hidden="true">'
             f'{"".join(star_bits)}</div>')
    L.append(HERO_STRING_SVG)
    L.append('<div class="moon" role="img" aria-label="Full moon '
             'over the graveyard"></div>')
    L.append(HERO_GROUND_SVG)
    L.append('<div class="fog" aria-hidden="true"></div>')
    L.append('<div class="hero-inner">')
    L.append('<div class="case-tag"><span class="dot"></span>'
             'SOLANA · POOL PATROL · DEATH ARCHIVE</div>')
    L.append('<h1>DETECTIVE <span class="shift">TOKEN</span></h1>')
    L.append('<p class="tagline">An autonomous agent that patrols '
             'Solana liquidity pools, proves which ones have died, '
             'investigates their family ties, and watches the graves '
             'for resurrections.</p>')
    L.append('<div class="layers"><span>PATROL</span>'
             '<span class="arr">→</span><span>INVESTIGATION</span>'
             '<span class="arr">→</span><span>REPORT</span>'
             '<span class="arr">→</span><span>ANALYSIS</span></div>')
    L.append('</div>')
    L.append("</header>")

    # ---- Token CA search ------------------------------------------
    L.append("<section>")
    L.append(sec_head("Search the archive — token CA",
                      "click a result to open its full record"))
    if LOOKUP_ENDPOINT:
        L.append('<p style="color:#b9bfa9">Every pool in the archive '
                 'is embedded in this page. Paste a token contract '
                 'address (CA / mint), a pool address, or a symbol — '
                 'the archive search runs locally in your browser. '
                 'If a CA is not in the archive yet, the page asks '
                 'CoinGecko live (through a small proxy that keeps '
                 'the API key server-side) for the token, its pools '
                 'and its creator wallet, and warns you when the '
                 'token or its developer has a death record here.</p>')
    else:
        L.append('<p style="color:#b9bfa9">Every pool in the archive '
                 'is embedded in this page. Paste a token contract '
                 'address (CA / mint), a pool address, or a symbol — '
                 'the search runs locally in your browser; no request '
                 'leaves the page.</p>')
    L.append('<div class="searchbox"><input id="ca-q" type="text" '
             'autocomplete="off" spellcheck="false" '
             'placeholder="Paste a token CA (mint), pool address, '
             'or symbol…"></div>')
    L.append('<div id="ca-results"></div>')
    L.append("</section>")

    # ---- The grounds, in numbers --------------------------------
    L.append("<section>")
    L.append(sec_head("The grounds, in numbers",
                      "the archive, at a glance"))

    def ledger_row(label, sub, num_html):
        return (f'<div class="ledger-row"><div class="what">'
                f'<b>{esc(label)}</b>{esc(sub)}</div>'
                f'<div class="num">{num_html}</div></div>')

    rows = [
        ledger_row("Pools archived", "Solana pools under patrol",
                   f'{g["pools_total"]:,}'),
        ledger_row("Snapshots stored",
                   "patrol readings in the archive",
                   f'{g["snapshots_total"]:,}'),
        ledger_row(
            "Candidates checked",
            f'{g["candidates_remaining"]:,} history candidates '
            f'remaining',
            f'{g["candidates_checked"]:,} <small>/ '
            f'{g["candidates_total"]:,}</small>'),
        ledger_row(
            "Confirmed records",
            "proven from CoinGecko daily OHLCV",
            f'<span class="red">{len(deaths)}</span> '
            f'<small>deaths</small> · '
            f'<span class="acid">{len(resurrections)}</span> '
            f'<small>resurrections</small>'),
    ]
    states_num = (f'<span class="acid">{sc.get("active", 0):,}</span> '
                  f'<small>active</small> · '
                  f'<span class="amber">{sc.get("fading", 0):,}</span> '
                  f'<small>fading</small>')
    if sc.get("dead"):
        states_num += (f' · <span class="red">{sc["dead"]:,}</span> '
                       f'<small>dead</small>')
    rows.append(ledger_row("Archive states",
                           "latest detector classification",
                           states_num))
    ledger = f'<div class="ledger">{"".join(rows)}'
    total_states = sum(sc.get(k, 0)
                       for k in ("active", "fading", "dead"))
    if total_states:
        def state_pct(k):
            return 100.0 * sc.get(k, 0) / total_states

        ledger += (
            f'<div class="states" aria-hidden="true">'
            f'<i class="a" style="width:{state_pct("active"):.1f}%">'
            f'</i>'
            f'<i class="f" style="width:{state_pct("fading"):.1f}%">'
            f'</i>'
            f'<i class="d" style="width:{state_pct("dead"):.1f}%">'
            f'</i></div>')
    ledger += "</div>"
    L.append(ledger)
    L.append("</section>")

    # ---- Early warning (step 16) ---------------------------------
    L.append("<section>")
    L.append(sec_head("Early warning — devs with a death record",
                      "tap a row for the dev's full record"))
    early = g["early"]
    if early is None:
        L.append('<p style="color:#b9bfa9">Creator resolution for '
                 'the fading pools has not run yet — no early '
                 'warning data exists for this archive.</p>')
    else:
        L.append('<p style="color:#b9bfa9">The detector calls a '
                 'pool <em>fading</em> when its volume is collapsing '
                 'but death is not yet proven. We resolve the '
                 'creator wallet of every fading pool we can and '
                 'run it through the one filter this project is '
                 'built on: the blacklist of dev wallets whose '
                 'deployed tokens already died here. A flagged pool '
                 'is not a dead pool — it is a fading pool whose '
                 'developer already has a death record in the '
                 'archive. Watchlist devs are not blacklisted: '
                 'their tokens are only fading, three or more of '
                 'them. Tap any flagged pool below to open the '
                 'dev\'s full record.</p>')

        ew_tiles = [
            tile(f'{early["resolved"]:,}', "Fading pools resolved",
                 "creator wallets read on-chain for fading pools"),
            tile(f'{early["flagged_pools"]:,}', "Flagged pools",
                 "fading pools whose dev already has a death "
                 "record"),
            tile(f'{early["watchlist_devs"]:,}', "Watchlist devs",
                 "wallets behind 3+ fading tokens, not "
                 "blacklisted"),
        ]
        L.append(f'<div class="tiles ew">{"".join(ew_tiles)}</div>')
        if early["flagged"]:
            items = []
            for i, f in enumerate(early["flagged"]):
                cases_txt = join_and(f["case_names"]) \
                    if f["case_names"] else "a token that already died"
                items.append(
                    f'<li class="clickable" role="button" tabindex="0"'
                    f' onclick="openDetail(\'flag-{i}\')"'
                    f' onkeydown="if(event.key===\'Enter\')'
                    f'openDetail(\'flag-{i}\')">'
                    f'<span class="wname">'
                    f'{esc(f["name"])}</span>'
                    f'<span class="wvol">dev '
                    f'<span class="waddr">{esc(f["wallet"])}</span> '
                    f'({esc(f["role"])}) — already created '
                    f'{esc(cases_txt)}</span>'
                    f'<span class="whint">details ›</span></li>')
            L.append(f'<ul class="watch warnlist">'
                     f'{"".join(items)}</ul>')
        else:
            L.append('<p style="color:#b9bfa9">No resolved fading '
                     'pool is run by a dev with a death record — '
                     'yet.</p>')
    L.append("</section>")

    # ---- The graves ----------------------------------------------
    L.append("<section>")
    L.append(sec_head(
        f"The graves — {len(deaths)} confirmed "
        f"{'death' if len(deaths) == 1 else 'deaths'}",
        "scroll the graves — tap a row for its case page"))
    if deaths:
        L.append(virtual_list(deaths, g["family_of"], "graves"))
    else:
        L.append('<p style="color:#b9bfa9">No death has been '
                 'confirmed yet — the detector is still watching '
                 'its first candidates.</p>')
    L.append("</section>")

    # ---- The risen (only when the data has any) -------------------
    if resurrections:
        L.append("<section>")
        L.append(sec_head(
            f"The risen — {len(resurrections)} confirmed "
            f"{'resurrection' if len(resurrections) == 1 else 'resurrections'}",
            "risen — and still watched"))
        L.append(virtual_list(resurrections, g["family_of"],
                              "risen"))
        L.append("</section>")

    # ---- Family plots ----------------------------------------------
    L.append("<section>")
    if len(g["families"]) == 1:
        fam_title = (f'Family plot — '
                     f'{esc(g["families"][0]["family_id"])}')
    else:
        fam_title = "Family plots"
    L.append(sec_head(fam_title,
                      "pools grouped by shared birth patterns"))
    if g["families"]:
        L.append('<p style="color:#b9bfa9;max-width:68ch">A '
                 'family is a group of pools that look like they '
                 'came from the same hands — the same token, the '
                 'same creator wallet, or the same launch pattern. '
                 'Tap any name to open its full record.</p>')
        for fam in g["families"]:
            L.append(family_plot(fam))
    else:
        L.append('<p style="color:#b9bfa9">No family has formed '
                 'among the confirmed records yet — pools are '
                 'grouped only when their birth patterns match '
                 'strongly.</p>')
    L.append("</section>")

    # ---- Resurrection watch ----------------------------------------
    L.append("<section>")
    if resurrections:
        L.append(sec_head("Resurrection watch",
                          "the quiet pools closest to the floor"))
        names = join_and([c["name"] for c in resurrections])
        intro = (f"{names} {'has' if len(resurrections) == 1 else 'have'} "
                 f"already risen (see The risen above). The watch "
                 f"below tracks the next candidates: the quiet pools "
                 f"closest to the {money(QUIET_DAY_USD)}/day death "
                 f"floor.")
    elif g["watch_any_above_floor"]:
        L.append(sec_head("Resurrection watch — a pulse",
                          "the quiet pools closest to the floor"))
        intro = (f"At least one quiet pool is back above the "
                 f"{money(QUIET_DAY_USD)}/day death floor — a "
                 f"measured pulse, not yet a proven resurrection. "
                 f"These are the loudest quiet pools right now.")
    else:
        L.append(sec_head("Resurrection watch — not yet risen",
                          "the quiet pools closest to the floor"))
        intro = (f"No quiet pool is back above the "
                 f"{money(QUIET_DAY_USD)}/day death floor. These "
                 f"fading pools are the closest to it — a watchlist, "
                 f"not a resurrection.")
    grave = g["loudest_grave"]
    if grave and not resurrections:
        pct = 100.0 * grave["latest_volume"] / QUIET_DAY_USD
        intro += (f' The loudest of the confirmed graves is '
                  f'{grave["name"]} at '
                  f'{money(grave["latest_volume"])}/24h '
                  f'({pct:.0f}% of the floor).')
    if g["watch"]:
        intro += (" Tap any pool below to open its full record — "
                  "and its patrol chart, once the patrol has stored "
                  "enough readings to draw one.")
    L.append(f'<p style="color:#b9bfa9">{esc(intro)}</p>')
    if g["watch"]:
        items = []
        for i, w in enumerate(g["watch"]):
            pct = 100.0 * w["volume"] / QUIET_DAY_USD
            venue = (f' <span class="dim">({esc(w["dex_id"])})</span>'
                     if w["dex_id"] else "")
            items.append(
                f'<li class="clickable" role="button" tabindex="0"'
                f' onclick="openDetail(\'watch-{i}\')"'
                f' onkeydown="if(event.key===\'Enter\')'
                f'openDetail(\'watch-{i}\')">'
                f'<span class="wname">{esc(w["name"])}</span>'
                f'{venue}<span class="wvol">'
                f'{money(w["volume"])}/24h · {pct:.1f}% of the '
                f'floor</span>'
                f'<span class="whint">details + chart ›</span></li>')
        L.append(f'<ul class="watch">{"".join(items)}</ul>')
    else:
        L.append('<p style="color:#b9bfa9">No stored volume reading '
                 'exists yet for a fading or dead pool.</p>')
    L.append("</section>")

    # ---- Analysis headlines (guarded) -------------------------------
    if g["analysis"]:
        source_name, bullets = g["analysis"]
        L.append("<section>")
        L.append(sec_head(
            f"From the latest analysis ({esc(source_name[:10])})",
            "computed from the archive at generation time"))
        items = "".join(
            f"<li>{esc(plain_bullet(b))}</li>" for b in bullets)
        L.append(f'<ul class="headlines">{items}</ul>')
        L.append("</section>")

    # ---- Footer -------------------------------------------------------
    poll = g["latest_poll"]
    poll_text = (f"latest run {poll[0]}, status {poll[1]}"
                 if poll else "no run recorded yet")
    L.append("<footer>")
    L.append(
        f"<p><strong>Data sources:</strong> the project's local "
        f"archive (SQLite), read {esc(g['generated_at'])} "
        f"({esc(g['generated_local'])} WIB). The archive is filled "
        f"by the patrol (poller.py, every 30 min; {esc(poll_text)}) "
        f"and the detector (detect.py; latest classification "
        f"computed {esc(g['states_computed_at'])}). Each pool's "
        f"figures come from the evidence stored with its record, "
        f"sourced from the CoinGecko onchain daily OHLCV endpoint "
        f"for that pool. Watch figures are the last stored "
        f"readings, not live calls. This page is generated by "
        f"dashboard.py from the archive — regenerate with "
        f"<code>python3 dashboard.py once</code>.</p>")
    L.append(
        "<p>Data: CoinGecko API (onchain, Solana) — "
        '<a href="https://www.coingecko.com">'
        "https://www.coingecko.com</a>"
        " · Source code: "
        '<a href="https://github.com/0xwhalex/detective-token">'
        "github.com/0xwhalex/detective-token</a></p>")
    L.append("</footer>")
    # ---- Detail overlay (step 17 cases, step 19 watch) ---------
    _cases = g["cases"]
    panels = "\n".join(
        detail_panel(c, g,
                     _cases[i - 1] if i > 0 else None,
                     _cases[i + 1] if i + 1 < len(_cases) else None)
        for i, c in enumerate(_cases))
    watch_panels = "\n".join(
        watch_panel(w, i) for i, w in enumerate(g["watch"]))
    if watch_panels:
        panels = f"{panels}\n{watch_panels}" if panels \
            else watch_panels
    if g["early"] and g["early"]["flagged"]:
        flag_panels = "\n".join(
            flag_panel(f, i, g)
            for i, f in enumerate(g["early"]["flagged"]))
        panels = f"{panels}\n{flag_panels}" if panels \
            else flag_panels
    # Step 24: the generic pool panel is filled client-side by
    # ArchiveSearch.openPool(); only the empty shell ships.
    panels += '\n<div class="detail-panel" id="detail-pool" hidden></div>'
    L.append(f'<div id="detail-overlay" hidden>\n{panels}\n</div>')
    L.append("</div>")
    pools_json = json.dumps(
        g["search_pools"], separators=(",", ":"),
        ensure_ascii=True).replace("</", "<\\/")
    cases_json = json.dumps(
        g["search_cases"], separators=(",", ":"),
        ensure_ascii=True).replace("</", "<\\/")
    pcreators_json = json.dumps(
        g["search_pool_creators"], separators=(",", ":"),
        ensure_ascii=True).replace("</", "<\\/")
    cwarn_json = json.dumps(
        g["creator_warn"], separators=(",", ":"),
        ensure_ascii=True).replace("</", "<\\/")
    watchlist_json = json.dumps(
        sorted(g["watchlist_wallets"]), separators=(",", ":"),
        ensure_ascii=True).replace("</", "<\\/")
    script = (SEARCH_JS
              .replace("__POOLS_JSON__", pools_json)
              .replace("__CASES_JSON__", cases_json)
              .replace("__POOL_CREATORS_JSON__", pcreators_json)
              .replace("__CREATOR_WARN_JSON__", cwarn_json)
              .replace("__WATCHLIST_JSON__", watchlist_json)
              .replace("__CANDS__", str(g["candidates_total"]))
              .replace("__LOOKUP_ENDPOINT__",
                       json.dumps(LOOKUP_ENDPOINT))) + DETAIL_JS
    L.append(f"<script>{script}</script>")
    L.append("</body>")
    L.append("</html>")
    return "\n".join(L) + "\n"


def run_dashboard(conn):
    now_utc = datetime.now(timezone.utc)
    g = gather(conn, now_utc)
    page = render(g)
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        fh.write(page)
    return {"written": OUT_PATH, "generated_at": g["generated_at"],
            "cases": len(g["cases"]), "deaths": len(g["deaths"]),
            "resurrections": len(g["resurrections"]),
            "families": len(g["families"]), "g": g}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token dashboard")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="regenerate dashboard.html")
    parser.parse_args(argv)

    conn = open_db_ro()
    try:
        summary = run_dashboard(conn)
    finally:
        conn.close()
    print(f"generated at (UTC): {summary['generated_at']}")
    print(f"written:            {summary['written']}")
    print(f"cases:              {summary['cases']} "
          f"(deaths {summary['deaths']}, resurrections "
          f"{summary['resurrections']})")
    print(f"families:           {summary['families']}")
    print("API calls:          0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
