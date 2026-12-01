# Sharing the terminal D3 packet table

At round 14 of the 16-round native kernel, every lane loads an eight-word
window at one of eight three-word records. The records hold the adjusted D3
root and its two adjusted D4 children. The startup already reads the 24
original tree words and emits their adjusted scalar versions for the three
shallow-table stores. The scratch provider reuses those versions. It needs no
additional memory effects and keeps the original provider for the remaining
groups. Its two-group build frees **27 LOAD issues outside D5–D9** when used
with the existing arithmetic-first literal policy. A three-group build frees
**32** after restoring three startup literals to LOAD. Both credit choices
fit the traced 861 setup issue budgets with matched native ALU-to-VALU
rebindings, before the handoff adapters. The native mixed kernels run
slower than the 895 control.

## Field identity and issue costs

The three existing path predicates are Boolean and ordered oldest first.
The left edge has predicate one. At each binary mux that selects among
records in heap order, one selects the earlier half. Applying this
recurrence to each field picks the same three words as the dynamic VLOAD.
At any leaf pair, `right + bit * (left - right)` is the same mux over
unsigned 32-bit words, including wraparound. The D3 hash sees the same
incoming state XOR adjusted parent. For D4, selecting a child before
XOR gives the same result as selecting between two copies of the state
XOR each child. The existing D4 branch chooses between the same left
and right values. The layout uses record field roles and path predicates
throughout, so the header length enters only through the existing packet
setup. The provider is restricted to a terminal legacy D3/D4 visit after
wrap. In the first visit, the original packet address can feed the D5
address recurrence.

Each switched group retires eight dynamic VLOADs, three address VSELECTs,
one vector address FMA, eight scalar root XORs and 16 scalar child
XORs. Its old one-slot D4 child selection remains an issue obligation.
There are seven binary muxes for each of the three fields. With `g`
switched groups and `m` common FMA leaves out of twelve per group, the
constructor issues 24 broadcasts and `m` scalar differences. This gives
the following scoped delta when both new XORs bind to VALU. All engine
counts are issued slots.

| Engine | Delta |
| --- | ---: |
| LOAD | −8g |
| STORE | 0 |
| FLOW | (18 − m)g |
| ALU | m − 24g |
| VALU | 24 + (1 + m)g |
| Pooled arithmetic | 192 − 16g + (8g + 1)m |

The formula uses the incumbent's R14 address tree and R15 packed-XOR
lowering. It applies to both fixed-header arms. This construction exposes
all three fields before the D3 hash produces the D4 predicate. Scalar-only
scratch muxes multiply the mux issue count by eight, and scratch has no
indirect read. A separately materialized reload can read the staged packet
table with three fixed VLOADs. Giving those reads existing address
operands reduces the credit to `8g − 3`. Fresh raw-tree acquisition can
also use three VLOADs. The priced form uses two scalar address additions,
one FLOW base addition and 24 scalar XORs to build the adjusted words.
These two acquisition variants are count screens. The native build uses
the original scalar producers.

A branchless paired memory lookup could also return two records in one
VLOAD by indexing an ordered pair. At a fixed six-word stride, that atlas
takes 384 field words and two more words of readable padding. It needs a
new lease beyond the 256-word Indices region, or a smaller layout with a
different decoder. A useful comparison would need to charge its stores,
key arithmetic and memory epochs against the live shallow table, deep
banks and final Values stores. The emitted provider needs none of those
additional effects.

## Full native measurements

The controls and switched builds retain the 32 matched D5 address
forms. The fixed arms use the same settings as the 895 controls.
`alu-first` independently rebinds the same literal versions. In both
mixed arms, the retained-cut proof finds nine retained LOAD literals
rebound to ALU, three to FLOW, one moved from FLOW to LOAD and five from
FLOW to ALU. Net retained startup credit is 11 LOAD and three FLOW at a
cost of 14 scalar ALUs. Two other LOAD savings in the complete images
belong inside D5–D9 and stay outside the exterior credit.

