"""Command line interface: n3-snapshot holders | verify | votes | alloc | diff | height."""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any

from . import __version__, bundle
from .alloc import allocate
from .codec import format_amount, parse_amount, to_hash
from .rpc import RecordingRpc, ReplayRpc, Rpc, RpcError
from .snapshot import NEO_TOKEN, Snapshot, SnapshotError, take
from .timefind import block_at
from .votes import tally

EXIT_OK, EXIT_CHECK_FAILED, EXIT_ERROR = 0, 1, 2


def _when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _rpc(args: argparse.Namespace) -> Any:
    if getattr(args, "replay", None):
        return ReplayRpc.load(args.replay)
    inner = Rpc.for_network(args.network, args.rpc or [], timeout=args.timeout)
    return RecordingRpc(inner) if getattr(args, "record", None) else inner


def _save(rpc: Any, args: argparse.Namespace) -> None:
    if getattr(args, "record", None) and isinstance(rpc, RecordingRpc):
        rpc.save(args.record)


def _height(rpc: Any, args: argparse.Namespace, progress) -> int | None:
    if args.height is not None and args.at:
        raise SnapshotError("use --height or --at, not both")
    if args.at:
        h, t = block_at(rpc, args.at, progress)
        progress(f"last block at or before {args.at}: {h:,} ({_when(t)})")
        return h
    return args.height


# -- output ------------------------------------------------------------------------------
def snapshot_dict(s: Snapshot) -> dict[str, Any]:
    t = s.token
    out: dict[str, Any] = {
        "tool": f"n3-snapshot {__version__}",
        "network": s.network,
        "height": s.height,
        "block_hash": s.block_hash,
        "block_time": _when(s.block_time),
        "state_root": s.state_root,
        "state_root_signed": s.root_signed,
        "state_root_check": s.root_check,
        "token": {
            "hash": t.hash,
            "name": t.name,
            "symbol": t.symbol,
            "standard": t.kind,
            "decimals": t.decimals,
            "total_supply": None if t.total_supply is None else str(t.total_supply),
        },
        "layout": s.layout.as_dict(),
        "complete": s.ok(),
        "holders_count": len(s.holders),
        "sum": str(s.total),
        "digest": s.digest(),
        "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in s.checks],
        "holders": [],
    }
    for h in s.holders:
        row: dict[str, Any] = {
            "address": h.address,
            "hash": h.hash,
            "balance": str(h.balance),
            "amount": format_amount(h.balance, t.decimals),
            "contract": h.contract_name if h.is_contract else None,
        }
        if "vote" in h.extra:
            row["vote"] = h.extra["vote"]
        out["holders"].append(row)
    return out


def write_csv(s: Snapshot, path: str) -> None:
    total = s.total or 1
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        cols = ["rank", "address", "script_hash", "balance_raw", "balance", "share_pct", "contract"]
        if s.token.hash == NEO_TOKEN:
            cols.append("vote")
        w.writerow(cols)
        for i, h in enumerate(s.holders, 1):
            row = [
                i,
                h.address,
                h.hash,
                h.balance,
                format_amount(h.balance, s.token.decimals),
                f"{100 * h.balance / total:.6f}",
                (h.contract_name or "?") if h.is_contract else "",
            ]
            if s.token.hash == NEO_TOKEN:
                row.append(h.extra.get("vote") or "")
            w.writerow(row)


def print_snapshot(s: Snapshot, top: int) -> None:
    t = s.token
    print(f"{t.name} ({t.symbol}, {t.kind}, {t.decimals} decimals)  {t.hash}")
    print(f"  block      {s.height:,}  {_when(s.block_time)}  {s.block_hash}")
    print(f"  state root {s.state_root}  ({'signature verified' if s.root_signed else 'no signature on this node'})")
    print(f"  storage    {s.layout.describe()}")
    contracts = sum(1 for h in s.holders if h.is_contract)
    print(f"  holders    {len(s.holders):,} ({contracts} contract(s)), sum {format_amount(s.total, t.decimals)}")
    print(f"  digest     {s.digest()}")
    print()
    if top and s.holders:
        total = s.total or 1
        width = max([len("balance")] + [len(format_amount(h.balance, t.decimals)) for h in s.holders[:top]])
        print(f"  {'#':>4}  {'address':<34}  {'balance':>{width}}  {'share':>8}")
        for i, h in enumerate(s.holders[:top], 1):
            note = f"  contract: {h.contract_name or '?'}" if h.is_contract else ""
            amt = format_amount(h.balance, t.decimals)
            print(f"  {i:>4}  {h.address:<34}  {amt:>{width}}  {100 * h.balance / total:7.3f}%{note}")
        if len(s.holders) > top:
            print(f"  … {len(s.holders) - top:,} more (use --csv or --json for the full list)")
        print()
    for c in s.checks:
        mark = {True: "ok  ", False: "FAIL", None: "info"}[c.ok]
        print(f"  [{mark}] {c.name}: {c.detail}")
    if not s.ok():
        print()
        print("  NOT COMPLETE: the supply or storage-proof check did not pass, so this list may miss holders "
              "or contain wrong balances. Do not use it for payouts.")


