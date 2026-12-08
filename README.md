# Detective Token

An autonomous agent that patrols Solana liquidity pools, proves which ones
have died, investigates their family ties — down to the wallet that created
each token — and watches the graves for resurrections.

Built for the **Long Tail** hackathon (CoinGecko API × Superteam, Solana),
**AI Agents** track.

**Live demo (dashboard):** https://emafajriana.github.io/detective-token/

![Detective Token dashboard](docs/images/dashboard-top.png)

## What it does

The agent runs a five-layer pipeline, in plain words:

- **Patroli** = scan token baru — *scan new tokens*
- **Deteksi** = pantau token yang mati — *watch for tokens that die*
- **Investigasi** = telusur silsilah + wallet dev — *trace each case's
  genealogy and its creator wallet*
- **Laporan** = brief harian hasil temuan — *a daily brief of the findings*
- **Analisis** = baca pola besar dari semua data — *archive-wide pattern
  analysis*

Every pool is recorded from birth into a local archive. A pool whose daily
volume collapses and stays under a quiet floor for a sustained stretch is
declared **dead**, with a documented death date. A dead pool that trades
again becomes a **resurrection** case. Each case gets a forensic profile —
birth shape, peak, lifespan — and is matched against the other cases to
reconstruct **families**: groups of pools that share a base token, a launch
pattern, or the very same creator wallet on-chain.

The scope is deliberately narrow: this is not a general new-token scanner.
Newborns are archived as raw material, and flagged at birth only when they
strongly match a known serial-launcher family.

## Verified results (as of 8 Dec 2026, 16:31 WIB)

All figures below are read from the live database — nothing is hand-typed.
The pipeline keeps running (patrol every 30 minutes, detector every
2 hours), so the counts keep moving after this date stamp:

- **14,152** Solana pools tracked, **63,738** patrol snapshots stored
- **1,852** historical candidates queued for death checks (all 1,852
  checked)
- **98 confirmed cases: 83 deaths and 15 resurrections**
- **2 families** reconstructed (92 and 2 member cases), joined by
  **739 family links**; 94 of the 98 cases sit in a family
- Creator wallets resolved for **95 / 98 cases** (token creator and pool
  creator for each) via Helius indexed history — the 3 newest cases,
  detected today, are queued for the next resolution pass
- **73 distinct creator wallets** behind the resolved cases; the first
  funder of every one of them has been traced (see "How Solana is used")
- Developer blacklist: **73 creator wallets**, **378 tokens** those
  wallets are confirmed to have created — **364 of them still live**
  outside the archive and the case list
- Archive state: 10,738 active pools, 2,746 fading, 619 dead

![Dashboard, full page](docs/images/dashboard-full.png)

## The pre-buy check — search any token CA

The dashboard doubles as a pre-buy check. Every archived pool is embedded
in the page; paste a token contract address (CA / mint), a pool address,
or a symbol, and the search runs locally in your browser:

- If the token — or its family — is a **confirmed case**, the page answers
  with a **red warning banner** naming the signal that fired.
- If the CA is **not in the archive yet**, the page asks CoinGecko live
  through a small Cloudflare Worker that keeps the API key server-side
  (the key never reaches the browser), resolves the token's **creator
  wallet**, and compares it against the creators of confirmed cases. A
  match fires an **amber banner** naming the case that wallet created.
- If the creator is clean in our records, the page says so plainly — and
  states, in the same breath, that a clean record is **NOT a safety
  guarantee**. The archive covers the pools it tracks, not every Solana
  token, and risks like honeypots, locked liquidity, or mint authority
  are out of its scope.

The lookup is read-only: searched tokens are never written into the
archive.

## The developer blacklist

`blacklist.py` turns the case archive into a developer blacklist:

- **Build** (pure SQL, no API calls, deterministic): the blacklist is
  rebuilt from the confirmed cases — one row per creator wallet tied to
  at least one case, with its role (token creator / pool creator / both),
  the case ids, the family labels, and the death count — and exported to
  `blacklist.json` for the dashboard / search layer to consume.
