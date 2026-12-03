# Crossover on two feasible native scheduling parents

The experiment uses complete 886- and 885-cycle assignments on the same
exported model. The two protobufs are byte-identical after clearing only their
solution hints. The input has 71,148 variables and covers the original
operation, memory, resource and scratch constraints. The driver requires one
unscaled integer makespan minimization objective. The independent assignment
check evaluates the original variable and objective domains and every enforced
constraint. The known 884 schedule was reserved from the solver inputs.

The target is one cycle below the faster parent. The unrestricted arm retains
the full graph and cuts only the makespan domain. Three proposal arms reuse
that exact target and retain all the original constraints.

- Agreement fixes only modes and operation cycles shared by both parents.
- The temporal envelope widens the parental time range by one cycle and
  allows earlier placement for the shorter target. Agreed modes remain fixed.
- Relinking uses the same envelope and mixes whole operation decisions at a
  resource-calendar cut. A partial hint projects the selected parent times
  onto the target horizon. It also supplies active lane and FMA times.
  The first three arms use the same partial hint from the faster parent.

All additional domain restrictions are temporary. A neighborhood bound pertains
to that subproblem. The complete-model validator checks any returned assignment
before it can be used for original compiler replay.

## Matched 886 and 885 comparison

Only 294 of the 12,032 operation cycle assignments were equal. There were
979 differing shift choices. The agreement arm fixed 294 operation times
and 3,132 modes. The envelope and relinking arms narrowed 12,032 operation
cycle domains. The relinking cut was at cycle 451. It took 6,435 operations
from the faster parent and 5,597 from the slower one.

| Arm | Configured dtime | Consumed dtime | Status | Bound and scope | Branches |
| --- | ---: | ---: | --- | --- | ---: |
| Unrestricted | 0.65 | 0.650686 | UNKNOWN | 878, full | 114 |
| Agreement | 0.65 | 0.650814 | UNKNOWN | 881, neighborhood | 161 |
| Temporal envelope | 0.65 | 0.650687 | UNKNOWN | 883, neighborhood | 243 |
| Relinking | 0.65 | 0.650510 | UNKNOWN | 883, neighborhood | 235 |

Both parents are actual native schedules on the same pinned #357 emission with
different greedy justification counts. The exact compiler reconstructed each
input from all 71,148 fixed values. Both reconstructed inputs passed strict
upstream checks, the frozen memory frame check and sampled replay on both
layouts. All four matched solves returned UNKNOWN.
[Decision record](cpsat-schedule-crossover-results.json)

## Further diagnostics

A deeper pair opened the shared mode choices and enabled CP-SAT hint repair
for both envelopes. It retained the 884 target. With 1.6 deterministic units
configured, the single-parent seed consumed 2.054565 and the mixed seed
consumed 2.082807. Both returned UNKNOWN with the same neighborhood bound
of 883 and zero response branches. OR-Tools overshot both configured limits.
The two changes were tested together.

The wider 922/886 input pair supplied the same graph with different complete
hints. With target 885, both arms returned UNKNOWN. Full search consumed
0.655610 deterministic units and reported bound 878. The envelope consumed
0.650205 and reported neighborhood bound 884. These solves used the 922
and 886 assignments exclusively.

A diagnostic combined an envelope for scalar lanes active in both parents
with hint repair. OR-Tools 9.15.6755 aborted in `MinimizeL1DistanceWithHint`
on the `heuristics.fixed_search != nullptr` assertion. The process exited
before reporting consumed deterministic time or a solver status. The driver
rejects this combination. The retry with ordinary hint handling narrowed
3,296 active lane times and returned UNKNOWN at 0.800047 deterministic units
with 311 branches, three conflicts and neighborhood bound 883. All nine
completed solves left the supplied incumbent unchanged.

## Reproduce

Generate the raw parent protobufs from the exact native #357 compiler at
`188b1f3e3a61e2a34cbcc75e4e3d7890cde085ea`. Use the connected 884 emission
plan and its inherited round-three address forms to specify the fixed graph.
Use greedy justification counts 1 and 3 to supply the independent parent
assignments, or 0 and 1 for the wider control. The plan selects the common
emission. All solver inputs are the two parent protobufs supplied to the
crossover command.

Use this build invocation with the release scheduler and an existing output
directory. Run the generator under a build slot.

```python
import json
import os
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan

plan = json.loads(Path("docs/studies/stage1-graded-884-plan.json").read_text())
out = Path("artifacts/crossover")
out.mkdir(parents=True, exist_ok=True)
forms = {f"r3.g{i}": mode for i, mode in enumerate(plan["incumbent"]["address_encoding"])}
for iterations in (0, 1, 3):
    model = out / f"justify-{iterations}.pb"
    if model.exists():
        raise FileExistsError(model)
    os.environ["CPSAT_EXPORT_MODEL"] = str(model)
    options = plan["build_options"] | dict(
        rounds=16, address_forms=forms, use_greedy=False,
        greedy_justify=iterations, cpsat_greedy_bounds="policy-only",
        cpsat_split_shift_hint=True, cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none", cpsat_lane_model="free",
        asap_alap_tightening="energetic", cpsat_objective="makespan",
        cpsat_compact_precedence=False, cpsat_makespan_rows="none",
        cpsat_deterministic_time=0.01, cpsat_time_limit=180, cpsat_workers=1,
    )
    try:
        build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), verbose=True, **options
        )
    except RuntimeError as exc:
        if "CP-SAT scheduling failed" not in str(exc):
            raise
    assert model.is_file()
```

Run one-worker Python OR-Tools 9.15.6755 under solver slot S. An exported
`solution.json` can be paired with either original parent protobuf in the
compiler's `CPSAT_REPLAY_DIR` to verify allocation and reconstruct the tape.
Rebuild with that parent's justification count and grade the emitted tape.

```sh
uv run python scripts/build_slot.py run --slot S --who packet-crossover \
  --purpose "compare native parent crossover" --minutes 8 -- \
  uv run python -m scripts.research.cpsat_schedule_crossover \
    artifacts/crossover/justify-1.pb artifacts/crossover/justify-3.pb \
    --arm unrestricted --arm agreement --arm envelope --arm relink \
    --deterministic-time 0.65 --out artifacts/crossover/results
```

To reproduce the deeper paired search, use `--arm envelope --arm relink
--free-shared-modes --repair-hint --deterministic-time 1.6`. For the wider
control supply `justify-0.pb` and `justify-1.pb` with `--arm unrestricted
--arm envelope --deterministic-time 0.65`. The completed lane-only retry
used `--arm relink --lane-envelope --deterministic-time 0.8`.
