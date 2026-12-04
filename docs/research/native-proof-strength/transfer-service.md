# Transfer the all-horizon resource rows

The archived three-round, batch-32 export in the native FLOW-pair study has a stock bound of 53 cycles at one deterministic unit. Its 54-cycle assignment was replayed by the compiler. The same source exposes a different resource profile from the full-size reserve export used for the first all-horizon service proof. [Native FLOW pair study](../native-flow-pair-bound.md)

On the three-round export, signed difference propagation admits eight VALU clocks and 64 alternative scalar lane clocks in the last tick. The store-owned drain checker requires every compulsory arithmetic clock to have a deadline at or before the penultimate tick. This source fails that premise. The archived 54-cycle assignment uses the last tick for two stores. A last-tick deadline hull therefore establishes a gap in the extracted proof, and the archived assignment demonstrates one legal placement.

The affine workload gives an independent limit on what the same short windows can prove on this shape. The ALU/VALU workload ranges from 1,946 to 2,147 weighted lanes when each Boolean is varied independently. The VALU workload is at most 264 instructions. Even zero arithmetic service in the first and last three ticks yields a makespan floor of at most 42. Zero vector service in the first four and last three ticks yields a floor of at most 51. These limits hold for every assignment to the workload selectors, so the two rows cannot exclude a makespan of 53 on this export by themselves.

## Full-size reserve variant

The compiler generated a second 16-round, batch-256 model by changing address site `r3.g0` from form `a` to form `b` in the normal reserve build. The exported model has 71,133 variables and 345,125 rows. Its uncompressed SHA-256 is `c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a`. The compiler's complete hint uses 884 cycles and 902 shifts. Fixing this hint verifies the augmented model at 884 in `1e-8` deterministic units.

The checker recovers 52,647 compulsory weighted lanes plus the original optional work. Let `M` be makespan, `S` the original shift count, `K` the count of 323 optional VALU issues, and `A` the count of three optional single-lane ALU issues. The solver proves a three-tick launch credit of 76 weighted lanes and a four-tick credit of 14 vector slots in 0.058725 and 0.143306 deterministic units. The source-derived store-owner proof bounds the drain at 64 weighted lanes, hence at most eight vector slots. The three ALU terms are the positive presence literals at source variable IDs 50,200, 50,206 and 50,217. Their source release lower bounds are all one, so the launch projection counts their possible work. The makespan-relative deadlines are `M−74`, `M−199` and `M−167`, which exclude them from the drain. These terms give

```text
60 M − 8 K − A ≥ 52,867
 6 M + S − K   ≥  6,196
```

The arithmetic row forces a lower bound of 882 cycles on the full source domain [878, 12,027]. At 882 the vector row forces at least `904 + K` shifts.

## Matched original-objective solves

All four arms used Python OR-Tools 9.15.6755 with one worker and seed zero and returned FEASIBLE. The three-round comparison used the Python solver's defaults. The earlier 53-cycle lower bound came from the compiler's native solver settings. Both three-round rows also accept the archived 54-cycle witness. [Certificate and solver receipts](transfer-service-receipt.json)

| Export | Original or augmented | Requested deterministic units | Consumed deterministic units | Incumbent | Bound |
| --- | --- | ---: | ---: | ---: | ---: |
| Full-size reserve variant | Original | 2 | 2.050900 | 884 | 878 |
| Full-size reserve variant | Two rows | 2 | 2.052885 | 884 | 882 |
| Three-round control | Original | 1 | 1.000129 | 55 | 52 |
| Three-round control | Two rows | 1 | 1.000129 | 55 | 52 |

## Source checks and exact rows

The transfer checker verifies both engine capacities and each unit issue interval from the native model, checks that every active arithmetic issue lies in the makespan horizon, and counts work directly from the original presence literals. A positive literal contributes its coefficient times the Boolean, and a negative literal contributes the coefficient times one minus the Boolean. The checked existing shift-count equality can replace the corresponding selector terms. Optional arithmetic can occupy either endpoint because each endpoint projection counts its contribution.

The startup proof projects the original first ticks. For the suffix, set the numeric coordinate of an issue at tick `x` to `M - 1 - x`, where `M` is the actual makespan. The checker obtains these domains and edges by translating to the upper endpoint of the source makespan domain, then reversing the clock. This converts the last tick to tick zero and reverses each signed difference edge. Presence conditions keep their original Boolean values. The same threshold projection then uses the reverse edges and original engine capacities to upper-bound work in the suffix. If the older mandatory-store owner proof applies and all additional optional intervals lie before the suffix, the checker can use that certificate instead.

For either resource weight, let `W` be the exact affine workload, `C` the weighted capacity per tick, and `H` and `T` the head and tail widths. Proved head and tail credit upper bounds `P` and `D` give `W ≤ P + C(M - H - T) + D`. The transfer checker appends the corresponding two linear inequalities, with every original variable, row, hint and objective preserved.

## Reproduce

Run from this repository in the project's OR-Tools environment.

```sh
study=docs/research/native-proof-strength
small=docs/research/cpsat-lab-three-round
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-three-round-service --purpose 'Check transferred full objective rows' --minutes 4 -- \
  python "$study/transfer_service.py" "$small/native-model.pb.gz" --budget 1 --compare 1 \
  --witness "$small/native-54.solution.json.gz"
```

