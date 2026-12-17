# Two-hop precedences in a reduced native scheduler model

The cold reduced-ladder compiler instance at height 4, batch 32, and five rounds supplies a scheduling model with 478 SSA operations, 3,338 variables, and 14,859 constraints. The compiler generated the [model](native-model.pb.gz) and [134-cycle kernel](native-kernel.json.gz) from the graded, values-only, mirrored-index, bits-flow configuration at repository commit `252750d5823fd1da5f068be15a38f2f7305604fa`. Its own dataflow replay proved the final stored words match the SSA program, and its reference check passed. The 134 cycles belong to that emitted physical kernel. They are distinct from the model assignments below.

The native model fixes this emission but retains its ordinary scheduling and instruction-encoding choices, including VALU shifts and constant/select choices. Its objective is **minimize makespan**. This experiment adds the same inclusive makespan upper bound of 133 to both arms. The cutoff asks whether the exported native model admits an improvement over the validated kernel.

A later formulation study closes this export at **79 cycles**. The native backend emitted a checked 79-bundle tape, matching the lower bound in the original-model arm below. [Optional ALU windows and physical replay](../native-proof-strength/optional-windows.md)

## The existing compiler floor

The ordinary generator command below with `--debug-ablation disable-makespan-bounds` reproduces the archived protobuf byte for byte. Changing the ablation to `disable-pooled-issue` adds the single unconditional row `makespan_ge_static_headtail` with `makespan >= 79`. The LOAD cohort contains 32 mandatory issues released at cycle 51 or later. Each issue has at least 12 subsequent cycles before the end, so capacity two gives the bound `51 + ceil(32 / 2) + 12 = 79`.

The native export regression pairs this case with a height-4, batch-16, one-round control. The control adds only its existing 17-cycle temporal floor. Both comparisons check that deleting the one floor row recovers the corresponding model with the floor disabled, including the objective and hint. [Export regression](../../../tests/test_cpsat_tuning.py)

## Implication and root observation

The candidate adds a row for every distinct two-step path of unconditional `prec_raw` unit lower bounds. The inequalities `c_mid >= c_first + 1` and `c_last >= c_mid + 1` imply `c_last >= c_first + 2`. For example, the existing `c0 → c3 → c7` rows imply `c7 >= c0 + 2`. The script checks the exact row type, coefficients, domain, and absence of enforcement before using an edge. It found 663 such direct edges and added 756 deduplicated two-hop rows. Every added row is implied by the original model, so the full feasible assignment set and objective are unchanged.

CP-SAT Lab removed the objective and hint for its feasibility-preserving root probe, applied `makespan <= 133` to each arm, and projected all 478 named issue clocks and makespan. With OR-Tools 9.15.6755, one worker, seed 0, and a four-unit deterministic budget per arm, both root probes returned `UNKNOWN` with reported consumption below their budget. The reported domains were identical for every projected variable. The observed equality applies to the reported marginal domains under this probe. Correlations and other partial assignments remain open. [Summary](profile.json) · [full reported domains](domains.json.gz)

| Root probe | Reported issue-clock domains | Makespan domain | Consumed dtime |
| --- | --- | --- | ---: |
| Original | 37,876 total values across 478 clocks | 67–133 | 0.001892 |
| Plus two-hop rows | Same 37,876 values | 67–133 | 0.001989 |

## Matched target search

The paired optimization runs retained the native makespan objective and original hint and each added `makespan <= 133`. They used Python OR-Tools 9.15.6755, one worker, seed 0, interleaved randomized search, linearization/probing level 2, and four configured deterministic units. Both returned a feasible model assignment below 133, so the target decision is feasible in both models. The lower bound remained open. [Raw receipt](decision.json)

| Model | Status | Solver-reported feasible makespan | Lower bound | Branches | Consumed dtime |
| --- | --- | ---: | ---: | ---: | ---: |
| Original | FEASIBLE | 110 | 79 | 19,295 | 4.000094 |
| Plus two-hop rows | FEASIBLE | 97 | 79 | 1,202 | 4.000059 |

The times to the first feasible 133 assignment were 1.214252 and 1.206422 deterministic units respectively. The candidate reached its 97 assignment at 3.016431 units. The original reached 110 at 2.891472 units. The observed search difference applies to one seed and one finite budget. The baseline value of 110 comes from the solver-model assignment. The 97 assignment was independently replayed through the native backend as described below.

## Native replay of the 97 assignment

