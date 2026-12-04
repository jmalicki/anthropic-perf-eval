# Does the 53-cycle infeasibility proof explain the seed reversal?

The [matched unrestricted optimization study](../cpsat-lab-three-round/README.md) used the native three-round, batch-32 model whose proved optimum is 54. Adding 88 implied mode-precedence rows reduced deterministic effort at seed 0 and increased it at seed 1. To separate finding 54 from proving shorter schedules infeasible, this follow-up clears the hint and adds the same `makespan <= 53` row to both models. It keeps the native minimization objective and every original variable, encoding choice, domain and constraint. The candidate then adds the same 88 implied rows as the original comparison.

With OR-Tools 9.15.6755, one worker, seeds 0 through 3 and four deterministic units per arm, both formulations returned **INFEASIBLE** at every seed with zero branches and zero conflicts. Each original run consumed 0.002213201 deterministic units; each candidate run consumed 0.002215713. [Full paired receipt](receipt.json)

A separate seed-0 check with `stop_after_presolve=true` returned INFEASIBLE for both arms at the same respective deterministic times. Both solver logs report `INFEASIBLE: 'during probing'`, 470 probed items, and that presolve closed the problem; neither identifies an offending source row. The explicit 53-cycle cutoff is therefore refuted in presolve with nearly identical deterministic effort. This cutoff experiment does not explain the reversal in unrestricted optimization, and it does not isolate which aspects of the unrestricted search caused it. It does show that the reversal is not reproduced when the 53-cycle cap is present from the start and the hint is removed. The fixed cap and hint removal change propagation and search relative to unrestricted optimization; a direct equivalence between the two search processes is not assumed.

The source model's uncompressed SHA-256 is `fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34`. From the repository root, reproduce any seed under solver slot S:

```sh
python scripts/build_slot.py run --slot S --who three-round-h53 \
  --purpose 'matched H53 infeasibility proof' --minutes 2 -- \
  env PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-three-round-cutoff/experiment.py --seed 0
```

Repeat with `--seed 1`, `--seed 2`, and `--seed 3`. The structural regression checks that the capped models retain the original variables and objective, differ only by the implied rows, and clear both hints.

To independently check where the proof ends, add `--log-dir` with a new path to save both full solver logs:

```sh
python scripts/build_slot.py run --slot S --who h53-presolve \
  --purpose 'confirm cutoff infeasibility during presolve' --minutes 2 -- \
  env PYTHONPATH=packages/cpsat_lab:. python docs/research/cpsat-lab-three-round-cutoff/presolve.py
```
