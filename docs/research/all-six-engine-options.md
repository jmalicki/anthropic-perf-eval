# Arithmetic engine choices for the all-six boundary

The all-six Stage 1 selection uses the public 861 producer at every exterior
section and the deep boundary. Its native side retains the hash core. After
startup DCE, the engine split needs **22 vector-to-scalar shifts on W7 and
23 on W8** at 860 cycles. One common set of 23 witnessed native hash
lowerings fits both ABIs on all nine observed paths.

## Exact ownership

The audit decodes the all-six issue membership tables from the whole-tape
and startup receipts. It checks the shape, exact issue digests and counts
against the woven guarded path. The native complement excludes the deep
replacement, all six closed exterior cuts and each seed's startup DCE.
The donor charge is the disjoint union of its deep set and its incremental
all-six set. The audited literal rebindings, raw reads reused from native
startup and both 256-lane C5 restorations retain their original prices.

The W7 maximum is 10,101 ALU and 5,182 VALU slots, for 51,557 pooled lanes.
W8 reaches 10,091 ALU and 5,183 VALU slots, for 51,555 pooled lanes. Seeds
2, 17 and 2026 give the highest STORE demand. Seed 42 gives the highest
FLOW demand. The extrema are across paths and need not occur on one path.

## Source-bound alternatives

The eligible operations are binary XOR and logical right shift in the
retained native hash core. Each starts as one VALU on the 895 native
control. The archived 945 mixed compilation independently emits the same
SSA owner, including the same vector operands, result and region, as eight
ALU slots. The audit projects the control operation through woven
compaction and matches its actual guarded physical operands. Each
destination and input has a contiguous eight-word view, and a destination
may alias an input only at the same lane. Both the VALU and its scalar
lowering use the same opcode at these word addresses. The scalar form
needs eight ALU slots and releases one VALU slot with zero moves,
broadcasts or memory effects.

Each ABI has 171 eligible operations after intersecting all nine survivors,
95 XORs and 76 shifts. Among them are 116 shared logical SSA operations
with matching operand and result identities across the two ABIs. These
candidate IDs and their physical forms come from the native hash and
remain separate from the donor, literal and C5 producer alternatives.
The earlier 945 scratch-packet choice supplies the evidence for the
scalar bindings. The all-six membership supersedes that packet choice.

CP-SAT selects concrete owned operations under each ABI's per-seed ALU,
VALU, LOAD, STORE and FLOW caps. A single static subset covers all nine
inputs. The shared run also requires the same logical owners under both
header layouts.

| ABI | Feasible number of scalarizations | Peak ALU / VALU at minimum | Peak ALU / VALU at maximum |
| --- | ---: | ---: | ---: |
| W7 | 22–27 | 10,277 / 5,160 | 10,317 / 5,155 |
| W8 | 23–28 | 10,275 / 5,160 | 10,315 / 5,155 |
| Common | 23–27 | 10,285 / 5,159 W7 · 10,275 / 5,160 W8 | 10,317 / 5,155 W7 · 10,307 / 5,156 W8 |

Every row has the same peak 1,694 LOAD, 792 STORE and 841 FLOW. The 860
caps are 10,320 ALU, 5,160 VALU, 1,720 LOAD, 1,720 STORE and 860 FLOW.
For a common subset of size `n`, the worst ALU/VALU slack is
`219 − 8n` and `n − 22` on W7, and `229 − 8n` and `n − 23` on W8.
The resulting issue budgets still depend on the cross-tape port and
memory-frame contracts in the boundary study.

## Timed control check

All 171 candidates on each ABI fail in isolation on the original 895
woven calendar with their neighboring instructions fixed. A capacitated
matching checks the free ALU slots in each lane's legal source and
destination version window. It allows the eight lanes to issue
independently.

A separate control witness scalarizes 23 common hash operations with
one added ALU bundle each. An adjacent bundle may precede the original
operation if it preserves all old-word readers. It may follow if no
other operation in the original bundle changes a source. This uses the
original scratch addresses without copies and preserves the order of
the neighboring instructions. Both matching-header linear controls run
in **918 cycles**, pass symbolic machine-to-SSA replay, and preserve the
frame and final Values on 16 full-u32 cases each. The timed control
selects a common subset that has safe adjacent gaps, independently of
the count solver's equally priced subset.

## Reproduction

The [engine-choice receipt](all-six-engine-options-receipt.json) lists the
selected owners, exact physical operands and per-seed baseline counts.

Use the fixed 895 arms, guarded woven tape, two 945 mixed captures, and
the exact nine-seed ownership, startup and Stage 1 receipts.

```sh
uv run python -m scripts.research.all_six_engine_options \
    --ownership "$OWNERSHIP" --startup "$STARTUP" \
    --woven "$OUT/arms/woven.kernel.json" --arms "$OUT/arms" \
    --alternative-captures "$OUT/mixed" --boundary-receipts "$BOUNDARY_DCE" \
    > "$OUT/all-six-engine-options.json"
uv run python -m scripts.research.all_six_control_scalarization \
    --options "$OUT/all-six-engine-options.json" --ownership "$OWNERSHIP" \
    --woven "$OUT/arms/woven.kernel.json" --arms "$OUT/arms" \
    --out "$OUT/all-six-timed-controls"
```
