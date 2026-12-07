# The native 887-cycle interval relaxation

This follow-up uses the [one-bank native protobuf](receipt.json) with SHA-256 `dd1bc42eec73d567ebc97eb1f2e2894837d37ab58fb8fa59cc66a51b7068ed4a`. It uses the endpoint service premises for this exact source at H887. The balanced and compulsory arithmetic is bounded by 75 lanes in ticks 0–2, by 60 per tick in ticks 3–883, and by 48, 16 and 0 in ticks 884–886. The checker takes those endpoint premises as given.

The source has 3,167 compulsory ALU issues and 2,304 compulsory VALU issues. Each of its 3,925 balanced shift choices contributes either one VALU issue or eight ALU issues. Together these tasks charge 52,999 lanes, equal to the entire endpoint volume at H887. Every middle tick must therefore use all 12 ALU and all 6 VALU slots for that work. Under this premise, 324 optional select-FMA issues and 135 optional shared-subtract issues are forbidden because their activated source windows lie entirely inside those saturated ticks. The 16 remaining unbalanced arithmetic intervals are ALU constant derivation forms that can issue only in ticks 1–2 under saturation. This reasoning applies to the native source model with its original encoding choices.

Pure arithmetic granularity requires an initial ALU total in {3, 11, 19, 27, 35}. Each of the last two arithmetic ticks can contribute either 0 or 8 ALU issues. With `A` the initial ALU total and `B` the drain's ALU total, the exact number of selected shift encodings is

```text
(12 × 881 + A + B − 3167) / 8 = 926 + (A − 3 + B) / 8.
```

This gives 926–932 shifts from the endpoint premises alone. Separate startup dependency checks can remove the extreme initial totals, reducing the interval to 927–931.

## Independent engine matching remains feasible

The [witness](h887-interval-witness.json) supplies a concrete legal Boolean menu with 928 selected shifts and all 459 listed VALU modes off. In source Boolean index order, it stores one bit per variable whose domain is `[0, 1]`, with the earliest index in the least significant bit of each byte. The checker needs only the pinned source model and that menu. It verifies the original Boolean rows and substitutes the menu into the original timing rows before propagating individual issue windows. No issue dates are fixed from a donor.

| Ticks | ALU slots used per tick | VALU slots used per tick |
| --- | --- | --- |
| 0–2 | 8, 2, 9 | 0, 1, 6 |
| 3–883 | 12 | 6 |
| 884–886 | 0, 0, 0 | 6, 2, 0 |

Earliest-deadline matching assigns every active issue to a slot within its propagated window. A separate check verifies each matched date, all five engine capacities, and exact arithmetic service. The resulting match covers 10,591 ALU, 5,301 VALU, 860 FLOW, 1,672 LOAD and 1,279 STORE issues. The surviving encoding menu and profiles show that individual window capacity, even with exact mixed-engine saturation, cannot by itself exclude H887. The matching drops timing relationships between issue clocks after propagating their individual bounds. It is a relaxation witness only. An executable 887-cycle result would still have to satisfy those coupled native constraints and physical lowering.

After creating the baseline model using the [main study instructions](README.md), run from the study repo root.

```sh
PYTHONPATH=.:packages/cpsat_lab:docs/research/native-proof-strength \
  uv run --locked python docs/research/native-two-sided-windows/granularity.py "$run/baseline/model.pb"
```
