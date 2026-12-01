# What a D5–D9 replacement can spend at 860 cycles

The archived portable 895 tape leaves **3,644 arithmetic lanes** for a D5–D9 replacement at 860 cycles. Its incumbent replacement cone costs 5,314 lanes, so it needs **1,670 lanes of net credit**. The woven guarded 895 tape leaves **3,920 lanes on the seven-word layout and 3,930 on the eight-word layout**. The tested native four-pointer and mixed-bank encodings exceed all three budgets even when given free setup and a free D10 handoff. The warm public 861 and 864 cones fit the pooled budget on sampled paths, leaving the feasibility of a D5–D9-only rewrite open.

## Portable witness and cut

The shape is height 10, batch 256, 16 rounds and values-only output. D5–D9 occur at rounds 5–9, zero-based. Fix all round-tagged work outside those rounds, all tagged hash computations inside them, and the original final Values stores and their operands. Stop the reverse walk at non-hash D5–D9 slots. From the crossing producers, walk backward again, stopping at already retained work. The latter walk owns the replacement setup. It includes the 1,024 D7 stores that route the packet values through memory. The discarded initial Indices contents and overwritten temporary Values words are internal, while the final Values, header and tree frame remain observable.

The reader graph uses physical scratch versions with pre-bundle reads, plus the compiler's memory read-after-write edges. The script binds every lowered row uniquely to its actual cycle, engine, opcode and operands. It counts a shifted vector by its issued scalar lanes and includes all eight lanes in a retained VALU slot. The frozen-layout symbolic memory lifter independently found 9,984 store-to-load pairs, all present among the 13,568 compiler memory edges. Its 3,584 fewer pairs were entirely within the D7 bank and did not affect the cut. There were 256 compiler memory edges from retained setup into the replacement and no memory exports to the exterior. There were zero unassigned issued slots.

| Issued work | ALU | VALU | LOAD | STORE | FLOW | ALU + 8 × VALU |
|---|---:|---:|---:|---:|---:|---:|
| Full portable 895 | 10,614 | 5,332 | 1,684 | 1,087 | 846 | 53,270 |
| Retain | 8,276 | 4,960 | 848 | 35 | 522 | 47,956 |
| Replace, including exclusive setup | 2,338 | 372 | 836 | 1,052 | 324 | 5,314 |
| Supply at 860 | 10,320 | 5,160 | 1,720 | 1,720 | 860 | 51,600 |
| **Budget at 860** | **2,044** | **200** | **872** | **1,685** | **338** | **3,644** |

Retained untagged setup is 88 ALU, 23 VALU, 77 LOAD, 3 STORE and 11 FLOW. Replacement-only untagged setup is 278 ALU, 29 LOAD, 28 STORE and 1 FLOW. For example, one retained bit-mask broadcast feeds multiple replaceable rounds and remains charged once. The 35 retained stores include all 32 actual final Values VSTOREs. At the original ALU and VALU binding the replacement must free 294 ALU and 172 VALU slots. The pooled inequality still requires 1,670 lane units when arithmetic binding can change. Issue totals omit fill, drain, dependency, memory epoch and scratch interference constraints.

The exports cover 1,280 exact prehash words and all 256 D10 raw-node starts. For example, D5 scalar producer SSA 3757 feeds the D5 hash FMA SSA 4361, and D9 address FMA SSA 9240 feeds D10 VLOAD SSA 9339. D9 forms 32 address vectors, each with eight distinct consumers. The witness reassembles the issued tape and compares all 1,280 prehash words and 256 physical readout addresses against the reference at their actual consumers. It also verifies the 256 final store destinations and the reference values and frame, on seeds 123 and 9241 under each ABI. The rebuilt baseline additionally passed the strict frozen suite and symbolic machine-to-SSA replay.

The portable tape SHA-256 is `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23`. The current SSA export was rebuilt at `2cad1886` and paired with that exact tape. The JSON receipt records the capture digests. [Archive and reproduction](897-witness/README.md) · [Earlier scoped rewrite-credit certificate](composed-895-resource-credit.md)

## Other 895 tapes

The fixed-header arms carry an additional 256 true-state words from D9 into D10. Repeating the cut on each native SSA arm finds those exports and checks them against the reference. The coissued guard is exterior work and contributes four ALU instructions on both paths and one net FLOW on the eight-word path. The woven materializer deletes six exterior broadcast slots and adds 14 ALU slots, with zero net LOAD or FLOW. The count tool checks all removed operations and their rewritten FMA uses against original ownership. The reconstructed woven guarded image matches the recorded SHA-256 `327a879f67162661a59ef1ef322b42f35dba8dbacf5f92703ab77eb82163ca6f`, and both matching-layout arm proofs and the strict frozen suite pass.

| 860 budget | ALU | VALU | LOAD | STORE | FLOW | Pooled arithmetic |
|---|---:|---:|---:|---:|---:|---:|
| Guarded, 7 words | 1,742 | 268 | 869 | 1,684 | 337 | 3,886 |
| Guarded, 8 words | 1,752 | 268 | 872 | 1,685 | 337 | 3,896 |
| Woven guarded, 7 words | 1,728 | 274 | 869 | 1,684 | 337 | **3,920** |
| Woven guarded, 8 words | 1,738 | 274 | 872 | 1,685 | 337 | **3,930** |

