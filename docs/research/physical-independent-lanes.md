# Physical retiming with independent binary lanes

The retimer can keep each original binary VALU instruction intact or emit its eight physical ALU lanes with separate issue clocks. Selecting the vector imposes equal clocks on the lanes, consumes one VALU slot and disables their ALU reservations. Selecting scalar form enables all eight ALU issues. The model uses the actual engine capacities and offers this choice for every binary vector on the source tape.

The expanded dependency graph keeps reaching definitions and scratch reuse order per word. It keeps the memory order from the union of the two native header lifts. A valid source schedule embeds by selecting all original vectors at their original ticks; the driver reconstructs the original instructions from that selection before solving. Each solver result is checked against the lane graph and replayed for the same final memory and write footprint under both headers.

## Exact controls

A three-cycle example reads one lane from a LOAD and writes a different lane to a STORE. A synchronous vector clock needs three cycles. The independent model proves two cycles and emits the LOAD and the stored lane at tick zero, then the STORE and the lane that consumes the LOAD at tick one. A second control fills all six VALU and twelve ALU slots in one row. The expanded model keeps the six vectors and proves one cycle.

## Packed native 881

The source is the [literal-port packed tape](literal-ports-881.md) with instruction SHA-256 `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`. The 18,372 original issues include 2,936 eligible vectors. The independent graph has 38,924 operations.

Both models used one worker, seed zero, OR-Tools 9.15.6755, and a requested budget of two deterministic units. The run reuses the checked 25,919 memory edges from both headers, with the instruction digest and memory order checked against the original calendar.

| Model | Variables | Constraints | First arrival at 881 | Consumed deterministic time | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| Synchronous VALU shifts | 18,373 | 178,202 | 0.018744348 | 2.000373884 | Feasible at 881, lower bound 879 |
| Independent scalar clocks | 41,861 | 350,852 | 0.039400066 | 2.001166371 | Feasible at 881, lower bound 879 |

Both returned the original instruction digest and passed the dual-header memory replay. Neither incumbent chose any scalarized vectors. [Solver and replay receipt](physical-independent-lanes/packed-881.json)

Replay with the packed output from the literal-port study and the solver slot.

```sh
python -m scripts.build_slot run --slot S --who independent-native-lanes \
  --minutes 8 --purpose 'Compare binary VALU representations on the packed tape' -- \
  python -m scripts.research.retiming_independent_lanes "$PACKED_TAPE" \
    --deterministic-time 2 --out /tmp/native-independent-lanes.kernel.json
```

With an explicit `--target`, the command exits with status 1 when the best verified tape exceeds the target, reports `target_met: false`, and leaves the requested output path untouched. Without a target, it can write the original tape as a verified fallback.
