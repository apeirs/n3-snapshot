"""Cross-check n3-snapshot against independent holder data, token by token.

For every token in verify/tokens.json (or every NEP-17/NEP-11 contract deployed at the block, with --all):

1. n3-snapshot at block H on NeoGo nodes (storage read + Merkle proof + totalSupply/balanceOf checks).
2. The same snapshot on neo-cli nodes (no historic invocation there): the digest must be identical.
3. Independent holder data: neo-cli's TokensTracker plugin (`getnep17balances` / `getnep11balances`), which
   tracks balances from Transfer notifications, not from contract storage. It is queried for an address set U:
   every holder n3-snapshot found for any token in the run, plus a seeded random sample of GAS holders and every
   NEO holder (addresses chosen independently of the token being checked). The tracker reports current balances,
   so every difference is re-checked with balanceOf() at H (NeoGo invokefunctionhistoric) and classified.

Usage (writes JSON results and prints a Markdown table):
  PYTHONPATH=src python verify/compare.py --height H --out reports/data/verification.json
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from n3snapshot.codec import address_to_le, as_int, hash_to_le, le_to_address
from n3snapshot.rpc import Rpc, RpcError
from n3snapshot.snapshot import GAS_TOKEN, NEO_TOKEN, SnapshotError, _h160, contract_hashes, historic, root_at, take

NEOGO = [f"https://mainnet{i}.neo.coz.io:443" for i in (1, 2, 3, 4, 5)]
NEOCLI = [f"http://seed{i}.neo.org:10332" for i in (1, 2, 3, 4, 5)]
HERE = os.path.dirname(os.path.abspath(__file__))


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def snapshot(rpc: Any, token: str, height: int) -> dict[str, Any]:
    t0 = time.time()
    try:
        s = take(rpc, token, height=height, mark_contracts=False, spot_checks=20)
    except (SnapshotError, RpcError) as exc:
        return {"outcome": "refused", "error": str(exc), "seconds": round(time.time() - t0, 1)}
    return {
        "outcome": "complete" if s.ok() else "check failed",
        "name": s.token.name, "symbol": s.token.symbol, "standard": s.token.kind, "decimals": s.token.decimals,
        "layout": s.layout.describe(), "holders": len(s.holders), "sum": str(s.total),
        "total_supply": None if s.token.total_supply is None else str(s.token.total_supply),
        "digest": s.digest(), "checks": [[c.name, c.ok, c.detail] for c in s.checks],
        "balances": {h.address: h.balance for h in s.holders}, "seconds": round(time.time() - t0, 1),
    }


def tracker(cli: Rpc, addresses: list[str]) -> tuple[dict[str, dict[str, tuple[int, int]]], int]:
    """{token hash: {address: (amount, lastupdatedblock)}} from neo-cli TokensTracker, and the tip it was read at."""
    out: dict[str, dict[str, tuple[int, int]]] = {}
    tip = int(cli.call("getblockcount")) - 1
    lanes = max(1, cli.lanes)

    def lane(job: tuple[int, str, list[str]]) -> tuple[list[str], list[Any]]:
        i, method, chunk = job
        res = cli.batch([(method, [a]) for a in chunk], i % lanes)
        time.sleep(0.2)  # one request stream per seed node, with a pause
        return chunk, res

    for method in ("getnep17balances", "getnep11balances"):
        jobs = [(n, method, addresses[i : i + 40]) for n, i in enumerate(range(0, len(addresses), 40))]
        with ThreadPoolExecutor(max_workers=lanes) as pool:
            done = list(pool.map(lane, jobs))
        for chunk, res in done:
            for a, r in zip(chunk, res):
                if isinstance(r, RpcError):
                    raise SystemExit(f"{method} {a}: {r}")
                for b in r.get("balance") or []:
                    if "tokens" in b:  # NEP-11: per token id
                        amt = sum(int(t["amount"]) for t in b["tokens"])
                        last = max((int(t["lastupdatedblock"]) for t in b["tokens"]), default=0)
                    else:
                        amt, last = int(b["amount"]), int(b["lastupdatedblock"])
                    out.setdefault(b["assethash"], {})[a] = (amt, last)
        log(f"  tracker {method}: {len(addresses):,} addresses")
    return out, tip


ZERO = "NKuyBkoGdZZSLyPbJEetheRhMjeznFZszf"  # script hash 0x00…00; TokensTracker does not track it


def settle(neogo: Rpc, token: str, height: int, tip: int, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Classify each difference with balanceOf at H and at the block the tracker's figure is from."""
    for x in rows:
        x["tracker_at"] = x["tracker_block"] if x["tracker_block"] > 0 else tip
    at_h = historic(neogo, height, [(token, "balanceOf", [_h160(address_to_le(x["address"]))]) for x in rows])
    at_t = [historic(neogo, x["tracker_at"], [(token, "balanceOf", [_h160(address_to_le(x["address"]))])])[0]
            for x in rows]
    kinds: dict[str, int] = {}
    for x, bh, bt in zip(rows, at_h, at_t):
        bh = None if isinstance(bh, RpcError) else as_int(bh)
        bt = None if isinstance(bt, RpcError) else as_int(bt)
        x["balanceOf_H"], x["balanceOf_tracker_block"] = (None if bh is None else str(bh)), (None if bt is None else str(bt))
        if bh != int(x["n3snapshot"]):
            kind = "n3-snapshot wrong at H"
        elif x["tracker_block"] > height and int(x["tracker"]) == bt:
            kind = "moved after H (tracker is newer, equals balanceOf at its block)"
        elif x["address"] == ZERO:
            kind = "zero address (not tracked by TokensTracker; balanceOf agrees with n3-snapshot)"
        elif x["tracker_block"] == 0 and bt == bh:
            kind = "no tracker entry (balanceOf agrees with n3-snapshot)"
        else:
            kind = "unexplained"
        x["kind"] = kind
        kinds[kind] = kinds.get(kind, 0) + 1
    return kinds