# -- commands ------------------------------------------------------------------------------
def cmd_holders(args: argparse.Namespace) -> int:
    if args.proof and (args.min or args.exclude_contracts):
        raise SnapshotError("--proof covers the whole holder list: filter later with alloc --min-balance / --exclude-contracts")
    rpc = _rpc(args)
    progress = (lambda _m: None) if args.quiet else _stderr
    try:
        height = _height(rpc, args, progress)
        snap = take(
            rpc,
            args.token,
            height=height,
            network=args.network,
            prefix=bytes.fromhex(args.prefix) if args.prefix else None,
            decoder=args.decoder,
            spot_checks=args.spot_checks,
            mark_contracts=not args.no_contracts,
            progress=progress,
        )
    finally:
        _save(rpc, args)
    if args.min:
        floor = parse_amount(args.min, snap.token.decimals)
        snap.holders = [h for h in snap.holders if h.balance >= floor]
    if args.exclude_contracts:
        snap.holders = [h for h in snap.holders if not h.is_contract]
    if not snap.ok() and not args.force and (args.csv or args.json):
        _stderr("not writing --csv/--json: a check failed (see below); --force writes them anyway, marked incomplete")
        args.csv = args.json = args.proof = None
    if args.proof:
        data = snapshot_dict(snap)
        data["proof"] = bundle.build(rpc, snap)
        failed = [c for c in bundle.check(data, rpc) if c.ok is False]
        if failed:
            raise SnapshotError(f"proof file not written, it does not verify: {failed[0].name}: {failed[0].detail}")
        with open(args.proof, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1)
            fh.write("\n")
        progress(f"wrote {args.proof} ({os.path.getsize(args.proof):,} bytes; check it with: n3-snapshot verify {args.proof})")
    if args.csv:
        write_csv(snap, args.csv)
        progress(f"wrote {len(snap.holders):,} rows to {args.csv}")
    if args.json:
        data = snapshot_dict(snap)
        if args.json == "-":
            json.dump(data, sys.stdout, indent=1)
            print()
        else:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
                fh.write("\n")
            progress(f"wrote {args.json}")
    if args.json != "-":
        print_snapshot(snap, args.top)
    return EXIT_OK if snap.ok() else EXIT_CHECK_FAILED


def cmd_verify(args: argparse.Namespace) -> int:
    with open(args.file, encoding="utf-8") as fh:
        data = json.load(fh)
    network = bundle.NETWORKS.get(int((data.get("proof") or {}).get("magic") or 0), args.network)
    rpc = Rpc.for_network(network, args.rpc, timeout=args.timeout) if args.rpc else None
    keys = [k.strip() for k in args.validators.split(",") if k.strip()] if args.validators else None
    checks = bundle.check(data, rpc, keys)
    ok = all(c.ok is not False for c in checks)
    by = {c.name: c.ok for c in checks}
    t = data.get("token") or {}
    if ok:  # every figure printed here was checked; what could not be is marked
        tok, blk = ("" if by.get("token") else "  (symbol/decimals unproven)"), ("" if by.get("block") else "  (unproven)")
        print(f"{t['name']} ({t['symbol']}, {t['standard']})  {t['hash']}  {data['network']}{tok}")
        print(f"  block      {data['height']:,}  {data['block_time']}  {data['block_hash']}{blk}")
        print(f"  holders    {data['holders_count']:,}, sum " + (format_amount(int(data['sum']), t['decimals'])
              if by.get("token") else f"{data['sum']} (raw units; decimals unproven)"))
        print(f"  digest     {data['digest']}")
    else:
        print(f"{args.file}: token {t.get('hash')}, block {data.get('height')}")
    print()
    for c in checks:
        print(f"  [{ {True: 'ok  ', False: 'FAIL', None: 'info'}[c.ok]}] {c.name}: {c.detail}")
    if args.rpc is None:
        print("  [info] node: none asked; add --rpc URL to compare the signed root and block with a node you trust")
    print()
    if not ok:
        print("  NOT VERIFIED: do not use this file for payouts.")
    elif by.get("supply key", True) is None:
        print("  VERIFIED, layout unproven: this holder list is a balance-like map of the token's storage under the state\n"
              "  validators' signed root, adding up to the integer the file names as supply; that totalSupply() reads it\n"
              "  is not proven offline (see supply key).")
    else:
        print("  VERIFIED: this holder list is the token's balance map under the state validators' signed root.")
    return EXIT_OK if ok else EXIT_CHECK_FAILED


