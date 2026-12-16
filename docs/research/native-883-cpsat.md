# Production CP-SAT on the native 883 calendar

The whole-kernel solver accepted the complete hint from the graded reserve-shift recipe at 883 cycles. After 12 requested deterministic units it returned **FEASIBLE at 883 with lower bound 878**. The incumbent lowered byte-for-byte to the pinned native instructions. The run did not resolve 882.

The production build used compiler source `c4376cec`, native OR-Tools `9.15.9999`, and the committed 16-round, batch-256, height-10 [reserve plan](../studies/stage1-graded-883-plan.json). The model includes physical scratch lifetime constraints, flexible split for eligible VALU operations, scalar constant encodings, and select forms. The greedy warm start preserves the plan's reserve shift policy and ten justification passes. No greedy-cycle ALAP cap or declared ordering rows restrict the full solve.

| Artifact or count | Value |
| --- | --- |
| Exported model SHA-256 | `0c126d106f938d05bc51b8500e10add2a7bedaad3f13d608e33335ce38ff3a1d` |
| Native tape SHA-256 | `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b` |
| SSA ops, model variables, constraints | 12,027 / 71,132 / 345,125 |
| Hint split shifts, whole shifts, scalar constants, selects | 553 / 351 / 33 / 256 |

The model hint matches the pinned schedule's issue cycles, individual shifted lane cycles and encodings. Fixing all variables to their hinted values in the exported model returned OPTIMAL at 883 after `1e-8` deterministic time. That result certifies the assignment. In the optimization run all timing and encoding choices remained open. The lowered native result passed symbolic dataflow and sampled simulation on both header layouts, and all strict frozen upstream tests.

## Search results

The complete hint was the sole unique incumbent in the stock run. After presolve, the first `default_lp` task consumed 10.68 deterministic units, with 22,608 LP iterations and 1,979 cuts. It moved neither objective nor bound. The other full workers and all scheduling LNS workers ran zero tasks in that slice.

The exported-model controls use Python OR-Tools `9.15.6755`. Unless specified otherwise, the solver uses one worker, interleaving, seed 0, linearization level 2 and probing level 2.

| Run | Requested | Consumed | Status and stop | Cycles | Bound | Branches / conflicts |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| Native stock smoke | 0.001 | 0.001516 | UNKNOWN, deterministic budget during presolve | — | — | 0 / 0 |
| Native stock | 12 | 12.0011 | FEASIBLE, deterministic budget | 883 | 878 | 14,953 / 0 |
| Native static work rows | 12 | 12.002030 | FEASIBLE, deterministic budget | 883 | 880 | 14,449 / 0 |
| Export, makespan at most 882 before presolve | 12 | 12.002029 | UNKNOWN, deterministic budget | — | 878 | 9,098 / 5 |
| Export, scheduling LNS portfolio | 12 | 1.743251 | FEASIBLE, incomplete early stop | 883 | 878 | 0 / 0 |
| Export, `no_lp` full worker | 12 | 4.189036 | FEASIBLE, incomplete early stop | 883 | 878 | 28,657 / 10 |

The native static work rows give a two-cycle stronger bound at the same requested deterministic budget. They add 57 constraints and the result lowers to the same pinned 883 tape. Neither native run reaches 882.

The scheduling LNS portfolio skips the full-search workers and generic graph and random LNS. Eight scheduling neighborhoods completed. Neither the incumbent objective nor the bound moved. The no-LP worker also left both values unchanged. On the identical export, disabling automatic symmetry took 1.418520 deterministic units to return its first incumbent, compared with 1.323464 at the stock automatic symmetry level. A separate exact projection of 7,505 implied max-cycle bounds preserved 883 and 878 at two deterministic units with the same branch and conflict counts as stock. Both settings stayed experimental.

The existing [native endpoint checker](native-884-endpoint-certificate.md) certifies **881** on this exact 883 export. It counts 52,647 mandatory interior arithmetic lane units and verifies the startup, penultimate and final interior caps at 41, 48 and 16. The different #357 export has an 882 floor.

## Reproduce the production run

From an isolated checkout with the release extension installed, use a solver slot with this build. The address encoding maps the recorded depth-three site keys to their selected forms.

```python
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan

plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
forms = {f"r3.g{i}": f for i, f in enumerate(plan["incumbent"]["address_encoding"])}
options = plan["build_options"] | dict(
    rounds=16, batch_size=256, forest_height=10, use_greedy=False,
    enable_eliminate_vbroadcast=False, cpsat_split_shift_hint=True,
    cpsat_greedy_bounds="policy-only", cpsat_greedy_alap_slack="none",
    cpsat_symmetry_rows="none", debug_ablation="disable-makespan-bounds",
    cpsat_objective="makespan", cpsat_deterministic_time=12,
    cpsat_time_limit=480, cpsat_workers=1, cpsat_interleave=True,
    cpsat_random_seed=0, address_forms=forms,
)
os.environ["CPSAT_EXPORT_MODEL"] = "model.pb"
instrs, stats = build_kernel_with_args(
    emission_plan=expand_plan(plan, 16, 32, 10),
    output_json="schedule.json", verbose=True, **options,
)
save_kernel_to_json(instrs, "native.kernel.json", 10, 256, 16, 123, values_only=True)
print({k: v for k, v in stats.items() if k.startswith("cpsat_")})
```

Replace the debug ablation with `cpsat_makespan_rows="static"` for the matched static arm.

The result reports the native status, budget stop, consumed deterministic time and model size. A whole-kernel solve that returns no incumbent includes the solver outcome in the build failure. The returned lower bound applies to the model and its selected compiler configuration.

```sh
python -m verification.kernel_dataflow --kernel native.kernel.json --scheduler schedule.json
scripts/check_upstream.sh --strict --kernel native.kernel.json
python -m scripts.research.cpsat_endpoint_certificate model.pb --startup 41 \
  --sha256 0c126d106f938d05bc51b8500e10add2a7bedaad3f13d608e33335ce38ff3a1d
```
