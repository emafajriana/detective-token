#!/usr/bin/env python3
"""Detective Token — dev-wallet tracker (step 7, INVESTIGATE layer).

The genealogy matcher (genealogy.py) groups dead pools into families
on pattern signals alone, because the CoinGecko onchain API exposes no
creator data. This module adds the missing hard signal: the wallets
that created each case's token and pool, read straight from Solana
mainnet via plain JSON-RPC (no API key anywhere; the endpoint is
overridable with the SOLANA_RPC_URL env var).

For every case in the detector's `cases` table it resolves:

  (a) TOKEN CREATOR — page `getSignaturesForAddress` on the base
      token mint from newest to oldest (page size 1000, hard cap
      TOKEN_PAGE_CAP pages) and fetch the oldest transaction. If it
      is a pump.fun create (program 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P),
      the creator is the non-mint signer among that instruction's
      accounts (method `pumpfun_create`); otherwise the fee-paying
      signer of the mint-initialisation transaction is the deployer
      candidate (method `mint_init_signer`).
  (b) POOL CREATOR — the same paging on the pool address itself
      (cap POOL_PAGE_CAP pages); the fee-paying signer of its
      earliest transaction created the pool (method
      `pool_init_signer`).

Results persist in the `case_creators` table and are merged into each
case's JSON file under cases/ (the `creators` key). Unresolved
lookups record the reason in the *_method column
(`unresolved-history-too-deep` when the page cap is hit,
`unresolved-rpc` after repeated 429s, `unresolved-error` otherwise)
so a re-run skips finished cases and retries only transient failures.

Evidence rule (asymmetric, by design): a SHARED creator wallet is
strong evidence of one launcher; DIFFERENT wallets prove nothing —
serial launchers use many wallets. genealogy.py therefore only ever
ADDS score for a shared creator, never subtracts for different ones.

Step 9 adds an indexed path in front of the paging: each
unresolved slot is first tried against Helius's parsed
transaction-history API, whose server-side indexing (oldest-first
ordering + transaction-type filters) reaches creation
transactions that raw paging cannot. A creation found there is
recorded with method `helius_create`. The public-RPC paging above
remains the fallback, and with Helius unavailable the behavior
is exactly the step-7 behavior.

Step 10 rewires the Helius transport to the registered connector
`custom.helius`: pages are fetched by invoking the connector
helper (~/workspace/custom-connectors/custom.helius/bin/helius.py),
which places the key via the surrogate exchange — the key itself
never appears in this process, an env var, a file, or a log. The
path counts as configured when the helper exists and its health
check passes. A HELIUS_API_KEY env var, when set, remains as a
dormant direct-transport fallback and is never required.

Usage:
  python3 devtrack.py once

Standard library only.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import poller  # noqa: E402  (open_db, utcnow_iso)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
CASES_DIR = os.path.join(REPO_DIR, "cases")

DEFAULT_RPC_URL = "https://api.mainnet-beta.solana.com"
PUMPFUN_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SYSTEM_PROGRAM_ID = "11111111111111111111111111111111"

PAGE_SIZE = 1000
TOKEN_PAGE_CAP = 25   # 25k signatures of mint history, then we stop
POOL_PAGE_CAP = 10    # pools accrue swap txs fast; 10k is generous
SLEEP_BETWEEN_CALLS_S = 1.0
MAX_429_RETRIES = 3
BACKOFF_S = (2.0, 5.0, 10.0)

CREATORS_SCHEMA = """
CREATE TABLE IF NOT EXISTS case_creators (
    case_id              INTEGER PRIMARY KEY,
    token_mint           TEXT,
    token_creator        TEXT,
    token_creator_method TEXT,
    token_creator_tx     TEXT,
    pool_creator         TEXT,
    pool_creator_method  TEXT,
    pool_creator_tx      TEXT,
    resolved_at          TEXT
);
"""


def rpc_url():
    return os.environ.get("SOLANA_RPC_URL") or DEFAULT_RPC_URL


class RpcRateLimited(Exception):
    """The endpoint kept answering 429 after all retries."""


class RpcError(Exception):
    """Any other RPC-level failure (HTTP error, JSON-RPC error)."""


class RpcClient:
    """Minimal, gentle JSON-RPC client: a fixed pause before every
    call and bounded exponential backoff on rate limits."""

    def __init__(self, url):
        self.url = url
        self.calls = 0
        self._next_id = 0

    def call(self, method, params):
        self._next_id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._next_id,
                           "method": method, "params": params}).encode()
        retries = 0
        while True:
            time.sleep(SLEEP_BETWEEN_CALLS_S)
            self.calls += 1
            req = urllib.request.Request(
                self.url, data=body,
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    payload = json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 429 and retries < MAX_429_RETRIES:
                    time.sleep(BACKOFF_S[retries])
                    retries += 1
                    continue
                if e.code == 429:
                    raise RpcRateLimited(
                        f"{method}: HTTP 429 after {retries} retries")
                raise RpcError(f"{method}: HTTP {e.code}")
            except (urllib.error.URLError, TimeoutError,
                    ConnectionError) as e:
                raise RpcError(f"{method}: {e}")
            error = payload.get("error")
            if error:
                code = error.get("code")
                if code in (-32429, -32005) and retries < MAX_429_RETRIES:
                    time.sleep(BACKOFF_S[retries])
                    retries += 1
                    continue
                if code in (-32429, -32005):
                    raise RpcRateLimited(
                        f"{method}: JSON-RPC {code} after retries")
                raise RpcError(f"{method}: JSON-RPC {code} "
                               f"{error.get('message')}")
            return payload.get("result")


# ---------------------------------------------------------------------------
# History paging + transaction reading
# ---------------------------------------------------------------------------

def oldest_signature(client, address, page_cap):
    """Page an address's signatures newest -> oldest until history
    runs out. Returns (signature, status): status is 'ok' or
    'history-too-deep' (cap hit with pages still full). The signature
    is the oldest SUCCESSFUL transaction on the final page."""
    before = None
    oldest = None
    for _ in range(page_cap):
        opts = {"limit": PAGE_SIZE}
        if before:
            opts["before"] = before
        entries = client.call("getSignaturesForAddress",
                              [address, opts])
        if not entries:
            break
        oldest = entries[-1]["signature"]
        for entry in reversed(entries):
            if entry.get("err") is None:
                oldest = entry["signature"]
                break
        if len(entries) < PAGE_SIZE:
            return oldest, "ok"
        before = entries[-1]["signature"]
    else:
        return None, "history-too-deep"
    return oldest, "ok"


def fetch_tx(client, signature):
    return client.call("getTransaction", [
        signature, {"encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 1}])


def account_keys(tx):
    """Static account keys of a parsed transaction:
    [{pubkey, signer, writable}]."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    return msg.get("accountKeys") or []


