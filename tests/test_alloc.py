import random
import unittest

from n3snapshot.alloc import allocate


class Allocate(unittest.TestCase):
    def test_sums_exactly_and_is_proportional(self):
        entries = [("A", 3), ("B", 3), ("C", 3)]
        shares = {s.address: s.amount for s in allocate(entries, 100)}
        self.assertEqual(sum(shares.values()), 100)
        self.assertEqual(sorted(shares.values()), [33, 33, 34])
        self.assertEqual(shares["A"], 34)  # tie on remainder and weight: lowest address first

    def test_largest_remainder(self):
        shares = {s.address: s.amount for s in allocate([("A", 1), ("B", 2), ("C", 7)], 7)}
        # exact: 0.7, 1.4, 4.9 -> floors 0, 1, 4 (=5); leftovers go to C (.9) and A (.7)
        self.assertEqual(shares, {"A": 1, "B": 1, "C": 5})

    def test_equal_mode(self):
        shares = allocate([("A", 1), ("B", 10**12), ("C", 5)], 10, mode="equal")
        self.assertEqual(sorted(s.amount for s in shares), [3, 3, 4])

    def test_zero_balances_skipped(self):
        shares = allocate([("A", 0), ("B", 4)], 9)
        self.assertEqual([(s.address, s.amount) for s in shares], [("B", 9)])

    def test_cap_respreads(self):
        shares = {s.address: s.amount for s in allocate([("whale", 90), ("a", 5), ("b", 5)], 100, cap=40)}
        self.assertEqual(shares, {"whale": 40, "a": 30, "b": 30})

    def test_cap_cascade(self):
        shares = {s.address: s.amount for s in allocate([("w", 80), ("x", 15), ("y", 4), ("z", 1)], 100, cap=30)}
        self.assertEqual(sum(shares.values()), 100)
        self.assertTrue(all(v <= 30 for v in shares.values()))
        self.assertEqual(shares["w"], 30)
        self.assertEqual(shares["x"], 30)

    def test_cap_too_low(self):
        with self.assertRaises(ValueError):
            allocate([("a", 1), ("b", 1)], 100, cap=49)

    def test_random_sums_and_determinism(self):
        rng = random.Random(7)
        for _ in range(200):
            entries = [(f"N{i:04d}", rng.randint(0, 10**rng.randint(0, 12))) for i in range(rng.randint(1, 60))]
            if not any(w for _a, w in entries):
                continue
            total = rng.randint(0, 10**15)
            a = allocate(entries, total)
            b = allocate(list(reversed(entries)), total)
            self.assertEqual(sum(s.amount for s in a), total)
            self.assertEqual({s.address: s.amount for s in a}, {s.address: s.amount for s in b})
            w = sum(s.weight for s in a)
            for s in a:  # never more than one unit away from the exact share
                self.assertLess(abs(s.amount * w - total * s.weight), w)

    def test_errors(self):
        with self.assertRaises(ValueError):
            allocate([], 10)
        with self.assertRaises(ValueError):
            allocate([("a", 1)], 10, mode="random")


if __name__ == "__main__":
    unittest.main()
