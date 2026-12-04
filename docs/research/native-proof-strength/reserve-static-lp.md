# Shared-clock startup LP on the independent reserve export

The reserve build changes original address site `r3.g0` from form `a` to form `b`. The checker authenticates the original protobuf against both the pinned reserve digest and the transfer receipt. The complete source hint replays at 884 cycles, with 902 shifts and the first mandatory LOAD at tick zero. [Reserve source and compiler replay](transfer-service.md)

The source arithmetic cumulatives give an exact affine workload of `52647 + 8K + A`, where `K` counts the 323 optional VALU guards and `A` counts three optional ALU guards. The source proof excludes these extra issues from the terminal window. The three-tick drain contributes at most 64 lane units. The archived 76-lane startup proof yields the reserve-specific total extra-work restriction `8K + A ≤ 60M − 52867`. The checker pins the transfer receipt to the exact bytes from its independent repository revision and checks that its native source digest matches the input. [Versioned reserve startup certificate](https://github.com/jmalicki/anthropic-perf-eval/blob/4a6e320d1a14502a233f5eeade95e29cab3af8da/docs/research/native-proof-strength/transfer-service-receipt.json)

For the five-tick branch, net service is the actual weighted work in the first five ticks minus the full selected extra work `8K + A`. At `M=882` the necessary net service is

```text
52647 − 60 × (882 − 5 − 3) − 64 = 143.
```

The `M≤882, c1≥3` projection imposes the proved extra-work limit 53. It rebuilds source issue families and audits each shared-clock equality against the reserve's actual mode and window clauses. The corresponding 884 control uses the original LOAD date and extra-work limit 173. Its complete original hint restricts to a checked integer projection point giving 128 net lanes against a requirement of 23. Both the local-channel and shared-clock versions accept that point.

## Exact reserve results

The reserve and primary projections have the same number of Boolean coordinates. Matching threshold, mode and issue coordinates by source role associates 1,593 of the 1,743 variables. The archived primary integer bit sequence was also tried directly in reserve coordinate order. An exact check of every reserve row accepts that candidate in both arms at **146**, above the reserve requirement of 143. This establishes an integral point in the strengthened reserve projection. Native reserve feasibility at 882 remains unresolved. [Integral point and exact LP certificates](reserve-static-lp.json.gz)

Rechecking the earlier rational candidates and row multipliers on the reserve gives the following bounds on its static LP optima. The two LP arms use the same reserve input and branch conditions.

| Reserve LP | Verified rational point | Verified upper bound |
| --- | ---: | ---: |
| Local issue channels | 61543/369 | 7364/41 |
| Local channels with shared-clock rows | 150 | 165 |

The candidate points are checked against the actual reserve rows. For the upper bounds each primary multiplier is assigned to a reserve row with exactly the same normalized coefficients and right-hand side. A box residual covers the reserve objective coefficients left after subtracting the weighted rows. Every nonzero primary row signature matched. The shared-clock upper bound 165 is below the local feasible value 61543/369, so the equalities reduce the reserve LP optimum by at least 658/369. In the primary export the same type of equalities proves a static bound below its 151-lane requirement. [Primary shared-clock study](startup-shared-clock-lp.md)

## Reproduce

Use the authenticated reserve input from the [native export recipe](transfer-service.md). Rebuilding and checking the receipt uses exact arithmetic and no optimizer invocation.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/reserve_static_lp_cases.py"
python "$study/reserve_static_lp.py" "$reserve" "$study/reserve-static-lp.json.gz" --check
```
