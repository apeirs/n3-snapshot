"""Holder snapshots for NEP-17 and NEP-11 tokens at any block height, from contract storage.

How it works
------------
1. Take the state root of block H (`getstateroot`). Every storage item of every
   contract at H is committed to by that root.
2. Read the token's storage at that root (`findstates`, 100 items per page; large
   key spaces are split into 256 shards and fetched in JSON-RPC batches).
3. Find which storage map holds the balances: candidate maps are key families
   `PREFIX + 20-byte account` (PREFIX may be empty). For each candidate, a few accounts
   are checked with `balanceOf` run against the same block (`invokefunctionhistoric`,
   NeoGo). The map whose values match is the balance map. neo-cli has no historic
   invocation: there the match is made at the chain tip and totalSupply is read from
   the token's own storage at H (see `StorageOnly`).
4. Read the whole balance map, then check it against the state root: the map is rebuilt
   as a Merkle Patricia subtrie and its hash must equal the root's node for that prefix
   (path from `getproof`), so no entry can be missing, added or altered. The balances must
   also add up to `totalSupply()` at H, and a seeded random sample of holders is re-checked
   with `balanceOf` at H.
5. A list is reported complete only if the storage proof holds AND the balances add up to
   the total supply at H. Anything else is a failed check, never a silent partial list.

Nothing here signs or sends a transaction.
"""

from __future__ import annotations

import hashlib
import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

from .codec import (
    DecodeError,
    as_int,
    as_text,
    b64d,
    b64e,
    deserialize,
    format_amount,
    hash_to_le,
    int_from_le,
    le_to_address,
    le_to_hash,
    stack_value,
)
from .mpt import ProofError, check_prefix
from .rootsig import check_state_root
from .rpc import RpcError

CONTRACT_MANAGEMENT = "0xfffdc93764dbaddd97c48f252a53ea4643faa3fd"
NEO_TOKEN = "0xef4073a0f2b305a38ec4050e4d3d28bc40ea63f5"
GAS_TOKEN = "0xd2a4cff31913016155e38e474a2c06d08be276cf"

NATIVE = {
    "0xfffdc93764dbaddd97c48f252a53ea4643faa3fd": "ContractManagement",
    "0xacce6fd80d44e1796aa0c2c625e9e4e0ce39efc0": "StdLib",
    "0x726cb6e0cd8628a1350a611384688911ab75f51b": "CryptoLib",
    "0xda65b600f7124ce6c79950c1772a36403104f2be": "LedgerContract",
    NEO_TOKEN: "NeoToken",
    GAS_TOKEN: "GasToken",
    "0xcc5e4edd9f5f8dba8bb65734541df7a1c081c67b": "PolicyContract",
    "0x49cf4e5378ffcd4dec034fd98a174c5491e395e2": "RoleManagement",
    "0xfe924b7cfe89ddd271abaf7210a80a7e11178758": "OracleContract",
    "0xc1e14f19c3e60d0b9244d06dd7ba9b113135ec3b": "Notary",
}
ALIASES = {"neo": NEO_TOKEN, "gas": GAS_TOKEN, "neotoken": NEO_TOKEN, "gastoken": GAS_TOKEN}

CONTRACT_HASH_PREFIX = b"\x0c"  # ContractManagement: Prefix_ContractHash + id (BE) -> UInt160
PAGE = 100  # findstates page size on NeoGo/neo-cli defaults
MAX_CANDIDATES = 12  # key families tried before giving up on layout detection
SAMPLES_PER_CANDIDATE = 4
WORKERS = 5  # parallel HTTP batches, one per endpoint
HISTORIC_BATCH = 4  # invokefunctionhistoric calls per HTTP request
STORAGE_BATCH = 16  # findstates pages per HTTP request (cold pages cost the node ~0.5 s each)


class SnapshotError(Exception):
    pass


Progress = Callable[[str], None]


def _quiet(_msg: str) -> None:
    pass


# -- data ------------------------------------------------------------------------
@dataclass
class Token:
    hash: str
    name: str
    standards: list[str]
    symbol: str = "?"
    decimals: int = 0
    total_supply: int | None = None
    supply_source: str = "totalSupply()"

    @property
    def kind(self) -> str:
        if "NEP-17" in self.standards or self.hash in (NEO_TOKEN, GAS_TOKEN):
            return "NEP-17"
        if "NEP-11" in self.standards:
            return "NEP-11"
        return "?"


