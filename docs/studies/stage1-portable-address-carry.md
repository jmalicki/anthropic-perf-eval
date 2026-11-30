# Portable Stage 1 address carry

The saved 902-cycle plan uses 900 scheduled bundles and 1,485 peak scratch words. It keeps all 32 packet grandchild banks and carries the physical packet address through rounds 5 and 8 for all 32 groups at each transition. Thirty round-1 groups use the two-bit path lowering. The plan runs on both header layouts and preserves memory outside the index array. [902 plan](stage1-portable-address-902-plan.json) · [906 plan with narrow bias](stage1-portable-address-906-plan.json) · [Stage 1 trace](stage1-portable-address-trials.json)

## Matched measurements

The [934 seed](stage1-pointer-934-round9-plan.json) reproduces its score and issue positions after the allocator repair. Its physical scratch register assignments change. The repair removes dead vector aliases from address assignment and makes full packet coverage fit. [Allocator diagnosis and shape trials](reference-oracle-projection.md)

| Plan | Simulator / scheduled cycles | Peak scratch | ALU | VALU | LOAD | STORE | FLOW |
|---|---:|---:|---:|---:|---:|---:|---:|
| Round-9 pointer seed | 934 / 932 | 1,497 | 11,028 | 5,544 | 1,794 | 47 | 830 |
| Full geometry, banks and pointers, affine cap 28 | 919 / 917 | 1,373 | 10,868 | 5,458 | 1,677 | 1,087 | 614 |
| Same geometry with 32 affine sites | 918 / 916 | 1,389 | 10,860 | 5,451 | 1,677 | 1,087 | 626 |
| Same plus 30 two-bit path sites | 913 / 911 | 1,429 | 10,820 | 5,427 | 1,677 | 1,087 | 686 |
| Same plus 64 physical address carries | 906 / 904 | 1,421 | 10,722 | 5,382 | 1,684 | 1,087 | 750 |
| Same carries with wider FLOW bias | **902 / 900** | 1,485 | 10,646 | 5,360 | 1,684 | 1,087 | 814 |

The headline is the simulator count, the benchmark number. Scheduled cycles exclude the two `pause` bundles the builder wraps around every kernel; both simulators count them, so each pair differs by exactly 2 (no plan here has an empty bundle). FLOW counts include the two pause bundles. The 906 and 902 arms use equal carry and bank coverage. The wider mode chooses among four precomputed biases using the first two branch bits, then subtracts the final bit in the tree-pointer entry. The normal Stage 1 search measures both forms at matching quotas and keeps the fastest simulator-validated plan. During emission the address carry replaces the original address computation after the memory passes certify their leases. The memory operations keep their address virtual registers, widths, footprints and ordering edges.

The other full-carry pairs measured 910 and 906 cycles with 32 affine sites and 911 and 907 cycles with 28 affine sites. Both pairs used the original branch update. The 906 narrow-bias control with the two-bit path uses less scratch than the other 906 candidate.

## Remaining work toward 880

The 902 kernel uses 6,690.75 arithmetic equivalents (VALU slots plus one eighth of the ALU slots). An 880-cycle result with two pause bundles has 878 issue cycles and 6,585 arithmetic equivalents of capacity, a shortfall of 105.75. The 814 FLOW slots leave 66 slots at 880 cycles.

The [overlapping-window replay and audit](shallow-overlap-consumer.md) saves one arithmetic equivalent and adds one FLOW slot per shallow site in the synthetic fragment. The 902 schedule has 64 nominal sites, in rounds 4 and 15. Converting all 64 would leave a shortfall of 41.75 arithmetic equivalents, two FLOW slots of slack, and an optimistic 886-cycle floor including pauses. A fixed-schedule ALU audit on the 902 plan finds four candidate round-15 groups, 1, 2, 3 and 8, and zero candidates in round 4.

Start with a bounded local reschedule of round 15, group 1. Place the parity streams in overlapping scratch spans using three-word child, child, root records. Give each eight-word load a positive issue separation from the next overlapping load, and require the old root read to issue no later than the overwrite. A same-bundle read uses the old word. Include shifted condition and output liveness, the new selections and all scratch writes in the model. Check both layouts and compare the matched schedule before widening to the other feasible groups. [Overlap replay and issue-order evidence](shallow-overlap-consumer.md) · [Pinned 880 attribution](934-to-880-attribution.md)

## Reproduction

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-pointer-934-round9-plan.json \
  --bank-pointer-budget 2 --two-bit-budget 6 --packet-address-budget 6 \
  --out "$STUDY_DIR/winner.plan.json" --save-kernel "$STUDY_DIR/winner.kernel.json" \
  --trace "$STUDY_DIR/trace.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/winner.kernel.json"
```

Pass the saved 902 or 906 plan to ordinary `refine --budget 0` for an exact replay. Regenerate the geometry calibration with `uv run python -m scripts.study_packet_coverage "$STUDY_DIR/calibration.json"`. It uses shape-matched control, bank-only and pointer-only measurements from the repaired allocator. The two-bit path phase measures its own calibration on the selected geometry.

Machine replay and temporal equivalence against the matched 906 control proved the 902 result for both headers, covering all 256 output words and the memory frame outside the index array under the benchmark preconditions.

Export the same saved plans with a scheduler JSON, then run both proof passes and the overlap audit:

```sh
uv run python - "$STUDY_DIR" <<'PY'
import json
import sys
from pathlib import Path

from scripts.study_bank_pointer import measure

out = Path(sys.argv[1])
for name in ("906", "902"):
    path = Path(f"docs/studies/stage1-portable-address-{name}-plan.json")
    print(name, measure(out, json.loads(path.read_text()), save=name))
PY
uv run python -m verification.kernel_dataflow \
  --kernel "$STUDY_DIR/902.kernel.json" --scheduler "$STUDY_DIR/902.ssa.json"
uv run python -m verification.ssa_equivalence "$STUDY_DIR/906.ssa.json" "$STUDY_DIR/902.ssa.json" \
  --values-only --temporal-memory
uv run python -m scripts.replay_packet_overlap --schedule "$STUDY_DIR/902.ssa.json"
```
