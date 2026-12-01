# D5–D9 and R14–R15 at 860 cycles

Across nine sampled public paths, the two-region count exceeds the 860-cycle budget by four LOAD slots on both woven 895 arms. That result gives the public 861 donor all verified original-word reuse, grants the change of representation at the cut, and assigns no instructions to frame restoration. The late dispatch has a genuine budget benefit. It releases 22 marginal LOAD slots under those reuse assumptions, against the deep donor's deficit of 26. The native PR 196 splice adds two LOAD issues to its original 895 path.

## What the public path executes

The path audit matches the exact reference XOR entering each retained hash. It detects the item set from code-selected XOR operands and their consumers. In seeds 1, 123, 9241, 0, 2, 7, 17, 42 and 2026, the set was items 224–255. On each sampled path, each of the 16 indirect jumps visits two case bundles. Two physical vector FMAs produce the 16 target words. The second FMA coissues inside the chain. Each actual target reaches its expected case entry. The branch targets' dependency cone includes the earlier bit extraction, target constants, address calculations and any scratch or memory versions feeding them.

Each case pair supplies two R14 prehash XORs and four R15 child stores. The trace checks all eight alternative source values of every variable operand against the original tree table with the donor's XOR bias. For R15 it follows both inputs of each child selector through their actual memory versions on that control path. Exactly 64 case store issues supply both children for all 32 R15 items. They are 56 scalar STOREs and eight VSTOREs. The VSTOREs are full-width physical effects, so the 64 issues write 120 word versions. All 64 semantic child versions reach later VLOADs, and the other 56 word versions have zero later LOAD readers on these paths. Zero case store versions reach the other R15 groups. Seven header and five tree addresses still hold a case-written version when the public program exits.

| Public path work | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|
| Key and target dependencies | 72–91 | 18 | 4–5 | 4–8 | 19–20 |
| Key and target dependencies if the observed bits are already delivered | 48–67 | 9 | 4–5 | 4–8 | 19–20 |
| Executed jumps, including rejoin | 0 | 0 | 0 | 0 | 17 |
| Original-word table and addressing | 28 | 3 | 4 | 0 | 2 |
| R14 exact prehash XORs | 32 | 0 | 0 | 0 | 0 |
| R15 dispatch stores, reloads, address work, selects and exact prehash XORs | 70 | 6 | 10 | 64 | 5 |
| **Late physical issue union** | **189–207** | **21** | **15–16** | **68–72** | **41–42** |
| **Late issues beyond the D5–D9 donor cone** | **159–170** | **18** | **13** | **64–67** | **41** |

The R15 row includes nine VLOADs, one constant LOAD, four vector selects and 32 lanes of prehash XOR. The table row includes a header VLOAD and the three tree VLOADs. The component rows share issue slots. The union keys by executed tick, engine and slot, counting the full physical issue even when the backward walk needs only some lanes. The 32 case bundles execute 64 LOADs in total. Most coissue other work, and the late price includes just the backward cone defined by the dispatch and the two prehash boundaries. [Public tape and case structure](public-861-dispatch.md)

## Native cut and real LOAD credit

The portable and woven cuts all have the same displaced issue counts for these groups. All eight native packet VLOADs per group feed the R14 node and both R15 children. The packet-only cut removes 32 VLOADs, 12 FLOW selects and four VALU address FMAs across the discovered cohort. Extending through the R14 and R15 prehash XORs removes 96 additional ALU slots and four FLOW slots. The native scratch-version check sees exactly eight words crossing each group's R14 and R15 hash ports. The packet uses have no readers outside this late region. The woven coefficient edits were checked against the same ownership boundary.

The deep setup charges 898 LOADs on each path. Two or three physical late LOADs are the same written-memory versions already charged to the public deep cone. After taking the union the late increment is 13 LOADs on all nine paths, so the 32 displaced VLOADs give 19 net LOADs. Three more late table VLOADs read the exact initial tree spans `[7,15)`, `[15,23)` and `[23,31)`, which the native exterior already reads on both layouts. These are separate from the three deeper span matches on the seven-word arm. Applying all three shallow credits leaves 10 marginal late LOADs and makes the net benefit **22**. Scratch placement and readiness for this raw-word reuse are still part of a materialization. [Deep cut and raw LOAD ownership](d5-d9-slot-budget.md)

For PR 196, replay of the pinned before and after images confirms **895 → 902 cycles** on both layouts. The native splice removes eight old VLOADs, adds three record-table VLOADs and adds seven constants. Its actual path delta is +36 ALU, +2 VALU, **+2 LOAD**, +0 STORE and +6 FLOW. The exact image passed the strict frozen grader, and the sampled runs on both layouts preserved the Values output, header and tree frame. The portable choice model registers that variant only at its witnessed group 23. [Native splice and provenance](native-dispatch/README.md)

## Joint count screen

