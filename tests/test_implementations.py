"""One recorded mainnet snapshot per token implementation in the README's support table (no network).

Recorded at block 15,653,804 (2026-12-12) from mainnet1-5.neo.coz.io (NeoGo), and FTB again from
seed1-5.neo.org (neo-cli 3.10.2): both nodes give the same digest. LRB (neo3-boa 0.10.0) keys balances by a
base64 string of the account and is refused.
"""

import os
import unittest

from helpers import FIX
from test_cli import run

H = "15653804"
CASES = [  # fixture, token, compiler, layout line, holders, digest
    ("gm-boa120", "0x9b049f1283515eef1d3f6ac610e1595ed25ca3e9", "neo3-boa 1.2.0", "prefix (none) + account, value int",
     "850", "efd80259b2f623c032890c9a2ef30bebc5e14dde2f758109e09d8b614e98caf0"),
    ("som-boa0101", "0x2d4c6cf0417209a7eb410160344e224e74f87195", "neo3-boa 0.10.1", "prefix (none) + account, value int",
     "75", "6ffcd73a53f854c635f8144ac04c8b96062c0bb99ff58e2071eeeea0235f9552"),
    ("ftb-neogo", "0xf85f93d672cbf79f7749fb50a2d46a48421d7e71", "neo-go", "prefix 0x01 + account, value int",
     "45", "4ed1d2259d7e4dcf862cb5b6aca68fe864aecc4fe06012f49626bbf7483444c3"),
    ("ftb-neocli", "0xf85f93d672cbf79f7749fb50a2d46a48421d7e71", "neo-go (read from neo-cli)",
     "prefix 0x01 + account, value int", "45", "4ed1d2259d7e4dcf862cb5b6aca68fe864aecc4fe06012f49626bbf7483444c3"),
    ("cneo-neow3j", "0x38bcb5d4802964e595786d2621dbac9cb6949f6d", "neow3j", "prefix 0x12 + account, value int",
     "57", "27b4e95914c846c9b81e0d307a71c01f623992f4a63bb377a52963cac569c18f"),
]


class Implementations(unittest.TestCase):
    def test_supported(self):
        for fix, token, compiler, layout, holders, digest in CASES:
            with self.subTest(fix=fix, compiler=compiler):
                code, out, err = run("holders", token, "--height", H, "--top", "0", "--no-contracts",
                                     "--replay", os.path.join(FIX, f"{fix}-{H}.json"))
                self.assertEqual(code, 0, out + err)
                self.assertIn(f"storage    {layout}", out)
                self.assertIn(f"holders    {holders} ", out)
                self.assertIn(f"digest     {digest}", out)
                self.assertIn("[ok  ] storage proof", out)
                self.assertIn("[ok  ] supply", out)
                if fix.endswith("neocli"):
                    self.assertIn("neo-cli has no historic invocation", out)

    def test_base64_account_keys_refused(self):
        code, out, err = run("holders", "0x8c07b4c9f5bc170a3922eac4f5bb7ef17b0acc8b", "--height", H, "--top", "0",
                             "--no-contracts", "--replay", os.path.join(FIX, f"lrb-boa0100-{H}.json"))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unsupported storage layout", err)


if __name__ == "__main__":
    unittest.main()
