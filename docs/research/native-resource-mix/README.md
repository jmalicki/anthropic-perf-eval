# Exact engine demand in the native proof model

The full [native control export](../native-proof-strength/native-control.pb.gz) admits the minimum 52,655 arithmetic lanes at its verified 883-cycle hint. Its exact workload formulas still permit that same instruction mix at a cap of 882. Integer scheduling of each engine separately, using the tightened issue windows under the hint's encoding choices, also admits the mix. The remaining gap involves dependencies between issue clocks or joint endpoint placement.

## Exact aggregate rows

The extractor checks every engine cumulative for unit demand and unit issue length. It proves every issue starts at or after zero and before makespan whenever that interval is present. The upper-bound proof propagates inequalities of the form `clock <= makespan - lag` through ordinary differences and complementary guards. For the 67 optional shared subtracts, the model says an active subtract has at least one consumer using FMA. Every such choice separately supplies the needed precedence into its consumer. This proves the count rows for the entire original export, without fixing the encoding or imposing any makespan cap.

Let S count vector-to-scalar shifts. Let F count FMA select encodings and C count active shared subtracts. Let A count the thirty binary constant-site choices that use FLOW. For the three ternary sites let T₀, T₁ and T₂ count respectively the LOAD, FLOW and ALU arms.

| Engine | Exact issue count | Capacity per cycle |
| --- | --- | ---: |
| ALU | `3239 + 8S + T₂` | 12 |
| VALU | `6177 - S + F + C` | 6 |
| FLOW | `849 + A + T₁ - F` | 1 |
| LOAD | `1664 - A + T₀` | 2 |
| STORE | `95` | 2 |

In particular, the exported named ALU and FLOW capacity rows omit the three ternary contributions. The exact engine rows keep every choice, including those alternatives. Combining ALU and eight times VALU cancels S and gives `52655 + T₂ + 8(F + C)`. The verified hint has F = C = T₂ = 0. At H = 882 the exact global integer shift bounds are `885 + F + C <= S <= floor((7345 - T₂) / 8)`. These bounds still allow the hint's 904 shifts.

## Fixed-mix integer projection

Fix every issue guard as in the verified 883 hint. Activate its guarded precedence rows and close the bounds before extracting windows. Within each engine, schedule all active unit issues independently by earliest deadline and check every issue and capacity. A separate two-dimensional sum counts the windows that contain more compulsory tasks than integer slots. An EDF witness on each engine satisfies all individual engine window demand inequalities simultaneously for this same encoding assignment.

| Engine | Active issues | Slots at H882 | H882 overfull windows |
| --- | ---: | ---: | ---: |
| ALU | 10,471 | 10,584 | 0 |
| VALU | 5,273 | 5,292 | 0 |
| FLOW | 861 | 882 | 0 |
| LOAD | 1,655 | 1,764 | 0 |
| STORE | 95 | 1,764 | 0 |

All five witnesses also exist at H881, a horizon independently excluded by coupled launch and drain constraints. At H880 this fixed mix does fail the projection. VALU must place 5,272 issues in ticks [1, 879), which have 5,268 slots.

This result rules out deriving 54 more lane-equivalents at H882 solely by mixing or rounding the exact aggregate rows and contiguous compulsory engine-window rows from these clock bounds. The projection does lose relationships between the chosen times of different issues, including cross-engine precedence and the need to align work with the same physical store dates. Its witnesses therefore establish only feasibility of the stated relaxation.

## Reproduce

Run from the repository root with the project Python environment.

```sh
study=docs/research/native-resource-mix
source=docs/research/native-proof-strength/native-control.pb.gz
python "$study/project.py" "$source" --selected-bounds --horizon 882
python "$study/project.py" "$source" --selected-bounds --horizon 881
python "$study/project.py" "$source" --selected-bounds --horizon 880
python "$study/project.py" "$source" --write-strengthened exact-engine-rows.pb
```

The output file adds five count inequalities to the original model and keeps its objective, horizon and choices. The staged horizon affects only the separate EDF diagnostic. The [receipt](receipt.json) records the original proto hash, the strengthened proto hash, and the checked integer-window witness digests. No CP-SAT search budget was needed.