The exact-cover CP-SAT model chooses an alternative for each demanded port and keeps the same choices across all sampled paths. The deep ports carry five 256-word prehash batches and 256 physical D10 VLOAD starts. A woven arm also needs the 256-word true-state export. The late ports are the exact R14 and R15 prehash words for each group, so the native group and any packed cohort serving it compete for the same ports. The available packed cohort comes from the physical trace. The model accepts multi-group choices and path-priced shared issue sets, with each setup charged once if either chosen region needs it. Native keep choices remain available. The model minimizes the count floor using either five explicit engine capacities or the pooled 60-lane arithmetic capacity together with LOAD, STORE and FLOW.

These are the minimum remaining slots across the nine observed paths at 860 for the joint public choice. Positive numbers mean spare slots. The arithmetic column charges complete physical VALU issues.

| Native exterior | Arithmetic lanes, pooled | ALU, fixed | VALU, fixed | LOAD | STORE | FLOW | Pooled count floor |
|---|---:|---:|---:|---:|---:|---:|---:|
| Portable 895 | −233 | −65 | −21 | −4 | 982 | 18 | 864 |
| Woven, seven header words | 43 | −381 | 53 | −4 | 981 | 17 | 862 |
| Woven, eight header words | 53 | −371 | 53 | −4 | 982 | 17 | 862 |

For the seven-word arm, the available joint pool is 4,048 arithmetic lanes, 901 LOAD, 1,684 STORE and 353 FLOW after removing the native late work. The eight-word arm has 4,058 lanes, 904 LOAD, 1,685 STORE and 353 FLOW. The union of the sampled public cones costs 3,967–4,005 physical arithmetic lane-equivalents, 911 LOAD before native reuse, 699–703 STORE and 331–336 FLOW. This distinguishes the physical count from the donor's demand-only deep arithmetic of 3,636–3,674 lanes.

| D5–D9 LOAD deficit entering the late cut | LOAD slack with no late shallow reuse | LOAD slack with three late shallow matches |
|---|---:|---:|
| 18, optimistic starting point | 1 | 4 |
| 26, literal after deep reuse | −7 | −4 |
| 27 | −8 | −5 |
| 28 | −9 | −6 |
| 29 | −10 | −7 |

The independently recomputed raw-window repacking gave deficits of 17–19 across the nine paths. This relaxation holds 832 warm LOADs fixed and supplies the six written-version setup LOADs free. All observed shared LOAD issues are written-version reads, so that grant is charged once in the relaxed joint row. With three shallow matches, the tightest sampled repacked path has three spare LOADs, 43 or 53 pooled arithmetic lanes and 17 FLOW slots across the two woven arms. With the original arithmetic binding the repacked rows still exceed ALU capacity by 381 or 371. Two unfused 256-lane XOR adapters would add 512 lanes and exceed pooled arithmetic by 469 or 459 lanes. The portable replay and the donor traces establish issue counts and sampled port values. A compatible schedule still needs to implement the D10 address and state translations, prove the late key mapping under the retained state encoding, and preserve the memory frame on both layouts.

The 862 figure excludes ≤860 only for the priced literal menu with its stated physical ownership and reuse. The repacked result is a pooled resource relaxation. The full joint replacement has no emitted schedule or measured cycle count.

## Reproduction

Use the native paired captures and the deep budget JSON from the [D5–D9 reproduction](d5-d9-slot-budget.md). Use the pinned 861 instruction archive. For the optional splice row, add `--native-splice "$OUT/graded/graded.kernel.json" "$OUT/dispatch196.json"` to the path audit and use an emitted PR 196 image with SHA-256 `1f0969776dd28ca8039cc034659a6b8a234aea695e564b429c4c74887f3032bd`.

```sh
python -m scripts.research.public_d5_d9_cone "$PUBLIC/861.kernel.json" \
  --score 861 --setup-loads --seeds 1 123 9241 0 2 7 17 42 2026 > "$OUT/861-setup.json"
python -m scripts.research.two_region_dispatch "$PUBLIC/861.kernel.json" \
  --seeds 1 123 9241 0 2 7 17 42 2026 \
  --native "$OUT/graded/graded" "$OUT/arms/7" "$OUT/arms/8" \
  --woven-recipes docs/studies/native-woven-recipes \
  > "$OUT/two-region-paths.json"
python -m scripts.research.compare_d5_setup_loads \
  "$OUT/861-setup.json" "$OUT/arms/7" --header 7 > "$OUT/861-matches-7.json"
python -m scripts.research.two_region_budget \
  "$OUT/two-region-paths.json" "$OUT/d5-d9-860.json" \
  "$OUT/861-matches-7.json" "$OUT/arms/7" --woven > "$OUT/two-region-7-budget.json"
python -m pytest -q tests/test_two_region_budget.py tests/test_ssa_slot_cut.py
```

Repeat the last two analysis commands with the eight-word arm and `--header 8`. For the portable row use the graded capture with `--header 7` and omit `--woven`. Add `--splice-group 23` only when the audit includes the optional pinned splice.
