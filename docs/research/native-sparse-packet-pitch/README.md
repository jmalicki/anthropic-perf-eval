# Sparse physical row pitch in native packet SSA

A linear mirrored packet record can now specify `pitch` independently of
`stride`. The latter still describes the staged row width, including any
explicit padding. For example, a D3 row with three fields, offset 240 and
pitch 20 starts at `Indices + 240 + 20*j`. Setup writes eight aligned
vector blocks rather than materializing the gaps between rows. Each packet
VLOAD still reads eight consecutive words from its selected row. The
memory dependency model uses the actual union of those windows, including
the unused lanes, and does not introduce a WAR edge for a gap between them.

The compiler checks the input lease separately for every full read extent
and for the aligned setup writes. Two tables with intersecting logical
spans can coexist if their actual setup writes do not touch. Conversely,
padding in a setup store can make two tables collide when their live fields
are disjoint. Sparse pitches have their own checked configuration scope.
The ordinary dense and bilinear packet initializers share the same block
construction they already use. A linear carry uses the physical pitch
when constructing its coefficient, and the native Tree-target carry uses
the Tree header pointer for the destination bias.

## Original full native compiler controls

These measurements use the original compiler at
`75405380706769df6ea417e4f09838821a29575b`.

The controls use height 10, batch 256 and 16 rounds, including another D3
lookup at R14. The sparse arm places D3 at `Indices + 240 + 20*j` and D5 at
`Indices + 80 + 5*r` for their respective heap ordinals. The frame-preserving
comparison keeps the rest of the options fixed and changes the D3 pitch
from 3 to 20. The graded comparison stages a normal packed native D7 table
at Tree+127. It compares the ordinary reconstructed R7 rank against the
same sparse D3/D5 layout with a modular address carry from the physical D5
pointer. The D7 layout and the R5 carry are identical between the graded
arms. The packed native D7 control uses its three normal record fields
and native suffix corrections. The checked physical field-port experiment
in #801 uses different D7 windows, so this native comparison does not
measure its final `P00` instruction count or turnaround.

| Arm | Native Greedy cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Compact frame-preserving | 1,105 | 9,849 | 6,423 | 1,876 | 321 | 55 |
| Sparse frame-preserving | 1,104 | 9,902 | 6,421 | 1,878 | 323 | 60 |
| Sparse graded, reconstructed rank | 1,088 | 10,412 | 6,321 | 1,724 | 443 | 108 |
| Sparse graded, carried pointer | 1,091 | 10,488 | 6,346 | 1,721 | 481 | 108 |

The ordinary rank comparison retains the branch rank through earlier
updates and feeds it to the R7 lookup. The carried version instead feeds
the actual R5 address to the rebasing FMA. The allocator reports the
following half-open live intervals. Peak words are measured for each row
of this table separately and should not be added together.

| Graded Greedy live values | Rank arm word-cycles / peak words | Carry arm word-cycles / peak words |
| --- | ---: | ---: |
| R5 packet pointer | 5,328 / 40 | 12,120 / 48 |
| Rank feeding the R6 update | 8,552 / 32 | — |
| Rank feeding the R7 lookup | 28,008 / 120 | — |
| R14 lookup rank | 768 / 8 | 784 / 8 |

The rank and carry arms both form a new R14 rank. Its longest live interval
is five cycles in each native Greedy schedule. The carry therefore removes
some rank pressure while increasing the R5 pointer's lifetime. The measured
native packed Tree example favors the reconstructed rank.

The matched native CP-SAT runs used one worker, seed 0 and one nominal
deterministic unit per arm. Each reached its deterministic limit.

| Graded arm | Incumbent / model bound | Deterministic units consumed | R5 pointer word-cycles / peak words |
| --- | ---: | ---: | ---: |
| Reconstructed rank | 1,089 / 1,017 | 1.059105 | 6,704 / 40 |
| Carried pointer | 1,095 / 1,021 | 1.063095 | 13,112 / 56 |

The rank arm's two R7 rank stages accounted for 7,384 and 22,528
word-cycles, with peaks of 32 and 104 words individually. The R14 rank
again had a longest live interval of five cycles in each arm. The reported
bounds are for the configured native packed Tree models.

