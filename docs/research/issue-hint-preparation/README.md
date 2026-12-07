# Prepare a complete scheduler hint from mandatory issues

A three-round compiler input with 193 compulsory issue dates produced a physically checked 55-tick hint. Preparing it and then proving optimality on the original optimization model took 0.005018 deterministic units. Direct search proved the same optimum in 0.026771 units. The successful preparation used the known optimum as its target after the initial direct run. On a five-round input, the same implementation exhausted its projection budget at the known optimum. [Three-round result](stock-55.json) · [Five-round result](affine-77.json)

## Stage boundary

The optional CP-SAT Lab helper takes an already-emitted source model, a trial makespan and separate deterministic limits for calendar construction and exact completion. It accepts a unit-coefficient integer duration objective. The calendar retains original variable domains, unguarded unary bounds and two-variable unit difference constraints. From unguarded fixed-capacity cumulatives it copies compulsory unit-duration, unit-demand intervals with a single start clock. Each copied interval retains its original variable indices. Optional issues, other source constraints and programming-specific resource names are unnecessary for this relaxation.

The completion stage copies the entire source and pins the calendar's proposed start dates in that private copy. The original choices, scratch, machine resources and other constraints participate in completion. The returned optimization model has the original constraints, domains, assumptions and objective. After successful completion, the sole change is a complete solution hint. If projection or completion fails, the caller gets the input bytes and original hint back. Both attempts charge their actual deterministic work to the comparison. [Implementation](../../../packages/cpsat_lab/cpsat_lab/issue_hint.py)

The native whole-program scheduler already exports its exact model and accepts checked complete assignments for physical lowering. Its ordinary greedy hint interface also constructs horizon and per-op domains from the reference schedule. Routing unchecked projected dates through that interface can cut off legal schedules. This study uses the post-emission boundary and leaves the normal Rust path untouched.

## Measured transfer

All arms used one worker, seed zero, level-two linearization and two deterministic units including preprocessing solves. The projected and completion solvers had limits of 0.75 and 0.30 respectively. The source optimization had no trial makespan constraint in any arm.

| Source and preparation target | Prepared objective | Direct result and work | Guided result and work, including preparation |
| --- | ---: | --- | --- |
| Three rounds, original greedy 70 | 70 | OPTIMAL 55, 0.026771 | OPTIMAL 55, 0.021676 |
| Same export, previously measured optimum 55 | 55 | OPTIMAL 55, 0.026771 | OPTIMAL 55, 0.005018 |
| Five-round fixed affine export, target 77 | No calendar within 0.750020 | FEASIBLE 109, bound 70, 2.000031 | FEASIBLE 109, bound 70, 2.002278 |

At target 55 the source optimizer took zero branches with the complete hint, versus 2,260 directly. The three-round kernel uses a batch of sixteen inputs and retains its stock instructions with fixed LOAD constants and vselect encoding. The ordinary compiler regenerated the exact model bytes, checked all 471 values from the prepared hint, allocated physical scratch and lowered 55 bundles. Dataflow verification proved final stored words match the SSA program for all inputs. Both supported memory layouts passed at seeds 123 and 9241. At target 70 the reported makespan variable in the satisfaction completion had idle slack; that hint also lowered to 55 bundles. [Model](stock.pb.gz) · [55 assignment](stock-55.hint.json.gz) · [55 physical tape](stock-55.kernel.json.gz) · [Loose target](stock-70.json)

The five-round case has 535 retained dates. This general stage leaves intermediate clock variables in the projected model and relies on CP-SAT to propagate the unguarded source rows. It omits specialized resource-window tightening and transitive elimination. Its failure to find 77 within budget establishes neither a lower bound nor the marginal contribution of either technique.

A small counterexample forces an optional second unit issue onto a single-capacity engine. The projected calendar fits the compulsory issue into one tick; the exact model needs two ticks. Completion rejects the proposed dates, the original input bytes and original hint survive, and free optimization proves two ticks. [Executable control](../../../packages/cpsat_lab/tests/issue_hint_cases.py)

## Reproduce

With the project Python environment and CP-SAT Lab installed, the Python solver can consume the archived model directly. Run the solver commands under the shared S slot. Use distinct fresh output directories.

```sh
d=docs/research/issue-hint-preparation
python "$d/study.py" "$d/stock.pb.gz" 55 /tmp/issue-stock-55
python "$d/study.py" "$d/stock.pb.gz" 70 /tmp/issue-stock-70
python "$d/study.py" "$d/affine-fixed.pb.gz" 77 /tmp/issue-affine-77
```

With the matching native extension on the project Python path, export or replay in a separate process from the Python OR-Tools solver. The native backend checks byte identity before accepting an assignment. The replay input directory contains the exact decompressed model and the complete hint.

```sh
PYTHONPATH=. python "$d/physical.py" export /tmp/issue-stock-export
cp /tmp/issue-stock-55/hint.json /tmp/issue-stock-export/solution.json
PYTHONPATH=. python "$d/physical.py" replay /tmp/issue-stock-physical --assignment-dir /tmp/issue-stock-export
```
