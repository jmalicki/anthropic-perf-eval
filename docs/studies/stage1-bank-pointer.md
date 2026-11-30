# Stage one packet banks and carried deep pointers

**934 simulator cycles and 932 scheduled** is the best portable result, one cycle faster than the signed 935-cycle plan. The best kernel using both representations takes **937 cycles**, two cycles faster than its matched three-level control. [934-cycle plan](stage1-pointer-934-round9-plan.json) · [All measured trials](stage1-bank-pointer-trials.json)

The study compares two new compiler representations on the full height-10, 256-input, 16-round values-only workload. It starts from the signed 935-cycle plan and fixes its access rows, affine packet-address coverage, packet-XOR coverage, and greedy scheduler settings. [Incumbent plan](stage1-packet-935-plan.json)

- **Packet grandchild bank.** The transform replaces an exclusive tree of selects over four scalar packet-lane packs with conditional scalar writes and one contiguous vector reload. It applies only where source-order analysis proves temporary bank and sink storage is available and a later write restores the backing memory before it becomes observable. The stage-one option caps the number of compiler-discovered sites.
- **Carried deep pointers.** Consecutive gather suffixes carry a physical address through the mirrored-index update. The portable scalar mode carries the node address. The portable window mode carries the start of an eight-word load and reads its last lane, keeping the entire access within the tree on both header layouts. The flow variant selects between two hoisted pointer addends and performs one multiply-add per update. Prefixes cap the number of eligible groups entering the representation at each start round.
- **Composition.** The bank's lease analysis checks physical memory footprints across the SSA program. Its affine bounds can retain and cancel the tree-header base coefficient through the pointer recurrence. The scheduler can rank a contiguous bank reload with its conditional store producers in the same wavefront value chain.

## Measurements

The search preserves the signed two-level plan on a cycle tie. The verified 934-cycle plan starts the flow-selected window in round 9 for 16 groups. It ties two round-8 configurations while using less peak scratch. The two-level pointer arms compare with an all-class CSE control, since changing the SSA can change the signed mask's identity. Three-level controls and candidates all use the all-class policy.

The driver measures both portable pointer modes at caps of 1, 8, 16 and 32 per start on every packet shape. For each three-level shape it also tests bank prefixes at one site, half the third-level groups, all but one third-level group, all third-level groups, and a 64-site cap. Where multiple starts are legal, it also tests full coverage confined to each start round. The paired trials combine the smallest measured, fullest measured, and fastest measured applicable prefixes from the two singles. Every measured kernel runs on both simulators at the machine scratch limit. On each layout, it checks the full visible memory frame outside the index array for two seeded inputs.

The final study has 166 configurations, including 58 validated kernels where both changes applied. Seven configurations exceeded the 1,536-word scratch limit. The flow follow-up tests round-8 caps of 8, 16, 24 and 32 on the two-level and narrower three-level shapes, and retests the round-9/16 winner with four three-level bank sites. Round numbers are zero-based.

| Third-level groups | Matched shape control | Best bank only | Best pointer only | Best both |
|---:|---:|---:|---:|---:|
| 0 | 935 signed / 936 all-class | — | **934** | — |
| 4 | 939 | 940 | 937 | **937** |
| 8 | 942 | 941 | 939 | 940 |
| 16 | 951 | 950 | 946 | 947 |
| 32 | 1,021 | 981 | 981 | 981 |

The best combined point applies four bank sites and 32 round-8 scalar chains. It uses 1,513 peak live words versus 1,521 for its 939-cycle control. The width-4 round-9/16 flow pointer alone takes 937 cycles. Adding four bank sites to that exact arm takes 938 and reduces peak live words from 1,529 to 1,513.

