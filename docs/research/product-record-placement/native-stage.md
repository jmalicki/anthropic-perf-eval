# Derived layouts in normal record-provider selection

The existing `emission_structure refine --provider-family packet-records` stage now offers a parent-relative layout for compatible record pairs. Eligibility comes from the original unplaced SSA. The existing recognizer requires consecutive complete tree visits with a logical use in every vector group. The producer rebuilds both tables and every reader through the native packet-record contract. The offer uses exclusive disposable index storage under a mirrored values-only kernel. The dense, anchored and original programs remain available.

## Placement and access proof

Let there be N parent rows. A row in any band has stride equal to the larger payload width. Round N times that stride up to a complete STORE block to obtain B. Parent row i starts at 2B + stride × i. Child access reads parent + step[high] × (low − 2), with steps −B and B. For the four Boolean cases this places one whole child band at each of 0, B, 3B and 4B. The terminal word of every full-width vector read and the terminal word of every STORE block must fit the lease. The allocator also supports unequal widths, exercised by the independent ROM's parent triples and child quadruples.

Both producer and consumer use Rust's existing bilinear packet descriptor. Native validation checks the parent table's location, its stride, user coverage, record-word collisions, full read extents and cross-table STORE blocks. During final admission the exported SSA must show that each eight-lane child address uses the address of its own earlier eight parent reads as its actual FMA addend. The existing dataflow verifier and physical memory replay then run. The reduced benchmark compares all memory outside its disposable index array on both supported headers.

This is the linear-parent subset of the product grammar. Rust's existing bilinear descriptor requires its source table to have a linear stride. Substituting an arbitrary nonlinear first-level map would require extending both producer placement and parent-cursor emission. An immutable ROM in the independent example carries the chosen layout as part of its input. Native setup and initialization are included in the reduced benchmark.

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
for mode in flags packed cursor warm
do
    PYTHONPATH=. python docs/research/product-record-placement/compare.py --linear-parent --input "$mode" --budget 4
done
```

[Measured stage and replay results](native-stage.json)
