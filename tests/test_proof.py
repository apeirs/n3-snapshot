"""Proof files (holders --proof / verify): a recorded mainnet file verifies offline, every tampered copy fails."""

import base64
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import hashlib

from helpers import FIX, acct, b64, ser_int, ser_struct
from test_rootsig import _pub, _sign

from n3snapshot import bundle, mpt
from n3snapshot.cli import main
from n3snapshot.codec import int_to_le, le_to_address, le_to_hash
from n3snapshot.rootsig import bft_script, decompress, sign_data

FTB = os.path.join(FIX, "ftb-proof-15653804.json")  # FreeTheBird, mainnet block 15,653,804


def _load():
    with open(FTB, encoding="utf-8") as fh:
        return json.load(fh)


GAS = "0xd2a4cff31913016155e38e474a2c06d08be276cf"
FAKE = "0x" + "ab" * 20
PRIV = 0xC0FFEE


def _ser(v) -> bytes:
    """StackItem serialization for the few types the forged contract state needs."""
    if isinstance(v, bool):
        return b"\x20" + bytes([v])
    if isinstance(v, int):
        return ser_int(v)
    if isinstance(v, bytes):
        return b"\x28" + bytes([len(v)]) + v if len(v) < 0xFD else b"\x28\xfd" + len(v).to_bytes(2, "little") + v
    return b"\x41" + bytes([len(v)]) + b"".join(_ser(x) for x in v)


