# Folding input displacements into shared affine biases

A shared scalar intercept can absorb a per-group vector translation. In wrapping 32-bit arithmetic, `(x + d) * k + bias` equals `x * k + (bias + d * k)`. The compiler follows the FMA addend through nested FMAs and vector selects, and applies the same correction to both arms of a select. Scalar add and subtract paths carry the correction to a literal. Each new scalar or broadcast expression is shared across the groups that need it. Existing users keep the original values and result registers keep their lane aliases. [Source experiment on the fused packet layout](https://github.com/jmalicki/anthropic-perf-eval/pull/670)

- `--transform affine-displacement` applies the rewrite before scheduling.
- `--cpsat-affine-displacement-choice` offers the original and folded implementations to the same whole-kernel solve. Use `--no-valu-shift` to admit sites where a translation could otherwise use the CP-SAT scheduler's scalar shift alternative. The scheduler currently needs a translation to remain unconditional to offer that encoding.

Admission checks scalar and vector operand widths, lane-uniform displacements and multipliers, independent issue edges and observable effects. Every reused literal and its selectable encodings must agree under the model's actual first named suppliers. An uncertified bias literal is materialized afresh when the rest of the rewrite is proved. An uncertified factor leaves the original arithmetic in place. The open choice currently requires a whole-kernel model without shared-subtraction groups.

## Reduced comparisons

The independent issue model uses one worker, seed zero and a 0.3 deterministic-time budget. Every result reached its lower bound. The driver replayed each calendar at physical scratch addresses on three seeds and compared all memory words with the corresponding original schedule. The late-coordinate case appends a dependent chain before the translation. The shared-reader case also observes both the translated value and an unmodified bias. [Independent model and replay](affine_displacement_probe.py)

| Case | Original cycles | Forced cycles | Open cycles | Folds selected in open | Original / forced / open deterministic time |
| --- | ---: | ---: | ---: | ---: | --- |
| Late coordinate | 14 | 13 | 13 | 1 of 3 | 0.000052237 / 0.000055925 / 0.000410897 |
| Six groups with mixed displacements | 14 | 14 | 14 | 0 of 6 | 0.000081379 / 0.000697264 / 0.013407066 |
| Independent readers | 8 | 8 | 8 | 0 of 1 | 0.000018116 / 0.000023363 / 0.000066490 |

The open late-coordinate solve reached the forced optimum with one fold. The six-group forced schedule issued five fewer VALU instructions while paying for one additional LOAD and four ALU instructions. The independent-reader case kept the original translation live in the forced schedule. The six-group open model took 2,405 branches and 91,741 integer propagations, compared with 50 branches and 493 propagations on the original model. These measurements use the independent issue model with fixed scratch allocation. The Rust tests also send the original, forced and open SSA through compiler scheduling, address assignment and lowering, then compare replayed machine bundles against original SSA execution.

```sh
uv run python docs/research/affine_displacement_probe.py
./scripts/test.sh rust-shallow affine_displacement -- --nocapture
```

## Native compiler comparison at `06624aaf`

The focused Rust run used one worker, seed zero and a 0.5 deterministic-time budget. Every arm lowered and replayed at allocated scratch addresses on three inputs. The runtime-scale control offered zero sites. [Hosted native test and solver logs](https://github.com/jmalicki/anthropic-perf-eval/actions/runs/47576205233)

| Native fixture | Original cycles / bound | Forced cycles / bound | Open cycles / bound | Folds selected in open | Original / forced / open deterministic time |
| --- | ---: | ---: | ---: | ---: | --- |
| Shared readers, six groups | 21 / 21 | 23 / 23 | 22 / 20 | 0 of 6 | 0.038844426 / 0.049284613 / 0.500016369 |
| Shared readers and longer coordinate chain, six groups | 21 / 21 | 23 / 23 | 28 / 20 | 1 of 6 | 0.192154576 / 0.276551648 / 0.500050655 |
| Runtime scale | 21 / 21 | 21 / 21 | 21 / 21 | 0 of 0 | 0.036953896 / 0.036953896 / 0.036953896 |

The two open six-group solves consumed the deterministic budget and returned feasible schedules. Both had the original implementation available, and both left a wider gap than the original solve closed. The longer chain's open solve exercised a mixture of original and folded implementations in the same allocated program.

## Native compiler comparison after reconciliation

The same nine fixtures passed allocated physical replay on three memory
inputs at source revision `8422bd0a`. The current open model chose one
fold on the longer chain and kept an open bound in both six-group cases.
The tests read the chosen FMA operands to count folded sites.

| Native fixture | Original cycles / bound | Forced cycles / bound | Open cycles / bound | Folds in open | Original / forced / open deterministic time |
| --- | ---: | ---: | ---: | ---: | --- |
| Shared readers | 21 / 21 | 23 / 23 | 23 / 20 | 0 of 6 | 0.008719955 / 0.039027886 / 0.502714860 |
| Shared readers and longer coordinate chain | 21 / 21 | 23 / 23 | 29 / 20 | 1 of 6 | 0.195552637 / 0.205166493 / 0.692062390 |
| Runtime scale | 21 / 21 | 21 / 21 | 21 / 21 | 0 of 0 | 0.008613272 / 0.008613272 / 0.008613272 |

The requested deterministic budget remains 0.5 per arm. The consumed
time columns include the final solver batch. The native guards also
exercise a disagreeing constant menu, a faulting first named supplier,
unsafe replacement-literal reuse, invalid vector operand widths, and
conditional issue edges outside the matched expression.

The subsequent reconciliation with main `25d012717` reproduced all nine
native comparison rows, including their deterministic work to the shown
precision. Existing structural providers run first. A native solve with
a broadcast-reload group keeps that group's exclusive selector layout.
The affine displacement offer uses no synthetic scratch input.
On the existing H5/B16/R3 forced broadcast-reload control, enabling
affine displacement leaves both forced reloads active and records zero
displacement offers. The model and physical tape are byte-identical
with the displacement option off and on. Both runs prove 57 cycles
at 1.854523846 deterministic units and pass both-layout replay.