def cmd_votes(args: argparse.Namespace) -> int:
    rpc = _rpc(args)
    progress = (lambda _m: None) if args.quiet else _stderr
    try:
        height = _height(rpc, args, progress)
        snap = take(rpc, "NEO", height=height, network=args.network, spot_checks=args.spot_checks,
                    mark_contracts=False, progress=progress)
        result = tally(rpc, snap, progress)
    finally:
        _save(rpc, args)
    if args.json:
        print(json.dumps(result, indent=1))
        return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED
    print(f"NEO votes at block {snap.height:,} ({_when(snap.block_time)}), state root {snap.state_root}")
    print(f"  {result['holders']:,} NEO holders, {result['voters']:,} voting with "
          f"{result['voted']:,} of {result['supply']:,} NEO ({result['turnout_pct']:.2f}%)")
    print()
    print(f"  {'#':>3}  {'candidate (public key)':<66}  {'NEO':>12}  {'voters':>7}  {'share':>7}  status")
    for i, c in enumerate(result["candidates"][: args.top], 1):
        status = "council" if c["committee"] else ("registered" if c["registered"] else "unregistered")
        print(f"  {i:>3}  {c['key']:<66}  {c['votes']:>12,}  {c['voters']:>7,}  {c['share_pct']:6.2f}%  {status}")
    if len(result["candidates"]) > args.top:
        print(f"  … {len(result['candidates']) - args.top} more")
    print()
    for c in result["checks"]:
        mark = {True: "ok  ", False: "FAIL", None: "info"}[c["ok"]]
        print(f"  [{mark}] {c['name']}: {c['detail']}")
    return EXIT_OK if result["ok"] else EXIT_CHECK_FAILED


def _decimals_of(formatted: str, raw: int) -> int | None:
    """A CSV has no header block: recover the token's decimals from one raw vs. formatted balance."""
    frac = formatted.partition(".")[2]
    for d in range(len(frac), 78):
        try:
            if parse_amount(formatted, d) == raw:
                return d
        except ValueError:
            return None
    return None


