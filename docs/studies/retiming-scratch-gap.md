# Scratch reuse constrains the smaller 884-cycle tape

The [late-CSE 884 tape](../research/late-packet-setup-sharing.md) is already optimal if the scheduler preserves its physical scratch dependence graph. There are 711 FLOW instructions with a dependency path requiring at least 173 further cycles. Since the machine issues one FLOW instruction per cycle, the last of those 711 instructions forces a makespan of at least 884. This argument uses only scratch read-after-write, write-after-read and write-after-write edges. It works even when eligible vector arithmetic can run on the scalar ALUs with the same issue time.

## Allocating for another scheduling pass

The [scratch allocator](../../scripts/research/scratch_version_layout.py) groups word versions when a contiguous vector operand ties their offsets together. Each component has one physical base and a set of occupied half-cycle positions per word. Reads consume the old value before writes commit. The new optional reuse gap extends each occupied position by twice the requested cycle count when choosing a base. This leaves space between unrelated components that share a physical word. Reuse internal to a component and data dependences still constrain future schedules. The existing allocation remains available to the compiler as an incumbent.

With four cycles of extra separation the allocator moved 8,638 components within the same 1,536 words. All 146,315 scratch word reads retained their original reaching definition and lane, or an equivalent initial zero. The tape still issues the original instructions at the original cycles. Its instruction digest is `18897091f4f9b8635d88543d237dddd11188e4d1e6003ae65ddbd54d003953f9`. The source digest is `ad4e2161b2a8d5bcfb9ec754ea5dae370cd82422ab3fcef24265abd02b44aebc`. Both header layouts replayed at 884 on seeds 123 and 9241. Strict frozen grading and the frozen frame check passed.

Only 663 FLOW issues in the new scratch graph retain the 173-cycle tail. The strongest fixed-engine head/body/tail capacity bound drops from 884 to 882. This also holds after adding the union of symbolic memory edges for both layouts. The new 882 row counts 5,277 VALU issues that require at least one earlier and one later cycle. Six VALU slots per cycle give a bound of `1 + ceil(5277 / 6) + 1 = 882`. A weaker bound leaves the actual optimum open.

| Search at target 883 on the reallocated tape | Status | Deterministic units | Branches |
| --- | --- | ---: | ---: |
| Each instruction stays put or moves one cycle earlier | INFEASIBLE | 0 | 0 |
| Up to two cycles earlier or one later | UNKNOWN | 6.000368 | 526,456 |
| Up to four cycles earlier or two later | UNKNOWN | 6.052228 | 0 |

Each decision uses both layouts' memory edges, fixed instruction spellings, one CP-SAT worker, and a target of six deterministic units. In the first window the instructions forced into cycles 5 through 880 include 5,257 VALU issues, one more than the available 5,256 slots. Neither wider search returned a witness. Gaps of one and two cycles also produced verified recolorings. The first-fit allocator failed to pack an eight-cycle gap. That failure does not prove infeasibility.

A second experiment removed the movement windows and supplied the complete recolored 884 schedule as the hint. With one interleaved worker, seed 1 and 12 requested deterministic units, CP-SAT returned 884 in both runs. Fixed issue engines consumed 13.948032 units and reported a bound of 562. Allowing eligible VALUs to switch to eight simultaneous scalar ALUs consumed 13.814542 units and reported a bound of 879. The separately computed 882 certificate applies to the fixed-engine arm. Interleaved solver batches can exceed the configured deterministic budget.

## Reproduction

Use the full native late-CSE tape from the [compiler recipe](../research/late-packet-setup-sharing.md).

```sh
python -m scripts.research.retiming_scratch "$NATIVE_884" --reuse-gap 4 \
  --window 0 173 --window 1 1 --out /tmp/884-spaced.json
sh scripts/check_upstream.sh --strict --kernel /tmp/884-spaced.json
```

The fixed-window decisions can be reproduced on OR-Tools 9.15.6755 with the repository's window model.

```python
import json
from ortools.sat.python import cp_model
from scripts.research.core_guided_retiming import ExtendedHeader, WindowModel, lift_tape
from verification.memory_alias import MemLayout
from scripts.reschedule_kernel import cpsat

with open("/tmp/884-spaced.json") as stream:
    tape = json.load(stream)["instrs"]
graph = lift_tape(tape, [MemLayout(10, 256, 16), ExtendedHeader(10, 256, 16)])
for movement in [(1, 0), (2, 1), (4, 2)]:
    window = WindowModel(graph, 883, movement)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = 6
    status = solver.solve(window.model)
    print(movement, solver.status_name(status), solver.response_proto.deterministic_time, solver.num_branches)

for shift in (False, True):
    _, _, info = cpsat(graph, [op.cycle for op in graph.ops], deterministic_time=12,
                       time_limit=1800, workers=1, valu_shift=shift, log=False, seed=1)
    print(shift, info["objective"], info["bound"], info["deterministic_time"])
```
