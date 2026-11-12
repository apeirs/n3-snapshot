"""NEO governance votes rebuilt bottom-up from every NEO account at a block, then checked against NeoToken."""

from __future__ import annotations

from typing import Any, Callable

from .codec import as_int
from .rpc import RpcError
from .snapshot import NEO_TOKEN, Snapshot, historic


def _key_hex(v: Any) -> str:
    return v.hex() if isinstance(v, (bytes, bytearray)) else str(v)


def tally(rpc: Any, snap: Snapshot, progress: Callable[[str], None] = lambda _m: None) -> dict[str, Any]:
    if snap.token.hash != NEO_TOKEN:
        raise ValueError("votes needs a NEO snapshot")
    per: dict[str, list[int]] = {}
    voters = voted = 0
    for h in snap.holders:
        key = h.extra.get("vote")
        if key:
            voters += 1
            voted += h.balance
            agg = per.setdefault(key, [0, 0])
            agg[0] += h.balance
            agg[1] += 1

    got = historic(rpc, snap.height, [(NEO_TOKEN, "getCandidates", []), (NEO_TOKEN, "getCommittee", [])])
    registered: dict[str, int] = {}
    committee: set[str] = set()
    checks: list[dict[str, Any]] = []
    if isinstance(got[0], RpcError):
        checks.append({"name": "candidates", "ok": None, "detail": f"getCandidates() failed: {got[0]}"})
    else:
        for pair in got[0]:
            registered[_key_hex(pair[0])] = as_int(pair[1])
    if not isinstance(got[1], RpcError):
        committee = {_key_hex(k) for k in got[1]}

    if registered:
        bad = [k for k, v in registered.items() if per.get(k, [0])[0] != v]
        checks.append({
            "name": "candidate votes",
            "ok": not bad,
            "detail": (
                f"account-level sums match getCandidates() for all {len(registered)} registered candidate(s)"
                if not bad
                else f"{len(bad)} candidate(s) differ from getCandidates(), e.g. {bad[0]}: "
                f"accounts {per.get(bad[0], [0])[0]:,} vs contract {registered[bad[0]]:,}"
            ),
        })
    supply = snap.token.total_supply or snap.total
    rows = []
    for key in set(per) | set(registered):
        votes, n = per.get(key, [0, 0])
        rows.append({
            "key": key,
            "votes": votes,
            "voters": n,
            "share_pct": 100 * votes / voted if voted else 0.0,
            "registered": key in registered,
            "committee": key in committee,
        })
    rows.sort(key=lambda r: (-r["votes"], r["key"]))
    return {
        "height": snap.height,
        "state_root": snap.state_root,
        "holders": len(snap.holders),
        "voters": voters,
        "voted": voted,
        "supply": supply,
        "turnout_pct": 100 * voted / supply if supply else 0.0,
        "candidates": rows,
        "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in snap.checks] + checks,
        "ok": all(c.ok is not False for c in snap.checks) and all(c["ok"] is not False for c in checks),
    }
