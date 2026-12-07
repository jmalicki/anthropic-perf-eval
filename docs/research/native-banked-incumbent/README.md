# Native incumbent and endpoint bound for the 888-cycle store program

On the full [banked compiler plan](../../studies/stage1-graded-888-plan.json), native CP-SAT accepts an 888-cycle calendar produced by ordinary greedy compilation of the same program. Native scratch allocation lowers the solution back to 888 machine cycles. Startup and final-store capacity together prove a lower bound of **887** across the arithmetic choices in this export. The fixed-instruction, fixed-allocation retiming optimum for the same greedy tape is **888**. The difference matters when deciding whether to keep changing the scheduler or change the instruction family. [Fixed retiming comparison](https://github.com/jmalicki/anthropic-perf-eval/pull/861) · [Native model and replay](https://github.com/jmalicki/anthropic-perf-eval/pull/862)

## Matched native search

| Initial information supplied to the same model | Replayed or source-checked incumbent | Proven lower bound | Branches | Deterministic time consumed |
| --- | ---: | ---: | ---: | ---: |
| Compiler's original complete hint | 907 | 886 | 9,065 | 4.001066 |
| Greedy calendar from the same compiler plan | 888 | 886 | 9,066 | 4.001103 |
| Greedy calendar and certified endpoint lower bound | 888 | 887 | 9,066 | 4.000945 |

Each free solve uses one worker, seed zero and a budget of four deterministic units. Choice variables, start times and split lanes remain open. Only the last arm adds a constraint. The original hint was checked against the source model. The other two arms return the transferred assignment and share a physical replay. The native 888 calendar has 52,999 arithmetic lanes, 1,279 STORE, 1,672 LOAD and 860 FLOW issues. Peak live scratch is 1,501 words. The physical checker compares the lowered code with SSA, checks the protected memory frame and replays both header layouts at seeds 123 and 9241. [Solver receipt](matched.json) · [Physical receipt](physical.json)

The calendar is generated from ordinary compiler inputs. The existing hint importer recovers issue clocks and physical encoding decisions from the greedy SSA output. We fix its 49,181 primary coordinates only for a separate completion solve, then validate all 74,751 coordinates against the original model before the free searches. Enabling the compiler's existing split-shift hint alone produced 890 on this plan. Its exported model after clearing the hint was byte-identical to the original after clearing the hint. This comparison measures transfer and propagation separately from the cost of producing each hint.

## Why 887 remains open

For a candidate of at most 888 cycles, a projection of the native guarded dependencies and issue capacities bounds mandatory arithmetic service in the first five ticks by 197 lanes. Every compulsory arithmetic interval that could reach the last three ticks has a dependence on a mandatory store. The two STORE slots limit total credited service there to 64 lanes. With 60 lanes per interior tick, any such horizon H must satisfy

```text
52,999 ≤ 197 + 60 × (H − 8) + 64.
```

This gives H ≥ 887, including all shift, constant, and select choices in this source graph. Larger horizons already satisfy the inequality's resulting bound. Different packet layouts and SSA implementations have different graphs. The compiler-derived 880 belongs to one of those other graphs. [Packed 880 evidence](https://github.com/jmalicki/anthropic-perf-eval/pull/506)

At H = 887 a tighter startup solve proves at most 75 lanes in the first three ticks. The complete balance is 75 + 881 × 60 + 64 = 52,999. Every middle tick must issue 12 scalar and six vector operations for the mandatory arithmetic. Since vector issues count eight lanes each, only five scalar totals are possible in the first three ticks. A five-tick projection rules out totals 3 and 35 and admits 11, 19 and 27. The surviving cases have witnesses for that projection only. A separate check exhibits a 928-shift encoding menu satisfying the interval capacities of all five engines once source lags have tightened the individual windows. Closing the remaining cycle requires reasoning about constraints absent from that relaxation, such as the relative timing of instructions within those windows. [Startup cases](startup.json) · [Independent interval witness](https://github.com/jmalicki/anthropic-perf-eval/blob/20be93ebfb4ca9c6c753c71bb53d5aa9761fb458/docs/research/native-two-sided-windows/granularity.md)

## Reproduction

Use the [pinned compiler build and baseline export instructions](https://github.com/jmalicki/anthropic-perf-eval/blob/20be93ebfb4ca9c6c753c71bb53d5aa9761fb458/docs/research/native-two-sided-windows/README.md#reproduce). The baseline model SHA-256 starts with `dd1bc42e`. With its baseline model and fixed-tape SSA generated under the same `$run`, run these commands from the checkout containing this study. Set `transfer` to the absolute path of the pinned native-two-sided-windows study. Native lowering and the Python OR-Tools verifier run in separate processes.

```sh
export PYTHONPATH=.:packages/cpsat_lab
study=docs/research/native-banked-incumbent
uv run --locked python scripts/research/hint_from_schedule.py \
  "$run/baseline/model.pb" "$run/baseline-fixed/ssa.json" "$run/calendar.pb"
uv run --locked python "$study/compare.py" "$run/baseline/model.pb" "$run/calendar.pb" \
  "$run/matched.json" --save-assignment "$run/baseline/solution.json"
uv run --locked python "$study/startup_cases.py" "$run/baseline/model.pb" "$run/matched.json" "$run/startup.json"
(
  cd "$run/compiler"
  PYTHONPATH=. uv run --locked python "$transfer/export.py" baseline replay "$run/baseline"
)
uv run --locked python "$transfer/check.py" physical --lowered "$run/baseline"
```
