# Native subtree record choices

The compiler can stage a two-level subtree as packed parent and child words. A
four-word source record carries an optional anchor pointing to a descendant
record two depths below. The layout has explicit parent, left and right field
offsets. Each depth's record lookup independently chooses the mirrored index
or the incoming anchor when available. Packed records retain the mirrored
coordinate. Four-word records can run either coordinate.

If `p` is the ordinary breadth-first position within a visit's first depth,
the stored anchor points to the target record for `4p + 3`. The two lazy hash
bits from that visit are one on a left edge. If those bits are `x, y` and the
target stride is `s`, the address equals `anchor - s * (2x + y)`. The target
uses its parent word immediately and selects one of its two child words at the
following depth. The anchor and packet pointers use the input header's indices
base on both supported layouts.

The index-only plans allocate each table in a disjoint part of consumed
input-index memory. Final values use a different region. The native validator checks legal field
permutations, exact offset ownership, whole-vector lookup tails, values-only
semantics, and compatible emission modes. Setup stores and subsequent reads
carry index-memory footprints and RAW dependencies. The Stage 1 provider
adapter discovers sites from SSA edges between tree-access and hash inputs,
and confirms actual staged stores reach the lookup ops for all groups. Typed
readiness ports couple storage identity to its consumers. A separate address
port allows an anchor consumer only with a layout that produces it.

Candidate counts come from native unplaced SSA after dead-code elimination and
dependency construction. They include setup and all remaining program work,
including consumers. Exact Stage 1 count ties remain available for scheduling.
This count ranking leaves higher-count covers unresolved. Each recipe can use
the regular compiler scheduler and allocator.

## Matched graded builds

All arms use the same emission and greedy scheduler settings, aside from the
table and lookup choices. The examples use the same traversal workload with
different record depths and problem sizes.

| Height / batch / rounds | Record depths | Native | Packed / mirrored | Anchored / mirrored | Anchored / anchor |
| --- | --- | ---: | ---: | ---: | ---: |
| 6 / 136 / 7 | 3 and 5 | 524 / 1098 | 431 / 890 | 433 / 891 | 431 / 890 |
| 7 / 264 / 8 | 4 and 6 | 1104 / 1282 | 1146 / 1498 | 1141 / 1499 | 1100 / 1489 |
| 8 / 520 / 9 | 5 and 7 | 1440 / 716 | 1375 / 1218 | 1374 / 1240 | 1374 / 1239 |

Cells give issued cycles and allocated peak scratch words. Stage 1 keeps all
three record options at count 261 for the first shape. On the second shape it
keeps packed/mirrored and anchored/anchor at count 610. The second shape's
anchor consumer improves on the matched native schedule by four cycles.
The largest shape uses 16 groups in flight and native-first scalar ALU
priority to fit record setup in scratch. Here Stage 1 prefers packed/mirrored
at count 1335, but both anchored layouts schedule one cycle shorter. The fastest schedule for this shape comes from a higher-count cover.

Run `./scripts/build_scheduler_rs.sh --release` and
`uv run pytest -q tests/test_packet_records.py`. The test solves Stage 1,
materializes all controls with the native scheduler, and checks the compared
memory on both input layouts. A deterministic batch visits every leaf.

At depth 5, the four-word table needs 128 words, the depth-7 target table
needs 384 words, and its full-width loads can extend five words beyond its
last record. The current index-only storage therefore cannot apply that
pair to batch 256. A broader storage lease or a different record format would
be required for this shape.

## Contiguous input lease

Both supported input layouts place the values immediately after the indices.
A values-only build can give a record permission to write both regions. An
overlapping input VLOAD must issue before the setup store, and final value
stores must follow overlapping record reads. The scheduler derives those
dependencies from the translated physical ranges. This lease requires
exclusive native memory effects.

At batch 256, the anchored depth-5 source occupies offsets 0–127 and the
depth-7 target occupies offsets 128–511. A forward source VLOAD can read into
the adjacent target. Each target VLOAD starts five words before its record,
so its fields occupy lanes 5–7 and the last read ends at offset 512. The
same signed address formula incorporates this constant shift whether the
lookup uses an anchor or mirrored index.

On the 16-round, height-10 benchmark shape with one matched set of generic
access rows and scheduler settings, the native, packed/mirrored,
anchored/mirrored and anchored/anchor arms took 1037, 1055, 1056 and 1058
cycles, respectively. The settings and access rows are reproduced by
`test_record_lease_covers_batch_256_and_restores_output`. All four matched
reference output on both input layouts.
The best existing 895-cycle build uses additional packet staging, index
addressing and graph rewrites. Directly replacing its round 5–8 templates
would add setup and arithmetic, and its existing table leases occupy the same
memory. The new lease expands the supported compiler shapes.