@dataclass
class Layout:
    prefix: bytes
    decoder: str  # "int" or "struct:N"
    checked: int  # accounts confirmed with balanceOf during detection

    def describe(self) -> str:
        return f"prefix {'0x' + self.prefix.hex() if self.prefix else '(none)'} + account, value {self.decoder}"

    def as_dict(self) -> dict[str, Any]:
        return {"prefix": self.prefix.hex(), "decoder": self.decoder, "checked": self.checked}


@dataclass
class Holder:
    le: bytes  # account script hash as stored (little-endian)
    balance: int
    extra: dict[str, Any] = field(default_factory=dict)
    is_contract: bool = False
    contract_name: str | None = None

    @property
    def hash(self) -> str:
        return le_to_hash(self.le)

    @property
    def address(self) -> str:
        return le_to_address(self.le)


@dataclass
class Check:
    name: str
    ok: bool | None  # None = not applicable / informational
    detail: str


@dataclass
class Snapshot:
    network: str
    height: int
    block_hash: str
    block_time: int
    state_root: str
    root_signed: bool  # witness present and verified against the designated state validators
    token: Token
    layout: Layout
    holders: list[Holder]
    zero_entries: int
    storage_reads: int
    checks: list[Check] = field(default_factory=list)
    root_check: str = ""
    proof: Check | None = None
    evidence: dict[str, Any] | None = None  # raw balance map, its Merkle path and the root, for proof files

    @property
    def total(self) -> int:
        return sum(h.balance for h in self.holders)

    def ok(self) -> bool:
        """Every check passed and the two completeness checks (supply, storage proof) actually ran."""
        by = {c.name: c.ok for c in self.checks}
        return all(c.ok is not False for c in self.checks) and by.get("supply") is True and (
            by.get("storage proof") is True or (not self.holders and by.get("storage proof") is None))

    def digest(self) -> str:
        """sha256 over 'hash,balance' lines in holder order: equal digests = identical snapshots."""
        h = hashlib.sha256()
        for x in sorted(self.holders, key=lambda x: x.le[::-1]):
            h.update(f"{x.hash},{x.balance}\n".encode())
        return h.hexdigest()


# -- RPC helpers ------------------------------------------------------------------------
def resolve(rpc: Any, ref: str) -> dict[str, Any]:
    """Contract state for a hash, a native name, a contract id or an alias (NEO, GAS)."""
    key = ALIASES.get(ref.strip().lower(), ref.strip())
    params: list[Any] = [int(key)] if key.lstrip("-").isdigit() else [key]
    try:
        return rpc.call("getcontractstate", params)
    except RpcError as exc:
        raise SnapshotError(f"unknown contract {ref!r}: {exc}") from None


def chain_tip(rpc: Any) -> tuple[int, int]:
    """(newest block whose state root the node has, newest one whose root the state validators have signed).

    The newest local root is usually not signed yet, so it is not the default: a snapshot there could not be
    checked against the validators' signature.
    """
    st = rpc.call("getstateheight")
    local = int(st["localrootindex"])
    signed = st.get("validatedrootindex")
    signed = int(signed) if signed is not None and int(signed) >= 0 else local
    return local, min(local, signed)


def root_at(rpc: Any, height: int) -> dict[str, Any]:
    try:
        return rpc.call("getstateroot", [height])
    except RpcError as exc:
        raise SnapshotError(f"no state root for block {height}: {exc}") from None


def historic(rpc: Any, height: int, calls: Sequence[tuple[str, str, list[Any]]]) -> list[Any]:
    """Run read-only calls against the state after block `height`; returns stack values or RpcError.

    Historic invocations can take seconds each on some nodes (testnet), so they go in small batches,
    spread over the endpoints, to stay well inside the HTTP timeout.
    """
    reqs = [("invokefunctionhistoric", [height, c, m, a]) for c, m, a in calls]
    chunks = [reqs[i : i + HISTORIC_BATCH] for i in range(0, len(reqs), HISTORIC_BATCH)]
    lanes = max(1, min(WORKERS, getattr(rpc, "lanes", 1)))
    if len(chunks) > 1 and lanes > 1:
        with ThreadPoolExecutor(max_workers=lanes) as pool:
            parts = list(pool.map(lambda ic: rpc.batch(ic[1], ic[0] % lanes), enumerate(chunks)))
    else:
        parts = [rpc.batch(c) for c in chunks]
    res = [r for part in parts for r in part]
    return [_stack(r) for r in res]


