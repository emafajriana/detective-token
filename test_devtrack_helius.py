#!/usr/bin/env python3
"""Offline unit checks for devtrack.py's Helius path (step 9).

ALL data in this file is SYNTHETIC and invented for the test — fake
wallets, fake signatures, fake transactions in the Helius enhanced
(parsed) shape. No network, no real API key, no real addresses.
These checks prove the extractor/paging logic against the parsed
shape; they do NOT prove the live endpoint answers this way —
live Helius verification is pending a real HELIUS_API_KEY.

Run: python3 test_devtrack_helius.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import devtrack  # noqa: E402

# --- Invented fixtures (NOT real addresses) -------------------------
FAKE_MINT = "FakeMint111111111111111111111111111111111111"
FAKE_CREATOR = "FakeCreator11111111111111111111111111111111"
FAKE_DEPLOYER = "FakeDeployer1111111111111111111111111111111"
FAKE_RELAYER = "FakeRelayer111111111111111111111111111111111"
FAKE_BONDING = "FakeBondingCurve11111111111111111111111111111"
FAKE_OTHER = "FakeOtherWallet111111111111111111111111111111"
FAKE_SIG_A = "FakeSigA" + "1" * 50
FAKE_SIG_B = "FakeSigB" + "2" * 50
FAKE_SIG_CONT = "FakeContinuationSig" + "3" * 40

PUMPFUN = devtrack.PUMPFUN_PROGRAM_ID
TOKEN = devtrack.TOKEN_PROGRAM_ID
SYSTEM = devtrack.SYSTEM_PROGRAM_ID


def pumpfun_create_tx(fee_payer=FAKE_CREATOR, slot=300_000_100,
                      timestamp=1_750_000_000):
    """A pump.fun-style create in enhanced shape: the create
    instruction references the mint and the creator ('user')."""
    return {
        "signature": FAKE_SIG_A,
        "timestamp": timestamp,
        "slot": slot,
        "type": "CREATE",
        "source": "PUMP_FUN",
        "feePayer": fee_payer,
        "instructions": [{
            "accounts": [FAKE_MINT, FAKE_CREATOR, FAKE_BONDING,
                         FAKE_OTHER, FAKE_OTHER, FAKE_OTHER,
                         FAKE_OTHER, FAKE_CREATOR, SYSTEM, TOKEN,
                         FAKE_OTHER, FAKE_OTHER, FAKE_OTHER,
                         PUMPFUN],
            "data": "fakeinstructiondata",
            "programId": PUMPFUN,
            "innerInstructions": [],
        }],
        "accountData": [],
        "tokenTransfers": [],
        "nativeTransfers": [],
    }


def mint_init_tx(slot=300_000_050, timestamp=1_749_999_000):
    """A plain SPL mint creation: system createAccount for the mint
    + token-program initializeMint, deployer pays the fees."""
    return {
        "signature": FAKE_SIG_B,
        "timestamp": timestamp,
        "slot": slot,
        "type": "TOKEN_MINT",
        "source": "SYSTEM_PROGRAM",
        "feePayer": FAKE_DEPLOYER,
        "instructions": [
            {"accounts": [FAKE_DEPLOYER, FAKE_MINT],
             "data": "fake", "programId": SYSTEM,
             "innerInstructions": []},
            {"accounts": [FAKE_MINT, FAKE_OTHER],
             "data": "fake", "programId": TOKEN,
             "innerInstructions": []},
        ],
        "accountData": [],
        "tokenTransfers": [],
        "nativeTransfers": [],
    }


def swap_tx():
    """An ordinary swap: the mint appears only in tokenTransfers;
    instruction accounts are token accounts, never the mint."""
    return {
        "signature": FAKE_SIG_B,
        "timestamp": 1_751_000_000,
        "slot": 300_500_000,
        "type": "SWAP",
        "source": "RAYDIUM",
        "feePayer": FAKE_OTHER,
        "instructions": [{
            "accounts": [FAKE_OTHER, FAKE_BONDING, FAKE_OTHER],
            "data": "fake", "programId": FAKE_OTHER,
            "innerInstructions": [{
                "accounts": [FAKE_BONDING, FAKE_OTHER, FAKE_OTHER],
                "data": "fake", "programId": TOKEN,
            }],
        }],
        "accountData": [],
        "tokenTransfers": [{"mint": FAKE_MINT, "fromUserAccount":
                             FAKE_OTHER, "toUserAccount": FAKE_OTHER,
                             "amount": 1.0}],
        "nativeTransfers": [],
    }


class StubHelius:
    """Stands in for HeliusClient: replays canned payloads and
    records the params of every request."""

    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = 0
        self.disabled = False
        self.seen_params = []

    def get_page(self, address, params):
        self.calls += 1
        self.seen_params.append(dict(params))
        if self.payloads:
            return self.payloads.pop(0)
        return []


def check(name, cond):
    assert cond, f"FAILED: {name}"
    print(f"  ok: {name}")


def main():
    print("key handling")
    saved = os.environ.pop("HELIUS_API_KEY", None)
    try:
        check("no key in env -> helius_api_key() is None",
              devtrack.helius_api_key() is None)
        os.environ["HELIUS_API_KEY"] = "fake-test-key-not-real"
        check("key in env -> returned verbatim",
              devtrack.helius_api_key() == "fake-test-key-not-real")
    finally:
        if saved is None:
            os.environ.pop("HELIUS_API_KEY", None)
        else:
            os.environ["HELIUS_API_KEY"] = saved

    print("pump.fun create extraction")
    tx = pumpfun_create_tx()
    check("pump.fun create is a creation candidate",
          devtrack.helius_is_creation_candidate(tx, FAKE_MINT))
    check("creator = the create call's user / fee payer",
          devtrack.helius_extract_creator(tx, FAKE_MINT)
          == FAKE_CREATOR)
    relayed = pumpfun_create_tx(fee_payer=FAKE_RELAYER)
    check("relayed fee payer NOT in create accounts -> refuse "
          "to guess (None)",
          devtrack.helius_extract_creator(relayed, FAKE_MINT)
          is None)

    print("plain mint-init extraction")
    tx = mint_init_tx()
    check("mint-init is a creation candidate",
          devtrack.helius_is_creation_candidate(tx, FAKE_MINT))
    check("creator = fee-paying deployer",
          devtrack.helius_extract_creator(tx, FAKE_MINT)
          == FAKE_DEPLOYER)

    print("negative: ordinary swap")
    tx = swap_tx()
    check("swap is NOT a creation candidate",
          not devtrack.helius_is_creation_candidate(tx, FAKE_MINT))

    print("oldest candidate wins")
    older = mint_init_tx()
    newer = pumpfun_create_tx()
    best = devtrack._best_candidate([newer, older], FAKE_MINT)
    check("best candidate is the older mint-init tx",
          best is not None and best[0]["signature"] == FAKE_SIG_B
          and best[1] == FAKE_DEPLOYER)

    print("paging helpers")
    err = {"error": "Failed to find transactions with the "
                    f"specified filters. Continue with signature "
                    f"{FAKE_SIG_CONT} for more results."}
    check("continuation signature extracted from error payload",
          devtrack._continuation_signature(err) == FAKE_SIG_CONT)
    check("ascending page detected",
          devtrack._page_is_ascending([mint_init_tx(),
                                       pumpfun_create_tx()]))
    check("descending page detected",
          not devtrack._page_is_ascending([pumpfun_create_tx(),
                                           mint_init_tx()]))

    print("history paging follows continuation errors")
    stub = StubHelius([err, [pumpfun_create_tx()]])
    pages = list(devtrack._helius_pages(stub, FAKE_MINT,
                                        {"type": "CREATE"}))
    check("one page yielded after the continuation",
          len(pages) == 1
          and pages[0][0]["signature"] == FAKE_SIG_A)
    check("second request carried the continuation cursor",
          stub.seen_params[1].get("before-signature")
          == FAKE_SIG_CONT
          and stub.seen_params[1].get("before") == FAKE_SIG_CONT)

    print("creation lookup strategies (stubbed client)")
    stub = StubHelius([[mint_init_tx(), pumpfun_create_tx()]])
    tx, creator = devtrack.helius_creation_for(stub, FAKE_MINT)
    check("asc strategy finds the oldest creation",
          tx is not None and tx["signature"] == FAKE_SIG_B
          and creator == FAKE_DEPLOYER)
    # API ignores sort-order (page comes back descending): the asc
    # strategy must distrust it and fall through to the type scan.
    stub = StubHelius([[pumpfun_create_tx(), mint_init_tx()],
                       [pumpfun_create_tx()]])
    tx, creator = devtrack.helius_creation_for(stub, FAKE_MINT)
    check("desc page distrusted; type scan finds the create",
          tx is not None and tx["signature"] == FAKE_SIG_A
          and creator == FAKE_CREATOR)
    stub = StubHelius([[], [], []])
    check("empty history -> (None, None)",
          devtrack.helius_creation_for(stub, FAKE_MINT)
          == (None, None))

    print("resolver result shape")
    stub = StubHelius([[pumpfun_create_tx()]])
    res = devtrack.resolve_creator_helius(stub, FAKE_MINT)
    check("resolved via helius_create with evidence signature",
          res == {"status": "resolved", "wallet": FAKE_CREATOR,
                  "method": "helius_create", "tx": FAKE_SIG_A})

    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