def fee_payer(tx):
    keys = account_keys(tx)
    return keys[0]["pubkey"] if keys else None


def all_instructions(tx):
    """Top-level instructions plus every inner (CPI) instruction."""
    msg = (tx.get("transaction") or {}).get("message") or {}
    ixs = list(msg.get("instructions") or [])
    meta = tx.get("meta") or {}
    for inner in meta.get("innerInstructions") or []:
        ixs.extend(inner.get("instructions") or [])
    return ixs


def pumpfun_create_creator(tx, mint):
    """If the tx carries a pump.fun instruction that references the
    mint, the creator is the non-mint signer among that instruction's
    accounts (the 'user' of the create call). Returns None when the
    tx is not a pump.fun create for this mint."""
    signers = {k["pubkey"] for k in account_keys(tx) if k.get("signer")}
    for ix in all_instructions(tx):
        if ix.get("programId") != PUMPFUN_PROGRAM_ID:
            continue
        accounts = ix.get("accounts") or []
        if mint not in accounts:
            continue
        candidates = [a for a in accounts
                      if a in signers and a != mint]
        if len(candidates) == 1:
            return candidates[0]
        payer = fee_payer(tx)
        if payer in candidates:
            return payer
        if candidates:
            return candidates[0]
    return None


# ---------------------------------------------------------------------------
# Resolution — each returns {status, wallet, method, tx}; status is
# 'resolved' or one of the unresolved-* reasons. These never raise:
# RPC failures are folded into the status so one bad case cannot
# abort a run.
# ---------------------------------------------------------------------------