METHOD_NOT_FOUND = -32601


def at_tip(rpc: Any, calls: Sequence[tuple[str, str, list[Any]]]) -> tuple[int, list[Any]]:
    """Run read-only calls at the chain tip (`invokefunction`), all against the same block.

    For nodes without historic invocation (neo-cli). The block count is read before and after the batch;
    if a block arrived in between, the batch is run again.
    """
    for _ in range(6):
        b0 = int(rpc.call("getblockcount")) - 1
        res = rpc.batch([("invokefunction", [c, m, a]) for c, m, a in calls])
        if int(rpc.call("getblockcount")) - 1 == b0:
            return b0, [_stack(r) for r in res]
    raise SnapshotError("the chain tip kept moving while calling the contract; try again")


def _stack(r: Any) -> Any:
    if isinstance(r, RpcError):
        return r
    if r.get("state") != "HALT" or not r.get("stack"):
        return RpcError(f"FAULT: {r.get('exception') or 'empty stack'}")
    return stack_value(r["stack"][0])


def exact(rpc: Any, root: str, contract: str, keys: list[bytes]) -> list[bytes | None]:
    """The value of each exact storage key at `root` (None when absent)."""
    res = rpc.batch([("findstates", [root, contract, b64e(k), "", 1]) for k in keys]) if keys else []
    out: list[bytes | None] = []
    for k, r in zip(keys, res):
        if isinstance(r, RpcError):
            raise SnapshotError(f"findstates failed for key 0x{k.hex()}: {r}")
        items = r.get("results") or []
        out.append(b64d(items[0]["value"]) if items and b64d(items[0]["key"]) == k else None)
    return out


def _h160(le: bytes) -> dict[str, str]:
    return {"type": "Hash160", "value": le_to_hash(le)}


class Storage:
    """Reads a contract's storage at one state root, with sharded batch paging."""

    def __init__(self, rpc: Any, root: str, contract: str, progress: Progress = _quiet, workers: int = WORKERS):
        self.rpc = rpc
        self.workers = workers
        self.root = root
        self.contract = contract
        self.progress = progress
        self.pages = 0

    def _pages(self, starts: list[tuple[bytes, str]]) -> list[tuple[list[tuple[bytes, bytes]], bool]]:
        """One findstates page for each (prefix, start-key) pair."""
        reqs = [("findstates", [self.root, self.contract, b64e(p), s, PAGE]) for p, s in starts]
        chunks = [reqs[i : i + STORAGE_BATCH] for i in range(0, len(reqs), STORAGE_BATCH)]
        lanes = max(1, min(self.workers, getattr(self.rpc, "lanes", 1)))
        if len(chunks) > 1 and lanes > 1:
            # Cold storage reads are disk-bound on the node, so spread the batches over the endpoints.
            with ThreadPoolExecutor(max_workers=lanes) as pool:
                parts = list(pool.map(lambda ic: self.rpc.batch(ic[1], ic[0] % lanes), enumerate(chunks)))
        else:
            parts = [self.rpc.batch(c) for c in chunks]
        res = [r for part in parts for r in part]
        self.pages += len(reqs)
        out = []
        for (p, _s), r in zip(starts, res):
            if isinstance(r, RpcError):
                raise SnapshotError(f"findstates failed for prefix 0x{p.hex()}: {r}")
            items = [(b64d(x["key"]), b64d(x["value"])) for x in r.get("results") or []]
            out.append((items, bool(r.get("truncated"))))
        return out

    def first_pages(self, prefixes: list[bytes]) -> dict[bytes, tuple[list[tuple[bytes, bytes]], bool]]:
        res = self._pages([(p, "") for p in prefixes])
        return dict(zip(prefixes, res))

    def sample(self) -> list[tuple[bytes, bytes]]:
        """All storage if it fits one page, else the first page under each first byte."""
        (items, truncated), = self._pages([(b"", "")])
        if not truncated:
            return items
        return [kv for items, _t in self.first_pages([bytes([b]) for b in range(256)]).values() for kv in items]

    def find(self, prefix: bytes, label: str = "") -> list[tuple[bytes, bytes]]:
        """Every (key, value) under prefix. Splits into 256 shards when there is more than one page."""
        (items, truncated), = self._pages([(prefix, "")])
        if not truncated:
            return items
        shards = [prefix + bytes([b]) for b in range(256)]
        cursors: dict[bytes, str] = {p: "" for p in shards}
        # A key equal to the prefix itself (bNEO stores one at 0x01) is in no shard; it sorts first on page one.
        out: list[tuple[bytes, bytes]] = [kv for kv in items if kv[0] == prefix]
        rounds = 0
        while cursors:
            rounds += 1
            order = list(cursors)
            pages = self._pages([(p, cursors[p]) for p in order])
            for p, (items, truncated) in zip(order, pages):
                out.extend(items)
                if truncated and items:
                    cursors[p] = b64e(items[-1][0])
                else:
                    del cursors[p]
            self.progress(f"  {label or 'storage'}: {len(out):,} entries read, {len(cursors)} shard(s) still paging")
        return out


