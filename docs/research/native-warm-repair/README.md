# Repairing the native 883 warm start at the W7 service target

The starting point is the full native export with SHA-256 `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. Its verified 883-cycle hint uses 904 shifts and issues 27 VALU and 19 ALU operations before tick seven. The [W7 projection](https://github.com/jmalicki/anthropic-perf-eval/pull/555) supplies 32 VALU and 16 ALU operations. The archived fixture contains 66 exact issue clocks and 26 original presence guards. It is a partial calendar, not a complete source-feasible assignment.

The projected mode changes are one extra shift, `shift_940`, and four binary constant choices. Applying them to the original modes keeps K=0 and gives S=905. Independent release/deadline closure and per-engine contiguous-window checks found no Hall deficit at either 882 or 883 with those choices fixed. The primal experiments search for a **complete 883-cycle assignment**, not an improvement to 882.

## Repair strategy

- The first repair keeps the original source constraints, fixes the temporary 883 makespan and relevant mode choices, and allows all original clocks to retime around the exact W7 facts.
- The actual-clock neighborhood fixes only active issue clocks that remain unchanged in the repaired guide at or after tick 24. It leaves other original variables, including scratch liveness and inactive timing channels, free. As a fallback a soft variant fixes the same modes, uses the fixture clocks as hints, and enforces independent W7 arithmetic issue floors.
- The scratch-deferred variant retains every other original constraint, removes startup issue dates proved occupied by the fixed active fixture, and requires exact full-source replay before saving a candidate. It cannot turn a scratch-relaxed assignment into a warm start by assumption.

The locally projected guide alters only 64 actual clocks. Its 10 excess slots occur across eight engine-tick pairs on six distinct ticks before tick 14. These violations describe the guide, not the feasibility of completing the fixture.

## Why a late shift is insufficient

A separate exact replay shifts operation 11929 at clock 880 from VALU to eight ALU lanes at the same clock. The result passes all source constraints at 883 and reaches 905 shifts, with the W7 issue counts unchanged. It changes drain capacity use from eight VALU and zero ALU issues to seven VALU and eight ALU issues. This trade does not satisfy the W7-plus-drain service requirement.

## Recorded full-model repair attempts

| Neighborhood | Status | Deterministic effort | Branches | Conflicts |
| --- | --- | ---: | ---: | ---: |
| All original clocks free, fixed W7 fixture | UNKNOWN | 12.000536 | 0 | 0 |
| Active unchanged clocks fixed from tick 24, fixed W7 fixture | UNKNOWN | 5.000036 | 175,078 | 5,539 |
| Active unchanged clocks fixed from tick 24, soft W7 targets | UNKNOWN | 8.000035 | 54,559 | 12,588 |
| Fixed W7 fixture and suffix 24, scratch deferred | UNKNOWN | 3.018471 | 404,486 | 90,141 |

The first solve consumed its budget in presolve and hint processing. The second fixed 17,944 later active clocks and folded 42,652 source intervals into 113 fixed calendar segments. Even the smaller original-model neighborhood produced no complete W7 assignment within the recorded budget. The scratch-deferred relaxation also yielded no assignment, so removing scratch alone did not resolve this repair. [Matched construction and solve receipts](repair-receipt.json)

Among 444 active VALU issues currently at ticks 7–80, only `c36`, `c39` and `c48` have an original-guard precedence lower bound before tick seven when other clock groups are fixed. All three are ready no earlier than tick six, where all six VALU slots are already occupied. A single vector advance from that range cannot raise the original prefix. [Source-bound advance census](single-advance-receipt.json)

A stricter clock-fixed neighborhood does have a deterministic obstruction. With the same fixed early fixture and unchanged active clocks fixed from tick seven, 31 compulsory VALU issues require the 30 slots in [2, 7), 14 LOAD issues require the 12 slots in [0, 6), and seven FLOW issues require the five slots in [0, 5). The count uses unit-demand issue intervals and the closed original signed precedences under the fixed modes. These are certificates for that precise neighborhood. The suffix-24 model has no deficit in the same per-engine projection. [Source-derived windows](capacity-receipt.json)

## Reproduce

Use the project Python environment and run the solver arms in slot S. The commands below expect a new path for any returned assignment.

```sh
study=docs/research/native-warm-repair
source=docs/research/native-proof-strength/native-control.pb.gz
export PYTHONPATH=.
python "$study/late_shift.py" "$source"
python "$study/single_advance.py" "$source"
python "$study/capacity.py" "$source"
python "$study/repair.py" "$source" repaired.json --budget 12
python "$study/repair.py" "$source" local.json --budget 5 --suffix 24
python "$study/repair.py" "$source" soft.json --budget 8 --suffix 24 --soft --no-repair-hint
python "$study/repair.py" "$source" deferred.json --budget 3 --suffix 24 --defer-scratch --no-repair-hint
```

A returned assignment must replay against the unmodified source before the runner writes it. A censored search only measures the tested neighborhood and solver budget.
