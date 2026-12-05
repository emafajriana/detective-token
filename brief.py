#!/usr/bin/env python3
"""Detective Token — daily brief generator (step 4, REPORT layer).

Writes the daily "Laporan Kuburan" from the local database: patrol and
detector state, every confirmed case with its evidence numbers, the
genealogy families, and an honest resurrection section (empty until
the detector proves one — an empty section is the correct output, not
an error). Template-driven on purpose: the text is assembled from
fixed section templates filled with database values, never free-form,
so every number in the brief is a number the database holds, and each
section names where its numbers came from and when they were read.

Two files per day, in briefs/:
  briefs/<YYYY-MM-DD>.id.md   Bahasa Indonesia
  briefs/<YYYY-MM-DD>.en.md   English
The date is the Asia/Bangkok calendar date (the operator's timezone);
all timestamps inside are UTC, as stored. Re-running on the same day
overwrites the same two files with fresh numbers (idempotent).

Usage:
  python3 brief.py once

Standard library only. No API calls: everything comes from the DB
that poller.py / detect.py / genealogy.py maintain.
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
BRIEFS_DIR = os.path.join(REPO_DIR, "briefs")
ANALYSES_DIR = os.path.join(REPO_DIR, "analyses")
BANGKOK = timezone(timedelta(hours=7))

ATTRIBUTION = ("Data: CoinGecko API (onchain, Solana) — "
               "https://www.coingecko.com")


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


def gather(conn, now_utc):
    """All numbers the brief prints, each read once from the DB."""
    g = {"generated_at": poller.utcnow_iso()}
    g["pools_total"] = conn.execute(
        "SELECT COUNT(*) FROM pools").fetchone()[0]
    g["snapshots_total"] = conn.execute(
        "SELECT COUNT(*) FROM snapshots").fetchone()[0]
    g["candidates_total"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates").fetchone()[0]
    g["candidates_unchecked"] = conn.execute(
        "SELECT COUNT(*) FROM history_candidates"
        " WHERE last_checked_at IS NULL").fetchone()[0]
    g["latest_poll"] = conn.execute(
        "SELECT started_at, status FROM poll_runs ORDER BY id DESC"
        " LIMIT 1").fetchone()
    g["latest_detect"] = conn.execute(
        "SELECT started_at, status FROM detect_runs ORDER BY id DESC"
        " LIMIT 1").fetchone()
    g["state_counts"] = {}
    g["states_computed_at"] = None
    try:
        for state, n in conn.execute(
                "SELECT state, COUNT(*) FROM pool_states GROUP BY state"):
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
        addr = case["pool_address"]
        ident = conn.execute(
            "SELECT base_symbol, quote_symbol, name, dex_id"
            " FROM history_candidates WHERE pool_address = ?",
            (addr,)).fetchone() or conn.execute(
            "SELECT base_symbol, quote_symbol, name, dex_id FROM pools"
            " WHERE address = ?", (addr,)).fetchone()
        case["name"] = ident[2] if ident else addr
        case["dex_id"] = ident[3] if ident else None
        feats = conn.execute(
            "SELECT features_json FROM case_features WHERE case_id = ?",
            (case["id"],)).fetchone()
        case["features"] = json.loads(feats[0]) if feats else None
        cases.append(case)
    g["cases"] = cases
    g["deaths"] = [c for c in cases if c["kind"] == "death"]
    g["resurrections"] = [c for c in cases
                          if c["kind"] == "resurrection"]
    cutoff = now_utc - timedelta(hours=24)
    g["new_cases"] = [
        c for c in cases
        if (parse_ts(c["detected_at"]) or now_utc) >= cutoff]

    g["families"] = []
    try:
        fam_of = {}
        for fid, members, sig in conn.execute(
                "SELECT family_id, member_case_ids, signature_json"
                " FROM families ORDER BY family_id"):
            members = json.loads(members)
            g["families"].append({
                "family_id": fid, "members": members,
                "signature": json.loads(sig)})
            for cid in members:
                fam_of[cid] = fid
        g["family_of"] = fam_of
    except sqlite3.OperationalError:
        g["family_of"] = {}
    return g


def latest_analysis_headlines(lang, date_str):
    """Headline bullets from the newest analysis file for `lang`
    (today's file if it exists, else the most recent one), or None
    when no usable analysis exists — the ANALISIS hook: the brief
    gains an analysis section only when analysis.py has run, and
    renders exactly as before when it has not. Guarded: any read
    problem also returns None."""
    heading = "## Sorotan" if lang == "id" else "## Headlines"
    try:
        names = sorted(
            n for n in os.listdir(ANALYSES_DIR)
            if n.endswith(f".{lang}.md"))
    except OSError:
        return None
    if not names:
        return None
    today = f"{date_str}.{lang}.md"
    chosen = today if today in names else names[-1]
    try:
        with open(os.path.join(ANALYSES_DIR, chosen),
                  encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    bullets = []
    in_section = False
    for line in lines:
        if line.strip() == heading:
            in_section = True
            continue
        if in_section:
            if line.startswith("## "):
                break
            if line.strip():
                bullets.append(line)
    if not bullets:
        return None
    return chosen, bullets


def case_line(case, lang, family_of):
    ev = case["evidence"]
    feats = case["features"] or {}
    birth = (feats.get("birth") or {}).get("pool_created_at")
    fam = family_of.get(case["id"])
    if lang == "id":
        text = (
            f"- **{case['name']}** ({case['dex_id']}) — lahir "
            f"{day(birth)}, puncak volume harian "
            f"{money(ev.get('lived_peak_daily_volume_usd'))} pada "
            f"{day(ev.get('lived_peak_day'))}, mati sejak "
            f"{day(case['dead_from'])} ({ev.get('dead_days')} hari di "
            f"bawah $100/hari, maks "
            f"{money(ev.get('max_daily_volume_usd_in_stretch'))}/hari), "
            f"terdeteksi {day(case['detected_at'])}.")
        if fam:
            text += f" Keluarga: {fam}."
        return text
    text = (
        f"- **{case['name']}** ({case['dex_id']}) — born "
        f"{day(birth)}, peak daily volume "
        f"{money(ev.get('lived_peak_daily_volume_usd'))} on "
        f"{day(ev.get('lived_peak_day'))}, dead since "
        f"{day(case['dead_from'])} ({ev.get('dead_days')} days under "
        f"$100/day, max "
        f"{money(ev.get('max_daily_volume_usd_in_stretch'))}/day), "
        f"detected {day(case['detected_at'])}.")
    if fam:
        text += f" Family: {fam}."
    return text


def render(g, lang, date_str):
    idn = lang == "id"
    L = []
    gen_local = parse_ts(g["generated_at"]).astimezone(BANGKOK)
    L.append("# Detective Token — Laporan Kuburan" if idn
             else "# Detective Token — Graveyard Report")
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

    sc = g["state_counts"]
    L.append("## Ringkasan" if idn else "## Summary")
    L.append("")
    if idn:
        L.append(f"- Pool terpantau di arsip: **{g['pools_total']:,}** "
                 f"(snapshot tersimpan: {g['snapshots_total']:,})")
        L.append(f"- Klasifikasi terakhir: aktif "
                 f"{sc.get('active', 0):,}, memudar "
                 f"{sc.get('fading', 0):,}, mati {sc.get('dead', 0):,} "
                 f"(dihitung {g['states_computed_at']})")
        L.append(f"- Kasus terkonfirmasi: **{len(g['cases'])}** "
                 f"({len(g['deaths'])} kematian, "
                 f"{len(g['resurrections'])} kebangkitan); "
                 f"{len(g['new_cases'])} terdeteksi dalam 24 jam "
                 f"terakhir")
        L.append(f"- Kandidat riwayat menunggu pemeriksaan: "
                 f"{g['candidates_unchecked']:,} dari "
                 f"{g['candidates_total']:,}")
    else:
        L.append(f"- Pools tracked in the archive: "
                 f"**{g['pools_total']:,}** (snapshots stored: "
                 f"{g['snapshots_total']:,})")
        L.append(f"- Latest classification: active "
                 f"{sc.get('active', 0):,}, fading "
                 f"{sc.get('fading', 0):,}, dead {sc.get('dead', 0):,} "
                 f"(computed {g['states_computed_at']})")
        L.append(f"- Confirmed cases: **{len(g['cases'])}** "
                 f"({len(g['deaths'])} deaths, "
                 f"{len(g['resurrections'])} resurrections); "
                 f"{len(g['new_cases'])} detected in the last 24 hours")
        L.append(f"- History candidates awaiting a check: "
                 f"{g['candidates_unchecked']:,} of "
                 f"{g['candidates_total']:,}")
    L.append("")

    L.append("## Kasus baru (24 jam terakhir)" if idn
             else "## New cases (last 24 hours)")
    L.append("")
    if g["new_cases"]:
        for case in g["new_cases"]:
            L.append(case_line(case, lang, g["family_of"]))
    else:
        L.append("Tidak ada kasus baru sejak brief kemarin." if idn
                 else "No new cases since yesterday's brief.")
    L.append("")

    L.append("## Kebangkitan" if idn else "## Resurrections")
    L.append("")
    if g["resurrections"]:
        for case in g["resurrections"]:
            L.append(case_line(case, lang, g["family_of"]))
    elif idn:
        L.append(
            "Belum ada kebangkitan yang terbukti sampai hari ini. "
            "Kebangkitan hanya dicatat bila pool yang sudah mati "
            ">= 5 hari berturut-turut (volume harian < $100) kembali "
            "berdagang >= $5.000 dalam sehari, atau pola yang sama "
            "terlihat di snapshot patroli kami — ambang ini yang "
            "menjaga bagian ini tetap kosong daripada penuh dugaan.")
    else:
        L.append(
            "No resurrection has been proven yet as of today. A "
            "resurrection is only recorded when a pool dead for >= 5 "
            "consecutive days (daily volume < $100) trades >= $5,000 "
            "again in a day, or the same pattern shows in our patrol "
            "snapshots — that bar is what keeps this section empty "
            "rather than speculative.")
    L.append("")

    L.append("## Semua kasus kematian" if idn else "## All death cases")
    L.append("")
    for case in g["deaths"]:
        L.append(case_line(case, lang, g["family_of"]))
    L.append("")

    L.append("## Silsilah" if idn else "## Genealogy")
    L.append("")
    if g["families"]:
        for fam in g["families"]:
            sig = fam["signature"]
            names = ", ".join(
                next((c["name"] for c in g["cases"]
                      if c["id"] == cid), f"case {cid}")
                for cid in fam["members"])
            if idn:
                L.append(
                    f"- **{fam['family_id']}** — {sig['member_count']} "
                    f"pool: {names}. Simbol basis: "
                    f"{', '.join(sig['base_symbols'])}; DEX: "
                    f"{', '.join(sig['dex_ids'])}; lahir antara "
                    f"{day(sig['birth_span']['earliest'])} dan "
                    f"{day(sig['birth_span']['latest'])}. Sinyal "
                    f"penghubung: "
                    f"{', '.join(sorted(sig['link_signals']))}.")
            else:
                L.append(
                    f"- **{fam['family_id']}** — {sig['member_count']} "
                    f"pools: {names}. Base symbols: "
                    f"{', '.join(sig['base_symbols'])}; DEXes: "
                    f"{', '.join(sig['dex_ids'])}; born between "
                    f"{day(sig['birth_span']['earliest'])} and "
                    f"{day(sig['birth_span']['latest'])}. Linking "
                    f"signals: "
                    f"{', '.join(sorted(sig['link_signals']))}.")
    else:
        L.append("Belum ada keluarga yang terbentuk dari kasus-kasus "
                 "saat ini." if idn else
                 "No family has formed among the current cases yet.")
    L.append("")

    analysis = latest_analysis_headlines(lang, date_str)
    if analysis:
        source_name, bullets = analysis
        L.append("## Analisis" if idn else "## Analysis")
        L.append("")
        L.append((f"Dari berkas analisis {source_name} (sorotan "
                  f"terbaru lapisan ANALISIS, dibaca saat brief ini "
                  f"dibuat):") if idn else
                 (f"From analysis file {source_name} (the latest "
                  f"headlines of the ANALISIS layer, read when this "
                  f"brief was generated):"))
        L.extend(bullets)
        L.append("")

    L.append("## Sumber data" if idn else "## Data sources")
    L.append("")
    if idn:
        L.append(f"- Angka arsip (pool, snapshot, kandidat, klasifikasi, "
                 f"kasus, keluarga): basis data lokal proyek, dibaca "
                 f"{g['generated_at']} UTC. Basis data ini diisi oleh "
                 f"poller.py dan detect.py dari CoinGecko API.")
        L.append(f"- Patroli terakhir: {g['latest_poll'][0]} "
                 f"(status {g['latest_poll'][1]}); deteksi terakhir: "
                 f"{g['latest_detect'][0]} (status "
                 f"{g['latest_detect'][1]}).")
        L.append("- Angka per kasus (puncak, rentang mati, volume "
                 "kebangkitan): bukti yang tersimpan di tabel cases, "
                 "berasal dari endpoint OHLCV harian CoinGecko "
                 "onchain untuk pool masing-masing (URL lengkap ada "
                 "di berkas kasus di folder cases/).")
    else:
        L.append(f"- Archive figures (pools, snapshots, candidates, "
                 f"classification, cases, families): the project's "
                 f"local database, read {g['generated_at']} UTC. The "
                 f"database is filled by poller.py and detect.py from "
                 f"the CoinGecko API.")
        L.append(f"- Latest patrol: {g['latest_poll'][0]} (status "
                 f"{g['latest_poll'][1]}); latest detection: "
                 f"{g['latest_detect'][0]} (status "
                 f"{g['latest_detect'][1]}).")
        L.append("- Per-case figures (peak, dead stretch, revival "
                 "volume): the evidence stored in the cases table, "
                 "from the CoinGecko onchain daily OHLCV endpoint for "
                 "each pool (full URL in the case files under cases/).")
    L.append("")
    L.append(ATTRIBUTION)
    L.append("")
    return "\n".join(L)


def run_brief(conn):
    now_utc = datetime.now(timezone.utc)
    date_str = now_utc.astimezone(BANGKOK).strftime("%Y-%m-%d")
    g = gather(conn, now_utc)
    os.makedirs(BRIEFS_DIR, exist_ok=True)
    written = []
    for lang in ("id", "en"):
        path = os.path.join(BRIEFS_DIR, f"{date_str}.{lang}.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(render(g, lang, date_str))
        written.append(path)
    return {"date": date_str, "written": written, "cases": len(g["cases"]),
            "deaths": len(g["deaths"]),
            "resurrections": len(g["resurrections"]),
            "new_cases": len(g["new_cases"]),
            "families": len(g["families"]),
            "generated_at": g["generated_at"]}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token daily brief")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="write today's brief (ID + EN)")
    parser.parse_args(argv)

    conn = poller.open_db()
    try:
        summary = run_brief(conn)
    finally:
        conn.close()
    print(f"brief date (Asia/Bangkok): {summary['date']}")
    print(f"generated at (UTC):        {summary['generated_at']}")
    for path in summary["written"]:
        print(f"written:                   {path}")
    print(f"cases:                     {summary['cases']} "
          f"(deaths {summary['deaths']}, resurrections "
          f"{summary['resurrections']}, new in 24h "
          f"{summary['new_cases']})")
    print(f"families:                  {summary['families']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
