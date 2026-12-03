# Physical retiming with independent binary lanes

The retimer can keep each original binary VALU instruction intact or emit its eight physical ALU lanes with separate issue clocks. Selecting the vector imposes equal clocks on the lanes, consumes one VALU slot and disables their ALU reservations. Selecting scalar form enables all eight ALU issues. The model uses the actual engine capacities and offers this choice for every binary vector on the source tape.

The expanded dependency graph keeps reaching definitions and scratch reuse order per word. It keeps the memory order from the union of the two native header lifts. A valid source schedule embeds by selecting all original vectors at their original ticks; the driver reconstructs the original instructions from that selection before solving. Each solver result is checked against the lane graph and replayed for the same final memory and write footprint under both headers.

## Exact controls

A three-cycle example reads one lane from a LOAD and writes a different lane to a STORE. A synchronous vector clock needs three cycles. The independent model proves two cycles and emits the LOAD and the stored lane at tick zero, then the STORE and the lane that consumes the LOAD at tick one. A second control fills all six VALU and twelve ALU slots in one row. The expanded model keeps the six vectors and proves one cycle.

## Packed native 881

The source is the [literal-port packed tape](literal-ports-881.md) with instruction SHA-256 `490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb`. The 18,372 original issues include 2,936 eligible vectors. The independent graph has 38,924 operations.
