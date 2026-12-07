# Loaded scalar anchors for a compact grandchild record

A compact R7 record supplies the selected D7 node and both D8 children in one VLOAD. The [885-cycle paid source](../compact-child-record/) computes its R7 cursor from the R5 cursor and two branch decisions. This experiment carries an actual pointer in D5 while keeping the compact R7 consumer, its R8 child readout and its R9 WindowFlow continuation.

The new opt-in direct-word record route lowers arithmetic from **52,737 to 52,715 lanes** when all groups use it. FLOW rises from 850 to 914 and the emitted full tape takes **924 cycles**. The best measured complete graph remains the 885-cycle source.

| Fully emitted route | Cycles | Arithmetic lanes | FLOW | LOAD | STORE |
|---|---:|---:|---:|---:|---:|
| Original compact | 885 | 52,737 | 850 | 1,656 | 95 |
| Restore D3 and reorder three-word D5 | 886 | 52,740 | 850 | 1,674 | 98 |
| Four-word D5, computed R7 at all groups | 890 | 52,793 | 850 | 1,685 | 102 |
| Existing copied anchor, arithmetic digit, 32 groups | 892 | 53,021 | 818 | 1,681 | 102 |
| Existing copied anchor, FLOW digit, 32 groups | 893 | 52,773 | 882 | 1,681 | 102 |
| Direct scalar landmark, last 1 group | 888 | 52,796 | 856 | 1,681 | 102 |
| Direct scalar landmark, last 4 groups | 889 | 52,790 | 858 | 1,685 | 102 |
| Direct scalar landmark, 32 groups | 924 | 52,715 | 914 | 1,683 | 102 |

The normal memory contract preserves the tree. The extra 32 D5 fields require the native [restored D3 lease](../restored-d3-packet-lease/): D3 saves and restores three vectors in its tree band, D7 occupies input words [0,384), and D5 occupies [384,512). D5's lookbehind reads stay inside the lease. The fourth field, all setup arithmetic, and the restore operations are included. The four-word control generates the same layout with the old anchor address while R7 continues to use the arithmetic cursor.

**Producer.** For D5 row `j` the direct word is the numerical address one row beyond the rightmost descendant, `I + 12(j + 1)`. This is a scalar landmark. R7 subtracts one of 3, 6, 9 or 12 before dereferencing it. The last landmark can point just beyond D7 because no uncorrected landmark is dereferenced. Fifteen pointer payloads, for rows 1, 3, …, 29, are literally the same SSA registers that address subsequent D7 setup VSTOREs. The rightmost descendant itself, `I + 12j + 9`, never coincides with an aligned D7 setup store. On all-groups FLOW-copy versus direct, live setup ALU instructions fall from 700 to 688. All eight existing R5 parallel-mux FMA substitutions still apply.

**Transport.** The demanded R6 child selects overlap D5 scratch VLOADs by parity. Of the 31 strided groups, each has two final packets whose pointer can survive in place. The other six must copy the pointer before its field is overwritten. The one nonstrided group retains all eight directly. The emitted all-groups SSA therefore has **70 direct scalar VLOAD sources and 186 early copies** feeding the R7 arithmetic. The old vector readout assembles 256 pointer fields. The direct consumer issues eight scalar subtractions and three FLOW selects per group to form the displacement. R7/R8/R9 still perform 256/0/256 VLOADs; the R9 live tree-access engine counts are identical across the matched controls (262 ALU, 102 VALU, 32 FLOW, 260 LOAD).

**Partial coverage.** Selecting fewer groups changes consumer and capture costs. It does not remove setup rows from this straight-line direct lookup. A fixed all-zero tree and just 32 starting input values witness all 32 D5 rows for any chosen lane; the per-row inputs are recorded in the supply receipt. Omitting even one row would require a correct fallback or a different table representation. This bound applies to the one-field direct lookup, not to encodings that can reconstruct the missing value.

## Checks and reproduction

From the checkout root, build its native extension and put the extension directory and checkout root on PYTHONPATH:

```sh
python docs/research/compact-r7-anchor/build.py /tmp/r7-full direct --groups 32
python docs/research/compact-r7-anchor/prove.py /tmp/r7-full/ssa.json
python docs/research/compact-r7-anchor/supply.py /tmp/r7-full/ssa.json
python -m pytest -q tests/test_raw_tree_anchors.py
```

Use `original`, `reorder`, `width`, `copy` or `copy-flow` instead of `direct` to rebuild a control. Ordinary deterministic greedy scheduling emits the tapes. Each build runs physical-to-SSA dataflow, protected-frame checks, and four sample replays. The independent all-input proof for the 32-group graph checks 4,096 lane-rounds and 531,968 histories per header. For numeric pointer fields it rewrites a load to an affine expression only after proving that **every** possible address already contains the corresponding constant under the current temporal memory overlay. All remaining induction checks are the same as for the 885 source.
