"""State root witness checks, offline: the recorded mainnet root of block 14,831,000 and tampered copies."""

import hashlib
import unittest

from helpers import HEIGHT, replay

from n3snapshot.codec import DecodeError, b64d, b64e
from n3snapshot.rootsig import (
    G,
    N,
    _mul,
    check_multisig,
    check_state_root,
    decompress,
    parse_invocation,
    parse_verification,
    sign_data,
    verify_sig,
)


def _sign(priv: int, msg: bytes, k: int) -> bytes:
    """Textbook ECDSA with a fixed nonce, for tests only."""
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    r = _mul(k, G)[0] % N
    s = pow(k, -1, N) * (e + r * priv) % N
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _pub(priv: int) -> bytes:
    x, y = _mul(priv, G)
    return bytes([2 + (y & 1)]) + x.to_bytes(32, "big")


class Curve(unittest.TestCase):
    def test_generator_order(self):
        self.assertIsNone(_mul(N, G))

    def test_sign_verify_roundtrip(self):
        msg = b"n3-snapshot"
        sig = _sign(12345, msg, 678)
        self.assertTrue(verify_sig(msg, sig, _pub(12345)))
        self.assertFalse(verify_sig(msg + b"!", sig, _pub(12345)))
        self.assertFalse(verify_sig(msg, sig, _pub(12346)))
        self.assertFalse(verify_sig(msg, b"\x00" * 64, _pub(12345)))

    def test_decompress_rejects_junk(self):
        with self.assertRaises(ValueError):
            decompress(b"\x04" + bytes(32))

    def test_multisig_order_rules(self):
        msg = b"root"
        privs = [11, 22, 33, 44]
        keys = [_pub(p) for p in privs]
        sig = {p: _sign(p, msg, p + 1000) for p in privs}
        self.assertTrue(check_multisig(msg, [sig[11], sig[33], sig[44]], 3, keys))
        self.assertFalse(check_multisig(msg, [sig[33], sig[11], sig[44]], 3, keys))  # out of key order
        self.assertFalse(check_multisig(msg, [sig[11], sig[11], sig[44]], 3, keys))  # same key twice
        self.assertFalse(check_multisig(msg, [sig[11], sig[33]], 3, keys))  # too few


class Scripts(unittest.TestCase):
    def test_single_sig(self):
        key = _pub(5)
        script = b"\x0c\x21" + key + b"\x41" + bytes.fromhex("56e7b327")
        self.assertEqual(parse_verification(script), (1, [key]))

    def test_bad_scripts(self):
        with self.assertRaises(DecodeError):
            parse_verification(b"\x13\x14\x41\x9e\xd0\xdc\x3a")  # m > n
        with self.assertRaises(DecodeError):
            parse_invocation(b"\x0c\x20" + bytes(32))


class MainnetRoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rpc = replay("neoverse-14831000.json")
        cls.sr = cls.rpc.call("getstateroot", [HEIGHT])

    def test_recorded_root_verifies(self):
        ok, detail = check_state_root(self.rpc, self.sr)
        self.assertIs(ok, True, detail)
        self.assertIn("3 of 4", detail)
        m, keys = parse_verification(b64d(self.sr["witnesses"][0]["verification"]))
        self.assertEqual((m, len(keys)), (3, 4))

    def test_sign_data_layout(self):
        d = sign_data(860833102, 0, HEIGHT, self.sr["roothash"])
        self.assertEqual(d[:4], (860833102).to_bytes(4, "little"))
        self.assertEqual(len(d), 36)

    def test_tampered_root_fails(self):
        bad = dict(self.sr, roothash="0x" + "11" * 32)
        self.assertIs(check_state_root(self.rpc, bad)[0], False)

    def test_tampered_signature_fails(self):
        inv = bytearray(b64d(self.sr["witnesses"][0]["invocation"]))
        inv[10] ^= 1
        bad = dict(self.sr, witnesses=[dict(self.sr["witnesses"][0], invocation=b64e(bytes(inv)))])
        ok, detail = check_state_root(self.rpc, bad)
        self.assertIs(ok, False)
        self.assertIn("does NOT verify", detail)

    def test_no_witness_is_informational(self):
        self.assertIs(check_state_root(self.rpc, dict(self.sr, witnesses=[]))[0], None)


if __name__ == "__main__":
    unittest.main()
