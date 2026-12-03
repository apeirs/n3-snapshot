"""End-to-end CLI runs against the recorded mainnet fixtures (no network)."""

import contextlib
import csv
import io
import json
import os
import tempfile
import unittest

from helpers import FIX, HEIGHT, NEOVERSE, acct

from n3snapshot.cli import main
from n3snapshot.codec import le_to_address

TAPE = os.path.join(FIX, "neoverse-14831000.json")


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Holders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.json = os.path.join(cls.tmp.name, "snap.json")
        cls.csv = os.path.join(cls.tmp.name, "snap.csv")
        cls.code, cls.out, cls.err = run("holders", NEOVERSE, "--height", str(HEIGHT), "--replay", TAPE,
                                         "--json", cls.json, "--csv", cls.csv, "--top", "3")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_exit_and_summary(self):
        self.assertEqual(self.code, 0, self.err)
        self.assertIn("holders    1,743 (4 contract(s)), sum 13496", self.out)
        self.assertIn("contract: GhostMarket", self.out)
        self.assertIn("[ok  ] supply", self.out)
        self.assertIn("… 1,740 more", self.out)
        self.assertIn("balance map: prefix 0x01", self.err)

    def test_json(self):
        with open(self.json) as fh:
            d = json.load(fh)
        self.assertEqual(d["height"], HEIGHT)
        self.assertEqual(d["holders_count"], 1743)
        self.assertEqual(d["sum"], "13496")
        self.assertEqual(d["token"]["standard"], "NEP-11")
        self.assertEqual(d["digest"], "3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9")
        self.assertEqual(sum(int(h["balance"]) for h in d["holders"]), 13496)
        self.assertTrue(all(c["ok"] is not False for c in d["checks"]))

    def test_csv(self):
        with open(self.csv, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1743)
        self.assertEqual(rows[0]["rank"], "1")
        self.assertEqual(sum(int(r["balance_raw"]) for r in rows), 13496)
        self.assertEqual(sum(1 for r in rows if r["contract"]), 4)

    def test_json_stdout_is_pure_json(self):
        code, out, _err = run("holders", NEOVERSE, "--height", str(HEIGHT), "--replay", TAPE, "--json", "-", "-q")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["holders_count"], 1743)

    def test_filters(self):
        code, out, _ = run("holders", NEOVERSE, "--height", str(HEIGHT), "--replay", TAPE, "-q", "--top", "0",
                           "--min", "10", "--exclude-contracts")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"holders    \d+ \(0 contract\(s\)\)")

    def test_alloc_from_json_and_csv(self):
        a = os.path.join(self.tmp.name, "a.csv")
        code, _out, err = run("alloc", self.json, "--total", "1000", "--decimals", "8", "--exclude-contracts",
                              "--min-balance", "2", "-o", a)
        self.assertEqual(code, 0, err)
        self.assertIn("total 1000 exactly", err)
        self.assertIn(f"snapshot block {HEIGHT:,}", err)
        with open(a, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(sum(int(r["amount_raw"]) for r in rows), 1000 * 10**8)
        self.assertNotIn("Ndr9zZP9R2bzHN62skQMEpQufLYuGXBucV", {r["address"] for r in rows})  # GhostMarket

        code, out, _ = run("alloc", self.csv, "--total", "50", "--decimals", "0", "--mode", "equal",
                           "--cap", "1")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.strip().splitlines()) - 1, 50)

    def test_alloc_min_balance_uses_token_decimals_from_csv(self):
        from n3snapshot.cli import _decimals_of
        self.assertEqual(_decimals_of("2450496.8652515", 245049686525150), 8)
        self.assertEqual(_decimals_of("1", 100000000), 8)
        self.assertEqual(_decimals_of("13496", 13496), 0)
        a, b, c = (le_to_address(acct(i)) for i in (1, 2, 3))
        gas_like = os.path.join(self.tmp.name, "g.csv")
        with open(gas_like, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["rank", "address", "script_hash", "balance_raw", "balance", "share_pct", "contract"])
            w.writerow([1, a, "", 5 * 10**8, "5", "", ""])
            w.writerow([2, b, "", 15 * 10**7, "1.5", "", ""])
            w.writerow([3, c, "", 10**8, "1", "", ""])
        code, out, err = run("alloc", gas_like, "--total", "9", "--decimals", "0", "--min-balance", "1.5")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.split(), ["address,amount_raw,amount", f"{a},7,7", f"{b},2,2"])

    def test_alloc_exclude_file(self):
        ex = os.path.join(self.tmp.name, "ex.txt")
        with open(ex, "w") as fh:
            fh.write("# the biggest holder\nNSuyiLqEfEQZsLJawCbmXW154StRUwdWoM\n\n")
        code, out, _ = run("alloc", self.json, "--total", "1", "--decimals", "0", "--exclude", ex)
        self.assertEqual(code, 0)
        self.assertNotIn("NSuyiLqEfEQZsLJawCbmXW154StRUwdWoM", out)

    def test_alloc_error(self):
        code, _out, err = run("alloc", self.json, "--total", "10", "--decimals", "0", "--cap", "0")
        self.assertEqual(code, 2)
        self.assertIn("cap too low", err)

    def test_diff(self):
        with open(self.json) as fh:
            d = json.load(fh)
        later = dict(d, height=HEIGHT + 100)
        moved = d["holders"][1]["address"]
        later["holders"] = [dict(h, balance=str(int(h["balance"]) - 6)) if h["address"] == moved else h
                            for h in d["holders"][1:]] + [{"address": le_to_address(acct(1)), "balance": "6"}]
        b = os.path.join(self.tmp.name, "later.json")
        with open(b, "w") as fh:
            json.dump(later, fh)
        code, out, _ = run("diff", self.json, b)
        self.assertEqual(code, 0)
        self.assertIn(f"block {HEIGHT:,} -> block {HEIGHT + 100:,}: 1,743 -> 1,743 holders, 1 new, 1 gone, 1 changed", out)
        code, out, _ = run("diff", self.json, b, "--json")
        j = json.loads(out)
        self.assertEqual(j["changed"], [{"address": moved, "delta": "-6"}])
        self.assertEqual(j["left"][0]["address"], d["holders"][0]["address"])