The full-size variant requires the native release extension, built with the compiler at `6900d2b43b8cefc8a1a247b4d0b523165c2e28c1` in this run. The normal compiler export consumed 0.001505 deterministic units before stopping with an unknown search result. The exported original objective and complete greedy hint are available for the paired Python solve.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
export PYTHONPATH=packages/cpsat_lab:.
python -m scripts.build_slot run --slot any-build --who native-service-export \
  --purpose 'Export the alternate reserve address plan' --minutes 4 -- \
  python "$study/export_service_variant.py" "$scratch/model.pb"
python -m scripts.build_slot run --slot S --who native-service-transfer \
  --purpose 'Compare alternate reserve objectives' --minutes 8 -- \
  python "$study/transfer_service.py" "$scratch/model.pb" --budget 2 --compare 2 --check-hint
```

## Lower a strengthened solution through the compiler

Add `--replay-dir` to the transfer checker to solve the strengthened objective once and save all original-index variable values. The directory receives the exact original export as `model.pb`, the complete assignment as `solution.json`, and the solve receipt printed to stdout includes the SHA-256 of the exact assignment bytes. The endpoint proof budget (`--budget`) and the strengthened objective budget (`--solve-budget`) are independent. Both use deterministic time. An unsuccessful proof or a solve without a feasible assignment produces no replay directory.

For the alternate reserve plan, run these commands after the source export above. Use the same native extension for both compiler invocations.

```sh
python -m scripts.build_slot run --slot S --who native-service-solve \
  --purpose 'Solve the certified reserve objective for replay' --minutes 8 -- \
  python "$study/transfer_service.py" "$scratch/model.pb" --budget 2 --solve-budget 2 \
  --replay-dir "$scratch/replay"
python -m scripts.build_slot run --slot any-build --who native-service-replay \
  --purpose 'Lower the certified reserve assignment through the compiler' --minutes 4 -- \
  python "$study/export_service_variant.py" --replay-dir "$scratch/replay"
```

The replay command stages its outputs privately, checks exact SSA dataflow, and runs the reference and memory-contract validators. It publishes both validated files together under `compiled/` via a single directory symlink. Keep its relative target alongside it when moving the replay directory. The native backend compares the regenerated source model byte for byte and checks the complete assignment with every variable fixed before allocating and lowering. Its replay status records feasibility. The strengthened solve's bound is recorded in the checker output.

The full-size strengthened solve returned 884 with a lower bound of 882 in 2.052885 deterministic units. The native compiler verified all 71,133 values and lowered the 884-cycle kernel with 1,224 peak live scratch words. Exact dataflow passed for the declared benchmark headers and zero initial indices on both memory layouts. The reference and all four sampled frame checks passed. The replay also passed through the normal generator CLI on the 2,753-variable three-round control, with a 55-cycle schedule and a 52-cycle strengthened bound in 1.000129 deterministic units.

The compiler rejected the small control's replay when the FLOW pair option changed the generated model and when the complete assignment contained an infeasible makespan.

The same handoff works with other supported native builds that perform a single whole-kernel solve. Export the source with `CPSAT_EXPORT_MODEL` on the normal compiler invocation, run the transfer checker with `--replay-dir`, then repeat the compiler invocation using `CPSAT_REPLAY_DIR` and with the export environment variables unset. Use the same model-building options for both compiler calls. If the checker cannot establish the source premises, the ordinary compiler command remains available.

## Scalar issue ceiling on the reserve variant

Pass `--scalar-row` to append an all-horizon inequality for the original scalar ALU cumulative. The checker counts every scalar issue, including all three optional ALU presence literals. It uses the same source-derived threshold projection for the first four ticks, which on the reserve variant gives an optimal upper bound of 42 scalar issues. Every original ALU interval is proved to issue before the last tick using the makespan-relative deadlines, so the last three ticks can issue at most 24 ALU operations. The checker uses the reverse projection when the last-tick premise fails.

The reserve variant has 3,239 mandatory ALU issues, eight scalar lanes per selected shift, and one issue for each of the three optional ALU literals. The original shift-count equality compresses the shift terms only when every selector appears in the affine expression with the same coefficient. Writing `A` for the count of those optional issues gives

```text
3,239 + 8 S + A ≤ 42 + 12 (M − 7) + 24
12 M − 8 S − A ≥ 3,257
```

At 882 cycles the row implies at most 915 shifts for all values of `A`. It retains the original variables, constraints, hint, and objective and follows from the emitted resource and precedence constraints at every source makespan.

With makespan fixed at 882 and all choices free, the measured shift domain tightened from [904, 918] to [904, 915]. Both one-worker OR-Tools 9.15.6755 root probes returned UNKNOWN at 0.175848 deterministic units with 0.1 requested per arm. Adding the same constraint `S ≥ 916` to both models left the two-row model UNKNOWN at 0.174816 deterministic units. The three-row model proved infeasibility in 0.00000013 deterministic units. The 884-cycle hint remains feasible.

Reproduce the paired root probe from the exported reserve variant in the solver slot. The checker derives each candidate from the same compiler export.

```sh
python "$study/transfer_service.py" "$scratch/model.pb" --budget 2 --export "$scratch/two-rows.pb"
python "$study/transfer_service.py" "$scratch/model.pb" --budget 2 --scalar-row --check-hint \
  --export "$scratch/three-rows.pb"
python -m cpsat_lab "$scratch/two-rows.pb" "$scratch/three-rows.pb" \
  --stage root --dtime 0.1 --fix makespan=882 --project total_shifted_ops
```