def prove(rpc: Any, root: str, contract: str, contract_id: int, prefix: bytes,
          items: list[tuple[bytes, bytes]]) -> bytes | None:
    """Check that `items` are all of the contract's storage under `prefix` at `root` (see mpt.py).

    Returns the getproof answer used (proven), None = nothing to prove (no items); raises ProofError on a mismatch.
    """
    if not items:
        return None
    try:
        proof = b64d(rpc.call("getproof", [root, contract, b64e(items[0][0])]))
    except RpcError as exc:
        raise ProofError(f"getproof failed: {exc}") from None
    except (TypeError, ValueError, AttributeError):
        raise ProofError("getproof did not answer with a proof") from None
    check_prefix(root, contract_id, prefix, items, proof)
    return proof


# -- layout detection -------------------------------------------------------------------
def _decoders(value: bytes) -> dict[str, int]:
    """All the ways a storage value could hold an integer balance."""
    out: dict[str, int] = {}
    if len(value) <= 32:
        out["int"] = int_from_le(value)
    if value[:1] in (b"\x40", b"\x41"):
        try:
            v = deserialize(value)
        except DecodeError:
            v = None
        if isinstance(v, list):
            for i, x in enumerate(v[:8]):
                if isinstance(x, int) and not isinstance(x, bool):
                    out[f"struct:{i}"] = x
    return out


def decode(value: bytes, decoder: str) -> tuple[int, Any]:
    """Balance (and the decoded struct, if any) for one storage value."""
    if decoder == "int":
        return int_from_le(value), None
    idx = int(decoder.split(":")[1])
    v = deserialize(value)
    return as_int(v[idx]), v


def candidates(items: list[tuple[bytes, bytes]]) -> list[tuple[bytes, list[tuple[bytes, bytes]]]]:
    """Key families PREFIX + 20 bytes (PREFIX 0-8 bytes, may be empty), biggest first."""
    groups: dict[bytes, list[tuple[bytes, bytes]]] = {}
    for k, v in items:
        if 20 <= len(k) <= 28:
            groups.setdefault(k[:-20], []).append((k[-20:], v))
    return sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))


Probe = Callable[[bytes, list[tuple[bytes, bytes]]], tuple[list[Any], list[bytes]]]


def detect_layout(
    rpc: Any,
    height: int,
    contract: str,
    sample: list[tuple[bytes, bytes]],
    progress: Progress = _quiet,
    probe: Probe | None = None,
) -> Layout:
    """Find the map whose values equal balanceOf for a few accounts.

    `probe(prefix, [(account, value)])` returns (balanceOf answers, storage values at the same state);
    the default runs balanceOf at `height` against the sampled values (NeoGo's invokefunctionhistoric).
    """
    if probe is None:
        def probe(_prefix, picks):
            return historic(rpc, height, [(contract, "balanceOf", [_h160(a)]) for a, _v in picks]), [v for _a, v in picks]
    tried = []
    for prefix, members in candidates(sample)[:MAX_CANDIDATES]:
        options = [m for m in members if any(x != 0 for x in _decoders(m[1]).values())]
        picks = (options or members)[:SAMPLES_PER_CANDIDATE]
        if not picks or not any(_decoders(v) for _a, v in picks):
            continue
        got, values = probe(prefix, picks)
        if any(isinstance(g, RpcError) for g in got):
            tried.append(f"0x{prefix.hex()} (balanceOf failed)")
            continue
        want = [as_int(g) for g in got]
        names = set(_decoders(values[0]))
        for v in values[1:]:
            names &= set(_decoders(v))
        for name in sorted(names):
            if all(_decoders(v)[name] == w for v, w in zip(values, want)) and any(want):
                progress(f"  balance map: prefix 0x{prefix.hex()} + account ({name}), {len(picks)} account(s) matched balanceOf")
                return Layout(prefix, name, len(picks))
        tried.append(f"0x{prefix.hex()}")
    raise SnapshotError(
        "unsupported storage layout: no map of PREFIX + 20-byte account -> amount in this contract's storage "
        "matches balanceOf()"
        + (f" (tried key families {', '.join(tried)})" if tried else " (no PREFIX + account keys found)")
        + ". No holder list is printed, because it could not be shown to be complete. If you know the layout, "
        "pass --prefix HEX and --decoder int|struct:N; the supply and storage-proof checks still apply"
    )


