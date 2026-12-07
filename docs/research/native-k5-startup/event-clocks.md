# An interval formulation of the native startup calendar

The seven-tick experiment asks whether the compulsory startup work for an 882-cycle schedule fits when exactly five optional vector issues are selected. Its inputs include the original modes and precedence consequences from the [startup projection](README.md). A feasible seven-tick assignment is a necessary local calendar for this branch. A checked 882-cycle native schedule must additionally satisfy the rest of the machine model.

The original capacity rows count Boolean issue indicators separately for each engine and tick. The [event-clock formulation](event_clocks.py) replaces those rows with a single cumulative constraint per engine. All the original Boolean variables are retained, including independent memberships for scalar lanes. No earlier calendar or individual instruction choice is fixed. Both formulations admit exactly the same assignments to the original variables.

## Why the capacities are equivalent

For a clock with earliest issue date `lo` and latest date clipped to the window endpoint `hi`, the original threshold bits express `L[t] = (clock ≤ t)` for `lo ≤ t < hi`. They are monotone. Give that clock an integer date `d` in `[lo, hi]` and assert each threshold in both directions. Every original assignment has the unique extension `d = hi − sum(L[t])`. If the job can lie beyond the prefix, the last value of `d` represents all those later dates.

Give each potential issue a unit interval starting at `d`. It is present exactly when the original signed mode guard holds and the date is inside the prefix. At each retained tick, interval occupancy then equals the original issue bit, which is the conjunction of presence, `L[t]` and the negated previous threshold. The checker reads these clauses in both directions and checks threshold monotonicity, the completeness of each source issue's tick range, and the precise membership, demand and upper bound of every capacity bin it removes. The five capacities stay unchanged.

At width seven, the substitution removes 30 tick bins and introduces 1,499 shared dates and 765 conjunctions. The five cumulative constraints have 137 vector issues, 1,210 scalar issues, 129 loads, 23 stores and 36 flow instructions. A control keeps all the original bins and adds the identical date and presence channels. This makes it possible to distinguish the effect of exposing dates from the effect of the capacity representation.

## Seven-tick evidence

A complete seven-tick assignment was independently found by relaxing part of a six-tick hint. The assignment has SHA-256 `6d393c2ec62ac5a92edf448250aa79132de903d85a910fe936187b051e2e8aef` and issues 311 counted lanes. It extends unchanged on its original variables to both the channel control and the interval model. Replaying it verifies all 1,535 intervals and all five cumulative constraints. [Original witness and restricted-prefix proof](https://github.com/jmalicki/anthropic-perf-eval/pull/621)

Each direct search started from the same 5,476 soft hints from the six-tick assignment. The seven-tick witness was used only after the trials for replay. All three searches returned UNKNOWN, even though the common calendar is feasible. [Matched inputs and receipts](event-clock-receipt.json)

| Seven-tick capacity model | Deterministic units | Branches | Conflicts | LP iterations |
| --- | ---: | ---: | ---: | ---: |
| Original tick bins | 12.000598 | 48,667 | 3,001 | 61,324 |
| Same bins plus date and presence channels | 12.000523 | 66,333 | 2,143 | 51,723 |
| Channels and five cumulative constraints | 12.000721 | 158,485 | 1,213 | 41,452 |

The cumulative encoding did more branching and less LP work at the same budget. This run supplies no evidence of faster proof or witness discovery. The positive replay distinguishes search difficulty from an encoding that rejects the calendar.

## Replay and reproduction

At width six, the archived complete assignment passed the original bins, the date-channel control and the interval model. Replay checks every new integer domain, Boolean channel, unit interval and cumulative constraint. Each original assignment is recoverable by dropping the appended coordinates. A successful solve also recomputes every appended value and checks the original calendar before recording a witness.

Run from the repository root in the project Python environment. The first command builds and replays without a CP-SAT search. The comparison uses one worker, seed zero, linearization level two and 12 deterministic units per arm. All three arms receive the same original soft hints, with no additional hints for the date variables.

```sh
export PYTHONPATH=packages/cpsat_lab:.
python docs/research/native-k5-startup/event_clocks.py --width 6
python docs/research/native-k5-startup/event_clocks.py --width 7 --replay docs/research/native-k5-startup/w7-witness.json.gz
python -m scripts.build_slot run --slot S --who event-clocks --purpose 'K5 interval comparison' --minutes 5 -- python docs/research/native-k5-startup/event_clocks.py --width 7 --budget 12 --run /tmp/k5-event-clock-results
```
