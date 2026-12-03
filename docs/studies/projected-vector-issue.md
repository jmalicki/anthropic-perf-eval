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

## Round-prefix controls

Each solver used the same greedy height-priority hint on the same physical donor graph, one interleaved worker, seed 0 and a limit of 10 deterministic units. Both formulations proved all 12 optima. The table gives consumed deterministic units to proof.

| Donor | Items | Rounds | Proved cycles | Explicit | Projected |
|---|---:|---:|---:|---:|---:|
| 864 | 8 | 3 | 38 | 0.000560 | 0.000581 |
| 864 | 8 | 4 | 55 | 0.053545 | 0.054381 |
| 864 | 32 | 3 | 48 | 0.003521 | 0.003383 |
| 864 | 32 | 4 | 76 | 0.038248 | 0.037301 |
| 865 | 8 | 3 | 42 | 0.013253 | 0.014185 |
| 865 | 8 | 4 | 61 | 0.041788 | 0.045301 |
| 865 | 32 | 3 | 54 | 0.039732 | 0.038795 |
| 865 | 32 | 4 | 73 | 0.184624 | 0.174570 |
| 880 | 8 | 3 | 37 | 0.000777 | 0.000762 |
| 880 | 8 | 4 | 52 | 0.001607 | 0.001594 |
| 880 | 32 | 3 | 51 | 0.001558 | 0.001401 |
| 880 | 32 | 4 | 74 | 0.006305 | 0.006117 |

The totals were 0.385520 explicit and 0.378369 projected. Projection took less deterministic work in 8 of 12 pairs. The per-case results and the full-size cutoff motivate keeping both formulations available.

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

For a round-prefix pair, fetch the pinned donors as described in [the fixed-instruction study](../research/round-prefix-fixed-instruction.md) and use the same slice and hint for both arms.

```python
from pathlib import Path
from scripts.kernel_lift import lift
from scripts.research.prefix_slice import measure
from scripts.reschedule_kernel import greedy

for donor in (864, 865, 880):
    tape = json.loads(Path(f"artifacts/public-kernels/{donor}.kernel.json").read_text())
    for groups in (1, 4):
        for rounds in (3, 4):
            row = measure(tape, groups, rounds)
            graph = lift(row["original_bundles"], MemLayout.from_metadata(tape))
            hint = greedy(graph, "height")
            for projected in (False, True):
                _, _, info = cpsat(graph, hint, 10, 600, workers=1, seed=0,
                                   valu_shift=True, project_valu_shift=projected, log=False)
                print(donor, groups, rounds, projected, info)
```
