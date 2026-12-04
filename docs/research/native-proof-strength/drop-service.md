# Drop-aware service for the graded 882-cycle model

The [served overload model](../native-overload-drops/README.md) minimizes 20 Boolean drops on the full native schedule. The [service postpass](drop_service.py) first reconstructs that exact served model and checks its digest. Both comparison arms keep that objective, original clocks and mode choices, and the full 20-drop assignment. The candidate adds six drop-aware service rows. The original 882 feasibility test still corresponds to cost zero.

## Source and endpoint checks

The source audit checks that only the selected interval references in the ALU and VALU cumulatives change. All other original constraints, all original variables, resource capacities, demands, and original issue clocks remain present. Every selected arithmetic clone has the original unit interval geometry. The original interval remains in the model with its source timing and presence literals, including when its cumulative occurrence is dropped.

All 14 selected ALUs and six selected VALUs belong to the compulsory workload. The H882 closure bounds their issue dates below by tick 171. The relative closure places them at least 17 ticks before the actual makespan in every case. Both closures use retained timing constraints and signed mode guards. Thus a droppable interval can issue only in the middle `[14,M−3)`; the guarded relaxation of its cumulative occurrence cannot increase startup or terminal service. The width-three and width-four startup projections use the same active engine capacity within their windows. The tail proof uses retained timing, mode guards and STORE capacity, with no capacity-derived broadcast exclusions. [Native endpoint certificate](global-service.md) · [Exact terminal source audit](exact-terminal-shifts.md)

## Service with explicit drop credit

Let `M` be makespan, `S` the original shift count, `K` the count of the 323 original optional vector choices, `K₁₄` the count among choices whose issues have a proved release of at least 14 and a deadline before the terminal window, `P₁₄` the weighted compulsory work issuing before tick 14, and `V₁₄` its compulsory vector count. Let `C` be the number of opportunities linked to actual terminal STORE dates, and `X` the number shifted among those opportunities. Terminal compulsory ALUs are at most `8X` and terminal compulsory VALUs are at most `C−X`. Let `Dₐ` and `Dᵥ` count dropped ALU and VALU issues. The model keeps the original Boolean sum as the objective, `Dₐ + Dᵥ`.

The compulsory ALU and VALU demands are `3239 + 8S` and `6177 − S`. The width-14 rows also count the `K₁₄` optional VALUs certified to lie entirely in that middle. Three optional guards have proved release 4 and so are omitted from `K₁₄`. The shorter width-three and width-four rows can charge all 323 options because their issues are certified to lie in `[4,M−3)`. With the drops all in the middle, the width-14 capacities give

```text
3239 + 8S ≤ (P₁₄ − 8V₁₄) + 12(M − 17) + 8X + Dₐ
6177 − S + K₁₄ ≤ V₁₄ + 6(M − 17) + C − X + Dᵥ.
```

Their weighted sum gives the width-14 weighted row, with one lane of credit for an ALU drop and eight lanes for a VALU drop. At most six VALU drops can contribute those seven extra lanes each, so a separate row exposes the lower bound directly on the unit-cost drop counter. The two additional rows use the certified startup ceilings of 74 compulsory lanes in ticks 0–2 and 14 compulsory vectors in ticks 0–3. Every drop contributes only the missing middle service of its own engine.

The archived seed uses `S=904, K=0, P₁₄=638, V₁₄=69`. This fixes `K₁₄=0` as well. At this mix the weighted width-14 row requires at least 53 dropped lanes because `C ≤ 8`. The separate vector row requires `Dᵥ ≥ 14−C+X`. Only six vector intervals can be dropped, so the seed mix forces all six, `C=8`, and `X=0`. The scalar row then requires at least five ALU drops. The resulting lower bound of 11 applies to the fixed seed mix with all actual store dates and individual modes free. The four-tick vector row also gives `Dᵥ ≥ 905 + K − S` for any schedule with `M ≤ 882`, so the 904-shift tier needs at least one drop even without fixing the startup counts. The six available VALU drops also force the 904-shift tier to use all 882 cycles. The width-three weighted row gives `Dₐ + 8Dᵥ ≥ 8K − 43` at H882, so choosing six or more optional VALUs also requires some dropped work.

## Matched root results

Both models use the same served drop encoding, exact counters, source witness, seed zero, and four deterministic units per root arm. Every root run returned `UNKNOWN` with zero branches at the requested stop. [Construction and domain reports](drop-service-roots.json.gz)

| Fixed aggregates | Reported cost range, reference → candidate | Reference deterministic units | Candidate deterministic units |
| --- | --- | ---: | ---: |
| Seed mix `S=904, K=0, P₁₄=638, V₁₄=69` | 0–20 → 11–20 | 0.583740 | 0.403982 |
| Only `S=904` | 0–20 → 1–20 | 0.667958 | 0.452116 |
| Free mix | 0–20 → 0–20 | 0.668096 | 0.668755 |

The seed-mix candidate fixed all six VALU drop bits and reported at least five ALU drops. Fixing only the shift total left each drop bit individually free. The free-mix root raised the reported makespan lower bound from 880 to 881, the shift lower bound from 885 to 899, and the startup lower bounds from zero to 629 weighted lanes and 55 compulsory vectors. The upper bounds on full optional vector choices and width-14 middle choices narrowed from 36 and 33 to 13 each. The unrestricted drop lower bound remained zero.

## Unrestricted optimization

At four deterministic units per arm, both corrected models returned `FEASIBLE` at cost 20 and replayed the same complete assignment as the original 20-drop seed. The reference consumed 4.000836 deterministic units with 8,654 branches. The service model consumed 4.000421 with 8,586 branches. Neither recorded conflicts or LP iterations. The solver-reported bound moved from −6 to zero, which is also the lower bound implied by the nonnegative objective. Native 882-cycle feasibility remains unresolved. [Paired optimization receipt](drop-service-optimization.json)

## Reproduce

The root diagnostics compare the archived seed mix, the 904-shift tier, and the completely free mix. The optimization comparison leaves the mix free, keeps the complete seed hint, and uses equal deterministic budgets. Any solver incumbent is replayed against every augmented row before it is saved.

```sh
run=$(mktemp -d)
study=docs/research/native-proof-strength
drops=docs/research/native-overload-drops
PYTHONPATH=packages/cpsat_lab:. python "$study/drop_service_cases.py"
python scripts/build_slot.py run --slot S --who native-drop-service \
  --purpose 'Compare drop-aware service on the native graded model' --minutes 12 -- \
  env PYTHONPATH=packages/cpsat_lab:. python "$study/drop_service.py" \
  "$study/native-control.pb.gz" "$drops/witness.json.gz" "$run/paired" --root --optimize --budget 4
```