def resolve_token_creator(client, mint):
    if not mint:
        return {"status": "unresolved-no-mint", "wallet": None,
                "method": "unresolved-no-mint", "tx": None}
    try:
        sig, status = oldest_signature(client, mint, TOKEN_PAGE_CAP)
        if status != "ok":
            return {"status": "unresolved-history-too-deep",
                    "wallet": None,
                    "method": "unresolved-history-too-deep", "tx": None}
        if not sig:
            return {"status": "unresolved-no-history", "wallet": None,
                    "method": "unresolved-no-history", "tx": None}
        tx = fetch_tx(client, sig)
        if not tx:
            return {"status": "unresolved-error", "wallet": None,
                    "method": "unresolved-error", "tx": sig}
        creator = pumpfun_create_creator(tx, mint)
        if creator:
            return {"status": "resolved", "wallet": creator,
                    "method": "pumpfun_create", "tx": sig}
        return {"status": "resolved", "wallet": fee_payer(tx),
                "method": "mint_init_signer", "tx": sig}
    except RpcRateLimited:
        return {"status": "unresolved-rpc", "wallet": None,
                "method": "unresolved-rpc", "tx": None}
    except RpcError as e:
        print(f"  token creator {mint}: {e}")
        return {"status": "unresolved-error", "wallet": None,
                "method": "unresolved-error", "tx": None}


def resolve_pool_creator(client, pool_address):
    try:
        sig, status = oldest_signature(client, pool_address,
                                       POOL_PAGE_CAP)
        if status != "ok":
            return {"status": "unresolved-history-too-deep",
                    "wallet": None,
                    "method": "unresolved-history-too-deep", "tx": None}
        if not sig:
            return {"status": "unresolved-no-history", "wallet": None,
                    "method": "unresolved-no-history", "tx": None}
        tx = fetch_tx(client, sig)
        if not tx:
            return {"status": "unresolved-error", "wallet": None,
                    "method": "unresolved-error", "tx": sig}
        return {"status": "resolved", "wallet": fee_payer(tx),
                "method": "pool_init_signer", "tx": sig}
    except RpcRateLimited:
        return {"status": "unresolved-rpc", "wallet": None,
                "method": "unresolved-rpc", "tx": None}
    except RpcError as e:
        print(f"  pool creator {pool_address}: {e}")
        return {"status": "unresolved-error", "wallet": None,
                "method": "unresolved-error", "tx": None}


# ---------------------------------------------------------------------------
# Helius indexed resolution (step 9)
#
# The public RPC can only page a mint's raw signature history, and a
# busy mint's birth sits behind tens of millions of signatures
# (step 7). Helius's parsed transaction-history API indexes history
# server-side: it can serve an address's transactions oldest-first
# (sort-order=asc) and filter by transaction type, so a creation
# transaction is reachable in a page or two instead of never.
#
# Endpoint (Helius docs, verified 2026-12-05):
#   GET https://api.helius.xyz/v0/addresses/{address}/transactions
#       ?api-key=<KEY>&limit=100&sort-order=asc
# Pagination cursors: the current docs name them before-signature
# (desc) / after-signature (asc); the classic API used `before`
# (desc). Descending requests therefore carry BOTH spellings with
# the same value — the API reads the one it knows and ignores the
# other. With a type filter, when the current search window holds
# no match the API answers an ERROR payload carrying the signature
# to continue from; _helius_pages follows those too.
#
# Transport (step 10): pages are fetched through the registered
# connector `custom.helius` — HeliusClient shells out to the
# connector helper (HELIUS_HELPER), which places the key in the
# api-key query parameter via the surrogate exchange. The key
# itself never enters this process and is NEVER printed or
# logged: the client prints nothing, error messages carry only
# HTTP status codes / exception type names, and callers print a
# redacted marker line at most. If the connector is unavailable,
# a HELIUS_API_KEY env var (when set) drives a dormant direct
# transport with the same handling.
# ---------------------------------------------------------------------------

