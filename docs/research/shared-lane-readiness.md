# Shared conditional lane readiness in CP-SAT

The native lane model gives each read of a shiftable producer two precedence
rows. A consumer waits for the producer's corresponding scalar lane when the
producer runs as scalar ALU operations. Otherwise it waits for the producer's
vector issue cycle. The same selector and producer times can occur across
hundreds of reads.

The experimental protobuf pass adds one ready time per group with at least
three reads. When the shift selector is set, the ready time equals the lane
cycle. When it is clear, the ready time equals the vector issue cycle. Each
consumer then has one unconditional precedence requiring it to start at least
one cycle after the ready time. Both selector values give exactly one
extension of every feasible original assignment. Substituting that ready
time recovers the original active precedence for every consumer. The model
preserves the original variables, objective, resource intervals and hints.
When the selector and selected producer time are known in the hint, they
also determine the new variable's hint.

On the full native 884 graph this replaced 11,848 pairs with 11,848
unconditional precedences and 64 defining equalities. The paired models
therefore differ by 32 variables and 11,784 fewer rows. The native
`factored_static` work bounds are present in both factored-static arms.
The 32 groups are the eight lanes of each of four producers, with 3,
451, 513 and 514 consumer pairs per lane respectively.
The exhaustive reduced regression checks both selector values, every
assignment of the producer and consumer times, and interval reference
remapping. Complete 922 and 884 hints also pass a direct protobuf row
check in both forms.

## Results