- **Expand**: for every blacklisted wallet, the module enumerates the
  *other* tokens that wallet created (Helius parsed history; a candidate
  is stored only after the creator resolver confirms the wallet really
  created that mint). As of 8 Dec 2026 (16:31 WIB) that is **378 confirmed
  tokens**, **364 of them still live** outside our archive and case list — exactly
  the tokens the amber pre-buy warning above exists to catch: new names,
  same developers, old death records.

Naming honesty is a product rule: a blacklisted wallet is a wallet tied
to a *proven death record* in this archive — not a proven rug pull, a
word that needs evidence we do not collect. And a wallet *absent* from
the blacklist is not certified safe; it is simply a wallet this archive
has no death record for.

## Early warning — catching the next launch before it dies

The blacklist also looks forward. `poolcreators.py` resolves the creator
wallets of pools that are still alive but *fading* (2,685 of the 2,746
fading pools currently have both creators resolved), and every fading
pool whose creator sits on the blacklist — or matches a confirmed case's
creator — is **flagged** while it is still trading. Wallets behind three
or more fading or case tokens form a watchlist (183 devs as of this
writing).

The record so far:

- The **first five pools the system ever flagged have all since been
  confirmed dead** — the warnings fired while the pools were fading,
  and every one of them finished dying.
- On 8 Dec the system caught a known serial deployer in the act:
  **Poppy**, whose token creator is the same wallet behind the CLAUDIA
  and ACTG death cases, was flagged **within hours of its birth**.
- The most recent flag, **WAJ** — created by the wallet behind the
  CATEGIVING, POORGOAT, CATE and PUSD cases — resolved the other way:
  flagged while fading, it has since climbed back to active, and no
  pool is flagged as of this writing.

A flag is a warning, not a verdict: it says "this live pool's creator
has a death record", nothing more. Flagged pools can recover — Poppy
and WAJ both did — which is why the archive only calls a pool dead
after the sustained collapse described above.

## Architecture

Pure Python 3 standard library — no packages to install. State lives in a
local SQLite database (`data/graveyard.db`, WAL mode; the database itself
is not committed to this repo).

| Module | Layer | Job |
| --- | --- | --- |
| `poller.py` | Patroli | Snapshots new + trending Solana pools from CoinGecko on a 30-minute cycle |
| `detect.py` | Deteksi | Classifies pools from own snapshots; checks older pools' daily OHLCV history for death / resurrection patterns |
| `devtrack.py` | Investigasi | Resolves each case's token-creator and pool-creator wallets from Solana chain data (Helius parsed history, public RPC fallback) |
| `fundtrack.py` | Investigasi | Walks each creator wallet's funding history back to its first funder — the rotation-resistant corroborating signal |
| `poolcreators.py` | Investigasi | Resolves creators for still-fading pools and exports the early-warning flags + dev watchlist |
| `genealogy.py` | Investigasi | Profiles each case, scores pairwise family signals, groups families; can flag a newborn that matches a known family |
| `blacklist.py` | — | Rebuilds the developer blacklist from the case archive (pure SQL) and enumerates every other token those wallets created, so the pre-buy warning can fire on live tokens |
| `brief.py` | Laporan | Renders the daily brief "Laporan Kuburan" (Bahasa Indonesia + English) from the database — template-driven, every number sourced |
| `analysis.py` | Analisis | Archive-wide aggregates: lifespans, peak bands, death patterns, family recurrence, resurrection watch |
| `dashboard.py` | — | Renders the public dashboard (the live demo above) from the database, read-only |

In production the patrol runs every 30 minutes and the detector every
2 hours, unattended.

## Setup

Requirements: Python 3.10+ (standard library only).

1. Get a CoinGecko API key. A Pro/Analyst-plan key is what the project runs
   on; a demo key also works against the public host (see the auth notes at
   the top of `poller.py`).
