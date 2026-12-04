# Conditional ALU window count on a compiler model

The checked export is a native compiler schedule model for height 4, three rounds, batch 16, and sorted scalar lanes. The compiler proved the makespan optimum **53** in **0.163808 deterministic units**. Machine-to-SSA replay of its emitted kernel proved the resulting stored values for all inputs. The archived protobuf has 1,488 variables and 5,805 rows before the experiment.

## Resource implication

Both compared models impose `makespan <= 53`. In the relaxed system of unconditional difference constraints and original domains, each of the eight scalar lane clocks of each listed selector is in **[42, 43]**.

| Selector | Compiler operation ID | Opcode |
| --- | ---: | --- |
| `shift_167` | 180 | XOR |
| `shift_168` | 181 | Right shift |
| `shift_170` | 183 | XOR |
| `shift_171` | 184 | Right shift |

Each true selector activates eight unit-demand ALU intervals in that two-tick window. Total capacity is 12 per tick, so the sum of these four selectors is at most three. The experiment introduces an identical named sum `window_shifts` in each model and states the implied upper bound explicitly in the candidate. The [experiment](experiment.py) independently derives the time bounds from the original protobuf and checks every counted interval's size, demand, and guard. This derivation uses constraints shared by both formulations and leaves all legal schedules under the common horizon intact.

## Conditional probe and proof effort

Set `shift_167 = shift_168 = 1` and leave the other two free. CP-SAT Lab reports **[2, 4] → [2, 3]** for the shared count in both the presolve and root queries. Individual selector domains agree. This shows a missing reported aggregate deduction under the partial assignment. Adding a third fixed selector already lets baseline presolve infer the fourth selector is false.

The following matched decision solves use OR-Tools 9.15.6755, one worker, seed 0 and a one-unit deterministic budget. A feasible pure decision is reported as `OPTIMAL` by the solver.

| Decision | Result in both arms | Baseline deterministic effort | Candidate deterministic effort | Branches, baseline / candidate |
| --- | --- | ---: | ---: | ---: |
| Two shifts fixed, force count 4 at H≤53 | Infeasible | 0.00000016 | 0 | 0 / 0 |
| Two shifts fixed, H≤53 | Feasible | 0.002872927 | 0.002880052 | 863 / 863 |
| Unconditional improvement, H≤52 | Infeasible | 0.00000024 | 0.00000024 | 0 / 0 |

The CP-SAT Lab value probe also produced witnesses with count two in both models and confirmed no witness for count four. Its matched optimizer proved optimum 53 from both models within the common horizon, with 2,413 branches and six conflicts in each. Deterministic time was 0.279986377 for baseline and 0.279988364 for candidate. [Complete paired receipt](receipt.json)

The row improves an observable marginal without helping the whole improvement decision on this fixture. Both formulations reject the specifically excluded count in presolve, and the permitted conditional branch takes the same number of branches. The observed gain therefore does not support adding this row by default to the compiler.

## Reproduce

From the repository root with its Python dependencies installed, use the exact archived [native model](sorted-3r-b16.pb.gz).

```sh
PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-lane-channel/experiment.py
```

The default command uses the merged profiling API. To repeat the optional value and optimizer tests against the API revision used for the receipt, extract that standalone package into a fresh directory and enable the extra comparisons.

```sh
mkdir -p /tmp/lane-lab-api
git archive 84272c5e packages/cpsat_lab | tar -xf - -C /tmp/lane-lab-api
PYTHONPATH=/tmp/lane-lab-api/packages/cpsat_lab:. \
  python docs/research/cpsat-lab-lane-channel/experiment.py --value-api
```

The compiler export used the following settings with the generator at revision `a53659dc1032` and the locally built factored-address native extension, with factored offers disabled. The probe needs the binary model, while the kernel and schedule exports serve to verify the optimizer's 53-cycle witness.

```sh
CPSAT_EXPORT_MODEL=model.pb python generate_ssa_kernel.py \
  --forest-height 4 --rounds 3 --batch-size 16 \
  --cpsat-lane-model sorted --cpsat-workers 1 --cpsat-deterministic-time 1 \
  --cpsat-time-limit 45 --cpsat-objective makespan --cpsat-random-seed 0 \
  --no-validate --output-json schedule.json --save-kernel kernel.json
python -m verification.kernel_dataflow --kernel kernel.json --scheduler schedule.json
```
