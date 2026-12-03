"""Check that a set of storage items is exactly what a state root commits to under a key prefix.

Neo N3 keeps all contract storage in one Merkle Patricia Trie (MPT) keyed by nibbles of
`contract id (int32 LE) + storage key`; the state root is the hash of its root node. All items
under one prefix sit below one node of that trie. So: take the path from the root down to that
node from a `getproof` answer (every node on it is checked by hash), rebuild the subtrie from the
items read with `findstates`, and compare its hash with the hash the path points to. If they are
equal, the items are complete and unaltered: none missing, none added, every value exact.

Node encoding (Neo.Cryptography.MPTTrie, same in NeoGo): type byte, then
  branch 0x00: 17 children (16 nibbles + value slot), each 0x03 + hash or 0x04 for empty
  extension 0x01: var-bytes key (one nibble per byte), child as 0x03 + hash
  leaf 0x02: var-bytes value
and a node's hash is sha256(sha256(encoding)).
"""

from __future__ import annotations

import hashlib
from typing import Sequence

from .codec import DecodeError, _varint

BRANCH, EXTENSION, LEAF, HASH, EMPTY = 0, 1, 2, 3, 4


class ProofError(ValueError):
    pass


def _h(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def _var(b: bytes) -> bytes:
    n = len(b)
    if n < 0xFD:
        return bytes([n]) + b
    if n <= 0xFFFF:
        return b"\xfd" + n.to_bytes(2, "little") + b
    return b"\xfe" + n.to_bytes(4, "little") + b


def nibbles(b: bytes) -> bytes:
    return bytes(x for c in b for x in (c >> 4, c & 15))


def parse_proof(raw: bytes) -> tuple[bytes, dict[bytes, bytes]]:
    """A getproof / findstates proof: var-bytes key, then var-array of var-bytes nodes. -> (key, {hash: node})."""
    try:
        n, i = _varint(raw, 0)
        key, i = raw[i : i + n], i + n
        count, i = _varint(raw, i)
        nodes = {}
        for _ in range(count):
            n, i = _varint(raw, i)
            node = raw[i : i + n]
            if len(node) != n:
                raise DecodeError("truncated node")
            i += n
            nodes[_h(node)] = node
    except DecodeError as exc:
        raise ProofError(f"malformed proof: {exc}") from None
    return key, nodes


def _decode(node: bytes) -> tuple[int, object]:
    """-> (BRANCH, [17 child hashes or None]) | (EXTENSION, (nibbles, child hash)) | (LEAF, value)."""
    try:
        t, i = node[0], 1
        if t == BRANCH:
            kids: list[bytes | None] = []
            for _ in range(17):
                if node[i] == EMPTY:
                    kids.append(None)
                    i += 1
                elif node[i] == HASH:
                    kids.append(node[i + 1 : i + 33])
                    i += 33
                else:
                    raise ProofError("branch child is not a hash")
            return BRANCH, kids
        if t == EXTENSION:
            n, i = _varint(node, i)
            key = node[i : i + n]
            if node[i + n] != HASH:
                raise ProofError("extension child is not a hash")
            return EXTENSION, (key, node[i + n + 1 : i + n + 33])
        if t == LEAF:
            n, i = _varint(node, i)
            return LEAF, node[i : i + n]
    except (IndexError, DecodeError):
        pass
    raise ProofError(f"cannot decode trie node of type {node[:1].hex()}")


def subtrie_ref(root: bytes, path: bytes, nodes: dict[bytes, bytes]) -> tuple[int, bytes | None]:
    """Walk from the root along `path` (nibbles) using proof nodes.

    Returns (depth, hash): the hash of the node that holds every key starting with `path`,
    and the nibble depth it sits at (<= len(path); less when an extension spans the end of `path`).
    hash is None when the trie has no key with that prefix.
    """
    ref, d = root, 0
    while d < len(path):
        if ref not in nodes:
            raise ProofError(f"proof is missing the trie node at depth {d}")
        t, body = _decode(nodes[ref])
        if t == BRANCH:
            ref, d = body[path[d]], d + 1  # type: ignore[index]
            if ref is None:
                return d, None
        elif t == EXTENSION:
            key, nxt = body  # type: ignore[misc]
            rest = path[d:]
            if key[: len(rest)] == rest[: len(key)]:
                if len(key) >= len(rest):
                    return d, ref  # the extension covers the rest of the prefix
                ref, d = nxt, d + len(key)
            else:
                return d, None
        else:  # a leaf above the prefix end: no key continues past it
            return d, None
    return d, ref


def subtrie_hash(items: Sequence[tuple[bytes, bytes]], nodes: dict[bytes, bytes] | None = None) -> bytes | None:
    """Hash of the canonical MPT holding (nibble path, value) items; None for no items.

    If `nodes` is given, every node's encoding is stored in it by hash (to serve proofs in tests).
    """
    if not items:
        return None
    return _build(sorted(items), 0, nodes)


def _node(enc: bytes, nodes: dict[bytes, bytes] | None) -> bytes:
    h = _h(enc)
    if nodes is not None:
        nodes[h] = enc
    return h


def _build(items: Sequence[tuple[bytes, bytes]], d: int, nodes: dict[bytes, bytes] | None) -> bytes:
    first = items[0][0]
    if len(items) == 1:
        leaf = _node(bytes([LEAF]) + _var(items[0][1]), nodes)
        if len(first) == d:
            return leaf
        return _node(bytes([EXTENSION]) + _var(first[d:]) + bytes([HASH]) + leaf, nodes)
    last = items[-1][0]  # sorted: the common prefix of all is that of the first and the last
    cp = 0
    while d + cp < len(first) and d + cp < len(last) and first[d + cp] == last[d + cp]:
        cp += 1
    if cp:
        child = _build(items, d + cp, nodes)
        return _node(bytes([EXTENSION]) + _var(first[d : d + cp]) + bytes([HASH]) + child, nodes)
    kids: list[bytes | None] = [None] * 17
    i = 0
    if len(first) == d:  # a key that ends here goes in the value slot
        kids[16] = _node(bytes([LEAF]) + _var(items[0][1]), nodes)
        i = 1
    while i < len(items):
        nib = items[i][0][d]
        j = i
        while j < len(items) and items[j][0][d] == nib:
            j += 1
        kids[nib] = _build(items[i:j], d + 1, nodes)
        i = j
    return _node(bytes([BRANCH]) + b"".join(b"\x04" if k is None else b"\x03" + k for k in kids), nodes)


def check_prefix(
    root_hex: str,
    contract_id: int,
    prefix: bytes,
    items: Sequence[tuple[bytes, bytes]],
    proof: bytes | None,
) -> None:
    """Raise ProofError unless `items` (storage key -> value, keys without the contract id) are exactly
    the storage of contract `contract_id` under `prefix` at state root `root_hex`.

    `proof` is a getproof answer for any key under the prefix (it supplies the path from the root).
    """
    root = bytes.fromhex(root_hex[2:] if root_hex.startswith("0x") else root_hex)[::-1]
    cid = contract_id.to_bytes(4, "little", signed=True)
    full = nibbles(cid + prefix)
    if proof is None:
        raise ProofError("no proof to check against")
    key, nodes = parse_proof(proof)
    if not key.startswith(cid + prefix):
        raise ProofError("the proof is for a key outside the prefix")
    if root not in nodes:
        raise ProofError("the proof does not start at this state root")
    depth, want = subtrie_ref(root, full, nodes)
    for k, _v in items:
        if not k.startswith(prefix):
            raise ProofError(f"item 0x{k.hex()} is not under prefix 0x{prefix.hex()}")
    cut = full[:depth]
    got = subtrie_hash([(nibbles(cid + k)[depth:], v) for k, v in items])
    if got != want:
        raise ProofError(
            f"the {len(items):,} item(s) read do not hash to the state root's node at prefix 0x{prefix.hex()} "
            f"(depth {len(cut)} nibbles): the node returned incomplete or altered storage"
        )