HELIUS_BASE_URL = "https://api.helius.xyz"
HELIUS_PAGE_LIMIT = 100
HELIUS_PAGE_CAP = 10        # requests per strategy, continuations incl.
HELIUS_SLEEP_S = 0.5
HELIUS_CREATION_TYPES = ("CREATE", "TOKEN_MINT")
_SIG_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{43,88}")
HELIUS_HELPER = os.path.expanduser(
    "~/workspace/custom-connectors/custom.helius/bin/helius.py")


def helius_api_key():
    return os.environ.get("HELIUS_API_KEY") or None


def helius_helper_path():
    """The connector helper's path when it exists, else None."""
    if os.path.isfile(HELIUS_HELPER):
        return HELIUS_HELPER
    return None


_connector_health = None


def helius_connector_ok():
    """True when the custom.helius helper exists and its health
    check passes (one getHealth call, cached per process). This
    is the step-10 'configured' test for the Helius path."""
    global _connector_health
    if _connector_health is None:
        _connector_health = False
        helper = helius_helper_path()
        if helper:
            try:
                proc = subprocess.run(
                    [sys.executable, helper, "health"],
                    capture_output=True, text=True, timeout=60)
                _connector_health = proc.returncode == 0
            except (subprocess.SubprocessError, OSError):
                _connector_health = False
    return _connector_health


class HeliusError(Exception):
    """Helius answered with an error (or never answered). Messages
    never contain the request URL, so the key cannot leak through
    an exception string."""


class HeliusAuthError(HeliusError):
    """The API key was rejected (HTTP 401/403); the path disables
    itself for the rest of the run."""


class HeliusClient:
    """Minimal client for the parsed transaction-history API:
    gentle pacing + bounded 429 backoff, mirroring RpcClient.

    Two transports behind one interface (get_page): the connector
    transport (step 10, preferred) shells out to the custom.helius
    helper, which carries the key via the surrogate exchange; the
    direct transport (step 9) builds the api-key URL from the
    HELIUS_API_KEY env var. Exactly one is active per client."""

    def __init__(self, api_key=None, helper_path=None):
        self._api_key = api_key
        self._helper_path = helper_path
        self.calls = 0
        self.disabled = False

    @property
    def via_connector(self):
        return self._helper_path is not None

    def _url(self, address, params):
        query = {"api-key": self._api_key}
        query.update(params)
        return (f"{HELIUS_BASE_URL}/v0/addresses/{address}"
                f"/transactions?{urllib.parse.urlencode(query)}")

    def get_page(self, address, params):
        """One GET; returns the decoded JSON (a list of parsed txs,
        or a dict for the type-filter continuation errors). Raises
        HeliusAuthError on 401/403, HeliusError otherwise."""
        if self.disabled:
            raise HeliusAuthError("helius path disabled (auth)")
        if self.via_connector:
            return self._get_page_connector(address, params)
        return self._get_page_direct(address, params)

    def _get_page_direct(self, address, params):
        url = self._url(address, params)
        retries = 0
        while True:
            time.sleep(HELIUS_SLEEP_S)
            self.calls += 1
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 429 and retries < MAX_429_RETRIES:
                    time.sleep(BACKOFF_S[retries])
                    retries += 1
                    continue
                if e.code in (401, 403):
                    self.disabled = True
                    raise HeliusAuthError(f"HTTP {e.code}")
                raise HeliusError(f"HTTP {e.code}")
            except (urllib.error.URLError, TimeoutError,
                    ConnectionError) as e:
                # Type name only: a transport error's text could in
                # principle embed the URL (and with it the key).
                raise HeliusError(f"transport error: {type(e).__name__}")

    _PARAM_FLAGS = (("type", "--type"),
                    ("sort-order", "--sort-order"),
                    ("before-signature", "--before-signature"),
                    ("before", "--before"),
                    ("after-signature", "--after-signature"),
                    ("limit", "--limit"))

    def _get_page_connector(self, address, params):
        """One history page via the connector helper subprocess.
        The helper prints the raw body on stdout and the HTTP
        status on stderr, and maps statuses onto exit codes
        (0 ok, 3 auth, 4 rate-limited, 1 other HTTP error,
        2 transport failure). No key is ever in the argv: the
        helper attaches the surrogate itself."""
        argv = [sys.executable, self._helper_path, "history",
                address]
        for key, flag in self._PARAM_FLAGS:
            if params.get(key) is not None:
                argv += [flag, str(params[key])]
        retries = 0
        while True:
            time.sleep(HELIUS_SLEEP_S)
            self.calls += 1
            try:
                proc = subprocess.run(argv, capture_output=True,
                                      text=True, timeout=120)
            except (subprocess.SubprocessError, OSError) as e:
                raise HeliusError(
                    f"transport error: {type(e).__name__}")
            status = None
            for line in proc.stderr.splitlines():
                if line.startswith("http_status:"):
                    try:
                        status = int(line.split(":", 1)[1])
                    except ValueError:
                        status = None
            if proc.returncode == 0:
                try:
                    return json.loads(proc.stdout)
                except ValueError:
                    raise HeliusError(
                        "transport error: JSONDecodeError")
            if proc.returncode == 4 or status == 429:
                if retries < MAX_429_RETRIES:
                    time.sleep(BACKOFF_S[retries])
                    retries += 1
                    continue
                raise HeliusError("HTTP 429")
            if proc.returncode == 3 or status in (401, 403):
                self.disabled = True
                raise HeliusAuthError(f"HTTP {status or 401}")
            if status is not None:
                raise HeliusError(f"HTTP {status}")
            raise HeliusError("transport error: HelperError")


