# Retiming hints for the native 882-cycle target

The archived native export has a verified 883-cycle incumbent and an independently certified lower bound of 882. It contains 71,133 variables, 345,127 constraints, and the original makespan objective. Its uncompressed SHA-256 is `2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7`. The separate 882- and 880-cycle physical tapes use different graphs. [Archived model and bound](../native-proof-strength/README.md)

## Hint construction

The hint generator removes one tick from the incumbent's calendar and pulls predecessors earlier where the active difference constraints require it. It ranks a fixed set of candidate cuts by the number of issue slots above capacity after this sweep. The tail cut changed 35 active issue clocks and left 22 over-capacity slots at ticks 871 through 881. The tick-one cut changed 18,326 active issue clocks, almost all by one common translation, and left seven over-capacity slots. These were four VALU issues, two loads, and one FLOW issue. The arithmetic conflicts were at ticks 5, 7, and 12.

The compressed tick-one calendar has no FLOW slack until tick 746 and no load slack until tick 102. A repair that leaves every FLOW and load assignment after the launch fixed cannot absorb those overflows in the first 36 ticks.

The temporary CP-SAT proposal uses the incumbent's active issue intervals and a projection of the corresponding difference constraints and maximum lower bounds. It allows selected clocks within a small range around the calendar. It uses all five issue capacities and omits scratch, inactive choices, and the remaining original constraints. The focused arm keeps arithmetic issue times at their compressed values from tick 36 onward. Loads, stores, and FLOW clocks retain their timing ranges across the calendar. A proposal only supplies a hint. Its status and search effort do not determine the archived model's feasibility. If a projected calendar is returned, a second temporary solve tests whether it extends to a full assignment with all original constraints.

For full optimization the driver replaces only the solution hint and adds the certified lower-bound row for this exact input digest. Every original mode and clock remains available. The objective remains makespan minimization. The CP-SAT repair arm enables `repair_hint` for the proposed partial assignment. The scheduling LNS arm supplies the original complete 883 assignment and runs with the same full model and lower bound. Both arms use one worker, seed zero, and deterministic budgets. Any returned solution is checked against all original variable domains, objective and constraints before its assignment can be saved for native replay.

## Results

| Arm | Model | Requested dtime | Consumed dtime | Status | Incumbent | Observed bound |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| Tail cut retiming | Temporary proposal | 1 | 1.000001 | UNKNOWN | — | — |
| Tail cut hint repair | Full native | 4 | 4.112783 | UNKNOWN | — | — |
| Startup cut retiming | Temporary proposal | 1.2 | 0.00000306 | INFEASIBLE | — | — |
| Startup cut hint repair | Full native | 4 | 4.007551 | UNKNOWN | — | — |
| Scheduling LNS | Full native | 4 | 0.195972 | FEASIBLE, early stop | 883 | 882 |
| Open startup encodings | Temporary proposal with original constraints | 2 | 2.000008 | UNKNOWN | — | — |
| Open-encoding hint repair | Full native | 4 | 4.093752 | UNKNOWN | — | — |
| Open encodings with ALU hints | Temporary proposal with original constraints | 2 | 2.000008 | UNKNOWN | — | 882 |
| Open-encoding repair with ALU hints | Full native | 4 | 4.047143 | UNKNOWN | — | 882 |

The tail proposal recorded 708,359 branches and 22,818 conflicts. Both full repair solves reported zero branches and returned no solution. Every full solve receives the certified input floor of 882. The original repair runs did not instrument bound updates. The scheduling LNS arm stopped before its requested deterministic budget and returned a verified 883 assignment from a scheduling time-window neighborhood. Its reported bound equals the supplied floor. [Solver receipt](results.json)

The startup proposal's infeasibility has a separate capacity explanation. Apply a radius of two around every compressed clock in the selected predecessor cone. Use the original integer domains, retain each issue interval active in the incumbent, keep arithmetic issue clocks centered at 36 or later fixed, and require makespan 882. Closing that temporary model's selected difference bounds yields these shortest overloaded windows.

