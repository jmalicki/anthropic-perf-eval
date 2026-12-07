# Startup support after the first load is delayed

At 882 cycles, fix the original `c1` clock to at least two and the selected optional vector count `K` to zero. The first five clocks must issue 151–155 compulsory arithmetic lanes. Source-projected optimization then bounds their vector issue count `V₅` to [13,18]. On the 155-lane slice the bound is [14,18]. All four extrema reached OPTIMAL and their projected assignments passed row-by-row replay.

| First-five weighted lanes | Minimum vector issues | Maximum vector issues | Deterministic units, min / max |
| --- | ---: | ---: | --- |
| [151,155] | 13 | 18 | 3.200201 / 0.227264 |
| 155 | 14 | 18 | 2.830542 / 1.272588 |

These support bounds imply **907–914 total shifts** in every complete 882-cycle schedule on the delayed, zero-option branch. Let `D` be the drain vector count and `S` the total shift count. The model needs 52,655 compulsory arithmetic lanes. The last three ticks can carry at most 64. With five startup ticks carrying at most 155 lanes, clocks 5 through 878 and the drain may fall at most four weighted lanes short of their combined service bound. Every middle tick therefore has all six vector slots occupied, which forces `V₅ + D = 933 − S` from the source count of `6177 − S) vector issues.

The weighted terminal frontier forces `5 ≤ D ≤ 8`. When `D=5`, the last three clocks carry at most 60 weighted lanes, so the first five must use all 155. The resulting integer hulls are

| Drain vector issues | Required W5 lanes | Total shifts |
| ---: | --- | --- |
| 5 | 155 | [910,914] |
| 6 | [151,155] | [909,914] |
| 7 | [151,155] | [908,913] |
| 8 | [151,155] | [907,912] |

These are necessary ranges. The W5 assignments give witnesses for a relaxed local projection and do not establish full schedules at any shift count. [Original source conservation](global-service.md) · [Terminal count frontier](priced-service.md) · [Solver receipts](delayed-startup-support-receipt.json)


## W7 and W8 decisions

The branch forces all six vector slots from tick five onward. A W5 ceiling of 155 leaves at most four scalar vacancies across those late prefix ticks. The decision models enforce this per-tick relation directly, and use the necessary subtotals W5 ≥ 151 and W6 ≥ 211. The additive W6 ceiling is 215. The solver found and checked a 212-lane W6 calendar, which was supplied as a hint for both wider decisions. The hint adds no fixed choices.

The projection promotes 1,536 source difference implications whose negative guards are entailed by `K=0`. It preserves the other guards and their original Boolean encoding constraints. The first five weighted maxima, re-proved in this projection, are 8, 40, 72, 112 and 155.

| Prefix width | Required compulsory lanes | Status | Deterministic units | Branches | Conflicts |
| --- | ---: | --- | ---: | ---: | ---: |
| 7 | 271 | UNKNOWN | 10.000304 | 57,279 | 9,585 |
| 8 | 331 | UNKNOWN | 10.026293 | 207,592 | 2,623 |

Both decision budgets were 10 deterministic units. Neither produced a qualifying prefix witness or a proof of infeasibility.

## Reproduce

```sh
study=docs/research/native-proof-strength
out=$(mktemp -d)
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who native-delayed-startup --purpose 'Check delayed load prefix and vector support' --minutes 7 -- \
  python "$study/delayed_startup_support.py" "$study/native-control.pb.gz" "$out"
```
