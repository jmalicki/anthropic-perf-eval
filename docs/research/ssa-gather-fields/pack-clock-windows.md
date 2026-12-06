# Conditional clock bounds for a fixed regional horizon

The relocated packed gather's first FMA has a precedence floor of tick
493. Under the same 16-tick cut, six other VALU issues must occupy that
tick. The extra FMA gives seven issues for six slots, so the packed arm
implies **FMA ≥ 494**. This bound explains the remaining tick after
reassigning scratch. [Native placement and replay](pack-region.md)

## Derivation and scope

The opt-in diagnostic starts with each issue's absolute release,
absolute deadline, and latest clock implied by the specified finish
cutoff and relative tail, capped by the last issue tick in the model
horizon. A zero tail allows the issue on the finish cutoff itself
when the model horizon extends beyond that tick. The diagnostic then
assumes the tagged issue occurs by a candidate date and propagates both
sides of the clock domains through the original signed lag rows.

A window includes every mandatory job whose earliest and latest
issues lie inside it. Its charge is the sum of those jobs' demands on
the same engine. If the charge exceeds the engine capacity times the
window length, the tagged ceiling is impossible. If the charge
fills the window, any other positive-demand job using that engine
must issue outside it. The diagnostic tightens a release or deadline
when one side is excluded, then repeats path propagation. This lets
saturation on different engines combine without assuming an issue
date for the remaining jobs. It leaves a domain's interior untouched
when both sides remain possible.

The checker attempts at most four consecutive ceilings, with up to
three rounds of saturation propagation per ceiling. A failed proof
leaves the prior bound in place. The solver adds only an improved
bound, under the selected implementation and the exact condition
`finish <= cutoff`. With a hard horizon equal to the cutoff, the
selected-implementation guard suffices. The source arm's resource
requests and original clock domains are used directly. The existing
CP-SAT window-cover tool instead adds rows over explicit interval
presence in a window.

## Matched measurements

The native cut uses one worker, seed 0, and two requested deterministic
units for each original, packed and open solve. The entries show
baseline and strengthened solves respectively.

| Native arm | Optimal weighted objective | Deterministic time | Branches | Conflicts |
| --- | ---: | --- | --- | --- |
| Original | 283 | 0.000357785 / 0.000357785 | 0 / 0 | 0 / 0 |
| Packed | 279 | 0.000570302 / 0.000570196 | 954 / 954 | 0 / 0 |
| Open | 279 | 0.008734382 / 0.008731979 | 4,579 / 4,579 | 1,269 / 1,269 |

CP-SAT already reached the final bound of 279 when it reported the
first packed and open incumbent at 283. The extra row leaves the
returned schedules and propagation counts unchanged. All six
winners replayed at 883 cycles on both Machines across four seeds.
The [native receipt](pack-clock-native.json) gives the bound, first
incumbent, operator IDs and selected tape fingerprint for each query.

An independent four-issue pressure fixture has a transferable
LOAD/FLOW interaction. Under the original arm, a tagged issue at tick
0 fills the LOAD slot. Its competing LOAD then cannot issue before
tick 1. A fixed FLOW at tick 2 forces the follower's deadline back to
tick 1. The follower's +1 lag instead requires the competing LOAD by
tick 0, so the candidate tag date is infeasible. Without saturation
propagation the checker finds no bound. The alternative uses ALU for
the competing operation and keeps the tag at tick 0. Exhaustive
enumeration verifies both arms at horizons 4 and 5. With a model
horizon of 5, the original arm still admits tick 0 and a full 5-tick
schedule despite the implied row for horizon 4.

| Pressure arm | Optimal weighted objective | Deterministic time | Branches |
| --- | ---: | --- | --- |
| Original | 21 | 0.000000030 / 0.000000030 | 0 / 0 |
| Alternate | 20 | 0.000000030 / 0.000000030 | 0 / 0 |
| Open | 20 | 0.000005473 / 0.000005916 | 0 / 4 |

The [pressure receipt](pack-clock-pressure.json) records the two
saturation steps and the longer-horizon witness. The diagnostic
remains opt-in. Native solver work differed only slightly, while
the synthetic open query did more search. Reported deterministic
time measures CP-SAT work and excludes the extra proof prepass.

## Reproduce

Run the [regional command](pack-region.md#reproduce) with
`--rebind-fma --solve --clock-comparison` for the native pair.
Run the pressure control separately through the solver slot.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S \
  --who packed-clock-pressure --minutes 4 --purpose 'Check conditional resource bound' -- \
  python docs/research/ssa-gather-fields/pack_clock_pressure.py
```
