# XOR-domain choices for the D8–D10 handoff

With the original raw-tree ports and the existing lazy hash tail, the fixed-header replacement still needs **512 marginal word operations** across both boundaries. It can normalize each hash result once or apply the same mask to the private node operand. A parity rewrite can remove the dependency on a *true* state for routing, but the full-word hash input still needs one correction. The portable cut has **256 marginal operations** because its D9 tail correction is retained. This use of the portable exterior assumes that the retained value can reach all new uses.

The model covers the D8 hash input through the D10 canonical hash output. Its live-ins are eight D8 heap indices and eight canonical mixed words. Its live-outs are the D9 load starts, frozen-coordinate D10 raw addresses, D10 mixed words and hash results, and the selected tagged D8 and D9 tail states. The raw-memory ABI takes original tree nodes. All memory words must match their entry values at exit, and the physical replay limits eight-word padding reads to six disposable words after the tree. The benchmark body is an eight-live-lane fragment, without an enclosing tape or coissue reservations.

| Solver profile, 256 lanes per boundary | Paid arithmetic lanes | D9+D10 LOAD | STORE | Added FLOW |
|---|---:|---:|---:|---:|
| Raw tree, exact true ports | 512 | 512 | 0 | 0 |
| Raw tree, private states, paid setup allowed | 512 | 512 | 0 | 0 |
| Raw tree, portable retained D9 correction | 256 | 512 | 0 | 0 |
| Raw tree, retag both nodes privately | 512 | 512 | 0 | 32 |
| Raw tree, encode and restore both complete levels | 3,072 | 1,280 | 384 | 32 |
| Already encoded table entry ABI | 0 | 512 | 0 | 32 |

Each boundary chooses between correcting the producer, correcting the loaded node, consuming an already encoded node, or changing the original node's temporary representation and restoring it. Each shared setup is paid once, independent of how many groups select it. The last row assumes a different input memory representation. Its arithmetic savings would require an independently available encoded backing with the needed address and memory version. In the charged in-place implementation, every group uses the original address, and each prepared vector is read, masked and stored once on the way in and once on the way out. Address constants and physical memory traffic are charged. Even an ideal whole-level preparation with free restore needs 512 or 1,024 word corrections before the first read at the corresponding level, versus 256 private corrections. These counts assume no preexisting encoded producer for those words.

The table excludes common hash, address and branch operations and includes both selected data gathers. LOAD counts the D10 raw read even though the replacement comparison can charge it to the retained side. It does not add a new LOAD to that side. The fixture serializes issue bundles and uses disjoint scratch for clarity. The raw exact-port witness uses 98 bundles and a 513-word scratch extent on ABI7 and 106/521 on ABI8, including literal setup and all three complete hashes. The extra ABI8 bundles are the fixture's explicit copies of VLOAD lane 1 into a packed scratch output. They do not need to be added to a native endpoint that directly retargets its XOR operand. This is an instruction-count comparison, with no claim about a 860-cycle schedule or the frame compatibility of the rest of 861.

## Source and identities

On seeds 1, 123 and 9241, the pinned public 861 and both fixed-header 895 controls matched the canonical values and all 256 D9 and D10 raw-node XOR inputs. In the trace, the node operand in each join reaches directly from an original tree read to the XOR, with no intervening store to the loaded word before that read. Public 861 uses D9 VLOAD lane 3 and a D10 scalar LOAD. Both native arms use VLOAD at both boundaries, with payload lane 6 on ABI7 and 7 on ABI8. The public group-0 item-0 case at seed 1 uses true tails at PCs 247 and 283, D9 VLOAD at PC 274 and D10 scalar LOAD at PC 290. The native controls expose the lazy tail as well as its restored version.

Let `K = 0xb55a4f09` and `l = h XOR K`. The next canonical mixed word is `h XOR n = l XOR (n XOR K)`. Since `K` is odd, the true branch bit is `1 − (l & 1)`. At the D9 route this swaps the two existing addend arms, producing `b9 = i9 + 4` while respecting the shared pointer. At D10 the public address FMA needs the true bit as its addend. The compared lazy forms use either an explicit bit XOR or a select of 0/1. They form the same raw pointer `2*b9 + true_bit`. On ABI8 a VLOAD at that frozen-coordinate pointer selects its second word. The experiment proves these identities over bitvectors and replays all six profiles on both layouts, with 64 full-width randomized cases and three captured entries per layout and profile.

A finite bitvector certificate also rules out a **single frozen ALU, FMA or select** for the join `l XOR n XOR K` based solely on the raw node and the lazy word, allowing operand permutations, repeats and an arbitrary extra word constant for three-input operations. Each of the 50 signature shapes fails on some pair in the nonzero set `{1,2,3,8}`. The certificate assumes these two existing ports and an unchanged tail. It leaves open new hash-tail topologies, a richer interface using other correlated intermediates, and different memory-production grammars.

The three observed runs visit 191–200 distinct D9 nodes and 219–224 D10 nodes. Reusing a prepared node across matching lanes can only save work on paths with such aliases. A legal entry with 256 distinct D8 parents yields disjoint D9 and D10 destinations for every branch combination, so even perfect dynamic node deduplication cannot lower the worst-case private or per-reached-node masking charge for this entry contract. This does not assert that the 256 distinct parents occur on a particular whole-kernel path under the earlier startup code.

## Reproduce

Supply the pinned 861 capture and the fixed-header 895 arms from the D5–D9 count audit. The script checks all three canonical instruction digests. For native capture instructions, see `docs/research/d5-d9-slot-budget.md` at `ac8c86df`. All arithmetic identities, per-capture receipts, selected covers and held-out replay counts are in its JSON output.

```sh
uv run python -m scripts.research.deep_xor_domains \
  --public artifacts/public-kernels/861.kernel.json \
  --native7 "$FIXED_ARMS/7.kernel.json" --native8 "$FIXED_ARMS/8.kernel.json"
uv run pytest -q tests/test_deep_xor_domains.py
```
