# Native Boolean select FMA offers

With `--cpsat-boolean-select-fma`, the full-kernel compiler offers a VALU FMA alongside an eligible FLOW VSELECT. The rewrite applies when the predicate is proved Boolean and the two broadcast scalars have the same affine base. For lane predicate \(p\) and arms \(x+a\) and \(x+b\), the FMA computes \(p(a-b)+(x+b)\) modulo \(2^{32}\).

The matcher follows SSA definitions. It uses exact scalar constants and proves Boolean values from comparisons and bitwise masks. It needs no input samples, group identities, scratch addresses or actual schedule positions. The inline program and greedy schedule retain the VSELECTs. The compiler reuses a defined delta vector when possible. A new delta otherwise uses an existing scalar constant, a scalar subtraction from zero, or a load of the literal, followed by a broadcast. Choices with the same delta share the setup. The native model adds its issue and scratch intervals when an FMA uses it, then lowers the selected implementation.

Shared SUBs from existing SelectChoice nodes can coexist when their full input lane definitions and consumers remain mandatory. A conflicting optional definition is rejected. Use `--cpsat-makespan-rows floor` to enable the existing projected makespan bound with implementation groups.

## Full native reserve control

The [883 reserve plan](../studies/stage1-graded-883-plan.json) generates 124 affine offers with a single shared two-issue setup. Physical parent operation 797 in the [882 affine repair](882-affine-flow/README.md) corresponds to an ordinary native VSELECT whose true-arm scalar subtracts six from the false-arm scalar. The compiler automatically offers that same \(-6\) FMA. The arm remains optional and the full model includes all original issue and scratch constraints.

The native offer model with default shared SUBs has 72,396 variables, 124 exactly-one implementation rows and a complete feasible 883 hint. At 12 requested deterministic units, solver status was FEASIBLE after 12.0002 units with makespan 883 and lower bound 880. All 124 groups retained the inline VSELECT, and both setup producers were absent. The lowered tape matches the original instruction-list digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. The independent kernel proof and replay on both supported headers passed. The model export has SHA-256 `befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0`.

| Placed tape | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native reserve hint and returned incumbent | 10,471 | 5,273 | 1,655 | 861 | 95 |

A separate 882 decision used the same native model. It fixed the implementation choice for that affine site and supplied timing neighborhoods of ±2 ticks around verified physical lineage where available. The 23,277 hints included 7,280 lane timings and six synchronous shifts identified by matching original port lineage. The decision returned UNKNOWN at 4.001535 deterministic units with 11,972 branches, 46 conflicts and bound 880. This radius-limited solve left 882 unresolved. The published post-scheduling 882 uses further physical rewrites and remains a separate result.

On the original 883 calendar, the target's Boolean predicate is ready at tick 37 and its next consumer issues at 44. All six VALU and twelve ALU slots are occupied at every tick 37–43. An FMA at this site therefore requires moving at least one arithmetic issue. A control fixing the native calendar from tick 96 onward and requiring the affine form ended UNKNOWN at 5.000042 deterministic units with bound 883. The general 12-unit run keeps both encodings available.

A tighter control fixed the same named positions to their exact retimed ticks. It ended incomplete during presolve after 0.029313 deterministic units with UNKNOWN and no incumbent. The fixed positions provide no infeasibility proof.

## Matched address-CSE source

Appending `address-cse` to the reserve plan reduces the baseline graph by 30 scalar address additions. The current-main release retained its complete 883 hint with and without the affine offers.

| Address-CSE arm | Requested deterministic units | Consumed units | Status | Cycles | Bound | Variables | Constraints |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| Control | 4 | 4.000814 | FEASIBLE | 883 | 879 | 71,057 | 344,871 |
| Affine offers | 4 | 4.000181 | FEASIBLE | 883 | 879 | 72,321 | 348,078 |

Both lowered the address-CSE tape byte for byte. The enabled arm kept the 124 inline VSELECTs after search. The active tape issued 10,457 ALU, 5,271 VALU, 1,655 LOAD, 861 FLOW and 95 STORE slots. Native replay and symbolic kernel-to-SSA verification passed.

Reduced native regressions activate both an affine FMA and a later shared SUB, then remap the shared group as the selected alternatives change the SSA indices. They allocate scratch, lower to concrete issues, and replay that tape against the original SSA on wraparound words. Separate tests exercise a non-Boolean mask and reject shared SUBs with optional input definitions.

To reproduce the production observation, follow the [native 883 driver](native-883-cpsat.md) with `cpsat_boolean_select_fma=True` and `cpsat_makespan_rows="floor"`. Use the exact reserve plan's recorded address encodings.
