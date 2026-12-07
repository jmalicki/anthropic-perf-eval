# Can stored successor pointers reach 860 on the banked 887 program?

A round-five store route that retains the round-three packet address and the next two branch bits has a floor of **861 cycles** on this program. Even if all 64 shallow lookups and all 32 round-five addresses cost zero instructions, 51,536 arithmetic lanes still need both an earlier producer and a later consumer. At 860 cycles only 858 interior ticks are available. Their capacity is 51,480 lanes. The route is short by 56 before paying for storing or reloading a pointer. This proof keeps the remaining physical instructions and their true operands, with arithmetic capacity pooled across scalar and vector units. The existing 887 schedule and its full native scheduling proof are [recorded separately](README.md).

## Which inputs the store route consumes

The reference 861 carries a selected pointer to two consumers. On the banked 887 input we bound a similar routing choice by tracing all eight lanes of each original address. The two predicates in the round-five recurrence are the low hash bits from rounds three and four. The row input is the address that actually issued the corresponding round-three gather. In the round-nine recurrence the two predicates come from rounds seven and eight. The experiment grants every replacement a free supply of correctly valued pointer fields and charges the specified existing producers for selecting a result. Round-nine suppliers are granted their row identity. Setup, storage, reloads, address-port occupancy and scratch placement for the new route cost zero in these bounds. [Reference pointer trace](../reference-pointer-supply/README.md) · [Initial free-result experiment](README.md#which-program-choices-matter-for-860)

| Address results replaced in all 32 groups of each named round | Existing inputs required for the replacements | Arithmetic lanes retained | Lower bound from the busiest interval |
|---|---|---:|---:|
| R5 | None | 50,972 | 852 |
| R5 | Both branch bits | 51,228 | 856 |
| R5 | Both bits and R3 packet address | 51,544 | **861** |
| R9 | Both branch bits | 51,835 | **866** |
| R5 and R9 | Both pairs of branch bits | 50,972 | 852 |
| R5 and R9 | Both pairs and the R3 packet address | 51,288 | 857 |

Every row grants the same 64 shallow lookup, child-selection and root-XOR results for free once their respective original dynamic inputs are available. On R5 the earlier predicate was already live. Retaining the later one charges 40 scalar ANDs and 27 vector ANDs, or 256 lanes. Keeping the previous packet address charges another 316 arithmetic lanes. A table indexed directly from earlier path bits could use a different row representation. That possibility is outside the 861-cycle exclusion.

## Minimum coverage for a joint transformation

Keep the actual R3 packet address and both pairs of predicates. At 860 cycles CP-SAT proves the following necessary counts using just the 858 interior ticks. Each optimum has a witness checked by rebuilding the selected instruction graph. The witness passes this individual capacity test. Its replacement instructions, memory accesses and schedule would still need to fit.

| Cohort available for free throughout | Minimum additional changed groups | Arithmetic lanes in the witness's interior |
|---|---:|---:|
| All 32 R9 groups | 22 R5 groups | 51,475 |
| All 32 R5 groups | 7 R9 groups | 51,480 |
| Neither cohort preselected | 39 groups in total | 51,480 |

One minimum-total witness changes all 32 R5 groups and seven R9 groups. At that threshold there is no space for another arithmetic lane between the first and last ticks. Across the whole program, charging as little as eight unshared arithmetic lanes per changed group makes the joint route retaining the R3 address infeasible, even before applying issue windows. Sharing an address producer across groups or replacing another live computation changes these conditions. [Group identities, deterministic solve measurements and work counts](pointer-inputs.json)

## How many additional STORE issues can fit?

The banked source already uses 1,279 STORE issues. Two store ports over 860 ticks provide 1,720 issues, leaving **441** while all existing stores remain. If both rounds pay the same unshared price for every changed group, the 39-group minimum limits a uniform integer price to 11 STORE issues per group (441 ÷ 39 ≈ 11.31). Eight each leaves 129 issues. Twelve each exceeds capacity by 27. These are conditions for fitting the port, before counting reloads and address calculations.

The tested four-pointer implementations cost 24 stores per eight-lane group for the paired wide route and 32 for the scalar route. Applying them only at the minimum 22 R5 groups already requires 528 or 704 additional stores, even when R9 routing is free. At 860 that exceeds the available STORE issues by **87 or 263**. A fused route that reuses an existing write, or a transformed layout that retires old writes, changes this calculation. A store carrying useful data to two rounds also has to be charged only once. [Paired physical stores](https://github.com/jmalicki/anthropic-perf-eval/pull/825) · [Full scalar route](https://github.com/jmalicki/anthropic-perf-eval/pull/855)

## Checking the bound

The analysis binds the physical lane versions read by every retained predicate, including scalarized vector subtractions. A free result can be delivered independently per lane at zero latency once its named inputs are available. The checker processes the original physical issues in topological order and verifies that each proposed dependency exists even after earlier free ports have been contracted. This also permits comparison with a subset that keeps any of the original implementations. The reusable [word-dependency projection](../../../solver/live_work.py) takes a topologically ordered graph and named output words, so the same check can be used for other compiler transformations. Every existing STORE remains required. The analysis drops scratch hazards, memory ordering and resource limits on the replacements.

For a trial cohort the checker retains the original instructions reachable from its charged inputs and outputs. A surviving true operand requires a previous issue tick. Per-instruction earliest dates and required trailing ticks therefore identify work that fits only inside an interval. For the group minimum, a conditional instruction with an unconditionally retained operand needs an earlier tick whenever it issues. A conditional instruction required by a surviving reader needs a later tick. Shared ancestors count once. The exact solver minimizes changed groups under that necessary inequality. The verifier rebuilds the witness independently and counts its interior arithmetic directly from the physical edges. Each solve uses one worker, seed zero and a two-unit deterministic budget.

Generate the ordinary compiler's combined input as in the [887 reproduction instructions](README.md#reproduce), then run the following command in the repository solver slot with its normal Python environment.

```sh
PYTHONPATH=. python docs/research/parallel-mux-service/pointer_inputs.py "$OUT/combined" "$OUT/pointer-inputs.json"
```
