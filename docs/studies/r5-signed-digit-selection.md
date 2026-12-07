# A signed R5 address with the ordinary R7 storage boundary

All 32 R5 groups can use one address FMA with the signed-digit encoding. The ordinary 883 plan uses one FMA in eight groups and two in the other 24. The native compiler already emits the signed FMA when given a compatible bilinear record layout. The new `digit_flow` setting for bilinear records lets the scheduler form the signed digit from an existing Boolean path bit. On the compact layout below, it replaces 32 eight-lane OR producers with 32 FLOW selections and takes 897 cycles, four fewer than the same layout with the OR producer. The matched comparison retains the same direct R7 index producer in both arms.

## Observed producer and layout

Let `h` and `l` be the mirrored branch bits from R3 and R4, with one meaning left. On frozen seeds 123 and 9241, each public tape uses exactly 256 R5 address-FMA lanes and reads all 32 physical D5 records. Each record starts at `P3 + S[h] × (l − 2)`. The 861 uses `S=[16,24]`. The 864 and 865 use `S=[4,16]`. In the readable 865 source, the R4 lazy hash supplies `l` as its low bit. Eight scalar ORs with a shared scalar `-2` produce `-2` for low bit zero and `-1` for low bit one. The R5 FMA multiplies this digit by the selected scale. That signed low digit has no ordinary Boolean consumer in the 865 builder. Its R7 producer instead uses an address field loaded from D5. [Pinned source and tape manifest](../research/public-kernels/README.md) · [865 source](https://github.com/Kiet1308/take-home-fork/blob/2a13debc6420b43e65e2f9f16e79836321ffb537/perf_takehome.py) · [R7 physical handoff](../research/kiet865-deep-cut.md)

A signed product cannot encode the original rectangular D5 map by changing only the instructions. In the original layout, for a fixed ancestor the low-bit increment is −3 for both high-bit halves. Since the signed digit changes by one, both scales would have to equal −3, eliminating the high-bit dependence. The same argument holds with 32-bit wrapping and any constant added to the base. The Boolean affine join can keep that layout by selecting among shifted bias vectors. Eight sites in the measured plan already use the full-bias palette. The compiler's separate dual16 tape already reaches 256 R5 address lanes with its own layout and continuation. [Affine join and producer checks](../research/affine-bit-join-861.md) · [Matched dual16 attribution](../research/reference-stage-gap/README.md)

## Compact native control

In the ordinary native plan the R7 table starts at index offset 120. Keeping the original three words per record, the eight D3 records occupy 24 words and the 32 D5 records occupy four 24-word bands. A CP-SAT layout control places those five bands before offset 120, with whole-block setup stores. The optimum moves D3 to 48 and chooses `[24,−24]`, placing the D5 bands at `0,24,96,72` in mirrored high/low order. This uses 15 setup stores for the two tables. Their last eight-word packet read can extend into the next region in unused lanes. The compiler checks that all payload fields fit and the block writes stay disjoint. The solve consumed 0.0000080553 of one deterministic unit. Keeping the original D3 offset zero, or fixing either public pair, is infeasible in this aligned 120-word model. Those presolve proofs consumed zero reported deterministic units. The broader signed D5 handoff instead spends storage and scratch transfers on an R7 anchor. [Signed D5 and D7 anchor layout](signed-d5-handoff.md)

The bilinear D5 address cannot feed the unchanged linear D5-to-D7 rebase. The control keeps the R7 table and downstream R9 carry, and computes the R7 pointer from the ordinary mirrored index. This gives R4's 32 Boolean low-bit producers a second job. The OR arm still forms 32 signed digits from raw words. The select arm reuses the Boolean path bits, choosing −1 or −2. Its shared setup includes the signed literal pair, and all 64 R5 step and digit SelectChoices lowered to FLOW VSELECT. Whole-tape issue counts below include helper production, every table store, both branch-bit users, and later rounds.

| Native arm | Cycles | Pooled arithmetic lanes | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pinned ordinary | 883 | 52,655 | 10,471 | 5,273 | 1,655 | 95 | 861 |
| Linear, default R3 address forms | 888 | 52,911 | 10,543 | 5,296 | 1,655 | 95 | 827 |
| Linear, direct R7 index | 901 | 53,688 | 10,696 | 5,374 | 1,656 | 95 | 795 |
| Signed R5, OR digit and direct R7 index | 901 | 53,739 | 10,707 | 5,379 | 1,655 | 95 | 779 |
| Signed R5, selected digit and direct R7 index | 897 | 53,491 | 10,659 | 5,354 | 1,655 | 95 | 811 |

The last four arms all use the default R3 address forms. Changing the later index consumers prevents the original per-site R3 address override from matching the signed graph. Removing the R7 carry pays for 32 index multiply-adds in each of R3, R4, R5 and R6, while removing one R7 address FMA in each group. That is a net 768 arithmetic lanes before setup and other changes. All 32 R5 groups use one address FMA in both signed arms. The selected digit saves 248 pooled lanes after its setup is charged. The new layout still trails the ordinary native carry because of the reinstated index recurrence. [Packet coordinate and consumer costs](../research/ordinary-packet-coordinates/README.md) · [Loaded-address eligibility](../research/loaded-address-field/README.md)

All five full-shape tapes passed symbolic dataflow verification and both header layouts on seeds 123 and 9241, including the protected memory outside the values-only Indices exception. The selected-digit tape's compact instruction SHA-256 is `3cb8ea17f7c89949e2ab28e0019e08fa038e34f9bc06c78af60ce5285380939b`.

## Reproduce

Run from the project root with the current native extension. Use the shared solver lease for `propose` and the normal build lease for `measure`. The measure command leaves one receipt per arm with the exact options, input producer IDs, every group's selected physical address forms, and R4's other users.

```sh
python -m scripts.research.r5_signed_address trace-public artifacts/public-kernels
python -m scripts.research.r5_signed_address propose > r5-layout.json
python -m scripts.research.r5_signed_address propose --source-offset 0
python -m scripts.research.r5_signed_address propose --steps 16 24
python -m scripts.research.r5_signed_address propose --steps 4 16
python -m scripts.research.r5_signed_address measure r5-layout.json r5-controls
```
