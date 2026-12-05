# Reduced compiler launch-vector price

The checked h10/b32/r3 compiler export independently supports an all-horizon launch-price row:

```text
6 M + S − K − shift_5 − shift_6 − shift_7 ≥ 182
```

Here `M` is its original makespan, `S` is its total scalarized-vector count, and `K` counts its 23 positive optional VALU issue guards. The three shifts are selected from this export by earliest source-derived VALU release, not by full-native IDs. The source's makespan domain remains 23–211. This is a separate reduced-instance counterpart to the full native launch-price study ([#627](https://github.com/jmalicki/anthropic-perf-eval/pull/627)); it imports none of that model's counts or right-hand sides. [Compiler export and scope](../reduced-choice-clock/README.md)

## Source proof

The source has 64 mandatory and 102 negatively shift-guarded VALU issues, so its original shift equality gives `166 − S` compulsory VALU issues. Its remaining 23 positive guards each activate one additional VALU issue, giving `166 − S + K` issues in total. The checker validates the exact original shift equality and distinct issue presences. All vector starts are nonnegative. Source-derived bounds show every positive optional VALU starts at tick 4 or later.

The four-tick projection retains original encoding Boolean rows, source-implied threshold and guarded precedence implications, and all five issue capacities. Its eight separate optimization solves vary only the three selected shift bits and leave the other modes free. Their exact **projection** maxima are `14 − shift_5 − shift_6 − shift_7`; those maxima need not be attainable in a full native schedule. Each solve reached OPTIMAL at 0.00449–0.00844 deterministic units, with a 0.5-unit budget. The checker replays every projected assignment and records all eight model hashes. Construction pins the zero-mask maximum to the archived value 14 for this source, checks the other seven additive maxima and reconstructs all eight model hashes. [Mask and optimization receipt](reduced-launch-vector-price-receipt.json)

For the drain, source difference closure and guarded consumer deadlines place all 189 possible VALU issues at or before `M − 2` whenever present. Thus, after the first four ticks, at most `6 (M − 5)` VALU issues can run. The source has `M ≥ 23`, so the windows are disjoint. Combining this capacity with the projected prefix bound gives

```text
166 − S + K ≤ 14 − shift_5 − shift_6 − shift_7 + 6 (M − 5).
```

Rearranging yields the displayed inequality for every assignment of the original source, at any makespan in its original domain. It introduces no variables and retains every original row, objective and hint.

## Matched unrestricted optimization

One-worker, seed-zero CP-SAT 9.15.6755 runs used the exact original minimize-makespan objective and 54-cycle hint, with a two-deterministic-unit budget per arm. Neither arm pins makespan or an optimum. Both proved **37 / 37 OPTIMAL** in **0.155089664555 deterministic units**, with **6,347 branches**, **176 conflicts**, **572,502 integer propagations** and **1,110 LP iterations** each. The row did not improve proof effort in this case. The optimum applies to the archived compiler model with its `checked` symmetry restriction, not all possible programs.

## Reproduce

Run from the repository root under slot S. The source-bound checker reconstructs all mask models, solves and replays their projections, derives the row and runs the matched optimization. A fresh output directory is required.

```sh
scratch=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:docs/research/native-proof-strength:. python -m scripts.build_slot run --slot S --who reduced-launch-price --minutes 5 --purpose 'reduced compiler launch price' -- python docs/research/native-proof-strength/reduced_launch_vector_price.py --out "$scratch/run"
```