class ReadmeOutput(unittest.TestCase):
    """The README's Neoverse and alloc blocks, replayed: every line it shows must still be printed."""

    @staticmethod
    def block(command):
        with open(os.path.join(os.path.dirname(FIX), "..", "README.md"), encoding="utf-8") as fh:
            text = fh.read()
        start = text.index("$ " + command + "\n") + len(command) + 3
        end = min(text.index("```", start), text.find("\n$ ", start) % len(text))  # this command's output only
        return [ln for ln in text[start:end].splitlines() if ln.strip()]

    def test_holders_and_alloc(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap, alloc = os.path.join(tmp, "neoverse.json"), os.path.join(tmp, "airdrop.csv")
            _c, out, err = run("holders", NEOVERSE, "--height", str(HEIGHT), "--top", "10", "--json", snap,
                               "--replay", TAPE)
            shown = self.block(f"n3-snapshot holders {NEOVERSE} --height {HEIGHT} --top 10 --json neoverse.json")
            got = (err + out).replace(snap, "neoverse.json").splitlines()
            for line in shown:
                self.assertIn(line, got)
            _c, out, err = run("alloc", snap, "--total", "50000", "--decimals", "8", "--exclude-contracts",
                             "--cap", "2500", "-o", alloc)
            shown = self.block("n3-snapshot alloc neoverse.json --total 50000 --decimals 8 --exclude-contracts "
                               "--cap 2500 -o airdrop.csv")
            self.assertEqual((err + out).splitlines(), shown)
            with open(alloc) as fh:
                head = [next(fh).rstrip("\n") for _ in range(4)]
            self.assertEqual(head, self.block("head -4 airdrop.csv")[:4])


class Other(unittest.TestCase):
    def test_height(self):
        code, out, _ = run("height", "2026-11-01T00:00Z", "--replay", os.path.join(FIX, "height-20261101.json"), "-q")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "14522089 2026-10-31 23:59:57Z")

    def test_errors_exit_2(self):
        code, _out, err = run("holders", NEOVERSE, "--height", "1", "--at", "2026-01-01", "--replay", TAPE)
        self.assertEqual(code, 2)
        self.assertIn("--height or --at", err)
        code, _out, err = run("alloc", "/nonexistent.json", "--total", "1", "--decimals", "0")
        self.assertEqual(code, 2)

    def test_version(self):
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()) as out:
            main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("n3-snapshot", out.getvalue())


if __name__ == "__main__":
    unittest.main()
