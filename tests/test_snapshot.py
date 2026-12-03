"""Snapshot logic: layout detection, sharded paging, checks, against an in-memory node and a recorded mainnet fixture."""

import unittest

from helpers import HEIGHT, NEOVERSE, FakeNode, acct, replay, ser_int, ser_struct

from n3snapshot.codec import int_to_le
from n3snapshot.snapshot import NEO_TOKEN, SnapshotError, Storage, candidates, detect_layout, take


def int_token(n_holders: int, prefix: bytes = b"\x01", noise: bool = True, page: int = 100) -> FakeNode:
    """A NEP-17 whose balances live under prefix + account as plain integers, plus decoy maps."""
    storage, balances = {}, {}
    for i in range(1, n_holders + 1):
        a = acct(i)
        balances[a] = i * 1000
        storage[prefix + a] = int_to_le(i * 1000)
    storage[prefix + acct(n_holders + 1)] = b""  # a zero entry: kept in storage, not a holder
    if noise:
        for i in range(1, 6):  # an allowance-like map: same key shape, values that are not balances
            storage[b"\x02" + acct(i)] = int_to_le(7)
        storage[b"\x00"] = int_to_le(sum(balances.values()))  # totalSupply slot
        storage[b"\x0b"] = b"owner"
    return FakeNode(storage, balances, sum(balances.values()), page=page)


class Layout(unittest.TestCase):
    def test_candidates_groups_prefix_plus_account(self):
        items = [(b"\x01" + acct(1), b"\x01"), (b"\x01" + acct(2), b"\x02"), (b"\x05\x06" + acct(3), b"\x03"),
                 (b"\x07", b"x")]
        got = {p: len(m) for p, m in candidates(items)}
        self.assertEqual(got, {b"\x01": 2, b"\x05\x06": 1})

    def test_picks_the_map_that_matches_balanceof(self):
        node = int_token(10)
        sample = sorted(node.storage.items())
        lay = detect_layout(node, 100, node.TOKEN, sample)
        self.assertEqual((lay.prefix, lay.decoder), (b"\x01", "int"))

    def test_struct_balance(self):
        storage = {b"\x14" + acct(i): ser_struct(i * 5, 99, 3) for i in range(1, 6)}
        node = FakeNode(storage, {acct(i): i * 5 for i in range(1, 6)}, 75)
        lay = detect_layout(node, 100, node.TOKEN, sorted(storage.items()))
        self.assertEqual((lay.prefix, lay.decoder), (b"\x14", "struct:0"))

    def test_no_match_says_what_it_tried(self):
        storage = {b"\x01" + acct(i): ser_int(1) for i in range(3)}
        node = FakeNode(storage, {}, 0)
        with self.assertRaises(SnapshotError) as cm:
            detect_layout(node, 100, node.TOKEN, sorted(storage.items()))
        self.assertIn("--prefix", str(cm.exception))


class Paging(unittest.TestCase):
    def test_sharded_paging_reads_everything_once(self):
        node = int_token(1234, page=3)  # tiny pages force shards, and most shards need several pages
        st = Storage(node, "0xroot", node.TOKEN)
        items = st.find(b"\x01")
        self.assertEqual(len(items), 1235)
        self.assertEqual(len({k for k, _v in items}), 1235)
        self.assertGreater(st.pages, 256)