| Native fixed arm, either header | Cycles | Peak scratch | Whole LOAD | Exterior LOAD relief | Exterior FLOW added | Exterior pooled lanes added |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 895 control | 895 | 1501 | 1684 | 0 | 0 | 0 |
| Groups 0 and 1, all FLOW leaves, arithmetic-first literals | 945 | 1493 | 1655 | 27 | 33 | 174 |
| Groups 0–2, three FMA leaves, arithmetic-first literals | 953 | 1501 | 1647 | 35 | 42 | 233 |
| Groups 0–2, two FMA leaves, three literals restored to LOAD | 958 | 1501 | 1650 | 32 | 42 | 208 |

The restored build starts from the two-FMA native schedule at 956 cycles.
The three restored literals each have an original LOAD encoding and a
current FLOW encoding. The first twelve original bundles use both LOAD
slots, so the experiment places the three literal LOADs in two startup
bundles. Scratch version tracing establishes that all three destinations
can be written before the original first bundle, and that each original
FLOW read initial zero. The remainder of the native schedule keeps its
issue order. Whole-kernel symbolic replay checks the reinserted image.

The two-group build holds up to 24 staged scalar words and 192 broadcast
words. On the seven-word arm the scalar lifetimes span cycles 35–244 and
the broadcast intervals span 236–391. On the three-group arm those spans
are 35–238 and 231–420. These intervals come from native allocation, which
also accounts for path and hash state. A portable two-group build fits
both headers on one straight-line tape when the greedy in-flight limit is
24. It runs 913 cycles, issues 1,655 LOADs and peaks at 1,533 scratch words.
The same early portable selection with the original scheduling limits
can exceed scratch. A separate portable materialization selects groups
28–31 and uses eight FMA leaves. It issues 1,652 LOADs in 963 cycles and
peaks at 1,485 scratch words, but its selector-only count exceeds the
arithmetic budget below.

Replay used 16 full-u32 cases per valid layout, exercised all 16 D3→D4
edges in the selected groups, and checked the final Values and protected
memory including a randomized suffix. Machine-to-SSA replay proves the
native allocations on the matching layouts for both fixed mixed arms.
The two-group seven-word build also passes the eight strict frozen tests.

## Combining the exterior credit with observed 861 setup

The joint model uses the [woven 860 cut and measured 861 setup](d5-d9-slot-budget.md).
After the known original-tree source matches the observed setup needs 26
additional LOAD slots on either layout. The 18-slot sensitivity uses the
optimistic original-word cover and gives the six written versions zero
LOAD cost. In both cases the screen charges the observed ALU, VALU,
STORE and FLOW issues, including all eight lanes of every touched VALU
slot. CP-SAT selects one exterior recipe across nine observed donor
traces. For the materialized mixed choices it keeps the donor's engine
binding and uses matched native vector variants. For the separate
selector-only sensitivity it may grant ideal packs of eight donor ALU
instructions.

| Target exterior LOAD relief | Chosen witnessed exterior recipe | LOAD relief | Seven-word residual pooled arithmetic / FLOW |
| --- | --- | ---: | ---: |
| 18, 26 or 27 | Two groups and retained literal rebindings | 27 | 49 / 9 |
| 28 or 29 | Three groups and three restored literals | 32 | 15 / 0 |

The residuals are worst across the traced paths and include no new
handoff or frame cost. On the eight-word layout the pooled residuals are
59 and 25, with the same FLOW residuals. STORE demand is at most 636,
leaving 1,048 or 1,049 at this cut. In the observed setup accounting at
26-slot deficit, the two-group recipe leaves one LOAD and the three-group
recipe leaves six. At 29-slot sensitivity, the three-group recipe leaves
three. The setup audit reruns original-word ownership on the mixed
programs and preserves the three exact source overlaps on seven words
and zero on eight. The optimistic original-word floor gives a 17–19
LOAD deficit across nine traces. The 18-slot figure was common to the
original three traces, and the two-group recipe also covers 19.