def forge(token=GAS, balances=None, other_map=None, magic=860833102, height=100, listed=b"\x01", privs=(PRIV,),
          signers=None, supply_key=None, plain_supply=True):
    """A whole proof file over its own storage trie, signed by its own keys (`privs`, BFT multisig unless
    `signers` picks an m-of-n script), designated in its own RoleManagement entry at block 1: internally
    consistent, but anchored to nothing real. `supply_key` 0x03 stores the second map's total there and names it."""
    balances = balances or {acct(i): 1000 * i for i in range(1, 6)}
    total = sum(balances.values())
    pubs = sorted((_pub(k) for k in privs), key=decompress)
    store = {-8: {b"\x04" + (1).to_bytes(4, "big"): b"\x40" + bytes([len(pubs)]) + b"".join(b"\x28\x21" + k for k in pubs)}}
    if token == GAS:
        cid, prefix, decoder = -6, b"\x14", "struct:0"
        store[cid] = {prefix + a: ser_struct(b) for a, b in balances.items()}
        store[cid][b"\x0b"] = int_to_le(total)
        meta = ("GasToken", "GAS", 8)
    else:
        cid, prefix, decoder = 7, b"\x01", "int"
        store[cid] = {prefix + a: int_to_le(b) for a, b in balances.items()}
        store[cid].update({b"\x02" + a: int_to_le(b) for a, b in (other_map or {}).items()})
        store[cid][b"\x00"] = int_to_le(total)
        if supply_key == b"\x03":
            store[cid][b"\x03"] = int_to_le(sum(other_map.values()))
        # symbol: PUSHDATA1 "FAK" RET; decimals: PUSH8 RET; totalSupply: Storage.Get(GetContext, 0x00) CONVERT RET
        script = b"\x0c\x03FAK\x40" + b"\x18\x40" + (b"\x0c\x01\x00\x41\x9b\xf6\x67\xce\x41\x92\x5d\xe8\x31\xdb\x21\x40"
                                                    if plain_supply else b"\x10\x40")
        nef = b"NEF3" + bytes(64) + b"\x00\x00\x00\x00\x00" + bytes([len(script)]) + script + bytes(4)
        methods = [[b"symbol", [], 19, 0, True], [b"decimals", [], 17, 6, True], [b"totalSupply", [], 33, 8, True]]
        manifest = [b"Fake", [], [], [b"NEP-17"], [methods, []], [], [], b"null"]
        le = bytes.fromhex(token[2:])[::-1]
        store[-1] = {b"\x0c" + cid.to_bytes(4, "big"): le, b"\x08" + le: _ser([cid, 0, le, nef, manifest])}
        meta = ("Fake", "FAK", 8)
    nodes: dict = {}
    root = mpt.subtrie_hash([(mpt.nibbles(c.to_bytes(4, "little", signed=True) + k), v)
                             for c, kv in store.items() for k, v in kv.items()], nodes)
    root_hex = "0x" + root[::-1].hex()

    def proof(c, key):
        full = c.to_bytes(4, "little", signed=True) + key
        path, ref, d, out = mpt.nibbles(full), root, 0, []
        while True:
            node = nodes[ref]
            out.append(node)
            kind, body = mpt._decode(node)
            if kind == mpt.BRANCH:
                ref, d = (body[path[d]], d + 1) if d < len(path) else (body[16], d)
            elif kind == mpt.EXTENSION:
                ref, d = body[1], d + len(body[0])
            else:
                return b64(mpt._var(full) + bytes([len(out)]) + b"".join(mpt._var(n) for n in out))

    def pairs(c, pre):
        return [[b64(k), b64(v)] for k, v in sorted(store[c].items()) if k.startswith(pre)]

    by_pub = {_pub(k): k for k in privs}
    signers = signers or len(pubs) - (len(pubs) - 1) // 3
    msg = sign_data(magic, 0, height, root_hex)
    sigs = b"".join(b"\x0c\x40" + _sign(by_pub[k], msg, 4242 + i) for i, k in enumerate(pubs[:signers]))
    script = bft_script(pubs)
    verification = bytes([0x10 + signers]) + script[1:]
    if listed == b"\x02":  # the forger lists the contract's other 20-byte map as the balances
        prefix, balances = listed, other_map
        total = sum(balances.values())
    rows = sorted(((le_to_hash(a), b) for a, b in balances.items() if b), key=lambda r: -r[1])
    supply_key = supply_key or (b"\x0b" if token == GAS else b"\x00")
    data = {
        "network": "mainnet", "height": height, "block_hash": "0x" + "33" * 32, "block_time": "2026-12-12 09:23:45Z",
        "state_root": root_hex,
        "token": {"hash": token, "name": meta[0], "symbol": meta[1], "standard": "NEP-17", "decimals": meta[2],
                  "total_supply": str(total)},
        "holders_count": len(rows), "sum": str(total), "digest": bundle._digest(rows),
        "holders": [{"address": le_to_address(bytes.fromhex(h[2:])[::-1]), "hash": h, "balance": str(b)} for h, b in rows],
        "proof": {
            "format": bundle.FORMAT, "magic": magic,
            "state_root": {"version": 0, "index": height, "roothash": root_hex, "witnesses": [{
                "invocation": b64(sigs), "verification": b64(verification)}]},
            "designations": {"entries": pairs(-8, b"\x04"), "proof": proof(-8, b"\x04" + (1).to_bytes(4, "big"))},
            "contract_id": cid,
            "balances": {"prefix": prefix.hex(), "decoder": decoder, "entries": pairs(cid, prefix),
                         "proof": proof(cid, prefix + next(iter(balances)))},
            "supply": {"key": b64(supply_key), "entries": pairs(cid, supply_key), "proof": proof(cid, supply_key)},
        },
    }
    if token != GAS:
        rk, ck = b"\x0c" + cid.to_bytes(4, "big"), b"\x08" + bytes.fromhex(token[2:])[::-1]
        data["proof"]["registry"] = {"key": b64(rk), "proof": proof(-1, rk)}
        data["proof"]["contract_state"] = {"key": b64(ck), "value": b64(store[-1][ck]), "proof": proof(-1, ck)}
    return data


def relist(data, decode):
    """Rewrite the holder list, count, sum, digest and total_supply from the entries under `decode`, as a forger would."""
    b = data["proof"]["balances"]
    pre = bytes.fromhex(b["prefix"])
    rows = []
    for k, v in ((base64.b64decode(k), base64.b64decode(v)) for k, v in b["entries"]):
        if len(k) == len(pre) + 20 and decode(v):
            rows.append((le_to_hash(k[len(pre):]), decode(v)))
    data["holders"] = [{"address": le_to_address(bytes.fromhex(h[2:])[::-1]), "hash": h, "balance": str(x)} for h, x in rows]
    data["holders_count"], data["digest"] = len(rows), bundle._digest(rows)
    data["sum"] = data["token"]["total_supply"] = str(sum(x for _h, x in rows))
    return data


def _verify_cli(data, *extra):
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "t.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["verify", p, *extra])
    return code, out.getvalue()


