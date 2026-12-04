# Native 883 fixed-model proof strength

**The optimum of this exported native model is either 882 or 883 cycles.** Its source run scheduled 883 with a lower bound of 880. The source model keeps its existing instruction choices, scratch cumulative, precedences and engine capacities. The checks here prove that makespans of 880 and 881 cannot fit its arithmetic work. The 882 cutoff remains open.

The archived model came from the control arm of the factored shallow-address study using the reserve 883 recipe. It has 71,133 variables, 345,127 constraints and an uncompressed SHA-256 of `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The separate 880-cycle physical compiler tape uses a different graph and remains a valid full-size incumbent. [Native control](https://github.com/jmalicki/anthropic-perf-eval/pull/512) · [Physical 880](https://github.com/jmalicki/anthropic-perf-eval/pull/506)

## What the model already implies

The extractor finds 52,655 compulsory arithmetic lanes directly in the cumulatives. It counts mandatory unit issues and 3,816 Boolean switches with identical weighted demand on both sides. One vector issue costs eight lanes and one scalar issue costs one. The 39,944 potential arithmetic intervals keep their original presences. Unbalanced switches can add work and make no contribution to this lower bound.

Start bounds follow from unguarded differences and maxima. For a clock with incoming differences guarded by a literal and its complement, the weaker of the two arm-specific lower bounds holds in every assignment. The same rule on negated clocks gives upper bounds. For the 882 cutoff, ordinary closure changes 54,491 variable domains. Complementary guards tighten a further 6,336, including 6,208 scalar-lane clocks. For example, the hull of `alu_c4493_0` changes from [72,11901] to [72,756] and then to [73,756]. The makespan hull remains [880,882]. These are changes to the input domains before CP-SAT presolve.

At 880 the first tick can issue at most eight compulsory arithmetic lanes. All 39,944 potential core intervals already end before the final tick. An issue running on the penultimate tick requires a specific mandatory store on the last tick. At most two stores can run then and each owns at most eight lanes of penultimate work. This gives an upper bound of `8 + 877 × 60 + 16 = 52,644`, **11 lanes short**.

The 881 certificate uses the first three and last three ticks.

* The launch projection retains threshold literals for the exact issue clocks, their necessary guarded predecessor implications, complementary presences and the five engine capacities. Every source schedule maps to a projection assignment. One-worker maximization proves prefix upper bounds of 8, 40 and 84, using each preceding bound as a redundant row. The three-tick projection has 693 variables and solved to optimality in 0.070 deterministic units.
* The drain checker initially finds 868 potential intervals. Placing any of four unowned broadcast clocks in the drain would force 512 weighted issue units into a two-tick window with capacity 136. The weight vector charges one for ALU and eight each for VALU and FLOW. Of the 864 remaining intervals, every one has a checked positive-lag path to a mandatory store. An owner on tick 879 permits at most eight arithmetic lanes in the drain. An owner on tick 880 permits at most 24. Two stores per tick give an upper bound of 64 across the last three ticks.
* The middle 875 ticks can issue at most 52,500 lanes. The full available work is **84 + 52,500 + 64 = 52,648**, seven short of the required 52,655. A makespan cap includes every shorter schedule.

At 882 the corresponding allowance is 52,708, leaving **53 lanes**. Widening the launch projection to four and five ticks gives exact projected maxima of 144 and 204. Those additional ticks each contribute the full 60 lanes, leaving the same slack. Feasibility of the projected endpoint windows does not establish feasibility of the full model.

## Matched cutoff searches

Each run starts from the same original proto and adds a makespan cap of 882. All four used one worker, seed zero, linearization level two, probing level two, and a budget of 16 deterministic units. All returned UNKNOWN without a schedule. The original 883 hint is outside this cutoff.

| Added information | Reported bound | Deterministic units | Branches | Conflicts | Integer propagations | LP iterations |
|---|---:|---:|---:|---:|---:|---:|
| Control | 880 | 16.002465 | 9,530 | 5 | 6,053,180 | 42,359 |
| Equivalent tighter clock domains | 880 | 16.003265 | 9,530 | 5 | 6,053,180 | 42,363 |
| Certified lower bound 881 | 881 | 16.002924 | 9,484 | 6 | 7,291,812 | 41,912 |
| Certified lower bound 882 | 882 | 16.002211 | 9,195 | 7 | 8,161,806 | 37,435 |

The measured weakness is the missing deduction between launch capacity, conditional issue work, and the stores required by the latest arithmetic. It survives substantial clock-domain tightening. Supplying the two independently proved lower bounds makes them visible to the full solver. That run still does not find an 882 schedule. The increase in integer propagations with fewer branches illustrates why a propagation count alone cannot establish the cost or strength of propagation. The separate channeling audit removed rows already eliminated by presolve. [Channeling audit](https://github.com/jmalicki/anthropic-perf-eval/pull/520)

## Replay

Run from the project root using the solver slot for `study.py` and `prefix.py`. The driver reads the model once and passes those immutable, uncompressed bytes to each proof helper and the cutoff solver. It checks the SHA-256 reported by each helper, including each prefix width, before combining results or applying the bound. The endpoint and drain checkers use direct finite-domain and resource arguments. The prefix solver is bounded by three deterministic units per projected width.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=. uv run python "$study/endpoint.py" "$study/native-control.pb.gz" --horizon 880
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --horizon 881 --width 3
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --horizon 882 --width 5
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve control
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve domains
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve endpoint
PYTHONPATH=. uv run python "$study/study.py" "$study/native-control.pb.gz" --solve combined
```

The certified solve arms recompute the capacity argument before inserting the implied lower bound. The tools check their expected native interval, capacity and guard structure and report unsupported inputs. The study changes no production defaults.
