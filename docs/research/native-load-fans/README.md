# Mandatory LOAD successor capacity

A clock can precede more mandatory LOAD issues than the LOAD engine can service in the remaining window. This gives a makespan-relative deadline from original precedence rows and the engine capacity.

Suppose `x + d <= start(j) <= M - t` for each of `N` distinct mandatory, unit-demand LOAD intervals. At most two start per tick. The interval from `x + d` through `M - t` must have at least `ceil(N / 2)` ticks, so `M - x >= t + d + ceil(N / 2) - 1`. The convention uses actual issue starts for both ends of the window. It applies at any makespan.

The scanner validates the original unit intervals and cumulative capacity. It traces unconditional signed difference rows, including the single-clock arms of unconditional maxima, to prove both sides of the LOAD windows. It sweeps common release lags and tail lags and compares the successful cuts against signed closure at the source hint's makespan. That baseline includes closure across complementary guards. Only the successors in the counted LOAD set have to be mandatory. A reported original issue clock may belong to an optional encoding.

## Five-round native model

The [height-4, batch-32 specimen](../cpsat-lab-reduced/README.md) has 53 mandatory LOAD clocks. At makespan 134, the scanner tightens 1,391 original issue-clock upper bounds and 1,679 original upper bounds in total after subsequent signed closure. For `c0`, there are 31 mandatory LOAD starts after or at `c0 + 38` and by `M - 13`. They require 16 ticks. The resulting inequality `M - c0 >= 66` moves its static upper bound from 83 to 68.

Both the complete original hint at 134 and the independently native-replayed 97 assignment satisfy the original model and every discovered inequality. The [reduced receipt](reduced.json) pins both assignment provenance and source bytes. The three-round batch-16 and batch-32 controls have 14 and 18 mandatory LOAD starts respectively, with no additional bound from this scan. [Control receipts](controls.jsonl)

The matched fixed-M134 CP-SAT root probe reports `c0` in [0, 83] for the original and [0, 68] after adding this one row. Both arms took 0.001808 deterministic units, with zero branches, 276 integer propagations and 409 LP iterations. This measures a reported domain change at root.

## Full native root probe

At makespan 883, the static fan scan finds 27,187 tighter original issue-clock upper bounds. The probe adds four of these rows and retains all original mode choices. The original complete hint satisfies every discovered bound.

| Clock | Hint tick at M883 | Original latest at H882 root | Latest with four rows |
| --- | ---: | ---: | ---: |
| `c1` | 0 | 678 | 44 |
| `c155` | 2 | 711 | 85 |
| `c2` | 18 | 711 | 88 |
| `c404` | 44 | 745 | 220 |

At H882 both root probes returned UNKNOWN, with zero branches and 1,000 LP iterations. They used 0.195497 and 0.195484 deterministic units respectively. The four clocks have substantial slack in the 883 hint, even under the new bounds. [Static receipt](full-static.json) · [Matched probe](full-root.json)

## Matched original optimization

One seed-0 worker optimized each uncapped model with its original hint and an
eight-unit deterministic budget. Both returned a source-verified 883 incumbent
and an objective lower bound of 880. The original used 8.001463 deterministic
units and 11,957 branches. The four-row model used 8.000875 units and 11,940
branches. Neither arm recorded a conflict. The root domain gain did not improve
the incumbent or the objective bound under this budget. The receipt joins the
recorded solver output to the exact input bytes retained from the measurement.
The runner checks both model digests against the full static receipt and
requires identical integer objectives and complete hints before it starts
either solve. [Optimization receipt](objective.jsonl)

## Reproduce

Run from the repository root with the project's OR-Tools environment. The optional `--root-clock c0 --budget 1` adds a matched one-worker CP-SAT Lab root probe at fixed makespan 134, with exactly one added inequality and only `c0` projected. Use solver slot S for that probe.

```sh
PYTHONPATH=docs/research/native-proof-strength:packages/cpsat_lab:. python \
  docs/research/native-load-fans/study.py \
  docs/research/cpsat-lab-reduced/native-model.pb.gz \
  --replay docs/research/cpsat-lab-reduced/native-97.solution.json.gz
```

For the full native export, limit the selected inequalities to four clocks. This probe compares the exact same H882 cutoff in both arms.

```sh
PYTHONPATH=docs/research/native-proof-strength:packages/cpsat_lab:. python \
  docs/research/native-load-fans/study.py \
  docs/research/native-proof-strength/native-control.pb.gz --root-horizon 882 \
  --root-clock c1 --root-clock c155 --root-clock c2 --root-clock c404 --budget 4
```

To emit just those all-horizon inequalities for a compiler-model replay, replace
`--root-horizon 882` and `--budget 4` with `--export-only PATH`. The export
preserves the original objective and hints and adds no horizon cutoff.

For the matched optimization, run the same export command with `--export-only PATH`.
Run the following from the repository root under solver slot S, replacing
`PATH` with the exported candidate.

```sh
PYTHONPATH=docs/research/native-proof-strength:packages/cpsat_lab:. python   docs/research/native-load-fans/optimization.py   docs/research/native-proof-strength/native-control.pb.gz PATH
```
