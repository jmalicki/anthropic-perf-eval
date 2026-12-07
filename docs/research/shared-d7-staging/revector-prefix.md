# Arithmetic packing and startup on the granted R7 tapes

The two [granted R7 tapes](sparse-splats.md) have 10,446 ALU issues and 5,143 VALU issues. Each uses 51,590 arithmetic lanes. They grant all 32 correct R7 vectors and the existing supplier retirement. The certificate applies to those instruction sequences and operand dependencies under that grant.

Each tape contains 38 disjoint original-bundle octets. There are 22 XOR, 15 right-shift and one AND. The destination and both operands are consecutive in lane order. All eight scalar operations and their vector encoding read the same pre-bundle scratch words and write the same results. Fusing 16 octets would bring the engine counts to 10,318 ALU and 5,159 VALU, within the 860-cycle limits of 10,320 and 5,160. Fusing 17 would use 10,310 ALU and 5,160 VALU. Fusing 15 leaves 10,326 ALU issues.

Only two octets have a free VALU slot at their original tick. Replacing just those two, with every other issue still at its original tick, leaves 10,430 ALU issues. Counting those issues alone requires 870 cycles. Allowing the 38 octets to move makes the whole-calendar engine counts compatible with 860. The startup dependency below still excludes 860.

## Prefix certificate

Two independent passes recover the source operand versions. Both treat an unwritten scratch word as an initial-zero live-in. They treat the 32 exact R7 grants as writes after the corresponding source bundles, so each consumer receives the intended grant. The lower-bound model then drops all ordinary source dates, all memory ordering, and all scratch write-after-read and write-after-write edges. Grants carry zero resource charge and zero write-to-read latency. The model can make their values available before the first issue.

The remaining read-after-write graph has 47,826 edges for the literal tape and 47,858 for the 32-relay tape. Both give the same arithmetic releases. Only 8 weighted lanes can issue at tick 0, and 115 and 34 first become ready at ticks 1 and 2, respectively. At most 128 can physically issue before tick 3 because the last two ticks have room for 60 lanes each. Giving all arithmetic lanes access to a shared capacity of 60 per tick still produces these conflicts.

| Target horizon | Counted ticks | Required lanes | Available lanes | Shortfall |
| ---: | --- | ---: | ---: | ---: |
| 859 | 0–858 | 51,590 | 51,540 | 50 |
| 859 | 1–858 | 51,582 | 51,480 | 102 |
| 859 | 3–858 | 51,433 | 51,360 | 73 |
| 860 | 1–859 | 51,582 | 51,540 | 42 |
| 860 | 3–859 | 51,433 | 51,420 | 13 |

The pooled lower bound is therefore 861 cycles with the original VALU operations kept atomic and the 38 scalar-octet fusions available. Moving 12 individual lane tokens from release 3 into tick 2 still fails the last row by one. Moving 13 clears that row, and leaves the tick-1 conflict. Moving 41 late tokens to tick 0 still fails the tick-1 row at 860. Moving 42 clears it. These token experiments relax the original dependencies and may split a vector issue.

To fit unchanged arithmetic work in 860 cycles, startup needs at least 50 lanes at tick 0, up from the 8 currently eligible. Alternatively, the work starting at tick 1 or later must drop by at least 42 lanes, with each additional lane made eligible at tick 0 reducing that requirement by one. At 859, the total arithmetic must also drop by at least 50 lanes even with full startup use. A scalar address calculation that can be replaced by an immediate materialization removes one lane from the late count. Moving its operands earlier helps the tick-1 cut only if the arithmetic itself can issue at tick 0. The 32-relay tape has more room for a LOAD-side trade than the literal tape, with 31 total LOAD slots to spare at 859 before timing restrictions.

Under the additional constraint that all original physical scratch version order is preserved, the unchanged engine work yields stronger windows. At 888 cycles, the literal tape has 1,551 LOADs due in ticks 0–774, with room for 1,550. At 880 cycles, the 32-relay tape has 91 FLOW issues due in ticks 0–89, with room for 90. Thus the respective lower bounds are 889 and 881 under that physical assumption. These two windows treat grants as ordinary after-bundle writes with no slot charge and freely movable dates.

## Physical control

One CP-SAT solve on the 32-relay tape found 13 fusions using a radius of 12 ticks around their original bundles. It moved 263 existing VALU issues and one fused octet. All other operations and grant dates stayed fixed. The solve used 0.0016887764 deterministic units. The verified control still has 945 bundles, with 10,342 ALU and 5,156 VALU issues. With the 32 exact R7 grants, symbolic replay matches every final memory word written by either tape under both headers, including Indices. Four seeded reference replays per header also pass.

## Replay

The [checker](revector_prefix.py) recreates and hashes both source tapes, checks every octet, recomputes both dependency graphs, and emits the [structured receipt](revector-prefix-receipt.json). It runs without a scheduler build or a solver.

```sh
PYTHONPATH=. uv run --locked python docs/research/shared-d7-staging/revector_prefix.py
```

The [control replay](revector_control.py) verifies and materializes the [recorded assignment](revector-control-receipt.json), then runs the conditional memory checks.

```sh
PYTHONPATH=. uv run --locked python docs/research/shared-d7-staging/revector_control.py
```