def _continuation_signature(payload):
    """The type-filtered endpoint answers an error payload carrying
    the signature to continue from when its search window holds no
    match. Pull that signature out of the payload text."""
    if not isinstance(payload, dict):
        return None
    matches = _SIG_RE.findall(json.dumps(payload))
    return matches[-1] if matches else None


def _helius_pages(client, address, base_params):
    """Yield parsed-tx pages for one address, newest-first unless
    base_params asks for sort-order=asc. Follows both the normal
    signature cursor and the type-filter continuation errors.
    Bounded by HELIUS_PAGE_CAP requests in total."""
    ascending = base_params.get("sort-order") == "asc"
    cursor = None
    for _ in range(HELIUS_PAGE_CAP):
        params = dict(base_params)
        params["limit"] = HELIUS_PAGE_LIMIT
        if cursor:
            if ascending:
                params["after-signature"] = cursor
            else:
                # Current docs: before-signature; classic API:
                # before. Send both, same value (see banner).
                params["before-signature"] = cursor
                params["before"] = cursor
        payload = client.get_page(address, params)
        if isinstance(payload, dict):
            cont = _continuation_signature(payload)
            if cont and cont != cursor:
                cursor = cont
                continue
            return
        if not payload:
            return
        yield payload
        last_sig = payload[-1].get("signature")
        if len(payload) < HELIUS_PAGE_LIMIT or not last_sig \
                or last_sig == cursor:
            return
        cursor = last_sig


def helius_instructions(tx):
    """Top-level instructions plus every inner (CPI) instruction,
    in the enhanced-API shape ({accounts, data, programId})."""
    out = []
    for ix in tx.get("instructions") or []:
        out.append(ix)
        out.extend(ix.get("innerInstructions") or [])
    return out


def helius_is_creation_candidate(tx, address):
    """Client-side creation filter, applied no matter what the
    server-side type filter returned (the exact classification of
    a mint/pool creation varies): the tx is typed as a creation, or
    it carries a pump.fun / token-program / system instruction
    that references the address. (SPL token transfers never carry
    the mint among their instruction accounts, so the token-program
    leg does not fire on ordinary transfers.)"""
    if tx.get("type") in HELIUS_CREATION_TYPES:
        return True
    for ix in helius_instructions(tx):
        if address not in (ix.get("accounts") or []):
            continue
        if ix.get("programId") in (PUMPFUN_PROGRAM_ID,
                                   TOKEN_PROGRAM_ID,
                                   TOKEN2022_PROGRAM_ID,
                                   SYSTEM_PROGRAM_ID):
            return True
    return False


def helius_extract_creator(tx, address):
    """Creator wallet for a creation candidate, or None when the
    parsed shape does not prove one. Helius's feePayer is the
    transaction's first signer — for a creation that is the wallet
    that created. For a pump.fun create the fee payer must ALSO sit
    among the create instruction's accounts (the call's 'user'):
    if some other wallet paid the fees, the shape is ambiguous and
    we refuse to guess."""
    fee = tx.get("feePayer")
    if not fee or fee == address:
        return None
    for ix in helius_instructions(tx):
        if ix.get("programId") != PUMPFUN_PROGRAM_ID:
            continue
        accounts = ix.get("accounts") or []
        if address in accounts:
            return fee if fee in accounts else None
    return fee