All four arms passed physical dataflow checking and replay on both benchmark
headers. Temporal SSA verification proved equality for the 256 observed words
of the frame-preserving controls and the 640 observed words of the graded
controls on each layout. The graded comparison includes the common staged
Tree writes and excludes the Indices workspace. Structural normalization
completed all four Greedy checks without SMT queries. The matched CP-SAT
exports also proved equality of 640 observed words on each header.

## Reconciled compiler controls

The reconciliation at `dc90e5a891ae92840f412ac9454504313ba01f2e` uses the
same physical pitch in the existing signed-stride carry. It preserves the
current Tree-target carry and the shared initializer for signed-product and
bilinear records. Sparse pitch applies to forward mirrored input records.
The compiler rejects sparse reversed rows and combinations with scattered
signed-product placement.

| Arm | Greedy cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Compact frame-preserving | 1,105 | 9,849 | 6,423 | 1,876 | 321 | 55 |
| Sparse frame-preserving | 1,104 | 9,899 | 6,421 | 1,878 | 323 | 60 |
| Sparse graded, reconstructed rank | 1,088 | 10,409 | 6,321 | 1,724 | 443 | 108 |
| Sparse graded, carried pointer | 1,091 | 10,485 | 6,346 | 1,721 | 481 | 108 |

All four Greedy arms passed native dataflow and physical replay. Temporal
SSA equivalence again proved 256 frame-preserving and 640 graded words on
each header with zero SMT queries. A separate frame-preserving sparse arm
with the certified four-immediate Values pointer policy and retained Index
header lane also passed dataflow and both physical replay profiles at 1,112
cycles. That arm exercises composition with #349.

With the historical settings and a one-unit deterministic budget, current
CP-SAT reported `UNKNOWN` for both graded arms. The rank arm consumed
1.068410 deterministic units and the carry arm consumed 1.074760. Both
complete native hints passed the solver's feasibility check. Neither
solver response reported an incumbent or an informative bound. With a matched
two-unit deterministic budget and the other settings held fixed, both native
CP-SAT arms produced replayed schedules.

| Graded arm | Incumbent / model bound | Deterministic units consumed | R5 pointer word-cycles / peak words |
| --- | ---: | ---: | ---: |
| Reconstructed rank | 1,089 / 1,017 | 2.160564 | 6,704 / 40 |
| Carried pointer | 1,095 / 1,021 | 2.184520 | 13,112 / 56 |

## Sparse and split setup addressing

The merge with main at `25d012717` uses one setup-block address calculation.
Sparse rows supply an aligned offset in their physical region. Split signed
tables map that offset through the Tree and Indices tiles. Dense tables
translate a logical word through their storage layout. The access-plan
checker rejects a sparse pitch alongside a signed-product or bilinear table.
For a split table it also checks that every full vector read fits one tile.

At merge `18c3f5bde`, all nine Rust tree-span tests and 27 Python checks
passed with the native module built from that merge. The Python checks
include the full sparse layouts at height 10, batch 256 and 16 rounds,
split-tile replay, and rejection of an observable late Tree read.

```sh
scripts/test.sh rust-shallow tree_span_tests
python -m pytest -q tests/test_sparse_packet_pitch.py tests/test_bilinear_records.py tests/test_packet_store_source_view.py
python -m pytest -q tests/test_tree_resident_records.py -k split_signed
```

## Reproduction

```sh
PYTHONPATH=. python docs/research/native-sparse-packet-pitch/compare.py <new-greedy-output>
# Run the CP-SAT comparison under the solver slot.
PYTHONPATH=. python docs/research/native-sparse-packet-pitch/compare.py <new-cpsat-output> --graded-only --deterministic-time 2
python -m verification.ssa_equivalence <new-greedy-output>/sparse-rank.json <new-greedy-output>/sparse-carry.json --temporal-memory --values-only --shape 16 256 10 --samples 4 --node-budget 0
pytest -q tests/test_sparse_packet_pitch.py
```
