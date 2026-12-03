"""Storage proofs: rebuilding a prefix's subtrie and matching it to the state root, offline."""

import os
import unittest

from helpers import HEIGHT, NEOVERSE, FakeNode, acct, replay, ser_int

from n3snapshot import mpt
from n3snapshot.cli import main
from n3snapshot.codec import b64d, b64e
from n3snapshot.snapshot import Storage, take

ROOT = "0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e"  # mainnet block 14,831,000
NEOVERSE_ID = 14


class MainnetProof(unittest.TestCase):
    """Neoverse's balance map at block 14,831,000 as recorded from mainnet, and tampered copies of it."""

    @classmethod
    def setUpClass(cls):
        rpc = replay("neoverse-14831000.json")
        cls.items = Storage(rpc, ROOT, NEOVERSE).find(b"\x01")
        cls.proof = b64d(rpc.call("getproof", [ROOT, NEOVERSE, b64e(cls.items[0][0])]))

    def check(self, items, proof=None, prefix=b"\x01", cid=NEOVERSE_ID, root=ROOT):
        mpt.check_prefix(root, cid, prefix, items, self.proof if proof is None else proof)

    def test_recorded_storage_matches_the_root(self):
        self.assertEqual(len(self.items), 1743)
        self.check(self.items)

    def test_missing_entry_is_caught(self):
        with self.assertRaises(mpt.ProofError):
            self.check(self.items[:500] + self.items[501:])

    def test_altered_value_is_caught(self):
        k, v = self.items[700]
        with self.assertRaises(mpt.ProofError):
            self.check(self.items[:700] + [(k, ser_int(1)[2:] if v != b"\x01" else b"\x02")] + self.items[701:])

    def test_added_entry_is_caught(self):
        with self.assertRaises(mpt.ProofError):
            self.check(self.items + [(b"\x01" + acct(1), b"\x01")])

    def test_wrong_root_contract_or_prefix_is_caught(self):
        with self.assertRaisesRegex(mpt.ProofError, "does not start at this state root"):
            self.check(self.items, root="0x" + "11" * 32)
        with self.assertRaisesRegex(mpt.ProofError, "outside the prefix"):
            self.check(self.items, cid=15)
        with self.assertRaisesRegex(mpt.ProofError, "outside the prefix"):
            self.check(self.items, prefix=b"\x02")
        with self.assertRaisesRegex(mpt.ProofError, "not under prefix"):
            self.check(self.items + [(b"\x02" + acct(1), b"\x01")])

    def test_broken_proof_is_caught(self):
        with self.assertRaises(mpt.ProofError):
            self.check(self.items, proof=self.proof[:-40])


class Builder(unittest.TestCase):
    """Trie shapes that do not occur in the balance map: keys that prefix other keys, empty values, one item."""

    def roundtrip(self, storage: dict[bytes, bytes], prefix: bytes):
        node = FakeNode(storage, {}, 0)
        root = node._trie()[0]
        items = sorted((k, v) for k, v in storage.items() if k.startswith(prefix))
        proof = b64d(node._proof(node.TOKEN_ID, (items or sorted(storage.items()))[0][0]))
        mpt.check_prefix(root, node.TOKEN_ID, prefix, items, proof)
        if len(items) > 1:
            with self.assertRaises(mpt.ProofError):
                mpt.check_prefix(root, node.TOKEN_ID, prefix, items[1:], proof)

    def test_shapes(self):
        cases = {
            "key is a prefix of others (value slot)": {b"\x01": b"a", b"\x01\x02": b"b", b"\x01\x02\x03": b"c", b"\x02": b"d"},
            "empty values": {b"\x01" + acct(i): b"" for i in range(5)} | {b"\x02": b"x"},
            "single item": {b"\x01abc": b"1", b"\x02": b"2"},
            "extension spans the prefix": {b"\x05\xaa\xbb" + bytes([i]): b"v" for i in range(3)} | {b"\x06": b"z"},
            "long value": {b"\x01": b"v" * 65535, b"\x01\x01": b"w" * 300},
        }
        for name, storage in cases.items():
            for prefix in (b"\x01", b"\x05", b"\x05\xaa"):
                with self.subTest(name, prefix=prefix.hex()):
                    if any(k.startswith(prefix) for k in storage):
                        self.roundtrip(storage, prefix)

    def test_no_items_has_no_subtrie(self):
        node = FakeNode({b"\x01a": b"1", b"\x03b": b"2"}, {}, 0)
        root_hex, nodes = node._trie()
        root = bytes.fromhex(root_hex[2:])[::-1]
        path = mpt.nibbles(node.TOKEN_ID.to_bytes(4, "little") + b"\x02")
        self.assertIsNone(mpt.subtrie_ref(root, path, nodes)[1])


class LyingNode(unittest.TestCase):
    """A node that hides a holder and lowers totalSupply to match: only the storage proof notices."""

    def setUp(self):
        self.storage = {b"\x01" + acct(i): ser_int(10 + i)[2:] for i in range(300)}
        self.balances = {acct(i): 10 + i for i in range(300)}
        self.node = FakeNode(self.storage, self.balances, sum(self.balances.values()) - 57, contracts=[acct(999)])
        self.node.hide = {b"\x01" + acct(47)}  # balance 57

    def test_proof_fails_where_supply_and_spot_checks_pass(self):
        snap = take(self.node, self.node.TOKEN, height=900, spot_checks=20)
        by = {c.name: c for c in snap.checks}
        self.assertTrue(by["supply"].ok)
        self.assertTrue(by["balanceOf"].ok)
        self.assertIs(by["storage proof"].ok, False)
        self.assertIn("incomplete or altered", by["storage proof"].detail)
        self.assertFalse(snap.ok())

    def test_cli_exits_1(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock

        with mock.patch("n3snapshot.cli._rpc", return_value=self.node), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            code = main(["holders", self.node.TOKEN, "--height", "900", "-q", "--no-contracts"])
        self.assertEqual(code, 1)
        self.assertIn("[FAIL] storage proof", out.getvalue())


if __name__ == "__main__":
    unittest.main()
