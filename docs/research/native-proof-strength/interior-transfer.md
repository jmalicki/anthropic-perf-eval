# What interior transfers exclude on the native export

Every counted issue comes from an original cumulative interval with a unit duration and unit demand. The checker reads its start clock and signed enforcement literal from that interval. A pair of jobs belongs to a group because a source precedence row links those particular clocks. No clock permutation or interchangeability is assumed.

## Matched LOAD and ALU issues

In the full native model, 2,064 positive unconditional implications lead from a mandatory LOAD start to a mandatory ALU start. A maximum bipartite matching gives 1,602 pairs with distinct producers and distinct consumers. For each pair, an ALU start before boundary B implies its LOAD started before B−1. Summing gives an upper bound on the number of these ALUs that have issued. For any release threshold r, at most the number of matched LOADs released before r, plus the LOAD capacity times max(0,B−1−r), can contribute. Taking the minimum over the original release histogram also allows for the total number of producers. This argument applies to every original mode choice under the specified makespan cap.

At M≤882 and B=441 the ceiling is 874. An independent calendar for the original 883 hint's modes places all 1,602 grouped ALUs before B while meeting all five engine capacities and the per-job release and deadline windows. It violates 1,596 original LOAD→ALU links. A second calendar places 830 before B and satisfies every one of the 2,064 links individually. Both calendars place all 18,355 active unit issues. The 728-issue difference measures spurious midpoint progress allowed by the independent windows.

The common M≤882 probes leave all native modes free. At boundary 441, reifying the 1,602 consumer dates and their total adds 1,603 variables and 3,206 rows including the makespan cap, before the common count=875 assumption. The original formulation stopped at the root with UNKNOWN after 0.221360 deterministic units. Adding the ceiling as a single row gave INFEASIBLE with zero reported deterministic time. A smaller case uses 12 consumers released at tick 4 whose 12 matched LOADs release at tick 3. At most two may issue before tick 5. Under the common count=3 query, the original formulation stopped UNKNOWN at root after 0.195540 deterministic units and the ceiling row gave INFEASIBLE with zero reported deterministic time. Both pairs used one worker, a four-unit deterministic budget per arm, and zero branches. These are propagation probes with deliberately impossible assumptions. [Paired full-model measurements](interior-root.jsonl)

## A native clock deadline without counters

A single issue may have many mandatory successors on one engine. Suppose k distinct successors must issue by M−d and each starts at least one tick after their common predecessor q. If resource capacity is c, they require at least ceil(k/c) ticks. This gives q ≤ M−d−ceil(k/c). The driver examines each qualifying original clock and engine and emits the row with the greatest one-step improvement over its makespan-relative path deadline.

The selected clock, c404, has 256 mandatory LOAD successors. At least 255 must start by M−105. Capacity two requires 128 issue ticks, proving **c404 ≤ M−233** for every makespan. The path deadline alone gives M−134. At M≤882 the new upper bound is 649. The native 883 hint places c404 at 44 and replays all original rows plus this single two-variable row. The checker uses makespan-relative bounds for the successor dates. The source literal truth values stay in the original coordinate system and all issue times share the same translation. [Relative-coordinate construction](global-service.md)

Resource-aware head and tail bounds are already part of the compiler's scheduling research. Here the inputs are the constraints and unit intervals that actually survived native export, and the new row links an original clock directly to the original makespan. [Compiler resource bounds](../../ENERGETIC_REASONING_FOR_UNIT_TASKS.md)

A two-sided scan also computes same-clock floors and ceilings from transitive nonnegative unconditional paths containing at least one positive edge. It charges distinct mandatory units using the original per-engine capacities, counting each source clock once even when multiple paths reach it. Across 7,922 mandatory issue clocks, the unit-separation scan tightens 40 head bounds and 1,032 tail bounds. The sets are disjoint. Its tightest H882 window is c1 at [0,44], whose 883 witness tick is 0. It gives c155 [1,86] with witness 2 and c404 [6,220] with witness 44. The direct c404 bound of 649 above describes a weaker, one-hop fan. The remaining widths quantify how much freedom the resource proof still permits. [Ranked windows and witness ticks](interior-windows.json)

## Keeping every positive direct issue link

The archived H882 date assignment uses the original 883 hint's mode tuple and all 18,355 active unit intervals. The replay fixes that tuple, closes the selected signed precedence graph, checks each active issue date against its resulting window, and checks all five engine calendars. All 40,830 distinct positive-lag implications whose endpoints are active issue clocks hold. These include the original two-clock inequalities and the checked Boolean-offset projections. At 5,273 VALUs this tuple is already excluded from a native 882 schedule by the four-tick vector ceiling and eight-vector drain limit. Its role here is to distinguish the strength of the projected edges. The calendar still cannot extend to all intermediary clocks. It assigns tick 2 to both c10 and c11. Original unguarded row 31810 requires completion_c10 ≥ c10 and original unguarded row 225632 requires c11 ≥ completion_c10+1. The two rows require c11 ≥3. The same replay counts 376 violated direct zero-lag implications and 4,925 violated two-edge paths through an intermediary. Scratch and the unprojected native rows are outside the issue-calendar witness. [Archived dates](interior-direct-dates.json.gz)

From the checkout root, the following commands reproduce the static measurements and replay. Both full-model propagation drivers use paired one-worker feasibility probes with identical deterministic budgets. Each probe keeps every original constraint and clears the objective and hint. The midpoint and early-band comparisons place the same source-derived count assumption in both arms. The single-clock comparison caps only the makespan in both arms.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/interior_transfer.py" "$study/native-control.pb.gz" --horizon 882
python "$study/interior_calendar.py" "$study/native-control.pb.gz" "$study/interior-direct-dates.json.gz" --horizon 882
python "$study/interior_fan.py" "$study/native-control.pb.gz"
python "$study/interior_windows.py" "$study/native-control.pb.gz" --horizon 882
python -m scripts.build_slot run --slot S --who interior-matched --minutes 10 -- \
  python "$study/interior_probe.py" "$study/native-control.pb.gz" --horizon 882 --budget 4
python -m scripts.build_slot run --slot S --who interior-successors --minutes 6 -- \
  python "$study/interior_fan.py" "$study/native-control.pb.gz" --horizon 882 --budget 4
```
