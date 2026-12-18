"""Check a state root's witness: the designated state validators' multisig over the root (secp256r1).

The StateService signs each root with an m-of-n multisig of the keys RoleManagement designated for role
StateValidator (4) at that block. This module recomputes the signed message, parses the witness and verifies
the signatures with a small pure-Python P-256 implementation, so no crypto dependency is needed.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .codec import DecodeError, b64d, b64e, deserialize
from .rpc import RpcError

ROLE_MANAGEMENT = "0x49cf4e5378ffcd4dec034fd98a174c5491e395e2"
ROLE_STATE_VALIDATOR = 4

OP_PUSHINT8, OP_PUSHDATA1, OP_PUSH1, OP_PUSH16, OP_SYSCALL = 0x00, 0x0C, 0x11, 0x20, 0x41
CHECK_SIG = bytes.fromhex("56e7b327")  # System.Crypto.CheckSig
CHECK_MULTISIG = bytes.fromhex("9ed0dc3a")  # System.Crypto.CheckMultisig

# -- secp256r1 ------------------------------------------------------------------------
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
G = (
    0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
    0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5,
)

def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    (x1, y1), (x2, y2) = p1, p2
    if x1 == x2:
        if (y1 + y2) % P == 0:
            return None
        lam = (3 * x1 * x1 + A) * pow(2 * y1, -1, P) % P
    else:
        lam = (y2 - y1) * pow(x2 - x1, -1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    return x3, (lam * (x1 - x3) - y1) % P


def _mul(k: int, pt):
    out = None
    while k:
        if k & 1:
            out = _add(out, pt)
        pt = _add(pt, pt)
        k >>= 1
    return out


def decompress(key: bytes) -> tuple[int, int]:
    if len(key) != 33 or key[0] not in (2, 3):
        raise ValueError("not a compressed secp256r1 public key")
    x = int.from_bytes(key[1:], "big")
    y = pow((x * x * x + A * x + B) % P, (P + 1) // 4, P)
    if (y * y - (x * x * x + A * x + B)) % P:
        raise ValueError("public key is not on the curve")
    if y & 1 != key[0] & 1:
        y = P - y
    return x, y


def verify_sig(message: bytes, sig: bytes, key: bytes) -> bool:
    """ECDSA P-256 over sha256(message), signature as 64 bytes r||s (Neo's format)."""
    if len(sig) != 64:
        return False
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if not (0 < r < N and 0 < s < N):
        return False
    try:
        q = decompress(key)
    except ValueError:
        return False
    e = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, -1, N)
    pt = _add(_mul(e * w % N, G), _mul(r * w % N, q))
    return pt is not None and pt[0] % N == r


# -- witness scripts --------------------------------------------------------------------
def _push_int(script: bytes, i: int) -> tuple[int, int]:
    op = script[i]
    if OP_PUSH1 <= op <= OP_PUSH16:
        return op - OP_PUSH1 + 1, i + 1
    if op == OP_PUSHINT8:
        return script[i + 1], i + 2
    raise DecodeError(f"expected a small integer push at offset {i}")


def parse_verification(script: bytes) -> tuple[int, list[bytes]]:
    """(m, public keys) of a standard single-sig or m-of-n multisig verification script."""
    if len(script) == 40 and script[0] == OP_PUSHDATA1 and script[1] == 33 and script[35:] == bytes([OP_SYSCALL]) + CHECK_SIG:
        return 1, [script[2:35]]
    m, i = _push_int(script, 0)
    keys = []
    while i < len(script) and script[i] == OP_PUSHDATA1:
        if script[i + 1] != 33:
            raise DecodeError("multisig key is not 33 bytes")
        keys.append(script[i + 2 : i + 35])
        i += 35
    n, i = _push_int(script, i)
    if n != len(keys) or not 0 < m <= n or script[i:] != bytes([OP_SYSCALL]) + CHECK_MULTISIG:
        raise DecodeError("not a standard multisig verification script")
    return m, keys


