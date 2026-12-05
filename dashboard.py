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

Usage:
  python3 dashboard.py once

Standard library only. No API calls.
"""
import argparse
import html
import json
import os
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
        scores = [r[0] for r in conn.execute(
            "SELECT score FROM family_links WHERE case_id_a IN"
            f" ({','.join('?' * len(members))}) AND case_id_b IN"
            f" ({','.join('?' * len(members))})"
            " ORDER BY score DESC", members + members)] if members \
            else []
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
            "token_hits": token_hits,
            "symbol_only_hits": symbol_only_hits})
        for cid in members:
            g["family_of"][cid] = fid

    # Resurrection watch: classified quiet pools closest to the
    # floor (last stored readings), plus the loudest grave.
    g["watch"] = []
    try:
        for addr, state, vol in conn.execute(
                "SELECT pool_address, state, latest_volume_usd"
                " FROM pool_states WHERE state IN ('fading', 'dead')"
                " AND latest_volume_usd IS NOT NULL"
                " ORDER BY latest_volume_usd DESC LIMIT ?",
                (WATCH_LIMIT,)):
            ident = conn.execute(
                "SELECT name, dex_id FROM pools WHERE address = ?",
                (addr,)).fetchone()
            g["watch"].append({
                "name": ident[0] if ident and ident[0] else addr,
                "dex_id": ident[1] if ident else None,
                "state": state, "volume": vol})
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

    # Analysis headlines: the guarded ANALISIS hook, exactly as in
    # brief.py — (filename, markdown bullets) or None.
    date_str = gen_dt.astimezone(BANGKOK).strftime("%Y-%m-%d")
    g["analysis"] = brief.latest_analysis_headlines("en", date_str)
    return g


CSS = """
* { box-sizing: border-box; }
body { margin:0; background:#0a0e0b; color:#d9dcc9; font-family:-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif; line-height:1.5; }
.moon { position:fixed; top:34px; right:5vw; width:74px; height:74px; border-radius:50%; background:radial-gradient(circle at 38% 38%, #f2f0d8, #cfd2ae 55%, #9aa07c); opacity:.28; pointer-events:none; }
.wrap { max-width:1060px; margin:0 auto; padding:34px 20px 10px; }
header h1 { margin:0; font-size:2.3rem; letter-spacing:.04em; color:#eef0dd; }
header h1 .shift { color:#8fbf6f; }
.tagline { color:#9aa78d; margin:.35rem 0 0; max-width:62ch; }
.pipeline { color:#6f7f63; font-size:.85rem; letter-spacing:.14em; text-transform:uppercase; margin-top:.9rem; }
section { margin-top:36px; }
h2 { color:#cfe3b8; font-size:1.25rem; border-bottom:1px solid #263325; padding-bottom:.4rem; letter-spacing:.03em; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-top:16px; }
.tile { background:#11170f; border:1px solid #263325; border-radius:10px; padding:14px 16px; }
.tile-num { font-size:1.45rem; font-weight:700; color:#eef0dd; }
.tile-label { color:#8fbf6f; font-size:.8rem; text-transform:uppercase; letter-spacing:.1em; margin-top:2px; }
.tile-sub { color:#8a947f; font-size:.82rem; margin-top:4px; }
.stones { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:18px; margin-top:18px; }
.stone { background:linear-gradient(180deg,#171f16,#10150f); border:1px solid #2c3a2a; border-radius:120px 120px 12px 12px; padding:30px 22px 18px; text-align:center; box-shadow:inset 0 0 0 1px #0a0e0b, 0 6px 18px rgba(0,0,0,.45); }
.stone .rip { color:#7d8b6d; letter-spacing:.35em; font-size:.78rem; }
.stone h3 { margin:.45rem 0 .1rem; color:#eef0dd; font-size:1.15rem; }
.stone.risen { border-color:#57763c; background:linear-gradient(180deg,#1d2a17,#121a0f); }
.stone.risen .rip { color:#a9cc7e; }
.famtag { background:#31402a; color:#b9d99a; border-radius:6px; padding:1px 7px; font-size:.68rem; letter-spacing:.08em; vertical-align:middle; }
.dates { color:#9aa78d; font-size:.9rem; margin-bottom:.7rem; }
.stone dl { margin:0; text-align:left; font-size:.88rem; }
.stone dt { color:#7d8b6d; font-size:.72rem; text-transform:uppercase; letter-spacing:.09em; margin-top:.45rem; }
.stone dd { margin:0; color:#d9dcc9; }
.dim { color:#8a947f; }
.addr { margin-top:.8rem; font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:.75rem; color:#6f7f63; }
.plot { background:#10150f; border:1px dashed #3a4d33; border-radius:12px; padding:18px 20px; margin-bottom:14px; }
.plot h3 { margin-top:0; color:#eef0dd; }
.plot p { color:#b9bfa9; margin:.4rem 0; }
.watch { list-style:none; margin:14px 0 0; padding:0; }
.watch li { display:flex; justify-content:space-between; gap:12px; padding:9px 12px; border:1px solid #263325; border-radius:8px; margin-bottom:8px; background:#10150f; flex-wrap:wrap; }
.wvol { color:#cfe3b8; font-variant-numeric:tabular-nums; }
.headlines { color:#b9bfa9; }
.headlines li { margin-bottom:.5rem; }
footer { margin-top:44px; border-top:1px solid #263325; padding:16px 0 30px; color:#7d8b6d; font-size:.83rem; }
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
        f'<article class="stone{" risen" if risen else ""}">\n'
        f'<div class="rip">{"RISEN" if risen else "R.I.P."}</div>\n'
        f'<h3>{esc(case["name"])}{famtag}</h3>\n'
        f'<div class="dates">{esc(day(case["birth"]))} — '
        f'{esc(day(case["dead_from"]))}</div>\n'
        f"<dl>\n{dl}\n</dl>\n"
        f'<div class="addr" title="{esc(case["pool_address"])}">'
        f'{esc(short_addr(case["pool_address"]))}</div>\n'
        f"</article>")



def family_plot(fam):
    sig = fam["signature"]
    members = fam["member_cases"]
    fid = fam["family_id"]
    symbols = sig.get("base_symbols") or []
    if len(members) == 1:
        title = "One pool, a family of one"
    elif len(symbols) == 1:
        title = (f'{len(members)} {symbols[0]} pools, one family')
    else:
        title = f'{len(members)} pools, one family'
    listing = join_and([
        f'{c["name"]} ({c["dex_id"] or "unknown venue"}, born '
        f'{day(c["birth"])})' for c in members])
    case_ids = join_and([str(c["id"]) for c in members])
    sentences = [
        f"Cases {case_ids} — {listing} — share "
        + ("one base token" if len(sig.get("base_tokens") or []) == 1
           else "a base token")]
    span = sig.get("birth_span") or {}
    first, last = parse_ts(span.get("earliest")), parse_ts(span.get("latest"))
    if first and last:
        sentences[-1] += (
            f' and were born between {day(span["earliest"])} and '
            f'{day(span["latest"])} '
            f'({(last.date() - first.date()).days} days apart)')
    sentences[-1] += "."
    if fam["scores"]:
        sentences.append(
            "Genealogy link scores: "
            + join_and([f'{s:g}' for s in fam["scores"]]) + ".")
    band_label = band_range_label(sig.get("peak_volume_bands"))
    deaths = [c for c in members if c["kind"] == "death"]
    if band_label and deaths:
        sentences.append(
            f"Their peaks fell in the {band_label} daily-volume "
            f"bands, and they died between "
            f"{day(min(c['dead_from'] for c in deaths))} and "
            f"{day(max(c['dead_from'] for c in deaths))}.")
    elif deaths:
        sentences.append(
            f"They died between "
            f"{day(min(c['dead_from'] for c in deaths))} and "
            f"{day(max(c['dead_from'] for c in deaths))}.")
    body = " ".join(sentences)
    th, sh = fam["token_hits"], fam["symbol_only_hits"]
    recurrence = (
        f"In the wider archive, {th} non-case "
        f"{'pool shares' if th == 1 else 'pools share'} this "
        f"family's base token and {sh} more "
        f"{'shares' if sh == 1 else 'share'} only the symbol. Both "
        f"are counted, not flagged — the birth flag fires only on a "
        f"strong per-pool match.")
    return (f'<div class="plot">\n<h3>{esc(title)}</h3>\n'
            f"<p>{esc(body)}</p>\n<p>{esc(recurrence)}</p>\n</div>")


def plain_bullet(line):
    """An analysis markdown bullet as plain dashboard text: drop
    the '- ' marker and any **bold** / `code` markers."""
    text = line.strip()
    if text.startswith("- "):
        text = text[2:]
    return text.replace("**", "").replace("`", "").strip()


def render(g):
    sc = g["state_counts"]
    deaths, resurrections = g["deaths"], g["resurrections"]
    L = []
    L.append("<!DOCTYPE html>")
    L.append('<html lang="en">')
    L.append("<head>")
    L.append('<meta charset="utf-8">')
    L.append('<meta name="viewport" content="width=device-width, '
             'initial-scale=1">')
    L.append("<title>Detective Token — the Solana pool "
             "graveyard</title>")
    L.append(f"<style>{CSS}</style>")
    L.append("</head>")
    L.append("<body>")
    L.append('<div class="moon"></div>')
    L.append('<div class="wrap">')
    L.append("<header>")
    L.append('<h1>DETECTIVE <span class="shift">TOKEN</span></h1>')
    L.append('<p class="tagline">An autonomous agent that patrols '
             'Solana liquidity pools, proves which ones have died, '
             'investigates their family ties, and watches the graves '
             'for resurrections.</p>')
    L.append('<div class="pipeline">Patrol → Investigasi → Report '
             '→ Analisis</div>')
    L.append("</header>")

    # ---- The grounds, in numbers --------------------------------
    L.append("<section>")
    L.append("<h2>The grounds, in numbers</h2>")
    tiles = [
        tile(f'{g["pools_total"]:,}', "Pools archived",
             "Solana pools under patrol"),
        tile(f'{g["snapshots_total"]:,}', "Snapshots stored",
             "patrol readings in the archive"),
        tile(f'{g["candidates_checked"]:,} / '
             f'{g["candidates_total"]:,}', "Candidates checked",
             f'{g["candidates_remaining"]:,} history candidates '
             f'remaining'),
        tile(f'{len(deaths)} deaths · {len(resurrections)} '
             f'resurrections', "Confirmed cases",
             "proven from CoinGecko daily OHLCV"),
    ]
    states_num = (f'{sc.get("active", 0):,} active · '
                  f'{sc.get("fading", 0):,} fading')
    if sc.get("dead"):
        states_num += f' · {sc["dead"]:,} dead'
    tiles.append(tile(states_num, "Archive states",
                      "latest detector classification"))
    L.append(f'<div class="tiles">{"".join(tiles)}</div>')
    L.append("</section>")

    # ---- The graves ----------------------------------------------
    L.append("<section>")
    L.append(f"<h2>The graves — {len(deaths)} confirmed "
             f"{'death' if len(deaths) == 1 else 'deaths'}</h2>")
    if deaths:
        stones = "\n".join(stone(c, g["family_of"]) for c in deaths)
        L.append(f'<div class="stones">{stones}</div>')
    else:
        L.append('<p style="color:#b9bfa9">No death has been '
                 'confirmed yet — the detector is still watching '
                 'its first candidates.</p>')
    L.append("</section>")

    # ---- The risen (only when the data has any) -------------------
    if resurrections:
        L.append("<section>")
        L.append(f"<h2>The risen — {len(resurrections)} confirmed "
                 f"{'resurrection' if len(resurrections) == 1 else 'resurrections'}"
                 f"</h2>")
        stones = "\n".join(
            stone(c, g["family_of"]) for c in resurrections)
        L.append(f'<div class="stones">{stones}</div>')
        L.append("</section>")

    # ---- Family plots ----------------------------------------------
    L.append("<section>")
    if len(g["families"]) == 1:
        L.append(f'<h2>Family plot — '
                 f'{esc(g["families"][0]["family_id"])}</h2>')
    else:
        L.append("<h2>Family plots</h2>")
    if g["families"]:
        for fam in g["families"]:
            L.append(family_plot(fam))
    else:
        L.append('<p style="color:#b9bfa9">No family has formed '
                 'among the confirmed cases yet — genealogy links '
                 'cases only when their birth patterns match '
                 'strongly.</p>')
    L.append("</section>")

    # ---- Resurrection watch ----------------------------------------
    L.append("<section>")
    if resurrections:
        L.append("<h2>Resurrection watch</h2>")
        names = join_and([c["name"] for c in resurrections])
        intro = (f"{names} {'has' if len(resurrections) == 1 else 'have'} "
                 f"already risen (see The risen above). The watch "
                 f"below tracks the next candidates: the quiet pools "
                 f"closest to the {money(QUIET_DAY_USD)}/day death "
                 f"floor.")
    elif g["watch_any_above_floor"]:
        L.append("<h2>Resurrection watch — a pulse</h2>")
        intro = (f"At least one quiet pool is back above the "
                 f"{money(QUIET_DAY_USD)}/day death floor — a "
                 f"measured pulse, not yet a proven resurrection. "
                 f"These are the loudest quiet pools right now.")
    else:
        L.append("<h2>Resurrection watch — not yet risen</h2>")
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
    L.append(f'<p style="color:#b9bfa9">{esc(intro)}</p>')
    if g["watch"]:
        items = []
        for w in g["watch"]:
            pct = 100.0 * w["volume"] / QUIET_DAY_USD
            venue = (f' <span class="dim">({esc(w["dex_id"])})</span>'
                     if w["dex_id"] else "")
            items.append(
                f'<li><span class="wname">{esc(w["name"])}</span>'
                f'{venue}<span class="wvol">'
                f'{money(w["volume"])}/24h · {pct:.1f}% of the '
                f'floor</span></li>')
        L.append(f'<ul class="watch">{"".join(items)}</ul>')
    else:
        L.append('<p style="color:#b9bfa9">No stored volume reading '
                 'exists yet for a fading or dead pool.</p>')
    L.append("</section>")

    # ---- Analysis headlines (guarded) -------------------------------
    if g["analysis"]:
        source_name, bullets = g["analysis"]
        L.append("<section>")
        L.append(f"<h2>From the latest analysis "
                 f"({esc(source_name[:10])})</h2>")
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
        f"computed {esc(g['states_computed_at'])}). Per-case "
        f"figures come from the evidence stored with each case, "
        f"sourced from the CoinGecko onchain daily OHLCV endpoint "
        f"for that pool. Watch figures are the last stored "
        f"readings, not live calls. This page is generated by "
        f"dashboard.py from the archive — regenerate with "
        f"<code>python3 dashboard.py once</code>.</p>")
    L.append(f"<p>{esc(ATTRIBUTION)}</p>")
    L.append("</footer>")
    L.append("</div>")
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
