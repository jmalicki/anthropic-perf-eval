# Dedicated child reload bank and unobserved sink writes

The [888-cycle recipe](stage1-graded-888-plan.json) uses a separate eight-word reload bank for round 6, groups 6 through 17. These children and the four round-7 reload banks share one eight-word sink. The round-7 selector is rebuilt when the round-6 bank differs. The straight-line scheduler can reorder writes to different live banks when their only common destination is a sink word that a later unconditional store overwrites. Both new options default to false.

| Full graded kernel | Arithmetic lanes | LOAD | STORE | FLOW | Peak scratch words |
| --- | ---: | ---: | ---: | ---: | ---: |
| 889, two children sharing existing banks | 53,070 | 1,661 | 1,119 | 858 | 1,483 |
| 888, twelve children with a dedicated bank | 52,999 | 1,672 | 1,279 | 860 | 1,501 |

The 888-cycle kernel passes the upstream frozen correctness and speed suites. The four pinned records verify the exact emitted tape, both header layouts, dataflow and the frozen frame. Full temporal equivalence against 890 proves the 256 outputs and final memory outside disposable indices on each layout, with zero SMT queries.

## Memory dependency certificate

A candidate is an exact one-word conditional store to either a bank word or a sink word. The pass matches pairs with different bank words, the same sink word, and no bank equal to that sink. It checks the straight-line memory stream for a definite, full-width covering write. Any possibly aliasing read between the first store and that cover invalidates the certificate, including a vector-load overread. The second conditional write must also precede that cover. Before issuing a certificate, the pass checks the width of every memory operation and its physical extent against the build shape. If a footprint could cross into an unrepresented region, the whole program keeps conservative WAW ordering. This covers observers before the first write or after the restore that could otherwise be rescheduled into the interval. Observation and control-transfer operations also disable the optimization. All edges involving the covering store, true bank aliases, and read dependencies remain eligible for the usual dependency calculation.

The full graph omits 36,864 sink-only WAW edges compared with the same emission with relaxation disabled. The 888 calendar actually reverses 3,032 of them. The other 33,832 maintain source order. The full native CP-SAT model and greedy both receive the dependency graph from the same compiler pass. A deterministic real CP-SAT unit test proves a small two-bank schedule optimal in three cycles with the conservative edges and two cycles with relaxation. The 888 tape was produced by native greedy. The full native CP-SAT model initially generated a complete hint at 890. An unrestricted one-worker run with that hint returned 890. A separate makespan-only export without precedence compaction retains the legal graph and all scheduling choices. We transferred the native tape's 13,207 issue cycles, physical shifts and split-lane placements, and select and constant forms. Fixing only these primary decisions while solving the remaining auxiliary variables certified the complete 888 calendar at 0.02555449 deterministic units. We then installed the full assignment as a hint in the original model, restored free variables, and ran one worker for a budget of 20 deterministic units. CP-SAT published the complete hint and finished FEASIBLE at 888, lower bound 884, after 20.00156608 deterministic units. It did not find a faster schedule.

## Remaining cost against public 861

Independent frozen execution on seeds 123 and 9241 measured 2,064 index/address lanes versus 1,248 for public 861, 544 payload-routing lanes versus 12, and 232 broadcast lanes versus 48. Each kernel spends 40,960 lanes in the primary hash. Across all roles, 888 spends 1,500 additional arithmetic lanes, equivalent to 25 cycles. Idle lanes total 281 versus 161, equivalent to two additional cycles. With 60 arithmetic lanes per cycle, even perfect packing of the 888 work takes at least 884 cycles. The public program serves as an instruction-work comparison. The protected memory frame is independently verified on the native kernel.

## Replay

Run the four native pins from the project environment in a build slot.

```sh
python scripts/build_slot.py run --slot any-build --who replay-888 --purpose 'Replay four native records' --minutes 15 -- python -m pytest -q tests/test_891_incumbent_pin.py
```
