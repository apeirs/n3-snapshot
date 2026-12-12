"""What the tool guarantees per storage layout, and what it refuses (council review, 0.3.0).

A list is only reported complete when the storage proof holds and the balances add up to the total supply at
the block. Layouts the detector does not recognise are refused with an error; nothing is printed or written.
"""

import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

from helpers import FakeNode, acct
from test_cli import run
from test_snapshot import int_token

from n3snapshot.codec import int_to_le
from n3snapshot.snapshot import SnapshotError, take


def hashed_token(n: int) -> FakeNode:
    """Balances under sha256(account): a valid NEP-17 whose storage has no PREFIX + account map."""
    storage = {b"b" + hashlib.sha256(acct(i)).digest(): int_to_le(i * 10) for i in range(1, n + 1)}
    storage[b"s"] = int_to_le(sum(i * 10 for i in range(1, n + 1)))
    return FakeNode(storage, {acct(i): i * 10 for i in range(1, n + 1)}, sum(i * 10 for i in range(1, n + 1)))


def split_token() -> FakeNode:
    """Balances in two maps (e.g. a migrated token that kept legacy balances): one map alone is incomplete."""
    node = int_token(30)
    for i in range(31, 36):  # legacy holders under another prefix, counted by balanceOf and totalSupply
        node.storage[b"\x07" + acct(i)] = int_to_le(5)
        node.balances[acct(i)] = 5
        node.supply += 5
    node.storage = dict(sorted(node.storage.items()))
    return node


def cli(node: FakeNode, *argv: str):
    with mock.patch("n3snapshot.cli._rpc", return_value=node):
        return run(*argv)


class Layouts(unittest.TestCase):
    def test_empty_prefix_account_keys(self):
        """neo3-boa and NeoGo template tokens store balance under the bare 20-byte account (e.g. GM, FTB)."""
        node = int_token(40, prefix=b"")
        snap = take(node, node.TOKEN, height=900)
        self.assertEqual((snap.layout.prefix, snap.layout.decoder), (b"", "int"))
        self.assertEqual(len(snap.holders), 40)
        self.assertTrue(snap.ok(), snap.checks)

    def test_key_equal_to_prefix_is_read(self):
        """bNEO keeps a value at key 0x01 next to its 0x01 + account map; paging by shard must not drop it."""
        node = int_token(250, page=20)
        node.storage[b"\x01"] = b"\x05"
        node.storage = dict(sorted(node.storage.items()))
        snap = take(node, node.TOKEN, height=900)
        self.assertEqual(len(snap.holders), 250)
        self.assertTrue(snap.proof.ok, snap.proof)
        self.assertTrue(snap.ok(), snap.checks)

    def test_unrecognised_layout_is_refused(self):
        node = hashed_token(12)
        with self.assertRaises(SnapshotError) as cm:
            take(node, node.TOKEN, height=900)
        self.assertIn("unsupported storage layout", str(cm.exception))
        self.assertIn("No holder list is printed", str(cm.exception))

    def test_unrecognised_layout_cli_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "h.csv")
            code, stdout, err = cli(hashed_token(12), "holders", "0x" + "ab" * 20, "--height", "900", "--csv", out)
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(out))
            self.assertEqual(stdout, "")
            self.assertIn("unsupported storage layout", err)

    def test_split_balances_never_reported_complete(self):
        node = split_token()
        snap = take(node, node.TOKEN, height=900)
        self.assertEqual(snap.layout.prefix, b"\x01")
        self.assertFalse(snap.ok())
        self.assertIn("difference", [c for c in snap.checks if c.name == "supply"][0].detail)

    def test_split_balances_cli_refuses_files_and_alloc(self):
        with tempfile.TemporaryDirectory() as d:
            js, cs = os.path.join(d, "s.json"), os.path.join(d, "s.csv")
            code, out, err = cli(split_token(), "holders", "0x" + "ab" * 20, "--height", "900", "--json", js, "--csv", cs)
            self.assertEqual(code, 1)
            self.assertFalse(os.path.exists(js) or os.path.exists(cs))
            self.assertIn("NOT COMPLETE", out)
            code, out, err = cli(split_token(), "holders", "0x" + "ab" * 20, "--height", "900", "--json", js, "--force")
            self.assertEqual(code, 1)
            with open(js) as fh:
                self.assertIs(json.load(fh)["complete"], False)
            code, _out, err = run("alloc", js, "--total", "100", "--decimals", "0")
            self.assertEqual(code, 2)
            self.assertIn("not a complete snapshot", err)
            code, _out, _err = run("alloc", js, "--total", "100", "--decimals", "0", "--force", "-o", os.path.join(d, "a.csv"))
            self.assertEqual(code, 0)

    def test_no_total_supply_is_not_complete(self):
        node = int_token(10)
        node.supply = None
        snap = take(node, node.TOKEN, height=900)
        self.assertFalse(snap.ok())
        self.assertIs([c for c in snap.checks if c.name == "supply"][0].ok, False)


class NeoCli(unittest.TestCase):
    """neo-cli (StateService, no invokefunctionhistoric): layout matched at the tip, supply read from storage."""

    def test_snapshot_without_historic_calls(self):
        node = int_token(60, page=20)
        node.historic = False
        snap = take(node, node.TOKEN, height=900)
        self.assertTrue(snap.ok(), snap.checks)
        self.assertEqual(len(snap.holders), 60)
        checks = {c.name: c for c in snap.checks}
        self.assertIn("stored total supply (key 0x00", checks["supply"].detail)
        self.assertIsNone(checks["balanceOf"].ok)
        self.assertIn("1 total supply entry", checks["storage proof"].detail)
        ref = int_token(60, page=20)
        self.assertEqual(snap.digest(), take(ref, ref.TOKEN, height=900).digest())

    def test_neocli_supply_mismatch_fails(self):
        node = split_token()
        node.historic = False
        node.storage[b"\x00"] = int_to_le(node.supply)  # the stored supply counts the legacy map too
        snap = take(node, node.TOKEN, height=900)
        self.assertFalse(snap.ok())

    def test_neocli_without_stored_supply_is_refused(self):
        node = int_token(10, noise=False)  # totalSupply() answers, but no storage key holds it
        node.historic = False
        with self.assertRaises(SnapshotError) as cm:
            take(node, node.TOKEN, height=900)
        self.assertIn("use a NeoGo node", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
