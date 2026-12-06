# Schedule scalar constants from proved resident words

`--cpsat-resident-scalar-const` offers an ordinary native constant as its
original LOAD or FLOW instruction or as one scalar ALU addition. The two
operands are actual SSA registers. A uniform vector that is already live
can supply a scalar view of its first lane. The model charges the surviving
word or vector range through the selected read. The existing allocator and
lowerer bind that view. The option defaults to off.

The emitter already generates a limited set of ALU encodings from earlier
cached scalar constant tags. A later scheduler setting cannot add a missing
encoding or name a scalar lane of a vector producer. This pass proves the
supplier values from literal or total arithmetic instructions and uses
explicit RAW edges in the ALU alternative. It leaves constants with legacy
numeric readers and independently ordered suppliers alone. It also keeps
window and shared-subtraction models on their existing path.

In the [physical 884 study](https://github.com/jmalicki/anthropic-perf-eval/pull/839),
the five substitutions use a uniform startup chain that produces 1, 2, 3
and 16 using equality, two additions and a shift. The ordinary native source
contains the same chain. Its four sites for 3, 6, 32 and 33 admit explicit
sums, and a second producer of 32 is also eligible. The native 4 still
supplies three legacy tag-based choices, including `4 + 4`; the pass
keeps its existing encoding menu. This comparison uses the original
graded emission and its own memory layout.

## Native scheduling checks

The reduced source has twelve independent, observable scalar additions
using arbitrary memory words. Forcing the new sum competes with those
additions on the actual 12-slot ALU. There are no engine capacity overrides.

| Reduced arm | Incumbent | Bound | Deterministic time |
| --- | ---: | ---: | ---: |
| Original inline encoding | 4 | 4 | 0.000085 |
| Other original engine | 4 | 4 | 0.000084 |
| Forced ALU | 5 | 5 | 0.000056 |
| Open | 4 | 4 | 0.000108 |

All four optima passed native scratch allocation, concrete lowering and
whole-memory comparisons with the original SSA on both header layouts.
A separate control with an independent memory order edge refuses the
supplier even when its output value is known.

Full cold arms use one worker, seed zero and two deterministic units each.
Original leaves LOAD and FLOW available at every site. Forced selects ALU
everywhere. Open leaves all three forms available.

| Full arm | Admitted | ALU choices taken | Status | Cycles | Bound | Gap | Deterministic time consumed |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Original | 17 | 0 | Feasible | 883 | 878 | 0.57% | 2.006881 |
| Forced ALU | 17 | — | Unknown | — | 878 | — | 2.114470 |
| Open | 17 | 0 | Feasible | 883 | 878 | 0.57% | 2.030460 |

The original and open arms emit identical physical tapes. Both pass
native dataflow, four reference replays and protected frame checks on
both ABIs. The forced full arm has no incumbent at this budget. Its reported bound
applies to the forced choice model of this source. These runs use the
native parent `136f2c41`. Rebuilding on `dedabad1` generated the same
model byte-for-byte and reproduced each available physical replay.

A separate control forces only the constant 3 to use the ALU while keeping
the original native operation issue clocks fixed. It proves 883 cycles
for that constrained calendar at 0.320659 deterministic units and
physically replays on both ABIs. One LOAD becomes one ALU; the other
engine totals and the peak scratch of 1,224 words agree with the original
at 883. The fixed calendar narrows the scope of this proof and does not
change the all-sums forced result.

## Reproduction

Build the native extension with CP-SAT and use the project's Python
environment.

```sh
cargo test --manifest-path scheduler_rs/Cargo.toml --features cpsat --lib \
  resident_scalar_const::tests -- --nocapture

export PYTHONPATH=.:packages/cpsat_lab
out=$(mktemp -d)
study=docs/research/resident-scalar-const
python "$study/native.py" export "$out"
python "$study/compare.py" "$out" --budget 2
python "$study/native.py" replay "$out/original"
python "$study/native.py" replay "$out/open"
```

A successful native replay records SHA-256 digests of its model, assignment,
and emitted SSA schedule. The fixed-calendar command checks those digests,
checks that the model is the same export, and checks all original issue
clocks against the assignment before selecting the constant. Replay the
original arm again if its receipt predates these checks.

```sh
python -m pytest -q tests/test_resident_const_calendar.py
```

Run the fixed-calendar control after replaying the original arm:

```sh
python "$study/fixed_calendar.py" "$out" 3
python "$study/native.py" replay "$out/one-site"
```
