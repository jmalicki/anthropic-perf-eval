# Binary address recipes, unit-FMA lowering and scratch guards at 883

The historical binary-only tape from the [native recipe study](https://github.com/jmalicki/anthropic-perf-eval/pull/412) issues 52,621 arithmetic lanes at 883 cycles. The [fixed-calendar unit-FMA pass](https://github.com/jmalicki/anthropic-perf-eval/pull/411) lowers all 32 round-9 unit FMAs in place, then retires one constant LOAD and one VALU broadcast. Rerunning the guarded allocator [#409](https://github.com/jmalicki/anthropic-perf-eval/pull/409) with gaps one through three succeeded before and after that lowering. Both four-cycle attempts stalled in the single-blocker allocator, at logical origin 177 for unit-first and 393 for guard-first.

Every resulting tape runs at 883 cycles and issues 10,461 ALU, 5,269 VALU, 1,651 LOAD, 861 FLOW and 95 STORE slots. Its 52,613 arithmetic lanes beat the initial native reserve recipe by 42 lanes and leave a deficit of 953 lanes against the raw 861-cycle capacity. The unit-only tape passes ordered symbolic memory equivalence, and every guarded tape preserves its source reaching definitions, strict frozen grading, and both protected memory frames. Both headers and both seeds 123 and 9241 replay at 883 with exactly 256 index and 256 value words written.

| Order and scratch gap | Physical critical path | FLOW with at least 180 subsequent cycles | Fixed-engine window bound | Synchronous-shift window bound |
|---|---:|---:|---:|---:|
| Historical binary-only | 880 | 702 | 882 | 882 |
| Units, original scratch | 880 | 702 | 882 | 882 |
| Units then gap 1 | 713 | 666 | 880 | 879 |
| Units then gap 2 | 650 | 658 | 880 | 879 |
| Units then gap 3 | 607 | 651 | 880 | 878 |
| Gap 1 then units | 710 | 666 | 880 | 879 |
| Gap 2 then units | 644 | 657 | 880 | 879 |
| Gap 3 then units | 614 | 651 | 880 | 878 |

The bounds retain physical scratch dependencies and the union of symbolic memory dependencies for the frozen and local headers. The original physical assignment rules out 881 because its 702 FLOW instructions each need a slot before the last 180 cycles. Guarding changes which physical values can reuse scratch and breaks this particular obstruction. The lowered graphs all have 2,944 shift-eligible vector instructions, 32 more than the historical binary-only tape. Their RAW plus memory-order critical path has 325 cycles across these allocations.

## Exact interval bounds and the 882 target

On the unit-lowered tape with original scratch, an 882-cycle horizon forces 7,644 fixed scalar ALU slots into ticks `[153, 789)`. The interval has capacity 7,632. The [one-row certificate](../studies/binary-unit-retiming-882.json) rules out 882 even with synchronous VALU-to-ALU shifts, which can only add to the fixed scalar demand. Specializing the same dependency domains to arithmetic lanes independently gives 43,556 lanes in `[153, 878)` against capacity 43,500. The 883 replay is optimal for the original scratch graph under the fixed and synchronous models.

With a one-cycle guard in either order, the [fixed-engine 881 certificate](../studies/binary-unit-guard1-fixed-881.json) forces 5,234 VALU slots into `[7, 879)`, exceeding capacity 5,232. At horizon 880, the graph with a two-cycle guard forces 5,253 VALU slots into `[3, 878)`, and the three-cycle guard forces 5,251. Both exceed the capacity of 5,250. All six guarded graphs pass the necessary single-interval capacity tests at 882. The [mixed synchronous price certificate](../studies/retiming-price-880-sync-shift.json) rules out 880 on all six guarded graphs with unrestricted movement. Each requires 52,589 units of priced work against 52,579 capacity, giving an 881-cycle lower bound with whole-vector synchronous shifts. Those tests allow the retimer to use arbitrary starts satisfying the lifted precedence bounds.

The exact projected CP-SAT model at horizon 882 closed the original scratch graph in presolve with zero branches and zero consumed deterministic time. On the unit-first gap-three graph it returned `UNKNOWN` with no witness, bound 878 and 17,847 branches. Both runs requested six deterministic units with one interleaved worker. The guarded run consumed 9.957185290758515 deterministic units after its final batch, without reaching the wall backstop.

| Source or composition | Instruction-list SHA-256 |
|---|---|
| Historical binary-only | `15e603c34d76d87a5a0fb30c355d55367fc29e472be9c439b8e4d8cb2283b148` |
| Units, original scratch | `b3b11e02d239957d04e149c45357448a96816d768f4774316556234a5d2ec6e1` |
| Units then gap 3 | `16fa8a81c6a1602dff216b080825ffda45b4c8f255e0514ffa904e76aec6b059` |
| Gap 3 then units | `483cd3d48d3f66136449fe1b6b85181673e63ffea36a0bd5572c3a98d21b8b11` |

## Reproduction

Generate `binary-only.kernel.json` with the historical recipe study's compiler patch and native reproducer. With the unit rewrite and guarded allocator available, use a build slot for the composition and frame checks.

```sh
uv run python scripts/build_slot.py run --slot any-build --who binary-composition \
    --purpose 'compose binary address, unit FMA and guarded scratch' --minutes 3 -- sh -c '
    set -e
    uv run python -m scripts.research.calendar_unit_fma binary-only.kernel.json --out unit.kernel.json
    uv run python -m scripts.research.retiming_scratch unit.kernel.json --reuse-gap 3 \
        --repack-one --window 0 180 --out unit-first-guard3.kernel.json
    sh scripts/check_upstream.sh --strict --kernel unit-first-guard3.kernel.json
    uv run python -m scripts.memory_contract_report --kernel unit-first-guard3.kernel.json \
        --contract frame-preserving --layouts all --enforce
'
```

Lift each saved tape with `scripts.research.core_guided_retiming.lift_tape` using `MemLayout(10, 256, 16)` and `ExtendedHeader(10, 256, 16)`. The `heights` and `asap` values of the condensed graph feed `scripts.reschedule_kernel.capacity_window_floor`, with the empty shift set for fixed engines or the VALU operations outside `NON_SHIFTABLE` for synchronous shift projection.

The integer checker accepts the source tape directly and builds its two-header graph. Run the ALU certificate on `unit.kernel.json` and the VALU certificate on the corresponding one-cycle guard tape in a build slot.

```sh
uv run python -m scripts.research.retiming_price_certificate \
    unit.kernel.json docs/studies/binary-unit-retiming-882.json
```

To rerun the projected target-882 model, start from the same two-header lift and clamp the incumbent hint to tick 881. The clamped times are hints, while the retimer uses their maximum to set the target horizon. Run this solve in slot `S`.

```python
from scripts.reschedule_kernel import cpsat

hint = [min(op.cycle, 881) for op in graph.ops]
starts, shifted, receipt = cpsat(
    graph, hint, 6, 240, workers=1, valu_shift=True, project_valu_shift=True,
)
```
