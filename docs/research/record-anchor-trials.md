# The one-FMA D5 address is already expressible in the compiler

Piece 1 of the [deep record spec](deep-record-spec.md) (#259) asks for the D5 record address to take one VSELECT and one FMA, as in the 864, instead of two dependent FMAs. The emitter's existing packet records (`packet_records` in a plan, `scheduler_rs/src/kernel_builder/packet_setup.rs`) already provide it. A depth-3 record whose anchor uses `half_anchors` stores one D5 pointer per D4 child. The D5 lookup is then `half = select(b3, lr, rr)`, `addr = FMA(b4, −stride, half)`. With a single anchor, the lookup is `digit = FMA(b3, 2, b4)`, `addr = FMA(digit, −stride, anchor)`.

`scripts/research/record_anchor_trials.py` builds the 16-round recipe of `docs/studies/stage1-mixed-record-972-plan.json`, with D3/D5 records for every group, in both anchor layouts. Every kernel is PROVED by dataflow replay and replayed on both header layouts for four seeds with the protected frame. The D5→D7 rung is `scripts/research/deep_cone_rung.py` from #259: one group, the lifted warm cone, CP-SAT OPTIMAL, executed and checked op by op.

| D3 anchor layout | D5 address ops per group | D5→D7 rung, one group | Whole kernel (16 rounds) | VALU / FLOW issues |
|---|---|---:|---:|---|
| `anchor` (one pointer) | 2 FMA | 23 | 967 | 5,736 / 369 |
| `half` (two half-anchors) | 1 VSELECT + 1 FMA | **18** | 970 | 5,735 / 404 |
| 864 (reference tape) | 1 VSELECT + 1 FMA | 16 | 864 | |
| Hand-written native on 4-word records (#259) | 1 VSELECT + 1 FMA | 14–15 | — | |

**Verdict: the compiler-emitted form still LOSES by 2 to the 864 on D5→D7.** The D5 address is fixed: 23 → 18 cycles. The remaining gap is D7. This record family reaches D7 through the mirrored-index recurrence, a raw gather costing 4 FMAs, a SUB and an AND per group. The 864 instead reads a pointer from the D5 record and takes one FMA.

Whole-kernel cycles are not the comparison here. The record family (967/970) is far from the 895 family, because `check_packet_records` makes packet records exclusive with the 895's `packet_groups` and shallow packets.

## What the compiler still needs

1. **A pointer to raw tree nodes.** D5 records need half-anchors whose targets are the raw tree addresses of the D7 descendants, not a record table. D7 then becomes `select(b5, ·, ·)` plus `FMA(b6, −1, ·)`. Today an anchor may only target a record two levels down. This is frame-preserving: the D7 nodes are read in place.
2. **One family.** Packet records must be allowed together with the packed D5–D7 packets and shallow packets of the 895 plan, so Stage 1 can choose the record lookup per depth and group inside the incumbent recipe.

Only after both does the 16-round control-versus-variant comparison over the greedy neighbourhood mean anything.

```sh
uv run python -m scripts.research.record_anchor_trials --out OUT
uv run python -m scripts.research.deep_cone_rung OUT/half.kernel.json --cycles 970 --window 5-7 --groups 1   # from #259
```
