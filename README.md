# Graveyard Shift

An autonomous agent that patrols dead Solana token pools, detects resurrections, investigates each revived token's genealogy, and publishes a daily brief in Bahasa Indonesia and English.

Built for the **Long Tail** hackathon (CoinGecko API × Superteam, Solana), AI Agents track.

## What it does

1. **Patrol** — a polling engine snapshots Solana pools from the CoinGecko
   onchain API on a regular cycle and keeps a local time series
   (this repository currently contains this layer, `poller.py`).
2. **Detect** — pools that go silent are marked dead; a dead pool that
   trades again becomes a resurrection case. *(planned)*
3. **Investigate ("silsilah")** — each case is pattern-matched against the
   archive of previously recorded pools (birth timing, initial liquidity
   band, name style, first-hour shape) to reconstruct its "family tree".
   *(planned)*
4. **Report** — a daily brief, "Laporan Kuburan", in Bahasa Indonesia and
   English, with every figure tied to the recorded data. *(planned)*

## Setup

Requirements: Python 3.10+ (standard library only, nothing to install).

1. Get a CoinGecko API key (a Pro/Analyst-plan key; the demo key also works
   against the public host, see the note in `poller.py`).
2. Copy the example environment file and fill in your key:

   ```sh
   cp .env.example .env
   # edit .env and set COINGECKO_API_KEY=<your key>
   export $(grep -v '^#' .env | xargs)
   ```

3. Run one polling cycle:

   ```sh
   python3 poller.py once
   ```

   Or poll continuously (default every 30 minutes):

   ```sh
   python3 poller.py loop --interval-min 30
   ```

Snapshots accumulate in `data/graveyard.db` (SQLite): a `pools` table with
one row per pool ever seen, and a `snapshots` table with one row per pool
per cycle (reserve, 24h volume, 24h buys/sells, base-token price).

## How CoinGecko API is used

CoinGecko's onchain (GeckoTerminal) API is the project's only data source
and a core part of the product:

- `GET /api/v3/onchain/networks/solana/new_pools` (pages 1–3 per cycle) —
  records newborn pools from birth, which becomes the raw material for the
  genealogy layer.
- `GET /api/v3/onchain/networks/solana/trending_pools` (page 1 per cycle) —
  keeps actively traded pools in the patrol set.
- Per pool we store the pool/token addresses, DEX, creation time, reserve
  in USD, 24h volume, 24h buy/sell counts, and the base token's USD price.
  Death and resurrection detection is computed from this time series.

## How Solana is used

Everything the agent watches lives on Solana: every pool, token, and DEX in
the database is a Solana onchain entity identified by its Solana address.
The patrol universe is the Solana network of the CoinGecko onchain API, and
pool creation times and trading activity are Solana onchain events.

## Attribution

Data provided by the CoinGecko API (https://www.coingecko.com/en/api).
