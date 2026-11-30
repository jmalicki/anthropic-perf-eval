# Carried pointers across deep gathers

Stage 1 found legal starts at rounds 7, 8 and 9 of the height-10, 256-input, 16-round benchmark, each with 32 groups. The compiler discovers starts from consecutive ordinary gathers that reach wrap or the end of a values-only build. It excludes groups served by packet or cached selects. The plan can cap coverage by start round. Earlier starts claim eligible groups first.

The flow-selected window reached **934 simulator cycles, 932 scheduled**, one cycle faster than the signed packet plan. Each window replaces one scalar gather with one full-width load per item and XORs the selected lane with the true input state. The arithmetic window and the carried scalar address each tied the signed plan. With all CSE classes enabled, the unchanged control took 936 cycles. The active variants use all classes because their SSA graphs differ from the signed control.

| Variant | Start | Groups | Cycles | Peak scratch | ALU | VALU | Load | Flow | Vloads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Signed packet control | | 0 | 935 | 1,513 | 11,058 | 5,554 | 1,793 | 814 | 579 |
| All-class packet control | | 0 | 936 | 1,492 | 11,026 | 5,557 | 1,793 | 814 | 579 |
| Portable window, best in study | 9 | 24 | 935 | 1,499 | 11,060 | 5,555 | 1,794 | 814 | 963 |
| Portable window, full coverage | 7 | 32 | 935 | 1,513 | 11,048 | 5,552 | 1,790 | 814 | 1,603 |
| Portable scalar, best in study | 8 | 1 | 935 | 1,497 | 11,051 | 5,555 | 1,793 | 814 | 579 |
| Portable flow-selected window, lower scratch | 9 | 16 | **934** | 1,497 | 11,028 | 5,544 | 1,794 | 830 | 835 |
| Portable flow-selected window, saved fixture | 8 | 16 | **934** | 1,522 | 10,972 | 5,535 | 1,794 | 846 | 963 |
| Portable flow-selected window, full coverage | 7 | 32 | 1,030 | 1,485 | 8,264 | 5,805 | 1,790 | 910 | 1,603 |
| Seven-word header, exact recurrence | 8 | 28 | 929 | 1,510 | 10,907 | 5,517 | 1,794 | 814 | 1,251 |
| Eight-word header, exact recurrence | 8 | 28 | 929 | 1,510 | 10,907 | 5,517 | 1,794 | 814 | 1,251 |

All rows issue 47 stores. Exact-recurrence rows are separate layout-bound diagnostics and the study labels their saved kernels with the required tree base. All other rows use a single kernel for both layouts. Stage 1 CP-SAT proposed partial and full quotas using estimates interpolated from one-group and full-group calibrations. Flow-selected calibration also measured the midpoint. The study measured 55 distinct configurations, including calibration and controls. The estimates pooled ALU and VALU capacity while charging the load, store and flow engines separately. Rankings use measured shaped-greedy cycles and then peak scratch.

## Address and memory proof

Let `B` be the tree base read from header word 4, `i` the logical heap index, `k` the loaded lane that supplies the node, and `b` the parity of the complemented hash state. The pointer is `P = B + i - k`. At a child step, `i' = 2*i + 2 - b`, so `P' = 2*P + (k + 2 - B) - b`. Emission computes the parity-independent FMA alongside the current read. The branch extracts `b` and subtracts it before the next read. The flow variant hoists both values of the addend and selects between them on the flow engine before one pointer-update FMA. The scalar variant sets `k = 0`. The portable window fixes `k = 7` and has `i >= 7` at every legal start, so its complete physical footprint stays in the tree, including both ends of the leaf range. All eight scratch destinations of each vector load participate in scheduling and physical replay.

With a fixed layout, `k = B - 1` gives `P = i + 1` and `P' = 2*P + (1-b)`. The fixed-layout diagnostics emit that single FMA with true parity and reuse the true state at the next XOR. In the seven-word layout, the last leaf's lane 7 can read indices word 0, which exists in a nonempty batch. The location records the combined tree and index footprint so the scheduler orders that read against any packet stores into the index range. The XOR consumes lane 6 only. In the eight-word layout, lane 7 contains the node and the window stops at the tree's last word.

## Reproduce

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.study_deep_pointer calibrate "$STUDY_DIR"
uv run python -m scripts.study_deep_pointer propose "$STUDY_DIR"
uv run python -m scripts.study_deep_pointer measure "$STUDY_DIR"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/best-window-flow.kernel.json"
uv run python -m verification.ssa_equivalence "$STUDY_DIR/935-control.ssa.json" \
  "$STUDY_DIR/best-window-flow.ssa.json" --values-only --temporal-memory
uv run python -m verification.kernel_dataflow --kernel "$STUDY_DIR/best-window-flow.kernel.json" \
  --scheduler "$STUDY_DIR/best-window-flow.ssa.json"
```

The saved round-8 fixture replays through the regular Stage 1 entry point. [934-cycle plan](stage1-pointer-934-plan.json)

```sh
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-pointer-934-plan.json \
  --out "$STUDY_DIR/replayed-plan.json" --save-kernel "$STUDY_DIR/replayed-kernel.json"
```

The flow-selected, arithmetic-window and scalar winners passed the frozen correctness and speed suites, both-layout temporal SSA equivalence to the signed control, and symbolic machine-to-SSA replay. Temporal equivalence checked all 256 values and memory outside index storage.