The woven guarded paths each issue 53,223 arithmetic lanes, so 1,623 must disappear at 860. The different per-ABI budgets also reflect where the arm implements true-state restoration and which packet setup the exterior still reads. [Coissued arms](dual-header-deep-diagnostic.md) · [Woven arms and proof](woven-native-dual.md)

## Native pointer encodings

Each donor was rebuilt on the full benchmark with both ABI replays. The compare point is the exact logical word consumed by each retained hash. The charged subset walks backward from those words and pays only for non-hash slots tagged D5–D9 on the donor tape. It grants pre-D5 representations, external setup, table restoration and the D10 handoff for free. The native tapes also passed the D10 selected-word checks. Their different exterior work makes whole-kernel count comparisons unsuitable for scoring this substitution.

| Donor and mode | Frozen cycles | D5–D8 prehash lanes | D5–D9 prehash lanes | Excess vs portable 3,644 | Excess vs woven 7-word 3,920 |
|---|---:|---:|---:|---:|---:|
| Restored tree lease, four pointers direct | 1,041 | 3,856 | 5,173 | 1,529 | 1,253 |
| Restored tree lease, one bank | 1,045 | 4,106 | 5,423 | 1,779 | 1,503 |
| 496-word phased frame, direct | 1,019 | 4,131 | 5,448 | 1,804 | 1,528 |
| 496-word phased frame, transform enabled, limit zero | 1,021 | 4,395 | 5,712 | 2,068 | 1,792 |
| 496-word phased frame, one bank | 1,022 | 4,381 | 5,698 | 2,054 | 1,778 |

One bank saves 14 arithmetic lanes against the phased limit-zero transform control and costs 250 more than the direct selector. The tree-lease direct cone alone sets a pooled floor of 881 cycles with the smaller retained woven exterior and all the grants above. Independently, a change confined to the original D7 bank-routing cone cannot pay the gap even if all its work becomes free. That cone contains 71 arithmetic lanes and 1,024 STORE slots. It leaves 1,599 more arithmetic lanes to remove. Making all D7 non-hash work free still leaves 1,087. A D5-and-D7-only rewrite has just 250 pooled lanes to deliver both rounds and their interface. The result excludes the witnessed lowerings and isolated bank substitution. Algebraic changes that eliminate charged address operations, change the hash boundary or synthesize new multi-group routing remain open. The donor captures came from local research revisions `e912fdbb` and `71c20cfc`. Those revisions are separate from this checkout.

## What the public tapes leave open

The pinned 861 and 864 traces follow actual PCs on frozen seeds 1, 123 and 9241. Each trace locates and checks all 1,280 corresponding hash inputs by operand signatures and all 256 D10 raw-node address producers by reaching load provenance. Both donors use scalar LOAD at the actual D10 node address. The portable and fixed eight-word arms use lane 7 of a VLOAD, and the fixed seven-word arm uses lane 6. Their physical starts are the donor node address minus 7 or 6, respectively. The warm counts below grant that address translation, all hash outputs in the donor encoding, pre-D5 carriers, setup independent of the input Values, unchosen select data arms and path control. Vector arithmetic is priced only for visited lanes in the pooled column. LOAD, STORE and FLOW count each touched physical issue once.

| Frozen donor | Warm arithmetic through D10 starts | Warm LOAD / STORE / FLOW | Arithmetic with observed setup dependencies | LOAD with observed setup dependencies |
|---|---:|---:|---:|---:|
| 861 | 3,130–3,135 | 832 / 512 / 275–279 | 3,636–3,653 | 898 |
| 864 | 3,584 | 800 / 256 / 319–320 | 4,009–4,022 | 868 |

Against portable 895, the worst observed warm 861 path leaves 509 pooled lanes and 40 LOAD slots for added work. Warm 864 leaves 60 lanes and 72 LOAD slots. On the woven seven-word path, those respective margins are 785 lanes and 37 LOAD slots, or 336 lanes and 69 LOAD slots. The warm paths touch 202 and 213 VALU issues, respectively, against 200 available in the portable cut with engine binding fixed. Following the observed setup dependencies consumes the stated donor setup costs, some of which could overlap with existing startup or need replacement in a compatible layout. Each public tape changes 518 protected words on each run. Their frame restoration, native record addresses and memory epochs, D8/D9 true versus lazy state, D10 VLOAD window bias and fixed-arm true-state export still need a compatible construction. Supplying both full-width true-state conversions separately would cost another 512 arithmetic lanes, conditional on using those XOR adapters without folding or sharing. A warm resource fit gives neither a schedule nor a requirement to change the exterior. [Public archive pins](public-kernels/README.md) · [Hash bias and raw-node arithmetic](public-hash-traces.md)

## Public 861 setup LOAD ownership

