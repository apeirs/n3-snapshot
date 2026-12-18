"""Proof files: a holder snapshot plus everything needed to re-check it later with no node at all.

`holders --proof FILE` writes the snapshot JSON together with
- the state root of block H and the state validators' witness over it,
- RoleManagement's state-validator designations at that root, with their Merkle path,
- ContractManagement's id -> hash entry for the token (natives: their fixed id), with its Merkle path,
- every storage entry under the balance prefix, with the Merkle path to that prefix.

- the storage entry holding the token's total supply, with its Merkle path,
- for a deployed contract, its ContractManagement state (manifest and NEF), with its Merkle path.

`verify FILE` re-checks all of it offline: the signature, which must be the BFT multisig (m = n - (n-1)/3,
canonical script) of the MainNet/TestNet state-validator set built into this tool that is in force at the root's
block (the trust anchor; otherwise `--validators` or `--rpc` must anchor it, or verify fails as NOT ANCHORED);
that those are the keys designated at that root; that the storage belongs to this token; that the entries are
exactly the token's storage under the balance prefix at the signed root; that the balances, decoded with the
file's layout, add up to the integer stored under the supply key (this binds the layout when the key is pinned,
for NEO and GAS, or proven as the key a contract's totalSupply() reads; otherwise it is shown as unproven); and
that every displayed figure (holder list, count, sum, digest, supply, name,
standard) follows from proven data. Symbol and decimals are proven for natives and for contracts whose method
returns a constant; otherwise they are shown as unproven. The block hash and time are not committed to by the
state root: offline they are shown as unproven, `--rpc` compares them with the node.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from .codec import DecodeError, b64d, b64e, deserialize, hash_to_le, int_from_le, le_to_address, le_to_hash
from .mpt import ProofError, check_prefix
from .rootsig import (
    ROLE_MANAGEMENT,
    ROLE_STATE_VALIDATOR,
    check_multisig,
    bft_script,
    parse_invocation,
    parse_verification,
    sign_data,
)
from .snapshot import CONTRACT_HASH_PREFIX, CONTRACT_MANAGEMENT, GAS_TOKEN, NEO_TOKEN, Check, Snapshot, Storage, decode

FORMAT = "n3-snapshot-proof/2"
NATIVE_IDS = {NEO_TOKEN: -5, GAS_TOKEN: -6}
NATIVE_META = {NEO_TOKEN: ("NeoToken", "NEO", 0), GAS_TOKEN: ("GasToken", "GAS", 8)}  # name, symbol, decimals
NATIVE_LAYOUT = ("14", "struct:0")  # FungibleToken Prefix_Account + account -> AccountState [balance, ...]
NATIVE_SUPPLY_KEY = b"\x0b"  # FungibleToken Prefix_TotalSupply
CONTRACT_STATE_PREFIX = b"\x08"  # ContractManagement: Prefix_Contract + hash -> ContractState
ROLE_MANAGEMENT_ID = -8
CONTRACT_MANAGEMENT_ID = -1
NETWORKS = {860833102: "mainnet", 894710606: "testnet"}
# The trust anchor: every StateValidator designation (block it takes effect -> keys) in RoleManagement, read
# 2026-12-15: `findstates` 0x04 at the tip roots lists exactly these (mainnet 1,306 and 7,438,314 at 15,734,644;
# testnet 3,600 at 21,875,886), and `getDesignatedByRole(4, i)` on seed1 / seed1t5 returns no keys at i - 1
# (1,305; 3,599), the old set at 7,438,313 and these keys from i on. A root is anchored only by the latest set
# designated at or below its block; above DESIGNATIONS_READ_TO a newer designation is possible, so verify says so.
DESIGNATIONS_READ_TO = {860833102: 15734644, 894710606: 21875886}
STATE_VALIDATORS = {
    860833102: {
        1306: ["023ccd59ec0fda27844984876ef2d440eca88e45c7401110210f7760cdcc73b5f7",
               "0345e2bbda8d3d9e24d1e9ee61df15d4f435f69a44fe012d86e9cf9377baaa42cd",
               "0392fbd1d809a3c62f7dcde8f25454a1570830a21e4b014b3f362a79baf413e115",
               "039b45040cc529966165ef5dff3d046a4960520ce616ae170e265d669e0e2de7f4"],
        7438314: ["0345e2bbda8d3d9e24d1e9ee61df15d4f435f69a44fe012d86e9cf9377baaa42cd",
                  "0353663d8da8d6c344aade0168c1cfb651db859175a60c48c6bd4000c9e682d0f5",
                  "0392fbd1d809a3c62f7dcde8f25454a1570830a21e4b014b3f362a79baf413e115",
                  "039b45040cc529966165ef5dff3d046a4960520ce616ae170e265d669e0e2de7f4"],
    },
    894710606: {
        3600: ["03401cc4ff2d578a617e084b79c9ebea73963ff3deff7852edc42bc1e9e89f8b9f",
               "0288cad442a877960c76b4f688f4be30f768256d9a3da2492b0180b91243918b4f",
               "039b45040cc529966165ef5dff3d046a4960520ce616ae170e265d669e0e2de7f4",
               "03d2af1d36b16be50c9b2173297535a014a8c1910f59287c5c5dfe86a045cef5d5"],
    },
}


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
    token = snap.token.hash
    st = Storage(rpc, root, token)
    if token in NATIVE_IDS:
        skey = NATIVE_SUPPLY_KEY
    else:
        key = CONTRACT_HASH_PREFIX + cid.to_bytes(4, "big", signed=True)
        out["registry"] = {"key": b64e(key), "proof": rpc.call("getproof", [root, CONTRACT_MANAGEMENT, b64e(key)])}
        ckey = CONTRACT_STATE_PREFIX + hash_to_le(token)
        out["contract_state"] = {"key": b64e(ckey), "value": rpc.call("getstate", [root, CONTRACT_MANAGEMENT, b64e(ckey)]),
                                 "proof": rpc.call("getproof", [root, CONTRACT_MANAGEMENT, b64e(ckey)])}
        bal = bytes.fromhex(out["balances"]["prefix"])
        want = snap.token.total_supply
        keys = sorted((k for k, v in st.sample() if len(v) <= 32 and want and int_from_le(v) == want
                       and not (k.startswith(bal) and len(k) == len(bal) + 20)), key=lambda k: (len(k), k))
        if not keys:
            raise ValueError(f"no storage key holds totalSupply() = {want} at this block, so a proof file cannot "
                             "bind the balance layout; the snapshot itself is still checked online")
        skey = keys[0]
    items = st.find(skey, "total supply")
    out["supply"] = {"key": b64e(skey), "entries": _pairs(items),
                     "proof": rpc.call("getproof", [root, token, b64e(skey)])}
    return out


def _var(b: bytes, i: int) -> tuple[int, int]:
    f = b[i]
    if f < 0xFD:
        return f, i + 1
    n = {0xFD: 2, 0xFE: 4, 0xFF: 8}[f]
    return int.from_bytes(b[i + 1 : i + 1 + n], "little"), i + 1 + n


def nef_script(nef: bytes) -> bytes:
    """The script inside a NEF3 file: magic, compiler[64], source, reserved, tokens, reserved[2], script."""
    if nef[:4] != b"NEF3":
        raise ValueError("not a NEF3 file")
    n, i = _var(nef, 68)
    i += n + 1
    count, i = _var(nef, i)
    for _ in range(count):
        n, i = _var(nef, i + 20)
        i += n + 4
    n, i = _var(nef, i + 2)
    return nef[i : i + n]


def constant_result(script: bytes, offset: int) -> int | bytes | None:
    """What a method returns if its body is a single constant push followed by RET; None otherwise."""
    op, i = script[offset], offset + 1
    if 0x0F <= op <= 0x20:  # PUSHM1, PUSH0..PUSH16
        val, i = op - 0x10, i
    elif op <= 0x03:  # PUSHINT8..PUSHINT64
        n = 1 << op
        val, i = int.from_bytes(script[i : i + n], "little", signed=True), i + n
    elif op == 0x0C:  # PUSHDATA1
        val, i = script[i + 1 : i + 1 + script[i]], i + 1 + script[i]
    else:
        return None
    return val if script[i : i + 1] == b"\x40" else None  # RET


def _syscall(name: str) -> bytes:
    return b"\x41" + hashlib.sha256(name.encode()).digest()[:4]


STORAGE_CONTEXTS = (_syscall("System.Storage.GetContext"), _syscall("System.Storage.GetReadOnlyContext"))
STORAGE_GET = _syscall("System.Storage.Get")
# what may follow Storage.Get and still return the stored integer: null -> 0, CONVERT to Integer, RET
GET_TAILS = (b"\x40", b"\xdb\x21\x40", b"\x4a\xd8\x26\x04\x45\x10\xdb\x21\x40", b"\x4a\xd8\x26\x03\x45\x10\x40")


def storage_get_key(script: bytes, offset: int) -> bytes | None:
    """The key a method reads and returns if its body is `PUSHDATA1 key [CONVERT] GetContext Storage.Get` plus a
    null-to-zero/CONVERT/RET tail (the devpack's `(BigInteger)Storage.Get(ctx, key)`); None for any other body."""
    if script[offset : offset + 1] != b"\x0c":
        return None
    n = script[offset + 1]
    key, i = script[offset + 2 : offset + 2 + n], offset + 2 + n
    if script[i : i + 2] in (b"\xdb\x28", b"\xdb\x30"):  # CONVERT to ByteString/Buffer
        i += 2
    if script[i : i + 5] not in STORAGE_CONTEXTS or script[i + 5 : i + 10] != STORAGE_GET:
        return None
    return key if any(script[i + 10 : i + 10 + len(t)] == t for t in GET_TAILS) else None


def _digest(rows: list[tuple[str, int]]) -> str:
    h = hashlib.sha256()
    for x, b in sorted(rows, key=lambda r: bytes.fromhex(r[0][2:])):
        h.update(f"{x},{b}\n".encode())
    return h.hexdigest()


def check(data: dict[str, Any], rpc: Any = None, validators: list[str] | None = None) -> list[Check]:
    """Every check a proof file supports; with `rpc`, also compare the signed root and block with that node's.

    `validators`: state-validator public keys (hex) from a source you trust, for a network or a designation
    not built in. A missing or malformed field is a failed check, never a crash."""
    p = data.get("proof") or {}
    if p.get("format") != FORMAT:
        raise ValueError(f"not a proof file (expected format {FORMAT}; write one with holders --proof)")
    checks: list[Check] = []
    try:
        _check(data, p, rpc, validators, checks)
    except (KeyError, TypeError, IndexError, ValueError, AttributeError) as exc:
        checks.append(Check("file", False, f"missing or malformed field: {type(exc).__name__}: {exc}"))
    return checks


def _check(data: dict[str, Any], p: dict[str, Any], rpc: Any, validators: list[str] | None, checks: list[Check]) -> None:
    sr, height, token = p["state_root"], int(data["height"]), data["token"]["hash"]
    root, magic = sr["roothash"], int(p["magic"])

    def proven(name: str, cid: int, prefix: bytes, items, proof_b64) -> bool:
        if len({k for k, _v in items}) != len(items):
            checks.append(Check(name, False, "the same storage key is listed twice"))
            return False
        try:
            check_prefix(root, cid, prefix, items, b64d(proof_b64) if proof_b64 else None)
            return True
        except (ProofError, DecodeError, ValueError, IndexError) as exc:
            checks.append(Check(name, False, str(exc)))
            return False

    # 1. the root: signed by the keys in the witness, for this block
    if int(sr["index"]) != height or root != data["state_root"]:
        checks.append(Check("state root", False, "the root in the proof is not the snapshot's block/root"))
        return
    try:
        w = sr["witnesses"][0]
        m, keys = parse_verification(b64d(w["verification"]))
        sigs = parse_invocation(b64d(w["invocation"]))
        bft = b64d(w["verification"]) == bft_script(keys)
    except (IndexError, KeyError, DecodeError, ValueError) as exc:
        checks.append(Check("state root", False, f"no usable witness: {exc}"))
        return
    if not bft:
        checks.append(Check("state root", False, (
            f"the witness is a {m}-of-{len(keys)} script, not the validators' BFT multisig "
            f"({len(keys) - (len(keys) - 1) // 3} of {len(keys)}, keys in canonical order)")))
        return
    if not check_multisig(sign_data(magic, int(sr["version"]), height, root), sigs, m, keys):
        checks.append(Check("state root", False, "the validators' signature does NOT verify for this root"))
        return
    # 2. the trust anchor: those keys are a real state-validator set, not just keys the file names
    net = NETWORKS.get(magic, f"network magic {magic}")
    if data.get("network") != NETWORKS.get(magic, data.get("network")):
        checks.append(Check("state root", False, f"the file says {data.get('network')}, the signed root is {net}'s"))
        return
    mine = sorted(k.hex() for k in keys)
    sets = STATE_VALIDATORS.get(magic, {})
    at = max((i for i in sets if i <= height), default=None)
    retired = [i for i, ks in sets.items() if i != at and sorted(ks) == mine]
    if at is not None and sorted(sets[at]) == mine:
        newer = height > DESIGNATIONS_READ_TO[magic]
        checks.append(Check("anchor", True, (
            f"the signing keys are the {net} state validators designated at block {at:,} (built into n3-snapshot)"
            + (f"; designations are built in up to block {DESIGNATIONS_READ_TO[magic]:,}, --rpc re-checks against "
               "the live ones" if newer else ""))))
    elif validators and sorted(v.lower() for v in validators) == mine:
        checks.append(Check("anchor", True, "the signing keys are the ones given with --validators"))
    elif rpc is not None:
        checks.append(Check("anchor", None, "signing keys not built in; anchored only if your node has the same root (below)"))
    else:
        checks.append(Check("anchor", False, (
            f"NOT ANCHORED: the root is signed by keys the file itself names ({', '.join(k[:10] + '..' for k in mine)}), "
            + (f"the {net} set designated at block {retired[0]:,}, which is not the set in force at block {height:,}"
               if retired else f"which are not the {net} state-validator set in force "
               f"at block {height:,}")
            + "; give --rpc URL or --validators KEYS from a source you trust")))
    # 3. those keys are the state validators RoleManagement designated at that root
    roles = _unpairs(p["designations"]["entries"])
    if not proven("state root", ROLE_MANAGEMENT_ID, bytes([ROLE_STATE_VALIDATOR]), roles, p["designations"]["proof"]):
        return
    best, designated = -1, []
    for k, v in roles:
        idx = int.from_bytes(k[1:], "big") if len(k) == 5 else -1
        if best < idx <= height:
            best, designated = idx, [bytes(x) for x in deserialize(v)]
    if sorted(designated) != sorted(keys):
        checks.append(Check("state root", False, "the signing keys are not the state validators designated at this root"))
        return
    checks.append(Check("state root", True, (
        f"block {height:,}, root {root}: signed by {m} of {len(keys)} state validators, the keys RoleManagement "
        f"designated at block {best:,} under this same root")))

    # 4. the storage is this token's: contract id -> hash from ContractManagement (natives have fixed ids);
    #    name, standard, symbol and decimals from what is proven
    cid, t = int(p["contract_id"]), data["token"]
    if token in NATIVE_IDS:
        if NATIVE_IDS[token] != cid:
            checks.append(Check("contract", False, f"{token} has id {NATIVE_IDS[token]}, not {cid}"))
            return
        name, symbol, decimals = NATIVE_META[token]
        standard = "NEP-17"
        checks.append(Check("contract", True, f"native contract {token}, id {cid}"))
    else:
        key = b64d(p["registry"]["key"])
        if key != CONTRACT_HASH_PREFIX + cid.to_bytes(4, "big", signed=True):
            checks.append(Check("contract", False, "registry key does not belong to this contract id"))
            return
        if not proven("contract", CONTRACT_MANAGEMENT_ID, key, [(key, hash_to_le(token))], p["registry"]["proof"]):
            return
        c = p["contract_state"]
        ckey, cval = b64d(c["key"]), b64d(c["value"])
        if ckey != CONTRACT_STATE_PREFIX + hash_to_le(token):
            checks.append(Check("contract", False, "the contract state in the file is not this token's"))
            return
        if not proven("contract", CONTRACT_MANAGEMENT_ID, ckey, [(ckey, cval)], c["proof"]):
            return
        cs = deserialize(cval, 100_000)
        manifest, script = cs[4], nef_script(cs[3])
        if cs[0] != cid or cs[2] != hash_to_le(token):
            checks.append(Check("contract", False, "the proven contract state has another id or hash"))
            return
        stds = [x.decode() for x in manifest[3]]
        name, standard = manifest[0].decode(), "NEP-17" if "NEP-17" in stds else "NEP-11" if "NEP-11" in stds else "?"
        abi = {mm[0].decode(): int(mm[3]) for mm in manifest[4][0] if not mm[1]}
        read_key = storage_get_key(script, abi["totalSupply"]) if "totalSupply" in abi else None
        sym = constant_result(script, abi["symbol"]) if "symbol" in abi else None
        dec = constant_result(script, abi["decimals"]) if "decimals" in abi else None
        symbol = sym.decode() if isinstance(sym, bytes) else None
        decimals = dec if isinstance(dec, int) else None
        checks.append(Check("contract", True, (
            f"ContractManagement maps id {cid} to {token} at this root, and its manifest and NEF (proven)")))
    claimed = {"name": t["name"], "standard": t["standard"], "symbol": t["symbol"], "decimals": t["decimals"]}
    got = {"name": name, "standard": standard, "symbol": symbol, "decimals": decimals}
    wrong = [f"{k} {claimed[k]!r} (proven {v!r})" for k, v in got.items() if v is not None and claimed[k] != v]
    unproven = [k for k, v in got.items() if v is None]
    if wrong:
        checks.append(Check("token", False, "the file's token fields differ from the proven contract: " + ", ".join(wrong)))
        return
    checks.append(Check("token", True if not unproven else None, (
        f"name, standard{'' if unproven else ', symbol and decimals'} match the proven contract"
        + (f"; {' and '.join(unproven)} come from the node at creation (the method does not return a constant): "
           "shown as unproven" if unproven else ""))))

    # 5. the entries are exactly the token's storage under the balance prefix; the layout is pinned (natives)
    #    or bound by the supply check below
    b = p["balances"]
    if token in NATIVE_IDS and (b["prefix"], b["decoder"]) != NATIVE_LAYOUT:
        checks.append(Check("layout", False, f"{name} balances are prefix 0x{NATIVE_LAYOUT[0]} {NATIVE_LAYOUT[1]}, not "
                                             f"0x{b['prefix']} {b['decoder']}"))
        return
    prefix, decoder = bytes.fromhex(b["prefix"]), b["decoder"]
    entries = _unpairs(b["entries"])
    if not proven("storage proof", cid, prefix, entries, b["proof"]):
        return
    checks.append(Check("storage proof", True, (
        f"{len(entries):,} entries under prefix 0x{prefix.hex()} rebuilt into the signed root's Merkle trie: "
        "complete and unaltered")))

    # 6. the holder list, count, sum and digest in the file follow from those entries
    rows = []
    for k, v in entries:
        if len(k) == len(prefix) + 20:
            try:
                bal = decode(v, decoder)[0]
            except (DecodeError, ValueError, IndexError, TypeError):
                checks.append(Check("layout", False, f"value under key 0x{k.hex()} does not decode as {decoder}"))
                return
            if bal:
                rows.append((le_to_hash(k[len(prefix):]), bal))
    listed, proven_rows = {h["hash"]: int(h["balance"]) for h in data.get("holders") or []}, dict(rows)
    digest, total = _digest(rows), sum(bal for _h, bal in rows)
    if listed != proven_rows or len(listed) != len(data.get("holders") or []):
        bad = sum(1 for h in set(listed) | set(proven_rows) if listed.get(h) != proven_rows.get(h))
        checks.append(Check("holders", False, f"the file's holder list differs from the proven map ({bad} account(s))"))
    elif any(h.get("address") != le_to_address(hash_to_le(h["hash"])) for h in data["holders"]):
        checks.append(Check("holders", False, "an address in the file does not match its script hash"))
    elif digest != data.get("digest"):
        checks.append(Check("holders", False, f"digest in the file is wrong; the proven map gives {digest}"))
    elif int(data["holders_count"]) != len(rows) or int(data["sum"]) != total:
        checks.append(Check("holders", False, (
            f"the file says {data['holders_count']} holders, sum {data['sum']}; the proven map gives {len(rows)}, {total}")))
    else:
        checks.append(Check("holders", True, f"{len(rows):,} holder(s) in the file = the proven map, sum {total}, digest {digest}"))

    # 7. the balances add up to the total supply stored under the same root: this binds the layout
    s = p["supply"]
    skey, sitems = b64d(s["key"]), _unpairs(s["entries"])
    if token in NATIVE_IDS and skey != NATIVE_SUPPLY_KEY:
        checks.append(Check("supply", False, f"{name}'s total supply is key 0x{NATIVE_SUPPLY_KEY.hex()}, not 0x{skey.hex()}"))
        return
    if skey.startswith(prefix) and len(skey) == len(prefix) + 20:
        checks.append(Check("supply", False, "the supply key is inside the balance map"))
        return
    if not proven("supply", cid, skey, sitems, s["proof"]):
        return
    stored = dict(sitems).get(skey)
    supply = int_from_le(stored) if stored is not None and len(stored) <= 32 else None
    if supply is None or supply != total:
        checks.append(Check("supply", False, (
            f"the balances decoded as 0x{prefix.hex()} {decoder} add up to {total}, but the proven stored total supply "
            f"(key 0x{skey.hex()}) is {supply}: wrong layout or incomplete map")))
    elif str(t.get("total_supply")) != str(supply):
        checks.append(Check("supply", False, f"the file's total_supply {t.get('total_supply')} != proven {supply}"))
    else:
        checks.append(Check("supply", True, (
            f"sum {total} = the integer stored under key 0x{skey.hex()} at this root (proven)"
            + (f", {name}'s pinned total supply: the layout 0x{prefix.hex()} {decoder} is the balance map"
               if token in NATIVE_IDS else ""))))
    if token not in NATIVE_IDS:  # natives: the supply key is pinned above
        if read_key is None:
            checks.append(Check("supply key", None, (
                f"unproven: totalSupply()'s code is not a plain storage read, so key 0x{skey.hex()} is the stored "
                "integer the file names as supply; a second map with its own stored total would also pass")))
        elif read_key != skey:
            checks.append(Check("supply key", False, (
                f"totalSupply() reads key 0x{read_key.hex()} (proven NEF), the file binds the layout to 0x{skey.hex()}")))
        else:
            checks.append(Check("supply key", True, (
                f"totalSupply() returns the value stored under key 0x{skey.hex()} (proven NEF): the layout "
                f"0x{prefix.hex()} {decoder} is the balance map")))

    # 8. the block hash and time: the state root does not commit to them
    if rpc is None:
        checks.append(Check("block", None, "block hash and time are from the file: the state root does not commit to "
                                           "them, so they are unproven offline (--rpc compares them)"))
    else:
        hdr = rpc.call("getblockheader", [height, True])
        when = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(int(hdr["time"]) / 1000))
        same = hdr["hash"] == data.get("block_hash") and when == data.get("block_time")
        checks.append(Check("block", same, f"your node has block {height:,} = {hdr['hash']}, {when}"
                                           + ("" if same else f"; the file says {data.get('block_hash')}, {data.get('block_time')}")))
    # 9. optional: the signed root is the one your own node has for this block
    if rpc is not None:
        theirs = rpc.call("getstateroot", [height]).get("roothash")
        checks.append(Check("node", theirs == root, (
            f"your node has the same root for block {height:,}" if theirs == root else
            f"your node has root {theirs} for block {height:,}, not {root}")))