def _tx_age_key(tx):
    return (tx.get("slot") or 0, tx.get("timestamp") or 0)


def _best_candidate(txs, address):
    """Oldest creation candidate with a provable creator in a page
    of parsed txs, as (tx, creator); None when the page has none."""
    best = None
    for tx in txs:
        if not helius_is_creation_candidate(tx, address):
            continue
        creator = helius_extract_creator(tx, address)
        if not creator:
            continue
        if best is None or _tx_age_key(tx) < _tx_age_key(best[0]):
            best = (tx, creator)
    return best


def _page_is_ascending(txs):
    keys = [_tx_age_key(tx) for tx in txs
            if tx.get("slot") or tx.get("timestamp")]
    return all(keys[i] <= keys[i + 1] for i in range(len(keys) - 1))


def helius_creation_for(client, address):
    """Fetch an address's creation transaction through the indexed
    history. Returns (tx, creator) or (None, None).

    Strategy 1: oldest-first pages — with sort-order=asc the birth
    transaction sits on page one. A page that comes back in
    descending order despite the request (an API that ignores the
    parameter) is NOT trusted and ends the strategy.
    Strategy 2: server-side type-filtered scans (CREATE, then
    TOKEN_MINT), walked newest-first with continuation handling;
    the oldest candidate across the filtered set wins."""
    try:
        for page in _helius_pages(client, address,
                                  {"sort-order": "asc"}):
            if not _page_is_ascending(page):
                break
            found = _best_candidate(page, address)
            if found:
                return found
    except HeliusError:
        if client.disabled:
            raise
    for tx_type in HELIUS_CREATION_TYPES:
        try:
            best = None
            for page in _helius_pages(client, address,
                                      {"type": tx_type}):
                cand = _best_candidate(page, address)
                if cand and (best is None or _tx_age_key(cand[0])
                             < _tx_age_key(best[0])):
                    best = cand
            if best:
                return best
        except HeliusError:
            if client.disabled:
                raise
    return None, None


def resolve_creator_helius(client, address):
    """Helius resolver shared by both creator slots; the result
    dict matches the RPC resolvers' shape, with method
    `helius_create` on success. Never raises: API failures fold
    into the status so the caller can fall back to the RPC path."""
    if not address:
        return {"status": "unresolved-no-address", "wallet": None,
                "method": "unresolved-no-address", "tx": None}
    try:
        tx, creator = helius_creation_for(client, address)
    except HeliusAuthError:
        return {"status": "unresolved-helius-auth", "wallet": None,
                "method": "unresolved-helius-auth", "tx": None}
    except HeliusError as e:
        print(f"  helius creator {address}: {e}")
        return {"status": "unresolved-helius-error", "wallet": None,
                "method": "unresolved-helius-error", "tx": None}
    if tx and creator:
        return {"status": "resolved", "wallet": creator,
                "method": "helius_create", "tx": tx.get("signature")}
    return {"status": "unresolved-helius-empty", "wallet": None,
            "method": "unresolved-helius-empty", "tx": None}


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------

def load_existing(conn):
    rows = {}
    for row in conn.execute(
            "SELECT case_id, token_mint, token_creator,"
            " token_creator_method, token_creator_tx, pool_creator,"
            " pool_creator_method, pool_creator_tx, resolved_at"
            " FROM case_creators"):
        rows[row[0]] = dict(zip(
            ["case_id", "token_mint", "token_creator",
             "token_creator_method", "token_creator_tx", "pool_creator",
             "pool_creator_method", "pool_creator_tx", "resolved_at"],
            row))
    return rows


def is_finished(row):
    """A stored row needs no re-run when neither lookup ended in a
    transient RPC failure (history-too-deep and friends are final:
    paging again would hit the same wall)."""
    if not row:
        return False
    return row["token_creator_method"] != "unresolved-rpc" \
        and row["pool_creator_method"] != "unresolved-rpc"