The difference between 898 setup-inclusive LOAD issues and 832 warm LOAD issues is 66 VLOADs on each sampled path. Sixty read original tree windows with bases `31 + 8k` in logical node coordinates for `k = 0…59`. These windows span `[31,511)` and issue between donor PCs 8 and 85. Their live lanes demand 372, 362 and 359 distinct original nodes on seeds 1, 123 and 9241. The observed warm loads, including their unused window lanes, supply zero of those original words. Five other setup VLOADs read written Indices versions at PCs 11, 31, 35, 245 and 267. The remaining PC 5 VLOAD reads rewritten header/tree words at absolute addresses 6 and 7. Those six issues receive no credit from original-tree value identity.

Symbolic native replay identifies fixed original-memory operands by tree-relative index and rejects reads with a possible prior store to the word. Portable and fixed eight-word exteriors have fixed original-tree windows only over `[0,31)`. The seven-word fixed exterior has three additional raw reads. They survive the weaving edits and cover the entire original vector in each corresponding donor slot. The symbolic address sets of the remaining retained loads exclude every other original tree word in the donor setup range on all three native tapes.

| Donor PC and LOAD index | Native tick and LOAD index | Initial tree words |
|---|---|---|
| 8 / 1 | 35 / 0 | `[31,39)` |
| 16 / 0 | 35 / 1 | `[63,71)` |
| 34 / 0 | 36 / 0 | `[127,135)` |

The match establishes identical input words on the frozen layout. The native reads issue at ticks 35–36, so using them for the donor setup requires a new readiness and scratch-lifetime check. Giving all three matches zero marginal LOAD cost leaves 895 LOADs against 869, a deficit of **26**. The portable and eight-word exteriors have a deficit of **26** against 872 with zero matches. The eight-word comparison maps logical node identities to its native header. The donor replay itself uses seven words.

A more optimistic load screen grants all six written-version reloads free and lets the other setup VLOADs start anywhere. Given the audited original inputs, greedily starting a width-eight window at the first uncovered demanded node yields the minimum cover: a window covering that node can end no farther right. On every sampled path, after the matched words are supplied free, the warmed donor still needs **55 more original-tree reads on the seven-word fixed arm and 58 on portable or the eight-word arm**. Keeping 832 warm LOAD issues gives 887 or 890 total, **18 over either budget**. This count fixes the donor warm issue count and observed original-word demands. It leaves open a setup that changes the demanded representation, a warm lowering with fewer reads, or changes to exterior work. It includes zero extra frame restores and zero native port-conversion loads.

The [bank reload frontier](d5-d9-reload-frontier.md) measures child and address substitutions in the same cut.

## Reproduction

Build the native extension at `2cad1886` to reproduce the archived graded pair and fixed arms, or use the existing local captures. Run the analysis from a checkout containing this report. The commands write derived receipts under `$OUT` and use the pinned public archive under `$PUBLIC`. The native pairs can be identified by their kernel file SHA-256. Each receipt also records its SSA file digest.

| Pair prefix | Kernel file SHA-256 |
| --- | --- |
| `$OUT/graded/graded` | `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23` |
| `$OUT/arms/7` | `af0da595a4b68ca927344cdcda5c48e2e4ce119609acad4635c04101873e35fc` |
| `$OUT/arms/8` | `2ae00840be724a3187522b9c8a0ed6d43795942e399f90f1afd18e75e2a8f209` |

```sh
uv run python -m scripts.verify_address_execution_contracts --out "$OUT/graded"
uv run python -m scripts.research.dual_header_deep --out "$OUT/arms"
uv run python -m scripts.research.coissue_dual_header "$OUT/arms" --out "$OUT/guard"
cp "$OUT/guard/dual.kernel.json" "$OUT/arms/dual-coissued.kernel.json"
uv run python -m scripts.research.d5_d9_slot_budget "$OUT/graded/graded" \
    --guard-directory "$OUT/arms" --woven-recipes docs/studies/native-woven-recipes \
    > "$OUT/d5-d9-860.json"
uv run python -m scripts.research.public_d5_d9_cone "$PUBLIC/861.kernel.json" \
    --score 861 --setup-loads --seeds 1 123 9241 > "$OUT/861-setup.json"
uv run python -m scripts.research.compare_d5_setup_loads "$OUT/861-setup.json" "$OUT/arms/7" --header 7
uv run python -m scripts.research.public_d5_d9_cone "$PUBLIC/864.kernel.json" --score 864
uv run python -m pytest -q tests/test_ssa_slot_cut.py
```

The optional donor rows need the matching local captures. Generate the tree pair at `e912fdbb` with `python -m scripts.research.tree_packet_lease --one-bank --optimized "$OUT/tree"` and the phased trio at `71c20cfc` with `python -m scripts.research.native_861_bank_lease --geometry reserved "$OUT/phased"`. Add one `--native` capture prefix per pair. Use the `tree-120-tail-four-carry` and `tree-120-tail-four-carry-one-bank` prefixes for the tree layout, and `direct`, `zero-bank` and `one-bank` for the phased layout. On macOS the phased layout was solved separately before invoking the native extension to avoid loading the two OR-Tools extensions in one process.
