# Choice-clock projections on a reduced compiler rung

The h10, batch 32, three-round `recipe891` prefix compiler model has an optimum of **37 cycles** in both arms. Adding source-implied choice-clock projections did not improve proof effort in this measurement. The model retains the compiler's scheduling and instruction choices, scratch cumulative and `checked` symmetry restriction; this is an optimum for that restricted model, not all possible programs or layouts.

| Formulation | Incumbent | Bound | Status | Deterministic time | Branches | Conflicts | Integer propagations |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Original | 37 | 37 | OPTIMAL | 0.155089665 | 6,347 | 176 | 572,502 |
| Original plus projected rows | 37 | 37 | OPTIMAL | 0.155278780 | 6,347 | 176 | 572,417 |

The matched runs use OR-Tools 9.15.6755, one worker, seed 0 and a six-deterministic-unit budget per arm. Neither is pinned to 37: the original makespan domain is 23–211 and its objective and hint are unchanged. The candidate retains every source variable and constraint in order and appends 248 redundant inequalities. It introduces no variables. [Exact solver receipt](receipt.json) · [source model](source.pb.gz)

## What was projected

The compiler model has 1,725 variables, 8,032 constraints, and 151 Boolean variables named for 102 shift, 32 select, 10 constant and seven CSE decisions. Its recipe is constructed by `scripts/research/prefix_native.py` for four groups and three rounds; its plan uses four `bits` and eight `bits-flow` accesses. The deep packet band is removed by recipe truncation, but shared-subtract and select-FMA choices are present.

The existing `choice_lags.add_choice_lags` checks original rows with two opposite unit-coefficient clocks and one Boolean. It finds 80 unguarded and eight guarded source rows. For example, the original unguarded `c99 - c95 - select_fma_extra_95_99 >= 1` implies the unconditional hull `c99 - c95 >= 1` and the stronger arm `c99 - c95 >= 2` when the original Boolean is true. The source row remains present. Similarly, the original `cse_sub_cycle_3 - c147 - select_choice_147 >= 1` is guarded by `cse_sub_active_3`; its projected hull retains that guard. All added rows follow by substituting Boolean values or taking their hull; no full-size workload constants or cutoff certificates are imported.

This is a test of the choice-clock projection used within the source-and-clock proof family, not a transfer of the full #554 resource inequalities. The nearly equal deterministic times and identical branches/conflicts show no useful speedup here; they do not establish that aggregate startup or drain service rows cannot help this or larger models.

The source was exported from repository commit `7ac08ab5`, with the prefix builder's ordinary makespan objective, `checked` symmetry, all capacity groups and no greedy ALAP cap. Its uncompressed SHA-256 is `bf81aeb99714e6f6367d2ba326a7f83079e3b78beff29257b252249983a6f05b`. During export, an old compiler binary inadvertently ran a short unleased solve before an export-only rebuild was installed. That run is excluded from this receipt; the model is serialized before solve, and both measurements above were subsequently made under solver slot S.

## Reproduce

```sh
PYTHONPATH=packages/cpsat_lab:. uv run python scripts/build_slot.py run --slot S --who reduced-choice-clock --minutes 5 --purpose 'compare reduced choice-clock projections' -- uv run python docs/research/reduced-choice-clock/compare.py
```