| Original cumulative row | Resource | Inclusive ticks | Forced issues | Capacity | Guarded issues among them |
| ---: | --- | --- | ---: | ---: | ---: |
| 253724 | LOAD | 0–44 | 92 | 90 | 21 |
| 255102 | FLOW | 1–54 | 55 | 54 | 38 |

The LOAD guards are constant-encoding controls. The FLOW guards include 11 constant-encoding and 27 select controls. The count of unconditional intervals in either listed subset is below the corresponding capacity. Turning off a guarded interval may activate another interval, so these counts alone give no conclusion about the alternate-encoding case. The window certificate includes each original interval index and guard and the release and deadline derived in the temporary model. Its clock restrictions and selected presences apply only to the proposal. [Window certificate](windows.json)

The alternate-encoding proposal restores the complete original constraint set, including the interval choices, RAW edges and scratch capacity. It leaves all 65 mode controls of the 59 operations referenced by these guards at their original domains, including alternative choices of the same operation. It temporarily fixes 4,046 other modes, keeps 15,175 later arithmetic clocks at their compressed values and narrows 3,121 other active clocks to their radius-two envelopes. An assignment from this temporary solve must pass the original model check before it becomes a complete hint for unrestricted optimization.

The ordinary open-encoding proposal reported 315,449 branches and 68,449 conflicts before its deterministic stop. Both full solves on the partial hints reported zero branches and returned no solution. The preferred full solve observed the supplied floor without improving it. These runs leave the exact model's 882-cycle target unresolved.

The preferred-constant variant supplies the original ALU modes for c28, c50 and c2167 as hint values. The selected interval indices are 235428, 235449 and 235489, respectively. Under these three modes, the conditional calendar audit chooses tick 4 and finds no overloaded window across the five issue resources. The translated starting calendar still overfills four VALU slots, two load slots, and two FLOW slots. The preferred and ordinary variants use identical constraints and domains and report the same deterministic effort and branch and conflict counts for the proposal. The observed bound of 882 in the preferred proposal equals its fixed makespan.

## Reproduce

Run from the repository root with Python OR-Tools 9.15.6755 under solver slot S. Use fresh output paths. The first command reproduces the tail arm, the second uses the startup-focused proposal, and the third starts the scheduling neighborhoods from the original complete hint.

```sh
export PYTHONPATH=.
model=docs/research/native-proof-strength/native-control.pb.gz
study=docs/research/native-incumbent-repair/study.py

python -m scripts.build_slot run --slot S --who native-tail-repair --minutes 9 \
  --purpose 'Retiming proposal and full hint repair' -- \
  python "$study" "$model" --out /tmp/native-tail-repair \
  --seam 882 --around-parent --proposal-budget 1 --budget 4 --backstop 280

python -m scripts.build_slot run --slot S --who native-startup-repair --minutes 7 \
  --purpose 'Startup retiming proposal and full hint repair' -- \
  python "$study" "$model" --out /tmp/native-startup-repair \
  --focus-before 36 --proposal-budget 1.2 --budget 4 --backstop 150

python "$study" "$model" --out /tmp/native-startup-windows \
  --focus-before 36 --window-audit --proposal-budget 0 --proposal-only

python -m scripts.build_slot run --slot S --who native-scheduling-lns --minutes 5 \
  --purpose 'Scheduling LNS from the original native incumbent' -- \
  python "$study" "$model" --out /tmp/native-scheduling-lns --arm lns --budget 4 --backstop 180

python -m scripts.build_slot run --slot S --who native-alternate-encodings --minutes 9 \
  --purpose 'Open the startup encodings and test a full native hint' -- \
  python "$study" "$model" --out /tmp/native-alternate-encodings --focus-before 36 \
  --proposal-budget 0 --open-window-encodings --open-budget 2 --budget 4 --backstop 170
```

Add `--prefer-alu-constants` with a fresh output path to test the three ALU hints with the same budgets.

When both clock completion and alternate encodings are requested, the driver runs both stages. The encoding stage uses the projected clocks and original mode hints. If the current clock audit has no overloaded windows, the driver selects encoding controls from the archived startup audit for the same source digest. A verified encoding completion takes precedence as the full optimizer's hint, followed by a verified clock completion and then the partial encoding hint.