def classify(neogo: Rpc, token: str, height: int, ours: dict[str, int], trk: dict[str, tuple[int, int]],
             universe: set[str], tip: int) -> dict[str, Any]:
    """Compare on the address set U; every difference is settled with balanceOf (see settle)."""
    diff = sorted(a for a in universe if ours.get(a, 0) != trk.get(a, (0, 0))[0])
    rows = [{"address": a, "n3snapshot": str(ours.get(a, 0)), "tracker": str(trk.get(a, (0, 0))[0]),
             "tracker_block": trk.get(a, (0, 0))[1]} for a in diff]
    kinds = settle(neogo, token, height, tip, rows) if rows else {}
    in_u = sum(1 for a in universe if ours.get(a, 0) or trk.get(a, (0, 0))[0])
    return {"compared": in_u, "equal": in_u - len(diff), "differences": rows, "kinds": kinds}


def table(results: dict[str, Any]) -> str:
    """Markdown summary of a results file."""
    rows = ["| token | compiler | outcome (NeoGo) | holders | layout | neo-cli digest | tracker: compared / equal | differences |",
            "|---|---|---|---|---|---|---|---|"]
    for r in results["tokens"]:
        g, c, t = r["neogo"], r.get("neocli") or {}, r.get("tracker") or {}
        same = "" if not c else ("same" if c.get("digest") == g.get("digest") else f"{c.get('outcome')}: {c.get('error') or 'differs'}")
        kinds = ", ".join(f"{n} {k}" for k, n in sorted(t.get("kinds", {}).items())) or ("none" if t else "")
        rows.append(f"| {r['label']} `{r['hash'][:10]}…` | {r['compiler']} | {g['outcome']} | {g.get('holders', '')} | "
                    f"{g.get('layout', g.get('error', '')[:80])} | {same} | "
                    f"{'' if not t else str(t['compared']) + ' / ' + str(t['equal'])} | {kinds} |")
    return "\n".join(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--height", type=int, required=True)
    ap.add_argument("--tokens", default=os.path.join(HERE, "tokens.json"))
    ap.add_argument("--all", action="store_true", help="every NEP-17/NEP-11 contract deployed at the block")
    ap.add_argument("--gas-sample", type=int, default=2000)
    ap.add_argument("--no-cli", action="store_true", help="skip the neo-cli digest and tracker comparisons")
    ap.add_argument("--out", required=True)
    ap.add_argument("--table", action="store_true", help="only print the Markdown summary of --out")
    ap.add_argument("--reclassify", action="store_true", help="re-settle the differences recorded in --out")
    args = ap.parse_args()
    if args.reclassify:  # settle the recorded differences again, without querying the tracker
        with open(args.out, encoding="utf-8") as fh:
            results = json.load(fh)
        neogo = Rpc(NEOGO, timeout=90)
        for r in results["tokens"]:
            t = r.get("tracker")
            if t and t["differences"]:
                t["kinds"] = settle(neogo, r["hash"], results["height"], results["tracker"]["tip"], t["differences"])
                log(f"  {r['label']}: {t['kinds']}")
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=1)
        args.table = True
    if args.table:
        with open(args.out, encoding="utf-8") as fh:
            print(table(json.load(fh)))
        return 0
    neogo = Rpc(NEOGO, timeout=90)
    cli = Rpc(NEOCLI, timeout=90)
    if args.all:
        root = root_at(neogo, args.height)["roothash"]
        hashes, _n = contract_hashes(neogo, root)
        states = neogo.batch([("getcontractstate", ["0x" + h[::-1].hex()]) for h in sorted(hashes)])
        tokens = []
        for st in states:
            if isinstance(st, RpcError):
                continue
            std = (st.get("manifest") or {}).get("supportedstandards") or []
            if any(x in ("NEP-17", "NEP-11") for x in std) or st["hash"] in (NEO_TOKEN, GAS_TOKEN):
                tokens.append({"hash": st["hash"], "label": st["manifest"]["name"],
                               "compiler": (st.get("nef") or {}).get("compiler", "?")})
    else:
        with open(args.tokens, encoding="utf-8") as fh:
            tokens = json.load(fh)
    results: dict[str, Any] = {"height": args.height, "tokens": []}
    if os.path.exists(args.out):
        with open(args.out, encoding="utf-8") as fh:
            results = json.load(fh)
    done = {r["hash"] for r in results["tokens"]}
    for t in tokens:
        if t["hash"] in done:
            continue
        log(f"{t['label']} {t['hash']}")
        r = {**t, "neogo": snapshot(neogo, t["hash"], args.height)}
        if not args.no_cli and r["neogo"]["outcome"] != "refused":
            c = snapshot(cli, t["hash"], args.height)
            r["neocli"] = {k: c.get(k) for k in ("outcome", "error", "holders", "digest", "checks", "seconds")}
        log(f"  -> {r['neogo']['outcome']} {r['neogo'].get('holders', r['neogo'].get('error', ''))}")
        results["tokens"].append(r)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=1)
    if not args.no_cli and not results.get("tracker"):
        neo = next((r for r in results["tokens"] if r["hash"] == NEO_TOKEN), None)
        gas = next((r for r in results["tokens"] if r["hash"] == GAS_TOKEN), None)
        universe: set[str] = set()
        for r in results["tokens"]:
            if r["hash"] not in (NEO_TOKEN, GAS_TOKEN) and r["neogo"].get("balances"):
                universe |= set(r["neogo"]["balances"])
        if neo:
            universe |= set(neo["neogo"]["balances"])
        if gas:
            pool = sorted(gas["neogo"]["balances"])
            universe |= set(random.Random(args.height).sample(pool, min(args.gas_sample, len(pool))))
        addrs = sorted(universe)
        log(f"tracker: {len(addrs):,} addresses")
        trk, tip = tracker(cli, addrs)
        results["tracker"] = {"addresses": len(addrs), "tip": tip}
        for r in results["tokens"]:
            if r["neogo"]["outcome"] == "refused":
                continue
            r["tracker"] = classify(neogo, r["hash"], args.height, r["neogo"]["balances"], trk.get(r["hash"], {}),
                                    set(addrs), tip)
            log(f"  {r['label']}: {r['tracker']['compared']} compared, kinds {r['tracker']['kinds']}")
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(results, fh, indent=1)
    print(table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