| Plan | Simulator / scheduled cycles | Peak live words | ALU | VALU | Load | Store | Flow | Flexible issue floor |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Signed two-level control | 935 / 933 | 1,513 | 11,058 | 5,554 | 1,793 | 47 | 814 | 925 |
| All-class two-level control | 936 / 934 | 1,492 | 11,026 | 5,557 | 1,793 | 47 | 814 | 925 |
| Two-level round-9/16 flow pointer | **934 / 932** | 1,497 | 11,028 | 5,544 | 1,794 | 47 | 830 | 923 |
| Width-4 control | 939 / 937 | 1,521 | 11,106 | 5,576 | 1,778 | 63 | 826 | 929 |
| Width-4 bank plus round-8/32 scalar pointer | 937 / 935 | 1,513 | 11,088 | 5,570 | 1,781 | 191 | 827 | 928 |

At 880 cycles the pooled arithmetic budget is 6,600 vector equivalents and the load budget is 1,760 slots. The 934 winner still issues 6,922.5 arithmetic equivalents and 1,794 loads. The lowest flexible issue floor across validated emissions is 917 at 32 groups starting the flow pointer in round 8. That configuration measures 941 cycles. The eight-group control fits the load budget with 1,746 loads and retains an arithmetic-bound 930-cycle floor. Stage two was skipped because every measured emission exceeds the capacity budget at 880 cycles (the public reference and an intermediate milestone) before precedence and scratch constraints.

## CP-SAT refinement

The regular stage-one refiner accepts `--bank-pointer-budget` for a bounded search on packed, values-only plans. It uses separate shape controls and single-arm observations from the study as calibration. CP-SAT picks the third-level packet prefix, bank cap, pointer mode, start round and group quota. Both representations can be off. The objective adds the two estimated changes relative to the selected shape control and uses estimated peak scratch as a tiebreaker. Every second solve requests both representations where feasible, so a small budget samples the interaction. The solver can join independently discovered arms even when their combination appears nowhere in the calibration fit.

The refiner builds each proposal from the current plan and scores its complete execution on both simulator layouts. The trace records build options, applied coverage, prediction, measurement, and the calibration checksum. Changed access rows or fixed build options are marked as extrapolation in the trace. The seed wins a measured cycle tie.

Starting from the signed 935-cycle seed with two proposals, CP-SAT selects the 934-cycle round-9 flow pointer and a width-8 combination with seven bank sites and 32 round-8 scalar chains. The latter measures 940 cycles against its 938-cycle estimate and the 942-cycle width-8 control.

```sh
uv run python -m scripts.emission_structure refine --budget 0 --bank-pointer-budget 2 \
  --seed-plan docs/studies/stage1-packet-935-plan.json \
  --out "$STUDY_DIR/cpsat-plan.json" --save-kernel "$STUDY_DIR/cpsat-kernel.json" \
  --trace "$STUDY_DIR/cpsat-trace.json"
```

## Verification

The 934 winner and the 937 joint candidate passed the strict frozen correctness and speed harness. Symbolic machine-to-SSA replay passed for both candidates and their matched controls on the seven- and eight-word headers. Independently, ordered SSA equivalence proved that the 934 candidate matches the all-class 936 control and that the 937 joint candidate matches the width-4 939 control. Each proof covers all 256 value words and the memory frame outside index storage, for the benchmark shape and zero initial indices.

## Reproduction

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.study_bank_pointer joint "$STUDY_DIR" --pointer-mode window --pointer-mode scalar
uv run python -m scripts.study_bank_pointer flow "$STUDY_DIR"
uv run python -m scripts.study_bank_pointer replay "$STUDY_DIR/replay" --plan "$STUDY_DIR/best-joint-plan.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/best-joint.kernel.json"
uv run python -m verification.kernel_dataflow \
  --kernel "$STUDY_DIR/best-joint.kernel.json" --scheduler "$STUDY_DIR/best-joint.ssa.json"
uv run python -m verification.ssa_equivalence \
  "$STUDY_DIR/best-joint-control.ssa.json" "$STUDY_DIR/best-joint.ssa.json" \
  --values-only --temporal-memory
```

The driver saves the signed incumbent, the best candidate and matched control for each active family, and the overall winner. The checked kernel digest covers the actual emitted bundle sequence.

Replay the selected 934 plan through the standard stage-one entry point.

```sh
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-pointer-934-round9-plan.json \
  --out "$STUDY_DIR/replayed-plan.json" --save-kernel "$STUDY_DIR/replayed-kernel.json"
```
