# Joint presence and whole-calendar service in #518

The full graded 883 input has 62 pre-existing structural choices. The expanded model adds 88 packet-bias choices. Every added bias arm exchanges eight arithmetic lanes for two FLOW issues after its private original bias select retires. Any R9 replacement uses the same two optional VALU setup operations. The prices depend on which issues actually enter the native cumulatives.

| Source | Whole-calendar rows added | Incumbent / CP-SAT lower bound | Deterministic time |
| --- | --- | ---: | ---: |
| Compact, 62 choices | No | 883 / 880 | 4.0025 |
| Compact, 62 choices | Yes | 883 / 880 | 4.0014 |
| Expanded, 150 choices | No | 883 / 867 | 4.0010 |
| Expanded, 150 choices | Yes | 883 / 876 | 4.0008 |
| Expanded, all 88 added choices fixed to original | No | 883 / 867 | 4.0009 |
| Expanded, all 88 added choices fixed to original | Yes | 883 / 878 | 4.0009 |

Every arm uses one worker, seed zero and a four-unit deterministic budget. The expanded open run retains all 150 menus and selects their original arms for the reported incumbent. Native replay loads the full solver assignment against the source export, lowers it and checks both headers at seeds 123 and 9241. The enhanced assignments lower to the same ordered 883 tape as the control, including the expanded open assignment whose coordinates differ from the earlier fixed run. The stored-word proof covers the benchmark headers and zero initial Indices on both ABIs. The receipt contains exact model and tape digests and deterministic times.

## Why the rows hold

For each cumulative with capacity C, the checker reads the actual interval rows and unit demands. Each charged interval has unit duration and a start in [0, M), where M is the original makespan variable. The clock proof uses the signed difference constraints in the exported model and, where needed, an implication conditioned on the actual interval presence literal. A fully verified source assignment supplies nonnegative arc slacks for Dijkstra. The potential cancels when converting the distances back into inequalities, so the proof places no dates from that assignment into the solve. An omitted interval contributes zero to its resource estimate.

On each resource, the sum of the charged issue indicators is at most C times M. The pooled row adds arithmetic lanes and four times FLOW against capacity 64 per tick. It prices mandatory and optional issue indicators directly. For a negative presence literal, its term is the weight times (1 − x). Each shared optional operation has one interval and gets one charge even if several arms require it. The original Boolean ownership constraints remain in the model. Five whole-calendar inequalities survive the source-domain redundancy check. The original choice declarations, horizon, liveness, dependencies and complete embedded hint remain intact.

The separate Boolean relaxation copies the source Boolean constraints and discards clocks except for M. It certifies 876 with the single pooled row. With all five rows it certifies 876 for open and 878 for the 88-original slice. The relaxation caps M at the verified incumbent 883, which still contains every candidate that could beat these floors. The five rows in the actual 4-DT experiment conservatively omit 67 optional CSE suppliers. Authenticating each supplier's selected-consumer cover prices all 67 in the separate relaxation and gives the same two floors. None of those suppliers issues in the checked 883 tape. This certificate is scoped to the exact native protobuf. For example, it does not establish that 876 is feasible or that the reported 883 incumbent is optimal in the expanded family.

The five-row open Boolean witness selects 137 nonoriginal arms, including
75 of the 88 newer menus, with either coverage. The corresponding fixed
witness changes two earlier menus and none of the 88 newer ones. These
counts come from the solved Boolean coordinates. The full native 883
assignments use the original arm for every menu. The Boolean driver
writes each projection's assignment and its digest.

## Raw work across the full choice set

With the native Boolean ownership constraints retained, minimizing ALU + 8 × VALU + 4 × FLOW directly gives **56,041** charged units across all 150 menus. The complete-coverage projection prices all 43,394 native unit intervals. It reaches an optimum in 0.002386 deterministic units, and a separate feasibility solve at or below 56,040 is infeasible in 0.000723 units. The slice fixing the 88 newer choices to their original arms has the same raw floor. This projection omits timeline constraints and separate resource budgets, so its minimizing selection does not establish a realizable schedule.

The raw-work objective exists even if a pooled scheduling row is redundant
at the source floor. The two-menu fixture at fixed makespan 5 drops every
projected service row and still certifies raw minimum 20, with a separate
infeasible cutoff at 19.

The stock machine supplies at most 64 of these units per tick, or **55,040** at horizon 860. This native family needs to retire at least **1,001 charged units** to fit that pooled service limit. For comparison, the [measured public 861 tape](../../studies/public-861-endpoint-bound.md) spends 51,499 arithmetic lanes and 849 FLOW issues, or **54,895** units under the same price. Its observed work provides a separate comparison and does not change the native-family certificate.

The independent two-menu control enumerates exact horizons 4, 3, 3 and 5. Its source and projected solves match all four. Removing its shared setup charge weakens the open relaxation from 3 to 2. The reduced fixture uses only unit issues, resource caps and actual alternative and shared-setup clauses.

## Reproduce

