# A seven-field packet table with a retimed raw snapshot

A change to two original LOAD slots makes room for eight three-field D3 records and 32 seven-field D5 records in protected Tree memory. Each D5 gather supplies its two children, root and all four final D7 pointers. Conditional scalar STOREs implement the high/low selection in a restored bank, followed by a contiguous vector reload. All 32 groups retain their R8 and R9 continuations. D7 staging still occupies the disposable 512-word slab.

| Full program | ALU | VALU | LOAD | FLOW | STORE | ALU + 8 VALU | Bundles |
|---|---:|---:|---:|---:|---:|---:|---:|
| Five fields, 16 groups with two anchors | 10,464 | 5,207 | 1,715 | 860 | 541 | 52,120 | 1,169 |
| Seven fields, before physical allocation | 10,529 | 5,158 | 1,729 | 872 | 1,714 | 51,793 | 2,329 logical |
| Seven fields, 22 raw packs reconstructed | 10,705 | 5,158 | 1,789 | 923 | 1,714 | 51,969 | 1,594 |

The seven-field physical program saves 151 arithmetic lanes relative to the five-field control. It exceeds an 860-cycle budget by 369 arithmetic lanes even with perfect ALU/VALU mixing. It also exceeds that budget by 69 LOADs and 63 FLOW issues. These counts include 64 scalar midpoint calculations for pointer fields that do not coincide with existing D7 staging addresses. All-input protected-frame checks cover both ABIs. The unchanged native Machines each pass the four complete output samples at 1,594 cycles. The measurement uses deterministic list compaction and no optimizer. [Five-field control](../scatter-packet-consumers/five-fields.md)

## Moving the snapshot and staging the table

The original VLOAD of Tree words 215 through 222 at tick 74 can exchange with the Tree 415 through 422 VLOAD at tick 69. Rehoming one live pointer changes its original ALU destination at tick 52 and VSTORE operand at tick 74. The exchange checker verifies every scratch dependency across the swap and the input origins for both VLOADs in both memory layouts. The exchanged source remains an 883-cycle tape on all eight machine runs. It also checks a second possible exchange with Tree 423 through 430.

With chronological left-is-one bits, the D3 coordinate relative to Tree is −131 + 7h₀ + (210 if h₁=0 else 140)(2−h₂). The D5 coordinate adds (14 if h₃=0 else 56)(2−h₄). The resulting fields cover 39 aligned raw packs, with three more reserved packs at offsets 359, 367 and 375. The pack starting at 143 needs two STOREs. At original tick 37 an early VSTORE supplies the two demanded D3 fields in lanes six and seven. A later VSTORE fills the D5 fields once their producers have issued. The two demanded early lanes and the store pointer use the same scratch definitions at both stores.

## Restoring Tree within the scratch budget

The logical version lifetimes peak at 1,574 simultaneously live words at their original dates. Retaining the whole set would exceed the 1,536-word machine limit. For each raw VSTORE restoration the checker follows original word identity and XOR masking through the current memory state. It finds 36 raw packs with all eight words available elsewhere on both ABIs. It chooses 22 by the number of required source VLOADs and then Tree offset. Each selected pack uses eight scalar XORs to reconstruct the original lane values. Unmasked lanes use a zero-initialized scratch operand. The checker derives the same mapping independently for both ABIs.

The replay starts from the digest-pinned full logical program. It rebuilds those 22 restorations, checks every scratch reader against the archived physical allocation and compacts the resulting physical tape under both layouts' memory dependencies. It verifies the final digest, protected memory and sampled outputs. The checked logical program serves as the input fixture for this replay. The generator reconstructs the full logical program byte for byte from the pinned original native kernel and SSA exports. The exchange control independently checks both possible raw-load swaps. The archive does not require a solver, compiled extension or an installed copy of either original kernel export for the end-to-end replay.

From the repository root run the following commands. The source checks use the original kernel archive.

```sh
export PYTHONPATH=.:docs/research/scatter-packet-consumers:docs/research/native-lease:docs/research/ssa-gather-fields:docs/research/d7-edge-readout:scripts/research
python docs/research/temporal-seven-field/replay_temporal.py
python docs/research/temporal-seven-field/generate.py "$ARCHIVE"
python docs/research/temporal-seven-field/exchange.py "$ARCHIVE/native.kernel.json"
```
