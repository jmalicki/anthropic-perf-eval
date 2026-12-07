# Scheduling the paid R9/R10 bank route

The ordinary native compiler binds one R9 low-bit address FMA per
eight-item group to both the R9 windows and the next R10 address FMA.
The paid route drops the former FMA and retains the R10 address FMA.
Each R9 window then places its node in lane 7 or 6, while each R10
window places it in lane 7 or 5. Bank stores pack the displaced column,
an additional VLOAD reads it back, and VSELECT chooses that column or
the preserved lane-7 row. The native SSA binding and exhaustive
dual-ABI window geometry are in the preceding cost study.
[Native R9 cost and geometry](https://github.com/jmalicki/anthropic-perf-eval/pull/744)

## Reduced physical choice

The single CP-SAT model has optional intervals and a route Boolean.
The fixed controls constrain that Boolean and the open model chooses
it. Every physical scratch word and bank memory word has separately
derived RAW, WAR and WAW constraints. WAR allows reading the old
version in the same bundle as the next write. This permits a scalar
STORE to capture its displaced column at the end of the corresponding
scratch lifetime, even when the next VLOAD overlaps that word in the
same bundle. The original arm keeps the lane-7 result row for each
round as an observed scratch live-out. Physical placement is fixed
before the solve. The result retains issue costs for both arm-specific
address arithmetic and the shared seven literal loads and scalar
address additions in the paid setup.

Both arms contain an initial VLOAD of the borrowed bank and a final
VSTORE restoring its input. This is an isolated full-memory replay.
The full native costs below grant the paid arm reuse of the kernel's
existing initial Values read and final Values write in their original
roles. The reduced R10 address has the true input bias and a one-cycle
handoff from R9. It holds the intervening hash and all other parts of
the kernel outside the model.

| Reduced arm | Exact cycles | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 18 | 3 | 2 | 18 | 1 | 0 |
| Forced bank | 24 | 10 | 1 | 27 | 17 | 2 |
| Open, chooses original | 18 | 3 | 2 | 18 | 1 | 0 |

The R7 probe uses an observed native address three words before the
bank. Only probe columns 0–2 feed the default fixture. A forced
schedule that reads the physical eight-word R7 packet strictly after
the first overwrite of bank word 0 remains optimal at 24 cycles and passes
whole-memory replay. Adding a consumer of column 3 adds a WAR edge
and makes that forced reorder infeasible. An unforced paid schedule
with column 3 observed also passes physical replay. The normal
compiler's pre-scheduling lane proof independently derives the
corresponding native R7 distinction.
[Native demanded-lane dependence proof](https://github.com/jmalicki/anthropic-perf-eval/pull/749)

Each feasible tape passes all 32 native input groups from the
reference history, across both ABIs and four seeds. It checks the
complete memory image, both rounds' node payloads, and the observed
R7 lanes, for 256 physical replays per arm.

## Full kernel resource screen

The forced-LOAD baseline is the exact native source at 849 FLOW
issues. Each group adds two LOAD, sixteen STORE, and two FLOW issues,
and retires one eight-lane FMA. The first group pays seven shared
literal loads and seven scalar address additions. Only the last
selected group also retires the original eight-lane minus-one
broadcast. These charges model the bank arm before attempting a
whole-kernel scratch placement or schedule.

| Full source routes | Groups | LOAD | STORE | FLOW | Actual pooled lanes | With independent optimistic credits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original | 0 | 1,667 | 95 | 849 | 52,655 | 51,887 |
| Forced bank | 32 | 1,738 | 607 | 913 | 52,398 | 51,630 |
| Best open subset under native FLOW cap | 5 | 1,684 | 175 | 859 | 52,622 | 51,854 |

The optimistic column starts at 51,887 after crediting all 64 R3/R14
lookups and the root mixes for free. Even if the bank route gets all
32 paid arms and its shared seven ALU issues for free, the remaining
51,623 arithmetic lanes exceed the 51,600 capacity of 860 cycles.
The paid full route needs at least 30 further arithmetic-lane
retirements with that optimistic work already removed. Against the
unchanged native FLOW budget, at most five bank groups fit. A
whole-kernel solve cannot establish an 860-cycle tape for this
family under those assumptions, so this study runs only the exact
reduced solve. No full-tape splice or compiler-level bank allocator is
claimed.

Run from the repository root with the project's Python environment.
The single-worker solver has a deterministic budget of 1.0 per run.
Pass `--tapes` to include the actual physical instructions.

```sh
PYTHONPATH=. python docs/research/r9-bank-schedule/schedule.py
```
