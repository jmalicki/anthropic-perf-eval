# A one-FMA D5 address and its continuation costs

The [shadow-allocated 881 tape](../research/shadow-scratch.md) spends 448 arithmetic lanes on D5 addresses. A signed transposition reduces that to 256. The complete native experiment retains the raw-pointer arithmetic at D9. Its best measured layout takes 920 cycles. The D7 handoff costs more than the saved D5 arithmetic by itself, and a tree lease creates a restoration fence before D10.

## Address and layout choices

A D3 record holds three fields at pitch four. Put D5 records in four bands around it. The symmetric instance uses 32-word bands and `P5 = P3 + select(h,−32,32) * (l−2)`, where `h,l` are mirrored left bits. The lazy hash OR with `~1` computes `l−2`. The four resulting offsets `−64,−32,+32,+64` surround the D3 band. Together the D3 and D5 payloads use 160 words, including the stored rightmost D7 anchor in every D5 record. The D7 record stays linear, preserving the D9 address interface.

A direct affine rebase from `P5` into the old D7 carry cannot replace the anchor. Fix the D3 ancestor and the two new D7 bits, which fixes the original D7 bias. Write `C + u_h(l−2)` for the shared affine rebase, where `u_h` already includes its multiplier. The ordinary D7 table requires a low-bit increment of `−4w` on both high-bit halves, with stride `w=3`. The two low-bit differences set both `u_h` to `−4w`. This makes the high-bit increment zero, where the target needs `−8w`. The contradiction holds modulo 2³². A precomputed anchor, a different D7 representation, or a newly paid D5-dependent bias changes that interface.

The native compiler replays both headers and passes dataflow for the following arms. The native controls use the graded 883 plan and its saved greedy and justification settings. The 881 comparison is a physical descendant of that compiler plan.

| Native variant | Cycles | Arithmetic lanes | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| Shadow 881 reference | 881 | 52,614 | | | 863 |
| Signed D5 with D7 anchor and unchanged R3 forms | 934 | 53,271 | 1,714 | 106 | 716 |
| Retain the R14 one-FMA forms | 920 | 52,759 | 1,714 | 106 | 812 |
| R14 one-FMA forms and R7 digit FLOW | 923 | 52,503 | 1,714 | 106 | 876 |
| D3 at late output positions, with digit FLOW | 974 | 52,503 | 1,730 | 115 | 877 |
| D3 in Indices and D5 in Values, with digit FLOW | 936 | 52,503 | 1,742 | 121 | 878 |
| Both D3 and D5 in Indices, with digit FLOW | 1,026 | 52,503 | 1,771 | 139 | 878 |
| Solver-selected layout, unrestricted zone | 924 | 52,512 | 1,716 | 107 | 876 |
| Solver-selected layout, D3 and D5 in Indices | 1,030 | 52,503 | 1,773 | 139 | 878 |

The 934 arm's D5 arithmetic is 256 lanes and its D9 arithmetic remains 512. It adds 272 lanes at D7, primarily from transferring the eight loaded anchors to a contiguous vector. It adds 512 at R14 because relocating D3 changes which provider applies at the second visit. Restoring named R14 forms and choosing FLOW to construct the D7 digit remove those two major charges. The lower-area 923 build still waits on the borrowed tree epoch. In the shadow tape the first and median D10 hash heads issue at 166 and 533.5. In the 923 tape they issue at 597 and 675.5. The D10 heads occur after a burst of D9 work and restoration of the borrowed tail. Moving D3 away from Values does not remove this fence. Keeping both shallow tables in Indices also pushes LOAD beyond 880 capacity before scheduling.

## Compact native child ports

A separate geometry places all three record families in 64-word tiles without a tree-write lease. It requires both child words of each record to remain in native direct-readout lanes, either 0/1 or 6/7. A D7 record may have its root in the preceding quad of its same VLOAD. D7 uses the canonical address `I+4n−4`. Every full-width read stays within the real memory image on both headers.

| D7 root/address rule | Result | Scope |
|---|---|---|
| One fixed root port | INFEASIBLE | Native child ports and affine D7 read address |
| Two root ports with a two-gate Boolean selector | INFEASIBLE | Four path bits, AND/OR/XOR, output complement free |
| Two adjacent root ports with arbitrary selector | INFEASIBLE | Same address and field constraints |
| One fixed root with two final-bit address shifts | INFEASIBLE | Both shifts in −4 through +4 |
| Two root ports with arbitrary selector | Feasible witness | Compact placement and correct selected words |

The verified layout occupies 63 of 64 words. D3 starts at 32 with its children in lanes 0/1 and node in lane 4. Signed D5 steps are +12 and −12. D7 children use lanes 6/7 throughout, with root in lane 0 or 5. The `0xb6d9` per-tile lookup chooses between them. Independent replay checks all 168 packet windows per header, including the head read over four words preceding the index array, against distinct words for arbitrary tree nodes.

The compact result leaves the root selector and assembly to pay for. The current short-overlap schedule needs each root arm at offsets 0 and 5 read before the next lower-address scratch write. Its two root slots cannot survive alongside the tail children in that same layout. Eight scalar selects per group would add 256 FLOW issues. With ordinary vector transpose and one VSELECT, both eight-word root arms must move, costing 512 arithmetic lanes across 32 groups. This cost applies to those two implementations.

## Reproduce

Place the shadow tape from the published study in `$SHADOW`. Run the bounded searches under solver slot S. The physical witness is a [small JSON receipt](signed-d5-compact-layout.json).

```sh
uv run python -m scripts.research.signed_d5_handoff prove
uv run python -m scripts.research.signed_d5_handoff propose "$SHADOW" --dtime 2 > layout.json
uv run python -m scripts.research.signed_d5_handoff measure layout.json --out "$OUT"
uv run python -m scripts.research.compact_signed_d5 --dtime 1
uv run python -m scripts.research.compact_signed_d5 --mode lookup --adjacent-roots --dtime 1
uv run python -m scripts.research.compact_signed_d5 --check docs/studies/signed-d5-compact-layout.json
```

The matched 920/923 descriptors both use `source_offset=408`, `steps=[32,-32]`, and `tree_prefix=16`. Toggle `digit_flow` to compare the two D7 producers. The other placement controls use `(offset, steps, prefix)` values `(472,[32,96],40)`, `(216,[-32,-96],56)`, and `(152,[32,-32],104)` respectively. Use a build slot for native measurements. The layout search scores the measured R14 fence and a calibrated issue-count estimate. Replay supplies full timing and proof.

The search consumed 0.00644 deterministic units for the unrestricted proposal `408/[-32,36]/16` and 0.000542 for the all-Indices proposal `136/[32,-32]/104` with `--zone all-indices`. Both solves returned `OPTIMAL` on the layout objective and chose digit FLOW. The native replays reached 924 and 1,030 cycles. Use the radius-20 shadow tape as `$SHADOW`.
