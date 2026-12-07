# Endpoint-conditioned VALU Hall bound

The archived 883-cycle native control cannot keep one specific combination of boundary placements and VALU modes at 882 cycles. Propagating the original precedence rows from those placements forces **5,265 active VALU issues into [3,880), which has 5,262 slots**. The argument gives a conditional row for the unrestricted optimizer. It leaves the global 882-cycle feasibility question open.

The [isolated suffix projection](../native-suffix-projection/README.md) admits the translated hint with 47 arithmetic lanes of slack. The [independent engine windows](README.md) also admit the hinted modes at 882 when endpoint placements can move. The [live prefix count](../native-proof-strength/README.md) relates weighted arithmetic on either side of the middle. The new row instead counts unit VALU issues by their individual release and deadline paths from both endpoints. The critical cross-engine relation is from VALU work to its successor stores.

## Discovery and support reduction

Keep the 883 hint’s first three ticks in absolute time and translate its last four ticks one tick earlier. Keep each active issue’s membership in the prefix, middle, or suffix and retain the input hint’s mode choices. Close the original signed difference bounds, including the predecessors of stores at their shared dates. The all-engine screen finds eight overfull VALU windows. The strongest is [4,877), with 5,242 issues and 5,238 slots. Independent integer calendars still exist for ALU, FLOW, LOAD, and STORE.

The smaller proof uses [3,880), keeps the VALU prefix classification and the store suffix classification, and keeps the translated final-store dates. A store outside the seven hinted suffix owners is assumed to start by 877. A VALU issue outside the six hinted prefix issues is assumed to start at or after 3. These initial assumptions are used to discover paths. The final row references only the clock facts on the selected paths.

| Assumptions for the [3,880) proof | Compulsory VALU issues | Slack in 5,262 slots |
| --- | ---: | ---: |
| Joint boundaries, exact initial issue dates, guarded predecessors | 5,265 | −3 |
| Joint boundaries, exact initial issue dates, ordinary predecessors | 5,265 | −3 |
| Joint boundaries, ordinary predecessors | 5,265 | −3 |
| Keep suffix membership and release the translated store dates | 5,260 | 2 |
| Drop the VALU prefix classification | 5,254 | 8 |
| Drop the suffix store classification and dates | 5,254 | 8 |

The reduced proof needs just eleven source clock releases and eleven source store deadlines. Six of the deadlines use tick 877. The other five come from translated store placements at ticks 878, 879, and 880. Each clock fact supports one distinct counted issue. Any 20 of the 22 facts suffice for a one-issue deficit with the hinted modes. The path traces keep the eleven deadline inequalities. They do not require those stores to start at the exact translated ticks. The projected workload falls when relevant mode presences or clock facts change, and the row stays valid. [Source-bound checks and clock facts](anchored-hall-receipt.json)

## Lift the projection

For an issue to count, its original presence must be true and both supporting paths must apply. For example, an unconditional precedence `y >= x + d` turns the store deadline `y <= t` into the issue deadline `x <= t-d`. A path to a release gives the other side. Implied one-sided bounds from source maximum rows are also used. At the chosen makespan, every counted issue is therefore inside the same window. Distinct unit issues on VALU consume distinct slots within its six-per-cycle capacity. This proves the inequality for all original assignments.

Group issues that share the same clock facts. Each group contributes an affine sum of original presence literals if its clock facts hold, and zero otherwise. This preserves each polarity and uses the same original mode variable wherever it occurs. The generated model adds 45 variables and 91 rows for 22 reified clock predicates, 22 auxiliary group scores, and the makespan predicate. It keeps the original objective, all original clock and mode domains, and all original constraints. The lifted capacity row applies at makespan 882. It leaves longer and shorter makespans representable as in the source.

The unaggregated boundaries give tight windows given the selected assumptions. Proving a global cutoff requires covering every feasible boundary and mode assignment with valid certificates or showing independently that the remaining assignments have no full schedule.

## Full optimization result

Both arms used the independently certified lower bound of 882, the original 883 hint, one worker, seed zero, and eight deterministic units. The Hall arm added only the conditional row and its definitions.

| Arm | Status | Incumbent | Lower bound | Branches | Consumed deterministic units |
| --- | --- | ---: | ---: | ---: | ---: |
| Certified lower bound | FEASIBLE | 883 | 882 | 11,905 | 8.000893 |
| Certified lower bound and Hall row | FEASIBLE | 883 | 882 | 10,668 | 8.001144 |

Both runs reported zero conflicts. The row ruled out the checked endpoint and mode pattern, and the full solver ended with the same incumbent and bound in each arm. [Matched receipt](anchored-hall-optimization.json)

## Reproduce

The Hall tool requires an integer horizon of at least 6. Its half-open window is `[3, horizon - 2)`, which has at least one tick.

The first three commands perform finite arithmetic and difference propagation. Run the final paired solve under solver slot S. Use Python OR-Tools 9.15.6755.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-resource-mix
src=docs/research/native-proof-strength/native-control.pb.gz
python "$study/check_guarded_hall.py"
python "$study/anchored_calendar.py" "$src" --horizon 882 --endpoints 3 4
python "$study/guarded_hall.py" "$src" --ordinary-only --unpin-prefix
python "$study/guarded_hall.py" "$src" --ordinary-only --unpin-prefix --compare-budget 8
```

The paired solve replays the independent 881 cutoff certificate and supplies its implied lower bound of 882 to both arms. Neither arm has an upper cap. Use `--write-model` with a new path to write the Hall-strengthened model without adding the comparison’s certified lower bound.
