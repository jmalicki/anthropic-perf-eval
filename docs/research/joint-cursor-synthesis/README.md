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

## Timing across placements

`timing.py` minimizes the charged horizon with row starts and physical issue
times in the same CP-SAT model. It partitions the original menu into nine
timing families. The four signed multipliers share one instruction shape,
so their numeric choices remain free within the carry family. A selected
bank block pays both an address FLOW and a VSTORE. A field writer precedes
the store of its selected block. Every possible eight-word read follows
the stores it may overlap. The earliest load in each
stage therefore follows **every** field writer of that stage by at least
two ticks regardless of its block. These unconditional edges give
placement-independent earliest and latest bounds for issue counting.

Another bound counts FLOW issues before the earliest read of each stage.
Every source capture address, aligned store address, anchor, selected
bias/base setup, and first reader's Values address in that stage's prefix
must be issued at tick two or later and at least two ticks before the
first read. At least one aligned block is required per eight distinct
live words. At the 48-word lease the anchor→rank arm fills every usable
word. Its six bank stores are therefore compulsory. A per-block lower
bound on live words propagates this same property at other capacities.

`enumerate_timing.py` provides a second route for the two 48-word families
that end in logical rank. It enumerates their placements exhaustively
and groups layouts by the multiset of occupied-block signatures. A
signature records the number of copies from each of the six raw capture
VLOADs, the number of runtime anchors, and the stages whose full reads
touch that block. Two layouts in the same class have isomorphic issue
graphs. The corresponding raw copies and anchor writes can exchange
scratch destinations, and the corresponding bank blocks have identical
consumer edges. The checker applies the existing mandatory-window
propagation to one representative of each graph. Numeric addresses
remain distinct in each emitted tape and go through the usual
independent graph check and both-ABI replay.

The first timing sweep certified an interval of 33–34 cycles for the
48-word open grammar.
At horizon 32, the rank→rank family has 240 placements and 74 scheduling
signatures. The window tests exclude 32 signatures and CP-SAT excludes
the other 42. Anchor→rank has 80 placements and 20 signatures. The
window tests exclude 16 and CP-SAT excludes four. These two sweeps consume
30.628779 deterministic units in total. A 0.55-unit first pass is followed
by a four-unit no-hint refinement with window escapes for any unresolved
signature. Both anchor-bearing layouts with a second-boundary anchor
consume at least 46 live words and exceed the 44-word usable limit.
The five families with a signed carry have unconditional FLOW bounds of
at least 34 cycles. At horizon 33, the same enumeration and a
56.755236-unit sweep leave seven rank→rank signatures unresolved. All
other families and signatures are excluded at that horizon.

A rank→rank layout with starts `[40,36]`, `[33,30,27,24]`, and
`[21,18,15,12,9,6,3,0]` reaches 34 cycles. The chosen layout's timing
closes at 34 in 0.459050 deterministic units. It costs the same 263
physical issues as the earlier rank→rank layout at 36 cycles and the
earlier mixed layout at 35. Distinguishing their aligned-block
dependencies resolves the issue-count tie. The 34-cycle tape passes the
same 24 physical checks, with both ABIs and complete path coverage.

The independent 56-word rank-only tape remains a 34-cycle upper bound
for that larger lease. Its direct joint horizon-33 probe leaves rank→rank
and anchor→rank unresolved. The 48-word certificate uses its smaller
placement space.

## Exact 48-word optimum

The 48-word open grammar has an exact optimum of **34 cycles**. The
independently checked endpoint proof excludes horizon 33 for all 74
rank→rank signatures and all 20 anchor→rank signatures. The earlier
capacity and FLOW bounds exclude the seven other families. The archive
contains the exact rank→rank tape with 263 physical issues and 1,203
scratch words.

For a tentative issue tick `t`, every transitive predecessor with
path lag `d` has deadline at most `t-d`. Every transitive successor
with lag `d` has release at least `t+d`. The presolver intersects these
bounds with the current windows for all mandatory issues. An overloaded
engine interval or an empty window excludes the tentative tick. When the
tick is a current window endpoint, excluding it narrows the interval.
The checker replays the cut using direct graph edges and counts physical
issues whose complete windows lie in the claimed overloaded interval.
It requires an empty final window.

The proof uses the original fixed-arm edges, including both scratch
and finite-footprint memory dependencies. It takes 16,776 endpoint
probes, checks 2,114,779 unit-job window entries, and proves 11,248
endpoint removals. It consumes zero CP-SAT deterministic units. A
separate indexed Boolean decision experiment at four deterministic
units per case leaves all seven selected signatures unresolved at both
32 and 33 cycles. The indexed model admits the archived 34-cycle
calendar with every date fixed. It emits the same tape and outputs on
both ABIs. The endpoint proof also excludes all seven 32-cycle controls.

The reusable routine takes one mandatory one-tick issue per graph node,
with a fixed engine and nonnegative forward dependence lags. Caller
domains must have been proved for that arm. The verifier starts from
the original horizon and graph edges. The presolver bounds path
relaxations, endpoint probes, and scanned jobs. An unsupported graph
or exhausted budget returns the available sound domains. The
independent load/store control has a five-cycle schedule. Its feasible
calendars survive the cuts, both ABIs replay the same final memory,
and the four-cycle horizon is independently refuted.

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

The reduced timing proof and its physical upper can be reproduced directly.

```sh
export PYTHONPATH=.:packages/cpsat_lab
python docs/research/joint-cursor-synthesis/enumerate_timing.py
python docs/research/joint-cursor-synthesis/enumerate_timing.py \
  --horizon 32 --budget 0.55 --refine-budget 4 --output /tmp/cursor-proof32
python docs/research/joint-cursor-synthesis/enumerate_timing.py \
  --horizon 33 --budget 0.8 --refine-budget 4 --output /tmp/cursor-probe33
python docs/research/joint-cursor-synthesis/enumerate_timing.py \
  --horizon 34 --budget 0.8 --output /tmp/cursor-proof34
python docs/research/joint-cursor-synthesis/timing.py \
  /tmp/cursor-joint56 --capacity 56 --horizon 33 --budget 6
```

[timing-receipt.json](timing-receipt.json) records the enumerated proof
and replay hash. The horizon probes use one worker and seed zero.

Regenerate the exact proof and replay the archived upper bound together.

```sh
python docs/research/joint-cursor-synthesis/prove_timing.py \
  --upper-tape docs/research/joint-cursor-synthesis/optimal-34.json
```

[optimality-receipt.json](optimality-receipt.json) records the proof
work, selected decision controls, and exact tape hash.

The three-field payload, optional fourth field, and permission to change
both successor consumers limit the results to this reduced program. The
full 889 program still requires a separate proof with its 32 seven-field
D5 records and actual continuations.