2. Copy the example environment file and fill in your key:

   ```sh
   cp .env.example .env
   # edit .env and set COINGECKO_API_KEY=<your key>
   export $(grep -v '^#' .env | xargs)
   ```

3. Run the pipeline, one layer at a time:

   ```sh
   python3 poller.py once      # one patrol cycle (or: poller.py loop)
   python3 detect.py once      # classify + check history candidates
   python3 devtrack.py once    # resolve creator wallets for cases
   python3 fundtrack.py once   # trace each creator wallet's first funder
   python3 genealogy.py once   # profile cases, group families
   python3 blacklist.py once   # rebuild the developer blacklist + blacklist.json
   python3 poolcreators.py once # resolve creators for fading pools + early-warning flags
   python3 analysis.py once    # archive-wide aggregates
   python3 brief.py once       # daily brief (ID + EN) into briefs/
   python3 dashboard.py once   # render dashboard.html
   ```

The creator layer (`devtrack.py`) optionally uses a Helius API key
(`HELIUS_API_KEY` in `.env`) to read parsed transaction history; without
one it falls back to paging the public Solana RPC, which cannot reach the
birth transactions of very active mints — those cases are then honestly
marked unresolved instead of guessed.

## How CoinGecko API is used

CoinGecko's onchain (GeckoTerminal) API is the project's core data source —
every pool, price, and volume figure in the archive comes from it:

- `GET /api/v3/onchain/networks/solana/new_pools` — newborn pools, recorded
  from birth (the genealogy layer's raw material).
- `GET /api/v3/onchain/networks/solana/trending_pools` — keeps actively
  traded pools in the patrol set.
- `GET /api/v3/onchain/networks/solana/tokens/{token}/pools` — candidate
  intake: pool lists of the oldest archived tokens surface older pools the
  patrol never saw (how the archive reached back to a 2023 pool).
- `GET /api/v3/onchain/networks/solana/pools/{pool}/ohlcv/day` — daily
  OHLCV history: death/resurrection detection over long windows, and each
  case's first-100-days birth profile (paged with `before_timestamp`).

Detection, genealogy, briefs, analyses, and the dashboard are all computed
from this data; the brief and dashboard quote figures straight from the
database with their sources.

## How Solana is used

Solana is the chain everything lives on, and it is used directly, not just
as a data label:

- Every pool, token, and DEX in the archive is a Solana on-chain entity,
  identified by its Solana address; pool creation times and trading
  activity are Solana on-chain events.
- The investigation layer reads Solana itself: for each case it finds the
  token mint's creation transaction and the pool's creation transaction and
  extracts the **creator wallet** (the pump.fun create signer, or the
  mint-initialisation fee payer) — via Helius's parsed Solana transaction
  history, with the public Solana RPC as fallback.
- A shared creator wallet is the strongest family signal in the matcher
  (it links two cases on its own). The evidence rule is asymmetric by
  design: the *same* wallet is strong evidence of the same launcher, but
  *different* wallets prove nothing — serial launchers use many wallets,
  so a mismatch never subtracts score and is never reported as "different
  devs". A "family" is measured pattern + on-chain evidence, never a
  claimed identity.
- Because launchers rotate wallets, the investigation layer also walks
  each creator wallet's funding history back to its **first funder**
  (`fundtrack.py` — all 73 creator wallets traced so far). A *shared
  first funder* is a corroborating family signal, deliberately weighted
  below the link threshold so it can never join two cases on its own —
  a funder can be an exchange or a service, so it supports a link, it
  never proves one. It has already earned its place: the ANSEM/USDC
  case was created from a *different* wallet than the ANSEM dev's other
  tokens, and the funder trail — that wallet was funded from the same
  source as the dev's wallet — is what linked it into the ANSEM family.

## Attribution

Data provided by the CoinGecko API (https://www.coingecko.com/en/api).
Creator-resolution indexing by Helius (https://www.helius.dev).