Four groups would cover 26–29 without literal rebindings. At least eight
of twelve leaves per group would need arithmetic to meet all the sampled
FLOW limits using a uniform leaf lowering. That costs at least 392 pooled
lanes for four groups, while the tightest seven/eight-word margins after
charging full donor vector widths are 223/233. On the original three
traces, three groups with four FMA leaves covered the 18-slot sensitivity
with zero arithmetic headroom on seven words. The nine-seed set has a
larger arithmetic maximum. Each direct scratch, staged-reload and
fresh-tree screen now fails the 18-slot sensitivity under the observed
non-LOAD costs.

The matched native vector alternatives are existing exterior hash
operations. The audit matches the opcode, vector operand and result
identities, and round/group tags across schedules. It checks that the
old issue has all eight scalar lanes, the new issue has one VALU, and
all these physical slots are retained. Each new instruction already has
contiguous vector views in the validated mixed allocation. The audit
excludes the operations and operands changed by the exact woven
constructor. On seven/eight words the two-group build supplies 251/250
such sites and CP-SAT selects 35/34. The restored three-group build
supplies 267/266 sites and CP-SAT selects 33/31. Each selection is common
to all donor traces and moves no donor lane. The counts grant a new
allocation and schedule for that subset. The materialized native
calendars use many additional VALU bindings across the retained scope.
With their complete actual bindings fixed, they leave fewer than the
donor's 207 VALU slots.

On the original 895 native controls, all 251/250 two-group vector
alternatives already have consecutive physical operands. The scratch
version audit finds zero free VALU issues within their individual
windows on the fixed calendars. Allowing extra bundles places 35/34
rebindings at 928/927 cycles on the native controls. The emitted vector
instructions read the original scratch versions and write the original
destinations with zero copy instructions. The repair preserves the order
of neighboring instructions. Both tapes pass machine-to-SSA proof and
16 full-u32 matching-layout replays. This measures the rebinding on the
control with extra issue time.

The issue fit precedes port and frame costs. The raw D10 endpoint can
use the donor node address directly under the verified readout
encodings. Two explicit lazy-to-true C5 XOR restorations in the fixed
hash contract would consume 512 lanes. They exceed the two-group
residual by 463/453 lanes and the restored three-group residual by
497/487 lanes on the seven/eight-word layouts. Even one 256-lane
conversion exceeds each remaining budget. The donor also modifies 518
protected words. The arithmetic rebinding resolves the issue-engine
split of the setup-inclusive cone, while the port conversions and frame
remain unresolved.

## Reproduction

The [count and timed rebinding receipt](r14-shared-packet-receipt.json)
records the nine setup demands, matched source counts and selected
logical operation IDs for both layouts.

Build the release extension, capture the two 895 fixed controls with
`scripts.research.dual_header_deep`, and use the `--setup-loads` trace
from the D5–D9 study for `$DONOR`. The mixed build and count checker are
independent of one another.

```sh
for header in 7 8; do
    uv run python -m scripts.research.shallow_scratch_packets --out "$OUT/mixed" \
        --header "$header" --groups 0 1 --const-policy alu-first --prove-ssa
    uv run python -m scripts.research.shallow_scratch_packets --out "$OUT/mixed" \
        --header "$header" --groups 0 1 2 --fma-leaves 2 --const-policy alu-first --prove-ssa
    uv run python -m scripts.research.shallow_scratch_credit --header "$header" \
        --control "$OUT/arms/$header" --two "$OUT/mixed/$header-0,1-fma0-alu-first" \
        --three "$OUT/mixed/$header-0,1,2-fma2-alu-first" --public "$DONOR" \
        --restored-kernel "$OUT/mixed/$header-restored.kernel.json"
done
uv run python -m scripts.research.shallow_scratch_packets --out "$OUT/mixed" \
    --groups 0 1 --const-policy alu-first --groups-in-flight 24 --prove-ssa
uv run python -m scripts.research.pinned_native_hash_rebinding --header 7 \
    --control "$OUT/arms/7" --candidate "$OUT/mixed/7-0,1-fma0-alu-first" \
    --out "$OUT/rebound-7" --groups 0 1 --count 35 --insert-gaps
```
