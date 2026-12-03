"""Live checks against public mainnet RPC. Opt in with N3_LIVE=1 (CI runs them on a schedule)."""

import os
import unittest

from helpers import HEIGHT, NEOVERSE

from n3snapshot.rpc import Rpc
from n3snapshot.snapshot import GAS_TOKEN, NATIVE, NEO_TOKEN, take
from n3snapshot.timefind import block_at
from n3snapshot.votes import tally

LIVE = os.environ.get("N3_LIVE") == "1"


@unittest.skipUnless(LIVE, "set N3_LIVE=1 to run live mainnet tests")
class LiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rpc = Rpc.for_network("mainnet")

    def test_native_table_is_current(self):
        live = {c["hash"]: c["manifest"]["name"] for c in self.rpc.call("getnativecontracts")}
        self.assertEqual({h: n for h, n in live.items() if h in NATIVE}, {h: n for h, n in NATIVE.items() if h in live})

    def test_neoverse_snapshot_is_reproducible(self):
        s = take(self.rpc, NEOVERSE, height=HEIGHT)
        self.assertEqual(s.digest(), "3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9")
        self.assertTrue(s.ok(), s.checks)
        self.assertTrue(s.proof.ok, s.proof)  # balance map and contract list proven against the root

    def test_neo_at_tip_adds_up_and_votes_match(self):
        s = take(self.rpc, NEO_TOKEN, mark_contracts=False)
        self.assertEqual(s.total, 100_000_000)
        r = tally(self.rpc, s)
        self.assertTrue(r["ok"], r["checks"])

    def test_gas_old_block(self):
        s = take(self.rpc, GAS_TOKEN, height=500_000, mark_contracts=False, spot_checks=10)
        self.assertTrue(s.ok(), s.checks)
        self.assertTrue(s.proof.ok, s.proof)

    def test_height(self):
        self.assertEqual(block_at(self.rpc, "2026-11-01T00:00Z")[0], 14522089)


if __name__ == "__main__":
    unittest.main()
