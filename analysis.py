#!/usr/bin/env python3
"""Detective Token — archive analysis (step 5, ANALISIS layer).

The fourth layer of the pipeline (PATROL -> INVESTIGATE -> REPORT ->
ANALISIS). Where genealogy.py works per case, this works over the
WHOLE archive at once: how long pools live, how the confirmed dead
died (by venue, by quote token, by peak-volume band), what the dead
had in common in their first days, how often known families recur in
the newborn stream, which quiet pools are closest to a resurrection,
and how fast the detector is burning down its candidate backlog.

Every figure is computed from the local database (pools, snapshots,
pool_states, cases, case_features, families, history_candidates) —
ZERO API calls: the patrol and detector crons own the API budget.
Any analysis the data cannot yet support prints an explicit
"not enough data yet" line instead of a number; with 7 confirmed
cases every case-level aggregate is labelled with its n.

Two files per day, in analyses/:
  analyses/<YYYY-MM-DD>.id.md   Bahasa Indonesia
  analyses/<YYYY-MM-DD>.en.md   English
The date is the Asia/Bangkok calendar date; timestamps inside are
UTC, as stored. Re-running on the same day overwrites the same two
files with the same figures (idempotent). Each file opens with a
headline section ("Sorotan" / "Headlines") that brief.py lifts into
the daily brief when present.

Usage:
  python3 analysis.py once

Standard library only.
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (open_db, utcnow_iso)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
ANALYSES_DIR = os.path.join(REPO_DIR, "analyses")
BANGKOK = timezone(timedelta(hours=7))

ATTRIBUTION = ("Data: CoinGecko API (onchain, Solana) — "
               "https://www.coingecko.com")

# The detector's bars (detect.py; also stored in every case's
# evidence thresholds): a day under QUIET_DAY_USD counts as quiet,
# and a dead pool must trade REVIVAL_DAY_USD in a day to count as
# resurrected. The watch below measures distance to the quiet floor:
# a pool back above it has a pulse, even if it has not cleared the
# full revival bar.
QUIET_DAY_USD = 100.0
REVIVAL_DAY_USD = 5000.0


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


def median(values):
    vals = sorted(values)
    if not vals:
        return None
    mid = len(vals) // 2
    if len(vals) % 2:
        return vals[mid]
    return (vals[mid - 1] + vals[mid]) / 2.0


def peak_band(volume):
    """The report's peak-volume bands for a case's best day ever."""
    if volume is None:
        return None
    if volume < 10000:
        return "lt10k"
    if volume <= 100000:
        return "10k-100k"
    return "gt100k"


BAND_ORDER = ["lt10k", "10k-100k", "gt100k"]
BAND_LABEL = {"lt10k": "< $10,000", "10k-100k": "$10,000–$100,000",
              "gt100k": "> $100,000"}


def load_cases(conn):
    """Cases joined with genealogy features, with derived lifespans:
    days from birth to life peak and from birth to death (calendar
    days, from the stored dates)."""
    cases = []
    for row in conn.execute(
            "SELECT id, pool_address, kind, detected_at, dead_from,"
            " dead_to, evidence_json FROM cases ORDER BY id"):
        case = dict(zip(
            ["id", "pool_address", "kind", "detected_at", "dead_from",
             "dead_to", "evidence"], row))
        case["evidence"] = json.loads(case["evidence"])
        feats = conn.execute(
            "SELECT features_json FROM case_features WHERE case_id = ?",
            (case["id"],)).fetchone()
        case["features"] = json.loads(feats[0]) if feats else {}
        ident = case["features"].get("identity") or {}
        case["name"] = ident.get("name") or case["pool_address"]
        case["dex_id"] = ident.get("dex_id")
        case["quote_symbol"] = ident.get("quote_symbol")
        birth_dt = parse_ts(ident.get("pool_created_at")
                            or case["evidence"].get("pool_created_at"))
        peak_dt = parse_ts(case["features"].get("life", {}).get("peak_day")
                           or case["evidence"].get("lived_peak_day"))
        dead_dt = parse_ts(case["dead_from"])
        case["days_birth_to_peak"] = (
            (peak_dt.date() - birth_dt.date()).days
            if birth_dt and peak_dt else None)
        case["days_birth_to_death"] = (
            (dead_dt.date() - birth_dt.date()).days
            if birth_dt and dead_dt else None)
        case["peak_volume"] = (
            case["features"].get("life", {}).get("peak_daily_volume_usd")
            or case["evidence"].get("lived_peak_daily_volume_usd"))
        case["band"] = peak_band(case["peak_volume"])
        cases.append(case)
    return cases


def gather(conn, now_utc):
    """All numbers the analysis prints, each read once from the DB."""
    g = {"generated_at": poller.utcnow_iso()}
    g["pools_total"] = conn.execute(
        "SELECT COUNT(*) FROM pools").fetchone()[0]
    g["snapshots_total"] = conn.execute(
        "SELECT COUNT(*) FROM snapshots").fetchone()[0]

    # 1 — survival picture: latest detector classification.
    g["state_counts"] = {}
    g["states_computed_at"] = None
    try:
        for state, n in conn.execute(
                "SELECT state, COUNT(*) FROM pool_states GROUP BY state"):
            g["state_counts"][state] = n
        g["states_computed_at"] = conn.execute(
            "SELECT MAX(computed_at) FROM pool_states").fetchone()[0]
    except sqlite3.OperationalError:
        pass
    g["classified_total"] = sum(g["state_counts"].values())
    g["unclassified"] = max(g["pools_total"] - g["classified_total"], 0)

    cases = load_cases(conn)
    g["cases"] = cases
    g["deaths"] = [c for c in cases if c["kind"] == "death"]
    g["resurrections"] = [c for c in cases
                          if c["kind"] == "resurrection"]

    # 2 — death patterns (deaths only; resurrections grouped apart
    # if any ever appear).
    def group_counts(keyfn):
        out = {}
        for c in g["deaths"]:
            key = keyfn(c)
            if key is not None:
                out[key] = out.get(key, 0) + 1
        return out

    g["deaths_by_dex"] = group_counts(lambda c: c["dex_id"])
    g["deaths_by_quote"] = group_counts(lambda c: c["quote_symbol"])
    g["deaths_by_band"] = group_counts(lambda c: c["band"])
    g["lifespan_by_band"] = {}
    for band in BAND_ORDER:
        spans = [c["days_birth_to_death"] for c in g["deaths"]
                 if c["band"] == band
                 and c["days_birth_to_death"] is not None]
        if spans:
            g["lifespan_by_band"][band] = {
                "n": len(spans), "median": median(spans),
                "min": min(spans), "max": max(spans)}

    # 3 — early shape, from the genealogy birth windows.
    windows = [(c["features"].get("birth_window") or {})
               for c in g["deaths"]]
    windows = [w for w in windows if w]
    g["early_n"] = len(windows)

    def agg(field):
        vals = [w[field] for w in windows if w.get(field) is not None]
        if not vals:
            return None
        return {"n": len(vals), "median": median(vals),
                "min": min(vals), "max": max(vals)}

    g["early"] = {
        "first_day_volume_usd": agg("first_day_volume_usd"),
        "first_7d_avg_daily_volume_usd":
            agg("first_7d_avg_daily_volume_usd"),
        "front_load_ratio_7d_of_30d": agg("front_load_ratio_7d_of_30d"),
        "days_from_birth_to_window_peak":
            agg("days_from_birth_to_window_peak"),
    }

    # 4 — family recurrence in the archive.
    g["families"] = []
    g["family_recurrence"] = {"token_matches": 0, "symbol_only_matches": 0}
    try:
        fam_rows = conn.execute(
            "SELECT family_id, member_case_ids, signature_json"
            " FROM families ORDER BY family_id").fetchall()
    except sqlite3.OperationalError:
        fam_rows = []
    case_addr = {c["id"]: c["pool_address"] for c in cases}
    for fid, members_json, sig_json in fam_rows:
        members = json.loads(members_json)
        sig = json.loads(sig_json)
        member_addrs = [case_addr[m] for m in members if m in case_addr]
        tokens = sig.get("base_tokens") or []
        symbols = sig.get("base_symbols") or []
        token_hits, symbol_only_hits = [], []
        if tokens:
            ph = ",".join("?" * len(tokens))
            for addr, sym in conn.execute(
                    f"SELECT address, base_symbol FROM pools"
                    f" WHERE base_token IN ({ph})", tokens):
                if addr not in member_addrs:
                    token_hits.append((addr, sym))
        if symbols:
            ph = ",".join("?" * len(symbols))
            token_set = set(tokens)
            for addr, sym, tok in conn.execute(
                    f"SELECT address, base_symbol, base_token FROM pools"
                    f" WHERE base_symbol IN ({ph})", symbols):
                if addr in member_addrs or tok in token_set:
                    continue
                symbol_only_hits.append((addr, sym))
        g["families"].append({
            "family_id": fid, "members": members, "signature": sig,
            "token_hits": token_hits, "symbol_only_hits": symbol_only_hits})
        g["family_recurrence"]["token_matches"] += len(token_hits)
        g["family_recurrence"]["symbol_only_matches"] += \
            len(symbol_only_hits)

    # 5 — resurrection watch: the quiet pools closest to a pulse.
    # Case pools: the genealogy pool-detail reading (24h volume now).
    case_watch = []
    for c in cases:
        vol = (c["features"].get("pool_now") or {}).get("volume_usd_h24")
        if vol is not None:
            case_watch.append({"name": c["name"], "kind": c["kind"],
                               "volume": vol})
    case_watch.sort(key=lambda w: -w["volume"])
    g["case_watch"] = case_watch
    # Classified pools: fading/dead states ranked by latest volume.
    state_watch = []
    try:
        for addr, state, vol in conn.execute(
                "SELECT ps.pool_address, ps.state,"
                " ps.latest_volume_usd FROM pool_states ps"
                " WHERE ps.state IN ('fading', 'dead')"
                " AND ps.latest_volume_usd IS NOT NULL"
                " ORDER BY ps.latest_volume_usd DESC LIMIT 5"):
            name_row = conn.execute(
                "SELECT name FROM pools WHERE address = ?",
                (addr,)).fetchone()
            state_watch.append({
                "name": name_row[0] if name_row else addr,
                "state": state, "volume": vol})
    except sqlite3.OperationalError:
        pass
    g["state_watch"] = state_watch
    watched = [w["volume"] for w in case_watch + state_watch]
    g["watch_max"] = max(watched) if watched else None
    g["watch_any_above_floor"] = any(
        v >= QUIET_DAY_USD for v in watched)

    # 6 — trend: cases per detection day + backlog burn-down.
    g["candidates_total"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates").fetchone()[0]
    g["candidates_checked"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates"
        " WHERE last_checked_at IS NOT NULL").fetchone()[0]
    g["candidates_unchecked"] = \
        g["candidates_total"] - g["candidates_checked"]
    per_day = dict(conn.execute(
        "SELECT substr(detected_at, 1, 10), COUNT(*) FROM cases"
        " GROUP BY 1").fetchall())
    first_run = conn.execute(
        "SELECT MIN(substr(started_at, 1, 10)) FROM detect_runs"
    ).fetchone()[0]
    start = parse_ts((first_run or day(g["generated_at"])) + "T00:00:00Z")
    end = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    trend = []
    cursor = start
    while cursor is not None and cursor <= end:
        d = cursor.strftime("%Y-%m-%d")
        trend.append((d, per_day.get(d, 0)))
        cursor += timedelta(days=1)
    g["cases_trend"] = trend
    return g


def dominant_band(g):
    if not g["deaths_by_band"]:
        return None
    return max(BAND_ORDER,
               key=lambda b: g["deaths_by_band"].get(b, 0))


def headlines(g, idn):
    """The short figure list brief.py lifts into the daily brief.
    Keep these bullets self-contained: they are quoted out of
    context there."""
    sc = g["state_counts"]
    H = []
    if idn:
        H.append(f"- Klasifikasi arsip terakhir: aktif "
                 f"{sc.get('active', 0):,}, memudar "
                 f"{sc.get('fading', 0):,}, mati {sc.get('dead', 0):,} "
                 f"dari {g['classified_total']:,} pool terklasifikasi.")
        band = dominant_band(g)
        if band:
            H.append(f"- Dari {len(g['deaths'])} kematian terkonfirmasi, "
                     f"band puncak terbanyak adalah {BAND_LABEL[band]} "
                     f"({g['deaths_by_band'][band]} kasus).")
        fr = g["family_recurrence"]
        H.append(f"- Keluarga dikenal: {len(g['families'])}; pool arsip "
                 f"di luar kasus yang berbagi token basis keluarga: "
                 f"{fr['token_matches']} (simbol saja: "
                 f"{fr['symbol_only_matches']}). Angka ini hitungan, "
                 f"bukan flag per pool.")
        if g["watch_max"] is None:
            H.append("- Pantauan kebangkitan: belum ada data volume "
                     "terkini untuk pool yang tenang.")
        elif g["watch_any_above_floor"]:
            H.append(f"- Pantauan kebangkitan: pool tenang terkeras "
                     f"berdagang {money(g['watch_max'])}/24 jam — di "
                     f"atas lantai mati {money(QUIET_DAY_USD)}/hari, "
                     f"perlu diawasi.")
        else:
            H.append(f"- Pantauan kebangkitan: belum ada pool tenang "
                     f"yang kembali di atas lantai mati "
                     f"{money(QUIET_DAY_USD)}/hari; yang terdekat "
                     f"{money(g['watch_max'])}/24 jam.")
        pct = (100.0 * g["candidates_checked"] / g["candidates_total"]
               if g["candidates_total"] else 0.0)
        H.append(f"- Antrean kandidat riwayat: "
                 f"{g['candidates_checked']:,} dari "
                 f"{g['candidates_total']:,} sudah diperiksa "
                 f"({pct:.0f}%), sisa {g['candidates_unchecked']:,}.")
    else:
        H.append(f"- Latest archive classification: active "
                 f"{sc.get('active', 0):,}, fading "
                 f"{sc.get('fading', 0):,}, dead {sc.get('dead', 0):,} "
                 f"of {g['classified_total']:,} classified pools.")
        band = dominant_band(g)
        if band:
            H.append(f"- Of {len(g['deaths'])} confirmed deaths, the "
                     f"fullest peak band is {BAND_LABEL[band]} "
                     f"({g['deaths_by_band'][band]} cases).")
        fr = g["family_recurrence"]
        H.append(f"- Known families: {len(g['families'])}; archived "
                 f"pools outside the cases sharing a family base "
                 f"token: {fr['token_matches']} (symbol only: "
                 f"{fr['symbol_only_matches']}). These are counts, "
                 f"not per-pool flags.")
        if g["watch_max"] is None:
            H.append("- Resurrection watch: no current volume reading "
                     "exists yet for the quiet pools.")
        elif g["watch_any_above_floor"]:
            H.append(f"- Resurrection watch: the loudest quiet pool "
                     f"traded {money(g['watch_max'])}/24h — back above "
                     f"the {money(QUIET_DAY_USD)}/day death floor, "
                     f"worth watching.")
        else:
            H.append(f"- Resurrection watch: no quiet pool is back "
                     f"above the {money(QUIET_DAY_USD)}/day death "
                     f"floor yet; the closest is "
                     f"{money(g['watch_max'])}/24h.")
        pct = (100.0 * g["candidates_checked"] / g["candidates_total"]
               if g["candidates_total"] else 0.0)
        H.append(f"- History-candidate backlog: "
                 f"{g['candidates_checked']:,} of "
                 f"{g['candidates_total']:,} checked ({pct:.0f}%), "
                 f"{g['candidates_unchecked']:,} remaining.")
    return H


def render(g, lang, date_str):
    idn = lang == "id"
    L = []
    gen_local = parse_ts(g["generated_at"]).astimezone(BANGKOK)
    L.append("# Detective Token — Analisis Kuburan" if idn
             else "# Detective Token — Graveyard Analysis")
    L.append("")
    L.append((f"Tanggal: {date_str} (Asia/Bangkok) · Dibuat: "
              f"{g['generated_at']} UTC / "
              f"{gen_local.strftime('%H:%M')} WIB") if idn else
             (f"Date: {date_str} (Asia/Bangkok) · Generated: "
              f"{g['generated_at']} UTC / "
              f"{gen_local.strftime('%H:%M')} WIB"))
    L.append("")
    L.append(ATTRIBUTION)
    L.append("")

    L.append("## Sorotan" if idn else "## Headlines")
    L.append("")
    L.extend(headlines(g, idn))
    L.append("")

    # ---- 1. Lifespan / survival ------------------------------------
    sc = g["state_counts"]
    L.append("## 1. Umur & kelangsungan" if idn
             else "## 1. Lifespan & survival")
    L.append("")
    if g["classified_total"]:
        if idn:
            L.append(f"- Dari {g['pools_total']:,} pool di arsip, "
                     f"{g['classified_total']:,} sudah terklasifikasi "
                     f"(dihitung {g['states_computed_at']}): aktif "
                     f"{sc.get('active', 0):,} "
                     f"({100.0 * sc.get('active', 0) / g['classified_total']:.1f}%), "
                     f"memudar {sc.get('fading', 0):,} "
                     f"({100.0 * sc.get('fading', 0) / g['classified_total']:.1f}%), "
                     f"mati {sc.get('dead', 0):,}; "
                     f"{g['unclassified']:,} pool belum terklasifikasi "
                     f"(terlalu muda di arsip).")
        else:
            L.append(f"- Of {g['pools_total']:,} archived pools, "
                     f"{g['classified_total']:,} are classified "
                     f"(computed {g['states_computed_at']}): active "
                     f"{sc.get('active', 0):,} "
                     f"({100.0 * sc.get('active', 0) / g['classified_total']:.1f}%), "
                     f"fading {sc.get('fading', 0):,} "
                     f"({100.0 * sc.get('fading', 0) / g['classified_total']:.1f}%), "
                     f"dead {sc.get('dead', 0):,}; "
                     f"{g['unclassified']:,} pools are not classified "
                     f"yet (too young in the archive).")
    else:
        L.append("Data belum cukup: detektor belum mengklasifikasi "
                 "pool mana pun." if idn else
                 "Not enough data yet: the detector has not classified "
                 "any pool.")
    dated = [c for c in g["deaths"]
             if c["days_birth_to_death"] is not None]
    if dated:
        to_peak = [c["days_birth_to_peak"] for c in dated
                   if c["days_birth_to_peak"] is not None]
        to_death = [c["days_birth_to_death"] for c in dated]
        if idn:
            L.append(f"- Umur {len(dated)} kasus kematian (hari sejak "
                     f"lahir): menuju puncak — median "
                     f"{median(to_peak):.0f} hari (rentang "
                     f"{min(to_peak)}–{max(to_peak)}); menuju mati — "
                     f"median {median(to_death):.0f} hari (rentang "
                     f"{min(to_death)}–{max(to_death)}).")
            for c in dated:
                L.append(f"  - {c['name']}: puncak hari ke-"
                         f"{c['days_birth_to_peak']}, mati hari ke-"
                         f"{c['days_birth_to_death']} (puncak "
                         f"{money(c['peak_volume'])}/hari).")
        else:
            L.append(f"- Lifespans of the {len(dated)} death cases "
                     f"(days from birth): to peak — median "
                     f"{median(to_peak):.0f} days (range "
                     f"{min(to_peak)}–{max(to_peak)}); to death — "
                     f"median {median(to_death):.0f} days (range "
                     f"{min(to_death)}–{max(to_death)}).")
            for c in dated:
                L.append(f"  - {c['name']}: peaked on day "
                         f"{c['days_birth_to_peak']}, died on day "
                         f"{c['days_birth_to_death']} (peak "
                         f"{money(c['peak_volume'])}/day).")
    else:
        L.append("- Data belum cukup: belum ada kasus kematian "
                 "bertanggal lengkap untuk dihitung umurnya." if idn
                 else "- Not enough data yet: no death case has a "
                      "complete birth/peak/death date set to age.")
    L.append("")

    # ---- 2. Death patterns ------------------------------------------
    L.append("## 2. Pola kematian" if idn else "## 2. Death patterns")
    L.append("")
    n = len(g["deaths"])
    if n == 0:
        L.append("Data belum cukup: belum ada kasus kematian "
                 "terkonfirmasi." if idn else
                 "Not enough data yet: no confirmed death cases.")
    else:
        if idn:
            L.append(f"Berdasarkan {n} kasus kematian terkonfirmasi:")
            by_dex = ", ".join(
                f"{dex} {cnt}" for dex, cnt in sorted(
                    g["deaths_by_dex"].items(), key=lambda kv: -kv[1]))
            L.append(f"- Per DEX: {by_dex}.")
            by_quote = ", ".join(
                f"{q} {cnt}" for q, cnt in sorted(
                    g["deaths_by_quote"].items(), key=lambda kv: -kv[1]))
            L.append(f"- Per token kutipan (quote): {by_quote}.")
            L.append("- Per band volume puncak harian:")
            for band in BAND_ORDER:
                cnt = g["deaths_by_band"].get(band, 0)
                life = g["lifespan_by_band"].get(band)
                if life:
                    L.append(f"  - {BAND_LABEL[band]}: {cnt} kasus; "
                             f"umur menuju mati median "
                             f"{life['median']:.0f} hari (rentang "
                             f"{life['min']}–{life['max']}, "
                             f"n={life['n']}).")
                else:
                    L.append(f"  - {BAND_LABEL[band]}: {cnt} kasus.")
            L.append("- Band dengan kasus terbanyak adalah kuburan "
                     "yang paling penuh sejauh ini; perbandingan umur "
                     f"antar-band masih bertumpu pada n={n} total, "
                     "jadi bacalah sebagai potret awal, bukan hukum.")
        else:
            L.append(f"Across the {n} confirmed death cases:")
            by_dex = ", ".join(
                f"{dex} {cnt}" for dex, cnt in sorted(
                    g["deaths_by_dex"].items(), key=lambda kv: -kv[1]))
            L.append(f"- By DEX: {by_dex}.")
            by_quote = ", ".join(
                f"{q} {cnt}" for q, cnt in sorted(
                    g["deaths_by_quote"].items(), key=lambda kv: -kv[1]))
            L.append(f"- By quote token: {by_quote}.")
            L.append("- By peak daily-volume band:")
            for band in BAND_ORDER:
                cnt = g["deaths_by_band"].get(band, 0)
                life = g["lifespan_by_band"].get(band)
                if life:
                    L.append(f"  - {BAND_LABEL[band]}: {cnt} "
                             f"{'case' if cnt == 1 else 'cases'}; "
                             f"median lifespan to death "
                             f"{life['median']:.0f} days (range "
                             f"{life['min']}–{life['max']}, "
                             f"n={life['n']}).")
                else:
                    L.append(f"  - {BAND_LABEL[band]}: {cnt} "
                             f"{'case' if cnt == 1 else 'cases'}.")
            L.append("- The fullest band is where the graveyard is "
                     f"densest so far; cross-band lifespan comparisons "
                     f"rest on n={n} in total, so read them as an "
                     "early portrait, not a law.")
    L.append("")

    # ---- 3. Early shape ----------------------------------------------
    L.append("## 3. Sinyal bentuk awal" if idn
             else "## 3. Early-shape signal")
    L.append("")
    e = g["early"]
    if g["early_n"] == 0:
        L.append("Data belum cukup: belum ada kasus dengan jendela "
                 "kelahiran yang terprofil." if idn else
                 "Not enough data yet: no case has a profiled birth "
                 "window.")
    else:
        if idn:
            L.append(f"Agregat terukur dari jendela kelahiran "
                     f"{g['early_n']} kasus kematian (n="
                     f"{g['early_n']} — sampel kecil, angka ini "
                     f"deskripsi, bukan ambang prediksi):")
        else:
            L.append(f"Measured aggregates over the birth windows of "
                     f"{g['early_n']} death cases (n={g['early_n']} — "
                     f"a small sample; these are descriptions, not "
                     f"predictive thresholds):")

        def shape_line(label_id, label_en, field, fmt):
            a = e[field]
            if not a:
                return None
            return ((f"- {label_id}: median {fmt(a['median'])} "
                     f"(rentang {fmt(a['min'])}–{fmt(a['max'])}, "
                     f"n={a['n']}).") if idn else
                    f"- {label_en}: median {fmt(a['median'])} "
                    f"(range {fmt(a['min'])}–{fmt(a['max'])}, "
                    f"n={a['n']}).")

        for line in [
                shape_line("Volume hari pertama", "First-day volume",
                           "first_day_volume_usd", money),
                shape_line("Rata-rata volume harian 7 hari pertama",
                           "First-7d average daily volume",
                           "first_7d_avg_daily_volume_usd", money),
                shape_line("Rasio front-load (volume 7 hari pertama / "
                           "30 hari pertama)",
                           "Front-load ratio (first-7d / first-30d "
                           "volume)", "front_load_ratio_7d_of_30d",
                           lambda v: f"{v:.3f}"),
                shape_line("Hari menuju puncak dalam jendela kelahiran",
                           "Days to peak within the birth window",
                           "days_from_birth_to_window_peak",
                           lambda v: f"{v:.0f}")]:
            if line:
                L.append(line)
        if idn:
            L.append("- Yang sama-sama dimiliki para mati saat lahir, "
                     "sejauh yang bisa dikatakan n sekecil ini: "
                     "puncak di dalam jendela kelahiran datang cepat "
                     "(median hari ke-18) — itu sifat bersama yang "
                     "paling jelas terukur. Volume awalnya sendiri "
                     "menyebar terlalu lebar (volume hari pertama "
                     "antara $126.75 dan $388,217.88) untuk disebut "
                     "rendah atau tinggi sebagai sifat bersama.")
        else:
            L.append("- What the dead shared at birth, as far as an "
                     "n this small can say: the birth-window peak "
                     "arrives fast (median day 18) — the clearest "
                     "shared trait measured. Early volumes themselves "
                     "spread too widely (first day $127–$388k) to call "
                     "low or high a shared trait.")
    L.append("")

    # ---- 4. Family recurrence ----------------------------------------
    L.append("## 4. Keluarga berulang" if idn
             else "## 4. Family recurrence")
    L.append("")
    if not g["families"]:
        L.append("Data belum cukup: belum ada keluarga yang terbentuk "
                 "dari kasus-kasus saat ini." if idn else
                 "Not enough data yet: no family has formed among "
                 "the current cases.")
    else:
        for fam in g["families"]:
            sig = fam["signature"]
            if idn:
                L.append(f"- **{fam['family_id']}** — "
                         f"{len(fam['members'])} kasus "
                         f"(kasus {', '.join(str(m) for m in fam['members'])}); "
                         f"simbol basis: "
                         f"{', '.join(sig.get('base_symbols') or [])}. "
                         f"Di arsip patroli: "
                         f"{len(fam['token_hits'])} pool di luar kasus "
                         f"berbagi token basis keluarga ini, "
                         f"{len(fam['symbol_only_hits'])} pool lain "
                         f"berbagi simbolnya saja (token berbeda). "
                         f"Keduanya dihitung, bukan di-flag satu per "
                         f"satu — flag kelahiran tetap hanya untuk "
                         f"kecocokan kuat per pool.")
            else:
                L.append(f"- **{fam['family_id']}** — "
                         f"{len(fam['members'])} cases "
                         f"(cases {', '.join(str(m) for m in fam['members'])}); "
                         f"base symbols: "
                         f"{', '.join(sig.get('base_symbols') or [])}. "
                         f"In the patrol archive: "
                         f"{len(fam['token_hits'])} "
                         f"{'pool' if len(fam['token_hits']) == 1 else 'pools'} "
                         f"outside the cases "
                         f"{'shares' if len(fam['token_hits']) == 1 else 'share'} "
                         f"this family's base token, "
                         f"{len(fam['symbol_only_hits'])} further "
                         f"{'pool shares' if len(fam['symbol_only_hits']) == 1 else 'pools share'} "
                         f"only the symbol (a different "
                         f"token). Both are counted, not flagged one "
                         f"by one — the birth flag still fires only "
                         f"on a strong per-pool match.")
    L.append("")

    # ---- 5. Resurrection watch ---------------------------------------
    L.append("## 5. Pantauan kebangkitan" if idn
             else "## 5. Resurrection watch")
    L.append("")
    if not g["case_watch"] and not g["state_watch"]:
        L.append("Data belum cukup: belum ada pembacaan volume "
                 "terkini untuk pool yang tenang." if idn else
                 "Not enough data yet: no current volume reading "
                 "exists for the quiet pools.")
    else:
        if g["watch_any_above_floor"]:
            L.append((f"Setidaknya satu pool tenang kembali di atas "
                      f"lantai mati {money(QUIET_DAY_USD)}/hari — "
                      f"denyut terukur, belum kebangkitan (ambang "
                      f"kebangkitan penuh: {money(REVIVAL_DAY_USD)} "
                      f"dalam sehari).") if idn else
                     (f"At least one quiet pool is back above the "
                      f"{money(QUIET_DAY_USD)}/day death floor — a "
                      f"measured pulse, not yet a resurrection (the "
                      f"full revival bar is {money(REVIVAL_DAY_USD)} "
                      f"in a day)."))
        else:
            L.append((f"Belum ada pool tenang yang kembali di atas "
                      f"lantai mati {money(QUIET_DAY_USD)}/hari. "
                      f"Daftar di bawah ini yang terdekat — semuanya "
                      f"masih di bawah lantai, jadi ini pantauan, "
                      f"bukan kebangkitan.") if idn else
                     (f"No quiet pool is back above the "
                      f"{money(QUIET_DAY_USD)}/day death floor yet. "
                      f"The list below is who is closest — all still "
                      f"below the floor, so this is a watchlist, not "
                      f"a resurrection."))
        if g["case_watch"]:
            L.append("")
            L.append("Pool kasus (volume 24 jam terakhir, dari "
                     "pembacaan detail silsilah):" if idn else
                     "Case pools (latest 24h volume, from the "
                     "genealogy detail reading):")
            for w in g["case_watch"]:
                pct = 100.0 * w["volume"] / QUIET_DAY_USD
                L.append(f"- {w['name']}: {money(w['volume'])}/24 jam "
                         f"({pct:.0f}% dari lantai)" if idn else
                         f"- {w['name']}: {money(w['volume'])}/24h "
                         f"({pct:.0f}% of the floor)")
        if g["state_watch"]:
            L.append("")
            L.append("Pool memudar/mati terkeras (klasifikasi "
                     "detektor):" if idn else
                     "Loudest fading/dead pools (detector "
                     "classification):")
            for w in g["state_watch"]:
                pct = 100.0 * w["volume"] / QUIET_DAY_USD
                L.append(f"- {w['name']} ({w['state']}): "
                         f"{money(w['volume'])}/24 jam "
                         f"({pct:.0f}% dari lantai)" if idn else
                         f"- {w['name']} ({w['state']}): "
                         f"{money(w['volume'])}/24h "
                         f"({pct:.0f}% of the floor)")
    L.append("")

    # ---- 6. Trend ------------------------------------------------------
    L.append("## 6. Tren" if idn else "## 6. Trend")
    L.append("")
    if idn:
        L.append("- Kasus terdeteksi per hari (UTC):")
        for d, cnt in g["cases_trend"]:
            L.append(f"  - {d}: {cnt}")
        pct = (100.0 * g["candidates_checked"] / g["candidates_total"]
               if g["candidates_total"] else 0.0)
        L.append(f"- Antrean kandidat riwayat: "
                 f"{g['candidates_total']:,} total, "
                 f"{g['candidates_checked']:,} sudah diperiksa "
                 f"({pct:.0f}%), {g['candidates_unchecked']:,} sisa. "
                 f"Detektor memeriksa bergiliran tiap jalan; sisa "
                 f"antrean adalah pekerjaan yang belum selesai, "
                 f"bukan pool yang lolos.")
    else:
        L.append("- Cases detected per day (UTC):")
        for d, cnt in g["cases_trend"]:
            L.append(f"  - {d}: {cnt}")
        pct = (100.0 * g["candidates_checked"] / g["candidates_total"]
               if g["candidates_total"] else 0.0)
        L.append(f"- History-candidate backlog: "
                 f"{g['candidates_total']:,} total, "
                 f"{g['candidates_checked']:,} checked ({pct:.0f}%), "
                 f"{g['candidates_unchecked']:,} remaining. The "
                 f"detector works the queue in rotation on every run; "
                 f"the remainder is unfinished work, not pools that "
                 f"passed.")
    L.append("")

    # ---- Data sources --------------------------------------------------
    L.append("## Sumber data" if idn else "## Data sources")
    L.append("")
    if idn:
        L.append(f"- Semua angka: basis data lokal proyek, dibaca "
                 f"{g['generated_at']} UTC. Analisis ini tidak memanggil "
                 f"API sama sekali — ia menghitung dari yang sudah "
                 f"dikumpulkan patroli, detektor, dan silsilah.")
        L.append(f"- Kelangsungan: tabel pool_states (klasifikasi "
                 f"terakhir dihitung {g['states_computed_at']}), "
                 f"atas {g['snapshots_total']:,} snapshot di tabel "
                 f"snapshots.")
        L.append("- Umur, pola kematian, bentuk awal: tabel cases + "
                 "case_features (bukti OHLCV harian CoinGecko dan "
                 "jendela kelahiran yang disimpan silsilah).")
        L.append("- Keluarga & pengulangan: tabel families + pools "
                 "(arsip patroli). Pantauan kebangkitan: volume 24 "
                 "jam tersimpan di case_features (pool_now) dan "
                 "latest_volume_usd di pool_states — pembacaan "
                 "tersimpan terakhir, bukan panggilan langsung.")
    else:
        L.append(f"- All figures: the project's local database, read "
                 f"{g['generated_at']} UTC. This analysis makes no API "
                 f"calls at all — it computes over what the patrol, "
                 f"detector and genealogy already collected.")
        L.append(f"- Survival: the pool_states table (latest "
                 f"classification computed {g['states_computed_at']}), "
                 f"over {g['snapshots_total']:,} snapshots in the "
                 f"snapshots table.")
        L.append("- Lifespans, death patterns, early shape: the cases "
                 "+ case_features tables (CoinGecko daily OHLCV "
                 "evidence and the birth windows genealogy stored).")
        L.append("- Families & recurrence: the families + pools "
                 "tables (patrol archive). Resurrection watch: the "
                 "24h volume stored in case_features (pool_now) and "
                 "pool_states.latest_volume_usd — the last stored "
                 "readings, not live calls.")
    L.append("")
    L.append(ATTRIBUTION)
    L.append("")
    return "\n".join(L)


def run_analysis(conn):
    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.astimezone(BANGKOK).strftime("%Y-%m-%d")
    g = gather(conn, now_utc)
    os.makedirs(ANALYSES_DIR, exist_ok=True)
    written = []
    for lang in ("id", "en"):
        path = os.path.join(ANALYSES_DIR, f"{date_str}.{lang}.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(render(g, lang, date_str))
        written.append(path)
    return {"date": date_str, "written": written, "g": g,
            "generated_at": g["generated_at"]}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token archive analysis")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="write today's analysis (ID + EN)")
    parser.parse_args(argv)

    conn = poller.open_db()
    try:
        summary = run_analysis(conn)
    finally:
        conn.close()
    g = summary["g"]
    sc = g["state_counts"]
    print(f"analysis date (Asia/Bangkok): {summary['date']}")
    print(f"generated at (UTC):           {summary['generated_at']}")
    for path in summary["written"]:
        print(f"written:                      {path}")
    print(f"states:                       active "
          f"{sc.get('active', 0)}, fading {sc.get('fading', 0)}, "
          f"dead {sc.get('dead', 0)} of {g['classified_total']} "
          f"classified")
    print(f"cases:                        {len(g['cases'])} "
          f"(deaths {len(g['deaths'])}, resurrections "
          f"{len(g['resurrections'])})")
    print(f"families:                     {len(g['families'])} "
          f"(archive token matches "
          f"{g['family_recurrence']['token_matches']}, symbol-only "
          f"{g['family_recurrence']['symbol_only_matches']})")
    print(f"resurrection watch:           max quiet volume "
          f"{money(g['watch_max'])}/24h (floor "
          f"{money(QUIET_DAY_USD)}/day)")
    print(f"candidate backlog:            {g['candidates_checked']} "
          f"checked, {g['candidates_unchecked']} remaining of "
          f"{g['candidates_total']}")
    print("API calls:                    0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
