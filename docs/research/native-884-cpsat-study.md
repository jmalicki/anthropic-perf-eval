# Full CP-SAT comparisons on the native 884 graph

The [#357 compiler snapshot](https://github.com/jmalicki/anthropic-perf-eval/tree/188b1f3e3a61e2a34cbcc75e4e3d7890cde085ea)
emits the native 884-cycle plan. At matched 4-dtime budgets, the static makespan rows
raised the bound from 878 to 880. Both solvers returned the 884-cycle incumbent.
The strict model has 71,148 variables, seven singleton domains, 376,355 constraints and a
complete native hint at 884. Its SHA-256 is
`84ccfa096ef9faa35328caea1be6b9198a14e8c4015d8bff2f9b845ae265e671`.
The Python solver round trip preserves the exact protobuf. Every arm uses Python OR-Tools
9.15.6755, seed 1, and interleaved scheduling. The LP and row pairs use one worker.
The batch pair uses four workers and the same worker filter in both arms.

| Pair | Setting | Budget | Consumed dtime | Result | Best | Bound | Response branches | Final provenance |
|:---|:---|---:|---:|:---|---:|---:|---:|:---|
| LP exclusion | Production | 2 | 2.016865708 | FEASIBLE | 884 | 878 | 8,234 | complete_hint |
| LP exclusion | Seven LP workers excluded | 2 | 2.016849458 | FEASIBLE | 884 | 878 | 8,234 | complete_hint |
| Batch size | Scheduling LNS and violation search, batch auto | 2 | 2.092133435 | FEASIBLE | 884 | 878 | 0 | scheduling_precedences_lns (d=5.00e-01 s=3 t=0.10 p=0.00 stall=0 h=base) [hint] |
| Batch size | Scheduling LNS and violation search, batch one | 2 | 1.581993338 | FEASIBLE, incomplete (early stop) | 884 | 878 | 0 | scheduling_precedences_lns (d=5.00e-01 s=3 t=0.10 p=0.00 stall=0 h=base) [hint] |
| Batch size | Scheduling LNS and violation search, batch auto | 1.5 | 1.582072202 | FEASIBLE | 884 | 878 | 0 | complete_hint |
| Batch size | Scheduling LNS and violation search, batch one | 1.5 | 1.500966993 | FEASIBLE | 884 | 878 | 0 | complete_hint |
| Static rows | None | 2 | 2.016865708 | FEASIBLE | 884 | 878 | 8,234 | complete_hint |
| Static rows | Static | 2 | 2.052161078 | UNKNOWN | — | — | 0 | — |
| Static rows | None | 4 | 4.001101747 | FEASIBLE | 884 | 878 | 8,798 | complete_hint |
| Static rows | Static | 4 | 4.000221307 | FEASIBLE | 884 | 880 | 8,505 | complete_hint |

Both one-worker 2-dtime portfolio arms returned the exact 884 hint with 8,234 branches
and a bound of 878. At this worker count OR-Tools already chooses a batch of one.

The 20-dtime LP-free arm was interrupted manually and was incomplete at
8.485058864 deterministic time. It returned FEASIBLE 884 with lower bound 878,
30,652 branches, and 10 conflicts. The first and only incumbent-score callback was
the original hint. Its final response had a different solver value vector at the
same score named `scheduling_intervals_lns … [hint]`. The recorded portfolio executed
five calls apiece for interval, precedence, resource-window and time-window LNS.
The original production control ran to 20.001486257d, 884/878 and 21,091 branches.
The interrupted run is excluded from an equal-work comparison.

The [native static formulation](../../scheduler_rs/src/cpsat_scheduler/makespan_rows.rs)
and [its class proof](../../verification/makespan_rows_class.py) account for mode
choices and head/tail windows. The actual native `static` export adds one constant head/tail row and 56 mode-aware
literal rows without changing any other model field, variable or domain. All 57 rows
pass on the exact same complete 884 hint. The joint arithmetic row imposes makespan
at least 880, using head and tail both at least one. The plain capacity floor is 878.
The original makespan domain is [878, 12032] in both models. The static PB SHA-256 is
`84c16069832efd2e34dfc0c8e56b6665492ff102740574e724b9f8911061b3a9`.
The mode choices remain free. The model includes 3,816 shift choices, 256 select
choices and 33 constant-choice ops. This graph has zero eliminable-broadcast
or alternative-group variables.

At a two-dtime setup budget the static arm validated the complete 884 hint,
but presolve used the full budget before it published any incumbent or bound.
The constant static row still certifies the stronger floor for this emission.

At four deterministic time the solver actually published both bounds. Static raised the
bound from 878 to 880, and both responses returned the exact 884 hint. The first
published incumbent took 1.381763910d with no rows and 2.364688364d with static rows.

On the initial two-dtime batch comparison, auto elected a batch of 12. It completed
ten scheduling neighborhoods and two violation searches. Batch one ran four scheduling
neighborhoods and returned early at 1.581993338d. The early arm is incomplete and
the counts describe different amounts of solver work.

Both 1.5-dtime batch settings completed their requested budget and returned the
exact 884 hint, bound 878, and zero response branches. Auto overshot the configured
budget by 0.082072202d. Batch one overshot by 0.000966993d. Auto completed 10 scheduling
neighborhoods plus two violation searches, and batch one completed four scheduling
neighborhoods. Counts include each arm's actual deterministic batch overshoot.

## Reproduce

Use two worktrees. The first contains this report and its study runner. Check out
the compiler snapshot above in the second and build its Rust extension using the
project build slot. The export command below runs from that compiler checkout
and resolves its local Python wrapper through `PYTHONPATH`.

```sh
study_root=$PWD
study_out=$(mktemp -d)
compiler_worktree=/path/to/compiler-snapshot-worktree
(
  cd "$compiler_worktree"
  uv run python scripts/build_slot.py run --slot any-build --who native-884-export --purpose "export paired study models" --minutes 8 -- ./scripts/build_scheduler_rs.sh --release
  PYTHONPATH=. uv run python scripts/build_slot.py run --slot any-build --who native-884-export --purpose "export paired study models" --minutes 3 -- python "$study_root/scripts/research/cpsat_884_study.py" export "$study_out"
)
uv run python -m scripts.research.cpsat_884_study prepare "$study_out"
```

The runner checks SHA-256 for both raw exports and both normalized models. The
raw none/static digests are `d61bc5aba11cc53610cdcef88b6453957065fc3776d503d9fb7b0d8ca889042a`
and `47c6e2350c021ad4f1bcc3b149b41b0a269f4a22df67fbfd90d508cdcec913dc`.
The [hint delta](../studies/native-884-cpsat-hint-delta.json) records the exact
884 assignment used in every run as model variable index/value pairs. It
adds the seven singleton values and updates the auxiliary completion, liveness,
and shared-SUB values obtained by fixing the native primary schedule in the
original full model. No primary issue, shift, lane, or encoding hint changes.
The rows are generated by the native exporter. The runner checks that removing
the 57 generated rows makes the two normalized protos identical and that each
added row accepts the common hint.

Run the solve commands from the study worktree under slot S. They write the exact
result and solver trace to the output directory. The long, manually interrupted
LP-free attempt is recorded for provenance and is outside the matched matrix.

```sh
solve_884() {
  uv run python scripts/build_slot.py run --slot S --who native-884-study --purpose "replay matched CP-SAT comparison" --minutes 5 -- python -m scripts.research.cpsat_884_study solve "$study_out" "$@"
}
solve_884 --dtime 2
solve_884 --dtime 2 --profile no-lp
solve_884 --dtime 2 --rows static
solve_884 --dtime 4
solve_884 --dtime 4 --rows static
for budget in 2 1.5; do
  solve_884 --dtime "$budget" --profile scheduling-lns --workers 4 --batch 0
  solve_884 --dtime "$budget" --profile scheduling-lns --workers 4 --batch 1
done
```
