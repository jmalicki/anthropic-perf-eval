# Exact scheduling of a reduced public packet fragment

The reducer isolates the warm group-0 shallow packet region in the pinned 880
program. The full-group slice contains both parity streams, with eight packet
loads, eight root XORs, and two vector selects. Its original positions span 16
bundles of the whole kernel. The retimed result measures the isolated fragment.
See the [shallow overlap consumer study](../studies/shallow-overlap-consumer.md).

At entry, eight pointers name readable eight-word windows in immutable memory.
Eight parent states and eight Boolean predicates are ready in scratch. Packet
word 2 is the root and words 0 and 1 are children. At exit, the eight root XORs
and the even lanes of both selects are observable. Scratch outside these outputs
is dead at exit. Replays include disjoint, aliased, and overlapping packet
windows with arbitrary data and dead scratch.

The extractor traces each requested output lane back to its last earlier
physical writer, stopping at explicit live-ins or the start of the slice.
It requires an immutable memory boundary and rejects control transfers. The
caller attests that stores and other effects outside the selected slice can be
omitted. The dependency model accounts for every physical vector lane and the
read-before-commit rule. RAW and WAW hazards require a gap of at least one
cycle. WAR hazards may coissue. Two writes to the same scratch word in one
bundle are rejected. CP-SAT retimes the existing operations with their fixed
scratch placement and per-engine capacities.

| Profile | ALU/VALU/LOAD/STORE/FLOW | Full-group cycle bounds | Even-only cycle bounds |
| --- | --- | --- | --- |
| Full | 12/6/2/2/1 | 6–6 | 5–5 |
| Half | 6/3/1/1/1 | 9–9 | 5–5 |

Each parity stream has four overlapping VLOAD destinations that force distinct
cycles. At full capacity both streams can load in parallel, then use the single
FLOW slot in consecutive cycles. At half capacity the eight loads require eight
cycles and the last select requires at least one more. The original-order and
retimed schedules replay successfully on the frozen machine and agree with the
independent root and child formulas.

## Reproduction

Keep the verified donor capture local. Pass its JSON path to `--kernel`.
The report records the issue times, cycle bounds, capacities, and replay count.

```sh
uv run python -m scripts.research.reduced_exact \
  --kernel /path/to/880.kernel.json --spec scripts/research/reduced_880_group.json \
  --seconds 30 --seeds 128 --out /tmp/ape-reduced-exact-result.json
uv run pytest -q tests/test_reduced_exact.py
```

Use `reduced_880_even.json` for the four-packet slice. The archive tooling can
verify or import local captures. [Archive instructions](public-kernels/README.md)

## Reducer input

`--kernel` takes JSON with an `instrs` list of native bundles. The `--spec` JSON
has the following fields.

- `start_pc` gives the inclusive beginning of the backward scan. `endpoints`
  names `[bundle_index, engine, slot_index]` references and `lanes` within their
  output. A `slots` list of unique references also accepts a preselected slice.
- `live_in_words` gives explicit scratch cutpoints. A selected instruction
  cannot overwrite one. Scratch words without earlier writers are also live-ins.
- `memory_immutable` must be true for backward extraction. The isolated slice
  assumes no intervening writes to input memory.
- `pointer_words` identifies inputs initialized to aligned or overlapping
  packet locations for replay. The caller accounts for any address offsets.
- `boolean_words` identifies scratch inputs initialized to 0 or 1.
- `observables` identifies the exit scratch words to compare. All memory must
  retain its entry image.
- Optional `program_sha256` pins the instruction-list digest. `oracle` selects
  the independent formula for a pinned 880 fixture.

## Compact matched replay

The four-packet slice touches 39 distinct original scratch words. An injective
renaming fits that exact span by preserving the packet/state overlap in words
0–14, predicates in 15–22, and children in 23–30. Pointers and root XOR outputs
interleave in words 31–38. The same addresses are used by the independently
compiled packet program and the two literal references. The independent
compiler reaches 4 cycles at full capacity and 5 at half capacity. The fixed
nine-operation donor reaches 5 cycles at both. Each variant passed 4,096
matched cases per profile. [Matched comparison](warm-reference-comparison.md)