# -- the snapshot ------------------------------------------------------------------------
def contract_hashes(rpc: Any, root: str, progress: Progress = _quiet) -> tuple[set[bytes], int]:
    """Every contract deployed at this root (ContractManagement's id -> hash map), plus the natives.

    Also returns the number of map entries proven against the state root (raises ProofError on a mismatch).
    """
    st = Storage(rpc, root, CONTRACT_MANAGEMENT)
    out = {hash_to_le(h) for h in NATIVE}
    items = st.find(CONTRACT_HASH_PREFIX, "contracts")
    if not items:  # the native contracts are always in it
        raise ProofError("the node returned no entry of ContractManagement's id-to-hash map")
    prove(rpc, root, CONTRACT_MANAGEMENT, -1, CONTRACT_HASH_PREFIX, items)
    for k, v in items:
        if len(k) == 5 and len(v) == 20:
            out.add(v)
    progress(f"  {len(out) - len(NATIVE):,} deployed contract(s) at this root, to label contract holders")
    return out, len(items)


def contract_names(rpc: Any, hashes: list[str]) -> dict[str, str]:
    """Manifest names (current state) for a few contract hashes; '?' when destroyed since."""
    names: dict[str, str] = {}
    res = rpc.batch([("getcontractstate", [h]) for h in hashes]) if hashes else []
    for h, r in zip(hashes, res):
        names[h] = NATIVE.get(h) or ("?" if isinstance(r, RpcError) else (r.get("manifest") or {}).get("name", "?"))
    return names