def bft_script(keys: list[bytes]) -> bytes:
    """The only witness Neo accepts for a validator set: CreateMultiSigRedeemScript(n - (n-1)/3, keys sorted by point).

    Raises ValueError for a repeated or invalid key."""
    n = len(keys)
    if not 0 < n <= 16 or len(set(keys)) != n:
        raise ValueError("not a set of 1 to 16 distinct keys")
    push = lambda v: bytes([OP_PUSH1 - 1 + v])  # noqa: E731  PUSH0..PUSH16
    body = b"".join(bytes([OP_PUSHDATA1, 33]) + k for k in sorted(keys, key=decompress))
    return push(n - (n - 1) // 3) + body + push(n) + bytes([OP_SYSCALL]) + CHECK_MULTISIG


def parse_invocation(script: bytes) -> list[bytes]:
    sigs, i = [], 0
    while i < len(script):
        if script[i] != OP_PUSHDATA1 or script[i + 1] != 64:
            raise DecodeError("invocation script is not a list of 64-byte signatures")
        sigs.append(script[i + 2 : i + 66])
        i += 66
    return sigs


def check_multisig(message: bytes, sigs: list[bytes], m: int, keys: list[bytes]) -> bool:
    """NeoVM CheckMultisig: m signatures, in key order, each matching a distinct key."""
    if len(sigs) != m:
        return False
    k = 0
    for sig in sigs:
        while k < len(keys) and not verify_sig(message, sig, keys[k]):
            k += 1
        if k == len(keys):
            return False
        k += 1
    return True


def sign_data(network: int, version: int, index: int, root_hash: str) -> bytes:
    """What the validators sign: network magic + sha256(version | index | root), as Neo's IVerifiable does."""
    unsigned = bytes([version]) + index.to_bytes(4, "little") + bytes.fromhex(root_hash[2:])[::-1]
    return network.to_bytes(4, "little") + hashlib.sha256(unsigned).digest()


# -- the check --------------------------------------------------------------------------
def designated(rpc: Any, root: str, height: int, role: int = ROLE_STATE_VALIDATOR) -> list[bytes]:
    """Keys designated for `role` in force at `height`, read from RoleManagement's storage at `root`."""
    res = rpc.call("findstates", [root, ROLE_MANAGEMENT, b64e(bytes([role])), "", 100])
    best_index, keys = -1, []
    for item in res.get("results") or []:
        k = b64d(item["key"])
        if len(k) != 5:
            continue
        idx = int.from_bytes(k[1:], "big")
        if best_index < idx <= height:
            best_index, keys = idx, [bytes(x) for x in deserialize(b64d(item["value"]))]
    return keys


def check_state_root(rpc: Any, state_root: dict[str, Any]) -> tuple[bool | None, str]:
    """(ok, detail) for a getstateroot result. ok is None when there is no witness to check."""
    ws = state_root.get("witnesses") or []
    if not ws:
        return None, "this node has no state validator signature for this root (common for old blocks and the newest one)"
    index, root = int(state_root["index"]), state_root["roothash"]
    try:
        network = int(rpc.call("getversion")["protocol"]["network"])
        m, keys = parse_verification(b64d(ws[0]["verification"]))
        sigs = parse_invocation(b64d(ws[0]["invocation"]))
        bft = b64d(ws[0]["verification"]) == bft_script(keys)
    except (DecodeError, KeyError, ValueError, TypeError, IndexError, RpcError) as exc:
        return False, f"could not parse the witness: {exc}"
    if not bft:
        return False, f"the witness is a {m}-of-{len(keys)} script, not the validators' BFT multisig"
    msg = sign_data(network, int(state_root.get("version", 0)), index, root)
    if not check_multisig(msg, sigs, m, keys):
        return False, "the state validator signature does NOT verify for this root"
    try:
        validators = designated(rpc, root, index)
    except (DecodeError, RpcError, ValueError, TypeError) as exc:
        return False, f"signature verifies, but the designated state validators could not be read: {exc}"
    if sorted(keys) != sorted(validators):
        return False, (
            f"signature verifies, but its keys are not the {len(validators)} state validator(s) designated in "
            f"RoleManagement at block {index:,}"
        )
    return True, f"signed by {m} of {len(keys)} designated state validators, signatures verified"
