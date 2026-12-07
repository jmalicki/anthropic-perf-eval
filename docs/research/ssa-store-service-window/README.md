# STORE pressure between a producer and the downstream reload

The ordinary layout chooser's soft-window finalist scores 877 and emits a 983-cycle program. Its 27 routed children add 432 scalar STOREs to the 1,024 R7 STOREs. All 1,456 have at least 63 ticks of upstream work and 106 ticks of downstream work in their placed SSA dependency graph. At two STOREs per tick their issue window needs another 728 ticks, giving a lower bound of **897** for that graph. Considering only scratch data and memory read-after-write dependencies gives **891**. The fixed-window finalist routes four children and its STORE window gives just 713, below its 880 projected score.

| Placed source | Emitted cycles | Scratch RAW | Scratch and memory RAW | All declared memory dependencies | Region-local dependencies |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fixed-window finalist | 941 | 620 | 707 | 713 | 708 |
| Soft-window finalist | 983 | 804 | 891 | 897 | 892 |
| Fixed finalist, selected mux cohort | 942 | 620 | 707 | 713 | 708 |
| Typed control, selected mux cohort | 886 | 684 | 771 | 777 | 772 |

The latest two-bit path reranking scores its finalists 881 and 878, and emits 942 and 988 cycles. Independent extraction on those exact new graphs again gives STORE floors 713 and 897, at the same release and drain. The two hashes and component counts are in `path-measured.jsonl`.

The third column drops all memory dependencies. The fourth retains an edge from a store to its reload and the downstream consumers. The last two columns also retain applicable memory write hazards. The region-local column discards every edge incident on a global operation or a different group. Each entry is a lower bound for the same STORE port. The 939-cycle tape in the companion study physically retimes the 942-cycle native program. It is a different scheduling family.

## Conditional price

Six placed bodies provide source witnesses for two local implementation costs. At the common window from tick 60 through tick H−105 inclusive, every group contributes 32 compulsory stores. Groups with the dedicated child route contribute 16 more. There are 29 positions with both witnessed local costs and three with the 32-store cost alone. Each local proof reads only the selected component's edges. Thus 2^29 route masks in the Cartesian product of these component menus satisfy

```text
2 × (H − 60 − 104) ≥ 32 × 32 + 16 × selected child routes
```

At H=877 this allows up to 25 dedicated routes. The observed selection of 27 needs at least 892 cycles even after dropping all inter-group edges. At 24 dedicated routes the row gives 868 cycles. Recompilation may change the local operations or edges. A chooser can price a branch when it carries those component proofs, or check complete candidates against their newly materialized source. An extrapolation solely from route count has no certificate for a different graph.

## Matched chooser experiment

The optional STORE row re-ranks the soft-window choices. The selected soft finalist improves by 37 physical cycles. The ordinary 929-cycle fallback still wins both portfolios.

| Stage1 policy | STORE row | Proved Stage1 score | Selected dedicated groups | Native cycles | Physical cycles after retiming |
| --- | --- | ---: | ---: | ---: | ---: |
| Soft | Off | 877 | 27 | 983 | 983 |
| Soft | On | 878 | 20 | 947 | 946 |
| Fixed | Off | 880 | 4 | 941 | 936 |
| Fixed | On | 880 | 4 | 941 | 936 |
| Ordinary fallback | | | 0 | 932 | 929 |

The soft selections both use 7 A and 25 B address forms. The revised route spends 1,407 STOREs instead of 1,519, uses seven fewer LOADs and the same 889 FLOW slots, and spends 56 more pooled arithmetic lanes. Peak scratch falls from 1,478 to 1,455 words.

The standalone replay uses the committed 32-group Stage1 fixture. Its work coefficients and the measured child deadlines are ranking inputs. Six normal native builds materialize each A/B/C form with the dedicated route off and on. All six cover all 32 groups. Each group's two witnessed STORE charges are 32 and 48 in the common window. The master charges only entries present in the catalogue. Before accepting each priced placement, the verifier recomputes its charges from the actual mixed source. A different compiler graph needs its own certificate. A refused arm leaves the ordinary fallback eligible.

