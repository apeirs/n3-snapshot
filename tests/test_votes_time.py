import unittest

from helpers import FakeNode, acct, replay, ser_int

from n3snapshot.snapshot import NEO_TOKEN, take
from n3snapshot.timefind import block_at, parse_time
from n3snapshot.votes import tally

K1 = b"\x02" + bytes(32)
K2 = b"\x03" + bytes([1]) * 32
K3 = b"\x03" + bytes([2]) * 32  # registered, nobody votes for it


def neo_node(candidates):
    def state(bal, key):
        vote = b"\x28\x21" + key if key else b"\x00"
        return b"\x41\x04" + ser_int(bal) + ser_int(1) + vote + ser_int(0)

    accounts = [(acct(1), 60, K1), (acct(2), 25, K2), (acct(3), 10, K1), (acct(4), 5, None)]
    storage = {b"\x14" + a: state(b, k) for a, b, k in accounts}
    node = FakeNode(storage, {a: b for a, b, _k in accounts}, 100, token=NEO_TOKEN, name="NeoToken")
    node.candidates = candidates
    node.committee = [K1]
    return node


class Votes(unittest.TestCase):
    def test_tally_matches_contract(self):
        node = neo_node([(K1, 70), (K2, 25), (K3, 0)])
        snap = take(node, "neo", height=900, mark_contracts=False)
        r = tally(node, snap)
        self.assertTrue(r["ok"], r["checks"])
        self.assertEqual((r["holders"], r["voters"], r["voted"], r["supply"]), (4, 3, 95, 100))
        self.assertAlmostEqual(r["turnout_pct"], 95.0)
        rows = {c["key"]: c for c in r["candidates"]}
        self.assertEqual((rows[K1.hex()]["votes"], rows[K1.hex()]["voters"]), (70, 2))
        self.assertTrue(rows[K1.hex()]["committee"])
        self.assertEqual(rows[K3.hex()]["votes"], 0)
        self.assertTrue(rows[K3.hex()]["registered"])
        self.assertEqual(r["candidates"][0]["key"], K1.hex())

    def test_mismatch_is_reported(self):
        node = neo_node([(K1, 71), (K2, 25)])
        snap = take(node, "neo", height=900, mark_contracts=False)
        r = tally(node, snap)
        self.assertFalse(r["ok"])
        self.assertIn("accounts 70 vs contract 71", r["checks"][-1]["detail"])

    def test_needs_neo(self):
        node = neo_node([])
        node.TOKEN = "0x" + "cd" * 20
        snap = take(node, node.TOKEN, height=900, mark_contracts=False)
        with self.assertRaises(ValueError):
            tally(node, snap)


class Time(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_time("2026-11-01"), parse_time("2026-11-01T00:00Z"))
        self.assertEqual(parse_time("2026-11-01T01:00+01:00"), parse_time("2026-11-01T00:00:00Z"))
        self.assertEqual(parse_time("1970-01-01T00:00:01Z"), 1000)
        with self.assertRaises(ValueError):
            parse_time("yesterday")

    def test_mainnet_fixture(self):
        h, t = block_at(replay("height-20261101.json"), "2026-11-01T00:00Z")
        self.assertEqual(h, 14522089)
        self.assertLessEqual(t, parse_time("2026-11-01T00:00Z"))
        self.assertGreater(t, parse_time("2026-10-31T23:59:30Z"))

    def test_synthetic_chain(self):
        class Chain:
            lanes = 1

            def call(self, m, p=()):
                assert m == "getblockcount"
                return 1_000_001

            def batch(self, reqs, lane=0):
                return [{"time": 1_000_000 + 15_000 * p[0]} for _m, p in reqs]

        from datetime import datetime, timezone

        def iso(ms):
            return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()

        for h in (0, 1, 777, 123_456, 999_999):
            ms = 1_000_000 + 15_000 * h
            self.assertEqual(block_at(Chain(), iso(ms + 14_000))[0], h)
            self.assertEqual(block_at(Chain(), iso(ms))[0], h)
        self.assertEqual(block_at(Chain(), "2100-01-01")[0], 1_000_000)
        with self.assertRaises(ValueError):
            block_at(Chain(), iso(0))


if __name__ == "__main__":
    unittest.main()
