# Preparing an unrestricted scheduler hint by retiming

A short fixed-implementation retiming stage gives the five-round compiler export an 88-cycle fallback at both tested seeds. Its subsequent open search returns 88 at both seeds. The [staged control](staged-compiler-proof.md) reached 79 at seed zero and stayed at 134 at seed one.

Each run starts from the original compiler hint with eight deterministic units in total. The first stage uses at most two configured units, appends only the [source-derived implementation pins](fixed-implementation-retiming.md), and keeps the issue clocks and scratch constraints free. If the resulting complete source assignment improves the ordinary hint, the driver replays it and replaces the hint in the exact optional-window search model from the control. The open model keeps every original mode and timing choice free. The driver checks that replacing the complete hint is its only change. It recomputes the source floor and subtracts actual deterministic consumption before starting the open search and before any final floor-only verification solve.

The control is the archived eight-unit staged arm at the identical seed, source SHA-256, original hint and optional-window formulation. The driver checks the original receipt digest and runtime settings. Both use OR-Tools 9.15.6755, one worker, zero gap tolerances and the same solver parameters. The study's only schedule donors are the ordinary source hints and schedules found during this solve. The receipt includes the model hashes and deterministic consumption, including small solver overshoots.

| Source | Seed | Control incumbent / bound | Retimed hint | Prepared incumbent / bound | Control deterministic units | Prepared deterministic units |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Five rounds, batch 32 | 0 | 79 / 79 | 88 | 88 / 79 | 3.092584 | 8.000234 |
| Five rounds, batch 32 | 1 | 134 / 79 | 88 | 88 / 79 | 8.000087 | 8.000132 |
| Three rounds, batch 16, sorted | 0 | 53 / 53 | 55 | 53 / 53 | 0.019888 | 0.044541 |
| Three rounds, batch 16, sorted | 1 | 53 / 53 | 55 | 53 / 53 | 0.018488 | 0.041986 |

Each five-round open run reports a single incumbent value at 88 and spends about six deterministic units with its reported search bound at 67. The independent mandatory LOAD certificate gives the reported bound of 79. At that bound, 32 mandatory loads occupy both LOAD slots at every tick from 51 to 66. A stronger primal handoff improved the weak seed's fallback without recovering a schedule at the bound. The next structural question is how to select coordinated encoding changes while preserving this saturated issue window.

The sorted runs improve from 55 to 54 to 53 during the open phase. Each returned 53 assignment differs from the original hint on ten implementation bits. CP-SAT proves both optima during the open phase. No run invokes the final verification stage. [Machine-readable receipt](staged-constructive-hint.json)

## Reproduce

Run from the repository root with the project Python environment. This reads the pinned control receipt and repeats one preparation and open search per case and seed.

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who staged-constructive-hint --minutes 3 --purpose 'Compare retiming preparation' -- \
  python "$study/staged_constructive_hint.py" new-results.json
```
