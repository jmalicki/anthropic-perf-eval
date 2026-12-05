# Full-shape record-layout transfer

The ordinary staged discovery examined the stock height-10, batch-256, 16-round problem using the same mirrored, values-only input contract, path bits and native wavefront scheduler as the [reduced trial](native-stage.md). Only the problem dimensions changed. The source SSA exposed record pairs starting at depths 3, 4 and 5. Normal selection compares the shallowest pair because these alternative layouts lease the same index storage. Relative layouts with eight or sixteen parents fit the 256-word lease (125 and 245 words including the furthest eight-word read); the 32-parent variant requires 485 words. Dense recipes can use a different lease.

At the selected depth the relative descriptor stages three-word parent and child payloads in 15 complete VSTORE blocks. The eight parents and 32 children occupy words 0 through 119 of the index region. The last physical vector read also reads padding through word 124. The normal shape visits the parent table at rounds 3 and 14 and the child table at round 5, in all 32 groups. The candidate uses one more unplaced LOAD, 32 more unplaced FLOW operations, 35 more unplaced VALU operations and one fewer scalar ALU than dense. These numbers include setup. The count-bound objective favors dense here.

| Layout | Unplaced ALU / VALU / LOAD / STORE / FLOW | Simulator cycles or actual allocation refusal |
|---|---|---:|
| Original | 106 / 8871 / 2149 / 32 / 448 | 2098 |
| Dense mirrored | 2536 / 7934 / 1902 / 47 / 354 | 2243 |
| Anchored mirrored | 2545 / 7935 / 1910 / 48 / 354 | 2246 |
| Anchored read | 2800 / 7966 / 1910 / 48 / 354 | 1749 scratch words required |
| Relative parent cursor | 2535 / 7969 / 1903 / 47 / 386 | 1741 scratch words required |

The pooled static ranking optimum was 1101; dense and anchored-mirrored tied. Both physical tapes exceeded the original's 2098 cycles, so the incumbent comparison retains the original. A second shape (height 7, batch 264, eight rounds) showed the same limitation. Open ranking chose dense at score 575; its tape took 1287 cycles against 1097 for the original. Its relative arm reached 1723 words during address assignment. These are refusals from the measured greedy schedules under a 1536-word budget. A different schedule could have a different peak. Every physical arm in both comparisons passed the native dataflow checker and four whole-machine runs over both ABIs; neither refused arm produced a physical tape.

The [published 883-cycle plan](../../studies/stage1-graded-883-plan.json) is a separate compiler input. It already has three co-resident packet tables, carries the packet address at rounds 5, 7 and 9, and supplies a deep-pointer prefix at round 9 for all 32 groups. Clearing the existing record descriptors in the source-control adapter leaves that deep-pointer prefix; ordinary discovery requires unleased index storage. The existing native linear carry rule also requires a linear source table, while the proposed depth-5 table is relative to a parent. Applying this transformation to the 883 plan requires pricing a replacement for the depth-5 to depth-7 carry and preserving the depth-7 to depth-9 continuation. Neither full-size measurement changes that plan.

```sh
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --shape 10 256 16
PYTHONPATH=. python docs/research/product-record-placement/native_stage.py --shape 7 264 8
```

[Per-arm costs, scope and physical replay receipts](native-shape-transfer.json)