def _load_holders(path: str) -> tuple[list[tuple[str, int, bool]], dict[str, Any]]:
    """(address, balance, is_contract) rows from a snapshot JSON or CSV."""
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        rows = [(h["address"], int(h["balance"]), bool(h.get("contract"))) for h in data["holders"]]
        return rows, data
    rows = []
    decimals = None
    with open(path, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            raw = int(r["balance_raw"])
            rows.append((r["address"], raw, bool(r.get("contract"))))
            if decimals is None and raw and r.get("balance"):
                decimals = _decimals_of(r["balance"], raw)
    return rows, ({"token": {"decimals": decimals}} if decimals is not None else {})


def _failed(meta: dict[str, Any]) -> list[str]:
    """What makes a loaded snapshot incomplete (a CSV carries no checks: nothing to report)."""
    failed = [c["name"] for c in meta.get("checks") or [] if c.get("ok") is False]
    return failed or (["completeness"] if meta.get("complete") is False else [])


def cmd_alloc(args: argparse.Namespace) -> int:
    rows, meta = _load_holders(args.snapshot)
    failed = _failed(meta)
    if failed and not args.force:
        _stderr(f"error: {args.snapshot} is not a complete snapshot (failed: {', '.join(failed)}); "
                "--force allocates anyway")
        return EXIT_ERROR
    if args.exclude_contracts and meta.get("proof"):
        _stderr(f"error: {args.snapshot} is a proof file and `verify` does not check its `contract` column; "
                "pass your own --exclude FILE instead of --exclude-contracts")
        return EXIT_CHECK_FAILED
    src_dec = (meta.get("token") or {}).get("decimals", 0)
    exclude = set()
    for path in args.exclude or []:
        with open(path, encoding="utf-8") as fh:
            exclude |= {to_hash(x.split("#")[0]) for x in fh if x.split("#")[0].strip()}
    floor = parse_amount(args.min_balance, src_dec) if args.min_balance else 0
    eligible = [
        (a, b)
        for a, b, is_c in rows
        if b >= floor and not (args.exclude_contracts and is_c) and not (exclude and to_hash(a) in exclude)
    ]
    total = parse_amount(args.total, args.decimals)
    cap = parse_amount(args.cap, args.decimals) if args.cap else None
    try:
        shares = allocate(eligible, total, args.mode, cap)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    out = open(args.output, "w", newline="", encoding="utf-8") if args.output else sys.stdout
    try:
        w = csv.writer(out)
        w.writerow(["address", "amount_raw", "amount"])
        for s in sorted(shares, key=lambda s: (-s.amount, s.address)):
            if s.amount:
                w.writerow([s.address, s.amount, format_amount(s.amount, args.decimals)])
    finally:
        if args.output:
            out.close()
    paid = [s for s in shares if s.amount]
    _stderr(
        f"{len(paid):,} recipient(s) of {len(rows):,} holder(s) ({len(rows) - len(eligible):,} excluded), "
        f"total {format_amount(sum(s.amount for s in shares), args.decimals)} exactly"
        + (f", snapshot block {meta['height']:,} digest {meta['digest'][:16]}…" if meta.get("height") else "")
    )
    return EXIT_OK


def cmd_diff(args: argparse.Namespace) -> int:
    a_rows, a = _load_holders(args.a)
    b_rows, b = _load_holders(args.b)
    code = EXIT_OK
    for path, meta in ((args.a, a), (args.b, b)):
        if _failed(meta):
            code = EXIT_CHECK_FAILED
            _stderr(f"NOT COMPLETE: {path} is not a complete snapshot (failed: {', '.join(_failed(meta))}); "
                    "holders missing from it show up below as new or gone")
    dec = (b.get("token") or a.get("token") or {}).get("decimals", 0)
    old = {x[0]: x[1] for x in a_rows}
    new = {x[0]: x[1] for x in b_rows}
    joined = sorted((k for k in new if k not in old), key=lambda k: -new[k])
    left = sorted((k for k in old if k not in new), key=lambda k: -old[k])
    moved = sorted(
        ((k, new[k] - old[k]) for k in new if k in old and new[k] != old[k]), key=lambda kv: -abs(kv[1])
    )
    if args.json:
        print(json.dumps({
            "from": a.get("height"), "to": b.get("height"), "complete": code == EXIT_OK,
            "joined": [{"address": k, "balance": str(new[k])} for k in joined],
            "left": [{"address": k, "balance": str(old[k])} for k in left],
            "changed": [{"address": k, "delta": str(d)} for k, d in moved],
        }, indent=1))
        return code
    label = lambda m: f"block {m['height']:,}" if m.get("height") is not None else "?"  # noqa: E731
    print(f"{label(a)} -> {label(b)}: {len(old):,} -> {len(new):,} holders, "
          f"{len(joined):,} new, {len(left):,} gone, {len(moved):,} changed")
    for title, items in (
        ("new holders", [(k, new[k]) for k in joined]),
        ("gone (balance now 0)", [(k, -old[k]) for k in left]),
        ("largest changes", moved),
    ):
        if items:
            print(f"\n  {title}:")
            for k, d in items[: args.top]:
                print(f"    {k}  {'+' if d > 0 else ''}{format_amount(d, dec)}")
            if len(items) > args.top:
                print(f"    … {len(items) - args.top:,} more")
    return code


def cmd_height(args: argparse.Namespace) -> int:
    rpc = _rpc(args)
    progress = (lambda _m: None) if args.quiet else _stderr
    try:
        h, t = block_at(rpc, args.at, progress)
    finally:
        _save(rpc, args)
    print(f"{h} {_when(t)}")
    return EXIT_OK


# -- parser ------------------------------------------------------------------------------
def _net_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--network", default="mainnet", help="mainnet (default) or testnet")
    p.add_argument("--rpc", action="append", metavar="URL", help="RPC endpoint (repeat for failover); needs StateService history")
    p.add_argument("--timeout", type=float, default=60.0, help="seconds per HTTP request (default 60)")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")
    p.add_argument("--record", metavar="FILE", help=argparse.SUPPRESS)
    p.add_argument("--replay", metavar="FILE", help=argparse.SUPPRESS)


def _at_opts(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("which block")
    g.add_argument("--height", type=int, help="block index (default: the latest block with a signed state root)")
    g.add_argument("--at", metavar="TIME", help="the last block at or before this UTC time, e.g. 2026-11-01T00:00Z")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="n3-snapshot",
        description="Verifiable NEP-17 / NEP-11 holder snapshots for Neo N3 at any block height, from public RPC.",
    )
    ap.add_argument("--version", action="version", version=f"n3-snapshot {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("holders", help="every holder of a token at a block, cross-checked against the chain")
    p.add_argument("token", help="contract hash, native name, contract id, or NEO / GAS")
    _at_opts(p)
    p.add_argument("--top", type=int, default=20, help="rows to print (default 20, 0 = none)")
    p.add_argument("--csv", metavar="FILE", help="write all holders as CSV")
    p.add_argument("--json", metavar="FILE", help="write the snapshot as JSON ('-' = stdout)")
    p.add_argument("--min", metavar="AMOUNT", help="drop holders below this balance (token units, e.g. 1.5)")
    p.add_argument("--exclude-contracts", action="store_true", help="drop holders that are contracts (pools, bridges…)")
    p.add_argument("--no-contracts", action="store_true", help="skip marking contract holders (one fewer storage scan)")
    p.add_argument("--spot-checks", type=int, default=20, metavar="N", help="holders re-checked with balanceOf (default 20)")
    p.add_argument("--prefix", metavar="HEX", help="balance map key prefix, if auto-detection fails")
    p.add_argument("--decoder", metavar="int|struct:N", help="how balances are stored under --prefix (default int)")
    p.add_argument("--force", action="store_true", help="write --csv/--json even if a check failed (JSON says complete: false)")
    p.add_argument("--proof", metavar="FILE", help="write the snapshot JSON plus its storage and Merkle proofs, for `verify`")
    _net_opts(p)
    p.set_defaults(func=cmd_holders)

    p = sub.add_parser("verify", help="re-check a proof file from holders --proof, offline (no node needed)")
    p.add_argument("file", help="proof file (.json) from holders --proof")
    p.add_argument("--network", default="mainnet", help=argparse.SUPPRESS)
    p.add_argument("--rpc", metavar="URL", action="append", help="also compare the signed root and block with this node's")
    p.add_argument("--validators", metavar="KEYS", help="comma-separated state-validator public keys from a source you "
                   "trust, for a network or designation not built in")
    p.add_argument("--timeout", type=float, default=60.0, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("votes", help="NEO governance votes per candidate, rebuilt from every NEO account")
    _at_opts(p)
    p.add_argument("--top", type=int, default=30, help="candidates to print (default 30)")
    p.add_argument("--json", action="store_true", help="JSON output")
    p.add_argument("--spot-checks", type=int, default=20, metavar="N", help=argparse.SUPPRESS)
    _net_opts(p)
    p.set_defaults(func=cmd_votes)

    p = sub.add_parser("alloc", help="exact airdrop amounts from a snapshot (largest remainder, sums exactly)")
    p.add_argument("snapshot", help="snapshot .json (from holders --json) or .csv (from holders --csv)")
    p.add_argument("--total", required=True, help="amount to hand out, in the airdropped token's units")
    p.add_argument("--decimals", type=int, required=True, help="decimals of the airdropped token")
    p.add_argument("--mode", choices=["prorata", "equal"], default="prorata", help="by balance (default) or equal")
    p.add_argument("--min-balance", metavar="AMOUNT", help="only holders with at least this snapshot balance")
    p.add_argument("--cap", metavar="AMOUNT", help="no recipient gets more than this; the rest is respread")
    p.add_argument("--exclude-contracts", action="store_true", help="skip contract holders")
    p.add_argument("--exclude", action="append", metavar="FILE", help="file of addresses/hashes to skip (one per line)")
    p.add_argument("-o", "--output", metavar="FILE", help="CSV output (default stdout)")
    p.add_argument("--force", action="store_true", help="allocate from a snapshot whose checks failed")
    p.set_defaults(func=cmd_alloc)

    p = sub.add_parser("diff", help="who joined, left or moved between two snapshots")
    p.add_argument("a", help="older snapshot (.json or .csv)")
    p.add_argument("b", help="newer snapshot (.json or .csv)")
    p.add_argument("--top", type=int, default=15, help="rows per section (default 15)")
    p.add_argument("--json", action="store_true", help="JSON output")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("height", help="the last block at or before a UTC time")
    p.add_argument("at", metavar="TIME", help="e.g. 2026-11-01T00:00Z or 2026-11-01")
    _net_opts(p)
    p.set_defaults(func=cmd_height)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (SnapshotError, RpcError, ValueError, OSError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