Each master uses one worker and a one-unit deterministic budget. The soft tie-break searches return FEASIBLE at approximately 1.00004 and 1.00000 units. Separate matched pressure-only searches prove the stated Stage1 scores. A scalar score in this master concerns the projected component product, with its chosen fixed or soft deadline policy. The full native or physical scheduling problem has a different feasible set. The exact native STORE bound for the soft 27-child body is 897. For the new 20-child body that bound is 841.

The complete replay starts at the ordinary compiler entry. The fixture pins the ordinary SSA and issued tape. The chooser does not require the original discovery script, unpublished compiler changes, a saved candidate kernel or dates from the historical typed plan. Use a CP-enabled project native extension, the repository Python and separate build/solver slots. The prepare stage requires a new output directory.

```sh
export PYTHONPATH="$NATIVE_MODULE:packages/cpsat_lab:."
study=docs/research/ssa-store-service-window
trial=/new/task/path/store-trial
python scripts/build_slot.py run --slot any-build --who review --purpose templates --minutes 2 -- python "$study/trial.py" prepare "$trial"
python scripts/build_slot.py run --slot S --who review --purpose masters --minutes 1 -- python "$study/trial.py" choose "$trial"
python scripts/build_slot.py run --slot any-build --who review --purpose compile --minutes 2 -- python "$study/trial.py" place "$trial"
python scripts/build_slot.py run --slot any-build --who review --purpose verify --minutes 2 -- python "$study/trial.py" audit "$trial"
python "$study/check_provenance.py" "$trial"
python scripts/build_slot.py run --slot S --who review --purpose exact-toy --minutes 1 -- python "$study/check_store_choice.py"
```

The study binds each saved ranking to the source and template digests, STORE window, policy, objective and deterministic budget. Each placement is linked to both ranking files and its emitted SSA and kernel. Tests reject a missing comparison arm, a changed window, mixed budgets and mislabeled source choices. Sixteen independently scheduled two-group products cover both literal polarities, differing form prices and all route combinations. A missing component price contributes zero.

## Method and scope

The analyzer uses per-operation dependency IDs and the explicit RAW/WAR/WAW edge latencies from the placed native SSA export. It omits all select implementation-specific edges, ignores missing producers, and verifies the STORE opcode and identity inventory against the lowered body. Forward and backward longest paths give a release and a required number of following ticks for each unit STORE. The existing CP-SAT Lab unit-job window search selects the strongest pair. The original clocks serve only as a witness check after derivation. Neither the schedule's scratch addresses nor the incumbent's start dates enter the bound.

The certificate covers scheduling of those compulsory SSA operations with those retained edges. Additional memory ordering, scratch reservations, private producers or stronger engine assignments can increase its floor. Different source selection, dead-store elimination or a lowering that removes a charged issue requires new evidence. No global optimum of the compiler portfolio is claimed.

## Reproduction

In the companion layout study, use the placed pre-retiming `ssa.json` for each candidate. File digests and charges appear in `measured.jsonl` and `components.json`. From the checkout root run

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/ssa-store-service-window
python "$study/measure.py" "$portal"/portfolio/{fixed-window,soft-window}/ssa.json "$portal"/cohort3-{fixed,typed}/selected/ssa.json
python "$study/components.py" --window 60 104 "$portal"/{matched-ordinary,ordinary-dedicated-physical,portfolio/fixed-window,portfolio/soft-window,cohort3-fixed/selected,cohort3-typed/selected}/ssa.json
python scripts/build_slot.py run --slot S --who reviewer --purpose store-service --minutes 1 -- python "$study/check.py"
```

The independent two-group model has two setup ticks, a guarded number of STOREs, and two trailing ticks forced by actual reloads and consumers. All four materialized route combinations have exact CP-SAT optima 5, 6, 6 and 7, matching the diagnostic. Each used one worker and at most 0.000026 deterministic units against a 0.125-unit budget.
