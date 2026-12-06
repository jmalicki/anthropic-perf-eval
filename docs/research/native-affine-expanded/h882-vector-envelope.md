# Vector work at the remaining 882-cycle target

At makespan 882 or below, the full affine-select compiler graph can issue at most **5,272 vector instructions** with all 4,432 physical instruction-mode bits free. Its 883-cycle incumbent issues 5,273. Every 882-cycle program must therefore reduce total vector work. Every schedule on the graph takes at least 882 cycles by the [source-specific arithmetic proof](README.md). Whether it admits an 882-cycle schedule remains open.

| Disjoint part of an 882-cycle schedule | Upper bound on VALU issues | Evidence |
| --- | ---: | --- |
| First 4 ticks | 14 | CP-SAT proves the maximum on a relaxation of the source with all modes free. |
| Middle 875 ticks | 5,250 | The architecture has six VALU slots per tick. |
| Last 3 ticks | 8 | Every possible remaining vector issue is covered by the 64 arithmetic lanes in the source's store-ownership proof. |

The [startup checker](h882_vector_service.py) projects unconditional and guarded timing, Boolean encoding and issue capacities into the first four ticks. Initially the maximum is 17. Its witness issues three vector setup broadcasts at tick zero. Each has a scalar producer. When a source row says that `x >= y + k` under several Boolean guards, a completion with all those guards and `x <= t` must also satisfy `y <= t - k`. The checker adds 1,004 of these consequences on thresholds already in the projection. Unsupported rows and unrepresented thresholds are omitted. The resulting relaxation proves an upper bound of 14 in 0.136261 deterministic units. The checker evaluates its optimal assignment on the projected rows. An independent Z3 4.15.8 translation of the reconstructed Boolean rows finds 14 issues satisfiable and proves 15 unsatisfiable. Both checks use the same hashed projection. [Z3 checker](h882_launch_crosscheck.py) [Projected models and witnesses](h882-open-launch.json)

The [drain checker](h882_open_drain.py) starts from the source inequality `60M − 8K ≥ 52,850`, where `K` is the number of active optional vector instructions among 447 priced guards. At makespan 882, at most eight can be active. Each old setup broadcast serves 62 old select arms, each paired with a distinct priced FMA arm. For each old setup and the two otherwise unaccounted arithmetic clocks, the checker finds nine paths from distinct old arms to makespan of at least four ticks. At least one path applies. If the shared new broadcast is active, one of its 124 possible consumers is active, and each supplies a four-tick path. The 447 priced issues themselves have a minimum tail of 28 ticks. Together these checks cover every vector issue outside the previously accounted core. The first and last windows are disjoint. [Source paths and mode counts](h882-open-drain.json)

## Consequences for instruction selection

The original vector cumulative gives the exact expression `V = 6,175 − S + K + P`. Each of the 3,816 possible vector-to-scalar shifts contributes one to `S`; it moves a vector instruction to eight scalar lane issues. Each priced mode contributes one to `K`. The three setup-vector presences contribute to `P`. Two old setup vectors must be present at the target, so if `N` represents presence of the common new setup, the capacity bound becomes

```text
S − K − N ≥ 905   when makespan ≤ 882
```

The incumbent has 904 shifts. At 882, selecting any one of the 124 new FMAs requires both a priced vector and its common setup, bringing the minimum to **907 shifts**. These deductions apply to this exact input graph. Their proof depends on resource membership, guarded precedence and source constraints; operation names merely identify coordinates in that graph.

## Measured propagation

The matched diagnostic allows CP-SAT to pick any locations for up to 906 shifts and requires at least one new FMA. The source alone returned UNKNOWN after 2.066717 deterministic units and 9,988 branches. With the vector-work row it proved this whole family infeasible in 1.130156 units, before any search branch. Both arms used a two-unit deterministic budget, one worker, seed zero, no hint and the same 882 cutoff. These settings isolate the joint consequence for instruction selection. [Matched probe receipts](h882-vector-probes.json)

The two algebraic formulations below use the same proven setup presences. In the last arm a new integer variable equals the sum of all 3,816 shift literals, and both the probe limit and the conditional demand row use that variable. Eliminating it gives the preceding formulation exactly.

| Form used in the joint probe | CP-SAT result | Deterministic units | Branches |
| --- | --- | ---: | ---: |
| Original source | UNKNOWN | 2.066717 | 9,988 |
| Total VALU work bounded by 5,272 | INFEASIBLE | 1.130156 | 0 |
| Substitute the two compulsory setup presences | INFEASIBLE | 0.906382 | 0 |
| Same substituted inequality with one shared shift-count variable | INFEASIBLE | 0.069238 | 0 |

A separate whole-graph query leaves the shift count and choice of FMA unrestricted. It prefers fewer changes to the ordinary incumbent's physical mode bits, stops at the first solution, and excludes the independently ruled-out unchanged mode selection in all three arms. The original returned UNKNOWN in 8.001545 deterministic units, with 10,654 branches and 6 conflicts. Adding the vector-work row also returned UNKNOWN, in 8.001758 units with 10,704 branches and 6 conflicts. The shared shift-count version also returned UNKNOWN, in 8.001949 units with 10,704 branches and 6 conflicts. The full search still leaves the final cycle open. [Original fixed-selection obstruction](https://github.com/jmalicki/anthropic-perf-eval/pull/652)

## Reproduce

Use the repository Python environment with OR-Tools 9.15.6755. Run the launch and drain reconstruction against the checked-in source, then the two solver comparisons.

```sh
export PYTHONPATH=docs/research/native-proof-strength:packages/cpsat_lab:.
study=docs/research/native-affine-expanded
python -m scripts.build_slot run --slot S --who vector-service --minutes 3 --purpose 'Reproduce all-mode endpoint accounting' -- \
  python "$study/h882_vector_service.py"
python -m scripts.build_slot run --slot S --who vector-crosscheck --minutes 3 --purpose 'Check the launch result in Z3' -- \
  python "$study/h882_launch_crosscheck.py"
python -m scripts.build_slot run --slot S --who vector-probes --minutes 4 --purpose 'Compare instruction-selection propagation' -- \
  python "$study/h882_vector_probe.py"
python -m scripts.build_slot run --slot S --who vector-search --minutes 5 --purpose 'Search free modes at the target' -- \
  python "$study/h882_vector_probe.py" --distance-search --forms source vector named_count
```
