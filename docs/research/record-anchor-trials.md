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

Whole-kernel cycles are not the comparison here. The record family (967/970) was measured when `check_packet_records` still made packet records exclusive with the 895's `packet_groups` and shallow packets; piece (ii) below lifts that restriction.

## What the compiler still needs

1. **A pointer to raw tree nodes.** D5 records need half-anchors whose targets are the raw tree addresses of the D7 descendants, not a record table. D7 then becomes `select(b5, ·, ·)` plus `FMA(b6, −1, ·)`. Today an anchor may only target a record two levels down. This is frame-preserving: the D7 nodes are read in place.
2. **One family.** Packet records must be allowed together with the packed D5–D7 packets and shallow packets of the 895 plan, so Stage 1 can choose the record lookup per depth and group inside the incumbent recipe.

Only after both does the 16-round control-versus-variant comparison over the greedy neighbourhood mean anything.

```sh
uv run python -m scripts.research.record_anchor_trials --out OUT
uv run python -m scripts.research.deep_cone_rung OUT/half.kernel.json --cycles 970 --window 5-7 --groups 1   # from #259
```

## Piece (ii): records beside the packet family (compiled on `feat/deep-bilinear-d5`)

**What the old ban protected.** `check_packet_records` refused packet records whenever the packet family (`packet_groups`, shallow packets, third-level groups) was on. It protected three things:
1. **Index storage.** Both families place tables in Indices from offset 0, written at entry and live for the whole kernel. In the 895 the family holds 248 of the 256 Indices words (the packed D5–D7 table and the D3/D4 shallow packets; `span_occupancy.py --tenants`, #259).
2. **One table per round.** `packet_visit(rnd)` returned a single table for all groups, so a group could not read a record at a depth the family also served.
3. **Carries.** Packet address reuse and deep pointers are defined on the family's address spaces.

**Replacement, as leases.**
- `packet_visit_for(rnd, g)`: a record table when one covers the round and `g` is a record user, otherwise the family table (`record_visit` / `family_visit`). The emitter picks the table and its address terms per group. Carries and shallow scratch leaves stay with the family.
- `check_records_beside_family`:
  - every record lists its users explicitly;
  - no user also reads a family table at a depth the record covers;
  - no user carries a family address;
  - the record's stored or read word range is disjoint from every family table's range. All are entry-to-end tenants, so their time windows always overlap and only words can separate them.
- Without the family the old checks apply unchanged.

**Dose test once compiled.** On the 895 plan, take groups 28–31 off the family: `packet_groups` 28, shallow counts 28. Give those groups D3/D5 records with half-anchors, in leased Values words clear of the R7 bank. Then run the rung, PROVED/PASSED, and the greedy neighbourhood against the unchanged plan. The Values tenants are already lease-checked elsewhere. Anchor banks are checked against every record table (`check_packet_anchor_banks`), and the family lives in Indices only. The R7 grandchild bank picks its windows in the `packet-grandchild-bank` transform, with a physical lease check against every memory op of the program, record setup stores included. So leased-Values records cannot collide with either.

## Piece (i): half-anchors to raw-tree D7 nodes (design)

- **Record field.** A D5 record's anchor gets a raw-tree target: `anchor = {field, target_depth: 7, half_anchors: true, tree: true}`. Setup writes, for each D6 child `c`, the tree address of its right child `2c + 2`. That is `forest_p + 2c + 2`, minus the window lane when the D7 read is a VLOAD window.
- **D7 address.** For record users, D7 needs no record table: `half = select(b5, lr, rr)`, `p7 = FMA(b6, −1, half)`.
- **Hand-off.** `p7` must become the group's deep pointer in the deep-pointer layout the plan uses (`WindowFlow` in the 895). From D8 on, the existing pointer recurrence (`advance_deep_pointer`) takes over, so the mirrored-index rebuild (4 FMAs, a SUB and an AND per group) disappears. The hand-off is the delicate part: the bias and window lane of `p7` must equal the pointer the family path would have carried into R8. The address-form and dual-header checks are the gate.
- **Contract.** Frame-preserving: the tree is only read.

## Dose results (slot session, 16 rounds, plan point, justify 10)

Piece (ii) compiled. One fix was needed: `packet_group_reads` had filtered the family tables by the record users at the same depth, and now applies only to record tables. The Rust config/transform/packet tests (66) and the Python plan/build-args tests pass. Every kernel below is PROVED and PASSED (`scripts/research/greedy_neighbourhood.py --only plan/justify10`). Option sets: `docs/studies/record-dose-options.json`.

| Arm | 895 plan | 892 recipe |
|---|---|---|
| Control | 895 (53,270 lanes) | 892 (53,113 lanes) |
| Dose: groups 28–31 on half-anchor D3/D5 records | 924 (+1,571 lanes) | 919 (+1,563) |
| Dose: groups 24–31 | 932 (+1,967) | 928 (+2,047) |
| 892 with the dose groups' R15/R4 overlap selects dropped, no records | — | 893 (28–31), 894 (24–31) |

**Site-count audit (these dose arms are INVALID as a fair comparison).** In every arm `address-forms` stayed at 30, carried by site order. The legitimate count drops are pack-xor 96 → 84/72, affine 32 → 28/24 and reuse 64 → 56/48, which are the dose groups' own sites. But **`packet-grandchild-bank` fell from 32 to 0** in every dose arm, where 28 or 24 were expected. The records sit in leased Values words `[256, 400)`, and the R7 bank's transform-time lease check then refuses every bank window it would have used. So each dose also lost the R7 banks of the groups that stayed in the family. The rows-only arms keep all 32 banks and are valid. Before any cost vector from these arms is used, the doses must be re-run with the records placed clear of the bank windows (or in Indices words the family does not hold).

**No verdict: the dose arms are INVALID** (above). The builds came out 25–35 cycles slower than the rows-only arms, but they also lost every R7 bank, so that difference is not a cost of records and is not used anywhere. The doses need re-running with the records clear of the bank windows (or the stored-pointer bound, R37, making the bank leases provable).

The cause is the switch of families, not the D5 address. A group on records saves 8 lanes at D5 and gives up every family optimization at once:
- the packed D5–D7 packet;
- the pack-xor and affine-address sites and the R7 grandchild bank;
- the R5/R8 address carries and the R8 deep pointer, so D7 goes through the mirrored-index chain and D8/D9 through index arithmetic.

**Next for piece 1: inside the family.** The packed packet's D5 address must itself become one FMA. The options:
- move its table to the 512-word Indices+Values span, where the bilinear layout fits (#259, §5a);
- or give the family's D3 shallow table a stride-4 record with D5 half-anchors (#259, §5d).

D7 then needs a pointer word in the packed record, the piece (i) design above.
