# Compressed D7 pointer choice with frame restoration

The archive's two late branch bits select digit `q = 2*b5 + b6`. For each D5
row, D7 starts form the arithmetic progression `Pq = P0 - 3*q`. One field
carries `P0` and reconstructs the address with one final FMA. Two fields
carry `P0` and `P2`, select the base using `b5`, and use an FMA for `b6`.
Four fields use a two-bit select over the four full pointers.

The reduced native test keeps the D5 data interface and two overlapping
`DemandedPacketSelect` parities. It starts before the shared masked-copy
prefix and charges that prefix to every arm. The first three fields have
already been placed by the cut. The optional group includes pointer placement,
early field copies, address arithmetic, backing reloads, the inverse XOR,
and the final tree writes. Each projected source-order program passes the
same frame-preserving memory contract. The backend derives the RAW, WAR, and
WAW edges from those projections, and CP-SAT enforces each edge only when
both endpoints are present. No alternative creates additional backing copies.

One worker used seed 0 and 0.75 deterministic units per arm. All selected
physical tapes replayed the complete final memory under both layouts and
all eight combinations of two rows and late bits.

| Arm | Optimal cycles | Deterministic units consumed | Early copies | Tree stores | Peak live scratch words |
| --- | ---: | ---: | ---: | ---: | ---: |
| Arithmetic | 38 | 0.008813 | 0 | 0 | 88 |
| One field | 37 | 0.177539 | 8 | 4 | 78 |
| Two fields | 40 | 0.287509 | 16 | 8 | 89 |
| Four fields | 46 | 0.262824 | 32 | 16 | 107 |
| Open, selected one field | 37 | 0.672657 | 8 | 4 | 92 |

The one-field arm uses ten additional scalar ALU slots and two fewer VALU
slots than arithmetic. At eight lane units per VALU slot, that is six fewer
ALU/VALU lane units. It adds two LOADs and four STOREs. Open selection finds
the one-cycle improvement while leaving the arithmetic fallback available.

The solver comparison is a two-row cut with a prepared common D5 data
interface. It does not exercise the full bank's 32-row placement or the four
native callers that observe the old eighth word.

Run `solve_packet_producer_and_consumer_choices` under the normal native test
build and solver slot. The test is ignored by default because it invokes the
native solver.
