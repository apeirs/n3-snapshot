# Tutorial: every holder of a Neo N3 token at block H, with curl and 25 lines of Python

This is the technique `n3-snapshot` uses, small enough to port to any language. Everything below was run against
`mainnet1.neo.coz.io` on 2026-11-12. You need a node that keeps historic state (the public COZ nodes do).

## 1. Pin the block: its state root

Every storage item of every contract after block H is committed to by one hash, the state root of H:

```
$ curl -s https://mainnet1.neo.coz.io:443 -H 'content-type: application/json' -A tutorial \
    -d '{"jsonrpc":"2.0","id":1,"method":"getstateroot","params":[14831000]}'
{"index": 14831000, "roothash": "0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e", "witnesses": [ … 1 … ]}
```

The witness is the state validators' 3-of-4 multisig over `network magic (u32 LE) + sha256(version | index (u32
LE) | root hash (LE))`. `n3-snapshot` verifies it (`src/n3snapshot/rootsig.py`, about 100 lines with the P-256 math)
and checks the keys against RoleManagement's designation (role 4) for that block. The newest root can still be
unsigned; some old roots have no signature stored on the node.

(The COZ nodes reject requests without a User-Agent, hence `-A`.)

## 2. Read the token's storage at that root

`findstates root contract prefix start count` lists storage items under a key prefix, as they were at that root.
With an empty prefix you see everything the contract stores. Here is Neoverse, an NEP-11 built on the C# devpack:

```
$ curl -s … -d '{"jsonrpc":"2.0","id":1,"method":"findstates","params":[
    "0x33d696884f1cfe6e15762986c6252637d985053bc810c6c0470aa93b0694cf8e",
    "0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad", "", "", 4]}'
{"results": [
  {"key": "AA==",                         "value": "uDQ="},
  {"key": "AQAEz/CAyXcCEaqtQobaRGt9FXGs", "value": "BA=="},
  {"key": "AQArmm0CrM4Vabjw+TMO+jgerKeI", "value": "AQ=="},
  {"key": "AQBIwhDfP1v9olAhhn3678//ZxiP", "value": "AQ=="}],
 "truncated": true, "firstProof": "…", "lastProof": "…"}
```

Decoded from base64:

- key `00`, value `b834`: the total supply, `0x34b8` = 13,496 (NeoVM integers are little-endian two's complement).
- key `01` + 20 bytes, value `04`: a balance. The 20 bytes are the holder's script hash, stored little-endian.

So the balance map is `0x01 + account -> integer`. Pages hold at most 100 items. To get the next page, pass the
**full key** of the last item as `start`; it is exclusive.

## 3. Prove it is the balance map

Don't trust a guess about a contract's layout. Ask the contract itself, at the same block:

```python
key = base64.b64decode("AQAEz/CAyXcCEaqtQobaRGt9FXGs")
account = "0x" + key[1:][::-1].hex()          # 0xac71157d6b44da8642adaa110277c980f0cf0400
call("invokefunctionhistoric", 14831000, "0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad", "balanceOf",
     [{"type": "Hash160", "value": account}])
# -> state HALT, stack [{'type': 'Integer', 'value': '4'}]
```

4 in storage, 4 from `balanceOf`. `n3-snapshot` does this for every `PREFIX + 20 bytes` key family it finds, with a
few accounts each, and keeps the family whose values match. That is the whole "auto-detection".

## 4. Page through it and add it up

```python
import base64, json, urllib.request

RPC = "https://mainnet1.neo.coz.io:443"
TOKEN = "0xcd10d9f697230b04d9ebb8594a1ffe18fa95d9ad"  # Neoverse
HEIGHT = 14831000

def call(method, *params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}).encode()
    req = urllib.request.Request(RPC, body, {"content-type": "application/json", "user-agent": "tutorial"})
    return json.load(urllib.request.urlopen(req, timeout=60))["result"]

root = call("getstateroot", HEIGHT)["roothash"]
balances, start = {}, ""
while True:
    page = call("findstates", root, TOKEN, base64.b64encode(b"\x01").decode(), start, 100)
    for item in page["results"]:
        key = base64.b64decode(item["key"])
        if len(key) == 21:  # 0x01 + 20-byte account
            balances[key[1:]] = int.from_bytes(base64.b64decode(item["value"]), "little", signed=True)
    if not page["truncated"]:
        break
    start = page["results"][-1]["key"]  # the next page starts after this full key

supply = call("invokefunctionhistoric", HEIGHT, TOKEN, "totalSupply", [])["stack"][0]["value"]
holders = {a: b for a, b in balances.items() if b}
print(len(holders), "holders, sum", sum(holders.values()), "totalSupply", supply)
```

```
$ python3 holders.py
1743 holders, sum 13496 totalSupply 13496
```

7 seconds. The sum matching `totalSupply()` at the same block is the check that no balance was missed or misread.

## 5. NEO and GAS: the value is a struct

The native tokens keep balances under `0x14 + account`, and the value is a serialized `Struct`. The first NEO
account at this root:

```
key   14 0000000000000000000000000000000000000000
value 41 04 | 21 02 de01 | 21 03 ca8e61 | 00 | 21 00
      Struct(4): balance 0x01de = 478, balance height 6,393,546, voteTo Null, last GAS-per-vote 0
```

Type bytes: `0x41` Struct, `0x21` Integer (then a length byte), `0x28` ByteString, `0x00` Null. For NEO the third
field is the public key the account votes for (`28 21` + 33 bytes), which is what `n3-snapshot votes` adds up.
GAS has the same shape with one field.

## 6. Making it fast

Reading one prefix page by page is one round trip per 100 holders, and a cold page costs the node about half a
second. GAS has 112,064 holders, so `n3-snapshot`:

- splits the prefix into 256 shards (`0x14 00`, `0x14 01`, … `0x14 ff`): the first byte of a script hash is
  uniform, so each shard holds 1/256th;
- sends a page for every shard in one JSON-RPC batch, and keeps paging only the shards that came back truncated;
- spreads the batches over mainnet1 to mainnet5 in parallel.

That brings GAS down to about 2 minutes and NEO (25,005 holders) to about 30 seconds.

## 7. What to publish with a snapshot

A snapshot anyone can re-check needs: the block height, the state root, the token hash, the storage prefix, and a
digest of the sorted `(script hash, balance)` list. `n3-snapshot` prints all five, and two people who run it at
the same height get the same digest.
