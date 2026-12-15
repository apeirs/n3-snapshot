"""Proof files (holders --proof / verify): a recorded mainnet file verifies offline, every tampered copy fails."""

import base64
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

from helpers import FIX

from n3snapshot import bundle
from n3snapshot.cli import main

FTB = os.path.join(FIX, "ftb-proof-15653804.json")  # FreeTheBird, mainnet block 15,653,804


def _load():
    with open(FTB, encoding="utf-8") as fh:
        return json.load(fh)


class ProofFile(unittest.TestCase):
    def setUp(self):
        self.data = _load()

    def failed(self, data):
        return [c.name for c in bundle.check(data) if c.ok is False]

    def test_recorded_file_verifies(self):
        checks = {c.name: c for c in bundle.check(self.data)}
        for name in ("state root", "contract", "storage proof", "holders"):
            self.assertIs(checks[name].ok, True, checks[name].detail)
        self.assertIn("45 holder(s)", checks["holders"].detail)
        self.assertIsNone(checks["supply"].ok)  # VM answer, reported but not claimed as proven

    def test_cli_verify_offline(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["verify", FTB]), 0)
        self.assertIn("VERIFIED", out.getvalue())
        self.assertIn("4ed1d2259d7e4dcf862cb5b6aca68fe864aecc4fe06012f49626bbf7483444c3", out.getvalue())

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

    def test_alloc_reads_a_proof_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "a.csv")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["alloc", FTB, "--total", "1000", "--decimals", "0", "-o", out]), 0)
            with open(out, encoding="utf-8") as fh:
                self.assertEqual(sum(int(r.split(",")[1]) for r in fh.read().splitlines()[1:]), 1000)

    def test_proof_refuses_filters(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["holders", "GAS", "--min", "1", "--proof", "x.json"]), 2)


if __name__ == "__main__":
    unittest.main()
