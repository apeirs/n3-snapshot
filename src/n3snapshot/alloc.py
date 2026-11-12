"""Exact airdrop allocations from a snapshot: integer amounts that add up to the total, no float rounding."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass
class Share:
    address: str
    weight: int  # the holder's balance (pro-rata) or 1 (equal)
    amount: int = 0  # allocated, in the airdropped token's smallest unit


def allocate(entries: Iterable[tuple[str, int]], total: int, mode: str = "prorata", cap: int | None = None) -> list[Share]:
    """Split `total` units over the entries.

    prorata: in proportion to balance; equal: the same for everyone.
    Largest-remainder rounding (Hamilton): every holder gets floor(total * w / W) and the
    leftover units go one each to the largest fractional remainders (ties: larger weight,
    then address), so the result is deterministic and sums exactly to `total`.
    `cap` limits any single amount; what a capped holder cannot take is spread over the rest.
    """
    if total < 0:
        raise ValueError("total must be positive")
    if mode not in ("prorata", "equal"):
        raise ValueError(f"unknown mode {mode!r}")
    shares = [Share(a, (w if mode == "prorata" else 1)) for a, w in entries if w > 0]
    if not shares:
        raise ValueError("no eligible holders")
    if cap is not None and cap * len(shares) < total:
        raise ValueError("cap too low: the total cannot be handed out")

    fixed: dict[str, int] = {}
    while True:
        live = [s for s in shares if s.address not in fixed]
        left = total - sum(fixed.values())
        _split(live, left)
        over = [s for s in live if cap is not None and s.amount > cap]
        if not over:
            break
        for s in over:
            fixed[s.address] = cap  # type: ignore[assignment]
    for s in shares:
        if s.address in fixed:
            s.amount = fixed[s.address]
    assert sum(s.amount for s in shares) == total
    return shares


def _split(shares: list[Share], total: int) -> None:
    w = sum(s.weight for s in shares)
    rema: list[tuple[int, int, str, Share]] = []
    given = 0
    for s in shares:
        q, r = divmod(total * s.weight, w)
        s.amount = q
        given += q
        rema.append((r, s.weight, s.address, s))
    rema.sort(key=lambda t: (-t[0], -t[1], t[2]))
    for i in range(total - given):
        rema[i][3].amount += 1
