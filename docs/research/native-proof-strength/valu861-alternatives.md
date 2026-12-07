# Native mode and date alternatives at VALU tick 861

The [one-tick obstruction](one-tick-retiming.md) places seven VALU issues in a six-slot tick. Four are compulsory VALUs. Three, c11093, c11094, and c11282, can each switch to eight independently dated ALU lanes. The original mode change at any one of those clocks cannot preserve the other 883-cycle donor issue dates. Each of the eight new lanes is then forced to tick 861 by source differences even with auxiliary dates free, and the tick already has twelve mandatory ALUs. [Calendar receipt](valu861-calendar-receipt.json)

## Widening the 882 neighborhood

The date-only arms keep the original modes and let one of the six original tick-861 occupants delay by one tick or advance by two ticks. Each arm fails elsewhere. An unconditional lag of one connects c5148 to c5214, and the propagated dates require c5148 at or after 440 and c5214 at or before 440.

The mode arms allow all six occupants to delay a tick and enumerate the eight combinations of the three local switches. Other retained donor issue clocks may stay or advance one tick. The newly active scalar lanes and auxiliary clocks have no donor-date bounds. Without a local shift the earlier precedence conflict survives. Every nonempty subset instead yields an ALU overload at tick 860. In the three single-switch arms, all eight newly active lanes meet the same five mandatory ALUs there. These are neighborhood results. The unrestricted 882-cycle decision remains open.

## An unrestricted mode-dependent lag

The original source gives every scalar lane of c11093 and c11094 a release of at least `c11001 + 1`. When its mode selects the scalar bundle, the original path through the corresponding successor lane also gives it a deadline of at most `completion_c11095 − 1`. The two bundles contain 16 ALU issues, so capacity 12 requires two separate dates if both bundles are selected. The base unconditional path already gives a lag of two. Thus the original coordinates satisfy

```text
completion_c11095 − c11001 − shift_11093 − shift_11094 ≥ 1
```

The added row is valid at every makespan and needs no donor dates, fixed modes, or new variables. The checker identifies the original interval membership and all 16 source paths and replays the 883-cycle donor on the resulting model. [Path and solver receipt](valu861-pair-receipt.jsonl)

The matched diagnostic forces the two shifts and a lag no greater than two, caps makespan at 882, and leaves all other dates and modes free. Both arms clear the objective and hint, use one worker and seed zero, request two deterministic units, and stop after root propagation.

| Formulation | Status | Consumed deterministic units | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: |
| Original | UNKNOWN | 2.042399 | 8,234 | 5 |
| Original plus the lag row | INFEASIBLE | 0.00000013 | 0 | 0 |

## Reproduce

From the repository root in the project OR-Tools environment:

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/valu861_calendars.py" \
  | diff - "$study/valu861-calendar-receipt.json"
PYTHONPATH=packages/cpsat_lab:. python -m scripts.build_slot run --slot S \
  --who valu861-pair --purpose 'Compare the local two-shift lag branch' --minutes 5 -- \
  python "$study/valu861_pair.py" --measure
```

Pass `--export` with an unused path to export the single-row original-objective model.
