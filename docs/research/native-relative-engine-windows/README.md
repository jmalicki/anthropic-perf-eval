# Absolute release and makespan-relative engine windows

The [native export](../native-proof-strength/native-control.pb.gz) uses unit issue intervals. If a collection of events has issue clocks at least R and at most `M − D` when present, their active count is at most `cap × max(0, M − D − R + 1)`. This applies to the actual original presence literals, including negative ones. In an unrestricted model with an unproved positive window width, the emitter reifies the width test and enforces zero selected events in the empty-window case.

The [audit](audit.py) propagates absolute releases and symbolic tails separately from the original difference graph. For symbolic tails it anchors the lower bound of `−M` at zero, so a propagated value d at `−clock` certifies `clock <= M − d`. The method directly verifies 256 unconditional select aliases and extracts 1,280 source inequalities of the form `x − y >= lag + bit`. It adds their weaker bound for every mode and their stronger bound under the original FMA bit. If an active shared subtract has multiple possible consumers, it uses a tail that holds in every consumer case. The optional emitted model keeps its unrestricted objective and encodings.

## Full native windows

| Engine | R | D | Count in verified 883 choice mix | Slots at M882 |
| --- | ---: | ---: | ---: | ---: |
| FLOW | 0 | 11 | 861 | 872 |
| LOAD | 0 | 22 | 1,655 | 1,722 |
| ALU | 1 | 2 | 10,471 | 10,560 |
| ALU | 2 | 2 | 10,460 | 10,548 |
| VALU | 1 | 2 | 5,272 | 5,280 |

The FLOW window contains **all 882 potential FLOW intervals**. Without the ternary lag extraction the strongest scanned all-choice FLOW window only excludes the final tick. The strengthened proof excludes the final ten ticks from FLOW starts. With A binary constant encodings choosing FLOW, T₁ ternary sites choosing FLOW and F FMA select encodings, it gives `849 + A + T₁ − F <= M − 10`. At H882 this is `F >= A + T₁ − 23`. With the hint choices, the window is short of being binding by 11 slots. The LOAD window has 55 slots of slack even when every potential LOAD interval is counted.

One limiting FLOW issue is `c11323`. After collapsing zero-lag completion edges, its unit-lag chain is `c11323 → c11324 → c11643 → c11675 → c11677 → c11771 → c11773 → c11867 → c11899 → c11932 → c11995 → makespan`. The [window receipt](window-receipt.json) records the unrestricted proto hash and aggregate results of all 512 mode probes.

An exhaustive all-window scan under each of the two values of each FMA selector tests 512 conditional FLOW projections. The additional selected-mode propagation increases some window counts by as many as four issues. It produces no newly overfull window beyond the common FLOW count cut, and excludes no individual mode. These are necessary interval projections. Their feasibility for the 883 choice profile does not imply an 882 schedule.

## Coupling with the startup proof

The [startup certificate](../native-proof-strength/startup-compare-receipt.json) bounds the total of FMA selects and active shared subtracts by five under the same H882 cutoff. The exact producer partition gives at most four FMA selects. Combining that bound with the FLOW inequality gives `A + T₁ <= 27`. Of the 170 integer count pairs in the elementary rectangle `0 <= A + T₁ <= 33`, `0 <= F <= 4`, the combined inequality removes 40. The remaining count pairs are only necessary possibilities.

If `A + T₁ = 27`, then F is four. The startup budget permits only one active subtract, and the original producer disjunctions require at least one. All four choices must therefore come from the same producer. A singleton producer cannot supply four consumers, leaving exactly one active producer from the three 64-consumer groups. At most `3 × binomial(64, 4) = 1,906,128` FMA subsets remain at that boundary.

## Measured propagation and proof effort

At H882 with no mode fixed, CP-SAT Lab reports `A + T₁` tightening from [0, 33] to [0, 27] at the root. The three other projected marginals are unchanged. At the boundary the projected counts are as follows.

| Count with A + T₁ fixed to 27 | Startup model | Coupled model |
| --- | --- | --- |
| FMA select encodings | [0, 4] | [4, 4] |
| Active subtracts | [0, 2] | [1, 1] |
| Active large groups | [0, 3] | [1, 1] |

The ordinary root probe consumes 0.200809 versus 0.202621 deterministic units. The boundary probe consumes 0.200808 versus 0.284516. Both probes stop at the configured propagation stage. In the separate unrestricted matched solve, both models return incumbent 883 and lower bound 882, with 8,506 branches and zero conflicts. The baseline consumes 4.002109 deterministic units and the candidate 4.006264. The stronger observed domains do not settle H882. [Exact paired receipts](coupling-receipt.json)

## Reproduce

Use the project Python environment. The five added resource rows can be exported independently from the cutoff-specific comparison.

```sh
study=docs/research/native-relative-engine-windows
source=docs/research/native-proof-strength/native-control.pb.gz
PYTHONPATH=packages/cpsat_lab:. python "$study/check.py"
PYTHONPATH=packages/cpsat_lab:. python "$study/audit.py" "$source" --probe --write-model relative.pb
PYTHONPATH=packages/cpsat_lab:. python "$study/compare.py" "$source" --budget 4 --root-budget 4
```

The small test covers negative guards and the empty-window case on both sides of the threshold. The matched comparison uses the exact prior startup model as the common base, verifies its digest, adds the same named count variables to both arms and checks the fixed 883 hint. The candidate adds the unrestricted FLOW row and the H882-guarded count and equality consequences.
