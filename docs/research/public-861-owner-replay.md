# Public 861 D5→D7 bank handoff for two groups

The warm frozen replay covers public 861 items 0–15 on reducer seed 1. It
starts before PC84 and ends after PC153. The full pinned donor runs for 861
cycles and matches all 256 graded Values words. The reduction retains 483
slots at their original PCs. Its 507 scratch and 184 memory live-ins are
restored at PC84, with the first 84 executed bundles outside the measured
boundary. Seed 1 exercises both surviving cover versions in one execution.

| Frozen group | D6 old-bank load | Following-owner VSTORE | D7 successor load | Surviving cover word and its D7 consumer |
| --- | --- | --- | --- | --- |
| Items 0–7 | PC91 slot 1 | PC91 slot 1 | PC116 slot 1 | Memory word 2065 → item 0 |
| Items 8–15 | PC98 slot 0 | PC99 slot 1 | PC135 slot 0 | Memory word 2081 → item 8 |

Slot numbers are zero-based within the engine. The group 0 load observes
pre-bundle memory. Each successor load consumes eight packet pointers for
its group's eight D7 node gathers. One word in each reload comes from the
listed VSTORE. The other seven come from later writes. Lane-specific
provenance checks the actual selected operands and traces each D7 node back
to its group's successor load and each D7 state back to the corresponding
D6 mix. The D6 XORs issue at PCs 92 and 99. The last D7 XOR issues at PC153.

The tape-free replay rechecks the committed old-load values, both eight-word
VSTORE payloads, both successor-load values, and the source version of each
surviving word. It checks 16 raw memory words at PC153, the two eight-word
windows starting at 2065 and 2081. At this exit those windows have later
owners, with the last commits at PCs 153 and 142 respectively. The raw
event checks cover the intermediate stores even after subsequent overwrite.

## Shared logical contract

The warm inputs are the 16 D5 parent indices, their 16 post-D5-hash u32
states, and the first 255 raw tree nodes. The tree is immutable. In this
canonical memory layout `[0,255)` holds the tree, `[255,271)` holds the D6
pre-hash XORs, and `[271,287)` holds the D7 pre-hash XORs, both in item order.
All output words start at zero. For each input `(parent, state)`, compute
`d6 = 2*parent + 1 + (state & 1)`, `mix6 = state ^ tree[d6]`,
`next_state = hash32(mix6)`, `d7 = 2*d6 + 1 + (next_state & 1)`, and
`mix7 = next_state ^ tree[d7]`. The output words are `mix6` and `mix7`.

The literal compiler emits native scalar indexing, word loads, both XORs,
the full D6 hash, and explicit output stores from this contract. Its frozen
run and semantic interpreter match the entire canonical memory image. The
donor exposes the 32 canonical output words by projecting physical XOR
results at commit, before register reuse. All 32 match the literal result.
The literal executes 594 frozen cycles for its own warm layout.

An exact physical ABI match requires the donor's relocated and biased packet
contents, the address mapping for those packets, the precomputed address
selectors and scratch carriers, and entry values for interleaved lanes that
feed the retained slots. For example, live-in memory word 14 contains
`2820036708` from the PC74 store; raw node 7 at frozen word 14 initially
contains `126614242`. Live-in scratch 967 contains the physical bank address
2067 from PC28. The following-owner words consumed at 2065 and 2081 are
physical packet bases 350 and 78. The logical contract supplies raw tree
nodes and lane state. The shared result is the 32-word output projection.
The raw bank frame belongs to the donor replay, with its warm setup supplied
by the observed boundary.

## Reproduce

Supply the pinned tape using the [archive procedure](public-kernels/README.md).
`prepare` verifies the whole donor on seed 1 and emits a local replay file.
`replay` takes only that file. `literal` runs from the seed without either
file.

```sh
uv run python -m scripts.research.public_861_owner_replay prepare \
  /path/to/861.kernel.json /tmp/861-owner-case.json
uv run python -m scripts.research.public_861_owner_replay replay /tmp/861-owner-case.json
uv run python -m scripts.research.public_861_owner_replay literal
uv run pytest -q tests/test_public_861_owner_replay.py tests/test_public_reference_reducer.py
```
