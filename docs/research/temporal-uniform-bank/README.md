# Reversible backing for uniform vectors

On the full 983-cycle native R6-bank and rank source, moving one broadcast to a reversible memory bank removes eight arithmetic lanes. The replacement adds ten LOADs and nine STOREs, with all other instructions kept at their original dates. Forced and open placement return the same tape. Both benchmark ABIs pass the frame-preserving checks against the reference on seeds 123 and 9241. Symbolic execution also checks the operands of every retained source instruction and every word affected by either tape for arbitrary Tree and Values words, with the benchmark's zero-initialized Indices. [Source experiment](https://github.com/jmalicki/anthropic-perf-eval/pull/885) · [Checked placements and replay receipt](receipt.json)

| Fixed native calendar arm | Broadcasts removed | Arithmetic lanes | LOAD | STORE | Cycles |
|---|---:|---:|---:|---:|---:|
| Original | 0 | 52,954 | 1,690 | 1,599 | 983 |
| Force at least one replacement | 1 | 52,946 | 1,700 | 1,608 | 983 |
| Open | 1 | 52,946 | 1,700 | 1,608 | 983 |

The selected broadcast is SSA operation 58 at tick 134. Its source depends on the input and is still resident in scratch word 1353 when all eight new scalar stores issue. Eight paid LOAD constants provide addresses 8 through 15. A VLOAD saves those Tree words at tick 54, the scalar stores fill the bank at ticks 55–58, and another VLOAD into the original output span issues at tick 126. A final VSTORE puts the original eight words back at tick 852. The saved words and base pointer remain live until that store. Scratch leases preserve every original read and stay within the existing 1,536-word file. [Fixed-calendar solver and proof](study.py)

## Reach at 860 cycles

The rank projection starts at 51,553 arithmetic lanes in an interval that has room for 51,480. That projection retains 21 broadcasts, of which only seven can add a fresh VLOAD writing the same scratch lanes while all other original 983-cycle issue dates are fixed. The other fourteen need their output by tick 15, and the first vacant LOAD slot is tick 45. Even with preinitialized memory, free pointers, and unlimited STORE setup, the seven sites could remove at most 56 arithmetic lanes. That would still leave 17 above capacity. This bound is conditional on the pinned instruction dates and same-destination replacement form. The optimistic projected graph retains 1,142 LOADs and 575 STOREs in total, so the issue counts alone leave room for new backing under a different calendar. [Projected broadcast references](refs.json) · [Exact slot windows](receipt.json)

Disposable Index memory has two common absolute words untouched under either original header layout. A temporary panel must survive to its reload while ensuring every original memory reader still reads its prior word version. The conservative scan treats possible loads as readers, possible stores as destructive, and only definite stores as ending a protected read interval. Only tick 45 through 53 can reload a disposable Index panel, even before charging the setup STOREs. The finite placement catalog offers one reproducible Index lease and one reversible Tree lease per reload date when available. Its bounds apply to that catalog. The direct fixed-calendar LOAD bound above is independent of the bank and setup enumeration.

## Reproduction

Produce the full native `all-children/a-carry/kernel.json` with the rank comparison commands from the pinned source study. [Source generation](https://github.com/jmalicki/anthropic-perf-eval/blob/b3f347fe/docs/research/store-routing-887/README.md#reproduction) The checker pins the instruction hash before solving. It builds no native code and uses single-worker CP-SAT with seed zero and a budget of 0.1 deterministic units per arm. The checked alternatives change a compiled physical tape. A native SSA implementation would need to expose the save, staging, reload and restore operations as a single guarded alternative and allocate their live ranges alongside the existing broadcast.

```sh
d=docs/research/temporal-uniform-bank
PYTHONPATH=. python scripts/build_slot.py run --slot S --who uniform-bank --purpose uniform-bank --minutes 5 -- \
  python "$d/study.py" "$SOURCE/all-children/a-carry/kernel.json" "$d/refs.json" --output "$OUT"
```
