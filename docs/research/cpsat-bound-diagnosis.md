# Why the CP-SAT bound is weak, and a time-indexed relaxation that is not

**Status: draft, measurements in progress (2026-12-01).** Tags: [M] measured, [P] proved (solver's word or a stated
argument checked by a script), [C] conjectured.

## Question

At small shapes CP-SAT returns FEASIBLE with a bound at the capacity floor; at 16 rounds no whole-program solve has
improved on its greedy start. Is the gap a weak bound, a weak incumbent, or both, and what formulation gives CP-SAT
a bound it can prove optima with?

## Benchmark set

`~/.cache/anthropic-perf-eval/frontier/cpsat-bench/` (README there; exporter
[`scripts/research/cpsat_bench_export.sh`](../../scripts/research/cpsat_bench_export.sh)). Emission for the
reduced shapes: values-only graded, merge-hash-stages, mirrored index, cached-select bits, path bits; hint = the
shaped greedy (policy-only bounds, split-shift hint); objective makespan. `open` = no greedy ALAP cap, no declared
symmetry rows (a valid model of the emitted ops); `restricted` = production defaults.

## Gap table

(filled in below as measurements land)

| Instance | ops | capacity floor | static rows | time-indexed LP | CP-SAT bound | incumbent (CP-SAT) | greedy | best known |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| r2b16 | 105 | 10 | 28 | 28 | | | 28 | 28 (optimal: = critical path) |
| r3b64 | 431 | 46 | 49 | 53 | | | 57 | |
| r4b64 | 627 | 65 | 68 | 71 | | 76 (cpsat-search, dtime 20) | 80 | 76 |
| r6b64 | 1,018 | 100 | 127 | 127 | 127 (prod, dtime 20, cpsat-search) | 133 | 133 | 133 |

## The time-indexed relaxation

[`scripts/research/time_indexed_bound.py`](../../scripts/research/time_indexed_bound.py).

(definition, validity argument, bucketed variant, scratch rows; see module docstring)

## Diagnosis

## What to change in the model

## Dominance

## Reproduce
