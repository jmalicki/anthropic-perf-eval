# Which R7 choices can still reach 883?

The protected input has a replayed 888-cycle schedule that retains all 32 original R7 vector multiply-adds. Let `k` count how many of those instructions remain. The two R1 digit choices and the background encodings stay free. At 883 cycles the necessary range is **1 ≤ k ≤ 6**. A candidate must move at least 26 R7 digits to FLOW, yet switching all 32 also misses the target. The existing native search returned the source choices in its four-unit open run.

| R7 multiply-adds retained | Certified makespan floor |
| --- | ---: |
| 0 | 884 |
| 1–6 | 883 |
| 7–14 | 884 |
| 15–21 | 885 |
| 22–29 | 886 |
| 30–32 | 887 |

Each entry covers every placement of that many multiply-adds. The table gives necessary conditions. No full physical schedule at 883 has been established for this protected export. The ordinary graded export has two R1 choices and a separate floor of 882.

## How the two resources interact

The source-checked endpoint certificate counts 52,703 guaranteed arithmetic lane operations. It also establishes that at least 222 lane slots are unavailable to that work during startup and drain. A selected vector instruction adds eight lanes when its entire issue window falls strictly between those endpoints. This accounts for all 34 digit choices, 256 existing select choices and 67 optional shared subtractions on the protected input. For the subtractions, the model requires at least one of several consumers whenever the subtraction is present. The least restrictive deadline across all those consumers still places the subtraction before the drain.

Consequently, for a makespan `M` and `E` charged optional vector instructions, `60M ≥ 52,925 + 8E`. At 883 there is room for at most six. Making more digits use FLOW avoids that arithmetic cost but requires two ordered FLOW issues for each switched R7 digit. For a unary resource, jobs that must start between tick `r` and tick `M − t` have at most `M − t − r + 1` slots. The driver sums each mandatory issue and the presence literal for each optional issue inside the window. Three FLOW inequalities survive the window screen. The 883 threshold selects which inequalities to emit. Each emitted inequality holds over the source's entire makespan domain.

The small CP-SAT projection minimizes makespan separately at every count. It keeps the signed resource inequalities, Boolean encoding implications and the native digit choices. Every schedule of the full model induces a feasible point in the projection. Its optima therefore supply lower bounds for the full model. The package helper takes the lower convex hull of these certified floors to produce integer linear inequalities in the original count and makespan. It introduces no new decision variables. Two of the five resulting rows are `M + k ≥ 884` and `8M − k ≥ 7,058`. Setting `M = 883` immediately gives both ends of the permitted range.

## Matched whole-model comparison

The solver used one worker, random seed zero and a four-unit deterministic budget per arm. The pricing rows raised the protected source-fixed bound from 879 to 887 while retaining its physically replayed incumbent of 888. On the protected open arm, the bound rose from 879 to 883 and the incumbent remained 888. On the ordinary two-choice export the new rows gave 882 against the 883-cycle incumbent. Neither forced solve returned an assignment at that budget. The earlier pinned feasibility queries produced physical witnesses for both. All four nonempty comparison assignments matched the already replayed assignment files byte-for-byte.

Adding the count envelope to the same four-unit optimization runs on the protected export raised the forced-arm solver bound from 883 to 884. The source-fixed run remained 887–888, and the open run remained 883–888. Both returned exactly the previously replayed assignments.

The decision probes compare the full native feasibility model at exactly 883 cycles on the two sides of the permitted count range. They use the same two-unit deterministic cap in each arm. The source left both probes unresolved. The price rows alone disproved `k ≥ 7` and left `k = 0` open. The count-envelope rows allowed presolve to disprove both cases with zero search branches.

| Condition at 883 | Source status / deterministic work | Resource prices | Resource prices and count envelope |
| --- | --- | --- | --- |
| Retain zero R7 FMAs | UNKNOWN / 2.021825 | UNKNOWN / 2.027240 | INFEASIBLE / 0.00000013 |
| Retain at least seven | UNKNOWN / 2.103557 | INFEASIBLE / 1.021209 | INFEASIBLE / 0.00000026 |

Deriving the protected envelope also took 0.098864 deterministic units for its three startup projections and 0.094029 across its 33 count projections. Source graph analysis and integer hull construction are separate from these solver measurements. Counts one through six remain unresolved in the native model at 883.

## Reproduction

Start with the two exports, three comparison arms, placed witnesses and open-floor replays from the [Boolean digit study](README.md). Use fresh output directories for the priced comparisons and proof reports. The export driver checks the source hashes. The proof driver also checks all newly added rows on the four original assignments in each export.

```sh
study=docs/research/boolean-digit-choice
export PYTHONPATH=packages/cpsat_lab:.
for kind in full protected; do
  python "$study/compare.py" "$OUT/$kind" --with-prices "$kind"
  python "$study/choice_service.py" "$OUT/$kind" "$kind" "$OUT/$kind-envelope" --branch-budget 2
done
python "$study/compare.py" "$OUT/protected" --with-envelope protected
```

[Source-bound results and matched measurements](choice-service.json) · [Endpoint certificate](endpoint-floor.md) · [Count-bound implementation](../../../packages/cpsat_lab/cpsat_lab/count_envelope.py)
