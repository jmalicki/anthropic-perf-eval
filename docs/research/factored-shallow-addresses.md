# Factored shallow packet addresses

The optional `cpsat_factored_shallow_addresses` setting gives the full native CP-SAT solver two implementations for eligible R3 and R14 address prefixes. The inline implementation uses two inner VSELECTs with a common Boolean predicate and an outer VSELECT. When both pairs have the same affine difference `d`, the alternate computes

```text
prefix = FMA(inner_bit, d, VSELECT(outer_bit, high_base, low_base))
```

The alternate saves two FLOW issues and adds one VALU FMA per selected group. Both use the same final address FMA, table, and memory accesses. The solver retains the original calendar as a complete warm hint, and charges shared setup and scratch when needed. The separate single-select FMA setting keeps its existing behavior.

## Reconciled compiler controls

The source at `73ec8999221fb6d1c81510a7a28097fa6a258180` preserves the current compiler's independent [parallel-mux alternative](ordinary-parallel-mux/README.md). That alternative applies the FMA to the outer predicate and keeps an original inner mux as its base. Factoring the inner predicate has a different set of live values and dependencies even when both forms have the same number of issues. Both predicates must be Boolean for the inner-bit form.

Discovery certifies the constant encodings and keeps every effect or independent ordering dependency on a path to the original result. It declines untyped scratch operands, unauthenticated scalar or vector constant encodings and order changes on dropped paths. When both switches are enabled, the single-select fallback also requires the authenticated proof. The full model also checks compatibility with shared subtraction groups. The opt-in does not change default scheduling or the ordinary `boolean_select_fma` setting.

| Ordinary reserve build | Offers | Selected | Incumbent | Bound | Consumed deterministic units |
| --- | ---: | ---: | ---: | ---: | ---: |
| Disabled | 0 | 0 | 883 | 880 | 4.001090066 |
| Enabled | 62 | 0 | 883 | 880 | 4.002545025 |

Both runs used the [reserve plan and full solver settings](native-883-cpsat.md) with the floor rows, one worker, seed zero and four requested deterministic units. Both ended at the deterministic budget with a feasible incumbent and the same lowered instruction digest `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. The open model has 72,644 variables and 348,641 constraints. It leaves a three-cycle gap. Both tapes pass scratch dataflow, the graded frame check and replay with seeds 123 and 9241 on both header layouts. Ordered SSA equivalence proves all 512 written output words per layout without SMT calls. The offered tape passes the strict vendored grader.

The dedicated reduced fixture selects all 12 alternatives and proves an 18-cycle optimum in 0.776339 deterministic units. It checks physical allocation, every engine port, and replay of the full memory image. Run the `boolean_select_fma::tests` fixtures through the repository's Rust test runner.

## Historical full-machine controls

The [native reserve plan](native-reserve-shift.md) was compiled at height 10, batch 256, and 16 rounds. All runs used one worker, seed zero, the floor rows, and four requested deterministic units. The joint screen forced all 32 R5 full-bias sites instead of the eight in the reserve plan. R5 was fixed in this screen.

| Arm | Incumbent | Bound | Consumed deterministic units | Selected shallow alternatives | ALU / VALU / LOAD / FLOW / STORE |
| --- | ---: | ---: | ---: | ---: | --- |
| Reserve control | 883 | 880 | 4.001090066 | 0 | 10,471 / 5,273 / 1,655 / 861 / 95 |
| With 62 shallow offers | 883 | 880 | 4.002351237 | 0 | 10,471 / 5,273 / 1,655 / 861 / 95 |
| With 62 offers and all R5 full-bias sites forced | 920 | 876 | 4.000330245 | 0 | 9,143 / 5,415 / 1,655 / 909 / 95 |

All statuses were feasible. The first two outputs have the same instruction digest, `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. All three retained 90 address VSELECTs at R3 and 96 at R14 in the emitted gather regions. The forced R5 arm changed the original warm schedule and leaves the per-group optional R5 comparison open.

The public 864 instead places the D3 records at offsets `416,456,296,336,436,496,316,376` in ordinary heap order relative to the index base. At both R3 and R14 the observed recurrence is `C[b1] + A[b0] * (−1−b2)`, with `A=[−40,−60]` and `C=[376,256]`. The native packed 880 tape uses offsets `0,3,6,9,12,15,18,21`. The public layout spends two VSELECTs and one FMA on the address. Its whole tape has 51,665 arithmetic lanes, 851 FLOW issues, 1,688 LOADs and 530 STOREs. The packed native 880 tape has 52,622 lanes, 859 FLOW, 1,658 LOAD and 95 STORE. These whole-tape differences include other layout and contract choices.

To reproduce the native offers, use the [whole-kernel CP-SAT command](native-883-cpsat.md) with `cpsat_factored_shallow_addresses=True`, `cpsat_makespan_rows="floor"`, and `cpsat_deterministic_time=4`.
