# Dashboard drafts — Graveyard Shift

Three static, single-file HTML directions for the project dashboard. All figures
in these drafts were pulled from `data/graveyard.db` at build time
(DB read 2026-12-05T01:15:10Z); each file carries its generation timestamp and
a CoinGecko attribution. No external requests — inline CSS, system fonts only,
so they render identically offline.

## Draft A — `draft-a-graveyard.html` (graveyard at night)

Dark charcoal / green-black mood piece: the 7 death cases are tombstone cards
(R.I.P., born — died dates, peak volume, quiet stretch), plus a dashed
"family plot" panel for FAM-001 and a quiet resurrection watch. Strength: it
*is* the brand — memorable in a demo video and instantly tells the story.
Emphasizes narrative and the graves themselves over dense data; best if the
demo leads with character.

## Draft B — `draft-b-console.html` (data console)

Clean light console: stat tiles, a full sortable-looking table of the 7 cases
(peak, death date, days dead, quiet max, latest reading), the FAM-001 card,
and a resurrection-watch table with distance-to-floor bars. Strength: the most
judge-friendly — every number is visible, comparable, and auditable at a
glance, mirroring how brief.py/analysis.py already present evidence.
Emphasizes density and verifiability over mood.

## Draft C — `draft-c-brief.html` (newspaper / brief-first)

Today's "Laporan Kuburan" as a broadsheet: masthead, dateline, the seven cases
written as obituary stories, a boxed "resurrections: none yet" verdict, and
stats / watch / analysis as side columns. Strength: it demos the REPORT layer
as the product — the brief is the hero, the dashboard is the newspaper it
prints. Emphasizes the daily-brief concept (ID + EN editions already exist as
markdown); best if the pitch is "an agent that publishes", not "an agent with
charts".

## Regenerating the chosen draft with fresh data

Whichever draft is picked becomes a small generator (e.g. `dashboard.py`,
stdlib only, same pattern as brief.py / analysis.py): open `data/graveyard.db`
read-only, run the queries below, render the template, write the HTML with a
fresh generation timestamp. The numbers in these drafts came from exactly
these queries:

- Totals: `SELECT COUNT(*) FROM pools;` · `SELECT COUNT(*) FROM snapshots;`
- Candidates: `SELECT COUNT(*) FROM history_candidates;` ·
  `... WHERE last_checked_at IS NOT NULL` (checked; total − checked = remaining)
- States: `SELECT state, COUNT(*) FROM pool_states GROUP BY state;`
- Cases: `cases` joined to `case_features.features_json`
  (`identity` → name/DEX/born, `life` → peak volume/day, `death` → dead_from,
  quiet-stretch days + max, `pool_now` → latest 24h volume)
- Family: `families` + `family_links` (member case ids, link scores, signature)
- Resurrection watch: `pool_states` where state in ('fading','dead'),
  ordered by `latest_volume_usd` desc (floor = $100/day)
- Analysis headlines: newest file in `analyses/` (`.en.md` / `.id.md`),
  "Headlines" section

Nothing here is wired up yet — the drafts are static snapshots for choosing a
direction first.
