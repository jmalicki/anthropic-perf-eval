# Prepare native calendar hints through timing auxiliaries

On the archived [height-7, 64-item, seven-round compiler export](../late-bit-affine-join/README.md), priority preparation improves the raw, fixed-original and open incumbents from 134 to 129 at a configured budget of three deterministic units. The all-alternate arm finds a 133-cycle incumbent with preparation. Its paired baseline exhausts the budget with status `UNKNOWN`. The objective bounds stay the same.

| Native model | Baseline incumbent | Prepared incumbent | Bound, both | Deterministic units, baseline / prepared |
|---|---:|---:|---:|---:|
| Raw export without offers | 134 | 129 | 117 | 3.000489 / 3.000348 |
| Offered, original choices fixed | 134 | 129 | 116 | 3.000691 / 3.000515 |
| Offered, alternate choices fixed | — | 133 | 116 | 3.008810 / 3.000539 |
| Offered, choices open | 134 | 129 | 116 | 3.000626 / 3.000947 |

Each fixed model adds only one selected-literal equality per original exactly-one row. The open optimizer keeps all seven choices. Open preparation checks both endpoint calendars and uses the better completed hint. All comparisons use OR-Tools 9.15.6755, one worker, seed 0, and linearization level 2. The prepared optimizer gets the remaining budget after both completion solves, where applicable. The table records consumed deterministic time, including solver overshoot. Completion proves feasibility of the fixed private calendar. The prepared optimization runs all report `FEASIBLE`.

The constructor ranks ready issues using the old hint and remaining precedence length. A backward and forward pass gives each priority order a second calendar. On a guarded path, it uses only the guards with known values and contracts scalar timing variables between adjacent resource clocks. A zero-lag path through an equal auxiliary can return to its owning clock without constraining it. The shortest proposal that fits every issue's source domain, including any holes, is checked by fixing dates and live presence bits on a private full model. Scratch constraints and all omitted dependencies apply there. A proposal outside the source domains or an objective cap below the source domain can return `OUT_OF_DOMAIN` without a completion solve. On failure, the function returns the original optimizer bytes and no assignment. On success it only replaces the optimizer's solution hint.

## Native completion controls

| Source | Resource clocks | Completed objective | Deterministic units used |
|---|---:|---:|---:|
| Three rounds, stock | 193 | 55 | 0.00000054 |
| Five rounds, reduced | 492 | 90 | 0.00000124 |
| Full 16 rounds | 18,355 | 883 | 0.01726260 |

Each control configured a quarter of a deterministic unit for completion. The five-round and full graphs include 177 and 2,912 zero-lag paths back to an issue clock, respectively. The broad controls check completed native model assignments. Physical replay here covers the separate seven-round 129- and 133-cycle assignments.

The archived assignments were lowered against exactly the offered protobuf. Their physical tapes run in 129 and 133 cycles on seeds 123 and 9241 on both benchmark header layouts. Symbolic stored-word verification against the respective native SSA passed on both headers with zero initial indices. The 129-cycle original-mode assignment also matches the open arm's incumbent byte for byte. [Assignments](assignments.json.gz) · [Physical replay receipts](physical.jsonl) · [Paired solver receipts](matched.jsonl) · [Completion controls](controls.jsonl)

## Reproduce

Run under the configured solver lease from the repository root with the project Python environment.

```sh
export PYTHONPATH=packages/cpsat_lab:.
study=docs/research/native-calendar-hints
python "$study/compare.py" --arm all --budget 3
python "$study/controls.py"
python -m unittest discover -s packages/cpsat_lab/tests -p priority_hint_cases.py
```

To lower the archived original and alternate assignments, use the [native replay instructions](../late-bit-affine-join/README.md#reproduce) with `--offer` for both. Unpack `open.pb.gz` as `model.pb` and the chosen value in `assignments.json.gz` as `solution.json` in each fresh replay directory. The native lowering and verification recorded here use the reduced compiler plan and replay entry point from that study.
