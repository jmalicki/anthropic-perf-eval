# Child-only staging for an R14 finite dispatch

The public 861 program handles the last 32 R14 nodes with sixteen indirect pair
dispatches. The visited cases read their roots directly from eight scalar
`XOR` definitions at ticks 29–39. Those definitions share one original-tree
`VLOAD` of Tree[7..14] at tick 27 and one mask from `add_imm` at tick 3. The
case XORs combine these resident encoded roots with the live R13 hash
representation. The trace follows actual reaching versions on seeds 123 and
9241. [Reaching-version receipt](public-roots.json)

The existing case audit checks the eight possible operand versions at
each visited case and the paired child stores, including the child not
selected on that path. [Two-region trace and operand audit](../two-region-stage1-dispatch.md)

| Public tail work | Executed issues |
| --- | --- |
| Dispatch target FMAs | 2 VALU across all 16 targets |
| Case root mixing and jumps | 32 scalar ALU and 17 FLOW including rejoin |
| Both R15 children | 56 STORE and 8 VSTORE, writing 120 word versions of which 64 reach LOAD readers |
| R15 consumer | 9 VLOAD, 1 literal LOAD, 4 VSELECT, plus address and XOR work |
| Entire paid late cone | 189–207 ALU, 21 VALU, 15–16 LOAD, 68–72 STORE, 41–42 FLOW |

The public R15 predicate becomes available after hashing the R14 result. The
case key alone therefore leaves both children live. On both replayed public
paths the whole donor changes 518 protected words. The existing region audit
prices the donor as observed, with its header and tree writes. The experiment
here uses a separate typed disposable Indices lease and charges the full
physical width of each store. [Public frame audit](../public-861-dispatch.md)

## Finite lookup and storage change

The pinned ordinary 883 SSA proves 32 R14 lookup groups on each supported
header. Each group's eight possible records contain
`[encoded left child, encoded right child, encoded root]`. Three separating
predicates give the same reverse row order, and the temporal proof traces the
words to immutable tree origins and the actual dominating table writes. For
R14 the roots are Tree[7..14], the children are Tree[15..30], and the common
XOR mask is `0xb559d609`. This supplies a real source field layout for the
reduced experiment. The reduced program keeps the canonical three-key
interface and uses its explicitly backed local lease. [Canonical SSA proof and export](../ssa-gather-fields/packed-lookup.md)

The earlier R14/R15 dispatch studies cover scratch promotion, case
widening, target/key reuse and the case-plus-hash consumer. The earlier
terminal parity, polynomial selection and LOAD-window studies cover
different representations or count bounds. Here the memory-backed chain
keeps the case XOR and issues the same two VSTOREs per stage, but the
staged record holds only the adjacent child pair. Consecutive stores begin
two words apart. Their first two lanes are final and later stores replace
earlier trailing lanes in physical order. The last six trailing lanes
remain inside the declared lease. The consumer reloads two full vectors
per eight items and selects the child using the actual post-hash predicate.
The prior three-word memory arm reloads three vectors per group.
[Prior paid dispatch arms](../dispatch-choice-schedule/README.md) ·
[Wider scratch-promoted cases](../dispatch-choice-schedule/wide-lookup.md)

The transformation requires separate root consumption in every case,
identical output slots in every variant, a finite case chain with a fixed
store order, and private write space for the entire eight-lane effect.
The two child fields must be adjacent in the source scratch row. The full
source view must be inside physical scratch even for padding. Any added
consumer of the old memory footprint fails admission. The all-path
verifier checks both child fields, every protected memory word, and the
retained real hash consumer. Physical replay runs both Machines with both ABI
images, two seeds per image. The lookup setup, address literals, full
native flow chain and competing LOAD work all occupy real engine slots.
The fixture starts with typed resident lookup inputs and an existing table.
The full kernel still requires placement of a compatible lease and a
compiler-side control region.

## Matched measurements

The fixed controls each solve their own schedule. The open CP-SAT model
chooses exactly one optional issue graph and schedules it jointly with the
common LOAD work and one finish objective. It is a single solve per layout
with all three alternatives live. Cycles and lower bounds were identical
across the two ABI images. The deterministic budget was 2.0 per solve. The reported open four-group run
consumed 2.02539 deterministic units and retained a one-cycle gap. Its
lower bound and the separately replayed 63-cycle forced tape certify a
63-cycle optimum for the three measured alternatives together.

| Work | Original gathers | Original stride-three chain | Forced child-only chain | Open |
| --- | ---: | ---: | ---: | ---: |
| 1 group, 20 competing LOADs | 23 / 23 | 24 / 24 | 24 / 24 | 23 / 23, gathers |
| 4 groups, 80 competing LOADs | 64 / 64 | 65 / 65 | 63 / 63 | 64 / 63, child-only |

| Four groups | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original gathers | 96 | 72 | 128 | 0 | 16 |
| Original stride-three chain | 107 | 82 | 129 | 32 | 57 |
| Child-only chain | 103 | 82 | 125 | 32 | 57 |

Child-only staging saves four LOADs and four scalar address adds relative
to the stride-three memory arm. Compared with gathers it requires 32
more STORE and 41 more FLOW issues in this four-group fixture. The prior
scratch-promoted study reaches 58 cycles at width two and 55 at width four
under the same count of competing LOADs. The compact memory arm provides a
choice if retaining both children in scratch incurs a separately measured
allocation or copy cost. There is no full-kernel cycle claim.
[Measured calendars, deterministic bounds and physical replay](receipt.jsonl)

## Reproduce

From the repository root, set `PUBLIC861` to the cached public tape and
`SSA` to the ordinary compiler export described in the canonical proof above.
The trace validates the pinned public digest. The packed lookup verifier
authenticates the full canonical SSA before the reduced experiment imports
the inferred field ordering.

```sh
PYTHONPATH=. python docs/research/dispatch-child-pairs/public_roots.py "$PUBLIC861"
SSA_SHA=84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b
PYTHONPATH=. python -O docs/research/ssa-gather-fields/packed_lookup.py "$SSA" \
  --sha256 "$SSA_SHA" > lookup-proof.json
for groups in 1 4; do
  python -m scripts.build_slot run --slot S --who child-pairs --purpose dispatch-study --minutes 5 -- \
    python -m scripts.research.dispatch_child_pairs --lookup-proof lookup-proof.json \
    --groups "$groups" --loads "$((20 * groups))" --budget 2
done
```