The candidate's 97-makespan assignment was replayed through the original native model, without the added two-hop rows or target row. The backend checked that its regenerated model bytes exactly matched the archived original, fixed all 3,338 variables to the candidate assignment, and accepted them. It then allocated scratch and lowered the result to a 97-bundle, no-pause [kernel](native-97.kernel.json.gz). The generator reported exact dataflow replay of final stored words against SSA for all inputs, a reference output pass, and frame-preserving checks on both header layouts with seeds 123 and 9241. These checks validate the 97-cycle tape for the reduced shape. [Backend replay log](native-97.replay.log.gz) · [complete assignment](native-97.solution.json.gz)

The uncompressed 97-cycle kernel SHA-256 is `bfaaaa7dc4ec6500406afd3ad40c7bee2c3ac2a4a5ef21c7f2b7512758e99019`. The complete assignment SHA-256 is `ffd7106343268039102a474ababfff100552844bf6ce245758e9722c666985df`. The backend's replay-specific bound was zero and is not an optimization bound.

## Reproduce

The uncompressed model SHA-256 is `31bcaec9d6c5e9a5aa1aa1503ed7e790d4160528a0addb99c9af8d5781bb1608`. The generated candidate's uncompressed SHA-256 is `0eb42c43147fb5fb1dcbac94d7eb4ce78fb685616c2e253fa6bca6a968a9f29a`. The kernel's uncompressed SHA-256 is `0459f8b846f24621e351beac65fa4d18c3a053995b7f7bff90a2b9b55ecfb1a9`. The archived files are sufficient to repeat the analysis without rebuilding the native extension. From the repository root, using Python with OR-Tools 9.15.6755 and the packaged `cpsat_lab` on `PYTHONPATH`, run the following under solver slot S. Each command creates its own new output directory inside an existing parent. `mktemp` creates a fresh parent on each invocation.

```sh
set -e
lab_run=$(mktemp -d "${TMPDIR:-/tmp}/lab-reduced.XXXXXX")
PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-reduced/experiment.py \
  docs/research/cpsat-lab-reduced/native-model.pb.gz "$lab_run/profile"
PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-reduced/decision.py \
  docs/research/cpsat-lab-reduced/native-model.pb.gz "$lab_run/profile/candidate.pb" "$lab_run/search"
printf 'Outputs: %s\n' "$lab_run"
```

For model provenance, the generator command used `--forest-height 4 --n-nodes 31 --batch-size 32 --rounds 5 --execution-contract graded --values-only --merge-hash-stages --index-form mirrored --cached-select bits-flow --select-bit-source path --cpsat-deterministic-time 1 --cpsat-time-limit 300 --cpsat-workers 1 --cpsat-greedy-alap-slack none --cpsat-symmetry-rows none --cpsat-objective makespan`, with `CPSAT_EXPORT_MODEL` set to the model output path. The native backend reported OR-Tools `9.15.9999`. The Python analyses used `9.15.6755`. A regenerated binary can differ. The archived protobuf identifies the exact instance tested. A wall-clock backstop leaves the corresponding run incomplete at its consumed deterministic time.

The current default export (SHA-256 `72d0021bf3a528dd083b70916c25d3eaae3a7fd2c9a52d4e4af5f29dcaf82a32`) accepts the archived assignment and produces the byte-identical 97-cycle kernel. To replay it, use that regenerated export as `model.pb` in place of the decompressed archive below.

To replay the archived assignment through the original native backend, build the extension from the pinned compiler revision, expand the original model and assignment into a fresh directory as `model.pb` and `solution.json`, and rerun the generator with the exact flags above, replacing `CPSAT_EXPORT_MODEL` with `CPSAT_REPLAY_DIR` pointing at that directory. The backend requires a byte-identical regenerated model before it checks the assignment and runs lowering. For example:

```sh
set -e
lab_replay=$(mktemp -d "${TMPDIR:-/tmp}/lab-reduced-native-replay.XXXXXX")
gzip -dc docs/research/cpsat-lab-reduced/native-model.pb.gz > "$lab_replay/model.pb"
gzip -dc docs/research/cpsat-lab-reduced/native-97.solution.json.gz > "$lab_replay/solution.json"
CPSAT_REPLAY_DIR="$lab_replay" python generate_ssa_kernel.py \
  --forest-height 4 --n-nodes 31 --batch-size 32 --rounds 5 \
  --execution-contract graded --values-only --merge-hash-stages --index-form mirrored \
  --cached-select bits-flow --select-bit-source path --cpsat-deterministic-time 1 \
  --cpsat-time-limit 300 --cpsat-workers 1 --cpsat-greedy-alap-slack none \
  --cpsat-symmetry-rows none --cpsat-objective makespan \
  --output-json "$lab_replay/schedule.json" \
  --save-kernel "$lab_replay/kernel.json"
```
