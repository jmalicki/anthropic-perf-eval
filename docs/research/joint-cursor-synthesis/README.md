# Joint synthesis of cursor encodings and packet layout

This is a complete reduced traversal of tables with two, four, and eight
logical records. Eight independent queries start from arbitrary input words.
Each outgoing bit comes from the selected record's payload. The output uses
three independent 32-bit words from every visited record. The same execution
has to work for both values of each outgoing bit. The program captures the
input records, builds the selected physical layout in a caller-provided
disposable bank, reads all three stages, and writes the query outputs. Header
and source payload memory are preserved. The two physical machines use their
own seven- and eight-word headers and runtime bank addresses.

## Encodings and cost

Each transition independently chooses how to form its next cursor.

| Encoding | Cursor | Paid operations specific to the encoding |
| --- | --- | --- |
| Logical rank | `bank + base + pitch * (2 * rank + bit)` | Rank update and address FMA per query, pitch literal and base setup |
| Runtime anchor | `loaded_anchor + tagged_delta * bit` | One anchor word per parent, formed from the real bank pointer and packed into the staged table, plus a vector FMA per query |
| Signed carry | `m * old_ptr + select(bit, bias_1, bias_0)` | Select and FMA per query, both biases rebased using `(1 - m) * bank` at startup and broadcast |

The model chooses signed collection pitches and concrete row starts, both
tag offsets, and one of `{-2, -1, 1, 2}` for each signed multiplier. A rank
used after a physical carry still has to be produced and carried. Each
anchor's even child may have its own independent row start. A signed carry
takes the parent's actual physical cursor as input. The emitted template
contains all source loads, scalar copies, anchor writes, aligned whole
VSTOREs, address supplies, LOADs, checksum arithmetic, and output STOREs. It
uses the fixed literal and setup shapes in `solve.py`; sharing supplies or
specializing the signed-carry sequence is outside this grammar.

The constraints distinguish occupied payload and anchor words from the
eight-word physical read. The staged bank's whole writes are aligned and
each VLOAD must fit entirely in it. Different records have disjoint live
words. Padding may cross other records and is unused except for scratch
lanes in vector arithmetic whose outputs have no readers. The Lower emitter
reserves those scratch lanes. Every overlapping setup VSTORE precedes a
query read which could touch it, across all logical states. The original
rank-only encoding remains in the open menu.

The layout objective is lexicographic. It first minimizes the largest
per-engine issue-count lower bound, then total issued slots. The script
independently enumerates the 36 menu pairs and prices the minimum number
of eight-word blocks implied by their live words. A concrete layout with
this relaxed cost certifies a work optimum in the grammar. Timing is a
separate one-worker deterministic solve on each chosen layout and exact
emitted instruction multiset. It includes scratch dependencies and the
finite memory edges above. It preserves the actual re-emitted opcodes and
checks the graph before machine replay. Its bounds apply to that layout
and graph, while the open work optimum can tie with other layouts.

## Capacity control

Two anchor boundaries need 48 independent live words, from 42 payloads
and six anchors. An eight-word load at most starts at `capacity - 8` and
the widest live record occupies four words. The highest live word is
therefore at most `capacity - 5`. This gives 44 possible live words in a
48-word bank and proves the two-anchor arm impossible in this geometry,
regardless of its chosen pitches or offsets. A wider bank is a positive
control for physical admission. This bound assumes that all stages share
the immutable bank lease. Phased overwrites, a separate bank, and encoding
arbitrary payload words are outside its scope.

## Results

The table shows the independently certified work optimum for each menu and
the retiming result for its selected physical layout. Work is listed as
issue-count lower bound followed by total slots. The fixed-calendar column
gives charged cycles and the solver lower bound in parentheses.

| Lease | Arm | Selected cursors | Work | VALU / FLOW | Scratch words | Fixed calendar (bound) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 48 | Original | Rank, rank | 25 / 263 | 47 / 23 | 1,203 | 36 (36) |
| 48 | Open | Anchor, rank | 25 / 263 | 46 / 24 | 1,194 | 35 (33) |
| 48 | First anchor required | Anchor, rank | 25 / 263 | 46 / 24 | 1,194 | 35 (33) |
| 48 | First signed carry required | Carry ×2, rank | 32 / 275 | 48 / 32 | 1,278 | 43 (43) |
| 48 | Two anchors required | Infeasible | | | | |
| 56 | Original | Rank, rank | 25 / 263 | 47 / 23 | 1,203 | 34 (34) |
| 56 | Open | Anchor, rank | 25 / 263 | 46 / 24 | 1,194 | 35 (33) |
| 56 | First signed carry required | Carry ×2, rank | 32 / 275 | 48 / 32 | 1,278 | 43 (43) |
| 56 | Two anchors required | Anchor, anchor | 27 / 249 | 29 / 27 | 1,057 | 40 (40) |

Every feasible arm uses six aligned setup VSTOREs and eight output STOREs.
The 48-word mixed layout pays one additional FLOW and retires one VALU
relative to the rank layout. The 56-word two-anchor layout retires 18 VALU
issues relative to its rank control and pays four more FLOW issues. Its
charged optimum increases by six cycles. The first signed-carry template
spends nine extra FLOWs relative to rank and reaches a 32-cycle
resource-count floor before dependencies.

The open 48-word arm runs one cycle faster than its selected original
control. The open 56-word choice takes one more cycle than its selected
original control at the same issue objective. The work objective breaks
neither that tie nor differences between row placements. The mixed
fixed-calendar gap remains two cycles after the eight-unit budget. Exact
consumption, bounds, chosen layouts, work counts, and tape hashes are in
[receipt.json](receipt.json).

## Reproduce

```sh
PYTHONPATH=.:packages/cpsat_lab python docs/research/joint-cursor-synthesis/solve.py \
  /tmp/joint-cursor-synthesis --budget 4 --clock-budget 8
```

The command emits a receipt and an executable tape for each feasible
layout. Both solvers use seed zero and one worker. Each physical tape runs
on four seeded inputs and all eight combinations of path bits on each
header ABI. The run checks the cursor-anchor words, stored payloads,
unchanged input prefix, complete outputs, and charged machine cycles.

The three-field payload, optional fourth field, and permission to change
both successor consumers limit the results to this reduced program. The
full 889 program still requires a separate proof with its 32 seven-field
D5 records and actual continuations.
