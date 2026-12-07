# Native sub-program repair with an exterior issue calendar

A sub-program cuts the finished SSA before creating CP-SAT variables. It
still emits the full SSA and runs its transforms, dependencies and dead-code
elimination for each call. The solver only builds the cut and its supplied
boundary. The optional `issue_calendar` supplies a local horizon and
half-open, constant-demand intervals from the frozen exterior.

For each engine and cycle, an exterior reservation contributes its exact
slot demand to the same cumulative as the cut's intervals. This gives
`cut demand + exterior demand <= hardware slots` independently in each
cycle. A reservation interval represents all corresponding exterior
issues on that engine. ALU lane issues from a shifted VALU operation and
the components of a SelectChoice already enter their selected engines
through the native model. Count exterior demand from lowered slots so
these encodings are represented there too.

## Boundaries for a full-kernel repair

| Boundary | Information carried into the cut |
| --- | --- |
| SSA dependencies | Internal edges and declared release cycles for live-ins. The caller checks the fixed consumer times of live-outs and form-specific crossing edges. |
| Memory reads and writes | Internal memory ordering. Crossing memory edges are removed at the cut, so the caller checks any exterior RAW, WAR and WAW hazards. |
| Issue capacity | The calendar represents the exact residual capacity of a fixed exterior. Moving exterior operations needs an updated calendar or a joint model. |
| Scratch | Declared live-in addresses reserve their words for the cut. Live-outs stay live through its end. An exterior value that remains live across the cut without any internal reader is absent. The allocator chooses local addresses for newly produced values. |
| Clock and reconstruction | A caller rebases the local cycles and verifies the resulting tape with the original external operations and scratch addresses. |

## Reconstructed native example

A native four-round, batch-128, height-six graded kernel has 1,587 SSA
operations and a 226-cycle tape. We used ordinary VALU issue, load
constants, vselect and no CSE groups. The cut contains only SSA op 205, a
vector XOR with the physical slot `("^", 113, 113, 609)`. It originally
issues at cycle 20. The repair window allows cycles 21 and 22, and its
two inputs are already available at the window start.

The plain cut chose cycle 21. Splicing that placement would put seven
VALU issues in a six-slot cycle. The exterior calendar reserves all
six slots at cycle 21 and five at cycle 22. It also accounts for the
other engines.

| Model | Earliest absolute issue | Variables | Constraints | Deterministic time consumed |
| --- | ---: | ---: | ---: | ---: |
| Standalone cut | 21 | 7 | 10 | 0.000000010 |
| Cut with exterior issue calendar | 22 | 7 | 21 | 0.000000065 |
| Full protobuf with 1,586 exterior issue times fixed | 22 | 3,597 | 13,084 | 0.000000080 |

Both controls measured the same two-cycle window with one interleaved
worker, seed 1, LP and probing disabled, zero gap tolerance, and a 0.25-unit
deterministic limit. For one issue, minimizing the local makespan is
equivalent to minimizing the absolute issue cycle, with a constant offset.
Presolve proved every shown optimum. The meaningful reduction here is
model size, since the solves consumed very little deterministic time.

Reconstruction moved the original physical XOR slot to cycle 22 and retained
its scratch operands and every exterior instruction. The changed 226-cycle
tape passed full symbolic dataflow and native reference simulation on seeds
123 and 9241. The fixed exterior capacity result is exact for this
one-op repair, where the reconstructed tape verifies the other boundaries.
