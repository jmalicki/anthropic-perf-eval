# A one-VLOAD D7 packet constructor calendar

Changing the D7 initializer alone cannot reach 861 cycles on the pinned 881 tape. Even deleting all 384 packet payload XOR lanes leaves 52,249 arithmetic lanes against 51,660 available at 861. This comparison retains the consumer arithmetic and producer address work.

The existing table has 128 three-word packets. Its 48 aligned VSTOREs deliver two folded children and their folded parent. The [memory-flow cut](memory-flow.md) ties each gather to live words written by eight of those stores. All 48 stores are needed to fill 384 distinct cells using at most eight writes per issue. Changing their grouping can still change producer readiness.

## A dense four-row producer

A 12-word tile can place the eight child words next to one another in source-tree order. One tree VLOAD and one vector XOR then provide that entire span. The four parent XORs produce the remaining four words. A store can read across tile boundaries when several tiles are staged in consecutive scratch, so 48 existing aligned write addresses suffice.

There are 2,564 geometries in this family. Each consists of a child span, a permutation of the four parent positions and a single eight-word read window per row. Unused read lanes may cross either tile edge. Every geometry changes at least one read port across rows. With fixed child ports, the best geometry uses three parent ports.

| Row | VLOAD start in tile | Left child lane | Right child lane | Parent lane |
|---:|---:|---:|---:|---:|
| 0 | 0 | 1 | 2 | 0 |
| 1 | 2 | 1 | 2 | 7 |
| 2 | 4 | 1 | 2 | 7 |
| 3 | 6 | 1 | 2 | 4 |

This geometry uses address `B + 12q + 2r` for tile `q` and row `r`. The native address is `B + 12q + 3r`. Recovering the corresponding raw-tree base term `16q + 4r` from the tiled address by one affine scaling would require both `12m = 16` and `2m = 4` modulo 2³². The second equation implies `12m = 24`. The tiled field ports and the later address handoff therefore also need new lowering.

## Native-calendar screen

The replay rediscovers the actual table and its original reaching definitions under both header layouts. It verifies the native XOR payload symbolically, keeps the real tree and store pointer producer times and the first consumer at tick 102, and models one-cycle issue capacity with the rest of the prefix fixed. A mixed arm allows a tile to choose one vector XOR clock or eight independent scalar XOR clocks. The projected arms allow eligible vector issues, including fixed-clock background instructions, to use their synchronous ALU encoding. The checker independently counts the returned issues and checks every selected producer latency.

After retaining the pinned background, the prefix has ten physical VALU slots for 32 possible vector folds. Even allowing synchronous ALU encoding and immovable background clocks, there are at most 24 available eight-lane slots from the first possible child fold to the last tick from which a store can still feed the gather. The mixed arms optimize selected vector tiles. The other arms minimize the final store clock.

| Constructor | Original background encodings | Synchronous projection | Final store tick |
|---|---|---|---:|
| Native, tree VLOAD clocks fixed | Optimal, 0.007314d | — | 101 |
| All tiled child folds synchronous, tree VLOAD clocks movable | Infeasible, 0.000023d | Infeasible, 0.000023d | — |
| Mixed tiled child folds, tree VLOAD clocks movable | Optimal at 0 vector folds, 0.001023d | Feasible at 14 vector folds, upper bound 24, 2.000009d | 101 |

Vectorizing a child fold trades eight ALU issues for one VALU issue and preserves the arithmetic lane count. The tiled model assumes the immutable tree loads and new value versions can be allocated without physical scratch conflicts. It prices neither gather address and port remapping nor the extra read lanes consumed by 11 of the original 256 gathers. A feasible constructor calendar is thus a candidate for allocation and consumer lowering. The infeasibility results apply to this constructor family with fixed background clocks and the original first gather deadline.

```sh
study=docs/research/881-constant-issue
uv run python scripts/build_slot.py run --slot S --who d7-producer \
  --purpose "D7 packet producer calendars" --minutes 4 -- \
  uv run python -m scripts.research.packet_producer_calendar \
  "$study/kernel.json.gz" "$study/memory-flow-support.json"
```
