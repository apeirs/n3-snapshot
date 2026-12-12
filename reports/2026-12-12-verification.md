# Verification against independent sources, mainnet block 15,653,804 (2026-12-12)

This answers one question: are the holder lists from `n3-snapshot` right and complete, for tokens built in different
ways? To check, the same block was read from two node implementations, and the balances were compared with a source
that does not read contract storage.

- **Block** 15,653,804 (2026-12-12 09:23:45Z), state root
  `0x8d6680fbb11c0b2e37aa37047201c2a7c3f2fb3b16bfe8e0ed3463026c5ae5f5`. The root is signed by 3 of 4 state
  validators, and the signature was verified on every run.
- **Script:** [`verify/compare.py`](../verify/compare.py) with the token list [`verify/tokens.json`](../verify/tokens.json).
  Rerun it with `PYTHONPATH=src python verify/compare.py --height 15653804 --out FILE`.
- **Raw results:** [`data/verification-15653804.json`](data/verification-15653804.json). Per token it holds the
  checks, digests and every difference. The full balance lists are left out to keep the repository small; the
  digests identify them.

## Sources

1. **n3-snapshot on NeoGo** (`mainnet1-5.neo.coz.io`). It reads storage at the root, proves it with a Merkle proof,
   checks that the balances add up to `totalSupply()` at H, and re-checks 20 holders with `balanceOf()` at H.
2. **n3-snapshot on neo-cli 3.10.2** (`seed1-5.neo.org:10332`, with StateService). This node has no historic
   invocation. Its storage reads come from a different implementation, and so does its proof path. The digest must
   equal the NeoGo one.
3. **neo-cli TokensTracker** (`getnep17balances` / `getnep11balances` on the same seeds). This plugin builds
   balances from `Transfer` notifications. It does not read contract storage, so it is independent of how a token
   lays out its storage. It only reports current balances, so each difference is re-checked with `balanceOf()` at
   H and at the tracker's block (NeoGo `invokefunctionhistoric`) and then classified.

The address set for the tracker comparison is every holder `n3-snapshot` found for any token in the run, plus every
NEO holder and a seeded random sample of 2,000 GAS holders. Because the addresses come from all tokens, the tracker
can also show holders that a given token's list does not contain.

## Results

**17 tokens complete, 2 refused, 0 wrong.** All 17 supported tokens passed every check on NeoGo (storage proof,
signed root, sum = `totalSupply()` at H, 20 `balanceOf()` spot checks). 16 of them gave the identical digest on
neo-cli; fUSDT was refused there (below). The tracker comparison covered 79,685 (token, address) pairs: 79,643
equal and 42 different. All 42 are explained below, and in every one `balanceOf()` at H equals the n3-snapshot
value. LRB and the fake GAS were refused with `unsupported storage layout` and printed nothing.

| token | compiler | outcome (NeoGo) | holders | layout | neo-cli digest | tracker: compared / equal | differences |
|---|---|---|---|---|---|---|---|
| NEO `0xef4073a0…` | native (neo-core) | complete | 24970 | prefix 0x14 + account, value struct:0 | same | 24970 / 24966 | 3 moved after H, 1 zero address |
| GAS `0xd2a4cff3…` | native (neo-core) | complete | 112891 | prefix 0x14 + account, value struct:0 | same | 24673 / 24654 | 18 moved after H, 1 zero address |
| FLM (Flamingo) `0xf0151f52…` | Neo.Compiler.CSharp 3.7.4 | complete | 4577 | prefix 0x0101 + account, value int | same | 4577 / 4577 | none |
| fUSDT (Flamingo bridge) `0xcd48b160…` | Neo.Compiler.CSharp 3.1.0 | complete | 624 | prefix 0x0101 + account, value int | refused: total supply is not a stored value (see below) | 624 / 608 | 16 no tracker entry |
| bNEO (NeoBurger) `0x48c40d46…` | Neo.Compiler.CSharp 3.0.3 | complete | 2215 | prefix 0x01 + account, value int | same | 2215 / 2215 | none |
| FLP-bNEO-GAS (Flamingo LP) `0x3244fcad…` | Neo.Compiler.CSharp 3.7.4 | complete | 100 | prefix 0x6173736574 + account, value int | same | 100 / 99 | 1 zero address |
| TIPS (Nudes) `0x340720c7…` | Neo.Compiler.CSharp 3.5.0 | complete | 16635 | prefix 0x01 + account, value int | same | 16635 / 16634 | 1 zero address |
| GM (GhostMarket) `0x9b049f12…` | neo3-boa 1.2.0 | complete | 850 | prefix (none) + account, value int | same | 850 / 850 | none |
| SOM `0x2d4c6cf0…` | neo3-boa 0.10.1 | complete | 75 | prefix (none) + account, value int | same | 75 / 75 | none |
| LRB (Lyrebird) `0x8c07b4c9…` | neo3-boa 0.10.0 | refused |  | unsupported storage layout |  |  |  |
| FTB (FreeTheBird) `0xf85f93d6…` | neo-go | complete | 45 | prefix 0x01 + account, value int | same | 45 / 45 | none |
| NEX `0xa2a67f09…` | neo-go 0.99.4 | complete | 754 | prefix 0x00 + account, value int | same | 754 / 754 | none |
| FUSD (Flamingo) `0x1005d400…` | neow3j 3.19.0 | complete | 369 | prefix 0x10 + account, value int | same | 369 / 369 | none |
| CANDY (NeoCandy) `0x88da18a5…` | neow3j 3.13.1 | complete | 1225 | prefix 0x01 + account, value int | same | 1225 / 1225 | none |
| cNEO `0x38bcb5d4…` | neow3j 3.19.3 | complete | 57 | prefix 0x12 + account, value int | same | 57 / 57 | none |
| Neoverse (NEP-11) `0xcd10d9f6…` | Neo.Compiler.CSharp 3.0.2 | complete | 1743 | prefix 0x01 + account, value int | same | 1743 / 1743 | none |
| Flamboyant Flamingos (NEP-11) `0xa35233a1…` | Neo.Compiler.CSharp 3.1.0 | complete | 64 | prefix 0x01 + account, value int | same | 64 / 64 | none |
| GhostMarket NFT (NEP-11) `0x577a51f7…` | neo3-boa 1.2.0 | complete | 709 | prefix 0x424c50 + account, value int | same | 709 / 708 | 1 zero address |
| fake GAS (balanceOf is a constant) `0xb249c1c0…` | fake-gas-v1.0 | refused |  | unsupported storage layout |  |  |  |

