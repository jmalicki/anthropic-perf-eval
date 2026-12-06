# Derived layouts in normal record-provider selection

The existing `emission_structure refine --provider-family packet-records` stage now offers a parent-relative layout for compatible record pairs. Eligibility comes from the original unplaced SSA. The existing recognizer requires consecutive complete tree visits with a logical use in every vector group. The producer rebuilds both tables and every reader through the native packet-record contract. The offer uses exclusive disposable index storage under a mirrored values-only kernel. The dense, anchored and original programs remain available.

## Placement and access proof

Let there be N parent rows. A row in any band has stride equal to the larger payload width. Round N times that stride up to a complete STORE block to obtain B. Parent row i starts at 2B + stride × i. Child access reads parent + step[high] × (low − 2), with steps −B and B. For the four Boolean cases this places one whole child band at each of 0, B, 3B and 4B. The terminal word of every full-width vector read and the terminal word of every STORE block must fit the lease. The allocator also supports unequal widths, exercised by the independent ROM's parent triples and child quadruples.

Both producer and consumer use Rust's existing bilinear packet descriptor. Native validation checks the parent table's location, its stride, user coverage, record-word collisions, full read extents and cross-table STORE blocks. During final admission the exported SSA must show that each eight-lane child address uses the address of its own earlier eight parent reads as its actual FMA addend. The existing dataflow verifier and physical memory replay then run. The reduced benchmark compares all memory outside its disposable index array on both supported headers.

## Nonlinear signed-product parents

The same provider stage also offers a signed-product parent for a recognized pair of complete visits. Let p be an increasing parent ordinal and b and b′ its complemented lower path bits. The provider groups four parent rows into each prefix tile. Each parent begins at the tile base plus `parent_step[b] × (b′ − 2)`. The child applies its own selected signed step to the next two path bits, using the actual loaded parent's address as its FMA addend. The resulting parent positions vary nonlinearly with p. The mirrored upper prefix selects the tile, so this formula applies to deeper eligible record pairs as well.

Placement enumerates a bounded family of signed steps and block alignments. It checks all payload words, reserves disjoint parent and child STORE packs, and includes every lane of the full vector reads in the index lease. The Rust setup and consumer use the same declared geometry. Validation checks that the child's source geometry exactly matches the parent, rejects intersecting STORE packs, and admits the matched pair in standalone index storage. The materialized SSA also checks the eight lane-address edges of the parent and child read sites against their actual FMA operands.

Both examples select origin 38, tile pitch 80, parent steps −3 and 3, and child steps −16 and 16. The two tiles need 164 words including the final full-width read. The signed-product option stays available alongside the source program, dense and anchored records, and the linear-parent relative layout.

| Complete compiler input | Original | Packed mirrored | Linear relative | Signed-product relative | Static open selection |
| --- | ---: | ---: | ---: | ---: | --- |
| Height 6, batch 168, seven rounds | 620 | 512 | 506 | 507 | Linear relative |
| Height 10, batch 256, 16 rounds | 1479 | 1210 | 1228 | 1233 | Packed mirrored and anchored mirrored |

The table reports physical greedy cycles. The full comparison uses the same wavefront settings for every arm, with eight groups in flight and round barriers disabled. The full signed-product arm under the default round barriers reaches 1,765 scratch words during allocation, above the 1,536-word limit. All reported physical arms pass native dataflow checks and preserve the observed memory frame on both simulators at seeds 123 and 9241. [Signed-product provider measurements](native-signed-product.json)

### Native CP-SAT controls

Height 6, batch 168 and seven rounds is the smallest ordinary input that admits the currently searched signed-product layout family. The parent requires four consecutive complete tree visits starting at depth 3. Its index lease needs 164 words, so the preceding vector-aligned batch size of 160 leaves the layout unavailable.

The native solver optimizes the complete emitted model for each fixed provider. The open arm first uses the normal static provider selector, then solves the selected complete model under the same settings. Each solve uses one worker, seed zero and four deterministic units with a 240-second backstop. This scheduler revision caps each operation’s latest issue date at 15 cycles beyond its greedy hint where hint bounds apply. Each lower bound and gap below describe that restricted model.

| Reduced input with round barriers | Physical cycles | Native lower bound | Open gap |
| --- | ---: | ---: | ---: |
| Original | 620 | 351 | 269 |
| Packed mirrored | 512 | 321 | 191 |
| Forced linear relative | 506 | 316 | 190 |
| Forced signed-product relative | 507 | 317 | 190 |
| Open, selected linear relative | 506 | 316 | 190 |

All five solves reached search and returned their complete hints. Forced and open linear-relative runs produced identical presolved fingerprints and executable tapes. Presolve reduced the linear model from 28,860 to 28,600 variables and the signed model from 29,105 to 28,845. Both models retained a 190-cycle dual-bound gap. [Native solver and presolve receipt](native-signed-cpsat.json)

### Full native CP-SAT

The full height 10, batch 256, 16-round experiment uses eight groups in flight and disables round barriers. Every arm uses the same one-worker, four-unit deterministic policy and 15-cycle hint-relative ALAP cap.

| Complete full input | Physical cycles | Native lower bound | Open gap |
| --- | ---: | ---: | ---: |
| Original | 1480 | 1185 | 295 |
| Packed mirrored | 1211 | 1101 | 110 |
| Forced linear relative | 1229 | 1105 | 124 |
| Forced signed-product relative | 1234 | 1115 | 119 |
| Open, packed mirrored | 1211 | 1101 | 110 |
| Open, anchored mirrored | 1211 | 1101 | 110 |

