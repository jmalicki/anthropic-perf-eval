# FLOW issue dates after a full shifted window

A full FLOW window gives a lower bound on every other active FLOW issue. In a paired root probe of the original native model at 882 cycles, adding this implication raised the lower dates of all 134 compulsory outside FLOW clocks and 40 of the 55 optional outside clocks. All original mode variables remained free. The 882-cycle feasibility decision remains open. [Exact paired measurement](root-receipt.json.gz)

## Why the next free tick is 671 + D

Let D be the maximum of 34 original VALU clocks minus their respective archived offsets. Let G count 33 source constant FLOW choices minus 201 source FMA choices. The source paths put every active issue in a certified set of 693 FLOW clocks in ticks 0 through 670 + D, inclusive. Exactly 660 + G of those clocks are active. The native FLOW engine has one slot per tick, so the number of slots left for other jobs is at most 11 + D − G. The window is nonempty because 459 of the certified jobs are compulsory. This reasoning uses the original makespan domain. [Shifted window proof and clock identities](../native-proof-strength/flow-shifted-window.md)

When 11 + D − G equals zero, every other active FLOW issue must start at tick 671 + D or later. The builder enumerates every interval of the original unit-capacity FLOW cumulative, verifies unique unit starts and matches each certified clock with its original guard. The complement has 134 compulsory intervals and 55 optional intervals with negative guards. The two 883-cycle donors both attain zero slack at D = 1 and pass full assignment verification with the new rows. [Builder and source audit](study.py)

Both models include the original shifted capacity row, the offset maximum, a variable reporting G and an exact Boolean for zero slack. Only the candidate adds the 189 original-clock bounds. All are enforced by the common zero-slack Boolean, and each optional interval also requires its original presence literal.

## Paired root result

Both feasibility probes set D = 0, G = 11, and makespan ≤ 882. Each used one worker, seed 0 and a deterministic budget of 2. Both stopped after root propagation with UNKNOWN and zero branches. The baseline used 0.191859 deterministic units and the candidate used 0.190807. The feasibility probe clears the objective and hint. [Profiling protocol](../../../packages/cpsat_lab/cpsat_lab/profile.py)

| Original clock | Role | Baseline date interval | Candidate date interval |
| --- | --- | --- | --- |
| c11473 | Compulsory FLOW | 191–871 | 671–871 |
| c2789 | Compulsory FLOW | 30–717 | 673–717 |
| c9946 | Optional FLOW | 166–844 | 797–844 |
| c9454 | Optional FLOW | 153–833 | 153–833 |

The conditional rows and original dependencies jointly raise some reported clock bounds above 671. An optional interval remains free to be absent. The unchanged interval for c9454 illustrates why its presence guard matters.

## Transfer to LOAD

There are 320 distinct compulsory LOAD jobs reachable from the compulsory outside FLOW clocks. Each has an unconditional path of lag at least two from one such FLOW clock and a path of lag at least 22 to makespan M. Under zero slack all 320 starts therefore fit in the inclusive interval [D + 673, M − 22]. At two LOAD issues per tick they require 160 ticks, giving **M − D ≥ 854**. At D = 0 this leaves 28 cycles below 882. This transfer was calculated independently of the root measurement. The other three engines in the same scan yielded M − D ≥ 833. [Source-bound transfer calculation](study.py)

## Replay

From the repository root, using the project OR-Tools environment, replay the original donors, source proof, transfer calculation and archived probe digests. To repeat the paired root run use the shared solver slot.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-flow-complement/study.py
python "$study" --check
python -m scripts.build_slot run --slot S --who tight-flow-complement --minutes 2 \
  --purpose 'matched zero-slack native FLOW root propagation' -- python "$study" --root
```
