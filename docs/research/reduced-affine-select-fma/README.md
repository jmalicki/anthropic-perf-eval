# Affine-select offers on a reduced benchmark kernel

The native compiler recognized four affine selects in a height-4, batch-32, five-round tree-hash program. Opening the equivalent VALU FMA choices selected one of the four. The fixed-instruction and open models both returned 78-cycle schedules and a lower bound of 77 at the same deterministic budget. This is a positive transfer of the rewrite from the [independent SSA program](../native-boolean-select-fma.md#independent-affine-select-program) to an ordinary benchmark build.

The input uses the graded, values-only contract and a depth-3 packet record whose fields are ordered `[2,0,1]`. The four round-3 address forms are `a,a,b,b`, the first four forms from the [full reserve plan](../../studies/stage1-graded-883-plan.json). Those build options are shared by both arms. The matcher follows the ordinary emitted VSELECT's predicate and broadcast scalar definitions, with no selected site list. All original VSELECTs remain available in the open arm. The selected FMA replaced VSELECT 453 at result register `v959_v`.

| Arm | Offered / selected | Native status | Incumbent / lower bound | Lowered cycles | Deterministic units used |
| --- | ---: | --- | ---: | ---: | ---: |
| Fixed instructions | 0 / 0 | FEASIBLE | 78 / 77 | 78 | 12.000000175 |
| Open alternatives | 4 / 1 | FEASIBLE | 78 / 77 | 78 | 12.000001676 |

Both starts use identical hints for the 535 original issue clocks and a 110-cycle makespan hint. CP-SAT minimizes makespan with one worker, seed zero, a 12-unit deterministic budget, and the ordinary 1,535-word scratch constraint. Compiler constants use LOAD, built-in selects use VSELECT, and VALU-to-ALU shifts are disabled in both arms. Greedy ALAP and model symmetry rows are disabled. Both tapes pass exact kernel-to-SSA dataflow replay and sampled reference and memory-frame checks on both header layouts. The same source-bound LOAD argument gives 77 in both models. Thirty-two compulsory loads must fit from cycle 39 through makespan minus 23, at two slots per tick. [Results and digests](receipt.json) · [Fixed model](fixed.pb.gz) · [Open model](open.pb.gz) · [Fixed tape](fixed.kernel.json.gz) · [Open tape](open.kernel.json.gz)

A separate feasibility query capped both exports at 77 and cleared the hint and objective. Both arms returned UNKNOWN after their eight-unit deterministic budgets. The optimum of each offered program remains in [77, 78].

Omitting the explicit address forms on this reduced input is a zero-match control. Enabling the matcher produces exactly the same serialized CP-SAT model as leaving it disabled. The two alternative address configurations `bbbb` and `cccc` expose eight and four sites respectively in an export screen.

## Reproduce

Use the native CP-SAT extension and the repository Python environment. The archived runs use the extension built at `73482fe1` from `90ee4914`. The compile-time mandatory issue window prototype in that binary is inactive under their explicit `cpsat_makespan_rows=none` setting. Run the paired optimization under solver slot S with a fresh output directory.

```sh
study=docs/research/reduced-affine-select-fma
out=$(mktemp -d)
PYTHONPATH=. python scripts/build_slot.py run --slot S --who reduced-affine-select --minutes 6 \
  --purpose 'compare native fixed and open affine selects' -- \
  python "$study/run.py" "$out/paired" --forms aabb --budget 12

PYTHONPATH=. python "$study/run.py" "$out/default" --forms default --export-only
cmp "$out/default/fixed.pb" "$out/default/open.pb"

PYTHONPATH=. python scripts/build_slot.py run --slot S --who reduced-affine-cutoff --minutes 4 \
  --purpose 'compare the 77-cycle decision on archived models' -- \
  python "$study/cutoff.py" --budget 8
```
