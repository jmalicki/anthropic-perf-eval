# Choose the origin of a gather window across its consumers

The faster 864 reference changes a penultimate window bias to allow a scalar leaf load. The [existing terminal rule](../terminal-scalar-payload.md) models the leaf and its preceding carrier. This pass follows ordinary SSA arithmetic, so it can translate a nonterminal address and every subsequent consumer in the same choice.

Suppose a vector memory read at address P only supplies its word at lane k. Reading one word at P+k directly preserves that value. Changing P alone could also move a later address. For example, if Q = 2P + B, translating P by seven and Q by seven requires translating B by minus seven. Whether that change is possible depends on the **other readers of B**. The pass follows them all.

## Selection and proof

The input is a closed, straight-line typed SSA program with memory-visible outputs. Each scalar word can have a displacement modulo 2³². A select requires equal displacements on its two arms and keeps its predicate unchanged. Addition and multiplication by a proved constant propagate displacements. Stores and unrecognized data operations keep their inputs fixed. For the original read, the address displacement is zero. For a narrowed read, it is the observed lane. A candidate must have one explicitly used word, an existing scalar alias for that word and a proof that the original full read is in bounds. The CLI computes those bounds on both supported ABIs using the program's temporal memory semantics. Explicit trace or scratch live-out observations require a different boundary.

CP-SAT maximizes the number of eligible reads narrowed and then minimizes the number of edited literals. It can edit literal values and the immediates of existing additions. Products with large constant coefficients use 16-bit decomposition and explicit modular carries to preserve the full word domain while keeping CP-SAT constraint arithmetic within 64 bits. Changing a literal invalidates a derived constant encoding when the old result or its operands change. The scheduling stage can compare both whole-program implementations.

The selection takes no issue dates, physical scratch allocation, benchmark rounds or reference schedule as inputs. This experiment holds the original issue dates fixed when it lowers the modified SSA. The generic entry point writes an unplaced program that can be checked independently.

## Full benchmark

All 1,633 original windows were certified in bounds on each ABI. On the 883-cycle input CP-SAT found 512 single-lane reads, spanning rounds 9 and 10. Three setup immediates change, from 345 to 352, 347 to 354, and 9 to 2. All 512 payloads are loaded directly into their existing scalar lane. No issue is added. Consequently 3,584 scratch-word writes disappear. The unchanged computational consumers can run at their original clocks.

| Representation arm | Narrowed loads | Edited literals | Proven selection optimum | Replayed full cycles |
|---|---:|---:|---|---:|
| Original | 0 | 0 | Yes | 883 |
| Forced narrow | 512 | 3 | Yes | 883 |
| Open | 512 | 3 | Yes | 883 |

Each arm had one worker, seed zero and a two-unit deterministic budget. The open representation solve consumed 0.000229492 deterministic units. Its objective counts memory materializations. A separate [regional makespan comparison and scratch repack](../narrow-window-controls/README.md) measures scheduling consequences. The original and narrowed graphs both have a 65-tick regional optimum, with each exterior held fixed. At a common 1,124-word budget, the deterministic repacker placed the original in 1,124 words and the narrowed image in 1,118. The original greedy attempt at 1,118 failed, leaving its minimum scratch requirement open.

The ordered SSA equivalence checker proved equality on all 512 compared words for each ABI with matching final memory effects. Machine replay checked the entire memory image, reference output and protected frame on both ABIs and five seeds for each distinct full tape. [Full receipt](narrow-origins.json)

In the [independent workloads](../gather-origin-controls/README.md), original and narrowed schedules tie at three cycles using nine and two scratch words respectively. When unrelated scalar reads fill the LOAD slots, a narrowed address loses an ALU constant encoding. The original still takes three cycles, the forced alternative takes four, and open scheduling selects the original. All three arms are proved and physically replayed.

## Reproduce

The first command requires a compiler SSA export with a recorded shape, vector aliases and an explicit `auxiliary_uses` array. It preserves keep-live and cached-delta register values and exports the same inventory. It rejects intermediate trace observations and legacy exports missing the inventory. The second command checks the byte-pinned historical scheduled SSA and kernel under their physical final-memory contract. Its `--export` directory includes `all.ssa.json`, the forced-narrow memory projection with source labels and unplaced clocks. That historical projection omits the unavailable auxiliary inventory. Run solver commands under the repository's shared S slot.

```sh
PYTHONPATH=. python -m scripts.narrow_gather_origins "$AUX_SSA" "$OUT/narrow.ssa.json"
PYTHONPATH=. python docs/research/ssa-gather-fields/narrow_origins.py "$SSA" "$KERNEL" \
  --export "$OUT/tapes" > "$OUT/receipt.json"
cmp "$OUT/receipt.json" docs/research/ssa-gather-fields/narrow-origins.json
```