class ProofFile(unittest.TestCase):
    def setUp(self):
        self.data = _load()

    def failed(self, data):
        return [c.name for c in bundle.check(data) if c.ok is False]

    def test_recorded_file_verifies(self):
        checks = {c.name: c for c in bundle.check(self.data)}
        for name in ("anchor", "state root", "contract", "token", "storage proof", "holders", "supply"):
            self.assertIs(checks[name].ok, True, checks[name].detail)
        self.assertIn("45 holder(s)", checks["holders"].detail)
        self.assertIn("key 0x10", checks["supply"].detail)  # FTB's stored total supply, Merkle-proven
        self.assertIsNone(checks["block"].ok)  # the state root does not commit to the block hash: shown unproven

    def test_cli_verify_offline(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["verify", FTB]), 0)
        self.assertIn("VERIFIED", out.getvalue())
        self.assertIn("4ed1d2259d7e4dcf862cb5b6aca68fe864aecc4fe06012f49626bbf7483444c3", out.getvalue())
        self.assertIn("0x145e7c8f893ad38e84c956aa324757122a940ae08599727a03305b4fc9c8f7a0  (unproven)", out.getvalue())

    def test_listed_balance_changed(self):
        self.data["holders"][3]["balance"] = str(int(self.data["holders"][3]["balance"]) + 1)
        self.assertEqual(self.failed(self.data), ["holders"])

    def test_address_swapped(self):  # alloc pays the address column, so it must match the proven hash
        self.data["holders"][0]["address"] = self.data["holders"][1]["address"]
        self.assertEqual(self.failed(self.data), ["holders"])

    def test_wrong_digest(self):
        self.data["digest"] = "00" * 32
        self.assertEqual(self.failed(self.data), ["holders"])

    def test_holder_dropped_from_list_and_storage(self):
        h = self.data["holders"].pop(2)
        le = bytes.fromhex(h["hash"][2:])[::-1]
        b = self.data["proof"]["balances"]
        b["entries"] = [e for e in b["entries"] if base64.b64decode(e[0])[1:] != le]
        self.assertEqual(self.failed(self.data), ["storage proof"])

    def test_storage_value_altered(self):
        self.data["proof"]["balances"]["entries"][0][1] = base64.b64encode(b"\x07").decode()
        self.assertEqual(self.failed(self.data), ["storage proof"])

    def test_storage_of_another_contract(self):
        self.data["token"]["hash"] = "0x" + "11" * 20
        self.assertEqual(self.failed(self.data), ["contract"])
        d = _load()
        d["proof"]["contract_id"] = 15
        self.assertEqual(self.failed(d), ["contract"])

    def test_root_signature(self):
        d = copy.deepcopy(self.data)
        d["proof"]["state_root"]["roothash"] = d["state_root"] = "0x" + "22" * 32
        self.assertEqual(self.failed(d), ["state root"])
        d = copy.deepcopy(self.data)
        d["proof"]["magic"] = 894710606  # testnet
        self.assertEqual(self.failed(d), ["state root"])
        d = copy.deepcopy(self.data)
        d["height"] += 1
        self.assertEqual(self.failed(d), ["state root"])

    def test_designations_tampered(self):
        self.data["proof"]["designations"]["entries"] = self.data["proof"]["designations"]["entries"][:1]
        self.assertEqual(self.failed(self.data), ["state root"])

    def test_not_a_proof_file_and_tampered_cli_exit(self):
        d = copy.deepcopy(self.data)
        del d["proof"]
        with self.assertRaises(ValueError):
            bundle.check(d)
        self.data["holders"][0]["balance"] = "1"
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "t.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["verify", p]), 1)
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(d, fh)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["verify", p]), 2)

    # -- recheck 12-15 repros ---------------------------------------------------------------------------
    def test_decoder_swap_native_is_refused(self):  # repro 1: GAS struct:0 -> int, list rebuilt to match
        d = forge()
        self.assertEqual(self.failed_v(d), [])
        d["proof"]["balances"]["decoder"] = "int"
        relist(d, lambda v: int.from_bytes(v, "little", signed=True))
        self.assertEqual(self.failed_v(d), ["layout"])
        self.assertEqual(_verify_cli(d, "--validators", _pub(PRIV).hex())[0], 1)

    def test_layout_swap_contract_is_bound_by_supply(self):  # repro 1 for a contract with a second 20-byte map
        other = {acct(i): 7 * i for i in range(1, 9)}
        self.assertEqual(self.failed_v(forge(FAKE, other_map=other)), [])
        d = forge(FAKE, other_map=other, listed=b"\x02")  # storage proof holds, list/count/sum/digest match it
        self.assertEqual(self.failed_v(d), ["supply"])
        e = forge(FAKE)
        e["proof"]["balances"]["decoder"] = "struct:0"
        self.assertEqual(self.failed_v(e), ["layout"])

    def failed_v(self, data):
        return [c.name for c in bundle.check(data, validators=[_pub(PRIV).hex()]) if c.ok is False]

    def test_forged_file_is_not_anchored(self):  # repro 2: own trie, own key, own designation
        d = forge()
        self.assertEqual(self.failed(d), ["anchor"])
        code, out = _verify_cli(d)
        self.assertEqual(code, 1)
        self.assertIn("NOT ANCHORED", out)
        self.assertNotIn("VERIFIED: this", out)
        self.assertEqual(_verify_cli(d, "--validators", _pub(PRIV).hex())[0], 0)  # anchored by the caller's keys
        self.assertEqual(self.failed(forge(FAKE)), ["anchor"])
        d = forge(magic=894710606)  # testnet magic, keys not testnet's either
        d["network"] = "testnet"
        self.assertEqual(self.failed(d), ["anchor"])

    def test_display_fields_are_checked(self):  # repro 3
        for field, value, failed in (("holders_count", 99999, "holders"), ("sum", "1", "holders"),
                                     ("network", "testnet", "state root")):
            d = _load()
            d[field] = value
            self.assertEqual(self.failed(d), [failed], field)
        for field, value in (("name", "Other"), ("symbol", "XXX"), ("decimals", 2), ("standard", "NEP-11")):
            d = _load()
            d["token"][field] = value
            self.assertEqual(self.failed(d), ["token"], field)
        d = _load()
        d["token"]["total_supply"] = "1"
        self.assertEqual(self.failed(d), ["supply"])
        d = forge()
        d["token"]["decimals"] = 0  # natives: pinned name/symbol/decimals
        self.assertEqual(self.failed_v(d), ["token"])
        d = _load()
        d["block_hash"], d["block_time"] = "0x" + "44" * 32, "2020-01-01 00:00:00Z"
        code, out = _verify_cli(d)
        self.assertEqual(code, 0)
        self.assertIn("0x" + "44" * 32 + "  (unproven)", out)

        class Node:  # --rpc: the block hash and time are compared with the node's header
            def call(self, method, params):
                return {"getblockheader": {"hash": _load()["block_hash"], "time": 1797067425000},
                        "getstateroot": {"roothash": _load()["state_root"]}}[method]
        self.assertEqual([c.name for c in bundle.check(d, Node()) if c.ok is False], ["block"])
        self.assertEqual([c.name for c in bundle.check(_load(), Node()) if c.ok is False], [])

    def test_duplicate_key_and_missing_section_fail_cleanly(self):  # repros 4 and 5: FAIL, not a crash / exit 2
        b = self.data["proof"]["balances"]
        b["entries"].append([b["entries"][0][0], base64.b64encode(b"\x05").decode()])
        self.assertEqual(self.failed(self.data), ["storage proof"])
        d = _load()
        del d["proof"]["registry"]
        self.assertEqual(self.failed(d), ["file"])
        self.assertEqual(_verify_cli(d)[0], 1)

    def test_alloc_reads_a_proof_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.csv")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["alloc", FTB, "--total", "1000", "--decimals", "0", "-o", out]), 0)
            with open(out, encoding="utf-8") as fh:
                self.assertEqual(sum(int(r.split(",")[1]) for r in fh.read().splitlines()[1:]), 1000)

    # -- final check 12-15 repros: each one exits 1 ----------------------------------------------------------
    def test_one_of_four_witness_is_refused(self):  # A: 1-of-4 / 2-of-4 script over the 4 real keys, real signature(s)
        w = self.data["proof"]["state_root"]["witnesses"][0]
        script, sigs = base64.b64decode(w["verification"]), base64.b64decode(w["invocation"])
        for m in (1, 2):
            d = _load()
            d["proof"]["state_root"]["witnesses"][0] = {"invocation": b64(sigs[: 66 * m]),
                                                        "verification": b64(bytes([0x10 + m]) + script[1:])}
            checks = bundle.check(d)
            self.assertEqual([c.name for c in checks if c.ok is False], ["state root"], m)
            self.assertIn(f"{m}-of-4 script, not the validators' BFT multisig (3 of 4", checks[-1].detail)
            self.assertEqual(_verify_cli(d)[0], 1)
        d = _load()  # the same 3 signatures with the keys reordered: still not Neo's script
        keys = [script[i : i + 35] for i in range(1, 141, 35)]
        d["proof"]["state_root"]["witnesses"][0]["verification"] = b64(script[:1] + b"".join(keys[::-1]) + script[141:])
        self.assertEqual(self.failed(d), ["state root"])

    def test_retired_validator_set_at_a_later_height(self):  # D1/D2: own keys standing in for the built-in sets
        old, new = (0x1111, 0x2222, 0x3333, 0x4444), (0x2222, 0x3333, 0x4444, 0x5555)
        sets = {860833102: {1: sorted(_pub(k).hex() for k in old), 50: sorted(_pub(k).hex() for k in new)}}
        with mock.patch.object(bundle, "STATE_VALIDATORS", sets):
            d = forge(privs=old, height=100)  # old set signs 3-of-4 at 100; its own trie holds only its designation
            checks = {c.name: c for c in bundle.check(d)}
            self.assertIs(checks["anchor"].ok, False)
            self.assertIn("designated at block 1, which is not the set in force at block 100", checks["anchor"].detail)
            self.assertEqual(_verify_cli(d)[0], 1)
            self.assertEqual(self.failed(forge(privs=old, height=40)), [])  # in force at 40
            e = forge(privs=old, height=100, signers=1)  # D2: one retired key, 1-of-4 script
            self.assertEqual(self.failed(e), ["state root"])
            self.assertEqual(_verify_cli(e)[0], 1)
        with mock.patch.object(bundle, "STATE_VALIDATORS", {860833102: {50: sets[860833102][50]}}):
            self.assertEqual(self.failed(forge(privs=new, height=100)), [])  # D4 control: the current set, 3-of-4
            checks = {c.name: c for c in bundle.check(forge(privs=new, height=bundle.DESIGNATIONS_READ_TO[860833102] + 1))}
            self.assertIs(checks["anchor"].ok, True)
            self.assertIn("--rpc re-checks against the live ones", checks["anchor"].detail)

    def test_built_in_sets(self):  # the real table: 1,306 set replaced at 7,438,314 (getDesignatedByRole boundaries)
        mainnet = bundle.STATE_VALIDATORS[860833102]
        self.assertEqual(sorted(mainnet), [1306, 7438314])
        self.assertIn("023ccd59ec0fda27844984876ef2d440eca88e45c7401110210f7760cdcc73b5f7", mainnet[1306])
        self.assertNotIn("023ccd59ec0fda27844984876ef2d440eca88e45c7401110210f7760cdcc73b5f7", mainnet[7438314])

    def test_second_map_supply_is_refused(self):  # L: list the 0x02 map, name its stored total 0x03 as supply
        other = {acct(i): 7 * i for i in range(1, 9)}
        d = forge(FAKE, other_map=other, listed=b"\x02", supply_key=b"\x03")
        checks = {c.name: c for c in bundle.check(d, validators=[_pub(PRIV).hex()])}
        self.assertIs(checks["supply"].ok, True)  # the sum does match the integer at 0x03 ...
        self.assertIs(checks["supply key"].ok, False)  # ... but totalSupply() reads 0x00 (proven NEF)
        self.assertEqual(self.failed_v(d), ["supply key"])
        self.assertEqual(_verify_cli(d, "--validators", _pub(PRIV).hex())[0], 1)
        # totalSupply() not a plain storage read: shown as unproven, never as the balance map
        d = forge(FAKE, other_map=other, listed=b"\x02", supply_key=b"\x03", plain_supply=False)
        code, out = _verify_cli(d, "--validators", _pub(PRIV).hex())
        self.assertEqual(code, 0)
        self.assertIn("[info] supply key: unproven", out)
        self.assertIn("VERIFIED, layout unproven", out)
        self.assertNotIn("VERIFIED: this", out)
        self.assertIn("VERIFIED: this", _verify_cli(forge(FAKE), "--validators", _pub(PRIV).hex())[1])

    def test_flagged_contract_column_is_not_trusted(self):  # K2: largest holder flagged as a contract
        self.data["holders"][0]["contract"] = "Flamingo"
        self.assertEqual(self.failed(self.data), [])  # verify does not check the column ...
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "t.json")
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh)
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = main(["alloc", p, "--total", "1000", "--decimals", "0", "--exclude-contracts"])
            self.assertEqual(code, 1)  # ... so alloc refuses to filter by it
            self.assertIn("--exclude FILE", err.getvalue())

    def test_proof_refuses_filters(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["holders", "GAS", "--min", "1", "--proof", "x.json"]), 2)


if __name__ == "__main__":
    unittest.main()