class Take(unittest.TestCase):
    def test_full_snapshot_passes_checks(self):
        node = int_token(250, page=20)
        snap = take(node, node.TOKEN, height=900, spot_checks=10)
        self.assertEqual(len(snap.holders), 250)
        self.assertEqual(snap.zero_entries, 1)
        self.assertEqual(snap.total, node.supply)
        self.assertEqual(snap.holders[0].balance, 250_000)  # sorted biggest first
        self.assertTrue(snap.ok(), snap.checks)
        self.assertEqual([c.name for c in snap.checks], ["supply", "balanceOf", "storage proof", "state root"])
        self.assertTrue(snap.checks[2].ok, snap.checks[2].detail)
        self.assertIs(snap.checks[3].ok, None)  # the fake root has no witnesses

    def test_supply_mismatch_fails(self):
        node = int_token(20)
        node.supply += 1
        snap = take(node, node.TOKEN, height=900)
        self.assertFalse(snap.ok())
        self.assertIn("difference 0.00000001", snap.checks[0].detail)

    def test_spot_check_catches_wrong_storage(self):
        node = int_token(5)
        node.lie = {acct(i): 1 for i in range(1, 6)}
        with self.assertRaises(SnapshotError):  # nothing matches balanceOf any more
            take(node, node.TOKEN, height=900)
        snap = take(node, node.TOKEN, height=900, prefix=b"\x01", decoder="int", spot_checks=5)
        bad = [c for c in snap.checks if c.name == "balanceOf"][0]
        self.assertFalse(bad.ok)
        self.assertIn("5 mismatch", bad.detail)

    def test_contract_holders_are_marked(self):
        node = int_token(8)
        node.contracts = [acct(3), bytes(20)]
        snap = take(node, node.TOKEN, height=900)
        flagged = [h for h in snap.holders if h.is_contract]
        self.assertEqual([h.le for h in flagged], [acct(3)])
        self.assertEqual(flagged[0].contract_name, "SomePool")

    def test_neo_votes_extracted(self):
        key = b"\x02" + bytes(range(32))
        storage = {b"\x14" + acct(1): b"\x41\x04" + ser_int(10) + ser_int(1) + b"\x28\x21" + key + ser_int(0),
                   b"\x14" + acct(2): b"\x41\x04" + ser_int(5) + ser_int(1) + b"\x00" + ser_int(0)}
        node = FakeNode(storage, {acct(1): 10, acct(2): 5}, 15, token=NEO_TOKEN, name="NeoToken")
        snap = take(node, "NEO", height=900, mark_contracts=False)
        self.assertEqual(snap.holders[0].extra["vote"], key.hex())
        self.assertIsNone(snap.holders[1].extra["vote"])

    def test_height_past_tip(self):
        node = int_token(3)
        with self.assertRaises(SnapshotError):
            take(node, node.TOKEN, height=10**9)

    def test_not_a_token(self):
        node = int_token(3)
        node.standards = []
        with self.assertRaises(SnapshotError):
            take(node, node.TOKEN, height=900)


class MainnetFixture(unittest.TestCase):
    """Neoverse (NEP-11) at block 14,831,000, recorded from mainnet1-5.neo.coz.io."""

    @classmethod
    def setUpClass(cls):
        cls.snap = take(replay("neoverse-14831000.json"), NEOVERSE, height=HEIGHT)

    def test_counts_and_digest(self):
        s = self.snap
        self.assertEqual(s.token.kind, "NEP-11")
        self.assertEqual(len(s.holders), 1743)
        self.assertEqual(s.total, 13496)
        self.assertEqual(s.token.total_supply, 13496)
        self.assertEqual(s.digest(), "3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9")
        self.assertEqual(s.state_root, "0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e")

    def test_layout_and_checks(self):
        s = self.snap
        self.assertEqual((s.layout.prefix, s.layout.decoder), (b"\x01", "int"))
        self.assertTrue(s.ok())
        self.assertTrue(s.root_signed)
        self.assertEqual([c.ok for c in s.checks], [True, True, True, True])
        self.assertIn("1,743 balance entries and 769 contract registry entries", s.checks[2].detail)
        self.assertIn("3 of 4 designated state validators", s.checks[3].detail)

    def test_contract_holders(self):
        names = {h.address: h.contract_name for h in self.snap.holders if h.is_contract}
        self.assertEqual(len(names), 4)
        self.assertEqual(names["Ndr9zZP9R2bzHN62skQMEpQufLYuGXBucV"], "GhostMarket")


class DefaultHeight(unittest.TestCase):
    """No --height: the newest root the node has is usually not signed yet, so the default is the newest signed one.

    Recorded from mainnet on 2026-12-03 (Flamboyant Flamingos, getstateheight local 15,410,851, validated
    15,410,849). 0.2.0 took the local index and printed "no signature on this node" on every default run.
    """

    def test_default_is_newest_signed_root(self):
        snap = take(replay("ff-default.json"), "0xa35233a13081335bec2b56db16903b07f07bf1a6", mark_contracts=False)
        self.assertEqual(snap.height, 15410849)
        self.assertTrue(snap.root_signed)
        self.assertTrue(snap.ok())
        self.assertEqual((len(snap.holders), snap.total), (64, 100))

    def test_fake_node(self):
        node = int_token(5)  # getstateheight: local 1000, validated 999
        self.assertEqual(take(node, node.TOKEN, mark_contracts=False).height, 999)


if __name__ == "__main__":
    unittest.main()
