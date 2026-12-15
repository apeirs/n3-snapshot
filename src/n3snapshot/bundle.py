"""Proof files: a holder snapshot plus everything needed to re-check it later with no node at all.

`holders --proof FILE` writes the snapshot JSON together with
- the state root of block H and the state validators' witness over it,
- RoleManagement's state-validator designations at that root, with their Merkle path,
- ContractManagement's id -> hash entry for the token (natives: their fixed id), with its Merkle path,
- every storage entry under the balance prefix, with the Merkle path to that prefix.

`verify FILE` re-checks all of it offline: the signature, that the signing keys are the ones designated at
that root, that the storage belongs to this token, that the entries are exactly the token's balance map
under the signed root, and that the holder list and digest in the file follow from those entries.
What it cannot re-prove offline: the totalSupply() answer recorded at creation (it came from the node's VM),
and that the signed root is the real chain's: `--rpc URL` compares it with any node you choose.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .codec import DecodeError, b64d, b64e, deserialize, hash_to_le, le_to_address, le_to_hash
from .mpt import ProofError, check_prefix
from .rootsig import (
    ROLE_MANAGEMENT,
    ROLE_STATE_VALIDATOR,
    check_multisig,
    parse_invocation,
    parse_verification,
    sign_data,
)
from .snapshot import CONTRACT_HASH_PREFIX, CONTRACT_MANAGEMENT, GAS_TOKEN, NEO_TOKEN, Check, Snapshot, Storage, decode

FORMAT = "n3-snapshot-proof/1"
NATIVE_IDS = {NEO_TOKEN: -5, GAS_TOKEN: -6}
ROLE_MANAGEMENT_ID = -8
CONTRACT_MANAGEMENT_ID = -1


def _pairs(items: list[tuple[bytes, bytes]]) -> list[list[str]]:
    return [[b64e(k), b64e(v)] for k, v in items]


def _unpairs(rows: list[list[str]]) -> list[tuple[bytes, bytes]]:
    return [(b64d(k), b64d(v)) for k, v in rows]


def build(rpc: Any, snap: Snapshot) -> dict[str, Any]:
    """The `proof` section for a snapshot taken by `take` (which keeps its storage and Merkle path)."""
    ev = snap.evidence
    if not ev or not ev["entries"]:
        raise ValueError("no proven balance map to put in a proof file")
    root, cid = snap.state_root, ev["contract_id"]
    roles = Storage(rpc, root, ROLE_MANAGEMENT).find(bytes([ROLE_STATE_VALIDATOR]), "designations")
    out: dict[str, Any] = {
        "format": FORMAT,
        "magic": int(rpc.call("getversion")["protocol"]["network"]),
        "state_root": {k: ev["state_root"][k] for k in ("version", "index", "roothash", "witnesses")},
        "designations": {
            "entries": _pairs(roles),
            "proof": rpc.call("getproof", [root, ROLE_MANAGEMENT, b64e(roles[0][0])]) if roles else None,
        },
        "contract_id": cid,
        "balances": {
            "prefix": snap.layout.prefix.hex(),
            "decoder": snap.layout.decoder,
            "entries": _pairs(ev["entries"]),
            "proof": b64e(ev["proof"]),
        },
    }
    if snap.token.hash not in NATIVE_IDS:
        key = CONTRACT_HASH_PREFIX + cid.to_bytes(4, "big", signed=True)
        out["registry"] = {"key": b64e(key), "proof": rpc.call("getproof", [root, CONTRACT_MANAGEMENT, b64e(key)])}
    return out


def _digest(rows: list[tuple[str, int]]) -> str:
    h = hashlib.sha256()
    for x, b in sorted(rows, key=lambda r: bytes.fromhex(r[0][2:])):
        h.update(f"{x},{b}\n".encode())
    return h.hexdigest()


def check(data: dict[str, Any], rpc: Any = None) -> list[Check]:
    """Every check a proof file supports; with `rpc`, also compare the signed root with that node's."""
    p = data.get("proof") or {}
    if p.get("format") != FORMAT:
        raise ValueError(f"not a proof file (expected format {FORMAT}; write one with holders --proof)")
    sr, height, token = p["state_root"], int(data["height"]), data["token"]["hash"]
    root = sr["roothash"]
    checks: list[Check] = []

    def proven(name: str, cid: int, prefix: bytes, items, proof_b64) -> bool:
        try:
            check_prefix(root, cid, prefix, items, b64d(proof_b64) if proof_b64 else None)
            return True
        except (ProofError, DecodeError, ValueError) as exc:
            checks.append(Check(name, False, str(exc)))
            return False

    # 1. the root: signed by the keys in the witness, for this block
    if int(sr["index"]) != height or root != data["state_root"]:
        checks.append(Check("state root", False, "the root in the proof is not the snapshot's block/root"))
        return checks
    try:
        w = sr["witnesses"][0]
        m, keys = parse_verification(b64d(w["verification"]))
        sigs = parse_invocation(b64d(w["invocation"]))
    except (IndexError, KeyError, DecodeError, ValueError) as exc:
        checks.append(Check("state root", False, f"no usable witness: {exc}"))
        return checks
    if not check_multisig(sign_data(int(p["magic"]), int(sr["version"]), height, root), sigs, m, keys):
        checks.append(Check("state root", False, "the validators' signature does NOT verify for this root"))
        return checks
    # 2. those keys are the state validators RoleManagement designated at that root
    roles = _unpairs(p["designations"]["entries"])
    if not proven("state root", ROLE_MANAGEMENT_ID, bytes([ROLE_STATE_VALIDATOR]), roles, p["designations"]["proof"]):
        return checks
    best, designated = -1, []
    for k, v in roles:
        idx = int.from_bytes(k[1:], "big") if len(k) == 5 else -1
        if best < idx <= height:
            best, designated = idx, [bytes(x) for x in deserialize(v)]
    if sorted(designated) != sorted(keys):
        checks.append(Check("state root", False, "the signing keys are not the state validators designated at this root"))
        return checks
    checks.append(Check("state root", True, (
        f"block {height:,}, root {root}: signed by {m} of {len(keys)} state validators, the keys RoleManagement "
        f"designated at block {best:,} under this same root")))

    # 3. the storage is this token's: contract id -> hash from ContractManagement (natives have fixed ids)
    cid = int(p["contract_id"])
    if token in NATIVE_IDS:
        if NATIVE_IDS[token] != cid:
            checks.append(Check("contract", False, f"{token} has id {NATIVE_IDS[token]}, not {cid}"))
            return checks
        checks.append(Check("contract", True, f"native contract {token}, id {cid}"))
    else:
        key = b64d(p["registry"]["key"])
        if key != CONTRACT_HASH_PREFIX + cid.to_bytes(4, "big", signed=True):
            checks.append(Check("contract", False, "registry key does not belong to this contract id"))
            return checks
        if not proven("contract", CONTRACT_MANAGEMENT_ID, key, [(key, hash_to_le(token))], p["registry"]["proof"]):
            return checks
        checks.append(Check("contract", True, f"ContractManagement maps id {cid} to {token} at this root (proven)"))

    # 4. the entries are exactly the token's storage under the balance prefix
    b = p["balances"]
    prefix, decoder = bytes.fromhex(b["prefix"]), b["decoder"]
    entries = _unpairs(b["entries"])
    if not proven("storage proof", cid, prefix, entries, b["proof"]):
        return checks
    checks.append(Check("storage proof", True, (
        f"{len(entries):,} entries under prefix 0x{prefix.hex()} rebuilt into the signed root's Merkle trie: "
        "complete and unaltered")))

    # 5. the holder list and digest in the file follow from those entries
    rows = []
    for k, v in entries:
        if len(k) == len(prefix) + 20:
            bal = decode(v, decoder)[0]
            if bal:
                rows.append((le_to_hash(k[len(prefix):]), bal))
    listed, proven_rows = {h["hash"]: int(h["balance"]) for h in data.get("holders") or []}, dict(rows)
    digest = _digest(rows)
    if listed != proven_rows or len(listed) != len(data.get("holders") or []):
        bad = sum(1 for h in set(listed) | set(proven_rows) if listed.get(h) != proven_rows.get(h))
        checks.append(Check("holders", False, f"the file's holder list differs from the proven map ({bad} account(s))"))
    elif any(h.get("address") != le_to_address(hash_to_le(h["hash"])) for h in data["holders"]):
        checks.append(Check("holders", False, "an address in the file does not match its script hash"))
    elif digest != data.get("digest"):
        checks.append(Check("holders", False, f"digest in the file is wrong; the proven map gives {digest}"))
    else:
        checks.append(Check("holders", True, f"{len(rows):,} holder(s) in the file = the proven map, digest {digest}"))
    total, supply = sum(b for _h, b in rows), data["token"].get("total_supply")
    checks.append(Check("supply", None if supply is not None and int(supply) == total else False, (
        f"sum {total} = totalSupply() {supply} as the node's VM answered at creation (not re-provable offline)"
        if supply is not None and int(supply) == total else f"sum {total} != recorded totalSupply() {supply}")))

    # 6. optional: the signed root is the one your own node has for this block
    if rpc is not None:
        theirs = rpc.call("getstateroot", [height]).get("roothash")
        checks.append(Check("node", theirs == root, (
            f"your node has the same root for block {height:,}" if theirs == root else
            f"your node has root {theirs} for block {height:,}, not {root}")))
    return checks