def creators_dict(row):
    return {
        "token_mint": row["token_mint"],
        "token_creator": row["token_creator"],
        "token_creator_method": row["token_creator_method"],
        "token_creator_tx": row["token_creator_tx"],
        "pool_creator": row["pool_creator"],
        "pool_creator_method": row["pool_creator_method"],
        "pool_creator_tx": row["pool_creator_tx"],
        "resolved_at": row["resolved_at"],
    }


def merge_case_file(case_id, creators):
    """Add/refresh the `creators` key in cases/case-<id>.json,
    keeping every prior field. Missing files are left alone —
    genealogy.py regenerates them (with creators attached) on its
    next run."""
    path = os.path.join(CASES_DIR, f"case-{case_id}.json")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    data["creators"] = creators
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")


# ---------------------------------------------------------------------------
# Run orchestration
# ---------------------------------------------------------------------------

def upsert_row(conn, row):
    """Insert/replace one case_creators row, riding out the write
    locks the patrol/detector crons hold on the shared DB (the
    default 5 s busy timeout was not enough — two runs died on
    'database is locked' before this retry existed)."""
    sql = (
        "INSERT INTO case_creators (case_id, token_mint,"
        " token_creator, token_creator_method, token_creator_tx,"
        " pool_creator, pool_creator_method, pool_creator_tx,"
        " resolved_at) VALUES (?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(case_id) DO UPDATE SET"
        " token_mint=excluded.token_mint,"
        " token_creator=excluded.token_creator,"
        " token_creator_method=excluded.token_creator_method,"
        " token_creator_tx=excluded.token_creator_tx,"
        " pool_creator=excluded.pool_creator,"
        " pool_creator_method=excluded.pool_creator_method,"
        " pool_creator_tx=excluded.pool_creator_tx,"
        " resolved_at=excluded.resolved_at")
    params = (row["case_id"], row["token_mint"], row["token_creator"],
              row["token_creator_method"], row["token_creator_tx"],
              row["pool_creator"], row["pool_creator_method"],
              row["pool_creator_tx"], row["resolved_at"])
    for attempt in range(8):
        try:
            conn.execute(sql, params)
            conn.commit()
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or attempt == 7:
                raise
            conn.rollback()
            time.sleep(5)


# Slot methods a previous public-RPC run already proved final:
# re-paging would only reproduce the same verdict, so with Helius
# configured a slot carrying one of these is retried through the
# indexed path only, and keeps its stored verdict if Helius also
# finds nothing.
_RPC_FINAL_METHODS = {
    "unresolved-history-too-deep", "unresolved-no-history",
    "unresolved-no-mint", "unresolved-no-address",
    "unresolved-error",
}


def _resolve_slot(hclient, client, address, old, slot, rpc_fn, cache):
    """Resolve one creator slot with Helius configured. An already
    resolved wallet is kept untouched. Otherwise the indexed
    Helius path goes first; the public-RPC resolver is the fallback
    — unless a previous run already proved the RPC path hits a
    final wall for this slot, in which case the stored verdict
    stands."""
    if old and old[slot]:
        return {"status": "resolved", "wallet": old[slot],
                "method": old[slot + "_method"],
                "tx": old[slot + "_tx"]}
    if cache is not None and address and address in cache:
        return cache[address]
    res = resolve_creator_helius(hclient, address)
    if res["status"] != "resolved":
        prior = old[slot + "_method"] if old else None
        if prior in _RPC_FINAL_METHODS:
            res = {"status": prior, "wallet": None,
                   "method": prior, "tx": old[slot + "_tx"]}
        else:
            res = rpc_fn(client, address)
    if cache is not None and address:
        cache[address] = res
    return res


