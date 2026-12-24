# n3-snapshot

Every holder of NEO, GAS and Neo N3 tokens that keep balances as `PREFIX + account -> amount` (the C# devpack,
neo3-boa, NeoGo and neow3j token templates) at a block height, Merkle-proven against the signed state root, from
public RPC only: the node you ask does not have to be trusted. For a token stored any other way it stops with an
error instead of printing a list it cannot prove complete. [What is supported](#supported-tokens-and-limitations),
[which nodes work](#node-compatibility), and [how it was checked](reports/2026-12-12-verification.md).
Plus [proof files](#holders---proof-and-verify-a-snapshot-anyone-can-re-check-offline) that let anyone re-check a
published snapshot offline, the NEO governance vote tally rebuilt from every account, exact airdrop splits, and
snapshot diffs.

```
pip install git+https://github.com/apeirs/n3-snapshot
n3-snapshot holders GAS --at 2026-11-01T00:00Z --csv gas-holders.csv
```

No keys, no indexer, no database, no dependencies beyond the Python standard library (3.10+).

## Why

"Who held token X at block H?" comes up whenever a Neo project runs an airdrop, a holder vote or a reward
round, and today every team answers it with its own script:

- The GrantShares proposal [AxLabs/grantshares#133](https://github.com/AxLabs/grantshares/issues/133)
  ("Airdrop for Neoverse holders") collects holders "during a snapshot" with the team's own script.
- The open governance proposals ask for tokenholder authorization and voting
  ([neo-project/proposals#225](https://github.com/neo-project/proposals/issues/225),
  [neo#4531](https://github.com/neo-project/neo/issues/4531), [neo#4526](https://github.com/neo-project/neo/issues/4526),
  [neo#4467](https://github.com/neo-project/neo/issues/4467)). Any of those needs a holder and vote snapshot that
  anyone can reproduce at a fixed block.
- Explorers show a token's current state, and N3 has no "list the holders of X" RPC. Rebuilding balances from
  Transfer events needs an indexer and a full replay of the chain.

`n3-snapshot` reads balances straight out of the token's storage at the state root of block H, works out which
storage map holds them by itself (for the layouts listed [below](#supported-tokens-and-limitations)), and rebuilds that map's part of the state trie to prove that no holder is missing,
added or altered. It then cross-checks the result against the token's own `totalSupply()` and `balanceOf()` at the
same block. Two people who run it at the same height get the same digest.

## Output (real, mainnet, 2026-11-12)

### `holders`: NEP-17 and NEP-11 holder lists

```
$ n3-snapshot holders 0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad --height 14831000 --top 10 --json neoverse.json
Neoverse at block 14,831,000, state root 0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e
  balance map: prefix 0x01 + account (int), 4 account(s) matched balanceOf
  balances: 1,743 entries read, 0 shard(s) still paging
  1,743 holder(s) with a balance, 0 zero entries
  759 deployed contract(s) at this root, to label contract holders
wrote neoverse.json
Neoverse (N3, NEP-11, 0 decimals)  0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad
  block      14,831,000  2026-11-12 09:47:24Z  0x5657245743d1c7d0d1e8c1cb658aa0e29f443628fa2e7509d0108b981efdd9f2
  state root 0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e  (signature verified)
  storage    prefix 0x01 + account, value int
  holders    1,743 (4 contract(s)), sum 13496
  digest     3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9

     #  address                             balance     share
     1  NSuyiLqEfEQZsLJawCbmXW154StRUwdWoM     5999   44.450%
     2  Ndr9zZP9R2bzHN62skQMEpQufLYuGXBucV      506    3.749%  contract: GhostMarket
     3  NXYbTDAvfAAEjgVGN8cBRjg2oQH7sAmRBk      413    3.060%
     4  NZTWtsD9CDGP29FQuaJap3HxYiD7xCwdJc      194    1.437%
     5  NgU9QWiUhkDSexsuPBHZ9xYKXKU6dx3p5L      157    1.163%
     6  NcYfKwepdnNos2CB55EPL5uiJ7LrXiuDVm      133    0.985%
     7  NNNNwjx1VSrJP2YQ7GDmN8XM12znVTQcNf      130    0.963%
     8  NLT2zKnuQAWNUdbQTwE8F37Db5rbYZUKNs       94    0.697%
     9  NNwbhfMwhoqZDyewrbsbopYaTLWshbZvwN       90    0.667%
    10  NSjPFvPfL6BoNbQ9P9T8Dso1gbJT1TYDnt       83    0.615%
  … 1,733 more (use --csv or --json for the full list)

  [ok  ] supply: balances add up to totalSupply() = 13496
  [ok  ] balanceOf: 20 random holder(s) re-checked with balanceOf at block 14,831,000: all match
  [ok  ] storage proof: 1,743 balance entries and 769 contract registry entries rebuilt into the state root's Merkle trie: complete and unaltered
  [ok  ] state root: signed by 3 of 4 designated state validators, signatures verified
```

About 30 seconds. Contract holders (marketplaces, pools, bridges) are named, so you can drop them with
`--exclude-contracts`. The exit code is 1 if a check fails, so a script can stop before it pays anyone; `--csv`
and `--json` are then not written (unless `--force`, and the JSON says `"complete": false`), and `alloc` refuses
such a snapshot.

The big ones work the same way. All 112,064 GAS holders, about 4 minutes on the public COZ nodes:

```
$ n3-snapshot holders GAS --height 14831000 --top 5 --csv gas.csv -q
GasToken (GAS, NEP-17, 8 decimals)  0xd2a4cff31913016155e38e474a2c06d08be276cf
  block      14,831,000  2026-11-12 09:47:24Z  0x5657245743d1c7d0d1e8c1cb658aa0e29f443628fa2e7509d0108b981efdd9f2
  state root 0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e  (signature verified)
  storage    prefix 0x14 + account, value struct:0
  holders    112,064 (113 contract(s)), sum 92331776.61621512
  digest     f1615f7ba07a6c8c1789e592cb772a814c418bab64b87b86bae001ad267a3d0f

     #  address                                       balance     share
     1  NhWXj9JfCsF4X6v5ahzHrRH8PQHnrfB8FT  31527577.15966849   34.146%
     2  NVg7LjGcUSrgxgjX3zEgqaksfMaiS8Z6e1  29333840.73360406   31.770%
     3  NNQ7K2a7YBujyKeRjxPjAg2tdJcMtSz3J5   7831082.72650939    8.481%
     4  Nhvpo1kz1iv8KuBB1KGAbUxHet4V1Gzz4u    2450496.8652515    2.654%
     5  NV17k94y5JS4mBjETmeKyHs3y3kxEfiRsM   2280734.73978007    2.470%
  … 112,059 more (use --csv or --json for the full list)

  [ok  ] supply: balances add up to totalSupply() = 92331776.61621512
  [ok  ] balanceOf: 20 random holder(s) re-checked with balanceOf at block 14,831,000: all match
  [ok  ] storage proof: 112,064 balance entries and 769 contract registry entries rebuilt into the state root's Merkle trie: complete and unaltered
  [ok  ] state root: signed by 3 of 4 designated state validators, signatures verified
```

Amounts are exact decimal strings; nothing goes through a float.

### `holders --at`: a snapshot at a date

```
$ n3-snapshot holders 0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad --at 2026-06-01T00:00Z --json june.json --top 0
  searching blocks 9,887,812..10,337,258
  searching blocks 10,310,001..10,323,620
  searching blocks 10,316,181..10,316,593
  searching blocks 10,316,229..10,316,241
  searching blocks 10,316,232..10,316,233
last block at or before 2026-06-01T00:00Z: 10,316,232 (2026-05-31 23:59:58Z)
…
  holders    1,742 (4 contract(s)), sum 13496
  digest     fdadf96cdf760391fd4ab6f481f9d56e2a8d72f055c3d7876711b1be4f607ed0
```

The `searching` ranges depend on the chain tip when you run it; the block found does not.
`n3-snapshot height 2026-11-01T00:00Z` prints just the block (`14522089 2026-10-31 23:59:57Z`, 2.4 s), if you want to
announce the snapshot block before you take it.

### `holders --proof` and `verify`: a snapshot anyone can re-check offline

A project that pays out from a snapshot publishes one file. Every holder can then check, with no node and no
network, that the list is the token's balance map under the root that the network's state validators signed for
that block. The validators' keys are the trust anchor: every MainNet and TestNet state-validator designation is built
into n3-snapshot with the block it took effect (`STATE_VALIDATORS` in `bundle.py`). A root is anchored only by the
set in force at its block (the latest built-in designation at or below it), and only by Neo's BFT multisig of that
set: m = n - (n-1)/3 distinct keys (3 of 4 today), the script built from those keys in canonical order. A file signed
by other keys, by a replaced set, or with a weaker m-of-n script fails (NOT ANCHORED or state root, exit 1).

```
$ n3-snapshot holders 0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad --height 15653804 --proof neoverse.proof.json
…
wrote neoverse.proof.json (450,297 bytes; check it with: n3-snapshot verify neoverse.proof.json)

$ n3-snapshot verify neoverse.proof.json            # 0.3 s, run here with networking disabled (unshare -rn)
Neoverse (N3, NEP-11)  0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad  mainnet  (symbol/decimals unproven)
  block      15,653,804  2026-12-12 09:23:45Z  0x145e7c8f893ad38e84c956aa324757122a940ae08599727a03305b4fc9c8f7a0  (unproven)
  holders    1,743, sum 13496 (raw units; decimals unproven)
  digest     3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9

  [ok  ] anchor: the signing keys are the mainnet state validators designated at block 7,438,314 (built into n3-snapshot)
  [ok  ] state root: block 15,653,804, root 0x8d6680fbb11c0b2e37aa37047201c2a7c3f2fb3b16bfe8e0ed3463026c5ae5f5: signed by 3 of 4 state validators, the keys RoleManagement designated at block 7,438,314 under this same root
  [ok  ] contract: ContractManagement maps id 14 to 0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad at this root, and its manifest and NEF (proven)
  [info] token: name, standard match the proven contract; symbol and decimals come from the node at creation (the method does not return a constant): shown as unproven
  [ok  ] storage proof: 1,743 entries under prefix 0x01 rebuilt into the signed root's Merkle trie: complete and unaltered
  [ok  ] holders: 1,743 holder(s) in the file = the proven map, sum 13496, digest 3a7cb380da72591a81b39d279a624946d5aec4d9900cd5dfb46b2532880870b9
  [ok  ] supply: sum 13496 = the integer stored under key 0x00 at this root (proven)
  [ok  ] supply key: totalSupply() returns the value stored under key 0x00 (proven NEF): the layout 0x01 int is the balance map
  [info] block: block hash and time are from the file: the state root does not commit to them, so they are unproven offline (--rpc compares them)
  [info] node: none asked; add --rpc URL to compare the signed root and block with a node you trust

  VERIFIED: this holder list is the token's balance map under the state validators' signed root.
```

At the same block, all 112,891 GAS holders make a 29.2 MB proof file (10.1 MB gzipped), written in 4 min 24 s, that `verify` checks in 4.0 s offline.

Why a file: most nodes keep only recent state (NeoGo `KeepOnlyLatestState`, neo-cli without `FullState`), so a
snapshot block from last month can usually not be re-read at all. The proof file holds the signed root and its
witness, the state-validator designations, the token's ContractManagement entries (id-to-hash, and the contract
state with its manifest and NEF), the storage entry holding the total supply, and every entry of the balance map,
each with its Merkle path. `verify` checks, with no network:

- the root's signature: the BFT multisig (m = n - (n-1)/3) of the built-in MainNet/TestNet state-validator set in
  force at that block (or of the keys you pass with `--validators KEY,KEY,...` from a source you trust), which must
  also be the set RoleManagement designated under that root;
- that the storage is this token's, and that the entries are exactly its storage under the balance prefix;
- that the balances, decoded with the file's layout, add up to the integer stored under the file's supply key,
  proven under the same root. For NEO and GAS the layout and supply key are fixed and anything else is refused. For
  a contract, the supply key is proven only when `totalSupply()` in the proven NEF is a plain storage read of that
  key (`Storage.Get(ctx, key)`, as the devpack templates compile; Neoverse yes, FTB no). Then the layout is bound:
  read from another map or decoded another way, the sum does not match. Otherwise `verify` shows `[info] supply key:
  unproven` and ends with `VERIFIED, layout unproven`: a second 20-byte-keyed map with its own stored total could be
  listed in place of the balances;
- that every figure it prints follows from proven data: holder list, addresses, count, sum, digest, total supply,
  token name and standard (from the proven manifest). Symbol and decimals are proven for NEO, GAS and contracts whose
  `symbol`/`decimals` method returns a constant (`PUSH… RET` in the proven NEF); otherwise they are marked unproven.

A changed balance, holder, address, count, sum, supply, name, symbol or decimals, a swapped balance decoder or
prefix, another contract's storage, another block, a forged root, a file signed by its own key with its own
designation, a 1-of-4 or 2-of-4 witness over the real keys, a replaced validator set signing a later block, and a
second map named with its own stored total (when the supply key is proven) each make it exit 1
(`tests/test_proof.py`). The same file is a normal snapshot JSON, so `alloc` and `diff` read it directly; `verify`
checks each holder's address, script hash and balance, not the `amount` or `contract` columns, so `alloc` refuses
`--exclude-contracts` on a proof file (exit 1): pass your own `--exclude FILE`.

What it cannot prove offline: the block hash and time (N3's state root does not commit to them; marked unproven),
a contract's supply key when `totalSupply()` is not a plain storage read (marked unproven, above), and a validator
designation made after this release: the built-in designations were read up to MainNet block 15,734,644 and TestNet
block 21,875,886; for a later root `verify` uses the newest built-in set and says that `--rpc` re-checks against
the live designations (a newer set fails as NOT ANCHORED; then pass `--validators` or `--rpc`). `--rpc URL` compares
the root, block hash and time with any node you choose, NeoGo or neo-cli (the root above matched
`seed1.neo.org`, neo-cli 3.10.2). A file whose keys are neither built in nor given is NOT ANCHORED and exits 1.
`holders --proof` needs a storage key holding the total supply (true for NEO, GAS and the devpack token templates);
without one it writes no file. `--proof` covers the whole list, so it refuses `--min` and `--exclude-contracts`;
filter at `alloc` time with `--min-balance` or your own `--exclude FILE`. A proof file written from neo-cli nodes holds the same storage, root and Merkle
path as one from NeoGo (checked on FTB at block 15,653,804).

### `votes`: NEO governance, bottom-up

Each NEO account stores the candidate it votes for. `votes` reads all of them at one block, adds them up per
candidate and checks the sums against `NeoToken.getCandidates()` at the same block (on neo-cli, which cannot call
it at an old block, against the candidate totals NeoToken stores, read and proven at the same root):

```
$ n3-snapshot votes --height 14831000 --top 10
NEO votes at block 14,831,000 (2026-11-12 09:47:24Z), state root 0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e
  25,005 NEO holders, 4,208 voting with 28,908,576 of 100,000,000 NEO (28.91%)

    #  candidate (public key)                                                       NEO   voters    share  status
    1  03b209fd4f53a7170ea4444e0cb0a6bb6a53c2bd016926989cf85f9b0fba17a70c     3,108,373      154   10.75%  council
    2  03d9e8b16bd9b22d3345d6d4cde31be1c3e1d161532e3d0ccecb95ece2eb58336e     2,218,809      220    7.68%  council
    3  0239a37436652f41b3b802ca44cbcb7d65d3aa0b88c9a0380243bdbe1aaa5cb35b     2,090,423      109    7.23%  council
    4  036eaee5b856e29a030307630bbaf0a63534c011af1c2c96782d36ebfb37d2ebb0     2,053,288       15    7.10%  council
    5  02a93d383ad82bb2b85943c83fbb297321bb37fcca1f8c1eb189ffd2b67466d58a     1,914,006       43    6.62%  council
    6  029b46bf20b19fb3da1a4591bac09acd86c460ae29cb74c7634d658702205ec2f7     1,911,575       51    6.61%  council
    7  0362087e1f9ae6e7d0c1d05bbd17a724e0d5f92662e766980e47a5194d22c8fa80     1,849,012       62    6.40%  council
    8  02946248f71bdf14933e6735da9867e81cc9eea0b5895329aa7f71e7745cf40659     1,134,754      724    3.93%  council
    9  02517f552c23de3574dba40d9d0de0280a5a0170a209f0386aa84c09caab95e830     1,041,818       21    3.60%  council
   10  0389ba00856f58bdc2b7c3fd6c2e73ed4829252f38083c1e295574ca599e93fe82     1,022,224       23    3.54%  council
  … 30 more

  [ok  ] supply: balances add up to totalSupply() = 100000000
  [ok  ] balanceOf: 20 random holder(s) re-checked with balanceOf at block 14,831,000: all match
  [ok  ] storage proof: 25,005 balance entries rebuilt into the state root's Merkle trie: complete and unaltered
  [ok  ] state root: signed by 3 of 4 designated state validators, signatures verified
  [ok  ] candidate votes: account-level sums match getCandidates() for all 39 candidate(s)
  [info] other votes: 1 candidate(s) with votes are not in getCandidates() (unregistered, blocked, or left out by the node), so their sums are not checked, e.g. 03a3aba8edacd820f0b6c55f0bad25b733af00694c8194c04b71ce628c197fbe98: 13,764
```

About a minute. The voter count per candidate (154 accounts behind the top seat, 724 behind #8) is not returned by
`getCandidates()`; it only exists in the per-account data. `--json` gives the whole table, and
`holders NEO --csv` gives each account's vote in a `vote` column. `getCandidates()` itself carries no proof: a candidate
with votes that it leaves out is named in an `other votes` line, one without votes cannot be noticed (on neo-cli the
stored candidates are proven, so none can be left out). The `council` status comes from `getCommittee()`, also unproven.

### `alloc`: exact airdrop amounts

```
$ n3-snapshot alloc neoverse.json --total 50000 --decimals 8 --exclude-contracts --cap 2500 -o airdrop.csv
1,739 recipient(s) of 1,743 holder(s) (4 excluded), total 50000 exactly, snapshot block 14,831,000 digest 3a7cb380da72591a…
$ head -4 airdrop.csv
address,amount_raw,amount
NSuyiLqEfEQZsLJawCbmXW154StRUwdWoM,250000000000,2500
NXYbTDAvfAAEjgVGN8cBRjg2oQH7sAmRBk,250000000000,2500
NZTWtsD9CDGP29FQuaJap3HxYiD7xCwdJc,133649724434,1336.49724434
```

Pro-rata (default) or `--mode equal`, with `--min-balance`, `--cap` (what a capped holder can't take is spread over
the rest), `--exclude-contracts` and `--exclude FILE`. Amounts are integers in the airdropped token's smallest unit,
rounded by largest remainder, so they always add up to `--total` exactly and the same snapshot always gives the same
file.

### `diff`: what changed between two snapshots

```
$ n3-snapshot diff june.json neoverse.json
block 10,316,232 -> block 14,831,000: 1,742 -> 1,743 holders, 2 new, 1 gone, 3 changed

  new holders:
    NgNTp881vRM6wKSbSkshXXaGsJCTT42FGV  +1
    NPzd4m7jo7bEM5KYX1AZwjhmwqegSNQ1wm  +1

  gone (balance now 0):
    NYa41ygtjrxRbNmocqpdwyaFRhD6ABTgZB  -1

  largest changes:
    Ndr9zZP9R2bzHN62skQMEpQufLYuGXBucV  -1
    NUZrLVpuTvBvGmpZwopZGceBpHtjqvaMK2  -1
    NNrDa7qV7HP2jFYtnhCU77y7wutyhWHL9P  +1
```

Useful for "hold from snapshot A to snapshot B" rules, or to see who sold before a vote. If an input JSON is not a
complete snapshot, `diff` says so and exits 1; a CSV carries no checks, so nothing can be said about it.

## How it works

1. `getstateroot H`: the state root of block H commits to every storage item of every contract after that block.
   The root carries an m-of-n signature of the state validators. The tool checks it: it rebuilds the signed message,
   verifies each secp256r1 signature (pure Python, no dependencies) and checks that the keys are the ones
   RoleManagement designated for that block. A root that fails is an error; a root with no signature on the node
   (some old blocks) is reported as such.
2. `findstates root token prefix`: reads the token's storage at that root, 100 items a page. Big maps are split
   into 256 key shards and paged in JSON-RPC batches spread over the endpoints (mainnet1-5.neo.coz.io by default).
3. Which map holds the balances? Candidate maps are key families `PREFIX + 20-byte account`, with the value either
   an integer or a serialized struct. A few accounts from each candidate are checked with `balanceOf` run against
   the same block (`invokefunctionhistoric`). The map and field that match are the balance map, so no per-token
   configuration is needed. The layouts this finds are listed under
   [Supported tokens](#supported-tokens-and-limitations). If no map matches, the tool stops with
   `unsupported storage layout` and prints and writes nothing.
4. Storage proof: N3 keeps all contract storage in one Merkle Patricia Trie keyed by `contract id + key`, and the
   state root is the hash of its root node. Every key under the balance prefix sits below one node of that trie.
   The tool takes the path from the root down to that node from one `getproof` answer (each node checked by hash),
   rebuilds that subtrie from all the entries `findstates` returned, and requires the two hashes to be equal. So
   the node cannot leave out a holder, add one or change a balance without the check failing. Pure Python,
   [`mpt.py`](src/n3snapshot/mpt.py), about 200 lines.
5. Checks at the same block: the balances must add up to `totalSupply()`, and a random sample of holders (seeded by
   the state root, so it is reproducible) is re-checked with `balanceOf`. A list is called complete only when the
   storage proof holds and the sum equals the total supply. A token that also keeps balances somewhere else (a
   second map, a computed bonus) fails the sum check, so a partial list is never reported as complete.
6. Contract holders are found from ContractManagement's id-to-hash map at the same root, proven the same way.

The `digest` is sha256 over `script_hash,balance` lines sorted by hash: equal digests mean identical snapshots.

What is and isn't proven: the root signature proves which state the validators agreed on at block H, and the
storage proof proves that the balance map read from the node is exactly the one under that root: no entry missing,
added or altered. So the holder list does not depend on trusting the RPC node. The `totalSupply()` and
`balanceOf()` checks add that the contract's own code agrees with the map; those answers do come from the node's
VM (historic invocations carry no proof). Before 0.2.0 the storage was taken on trust; a node that hid a holder and
lowered `totalSupply()` by the same amount passed every check (see `tests/test_mpt.py`, `LyingNode`).

[TUTORIAL.md](TUTORIAL.md) walks through the technique with curl and a few lines of Python, if you want to do it
in another language.

## Options

| | |
|---|---|
| `--height N` / `--at TIME` | which block (default: the newest block whose state root is signed; the very newest root usually is not yet) |
| `--csv FILE`, `--json FILE` | full output; `--json -` writes only JSON to stdout |
| `--min AMOUNT` | drop holders below a balance, in token units |
| `--exclude-contracts`, `--no-contracts` | drop contract holders / skip naming them |
| `--spot-checks N` | holders re-checked with `balanceOf` (default 20) |
| `--prefix HEX --decoder int\|struct:N` | the balance map, if auto-detection fails |
| `--rpc URL` (repeat) | your own node(s), NeoGo or neo-cli (see [Node compatibility](#node-compatibility)) |
| `--force` | write `--csv`/`--json` even when a check failed (marked `"complete": false`) |
| `--proof FILE` | write the snapshot plus its storage, Merkle paths and signed root, for `n3-snapshot verify FILE [--rpc URL]` |
| `--network testnet` | testnet (default endpoints: testnet1/2.neo.coz.io). Its historic calls are slower: `votes` took 2 min 19 s on 2026-11-12 (5,711 holders, all checks ok) |

Exit codes: 0 all checks passed, 1 a check failed, 2 error.

## Supported tokens and limitations

What is guaranteed: when all checks print `ok`, the list is every account with a non-zero entry in the token's
balance map at block H (storage proof against the signed root), and those entries add up to the token's total supply
at H. So no holder is missing, added or changed, and no balance lives outside the map.

Balance layouts detected automatically (`PREFIX` may be empty or up to 8 bytes, the value a plain integer or a field
of a serialized struct):

| implementation | layout found | checked on mainnet at block 15,653,804: complete, every check ok |
|---|---|---|
| native NEO, GAS | `0x14` + account, struct field 0 | NEO 24,970 holders, GAS 112,891 |
| C# devpack `Nep17Token` / `Nep11Token` (Neo.Compiler.CSharp 3.0-3.7) | `0x01` + account, integer | bNEO 2,215, TIPS 16,635, Neoverse (NEP-11) 1,743, Flamboyant Flamingos (NEP-11) 64 |
| C# custom maps | longer prefix + account, integer | FLM `0x0101` 4,577, fUSDT `0x0101` 624, FLP-bNEO-GAS `asset` 100 |
| neo3-boa 1.2.0 / 0.10.1 | no prefix (bare account) or a short one, integer | GM 850, SOM 75, GhostMarket NFT (NEP-11) `BLP` 709 |
| NeoGo template | `0x01` / `0x00` + account, integer | FTB 45, NEX 754 |
| neow3j | one-byte prefix + account, integer | FUSD `0x10` 369, CANDY `0x01` 1,225, cNEO `0x12` 57 |

Not supported, and refused with `unsupported storage layout` (nothing printed, nothing written):

- Balances keyed by anything other than the raw 20-byte account, e.g. a hex/base64 string of it or a hash of it
  (LRB, neo3-boa 0.10.0, uses `balance/` + base64(account)).
- Balances computed at call time (rebasing, interest-bearing, a constant `balanceOf` like the fake "GAS"
  `0xb249c1c0…`): no stored map matches `balanceOf`.
- A token without a working `totalSupply()` gets a failed supply check (exit 1, no files), since nothing proves its
  list complete.

Other limits:

- A token whose balances are split over two maps, or partly computed, is read from the map that matches, and the
  supply check then fails (exit 1, no files): you get a clear failure, not a short list.
- NEP-11 snapshots count tokens per holder (divisible NEP-11 in its smallest unit). Per-token-id ownership is not
  listed.
- `--prefix HEX --decoder int|struct:N` names the map by hand; the storage proof and supply check still apply.
- The `balanceOf` spot checks and the vote check against `getCandidates()` run the contract on the node's VM; those
  answers carry no proof. The holder list itself does not depend on them.

## Node compatibility

| RPC method | used for | NeoGo | neo-cli 3.x |
|---|---|---|---|
| `getversion` | network magic for the state-root signature | yes | yes |
| `getblockcount`, `getblockheader` | tip, block time, `--at` search | yes | yes |
| `getstateheight`, `getstateroot` | the signed root of block H | yes | StateService plugin |
| `findstates` | token storage at that root | yes | StateService with `FullState: true` for old roots |
| `getproof` | the Merkle path to the balance map | yes | StateService |
| `getcontractstate` | NEF compiler, manifest, standards | yes | yes |
| `invokefunctionhistoric` | `symbol`/`decimals`/`totalSupply`/`balanceOf` at H, layout detection, `getCandidates` | yes | **no** (-32601) |
| `invokefunction` | the same at the tip, neo-cli only | (yes) | yes |

The defaults are the public NeoGo nodes `mainnet1-5.neo.coz.io`. Run against neo-cli with
`--rpc http://seed1.neo.org:10332` (repeat for seed2-5; those have StateService with full state, checked
2026-12-12, neo-cli 3.10.2). Without historic invocation the tool:

- reads `symbol`/`decimals` and matches the balance map to `balanceOf()` at the tip, in one block bracketed by
  `getblockcount`;
- finds the storage key that equals `totalSupply()` at the tip (NEO: the fixed 100,000,000), then reads that key at
  block H and proves it with the balances, so the supply check still compares against block H;
- skips the `balanceOf` spot checks at H (reported as `info`), and for `votes` checks the account sums against the
  candidate totals NeoToken stores (proven at H) instead of `getCandidates()`.

A token whose total supply is not a single stored integer cannot be checked on neo-cli; it is refused ("use a NeoGo
node"). In the mainnet run of 2026-12-12, 16 of the 17 supported tokens above gave the same digest on neo-cli as
on NeoGo. The other one, fUSDT, was refused on neo-cli in this way: no storage key holds its `totalSupply()` as a
plain integer.
See the [verification report](reports/2026-12-12-verification.md). NeoGo nodes with `KeepOnlyLatestState` and neo-cli
without `FullState` only serve recent roots.

## Development

```
PYTHONPATH=src:tests python -m unittest discover -s tests -t . -v      # offline, recorded mainnet fixtures
N3_LIVE=1 PYTHONPATH=src:tests python -m unittest tests.test_live -v   # against public mainnet RPC
```

140 tests: 133 offline, 7 live. CI runs the offline tests on Python 3.10 to 3.14 and the live tests (NeoGo and neo-cli) weekly. The offline tests
replay recorded mainnet sessions for each implementation in the support table. `verify/compare.py` reruns the
cross-check against neo-cli's TokensTracker; see [the report](reports/2026-12-12-verification.md).

## License

Apache-2.0
