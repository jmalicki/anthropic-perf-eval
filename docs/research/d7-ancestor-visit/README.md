# Three ancestor packet visits at D3, D5 and D7

A packed 504-word table makes all 64 D7 address FMAs in the native 883 SSA unnecessary. It also makes payload selection more expensive. In the branchless field-selector model, even an ideal readout needs 576 FLOW issues for D3 through D8. The native control uses 362 FLOW selectors for this entire region, including address selection. A full traversal using the packed table passes the reference-machine check on both headers.

## Measured source

The native 883 SSA from #406 has the following placed tree-access operations. The adjacent physical 881 descendant from #461 has 52,628 arithmetic lanes and 858 FLOW issues. Its later startup and physical rewrites make the 362-issue regional credit an optimistic comparison. The public 861 executes 51,499 arithmetic lanes on the pinned inputs in #471.

| Round | Packet VLOAD | Address FMA | VSELECT | Demanded packet select |
| --- | ---: | ---: | ---: | ---: |
| 3 | 256 | 32 | 90 | 0 |
| 4 | 0 | 0 | 0 | 64 |
| 5 | 256 | 56 | 48 | 0 |
| 6 | 0 | 0 | 0 | 64 |
| 7 | 256 | 64 | 32 | 0 |
| 8 | 0 | 0 | 0 | 64 |
| 9 | 256 | 64 | 32 | 0 |

The proposed D5 always computes two pointer vectors, adding eight FMAs to the existing D5 mix. Its D7 lookup reads a carried pointer selected before the D6 hash bit. This retires 56 net address FMAs, or 448 arithmetic lanes, before predicate conversion, payload routing, table setup or D9 continuation. The three packet visits still cost 768 VLOAD issues.

## Layout and physical addresses

There are 504 independently valued tree words between depths three and eight. Sixty-three records of eight words partition this payload across eight D3 records, 32 D5 records, and 23 possible late records. For a particular D6 prefix, the last visit can choose a pointer for its D4, D2, D1 or root ancestor. The chosen ancestor plus the two previous visits must supply both D7 values and all four D8 values.

The capacity model allows earlier visits to prefetch any number of eligible fields up to the record width. One or two low path bits cannot choose the late ancestor for all 64 D6 prefixes. Three bits suffice. The concrete descriptor uses D4 whenever the D5 bit is zero. Otherwise it chooses D2, D1 or root using the D3 and D4 bits. The independent capacity solver can return a different feasible selector.

The physical model embeds all 63 records in consecutive blocks of eight words starting at the indices pointer. In block units, D2 rank `a` has pointer `15*a + 14`. The D3 block adds `7*(b2-2)`. D4 adds 3 or 6 according to `b3`, and D5 adds `b4-2`. These are the signed two-point factors available from the mirrored low hash bit. The root and D1 blocks occupy 60, 61 and 62. CP-SAT checks an unrestricted embedding using the constructed descriptor as a hint. The executable witness computes the factors explicitly and charges for them.

## Readout lower bound

For each SIMD lane, regard a field from a particular visit and offset as a terminal. All 24 terminals must contribute to some output over the possible input paths. Otherwise that visit's offset could never supply a word, despite full occupancy and disjoint payloads. There are six output nodes, one per depth. The subgraph reachable from six outputs through `g` binary multiplexers can contain at most `6 + g` distinct terminals. This follows by expanding each distinct gate once, which increases the number of reachable references by at most one. Sharing a subexpression cannot improve this bound.

Thus even with free field transposition, free predicate generation, and arbitrary payload permutation, six branchless outputs from these terminals require at least 18 full-width selector issues per group. Across 32 independent eight-lane groups that gives 576 FLOW. Crediting all 362 incumbent selectors to the new layout and charging zero for all its address selection still leaves at least 214 additional FLOW issues. Retaining the rest of the 858-FLOW tape would require at least 1,072 cycles. A fourth read, arithmetic or STORE routing, duplicated payloads, fused hash consumers, and data-dependent control flow change the model.

For the concrete field order, enumerating every ordering of the relevant bits for each depth finds 0, 1, 0, 1, 3 and 35 reduced ordered mux nodes. The six chosen trees contain 40 distinct gates altogether. These counts measure the chosen descriptor and ordered-tree builder. The 18-gate bound applies to every field ordering under the assumptions above.

## D9 continuation

A single constant-factor FMA on the physical D5 pointer cannot recover the D9 address, even when its addend may depend freely on the ABI and all four later bits. Hold those bits fixed and compare consecutive D5 ranks 0, 1 and 2. Their physical block numbers are 1, 2 and 4. The input word-address differences are 8 then 16, while the required mirrored D9 addresses both differ by −16. A modular multiplier satisfying the first difference gives −32 for the second. This contradiction also applies with 32-bit wraparound. The earlier D4 and D2 pointers each collapse multiple D5 ranks. A different embedding or additional address state could change this conclusion.

## Full-size execution

The witness first saves all 256 input values, then materializes the complete table. Each group issues the three sets of eight packet VLOADs and transposes fields with paid scalar copies. Its D7 address uses four FLOW selects, including the shallow ancestor pointer. D9 reconstructs the mirrored rank with eight vector FMAs from the nine path bits. It subtracts the rank from the header-relative tree endpoint for the real D9 load and converts back to the ordinary node index for the following round. The rank carry is necessary work in this implementation. The restored indices and values match the entire reference memory on the extended and frozen headers, seeds 123 and 9241.

The deliberately serialized benchmark tape executes 25,242 cycles in each run. It issues 11,997 VALU, 6,144 ALU, 3,885 LOAD, 2,648 FLOW and 568 STORE operations. The tape exercises the actual load ranges, hash traversal, D9 exit and output restoration. The 881 incumbent remains the scored comparison.

Run from the repository root with the project Python environment.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who ancestor-layout --minutes 1 --purpose 'check physical geometry and capacity' -- python docs/research/d7-ancestor-visit/solve.py
PYTHONPATH=. python -m scripts.build_slot run --slot any-build --who ancestor-witness --minutes 2 --purpose 'replay the full traversal on both headers' -- python docs/research/d7-ancestor-visit/witness.py
python docs/research/d7-ancestor-visit/audit.py /path/to/883.ssa.json
```
