"""Find the last block at or before a wall-clock time, with batched k-ary search over block headers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from .rpc import RpcError

FANOUT = 32  # headers per round: ~5 rounds for 15M blocks


def parse_time(s: str) -> int:
    """UTC time -> unix milliseconds. Accepts 2026-11-01, 2026-11-01T12:00, 2026-11-01T12:00Z, ISO offsets."""
    s = s.strip()
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError(f"not a time: {s!r} (use e.g. 2026-11-01T00:00Z)") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _times(rpc: Any, heights: list[int]) -> dict[int, int]:
    res = rpc.batch([("getblockheader", [h, True]) for h in heights])
    out = {}
    for h, r in zip(heights, res):
        if isinstance(r, RpcError):
            raise r
        out[h] = int(r["time"])
    return out


def block_at(rpc: Any, when: str, progress: Callable[[str], None] = lambda _m: None) -> tuple[int, int]:
    """(height, block time ms) of the last block with time <= `when`."""
    target = parse_time(when)
    tip = int(rpc.call("getblockcount")) - 1
    lo, hi = 0, tip  # invariant: time(lo) <= target < time(hi), unless the target is past the tip
    t = _times(rpc, [lo, hi])
    if target < t[lo]:
        raise ValueError(f"{when} is before the genesis block")
    if target >= t[hi]:
        return hi, t[hi]
    while hi - lo > 1:
        step = max(1, (hi - lo) // (FANOUT + 1))
        probes = sorted({min(hi - 1, lo + step * i) for i in range(1, FANOUT + 1)} - {lo})
        t.update(_times(rpc, probes))
        for h in probes:
            if t[h] <= target:
                lo = h
            else:
                hi = h
                break
        progress(f"  searching blocks {lo:,}..{hi:,}")
    return lo, t[lo]
