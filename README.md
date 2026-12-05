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

## Verified results so far (5 Dec 2026)

All figures below are read from the live database at dashboard generation
time — nothing is hand-typed:

- **5,571** Solana pools archived, **7,611** patrol snapshots stored
- **1,048** historical candidates queued for death checks (330 checked)
- **10 confirmed cases: 9 deaths and the project's first resurrection**
- **3 families** reconstructed (one is three pools of the same token across
  two DEXes, corroborated by a shared creator wallet)
- Creator wallets resolved for **10 / 10 cases** (token creator and pool
  creator for every case) via Helius indexed history
- Archive state: 3,961 active pools, 1,590 fading

![Dashboard, full page](docs/images/dashboard-full.png)

## Architecture

Pure Python 3 standard library — no packages to install. State lives in a
local SQLite database (`data/graveyard.db`, WAL mode; the database itself
is not committed to this repo).

| Module | Layer | Job |
| --- | --- | --- |
| `poller.py` | Patroli | Snapshots new + trending Solana pools from CoinGecko on a 30-minute cycle |
| `detect.py` | Deteksi | Classifies pools from own snapshots; checks older pools' daily OHLCV history for death / resurrection patterns |
| `devtrack.py` | Investigasi | Resolves each case's token-creator and pool-creator wallets from Solana chain data (Helius parsed history, public RPC fallback) |
| `genealogy.py` | Investigasi | Profiles each case, scores pairwise family signals, groups families; can flag a newborn that matches a known family |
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
   python3 genealogy.py once   # profile cases, group families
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

## Attribution

Data provided by the CoinGecko API (https://www.coingecko.com/en/api).
Creator-resolution indexing by Helius (https://www.helius.dev).
