# Retiming the native group-31 dispatch splice

The ordinary compiler tape runs in 883 cycles. The paid group-31 dispatch
splice runs in 903 because all 20 executed setup and dispatch ticks are
inserted before original tick 854. A fixed-register CP-SAT region recovers
12 cycles, giving a replayed dispatch tape at **891**. With the original
implementation also available, the optimum is **883** and the solver keeps
the ordinary code. [Native splice and pinned input](https://github.com/jmalicki/anthropic-perf-eval/pull/739)

| Scheduling choice | Region optimum | Whole tape | Deterministic time |
| --- | ---: | ---: | ---: |
| Ordinary | 29 | 883 | 0.856 |
| Forced paid dispatch | 37 | 891 | 0.582 |
| Open | 29 | 883 | 0.006 |

All arms used one worker, seed 0, a 49-tick local horizon, and the same
2-unit deterministic budget. Each selected tape passed the local and frozen
Machines on seeds 0, 67, 123 and 9241. Replay checked all memory against
the ordinary tape, reference values, and the protected prefix and tail.
The [receipt](receipt.jsonl) records source charges, path certificates,
relocated dispatch timing, bounds and tape fingerprints.

## Boundary and issue prices

The region spans original ticks `[845,874)`. The complete earlier tape
stays at its original clocks. The suffix is unchanged and keeps its internal
calendar, starting at the optimized region exit. Physical scratch and memory
edges into and out of the region become live-in releases and deadlines
relative to that exit. Common source slots use one clock in both arms.
Each dispatch family occupies one tick with six scalar issues and one
control issue, and the four family ticks follow the indirect entry jump
consecutively. The scheduler may place common work into a case tick; lowering
places it in all 64 physical cases of that family.

The two ABIs' original tape footprints are proved with the abstract memory
checker. The alternate's extra header and record reads have exact addresses.
A changed or tainted original address is treated as potentially aliasing any
original memory operation. The model preserves old-value reads within each
bundle and orders possibly aliasing stores in their source order. The reported
optima apply to these source orders, case geometry and fixed registers.

| Engine | Ordinary issues | Forced dispatch issues |
| --- | ---: | ---: |
| ALU | 348 | 400 |
| VALU | 174 | 176 |
| LOAD | 28 | 32 |
| STORE | 7 | 7 |
| FLOW | 27 | 30 |

At this cut, the selectable dispatch adds three FLOW issues to the common
time window. This yields the valid capacity price
`region_ticks >= 27 + 3 * dispatch_selected`. Several independently
discovered groups can share a resource row when their original, replacement
and common slots are counted once inside the same checked window. Reusing a
table setup changes that accounting; the single-site price gives no
per-group savings or slowdown estimate for other cuts.

## Why the remaining eight ticks persist

Physical scratch word 1 begins the third Boolean vector. Its writer has an
earliest time of 853 in the preserved native graph. The dispatch key FMA
reads it, and the forward path from that FMA through the case chain and
downstream consumers requires 28 more ticks including issue. This certifies a
37-tick span in the region. Removing just that edge leaves the same 37-tick
precedence floor. The independent tight path runs through last use of
scratch word 40 by a native right shift and the dispatch broadcast that
overwrites `[33,41)`.

A second fixed-register conflict holds the native VLOAD into `[318,326)`
until the last case reads the dispatch table at `[319,343)`. The two
operations can share the final case bundle because it reads the old table
version. In the 891-cycle witness, the paid setup moved earlier and the
four cases execute at ticks 862–865. The remaining penalty involves both
key availability and fixed address reuse. Changing either by itself need
not recover it.

## Reproduce

Generate the exact ordinary `KERNEL` and trial tape using the pinned
[placement recipe](https://github.com/jmalicki/anthropic-perf-eval/blob/4f8b795c2ba99a57d354b1a3216e041e17aa53f0/docs/research/ssa-gather-fields/packed-placement.md).
Set `TRIAL` to the resulting tape and `PLACEMENT` to the associated receipt.
The checker pins both tapes and the placement fields it consumes.

```sh
study=docs/research/native-dispatch-boundary-schedule/study.py
PYTHONPATH=. python "$study" "$KERNEL" "$TRIAL" "$PLACEMENT"
PYTHONPATH=. python -m scripts.build_slot run --slot S \
  --who native-dispatch-cut --minutes 6 --purpose 'Matched regional scheduling' -- \
  python "$study" "$KERNEL" "$TRIAL" "$PLACEMENT" --solve
```
