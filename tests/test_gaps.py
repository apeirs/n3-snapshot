"""A node answer with data missing must end in an error, a failed check or a visible line, not in a clean result.

All on the in-memory node (helpers.FakeNode), which builds real state roots and proofs.
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from helpers import FakeNode, acct, ser_int

from n3snapshot import cli
from n3snapshot.codec import int_to_le
from n3snapshot.rpc import RpcError
from n3snapshot.snapshot import CONTRACT_MANAGEMENT, NEO_TOKEN, SnapshotError, take
from n3snapshot.votes import tally

K1, K2, K3 = b"\x02" + bytes(32), b"\x03" + bytes([1]) * 32, b"\x03" + bytes([2]) * 32
SUPPLY_KEY = b"\x00"


def token_node(historic=True):
    balances = {acct(i): 10 + i for i in range(1, 8)}
    storage = {b"\x01" + a: int_to_le(b) for a, b in balances.items()}
    storage[SUPPLY_KEY] = int_to_le(sum(balances.values()))
    node = FakeNode(storage, balances, sum(balances.values()), contracts=[acct(3)])
    node.historic = historic
    return node


def neo_node(historic=True):
    def text(b):
        return b"\x28" + bytes([len(b)]) + b
    accounts = [(acct(1), 60_000_000, K1), (acct(2), 25_000_000, K2), (acct(3), 10_000_000, K1), (acct(4), 5_000_000, None)]
    storage = {b"\x14" + a: b"\x41\x04" + ser_int(b) + ser_int(1) + (text(k) if k else b"\x00") + ser_int(0)
               for a, b, k in accounts}
    votes = [(K1, 70_000_000), (K2, 25_000_000), (K3, 0)]
    for k, v in votes:
        storage[b"\x21" + k] = b"\x41\x02\x20\x01" + ser_int(v)
    storage[b"\x0e"] = b"\x40\x01\x41\x02" + text(K1) + ser_int(70_000_000)
    node = FakeNode(storage, {a: b for a, b, _k in accounts}, 100_000_000, token=NEO_TOKEN, name="NeoToken")
    node.historic, node.candidates, node.committee = historic, votes, [K1]
    return node


def tamper(node, change):
    """change(method, params, answer) -> the answer the tool gets."""
    real = node._one
    node._one = lambda m, p: change(m, p, real(m, p))
    return node


def fails(function):
    return lambda m, p, r: {"state": "FAULT", "exception": "gone", "stack": []} if function in p and not isinstance(r, RpcError) else r


def votes(node):
    r = tally(node, take(node, NEO_TOKEN, height=900, mark_contracts=False))
    return r, {c["name"]: c for c in r["checks"]}


class Holders(unittest.TestCase):
    def test_untouched(self):
        for historic in (True, False):
            snap = take(token_node(historic), "0x" + "ab" * 20, height=900)
            self.assertTrue(snap.ok(), snap.checks)
            self.assertEqual([h.le for h in snap.holders if h.is_contract], [acct(3)])

    def test_empty_contract_registry(self):
        # was: "0 contract registry entries rebuilt ... complete and unaltered", no holder marked as a contract
        node = tamper(token_node(), lambda m, p, r: {"results": [], "truncated": False}
                      if m == "findstates" and p[1] == CONTRACT_MANAGEMENT else r)
        with self.assertRaisesRegex(SnapshotError, "no entry of ContractManagement's id-to-hash map"):
            take(node, node.TOKEN, height=900)

    def test_decimals_without_an_answer(self):
        # was: decimals 0, every amount 10^8 too large
        for historic in (True, False):
            node = tamper(token_node(historic), fails("decimals"))
            with self.assertRaisesRegex(SnapshotError, r"decimals\(\) of FakeToken did not answer"):
                take(node, node.TOKEN, height=900)

    def test_neocli_supply_key_and_balances_both_missing(self):
        # was: "0 holders", supply 0 = 0, "1 total supply entry rebuilt ... complete and unaltered"
        node = token_node(historic=False)
        root = node._one("getstateroot", [900])["roothash"]
        real_root = node._one

        def one(m, p):  # block 900 has its own root: only there the storage is missing
            if m == "getstateroot" and p[0] == 900:
                return {**real_root(m, p), "roothash": "0x" + "99" * 32}
            if m == "findstates" and p[0] != root and p[1] == node.TOKEN:
                return {"results": [], "truncated": False}
            return real_root(m, p)
        node._one = one
        with self.assertRaisesRegex(SnapshotError, "nothing under the total supply key 0x00"):
            take(node, node.TOKEN, height=900, mark_contracts=False)

    def test_null_proof(self):
        node = tamper(token_node(), lambda m, p, r: None if m == "getproof" else r)
        snap = take(node, node.TOKEN, height=900, mark_contracts=False)  # was a TypeError
        self.assertFalse(snap.ok())


class Votes(unittest.TestCase):
    def test_untouched(self):
        for historic in (True, False):
            r, checks = votes(neo_node(historic))
            self.assertTrue(r["ok"], r["checks"])
            self.assertIn("for all 3 candidate(s)", checks["candidate votes"]["detail"])
            self.assertNotIn("other votes", checks)

    def test_voted_candidate_left_out(self):
        node = neo_node()
        node.candidates = [c for c in node.candidates if c[0] != K2]
        _r, checks = votes(node)
        self.assertIn(f"1 candidate(s) with votes are not in getCandidates() (unregistered, blocked, or left out by the "
                      f"node), so their sums are not checked, e.g. {K2.hex()}: 25,000,000", checks["other votes"]["detail"])

    def test_neocli_voted_candidate_stored_as_unregistered(self):
        node = neo_node(historic=False)
        node.storage[b"\x21" + K2] = b"\x41\x02\x20\x00" + ser_int(25_000_000)
        r, checks = votes(node)
        self.assertTrue(r["ok"], r["checks"])
        self.assertIn("1 candidate(s) with votes are not registered at this block (NeoToken's stored candidates, proven)",
                      checks["other votes"]["detail"])

    def test_no_candidates(self):
        node = neo_node()
        node.candidates = []
        r, checks = votes(node)
        self.assertFalse(r["ok"])  # was ok, without any candidate check
        self.assertIn("returned none, vote sums not checked", checks["candidates"]["detail"])
        r, checks = votes(tamper(neo_node(), fails("getCandidates")))
        self.assertFalse(r["ok"])
        self.assertIn("vote sums not checked", checks["candidates"]["detail"])

    def test_no_council(self):
        node = neo_node()
        node.committee = []
        for n in (node, tamper(neo_node(), fails("getCommittee"))):
            r, checks = votes(n)
            self.assertFalse(r["ok"])  # was ok, and council members shown as merely registered
            self.assertIn("no council members", checks["council"]["detail"])

    def test_neocli_candidates_and_council_are_proven(self):
        for key in (b"\x21" + K1, b"\x21" + K2, b"\x21" + K3):
            node = neo_node(historic=False)
            node.hide = {key}
            with self.assertRaisesRegex(SnapshotError, "stored candidates could not be proven"):
                votes(node)
        for gone, name in (({b"\x21" + k for k in (K1, K2, K3)}, "candidates"), ({b"\x0e"}, "council")):
            node = neo_node(historic=False)
            node.hide = gone
            r, checks = votes(node)
            self.assertFalse(r["ok"])
            self.assertIs(checks[name]["ok"], False)

    def test_rpc_error_is_reported(self):
        node = tamper(neo_node(), lambda m, p, r: RpcError("timeout") if "getCandidates" in p else r)
        self.assertFalse(votes(node)[0]["ok"])


class Diff(unittest.TestCase):
    def test_incomplete_input(self):
        # was: the missing holder listed as "gone (balance now 0)", exit 0
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        rows = [{"address": f"N{i}", "balance": "5"} for i in range(3)]
        paths = {}
        for name, holders, ok in (("a", rows, True), ("b", rows[:2], False)):
            paths[name] = os.path.join(d, name + ".json")
            with open(paths[name], "w", encoding="utf-8") as fh:
                json.dump({"height": 1, "token": {"decimals": 0}, "holders": holders, "complete": ok,
                           "checks": [{"name": "supply", "ok": ok, "detail": ""}]}, fh)
        for argv, want in ((["a", "b"], 1), (["b", "a"], 1), (["a", "a"], 0)):
            for extra in ([], ["--json"]):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = cli.main(["diff", *(paths[x] for x in argv), *extra])
                self.assertEqual(code, want)
                self.assertEqual("NOT COMPLETE: " + paths["b"] in err.getvalue(), bool(want))
                if extra:
                    self.assertIs(json.loads(out.getvalue())["complete"], not want)


if __name__ == "__main__":
    unittest.main()
