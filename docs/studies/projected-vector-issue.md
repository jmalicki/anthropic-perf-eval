# Eliminating synchronous vector encoding choices from CP-SAT

The lifted-tape scheduler can issue an eligible binary vector operation as either one VALU instruction or eight scalar ALU instructions in the same cycle. Both encodings use the same physical operands and have the same dependences. Given issue cycles, the scheduler can reconstruct an encoding independently at each tick. This permits a CP-SAT formulation with one mandatory interval per operation and no encoding literals. Use `--project-valu-shift` to select it. The existing `--valu-shift` uses optional intervals.

## Exact per-tick capacity

Let `A` count scalar instructions, `F` count mandatory vector instructions and `V` count all vector instructions, including the eligible ones. With twelve scalar slots, six vector slots and width eight, the model posts three cumulatives.

| Resource | Demand at this tick | Capacity |
|---|---:|---:|
| Scalar ALU | A | 12 |
| Mandatory VALU | F | 6 |
| Arithmetic lanes | A + 8V | 60 |

For necessity, any feasible encoding shifting `x` eligible instructions has `A + 8x ≤ 12` and `V − x ≤ 6`. Multiplying the vector inequality by eight and adding the scalar inequality gives the lane row. The two mandatory rows follow because fixed instructions always use their respective engines.

For sufficiency, issue `x = max(0, V − 6)` eligible vectors as scalars. There are at least `x` eligible vectors because `F ≤ 6`. When `x = 0`, the scalar row suffices. When `x > 0`, the lane row gives `A + 8x ≤ 12`. This choice preserves every feasible assignment of issue cycles. Concrete recovery uses original instruction order to break ties. Each scalar instruction uses the lane-offset registers of the original vector operation.

The argument requires all eight scalar lanes to execute in the same cycle, and the objective to be independent of which eligible instruction shifts. The native compiler also has models that can issue individual scalar lanes on different cycles. Those models admit additional schedules.

## Full-size result

The two-layout lift of the guarded 884 tape contains 18,320 instructions. Of its 5,278 vector instructions, 2,917 are eligible for either encoding. The table reports actual deterministic time at a requested limit of 12. Interleaved CP-SAT search may exceed the limit at a batch boundary.

| Formulation | Variables | Constraints including intervals | Branches | Consumed deterministic units | Incumbent / bound |
|---|---:|---:|---:|---:|---:|
| Per-instruction optional intervals | 21,238 | 170,231 | 24,273 | 17.110719 | 884 / 879 |
| Projected capacities | 18,321 | 167,315 | 17,827 | 13.947930 | 884 / 879 |

Both arms returned the supplied schedule with zero shifted issues. Removing all 2,917 encoding literals reduced model size, but these cutoff runs establish neither a faster proof nor a shorter schedule. The fixed-encoding 882 lower bound in the scratch reuse study has a different scope.

## Reproduction

Use the guarded compiler tape and layout definitions from [the scratch reuse study](retiming-scratch-gap.md). The following compares the same original schedule, memory edges, makespan objective and eligible shifts. OR-Tools 9.15.6755, seed 1 and one interleaved worker are used for both arms.

```python
import json
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.reschedule_kernel import cpsat
from verification.memory_alias import MemLayout

with open("/tmp/884-spaced.json") as stream:
    code = json.load(stream)["instrs"]
g = lift_tape(code, [MemLayout(10, 256, 16), ExtendedHeader(10, 256, 16)])
for projected in (False, True):
    starts, shifted, info = cpsat(
        g, [op.cycle for op in g.ops], 12, 1800, workers=1, seed=1,
        valu_shift=True, project_valu_shift=projected, log=False,
    )
    print(info, len(shifted))
```