Use a native module that emits the named source digests with `build.py`. Set `OUT` to the scratch directory used by the [source export commands](../r5-joint-bias.md#reproduction), which create `expanded` and `compact`. Run the solve and native replay commands in separate Python processes. The checker validates the source hash and authenticates all coordinates of its embedded feasible 883 hint, including fixed coordinates omitted from hint storage. It checks each resulting solver assignment against the original native constraints.

```sh
study=docs/research/joint-bias-model
export PYTHONPATH=".:packages/cpsat_lab:docs/research/native-proof-strength:docs/research/joint-packet-payload"
python "$study/whole_service_control.py"
python "$study/whole_service.py" "$OUT/expanded/model.pb" "$OUT/projection" --old-count 62 --budget .25 \
  --expected-sha d18cb23640169f5bce454d630966a63b0b5c992f36ca86cb1d3f68ded8860713
python "$study/whole_service.py" "$OUT/expanded/model.pb" "$OUT/covered" --old-count 62 --budget .25 --cover-consumers \
  --expected-sha d18cb23640169f5bce454d630966a63b0b5c992f36ca86cb1d3f68ded8860713
python "$study/whole_service.py" "$OUT/expanded/model.pb" "$OUT/raw-work" --old-count 62 --budget .25 --cover-consumers --raw-work \
  --expected-sha d18cb23640169f5bce454d630966a63b0b5c992f36ca86cb1d3f68ded8860713
python "$study/whole_service.py" "$OUT/expanded/model.pb" "$OUT/enhanced-expanded" --old-count 62 --budget 4 --full \
  --expected-sha d18cb23640169f5bce454d630966a63b0b5c992f36ca86cb1d3f68ded8860713
python "$study/whole_service.py" "$OUT/compact/model.pb" "$OUT/enhanced-compact" --old-count 62 --budget 4 --full \
  --expected-sha ad492b3032ef1fe35345615070aa4e64c7e7ba7b062ead72ea32b2bdbee62203
```

For native replay, place the original export at `REPLAY/model.pb` and the chosen complete assignment at `REPLAY/solution.json`. Invoke `build.py expanded OUT --replay REPLAY` or the corresponding `shallow` arm with the native extension on the Python path. The native replayer checks exact source protobuf bytes before allocation.

## Transfer control with a mux and payload bank

The staged 886 input from the [pressure warm-start compiler experiment](https://github.com/jmalicki/anthropic-perf-eval/blob/01f6d4543bc1bfcb45fbe54efd72a2329a93c7cf/docs/research/native-arm-pressure/README.md#compiler-entry) contains 94 binary mux choices and one three-arm payload-bank choice. It uses the typed graded 888 plan. Automatic bank discovery and schedule generation supply the checked 886 assignment. The stock and one-row runs receive this same complete assignment as a hint and preserve all 95 menus. The pooled coefficient and its source proof are unchanged in meaning from the bias study.

| Arm | Incumbent / CP-SAT lower bound | Deterministic time | Branches |
| --- | ---: | ---: | ---: |
| Stock | 886 / 879 | 2.000273025 | 8,370 |
| One pooled row | 886 / 879 | 2.000375733 | 8,360 |

Both arms retain the exact complete assignment that had already lowered and replayed on both ABIs. The Boolean pooled projection prices all 44,838 modeled issue intervals and proves 56,177 raw units, which implies only 878 cycles at capacity 64. The 879 in the table is the bound returned by the full CP-SAT search on this source at the matched budget. A separate [endpoint and port-window certificate](https://github.com/jmalicki/anthropic-perf-eval/blob/74e43a3c0924c485a7c409ac80b1261959ce59c1/docs/research/dependent-packet-mux/interior_service.py), re-derived on this exact public model, proves 882 by requiring 52,681 arithmetic lanes against capacity 52,659 at horizon 881. The transfer solve includes the single whole-calendar row only. The stronger endpoint certificate is a separate result.

Start with the retained native `model.pb` and complete compiler-generated `solution.json` from the 886 pressure-warm replay directory. To regenerate those files, use the linked compiler entry at the pinned revision with `stage1-graded-888-plan.json` and `cpsat_pressure_warm=2.0`. Supply the plan's R3 address forms and fill missing R4/R15 strided-select entries with two levels as in the public control. Retain `final/model.pb` and `final/solution.json` from the pressure-warm temporary directory before the replay returns. The transfer driver checks both hashes, verifies every assignment coordinate against the source, and uses the complete assignment in both arms.

```sh
python "$study/whole_service.py" "$INPUT/model.pb" "$OUT/transfer" \
  --expected-sha 99a18625007052f2ebd596c0c7986eb6332df547357ef4cf0f67fa8b2f4968f7 \
  --witness "$INPUT/solution.json" \
  --expected-witness-sha a61b65c86bea06a3ab7897a0646c6ffafb67ca467a3cb060a45599fc78a59da3 \
  --compare-pooled --cover-consumers --old-count 95 --budget 2
python "$study/whole_service.py" "$INPUT/model.pb" "$OUT/transfer-raw" \
  --expected-sha 99a18625007052f2ebd596c0c7986eb6332df547357ef4cf0f67fa8b2f4968f7 \
  --witness "$INPUT/solution.json" \
  --expected-witness-sha a61b65c86bea06a3ab7897a0646c6ffafb67ca467a3cb060a45599fc78a59da3 \
  --raw-work --cover-consumers --old-count 95 --budget .25
```

The raw-work command uses the verified source assignment to authenticate
interval coverage, then solves the Boolean projection with all 95 menus open.
The projected minimum is 56,177 at 0.003686638 deterministic units.
A separate cutoff at or below 56,176 is infeasible at 0.001429975 units.

## Disjoint endpoint service on the expanded source

The Boolean projection can meet all five aggregate port capacities at 876. An
assignment in that relaxation uses 10,509 ALU, 5,256 VALU, 875 FLOW, 1,668 LOAD
and 95 STORE issues. Proving a higher floor needs information about when those
issues can run.

At any makespan at most 876, the first two ticks can use at most **107 of 128**
weighted units, and tick 875 can use at most **59 of 64**. The checked
projections use the actual signed interval presences, native Boolean rows
including shared suppliers, start domains, source precedence implications
and all five unit port capacities in the window. For the drain, substitute
\(y=875-x\) into the same signed clock bounds and precedences. The drain
window stays fixed at tick 875, even for a shorter schedule. The authenticated
tail bound places every selected issue before its actual makespan, so shorter
schedules also project into this same fixed calendar.

| Projection | Maximization result | Deterministic time | Infeasible cutoff | Deterministic time |
| --- | ---: | ---: | ---: | ---: |
| Startup ticks 0–1 | 107 | 0.048298066 | 108 or more | 0.006715528 |
| Drain tick 875 | 59 | 0.002750906 | 60 or more | 0.001432316 |

Their issue windows are disjoint. Giving the intervening 873 ticks full capacity
allows at most \(107+873\cdot64+59=56{,}038\) units, three fewer than the raw
minimum of 56,041. The expanded source therefore has a **makespan lower bound
of 877** with all 150 menus open. The proof applies to the exact expanded export. The checked native
incumbent remains 883. The source feasibility check, raw minimization, endpoint
maximizations and infeasibility cutoffs are separate from native search.

At horizons 877 and 880, a small additional diagnostic used four- and eight-tick
windows and the same 0.25-unit cap per projection. The four-tick startup bound
was 239 out of 256 at each horizon. Both four-tick drain solves and all
eight-tick solves returned UNKNOWN without a search branch, so they contribute
only the physical port capacity. These trials leave the 877 floor unchanged.

Reproduce the endpoint proof with the same pinned export and Python path.
The JSON records the two projected Boolean witnesses, packed least-significant
bit first in Base64. The runner checks every projected row and recomputes the
all-choice raw minimum and both maximum-plus-one cutoffs.

```sh
python "$study/endpoint_service.py" "$OUT/expanded/model.pb" "$OUT/endpoint-service-receipt.json"
```

Pass `--aggregate-ports` to regenerate the simultaneous five-port Boolean
assignment. The driver evaluates Boolean source rows against the returned
coordinates and counts issues using the original signed intervals. The
4,838-coordinate witness has SHA256
`d6515ab8e153beb1fa694c449a2a5d599ac749192b22dab2f98b2e24834878c1`.
It uses 56,057 weighted units. Because one assignment meets every port cap
simultaneously, no nonnegative reweighting of those caps can rule out 876 in
the aggregate projection.

To measure native search after verification, pass `--native-budget 4` and
`--native-assignment FILE`. The control reuses all five whole-calendar rows and
adds exactly the derived makespan inequality. With `--total-budget 4`, the driver
subtracts the consumed raw and endpoint proof solve time before native search.
Proof extraction and replay validation are separate from deterministic solver
time. The optional five-port feasibility solve is an independent diagnostic and
does not enter the proof or charged native comparison.

| Expanded model | Incumbent / native lower bound | Proof DT charged | Native DT | Branches |
| --- | ---: | ---: | ---: | ---: |
| Five whole-calendar rows | 883 / 876 | 0 | 4.000795119 | 10,020 |
| Five rows and endpoint cutoff, same search budget | 883 / 877 | 0.062306338 | 4.000794016 | 10,020 |

The equal-total control requested 3.937693662 deterministic units for native
search after 0.062306338 of proof solving. Native search consumed 3.938301609
units in 9,522 branches and again returned 883/877. The end-to-end solve effort
was 4.000607947 units, including CP-SAT's small budget overrun.

All three controls return the exact same complete native assignment.
Its SHA256 is `561bbed14652fa5052b632c40d0914a1f1e67e42a4c6b7f74e4e64e8c2a84062`.
It already lowered to the verified 883 tape on both ABIs. The one-cycle increase
in the search bound comes from exposing the derived cutoff directly.
