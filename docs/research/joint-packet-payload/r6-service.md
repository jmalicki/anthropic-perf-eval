# Endpoint service for the three R6 payload arms

The exact R6 XOR-choice model has a checked **886-cycle** schedule and a proved **885-cycle lower bound**. The proof leaves the original choice and clock assignments open. [Reproduction and measurements](r6-service-receipt.json) · [Earlier R7 endpoint certificate](service-floor.md)

The guarded native source was generated at `47d97be8` with the optional mux overlay `8a6691a1`. The proof is based on their byte-exact exported model, SHA-256 `71e69940e47d01069011fdbfe1fb632405f355cf49db574a1e6687401a17e28f`. Its 73,135 variables and 403,849 constraints are unchanged in the source arm of the comparison. The supplied direct-register assignment has SHA-256 `2dc4f6ed6d06a97fa5009a62625353aa0808ac0812cc14a708331bb3450cc97f` and passes all original native rows.

## Checking all three arms

The earlier endpoint estimate by itself leaves 884 unresolved. Its launch calculation permits the mode-2 `c12842` vector subtraction at clock zero because the raw input edges have compound `alt_0_2` and `alt_present` guards. The Boolean rows require the corresponding original XORs in that case. Once those implications are proved, the subtraction has release at least **79**.

The proof partitions the original unconditional exactly-one row. Each case propagates source Boolean clauses and small Boolean linear rows, retains the resource members that are active in that branch and derives the clock lags whose guards follow from the case. Unit work from retained mandatory XORs and active optional XORs is counted from the same ALU/VALU resources. Any unresolved presence remains optional. No operation clock is fixed.

| R6 arm | Minimum arithmetic work | Work after crediting the final three ticks | After crediting startup | Margin over capacity at 884 |
| --- | ---: | ---: | ---: | ---: |
| Packed XOR and VSELECT | 52,859 | 52,783 | 52,692 | 12 |
| Scalar selects and vector XOR | 52,851 | 52,775 | 52,684 | 4 |
| Packed XOR, subtraction and FMA | 52,875 | 52,799 | 52,708 | 28 |

The guarded startup proof allows 75 compulsory lanes and 16 other eligible lanes in the first three ticks in each case. After excluding both endpoint windows, a schedule at 884 has 52,680 arithmetic slots. All three cases violate that capacity.

The independent presence control enumerates 256 assignments per arm and compares each against the original and specialized model. It exercises repeated guards, original Boolean implications and an inactive optional issue. The specialized direct-arm model also accepts the complete native 886 assignment.

## Matched native search

| Native model | Incumbent | Lower bound | Deterministic units |
| --- | ---: | ---: | ---: |
| Original | 886 | 883 | 2.000548 |
| One added makespan floor | 886 | 885 | 2.000548 |

Both runs return the identical complete 886 coordinate vector. A separate direct-arm test at 885 combined the guarded six-tick launch with three ticks of STORE drain. That necessary projection returned UNKNOWN at both two and twelve requested deterministic units. A separate exact native test fixed only makespan at 885, with the 886 assignment used as a repair hint. It returned UNKNOWN at 4.779730 consumed deterministic units, leaving 885 open.

## Reproduction

Use the R6 study's exact `full.pb` and complete `solution.json`. Run the capacity and native solves under the repository's S slot.

```sh
study=docs/research/joint-packet-payload
export PYTHONPATH=packages/cpsat_lab:.
python "$study/choice_service_control.py"
python "$study/compare_service.py" "$MODEL" "$ASSIGNMENT" --partition --target 884 --budget 2
```
