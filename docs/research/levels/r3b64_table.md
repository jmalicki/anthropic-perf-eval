# Scheduling levels on r3b64

The benchmark emission uses three rounds, batch 64, forest height 10, the graded values-only contract, and the
path-bit recipe in [the exporter](../../../scripts/research/cpsat_bench_export.sh). In the
[decomposition](../../DOMINANCE_PRUNING.md#1-levels-by-how-often-their-cost-is-paid), class proofs
justify individual changes (level 1), the [constant generator experiment](r3b64_step5_table.md)
covers pattern alternatives (level 2), the benchmark table measures instance preprocessing
(level 3) and final model changes (level 5), and the separate Stage 1 arms and replay cover
levels 4 and 6.

## Measurements

OR-Tools 9.15.6755, the hint in each export, interleaved search with four workers, seed 0 and a target
of 30 deterministic units. The solver checks its budget at batch boundaries. Constraint counts
exclude the intervals shown separately. Choice columns count named literals, including literals
for alternatives disabled by other rows. Runs interrupted before their deterministic budget
are reported as incomplete at consumed deterministic time.

Within the 431-op benchmark emission, the comparable sequence is 1 → 2 → 3 → 6 → 7. It ends with
a 54-cycle incumbent and a certified floor of 53. With one seed, energetic tightening reduced
integer domain width by 213, kept the bound at 47 and reached a 55-cycle incumbent. The open
control and sorted/pinned variant each reached 54. Bucketed rows raised the solver bound from 47
to 49 on the sorted/pinned model. Giving the solver floor 53 retained the 54-cycle incumbent
within this budget. The second run took longer to reach 54 (27.013 versus 11.234 deterministic
units), a single-seed observation. The [historical seed study](r3b64_seeds_table.md) used checked
symmetry in its bucketed rows.

Steps 0 and 4 retain the old capacity-row and checked-symmetry diagnostics, run with the
OR-Tools default seed. Their reported solver
bounds refer to those models. #342 documents the old symmetry detector's external-reader bug.
The comparable sequence leaves checked symmetry off. #345's select-dependency fix has no
applicable selects in the 431-op benchmark emission. Its eight SelectChoices each use a two-op FMA
path.

All benchmark schedules are for one fixed emission. D describes the listed model restriction
under its cited assumptions. The main compiler's existing caps on ALU constant alternatives
restrict this emission's choice space. The LP's exact check proves infeasibility at horizon 52
for the relaxed model. The floor relies on the mapping from full schedules to that relaxation
described in [the bound-stage notes](../cpsat-bound-stage.md). The Z3 lane compare-exchange
check and the resource-bound and bucket-row instance checks all returned UNSAT in their
stated scopes (`LANE-sorted-pinned-dag`, `RB1-bounds-sound`, `MR2-rows-sound-bucket-1`).

| Level | Step | vars | domain width | cons | intervals | choice literals | status | best | bound | dtime used | to best (dtime) | to OPTIMAL (dtime) | restrictions |
|---|---|---:|---:|---:|---:|---|---|---:|---:|---:|---:|---:|---|
| 5 | 0. open, pre-fix rows (export 7259e57b; old capacity_valu / capacity_load) | 3307 | 1228814 | 13235 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 55 | 47 | 30.097 | 3.781 |  | capacity_valu / capacity_load overcount (bug)<br>energetic ASAP/ALAP (D) |
| 5 | 1. open, rows fixed (#297, #317), no ASAP/ALAP tightening | 3307 | 1229027 | 13235 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 47 | 30.649 | 24.892 |  |  |
| 3 | 2. + resource-aware ASAP/ALAP (energetic) | 3307 | 1228814 | 13235 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 55 | 47 | 31.292 | 24.943 |  | energetic ASAP/ALAP (D) |
| 5 | 3. + sorted/pinned lanes | 3307 | 1228814 | 15275 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 47 | 30.815 | 24.458 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D) |
| 5 | 4. Historical diagnostic: checked group symmetry before #342 | 3307 | 1228814 | 15279 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 55 | 47 | 32.09 | 11.441 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D)<br>checked symmetry anchors (bug) |
| 3 | 6. Step 3 + bucketed makespan rows (checked symmetry off) | 3317 | 1233754 | 16224 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 49 | 30.931 | 11.234 |  | energetic ASAP/ALAP (D)<br>sorted-pinned lanes (D)<br>makespan rows (D) |
| 3 | 7. Step 6 + certified LP floor (#319) | 3317 | 1233747 | 16224 | 2506 | const_choice 18, const_choice_enc 14, cse_sub_active 8, select_choice 8, shift 200 | FEASIBLE | 54 | 53 | 31.048 | 27.013 |  | step 6 restrictions (D)<br>makespan >= 53 (D) |
| 5 | 7w. model fix: delta select's true-arm edge only on the vselect form (#345) | | | | | | N/A (0 of 8 selects on the benchmark emission have a precomputed delta) | | | | | |  |
| 4 | 8a. Stage 1 control: packet-free 902 base reduced to r3b64, open model + certified LP floor 50 | 3231 | 1108774 | 12803 | 2424 | const_choice 20, const_choice_enc 3, cse_sub_active 8, select_choice 32, shift 195 | FEASIBLE | 53 | 50 | 31.099 | 21.8 |  | capacity_valu / capacity_load off (-)<br>no checked symmetry, free lanes, no makespan rows (-) |
| 4 | 8b. Stage 1 pick (FOLD+HR) on the packet-free 902 base, open model + certified LP floor 48 | 3216 | 1096213 | 12767 | 2411 | const_choice 19, cse_sub_active 8, select_choice 32, shift 195 | FEASIBLE | 51 | 48 | 30.865 | 25.976 |  | capacity_valu / capacity_load off (-)<br>no checked symmetry, free lanes, no makespan rows (-)<br>FOLD+HR fixed by Stage 1 (H) |

The Stage 1 arms (8a/8b) use the packet-free reduction of the 902 plan from #320, with FOLD+HR
selected in 8b. Their 401- and 396-op graphs differ from the 431-op benchmark graph and from each
other. The arms use a common scheduling configuration and separate graph-matched floors (50 and
48). The measured incumbents were 53 and 51 cycles respectively. Each arm has 24 selects with
precomputed deltas and uses the historical pre-#345 dependency model.
Their bounds and incumbents describe those exact restricted models. Stage 1 fixes compiler
transform choices before CP-SAT. The table leaves each model's true optimum open.

## Reproducing the benchmark

Build the scheduler extension from this checkout. Use the build and solver slots for the
respective commands.

```bash
./scripts/build_scheduler_rs.sh --release
export LEVELS_EXPORT_DIR="$PWD/levels-exports"
INSTANCES=r3b64:3:64 SMALL_ONLY=1 VARIANTS="open-notight open open-lanes open-lanes-rows" \
  scripts/research/cpsat_bench_export.sh "$LEVELS_EXPORT_DIR"
uv run python -m scripts.research.check_select_latency \
  "$LEVELS_EXPORT_DIR/r3b64/greedy.json=$LEVELS_EXPORT_DIR/r3b64/open-lanes-rows.pb"
uv run python -m scripts.research.time_indexed_bound "$LEVELS_EXPORT_DIR/r3b64/greedy.json" \
  --legacy-fma-field --fma-latency --start 52 --stop 53 --certify --json "$LEVELS_EXPORT_DIR/floor.json"
uv run python -m scripts.research.levels_table docs/research/levels/r3b64.json \
  --only 1,2,3,6,7 --dtime 30 --workers 4 --out "$LEVELS_EXPORT_DIR/results.json"
```

The corrected #335 relaxation at `7ca5a466` charges the two-cycle FMA form's VALU use at
issue + 1.
The select-latency checker matched all eight latency-2 result tags to the exported model
before using `--legacy-fma-field`. The corrected relaxation graph digest is
`d989c5592cfabfb32d5ac0a4e58fea4140ee3e4189eab0b3009b51433194765c`.
At horizon 52 the checked integer Farkas margin is 1,531,227 at scale 1,000,000. Steps 6 and 7
use the same export, SHA-256
`1e56921cdb9746c53244541d94ca9efa9d21c66191b3ac1f09f6f826febea0da`.
The solver checks the pinned model SHA-256, graph digest, bound, and exact certificate result
before injecting a floor. Its output records each model's input hash and search trajectory. Steps 1 through 3
were byte-identical to their historical exports. Step 3's data is the seed-0 run in the saved
five-seed experiment.

The Stage 1 tools are on #320 at `bedf7484`, for the packet-free 902 reduction and the
`FOLD+HR` pick. From a worktree at that revision, build the inputs with
`scripts/research/stage1_small_run.sh "$STAGE1_ROOT" r3-b64`. The wrapper runs
`plan`, `calibrate`, `solve`, `cpsat --arm pick`, and `cpsat --arm base`
with `--shape r3-b64 --out "$STAGE1_ROOT/r3-b64"`.
From the comparison checkout, validate and measure those exports.

```bash
export LEVELS_STAGE1_DIR="$STAGE1_ROOT/r3-b64"
for arm in base pick; do
  uv run python -m scripts.research.check_select_latency \
    "$LEVELS_STAGE1_DIR/$arm.greedy.ssa.json=$LEVELS_STAGE1_DIR/$arm.cpsat.pb"
  uv run python -m scripts.research.time_indexed_bound "$LEVELS_STAGE1_DIR/$arm.greedy.ssa.json" \
    --legacy-fma-field --fma-latency --certify --json "$LEVELS_STAGE1_DIR/$arm.floor.json"
done
uv run python -m scripts.research.levels_table docs/research/levels/r3b64.json \
  --only 8a,8b --dtime 30 --workers 4
```

The same latency audit matched the eight two-cycle selects in both Stage 1 exports. Their
corrected relaxation graph digests are
`f49e330a1c19c9e2093afda3ea64e4232c44e5212e711cfd3b043fe26ed5d7ce` and
`cff3a8500b1cd729c04ceb1f77b6989e85441734fb5590025b1224ac7c6cb29b`.
The exact checks at horizons 49 and 47 gave margins 171,552 and 30,049 at scale 1,000,000.
The exported model SHA-256 hashes are
`733ac06151565401bd8c5a445598f25f66fa3952076169902349791f7d7a80ab` (base) and
`ea79e3d2dadf924baa8017940aeaba5dc0e5b5730a8148b96bf806c88148ca00` (pick).

## Level 6 replay

The saved seed-0 assignment from step 7 reproduced 54 scheduled cycles, 872 concrete operations
and a 362-word peak after address assignment and lowering. Symbolic replay proved that the
final stored words match the SSA program for all inputs. The reference and frame-preserving
memory checks passed on two layouts and two seeds. This is a 54-cycle witness for the benchmark
emission. The lower bound remains 53.

Capture the full assignment using the same export and search settings, then invoke the native
generator with the same recipe and normal validation enabled.

```bash
uv run python -m scripts.research.levels_table docs/research/levels/r3b64.json \
  --only 7 --dtime 30 --workers 4 --replay-dir "$LEVELS_EXPORT_DIR/replay"
CPSAT_REPLAY_DIR="$LEVELS_EXPORT_DIR/replay/7" uv run generate_ssa_kernel.py \
  --rounds 3 --batch-size 64 --values-only --execution-contract graded --merge-hash-stages \
  --index-form mirrored --cached-select bits --select-bit-source path --greedy-barriers none \
  --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95 \
  --greedy-justify 10 --cpsat-greedy-bounds policy-only --cpsat-split-shift-hint \
  --cpsat-objective makespan --cpsat-greedy-alap-slack none --cpsat-symmetry-rows none \
  --cpsat-lane-model sorted-pinned --cpsat-makespan-rows bucketed --cpsat-workers 1 \
  --cpsat-deterministic-time 10 --cpsat-time-limit 120 \
  --output-json "$LEVELS_EXPORT_DIR/replayed.ssa.json" \
  --save-kernel "$LEVELS_EXPORT_DIR/replayed.kernel.json"
```

The replay checks the original model bytes and fixes all 3,317 variables to the saved assignment
before CP-SAT checks it. Step 7's LP floor was added to the offline solve. The replay uses its
original export, which has the same variables and a wider makespan domain, and verifies the
same 54-cycle assignment. The assignment JSON has SHA-256
`c4897b259c2ad78a361bab106b2789092aa5a4d62c8d11c94b2449f42a1a9ad2`.