The earlier two-unit no-head/tail trial with an 884-cycle hint ended
feasible at 884 with a bound of 878 in both arms. The control first
reported the hint at 1.381764 deterministic units and had 8,234
branches. The shared lane-readiness model first reported the hint at
1.375168 and had 8,236 branches. Removing only the tautological
precedences reproduced the control's deterministic measurements.
Neither model improved the 884-cycle hint in that trial. The no-head/tail
input and its shared rewrite had SHA-256 digests
`d61bc5aba11cc53610cdcef88b6453957065fc3776d503d9fb7b0d8ca889042a`
and `1f3005168f028320459e3b51ba787a32f3ad2ee55dc7609a2678207c7bcef539`.
[Earlier export recipe](native-resource-order-search.md#reproduce)

On the native main export with factored static bounds, both models kept
the 922-cycle input and reported a lower bound of 880 after 12
deterministic units. The complete hint was the sole incumbent event in
each solve. Both returned assignments agree on all 71,164 original
variables and match the input hint. Direct evaluation against the original
model found zero violations.

| Formulation | First incumbent at | Consumed deterministic time | Cycles | Lower bound | Response branches |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native factored static | 1.620288 | 12.001464 | 922 | 880 | 13,096 |
| Shared lane readiness | 1.612511 | 12.000258 | 922 | 880 | 12,672 |

The branches and time to publish the hint changed slightly. The two arms
made the same progress on the objective and bound in this budget.

For the second comparison, the 884-hint native export supplied the graph
and domains. Both arms removed the hint and required a makespan of at
most 883.

| Formulation | Consumed deterministic time | Status | Lower bound | Response branches | Conflicts |
| --- | ---: | --- | ---: | ---: | ---: |
| Native factored static | 12.691743 | UNKNOWN | 880 | 8,238 | 5 |
| Shared lane readiness | 12.204263 | UNKNOWN | 880 | 8,240 | 6 |

Both runs exhausted the configured 12-unit deterministic budget. CP-SAT
can overshoot the budget by finishing an internal batch. Neither arm
established feasibility at 883 or improved the lower bound. The
equivalent lane-readiness formulation reduced model size substantially,
with the same objective and bound results in both comparisons.

## Reproduce

Use a native release extension built at `f10fde725514ab670c0ad5910e6d175f2aa0b8d4`,
the merge commit for the 884 graph. Use the pinned
[884 emission plan](../studies/stage1-graded-884-plan.json) at that revision.
Keep the model and run artifacts in an empty scratch directory `OUT`
identified by an absolute path. Generate the native exports under an A
or B build slot and solve the exported models under slot S on the shared
machine.

```sh
export OUT
uv run python - <<'PY'
import json
import os
from pathlib import Path

plan = json.loads(Path("docs/studies/stage1-graded-884-plan.json").read_text())
options = plan["build_options"] | dict(
    address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    cpsat_greedy_alap_slack="none",
    cpsat_symmetry_rows="none",
    cpsat_lane_model="free",
    asap_alap_tightening="energetic",
    cpsat_compact_precedence=False,
    cpsat_makespan_rows="factored_static",
    cpsat_objective="makespan",
)
(Path(os.environ["OUT"]) / "options.json").write_text(json.dumps(options))
PY
for n in 0 10; do
  CPSAT_EXPORT_MODEL="$OUT/justify-$n.pb" SCHEDULER_NO_EXPORT_ON_ERROR=1 \
    uv run python scripts/research/export_point_model.py \
    --plan docs/studies/stage1-graded-884-plan.json --options "$OUT/options.json" \
    --encoding '' --out "$OUT" --tag "justify-$n" --set "greedy_justify=$n"
done
```

Use the checkout with this study to build and check the shared models.
The 922-cycle input produced the same SHA-256 in two independent native
export processes.

```sh
for n in 0 10; do
  uv run python -m scripts.research.share_lane_readiness "$OUT/justify-$n.pb" --out "$OUT/shared-$n.pb"
  uv run python scripts/research/check_hint_rows.py "$OUT/justify-$n.pb"
  uv run python scripts/research/check_hint_rows.py "$OUT/shared-$n.pb"
done
```

For the paired 922-cycle trials, run the following once per model with
OR-Tools 9.15.6755. The model digest, work budget and full incumbent
trajectory identify each run.

```sh
for arm in justify shared; do
  uv run python scripts/research/cpsat_plain.py "$OUT/$arm-0.pb" \
    --preset prod --workers 1 --seed 1 --probing-level 2 --dtime 12 --wall 1800 \
    --report "$OUT/$arm-weak-12.json" --save-solution "$OUT/$arm-weak-12.solution.json"
done
```

To test a sub-884 decision without a starting hint, add the same upper
bound to the original factored export and then apply the rewrite.

```sh
uv run python - <<'PY'
import os
from pathlib import Path

from ortools.sat import cp_model_pb2

directory = Path(os.environ["OUT"])
model = cp_model_pb2.CpModelProto.FromString((directory / "justify-10.pb").read_bytes())
makespan = next(i for i, variable in enumerate(model.variables) if variable.name == "makespan")
row = model.constraints.add(name="improvement_cutoff_883")
row.linear.vars.append(makespan)
row.linear.coeffs.append(1)
row.linear.domain.extend((0, 883))
model.ClearField("solution_hint")
(directory / "justify-cut883.pb").write_bytes(model.SerializeToString())
PY
uv run python -m scripts.research.share_lane_readiness "$OUT/justify-cut883.pb" --out "$OUT/shared-cut883.pb"
for arm in justify shared; do
  uv run python scripts/research/cpsat_plain.py "$OUT/$arm-cut883.pb" \
    --preset prod --workers 1 --seed 1 --probing-level 2 --dtime 12 --wall 1800 \
    --report "$OUT/$arm-cut883-12.json" --save-solution "$OUT/$arm-cut883-12.solution.json"
done
```

Use these SHA-256 digests to check the exported models.

```text
4bc35c9d2cd232d6f4080466101759810cf17ccbfb9e5723808116878f6d489f  justify-0.pb
0069ce05713c1a8b7acae0a5cefc465ac91c361321f4ee35619ba7da7ad44f90  shared-0.pb
75a8087f9c2381a6c3d17d7b6e2c453b2e6ae69fff71d172bf4e436c3221d3ba  justify-10.pb
1b9295eab4ed8298d27dc77e5c93c1f0f6102ce2fbfab3625b6c7d0895fa8f02  shared-10.pb
94b9ebe6a0220d77a010e58321a9b860653ea5e4fbc8d5017cafc872a86d8e49  justify-cut883.pb
b76ec4b7095b500a567903c147d9d23b0a9166db3f9ad2d49c2e504298490887  shared-cut883.pb
```
