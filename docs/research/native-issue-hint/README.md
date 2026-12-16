# Issue-calendar hints in the native scheduler

Use `--cpsat-issue-hint-target auto` with `--cpsat-objective makespan` and a positive deterministic-time limit to try a calendar before optimizing the original whole-program model. The same settings are accepted by `build_kernel_with_args(cpsat_issue_hint_target="auto", ...)`. An integer target runs a feasibility probe at that cutoff. The ordinary default runs the original single solve.

The automatic probe minimizes the original makespan over compulsory unit issues, unguarded unit-difference rows, and the original variable domains. If it returns a calendar, a private model with the full source constraints tries to complete the proposed dates at its attained duration. A feasible completion replaces only the original model's solution hint. If either attempt fails, free search keeps its original hint. Neither a cutoff nor an attempted date enters the final optimization. Whole-program objective search uses this stage; cut subprograms (including empty live-ins), first-solution, window and fixed-assignment replay paths retain their own semantics.

Projection can spend up to 37.5% of the configured total and completion up to 15%, each using one worker, seed zero and level-two linearization. The original optimizer receives the actual remaining deterministic and wall allowances and its original solver settings. If preparation consumes the entire allowance, the stage reports no final solve and no optimization proof. An OR-Tools deterministic limit can overshoot at a work boundary.

The ordinary result includes the returned tape, `lb_cycles`, `cpsat_status` and `cpsat_deterministic_time` across the stages. The optional `cpsat_issue_hint` dictionary records the target, projection and completion statuses and their deterministic times, whether final search started, and its deterministic time. The scheduler obtains the status and bound from free optimization. The fixed-assignment replay environment variable invokes a separate validation path.

## Ordinary build results

The ordinary greedy hint took 70 ticks. The automatic stage chose 55 from the projected objective with no supplied cycle count, then handed a complete assignment to the original free optimizer. All four runs returned a 55-bundle tape and the original optimizer proved a 55-tick lower bound. Each native model has 471 variables and 1,581 constraints. The default floor added one constraint and preserved the archived tape and all four deterministic totals for this worker and seed.

| Requested target | Projection | Exact completion | Final optimization | Total |
| --- | ---: | ---: | ---: | ---: |
| Direct, no stage | — | — | 0.083204379 | 0.083204379 |
| Auto (chose 55) | 0.000200148 | 0.000000540 | 0.000104264 | 0.000304952 |
| Explicit 55 | 0.004853024 | 0.000000540 | 0.000104264 | 0.004957828 |
| Explicit 54 | INFEASIBLE at 0.000463205 | Skipped | 0.083204379 | 0.083667584 |

At 54 the rejected calendar left the final solver with its original hint and exactly the direct arm's deterministic work. A separate native regression forces an omitted optional unit issue to run: projection succeeds at one tick, exact completion rejects its dates, and free optimization proves the original two-tick optimum. It also checks zero and negative remaining allowances and compares every original proto field after the stage.

All four returned physical tapes passed exact final-store dataflow checking against SSA and the frame check on two layouts at seeds 123 and 9241. The native run used the same two-unit total and the same instruction choices in every arm. The five-round study of a separate implementation shows how projecting fewer constraints can spend its preparation allowance without finding a calendar. [Native measurements](report.json) · [Automatic tape](auto.kernel.json.gz) · [Scheduled SSA](auto.schedule.json.gz)

## Reproduce

Compile the native extension with its CP-SAT feature and install it in the project Python environment. From the repository root use a fresh output directory:

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who native-issue-hint \
  --minutes 2 --purpose 'matched normal native scheduler and physical replay' -- \
  python docs/research/native-issue-hint/run.py /tmp/native-issue-hint-example
```

The driver invokes the ordinary builder once per arm and validates its returned tape. The input has tree height four, batch sixteen and three rounds, with a pure makespan objective and fixed LOAD/vselect instruction implementation. It reports source-optimal schedules under these settings. [Ordinary build and physical checks](run.py)
