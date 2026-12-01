# Counted endpoint capacity in the mixed 861/895 screen

The all-six exterior choice with certified startup deletion uses 51,557 pooled arithmetic lanes on the seven-word arm and 51,555 on the eight-word arm for seed 7. Both choices can issue at most **16 arithmetic lanes in the first counted bundle**. The resulting 44 idle lanes put the seven-word arm **one lane over** the 860-cycle budget and leave **one lane** on the eight-word arm. With the immediate-base late frame repair, the overages become **six and four lanes**. The six-literal-LOAD repair keeps the arithmetic result at one over and one available, with 20 LOAD slots available on each sampled arm. These are bounds on the audited issue choices and preserved dependencies. Neither late repair prices the separate deep-frame effects.

| Scoped seed-7 variant | Required pooled lanes, seven / eight | Extra lanes needed after startup, seven / eight |
| --- | ---: | ---: |
| R0–R4 plus R11–R15 before startup DCE | 51,767 / 51,757 | At least 167 / 157 from issue counts alone |
| R0–R4 plus R11–R15 after startup DCE | 51,597 / 51,587 | 41 / 31 |
| Same with immediate-base late repair | 51,602 / 51,592 | 46 / 36 |
| All six exterior sections after startup DCE | 51,557 / 51,555 | 1 / 0 |
| Same with six literal late relocation LOADs | 51,557 / 51,555 | 1 / 0 |
| Same with immediate-base late repair | 51,562 / 51,560 | 6 / 4 |

## What the verifier preserves

The checker replays both source tapes, resolves the exact released, retained, donor, and DCE issue sets in the ownership receipts, and verifies the arithmetic ledger for every seed. It keeps only strict scratch read-after-write edges between those issues. It checks the complete eight-word reaching-original identities for the three shallow raw-tree donations on both arms and three additional deep donations on seven-word. The shared native LOAD supplies the replaced donor LOAD's retained scratch readers. The native header guard stays charged. Native and donor scratch names remain separate and the model imposes no limit on scratch placement, WAR, WAW, inter-tape memory ordering or timeline placement.

The 18 changed literal encodings have net cost +14 ALU, −11 LOAD and −3 FLOW. The verifier reconstructs their dependencies from the emitted arithmetic-first literal lowering, including the unchanged LOAD/FLOW anchors for 6 and 4. Every one of the 14 new arithmetic sites is an addition with at least one earlier scratch producer. The first two additions form 4+4 and 6+6, and subsequent additions depend on the retained literal chain. Startup scratch is zero. A same-bundle LOAD, immediate, or flow write cannot substitute for these predecessors. Moving a scratch word or giving it another address also leaves the dependence intact. If the literal receipt is unavailable, the verifier gives all 14 arithmetic sites first-bundle permission and the first-bundle cut drops to 30 idle lanes.

The 512 D8/D9 C5 lanes each depend on their matched native lazy tail and have a subsequent counted reader under the typed parity/payload contracts. These corrections are relaxed into individually placeable words, and their later readers use no modeled issue capacity. The donor retains eight first-ready scalar ALUs and one first-ready vector issue. There are zero first-ready native ALU/VALU issues. That 16-lane sum held after setup DCE and default literal binding on every sampled path, on both headers and both mixes in the table. The original first two counted bundles together admit at most 76 pooled lanes for the seed-7 all-six model, forcing the same 44 idle lanes.

The immediate late repair generates a nonzero Indices base by FLOW and five offset addresses by ALU. Each addition reads the computed base and cannot issue first. Changing header coordinates changes the immediate, while every adjusted address remains nonzero and the strict FLOW-to-ALU relation is required for this lowering. The result assumes that all five additions remain charged. A CSE or a distinct address provider needs its own issue and readiness ledger. The literal repair only adds LOADs and cannot increase first-ready arithmetic. The extra bundles in the pinned repair's local patch are not assumed necessary in a mixed schedule. [Late route providers](cut-frame-effects.md) · [D8/D9 interface](d5-d9-boundary.md) · [Ownership](whole-tape-exterior-ownership.md)

