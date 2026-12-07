# Exposing mode-dependent precedence on a native compiler model

The archived model is the native compiler's height-4, three-round, batch-32 scheduling problem with sorted scalar lanes. It preserves the compiler's optional VALU-to-ALU shifts, constant/select choices, scratch cumulative, original clock domains, objective and hint. Its original compiler run produced a 63-cycle tape and reported bound 53 after one deterministic unit. An unrestricted solve of the exact archived export subsequently proved **54 cycles optimal** in 2.711078 deterministic units. This is the optimum for this fixed compiler emission and model, not a lower bound on other programs or emissions. [Original optimization receipt](optimization-receipt.json)

The 54 assignment was replayed through the native compiler after the backend confirmed its regenerated model was byte-identical and fixed all 2,753 original variables. It lowered to a [54-scheduled-cycle tape](native-54.kernel.json.gz) with two pause bundles. Exact machine-to-SSA dataflow replay proved its final stored words match the SSA program for all inputs. Reference validation passed; the frame check passed on four samples (two layouts and two seeds), so that frame result is sampled. [Assignment](native-54.solution.json.gz) · [schedule](native-54.schedule.json.gz) · [native replay](native-54.replay.log.gz) · [dataflow](dataflow.log) · [validation](validate.log)

## Implied mode precedences

The model has 40 unguarded and four guarded rows of the form `destination - source - mode >= 1`, where `mode` is Boolean. Each row implies `destination - source >= 1` under the original guards and `destination - source >= 2` under those guards plus `mode = 1`. The experiment appends these 88 implications. They do not remove any original assignment or change any objective value, and the 54 assignment satisfies every added row. A small exhaustive test also checks guarded examples.

With makespan capped at 53 *only for the separate temporal-domain diagnostic*, the existing two-clock closure extracts 4,678 edges from the original and 4,702 from the enriched model, and the latter tightens **1,336 signed domain endpoints**. The makespan hull remains 52–53 in both. A separate exploratory run of #528's complementary-guard-aware closure, which also processes conditional rows, tightened 1,352 endpoints; that is a different algorithm and is not the count in the matched receipt. Neither closure alone proves the 53-cycle cutoff infeasible.

## Matched unrestricted optimization

CP-SAT Lab used the original objective and hint in both arms, one worker, OR-Tools 9.15.6755 and a four-unit deterministic budget. Seeds 1, 2 and 3 were specified after the initial seed-0 run. Every arm proved the same 54 optimum within its budget. These are observed deterministic times, not wall-clock speedups. [Seed 0 receipt](matched-receipt.json) · [Seeds 1–3 receipt](seed-robustness-receipt.json)

| Seed | Baseline dtime / branches / conflicts | Candidate dtime / branches / conflicts |
| ---: | ---: | ---: |
| 0 | 1.578333 / 46,363 / 928 | 1.191160 / 40,119 / 799 |
| 1 | 1.198168 / 30,985 / 484 | 2.966177 / 69,441 / 1,918 |
| 2 | 0.610877 / 18,299 / 195 | 0.611029 / 18,299 / 195 |
| 3 | 0.601261 / 20,571 / 403 | 0.601413 / 20,571 / 403 |

The seed-0 candidate used 24.5% less deterministic work, but the candidate took about 2.48 times as much work at seed 1; seeds 2 and 3 had identical branch and conflict counts with a small difference in deterministic time. The observed benefit is not robust across these four seeds. In a separate endpoint-capacity survey at horizon 53, the weighted arithmetic relaxation had 1,946 compulsory lanes and a total allowance of 3,092 across all 53 ticks; that check did not explain the remaining gap.

## Isolating the optimality proof

With a shared makespan cutoff of 53 and no hint, both formulations proved infeasibility at all four seeds. The original used 0.002213 deterministic units per seed and the extra rows used 0.002216. Separate presolve-only runs reported infeasibility during probing. This explains how cheaply CP-SAT can exclude 53 when asked directly. The unrestricted optimization includes the work of finding 54 and has a different search path. [Cutoff comparison and presolve evidence](../cpsat-lab-three-round-cutoff/README.md)

An alternative implementation intersected the original clock domains with deductions from the precedence graph. The additional lags tightened 1,336 clock domains compared with ordinary closure. Both alternatives again proved infeasibility in presolve. Ordinary closure consumed 0.002174 deterministic units and tighter closure consumed 0.003874, the same at every tested seed. [Domain-closure comparison](../cpsat-lab-three-round-domain/README.md)

## Reproduction

Pass `--seed 1`, `--seed 2`, or `--seed 3` to reproduce the additional pairs. The input model's uncompressed SHA-256 is `fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34`. The solver assignment hashes to `357e188f9b62bc7a5b371e9e067f30bcdf709d24ea4c1bd05b9866dbbc800365` uncompressed. The lowered kernel hashes to `644fc27758cf50833a90d9e440b7a9374900cda51b79a09fcb7fd2df1df24f19` uncompressed. From the repository root, with OR-Tools 9.15.6755, run under solver slot S:

```sh
python scripts/build_slot.py run --slot S --who three-round-matched \
  --purpose 'matched ternary implied prec native optimization' --minutes 4 -- \
  env PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-three-round/experiment.py --seed 0
```

For native replay, build the CP-SAT-enabled native extension from compiler revision `c1d1b3e1a6c605bf4d1b58fcea961255e59dda39`, unpack the source model and assignment into a fresh directory as `model.pb` and `solution.json`, and run the following from that checkout. The backend refuses a regenerated proto that differs byte-for-byte, so a changed native solver or compiler cannot silently replay against a different model.

```sh
study="$PWD/docs/research/cpsat-lab-three-round"  # this study checkout
replay=$(mktemp -d)
gzip -dc "$study/native-model.pb.gz" > "$replay/model.pb"
gzip -dc "$study/native-54.solution.json.gz" > "$replay/solution.json"
# Switch to the pinned compiler checkout with its native extension built.
cd "$pinned_compiler_checkout"
CPSAT_REPLAY_DIR="$replay" python generate_ssa_kernel.py \
  --rounds 3 --batch-size 32 --forest-height 4 --no-validate \
  --output-json "$replay/sched.json" --save-kernel "$replay/kernel.json" \
  --cpsat-lane-model sorted --cpsat-workers 1 --cpsat-deterministic-time 1 \
  --cpsat-time-limit 45 --cpsat-objective makespan --cpsat-random-seed 0
python -m verification.kernel_dataflow --kernel "$replay/kernel.json" --scheduler "$replay/sched.json"
python generate_ssa_kernel.py --validate-only "$replay/kernel.json"
```
