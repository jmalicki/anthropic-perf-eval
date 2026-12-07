# Guarded endpoint work in the native 932-cycle model

The opt-in `guarded_work.py` generator adds one necessary linear row to a CP-SAT model with a direct makespan objective. In the ordinary mixed-address model this raised the native lower bound from 885 to 887 and kept the checked 932-cycle assignment. A constant floor gave the same full-search result. The priced row additionally let presolve reject eight simultaneously active expensive implementations at 887 cycles. The independently emitted 929-cycle executable uses a different scratch allocation and issue schedule.

| Model | Incumbent | Native lower bound | Deterministic units consumed |
|---|---:|---:|---:|
| Original | 932 | 885 | 2.002867 |
| Constant floor | 932 | 887 | 2.002963 |
| Guarded endpoint work | 932 | 887 | 2.001999 |

The source SHA-256 is `df59e6e9aac1774f6090ca498d85ad36f91141a7f4c95d0c41a9d1c7533bf8f4`. The original has 73,295 coordinates and 364,440 rows. The strengthened model has the same coordinates and one additional row. All three searches used the same complete witness, one worker and two requested deterministic units. The driver checks every row before and after solving.

## What the row proves

A task contributes its resource weight times its signed presence literal after the source proves its unit issue is inside the makespan whenever present. An unguarded task has presence one. Complementary guards with equal total weight can contribute a fixed quantity. For other guarded tasks the generator prices those proved to be strictly between the two endpoint windows. Other operations can still constrain capacity or data readiness in either endpoint projection.

For a clock `x` and a solution's makespan `M`, the age `M − 1 − x` locates the issue relative to the last tick. Every source difference `after ≥ before + lag` implies `age(before) ≥ age(after) + lag` under the same guard. The generator bounds dates and ages separately, treating the makespan's own age as −1. Only source-backed differences, domains, complementary implications and recognized Boolean rows enter the endpoint projections. Hence the row covers every makespan in the original domain. No incumbent clock, historical arm choice or externally supplied lower bound is used.

The two maximizations use actual cumulative capacities and unit intervals. Their objective counts only the priced tasks. A proven optimum upper-bounds endpoint work, while an unfinished solve receives the full capacity as its upper bound. For the middle ticks the total weighted capacity alone suffices. If the objective or capacities are unsupported, the endpoint windows might overlap, the projection exceeds its deterministic construction limit, or it cannot prove a service deficit, the generator returns the original model bytes.

On this source 40,868 arithmetic-issue alternatives qualify. The first three ticks can supply at most 76 weighted lanes and the last two at most 40. Together these five ticks leave at least 184 of 300 slots unavailable to the qualifying work. The row is

```text
60 × makespan ≥ 52,977 + 184 + 8 × number of charged guards that are true
```

The 320 charged guards are 256 select alternatives and 64 CSE alternatives. At 886 the mandatory work exceeds the available capacity by one lane. At 887 at most seven of these guards may be true. The incumbent uses zero. With the objective set to 887 and the first seven charged select alternatives fixed true, both presolve-only controls returned UNKNOWN. With the eighth also fixed, the constant-floor model returned UNKNOWN at 0.131140 deterministic units and the priced model returned INFEASIBLE at 0. Both probes requested 0.125 deterministic units. UNKNOWN provides no feasibility witness.

The reduced controls use independently constructed cumulative models with alternate vector and control implementations, both literal polarities, and an optional test case with a compulsory issue that may run past the objective. The open and cheap arms retain the exact optimum 3. The costly arm retains optimum 4. Tests also verify source preservation on unsupported instances and bounded propagation on positive lag cycles.

## Reproduction

Use the project Python and approved solver slot. The generic command reads a binary CpModelProto and writes to a new path. The optional `--resource-weights` accepts a JSON map of source cumulative names to nonnegative integer weights. A zero weight keeps that resource's capacity in the projections.

```sh
study=docs/research/guarded-endpoint-work
PYTHONPATH=packages/cpsat_lab:. python docs/research/native-proof-strength/guarded_work.py source.pb strengthened.pb
python -m pytest -q tests/test_guarded_endpoint_work.py
```

To regenerate the pinned export, run the study driver with compiler commit `5d43b96d2aa7fced590156ee33edea184f1f9229` and its CP-SAT-enabled native extension. Its fixed ordinary source options reproduce the selected graph without re-running the portfolio. Then return to this checkout for the comparison.

```sh
PYTHONPATH=. python /path/to/study/export_selected.py /new/path/selected
PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" /new/path/selected/model.pb /tmp/guarded-matched.json
```

The source and retimed executable are checked separately. Run the physical verifier and retimer from compiler commit `1743e7ad613b3f9c11c642a6ccdc772d1eb4a91a`.

```sh
PYTHONPATH=. python -m scripts.research.retime_scratch /new/path/selected/kernel.json /tmp/retimed-929.json
PYTHONPATH=. python docs/research/physical-scratch-retime/evidence.py /new/path/selected/kernel.json /new/path/selected/source.json /tmp/retimed-929.json
```

The 929 tape matches all 504 potentially written words of the source SSA on each header ABI. The physical family's independent floor is 899 with its memory chronology and atomic engine choices, or 885 when only scratch value dependencies are retained. Those results and exact tape digests are in `physical.json`. They do not provide a 929 assignment to the native model.