def take(
    rpc: Any,
    ref: str,
    height: int | None = None,
    network: str = "mainnet",
    prefix: bytes | None = None,
    decoder: str | None = None,
    spot_checks: int = 20,
    mark_contracts: bool = True,
    progress: Progress = _quiet,
) -> Snapshot:
    cs = resolve(rpc, ref)
    contract = cs["hash"]
    manifest = cs.get("manifest") or {}
    token = Token(contract, manifest.get("name", "?"), list(manifest.get("supportedstandards") or []))
    if token.kind == "?":
        raise SnapshotError(f"{token.name} ({contract}) does not declare NEP-17 or NEP-11")

    tip, signed_tip = chain_tip(rpc)
    if height is None:
        height = signed_tip
    if height > tip:
        raise SnapshotError(f"block {height} is past the node's latest state root ({tip})")
    sr = root_at(rpc, height)
    root = sr["roothash"]
    header = rpc.call("getblockheader", [height, True])
    progress(f"{token.name} at block {height:,}, state root {root}")

    meta = historic(
        rpc, height, [(contract, "symbol", []), (contract, "decimals", []), (contract, "totalSupply", [])]
    )
    tip_only = all(isinstance(m, RpcError) and m.code == METHOD_NOT_FOUND for m in meta)
    if tip_only:
        progress("  no invokefunctionhistoric on this node (neo-cli): contract calls run at the chain tip, "
                 "the total supply at this block is read from storage")
        _t, meta = at_tip(rpc, [(contract, "symbol", []), (contract, "decimals", [])])
        meta.append(None)
    if isinstance(meta[0], RpcError):
        raise SnapshotError(f"{token.name} did not exist or did not answer at block {height}: {meta[0]}")
    token.symbol = as_text(meta[0])
    if isinstance(meta[1], RpcError):
        raise SnapshotError(f"decimals() of {token.name} did not answer at block {height}, so no amount can be shown: {meta[1]}")
    token.decimals = as_int(meta[1])
    token.total_supply = as_int(meta[2]) if meta[2] is not None and not isinstance(meta[2], RpcError) else None

    st = Storage(rpc, root, contract, progress)
    tip = TipProbe(rpc, contract) if tip_only else None
    if prefix is None:
        if tip:
            sample = Storage(rpc, tip.root(), contract).sample()
            layout = detect_layout(rpc, height, contract, sample, progress, probe=tip.probe)
        else:
            sample = st.sample()
            layout = detect_layout(rpc, height, contract, sample, progress)
    else:
        layout = Layout(prefix, decoder or "int", 0)
        sample = Storage(rpc, tip.root(), contract).sample() if tip else []
    proved: list[str] = []
    if tip:
        token.supply_source, n = tip.stored_supply(st, root, int(cs["id"]), layout, sample, token)
        if n:
            proved.append(n)

    raw = st.find(layout.prefix, "balances")
    proof_error = ""
    balance_proof = None
    try:
        balance_proof = prove(rpc, root, contract, int(cs["id"]), layout.prefix, raw)
        if balance_proof:
            proved.append(f"{len(raw):,} balance entr{'y' if len(raw) == 1 else 'ies'}")
    except ProofError as exc:
        proof_error = f"balance map: {exc}"
    holders: list[Holder] = []
    zero = 0
    for k, v in raw:
        if len(k) != len(layout.prefix) + 20:
            continue
        try:
            bal, struct = decode(v, layout.decoder)
        except (DecodeError, ValueError, IndexError):
            raise SnapshotError(f"value under key 0x{k.hex()} does not decode as {layout.decoder}") from None
        if bal == 0:
            zero += 1
            continue
        h = Holder(k[len(layout.prefix) :], bal)
        if contract == NEO_TOKEN and isinstance(struct, list) and len(struct) > 2:
            vote = struct[2]
            h.extra["vote"] = vote.hex() if isinstance(vote, (bytes, bytearray)) else None
        holders.append(h)
    holders.sort(key=lambda x: (-x.balance, x.le[::-1]))
    progress(f"  {len(holders):,} holder(s) with a balance, {zero} zero entr{'y' if zero == 1 else 'ies'}")

    if mark_contracts and holders:
        try:
            known, n = contract_hashes(rpc, root, progress)
            proved.append(f"{n:,} contract registry entr{'y' if n == 1 else 'ies'}")
        except ProofError as exc:
            raise SnapshotError(f"contract list could not be proven against the state root: {exc}") from None
        flagged = [h for h in holders if h.le in known]
        names = contract_names(rpc, [h.hash for h in flagged])
        for h in flagged:
            h.is_contract = True
            h.contract_name = names.get(h.hash, "?")

    root_ok, root_detail = check_state_root(rpc, sr)
    if root_ok is False:
        raise SnapshotError(f"state root of block {height}: {root_detail}")
    snap = Snapshot(
        network=network,
        height=height,
        block_hash=header["hash"],
        block_time=int(header["time"]),
        state_root=root,
        root_signed=bool(root_ok),
        token=token,
        layout=layout,
        holders=holders,
        zero_entries=zero,
        storage_reads=st.pages,
        root_check=root_detail,
        evidence={"contract_id": int(cs["id"]), "entries": raw, "proof": balance_proof, "state_root": sr},
    )
    if proof_error:
        snap.proof = Check("storage proof", False, proof_error)
    elif proved:
        snap.proof = Check("storage proof", True, " and ".join(proved) + " rebuilt into the state root's Merkle trie: complete and unaltered")
    else:
        snap.proof = Check("storage proof", None, "no storage under the balance prefix")
    snap.checks = verify(rpc, snap, spot_checks if not tip else 0)
    if tip:
        snap.checks.insert(1, Check("balanceOf", None, (
            f"not re-run at block {height:,}: neo-cli has no historic invocation; the balance map was matched "
            f"to balanceOf() at block {tip.height:,}" if prefix is None else
            "not run: neo-cli has no historic invocation and the layout was given with --prefix")))
    return snap