The first-bundle cap applies to retiming and placement that preserve the stated mandatory versions, including changes to scratch allocation. Reassociating operations, introducing new first-ready arithmetic, replacing the seed-7 branch family, or finding earlier semantically equivalent operands that remove a strict predecessor changes the certificate. With 51,557 lanes charged the seven-word arm needs at least 17 first-ready lanes, or at least one lane of further count reduction at unchanged readiness. With the immediate-base repair the arms need at least 22 and 20 first-ready lanes respectively at unchanged counts.

## What can issue at the end

The frozen machine reads scratch before a bundle commits its writes. A scratch producer with any certified strict successor on the same counted path cannot execute in the last counted bundle. For a bound that charges all arithmetic, uncertified or overcomputed work must be allowed to fill that bundle. Equivalently, at 860 cycles the weight of **arithmetic with certified strict successors** must be at most `60 × 859 = 51,540`. Branch conditions and indirect targets qualify when a subsequent counted branch reads them. Halt and jump can coissue with work that has no strict successor. Falling off the tape and debug-only steps consume no counted bundle and cannot supply an extra scratch-read opportunity to the kernel. Each dispatch path is counted independently, through its actual final bundle. The final scratch contents are not part of the full-kernel output contract.

For wider end windows, the verifier places only issues with sufficiently short strict successor chains. An issue placed inside the terminal window pulls in its mandatory successors with at least one bundle of separation for each edge. LOAD, FLOW and STORE caps apply in the window, including two STOREs per cycle. For example, four independently ready eight-lane finishing operations that each must feed a distinct STORE admit only 16 arithmetic lanes in the final two bundles. With changing store groupings, unknown intermediate consumers or uncertified stores, that example cannot be used as the bound. Prefix windows use the analogous predecessor closure. All outside-window capacities are relaxed, and opaque arithmetic is allowed to fill idle space across disjoint windows once.

The mixed ownership receipt has unresolved cross-cut consumer edges and retains charged work outside the directly certified observable cones. Even after retaining the known raw and C5 links, enough arithmetic remains terminal-eligible to fill all four projected end windows. The resulting upper capacities are **60, 120, 180 and 240** on both arms for either mix. No positive terminal idle requirement is certified for the mix by this partial graph. This does not show that a legal placement can fill these windows.

For comparison, the same scratch-only projection on each complete seed-1 control path gives the following upper capacities. Control tapes have many more known edges than the mixed receipt.

| Complete graph | Pooled arithmetic | First bundle | Last 1 / 2 / 3 / 4 bundles |
| --- | ---: | ---: | ---: |
| Public 861, frozen7 | 51,499 | 16 | 0 / 16 / at most 120 / at most 180 |
| Public 880, frozen7 | 52,330 | 8 | 0 / 18 / at most 120 / at most 180 |
| Woven 895, seven-word arm | 53,223 | 0 | 0 / 19 / at most 120 / at most 180 |

The 861 control already needs at least 148 idle lanes from its first bundle and last two together, 47 beyond its 860 count slack. Its separate invariant-graph calculation keeps more ordering information and proves 160 idle lanes. The 880 and 895 control endpoint cuts leave positive count slack at 879 and 894. Those results are necessary capacity checks rather than calendars. [Invariant 861 calculation](https://github.com/jmalicki/anthropic-perf-eval/blob/999827a8/docs/studies/public-861-endpoint-bound.md)

## Reproduce

`LITERALS` is the existing native R14 evidence directory containing `credit-final-{7,8}.json` and the two local `captures/{7,8}-0,1-fma0-alu-first.kernel.json` files. No source tape is checked in.

```sh
python -m scripts.research.macro_endpoint_capacity "$OUT/woven-native.kernel.json" 895 \
    --mix "$PUBLIC/861.kernel.json" "$OUT/whole-tape-stage1-nine.json.gz" \
    "$OUT/exterior-startup-stage1.json.gz" "$OUT/861-setup-overlap.json" \
    --literal-dir "$LITERALS" --all-sections --windows 2
python -m scripts.research.macro_endpoint_capacity "$PUBLIC/861.kernel.json" 861 --target 860
python -m scripts.research.macro_endpoint_capacity "$PUBLIC/880.kernel.json" 880 --target 879
python -m scripts.research.macro_endpoint_capacity "$OUT/woven-native.kernel.json" 895 --target 894
python -m pytest -q tests/test_macro_endpoint_capacity.py
```
