# Changelog

## 0.4.2 (2026-12-24)

Answers with data missing, found by removing one item at a time from recorded mainnet answers:

- `holders` stops (exit 2) when the node returns an empty contract registry; it printed "0 contract registry entries
  ... complete and unaltered", and `--exclude-contracts` then excluded nobody.
- `holders` on neo-cli stops when nothing is returned under the total supply key at the block. If the balance map was
  missing too, it printed 0 holders as complete.
- `holders` stops when `decimals()` does not answer; it used 0, so every amount was too large by the token's factor.
- `votes` on neo-cli proves the stored candidates and council against the state root, as the README said it did.
- `votes` fails (exit 1) when no candidates or no council members come back. A new `other votes` line names candidates
  that have votes but are not in `getCandidates()` (on neo-cli: not registered at that block).
- `diff` warns and exits 1 when an input snapshot is not complete; `--json` has a `complete` field.

## 0.4.1 (2026-12-24)

- C# nodes on neo-cli 3.11.6 refuse JSON-RPC batches of more than 10 requests, so `holders` and `votes`
  stopped with "batch refused" there. The batch is now sent again in the size the node names. NeoGo nodes are not
  affected.

## 0.4.0 (2026-12-21)

- **Proof files.** `holders --proof FILE` writes the snapshot together with the signed state root and its witness,
  RoleManagement's state-validator designations, the token's ContractManagement entries (id-to-hash and contract
  state), the stored total supply and the whole balance map, each with its Merkle path. `verify FILE` rechecks
  everything offline (no node, no network) and exits 1 on any change it can detect. The trust anchor is built in:
  every MainNet and TestNet state-validator designation with its block (read up to MainNet 15,734,644 and TestNet
  21,875,886). The root must carry the BFT multisig (m = n - (n-1)/3, canonical script) of the set in force at its
  block; other keys, a replaced set or a weaker m-of-n script fail (exit 1) unless `--validators` or `--rpc` anchors
  it. The balance layout is bound by the proven stored supply: pinned for NEO and GAS; for a contract, only when
  `totalSupply()` in the proven NEF is a plain storage read of that key, otherwise shown as `supply key: unproven`
  and `VERIFIED, layout unproven`. Count, sum, supply, name, standard, and constant symbol/decimals are checked; block hash and time are marked unproven offline and
  compared by `--rpc URL`. The file is refused unless it verifies when written. `alloc` and `diff` read it like any
  snapshot JSON; the `contract` column is not verified, so `alloc --exclude-contracts` refuses a proof file.
- Tests: a recorded mainnet proof file (FTB, block 15,653,804), tampered copies of it, and whole forged files (own
  trie, own keys, swapped decoder or map, second map with its own stored total, 1-of-4 witness, replaced validator
  set at a later block, flagged contract column).

## 0.3.0 (2026-12-12)

Answers the review of 0.2.1: say exactly which tokens are supported, verify against an independent source, and run
on neo-cli.

- **Completeness is a hard requirement.** A holder list counts as complete only if the storage proof holds *and* the
  balances add up to the total supply at the block. If `totalSupply()` does not answer, that is now a failure,
  not a skipped check. When a check fails, `--csv`/`--json` are not written (unless `--force`, which marks the
  JSON `"complete": false`), the output says `NOT COMPLETE`, and `alloc` refuses the snapshot.
- **Unrecognised storage layouts are refused** with `unsupported storage layout`, and nothing is printed or written.
  Example: LRB (neo3-boa 0.10.0) keys balances by a base64 string of the account.
- **Balance maps with an empty prefix** (key = bare 20-byte account, used by neo3-boa tokens such as GM and SOM)
  are now detected. Before this they could not be found.
- **Fixed: a storage key equal to the balance prefix itself was skipped** when a map larger than one page was read
  shard by shard. bNEO keeps a value at key `0x01` next to its `0x01 + account` map. The storage proof caught this
  in the verification run: the bNEO check failed (exit 1), so no wrong list was produced. bNEO now passes.
- **neo-cli backend.** neo-cli has no `invokefunctionhistoric`. Against neo-cli nodes with StateService, the tool
  now matches the balance map at the tip, reads the stored total supply at block H and proves it, and skips the
  historic `balanceOf` spot checks (reported as `info`). `votes` checks against NeoToken's stored candidate totals.
  Tested against `seed1-5.neo.org` (neo-cli 3.10.2): same digests as NeoGo for 16 of the 17 supported tokens;
  fUSDT is refused there because no storage key holds its total supply as a plain integer.
- **Verification.** `verify/compare.py` and [reports/2026-12-12-verification.md](reports/2026-12-12-verification.md)
  compare 19 mainnet tokens with neo-cli's TokensTracker, and settle each difference with `balanceOf` at the block.
- README: a support table built from real runs, "Supported tokens and limitations", and a node compatibility
  table listing each RPC method.
- Tests: recorded mainnet fixtures for neo3-boa 1.2.0 and 0.10.1, NeoGo, neow3j, neo-cli and the refused layout;
  offline tests for refusal, split balances, missing `totalSupply`, and the neo-cli mode; live neo-cli tests.

## 0.2.1 (2026-12-03)

- The default height is now the newest *signed* state root, so a run without `--height` verifies the root
  signature.

## 0.2.0 (2026-12-03)

- Every storage read is Merkle-verified against the signed state root. A node can no longer hide a holder and
  lower `totalSupply()` to match.

## 0.1.0 (2026-11-12)

- Holder snapshots, the NEO vote tally, exact airdrop splits and snapshot diffs. State-root signatures are verified
  against RoleManagement.