class TipProbe:
    """Layout detection and total supply for nodes without historic invocation (neo-cli).

    balanceOf()/totalSupply() can only run at the chain tip, so they are matched against storage at the tip's
    state root (`at_tip` guarantees all answers belong to one block). The total supply at the snapshot block
    then comes from the storage key that held totalSupply() at the tip, read and Merkle-proven at the snapshot
    root. NeoToken's total supply is a protocol constant and is not stored.
    """

    def __init__(self, rpc: Any, contract: str):
        self.rpc = rpc
        self.contract = contract
        self.height = -1

    def root(self) -> str:
        self.height = int(self.rpc.call("getstateheight")["localrootindex"])
        return root_at(self.rpc, self.height)["roothash"]

    def probe(self, prefix: bytes, picks: list[tuple[bytes, bytes]]) -> tuple[list[Any], list[bytes]]:
        self.height, got = at_tip(self.rpc, [(self.contract, "balanceOf", [_h160(a)]) for a, _v in picks])
        root = root_at(self.rpc, self.height)["roothash"]
        vals = exact(self.rpc, root, self.contract, [prefix + a for a, _v in picks])
        return got, [b"" if v is None else v for v in vals]

    def stored_supply(self, st: Storage, root: str, contract_id: int, layout: Layout,
                      sample: list[tuple[bytes, bytes]], token: Token) -> tuple[str, str]:
        if self.contract == NEO_TOKEN:
            token.total_supply = 100_000_000
            return "NeoToken's fixed total supply", ""
        others = [k for k, _v in sample if len(k) <= 32
                  and not (k.startswith(layout.prefix) and len(k) == len(layout.prefix) + 20)]
        for _ in range(3):
            t, (ts,) = at_tip(self.rpc, [(self.contract, "totalSupply", [])])
            if isinstance(ts, RpcError):
                raise SnapshotError(f"totalSupply() failed at the chain tip: {ts}")
            vals = exact(self.rpc, root_at(self.rpc, t)["roothash"], self.contract, others)
            if int(self.rpc.call("getblockcount")) - 1 == t:
                break
        want = as_int(ts)
        keys = sorted((k for k, v in zip(others, vals) if v is not None and len(v) <= 32 and int_from_le(v) == want),
                      key=lambda k: (len(k), k))
        if not keys or want == 0:
            raise SnapshotError(
                f"no storage key holds totalSupply() = {want} at block {t:,}, so the completeness of a holder list "
                "cannot be checked on a node without historic invocation; use a NeoGo node")
        key = keys[0]
        items = st.find(key, "total supply")
        if not items:
            raise SnapshotError(f"the node returned nothing under the total supply key 0x{key.hex()} at this block, so the "
                                "completeness of a holder list cannot be checked; use a NeoGo node")
        val = dict(items).get(key)
        try:
            prove(self.rpc, root, self.contract, contract_id, key, items)
        except ProofError as exc:
            raise SnapshotError(f"total supply key 0x{key.hex()} could not be proven: {exc}") from None
        token.total_supply = int_from_le(val) if val is not None else 0
        return f"the stored total supply (key 0x{key.hex()}, = totalSupply() at block {t:,})", "1 total supply entry"


def verify(rpc: Any, snap: Snapshot, spot_checks: int) -> list[Check]:
    checks: list[Check] = []
    t = snap.token
    if t.total_supply is None:
        checks.append(Check("supply", False, "totalSupply() did not answer at this block, so the list cannot be shown to be complete"))
    elif snap.total == t.total_supply:
        checks.append(
            Check("supply", True, f"balances add up to {t.supply_source} = {format_amount(t.total_supply, t.decimals)}")
        )
    else:
        diff = t.total_supply - snap.total
        checks.append(
            Check(
                "supply",
                False,
                f"balances add up to {format_amount(snap.total, t.decimals)}, {t.supply_source} says "
                f"{format_amount(t.total_supply, t.decimals)} (difference {format_amount(diff, t.decimals)})",
            )
        )

    if snap.holders and spot_checks > 0:
        rng = random.Random(snap.state_root)  # reproducible: same root, same sample
        k = min(spot_checks, len(snap.holders))
        pick = rng.sample(snap.holders, k)
        got = historic(rpc, snap.height, [(t.hash, "balanceOf", [_h160(h.le)]) for h in pick])
        bad = [
            f"{h.address}: storage {h.balance}, balanceOf {g}"
            for h, g in zip(pick, got)
            if isinstance(g, RpcError) or as_int(g) != h.balance
        ]
        checks.append(
            Check(
                "balanceOf",
                not bad,
                f"{k} random holder(s) re-checked with balanceOf at block {snap.height:,}"
                + (": all match" if not bad else f": {len(bad)} mismatch(es): " + "; ".join(bad[:3])),
            )
        )
    if snap.proof:
        checks.append(snap.proof)
    checks.append(Check("state root", True if snap.root_signed else None, snap.root_check))
    return checks