All six arms reached search and replayed on both layouts. The static selector retained packed mirrored and anchored mirrored, which tied at 1,211 simulator cycles. The signed arm retained a gap of 119 cycles in the restricted model. The separate graded-plan replay below gives the comparison against the strongest pinned ordinary plan. [Full native solver and presolve receipt](native-signed-cpsat.json)

### Portability to the graded 883 plan

Recompiling the saved plan with reserve VALU shifts and ten justification passes reproduces the exact 883-cycle tape digest. The original passes native dataflow and both physical simulators at seeds 123 and 9241. Discovery sees all groups at both complete record visits. Because this plan already owns record storage, it enters the existing-lease provider, which offers the original plan and linear-relative reindexing. That reindexed arm builds and replays at 901 cycles.

With the signed pair substituted, the standalone-lease guard rejects the saved route configuration. Removing the two affected address carries and the old D3 address forms still encounters the global pointer-mode guard. Disabling all carries for a diagnostic exposes the storage conflict. The signed D3/D5 setup writes 160 words in whole packs, including 40 words of the old D7 interval. The unchanged D7 table writes 384 words. These two layouts require 544 disjoint words in a 512-word Index/Values lease even before the last full-width read. Moving D7 beyond the signed packs also fails the native read-bound check.

The existing linear D5→D7 rebase cannot consume the signed D5 cursor. Its affine equation is unsatisfiable for the four possible branch pairs in 32-bit arithmetic. A new D7 address interface or placement must handle that edge. D7→D9 starts from the existing linear D7 representation, so a per-hop guard could retain it if the relocated D7 region and updated base are proved. [Portability receipt](native-signed-portability.json) · [Graded 883 plan](../../studies/stage1-graded-883-plan.json)

## Complete compiler input

Height 6, batch size 136 and seven rounds give eight parent rows, a 24-word band, and a 125-word full-read extent. The normal provider chooser selected only the relative layout. Its CP-SAT objective was 257 with bound 257 in 0.0000138 deterministic units. It minimizes the largest of four static resource counts divided by capacity, rounding each upward. Counts come from unplaced complete SSA, including setup, and combine scalar and vector arithmetic capacity. Candidate schedules are built and verified afterward.

| Layout | Greedy simulator cycles | Native CP-SAT incumbent | Native CP-SAT bound | Actual deterministic time |
|---|---:|---:|---:|---:|
| Original ordinary graph | 518 | 518 | 285 | 4.000911 |
| Dense mirrored records | 425 | 425 | 261 | 4.002466 |
| Anchored records, mirrored read | 427 | | | |
| Anchored records, anchor read | 425 | | | |
| Forced relative | 420 | 420 | 257 | 4.001059 |
| Open provider stage then chosen relative | 420 | 420 | 257 | 4.001059 |

Each native CP-SAT solve optimized makespan on the ordinary full graph for its selected layout using one worker and four deterministic units. All four solves returned FEASIBLE. Forced and open-selected runs produced identical proto fingerprints and physical tapes. The comparison measures five fewer simulator cycles against the previous best tested layout. Native CP-SAT retained the greedy cycle counts within this budget. Each result passed native dataflow and local and frozen complete-machine replay at seeds 123 and 9241. These experiments used the existing native extension with SHA-256 `9ad023fece2b0187d12584059e09844e122669520f746693639c2396e8f9b7cc`.

## Independent SIMD lookup

At four deterministic units per solve, the exact optional-interval CP model gives the original dense, forced relative and open optima below. Open selection chose dense in all three ties. Each returned tape reproduced all parent and child payloads and preserved the complete ROM on both ABIs at seeds 0, 123 and 9241.

| Inputs | Dense | Relative | Open |
|---|---:|---:|---:|
| Separate flags | 17 | 17 | 17 |
| Packed prefix | 15 | 15 | 15 |
| Parent cursor | 13 | 13 | 13 |
| Parent cursor and loaded parent record | 10 | 9 | 9 |

Run from the repository root with the project Python environment and its native scheduler extension. The complete native CP solver writes objective bounds to its standard output.

```sh
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --cpsat 4
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --shape 6 168 7
PYTHONPATH=. python -m scripts.build_slot run --slot S --who native-product-reduced --purpose "matched reduced CP-SAT" --minutes 8 -- python docs/research/product-record-placement/native_stage.py --shape 6 168 7 --cpsat 4
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --shape 10 256 16
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --shape 10 256 16 --groups-in-flight 8 --greedy-barriers none
PYTHONPATH=. python -m scripts.build_slot run --slot S --who native-product-full --purpose "matched full CP-SAT" --minutes 35 -- python docs/research/product-record-placement/native_stage.py --shape 10 256 16 --groups-in-flight 8 --greedy-barriers none --cpsat 4
# Use the ordinary release extension for the graded base and its provider replay.
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who native-product-portability --purpose "graded 883 provider admission" --minutes 4 -- python docs/research/product-record-placement/native_portability.py
for mode in flags packed cursor warm
do
    PYTHONPATH=. python docs/research/product-record-placement/compare.py --linear-parent --input "$mode" --budget 4
done
```

[Measured stage and replay results](native-stage.json)