## Every mismatch, explained

Each difference was settled with `balanceOf()` at H and at the block the tracker's figure comes from (NeoGo
historic invocation). The tracker was read at tip 15,654,733, about 930 blocks after H. Kinds, as recorded in the
raw results:

| kind | count | tokens | what it is |
|---|---|---|---|
| n3-snapshot wrong at H | **0** | | |
| moved after H | 21 | NEO 3, GAS 18 | The tracker's balance is from a block after H (15,653,848 to 15,654,793). At that block, `balanceOf()` equals the tracker, and at H it equals n3-snapshot. The balance changed between H and the read. |
| zero address | 5 | NEO, GAS, FLP-bNEO-GAS, TIPS, GhostMarket NFT | `NKuyBkoGdZZSLyPbJEetheRhMjeznFZszf` is script hash `0x00…00`. TokensTracker treats `UInt160.Zero` as the empty side of a mint or burn and never records a balance for it ([Nep17Tracker.cs](https://github.com/neo-project/neo-node/blob/master/plugins/TokensTracker/Trackers/NEP-17/Nep17Tracker.cs), the `!= UInt160.Zero` checks). Tokens really sit there (478 NEO, 1.57 GAS, …), and `balanceOf()` at H and at the tip confirms the n3-snapshot amounts. |
| no tracker entry | 16 | fUSDT | The tracker on `seed1-5.neo.org` has no fUSDT entry for these 16 addresses, while `balanceOf()` at H and at the tip equals n3-snapshot. NeoGo's transfer log (`getnep17transfers` on `mainnet1.neo.coz.io`) does record fUSDT transfers to them (for example 4,088,348,423 to `NatLvgc1Hwq4ZwJVqwtcW3jZbTJcgFMUgN` at block 731,275), so this is a gap in that tracker's data. Why the tracker lost them was not determined. |

**fUSDT on neo-cli.** The tool refused fUSDT on neo-cli instead of giving a different answer. A node without historic
invocation can check completeness only if `totalSupply()` is a value in storage that can be read at H and proven,
and no fUSDT storage key holds it as a plain integer. On NeoGo, fUSDT is complete and matches the tracker except for
the 16 entries above.

## Bug found by this run, fixed in 0.3.0

On the first run, bNEO (`0x48c40d46…`, C# 3.0.3) **failed its storage-proof check** (exit 1, so no list was used).
bNEO stores one value at key `0x01`, which is exactly its balance prefix, next to its `0x01 + account` map. When a
map is larger than one page, `n3-snapshot` read it in 256 shards (`0x0100…`, `0x0101…`, …), and no shard contains the
bare key `0x01`. So the items read did not hash to the state root's node at `0x01`, and the proof failed: the
safeguard did its job. The key is now taken from the first page (`Storage.find`), and
`tests/test_support.py::test_key_equal_to_prefix_is_read` covers it. On the rerun, bNEO is complete, has the same
digest on neo-cli, and matches the tracker as shown above.

## What this does not show

- The tracker comparison covers the address set above, not every address on chain. An address that holds a token
  but appears in none of the sets is caught only by the storage proof and the supply sum, not by the tracker.
- Tokens outside the table were not run. The README lists which layouts are detected; anything else is refused.
- `balanceOf()` at H and `getCandidates()` are answered by the node's VM and carry no proof. The holder list itself
  rests on the signed root and the storage proof.
