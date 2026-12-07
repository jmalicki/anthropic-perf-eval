# Independent affine full-bias choices

An address can compute `p*w + (a*m + select(q, y, n))` with two FMAs.
The late-first form selects between `y+w` and `y`, and between `n+w` and
`n`, before the high selector and the remaining FMA. The expression agrees
modulo 2³² when `p` is Boolean. The opt-in
`--cpsat-packet-full-bias-choices` uses the typed affine-join matcher from
[#686](https://github.com/jmalicki/anthropic-perf-eval/pull/686). It offers this
form alongside the original. The existing early-first option still needs a
resident palette. Shifted operands either reuse proved existing vectors or
come from paid, shared VALU additions. The pass checks the full effect cone.
A later duplicate broadcast tag can become optional only when the exact first
tagged scalar supplier is still mandatory. Native ALU derivations retain the
same supplier ID through physical lowering.

## Matched current native study

All measurements use the graded ordinary 883 plan, the same verified complete
883 starting hint, one worker, seed zero, interleaved randomized search,
linearization and probing level 2, and a four-unit deterministic budget.
They retained the original choices and replayed the same 883-cycle
physical tape on both ABIs with seeds 123 and 9241. Native static dataflow
verification passed for the actual SSA source and tape. The
[receipt](joint-bias-model/receipt.json) pins model and instruction digests,
the pool and port totals, and replay scope.

| Model | Incumbent / bound | Variables | Constraint rows | Deterministic time |
|---|---:|---:|---:|---:|
| Native compact, floor | 883 / 880 | 72,644 | 348,641 | 4.002545025 |
| Native expanded, floor | 883 / 867 | 76,228 | 357,529 | 4.001043864 |
| Native expanded, engine_load | 883 / 866 | 76,222 | 357,528 | 4.001030029 |
| Standalone compact | 883 / 880 | 72,644 | 348,641 | 4.002545025 |
| Standalone expanded | 883 / 867 | 76,228 | 357,529 | 4.001043864 |
| Standalone expanded, new groups fixed original | 883 / 867 | 76,228 | 357,617 | 4.000887173 |

Native OR-Tools is 9.15.9999. The standalone comparison uses 9.15.6755
on exports of the same native models. The expanded model has 88 new
binary choices, 24 at R5, 32 at R7 and 32 at R9, in addition to the same
62 shallow choices. The fixed diagnostic adds exactly 88 equality
rows. Each pinned original selector requires its original body, and
the two new shared setup additions are absent. All 62 prior groups
retain both implementations. The comparison preserves the projected
program choices, with the expanded model's optional clocks and
auxiliaries still present. The complete fixed-slice assignment replayed
against the byte-identical original native protobuf. Its 883 cycles and
physical digest were reproduced, and the bound in the table comes from
the standalone solve.

The compact graph enters presolve with a makespan domain starting at 878
and an explicit floor of 880. The expanded floor model starts at 866
with an explicit floor of 867. The expanded source relaxation persists
when the new groups are pinned original.

## Exact issue trade

The native presence rows authenticate one private old bias VSELECT
for every replacement. A new arm retires that select and one FMA,
adding three selects overall. The net is two more FLOW issues and one
fewer VALU issue per selected arm. R5 and R7 reuse resident shifts.
The two new VALU additions are shared across the R9 replacements.
Their source broadcast stays live on the original arms and also feeds
both setup additions on the replacement arms.

The checked original tape uses 1,655 LOAD, 861 FLOW, 5,273 VALU,
10,471 ALU and 95 STORE. With every other encoding frozen to that tape
and clocks free, let `k` count the replacements. Then

```text
H >= max(861 + 2k, ceil((52655 - 8k + 16*[any R9 replacement]) / 60)).
```

The minimum of this optimistic count envelope is 877, with minimizers
at `k = 5..8` outside R9. At `k = 0` it is 878. The full open
model can change other encodings, including the shallow choices. The
frozen-count result applies to the slice above.

The [whole-calendar service study](joint-bias-model/whole-service.md)
adds five source-derived presence rows to the expanded graph. Its
matched open bound is 876, and the slice with all 88 new groups fixed
original reaches 878. Both enhanced assignments physically replay at 883.

## Reduced and historical controls

A reduced native fixture has two eligible sites and lacks the shifted
palettes. The four fixed schedules attain the proved optima 8, 10, 10
and 12 cycles for choices 00, 01, 10 and 11. Each passes native allocation
and complete-memory replay. The two new vector operations are charged
once when either site uses them and disappear when both original arms
are selected.

The historical pre-reconciliation experiment offered only 24 R5 groups.
Its shallow-only and expanded results were 883/880 and 883/875 with
4.002351 and 4.001055 deterministic units in OR-Tools 9.15.6755. Both
retained the 883 tape. These numbers describe the historical 24-site
source, with a different proof model from the current 88-site source.

## Reproduction

Run the build and replay commands from the project root with the native CP-SAT
extension and the project root on Python's module path. Run
`fix_groups.py` and `audit.py` in a separate Python process with
OR-Tools 9.15.6755 and `packages/cpsat_lab` on `PYTHONPATH`.
Use the repository's solver lease for each solver run. Each output
path must be new.

```sh
study=docs/research/joint-bias-model
python "$study/build.py" shallow "$scratch/compact"
python "$study/build.py" expanded "$scratch/expanded"
python "$study/build.py" expanded "$scratch/engine-load" --makespan-rows engine_load
PYTHONPATH=.:packages/cpsat_lab python "$study/fix_groups.py" \
  "$scratch/compact" "$scratch/expanded" "$scratch/slices"
PYTHONPATH=.:packages/cpsat_lab python "$study/audit.py" \
  "$scratch/compact" "$scratch/expanded"
python "$study/build.py" expanded "$scratch/replay" --replay "$scratch/slices/fixed-expanded"
```
