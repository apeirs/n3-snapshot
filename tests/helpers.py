"""Shared test helpers: fixture paths and an in-memory fake Neo N3 node."""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Any

from n3snapshot.codec import int_to_le, le_to_hash
from n3snapshot.rpc import ReplayRpc, RpcError

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures")

NEOVERSE = "0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad"  # Neoverse NEP-11, mainnet
HEIGHT = 14831000  # block the Neoverse fixture was recorded at


def replay(name: str) -> ReplayRpc:
    return ReplayRpc.load(os.path.join(FIX, name))


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def acct(i: int) -> bytes:
    """A deterministic 20-byte account (little-endian, as stored)."""
    return hashlib.sha256(i.to_bytes(8, "little")).digest()[:20]


def ser_int(n: int) -> bytes:
    raw = int_to_le(n)
    return b"\x21" + bytes([len(raw)]) + raw


def ser_struct(*ints: int) -> bytes:
    return b"\x41" + bytes([len(ints)]) + b"".join(ser_int(n) for n in ints)


class FakeNode:
    """Answers the RPC methods n3-snapshot uses, from Python dicts. Pages like NeoGo (100 per page)."""

    lanes = 3

    def __init__(self, storage: dict[bytes, bytes], balances: dict[bytes, int], supply: int,
                 standards=("NEP-17",), name="FakeToken", contracts=(), page: int = 100,
                 token: str = "0x" + "ab" * 20):
        self.TOKEN = token
        self.candidates: list[tuple[bytes, int]] = []  # (pubkey, votes) for getCandidates
        self.committee: list[bytes] = []
        self.storage = dict(sorted(storage.items()))
        self.balances = balances
        self.supply = supply
        self.standards = list(standards)
        self.name = name
        self.page = page
        self.contracts = list(contracts)  # little-endian hashes registered in ContractManagement
        self.calls = 0
        self.lie = {}  # account -> wrong balanceOf answer, to test the spot checks

    def _cm_storage(self) -> dict[bytes, bytes]:
        return {b"\x0c" + i.to_bytes(4, "big"): h for i, h in enumerate(self.contracts, 1)}

    def _one(self, method: str, p: list[Any]) -> Any:
        if method == "getcontractstate":
            if p[0] != self.TOKEN:
                if p[0] in [le_to_hash(c) for c in self.contracts]:
                    return {"hash": p[0], "manifest": {"name": "SomePool", "supportedstandards": []}}
                return RpcError("Unknown contract")
            return {"hash": self.TOKEN, "manifest": {"name": self.name, "supportedstandards": self.standards}}
        if method == "getstateheight":
            return {"localrootindex": 1000, "validatedrootindex": 999}
        if method == "getstateroot":
            return {"version": 0, "index": p[0], "roothash": "0x" + "11" * 32, "witnesses": []}
        if method == "getblockheader":
            return {"hash": "0x" + "22" * 32, "index": p[0], "time": 1_700_000_000_000}
        if method == "findstates":
            _root, contract, prefix, start, count = p
            store = self.storage if contract == self.TOKEN else self._cm_storage()
            pre = base64.b64decode(prefix)
            keys = [k for k in store if k.startswith(pre)]
            if start:
                s = base64.b64decode(start)
                keys = [k for k in keys if k > s]
            n = min(count, self.page)
            return {"results": [{"key": b64(k), "value": b64(store[k])} for k in keys[:n]],
                    "truncated": len(keys) > n}
        if method == "invokefunctionhistoric":
            _h, contract, fn, args = p
            if fn == "balanceOf":
                le = bytes.fromhex(args[0]["value"][2:])[::-1]
                v = self.lie.get(le, self.balances.get(le, 0))
                return {"state": "HALT", "stack": [{"type": "Integer", "value": str(v)}]}
            if fn == "totalSupply":
                return {"state": "HALT", "stack": [{"type": "Integer", "value": str(self.supply)}]}
            if fn == "decimals":
                return {"state": "HALT", "stack": [{"type": "Integer", "value": "8"}]}
            if fn == "getCandidates":
                return {"state": "HALT", "stack": [{"type": "Array", "value": [
                    {"type": "Struct", "value": [{"type": "ByteString", "value": b64(k)},
                                                 {"type": "Integer", "value": str(v)}]}
                    for k, v in self.candidates]}]}
            if fn == "getCommittee":
                return {"state": "HALT", "stack": [{"type": "Array", "value": [
                    {"type": "ByteString", "value": b64(k)} for k in self.committee]}]}
            if fn == "symbol":
                return {"state": "HALT", "stack": [{"type": "ByteString", "value": b64(b"FAKE")}]}
            return {"state": "FAULT", "exception": "method not found", "stack": []}
        raise KeyError(method)

    def batch(self, requests, lane: int = 0):
        self.calls += 1
        return [self._one(m, list(p)) for m, p in requests]

    def call(self, method, params=()):
        r = self.batch([(method, params)])[0]
        if isinstance(r, RpcError):
            raise r
        return r