def run_devtrack(conn, client, hclient=None):
    import genealogy  # reuse its case-identity loading verbatim
    cases = genealogy.load_case_rows(conn)
    existing = load_existing(conn)
    mint_cache = {}
    results = []
    for case in cases:
        cid = case["id"]
        old = existing.get(cid)
        # With Helius configured, a finished-but-unresolved row
        # (e.g. history-too-deep from the paging era) earns a retry
        # through the indexed path. Without it, finished rows are
        # skipped exactly as in step 7.
        helius_retry = hclient is not None and old is not None and (
            not old["token_creator"] or not old["pool_creator"])
        if is_finished(old) and not helius_retry:
            print(f"case {cid}: already resolved, skipped")
            results.append(old)
            continue
        mint = case["identity"].get("base_token")
        if hclient is None:
            if mint and mint in mint_cache:
                tok = mint_cache[mint]
            else:
                tok = resolve_token_creator(client, mint)
                if mint:
                    mint_cache[mint] = tok
            pool = resolve_pool_creator(client,
                                         case["pool_address"])
        else:
            tok = _resolve_slot(hclient, client, mint, old,
                                "token_creator",
                                resolve_token_creator, mint_cache)
            pool = _resolve_slot(hclient, client,
                                 case["pool_address"], old,
                                 "pool_creator",
                                 resolve_pool_creator, None)
        row = {
            "case_id": cid,
            "token_mint": mint,
            "token_creator": tok["wallet"],
            "token_creator_method": tok["method"],
            "token_creator_tx": tok["tx"],
            "pool_creator": pool["wallet"],
            "pool_creator_method": pool["method"],
            "pool_creator_tx": pool["tx"],
            "resolved_at": poller.utcnow_iso(),
        }
        # Monotonic guard: a retry may never erase a wallet an
        # earlier run already resolved with a fresh unresolved.
        if old:
            for slot in ("token_creator", "pool_creator"):
                if not row[slot] and old[slot]:
                    row[slot] = old[slot]
                    row[slot + "_method"] = old[slot + "_method"]
                    row[slot + "_tx"] = old[slot + "_tx"]
        # Helius-path retries that changed nothing leave the stored
        # row (and its resolved_at) untouched.
        if hclient is not None and old and all(
                row[k] == old[k] for k in (
                    "token_creator", "token_creator_method",
                    "token_creator_tx", "pool_creator",
                    "pool_creator_method", "pool_creator_tx")):
            print(f"case {cid}: helius retry, no change")
            results.append(old)
            continue
        upsert_row(conn, row)
        merge_case_file(cid, creators_dict(row))
        results.append(row)
        print(f"case {cid}: token_creator="
              f"{row['token_creator'] or row['token_creator_method']}"
              f" | pool_creator="
              f"{row['pool_creator'] or row['pool_creator_method']}")
    return results


def print_summary(results, client, hclient=None):
    tok = [r for r in results if r["token_creator"]]
    pool = [r for r in results if r["pool_creator"]]
    print(f"cases:              {len(results)}")
    print(f"token creators:     {len(tok)} resolved")
    for method in ("pumpfun_create", "mint_init_signer",
                   "helius_create"):
        n = sum(1 for r in tok if r["token_creator_method"] == method)
        if n:
            print(f"  via {method}: {n}")
    print(f"pool creators:      {len(pool)} resolved")
    n = sum(1 for r in pool
            if r["pool_creator_method"] == "helius_create")
    if n:
        print(f"  via helius_create: {n}")
    print(f"RPC calls this run: {client.calls}")
    if hclient is not None:
        print(f"Helius calls:       {hclient.calls}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Detective Token dev-wallet tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("once", help="resolve creators for all cases")
    args = parser.parse_args(argv)

    conn = poller.open_db()
    try:
        conn.execute("PRAGMA busy_timeout = 120000")
        conn.executescript(CREATORS_SCHEMA)
        conn.commit()
        client = RpcClient(rpc_url())
        print(f"RPC endpoint: {client.url}")
        hclient = None
        if helius_connector_ok():
            hclient = HeliusClient(helper_path=helius_helper_path())
            print("Helius path: configured (connector "
                  "custom.helius) — indexed resolution first, "
                  "public RPC as fallback")
        elif helius_api_key():
            hclient = HeliusClient(api_key=helius_api_key())
            print("Helius path: configured (api-key redacted) — "
                  "indexed resolution first, public RPC as fallback")
        else:
            print("Helius path: not configured (connector "
                  "custom.helius unavailable; HELIUS_API_KEY is "
                  "not set) — public-RPC path only")
        results = run_devtrack(conn, client, hclient)
        print_summary(results, client, hclient)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
