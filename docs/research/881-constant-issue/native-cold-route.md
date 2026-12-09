# Cold recovery from native 883 to 881

The [cold retiming command](../../../scripts/research/cold_native_retiming.py) takes one generated native 883-cycle reserve tape at height 10, batch 256 and 16 rounds. It discovers the two calendar contractions and writes the verified physical kernel and an optional stage report. The report records each tape's instruction digest and the deterministic work of each solve. It also distinguishes physical calendar length, counted empty issue rows, and inactive rows that contribute no simulator cycles.

1. Discover earlier equal store pointers and retire their redundant address additions. Lower unit FMAs and allocate physical scratch with a four-cycle reuse guard. [Store-pointer pass](../native-store-pointer-reuse.md)
2. Search precedence-closed cuts and local retiming windows for an 882-tick seed with at most one extra FLOW issue. Synthesize its affine startup on both header layouts and select the temporary with the greatest forward reuse slack after its final read. [Calendar and affine startup](../882-affine-flow/discovered-startup.md)
3. Move uniform arithmetic setup to earlier broadcasts where their original inputs and scratch lifetimes permit it. Share equal physical operands to retire additional issues. [Preparation and contraction](cold-preparation.md)
4. Contract the prepared physical schedule to 881 and resolve the remaining overload with an exact same-tick encoding. Replay the emitted tape symbolically against the generated affine tape on both header layouts.

## Verified run

The reserve plan regenerated the source instructions byte for byte, with SHA-256 `4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b`. An independent integration run from this export on main `f160489a` removed 30 redundant address additions, lowered 32 unit FMAs, and verified 145,999 scratch-word reads after allocation. The guarded tape matched the published parent instruction digest. The input was 883 executed cycles in 883 physical rows.

| Solve | Consumed deterministic work | Result |
| --- | ---: | --- |
| FLOW calendar | 9.03950615 | 882 ticks, one extra FLOW issue at tick 109 |
| Affine startup | 0.09604703 | 882 executed cycles, bank at word 1528 with next overwrite at tick 315 |
| Operand sharing | 0 | Seven retired issues after moving two broadcasts earlier |
| Final contraction and encoding | 72.85460223 | 881 executed cycles |
| Total | **81.99015541** | **Verified physical tape** |

The final ordered instruction SHA-256 is `a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2`. The tape is checked in as [native-cold-881.json.gz](native-cold-881.json.gz): the output of `scripts.research.cold_native_retiming` on macOS arm64 (Homebrew OR-Tools) from the 883 tape of `docs/studies/stage1-graded-883-plan.json`, at commit `f11c88c73a4de187743327455d2a960a3da9daa5`; ordered instruction SHA-256 `a7c4d095…` as above, and SHA-256 `459a45208c0c4a9a51db8731dfa6fadbe49303b11209ae57aa8ec3d6068f2428` of the uncompressed file. This step is not byte-reproducible across platforms: on CI's Linux runner (pinned OR-Tools archive) the same command exhausted the flow-calendar budget (12.0 deterministic units over 21 window solves, 882 target ticks) and returned `flow_calendar_unresolved`. `tests/test_880_pin.py` therefore starts the chain to 880 from this file and runs cold retiming only as a reported, non-pinned check. A rerun on main `f07406999` (2026-12-08, macOS arm64) emitted the same tape but consumed 79.55 deterministic units in total, the final contraction 70.41 instead of 72.85: deterministic time is not exactly portable between machines or OR-Tools builds even when the output is. The run took about 4 minutes of wall time. [Performance table and the full chain to 880](../../PERFORMANCE.md#reproduce-the-880-kernel). The 881 physical rows all contained instructions and all counted as cycles. The output matched the previously measured maximum-slack result byte for byte in a comparison after emission. It passed strict upstream correctness and all eight speed thresholds. Both header layouts preserved the memory frame and wrote exactly 256 index words and 256 value words.

## Reproduction

Use the project's release Rust extension to export the 883 tape from the [reserve plan](../native-reserve-shift.md). The cold retiming stage takes that JSON as its only tape input. Run it under solver slot S with unused output paths.

```sh
run=$(mktemp -d)
uv run python scripts/build_slot.py run --slot any-build --who native-reserve-export \
  --purpose "Export the native reserve kernel" --minutes 3 -- \
  uv run python -m scripts.research.greedy_neighbourhood \
  --plan docs/studies/stage1-graded-883-plan.json --control-only \
  --only plan/justify10 --out "$run/native"
native="$run/native/control.plan.justify10.kernel.json"
uv run python scripts/build_slot.py run --slot S --who native-cold-retime \
  --purpose "Discover and verify the 881-cycle kernel" --minutes 7 -- \
  uv run python -m scripts.research.cold_native_retiming "$native" \
  --out "$run/recovered.json" --report "$run/stages.json"
uv run python scripts/build_slot.py run --slot any-build --who native-cold-grade \
  --purpose "Grade and check both memory frames" --minutes 3 -- \
  sh -c '
    scripts/check_upstream.sh --strict --kernel "$1" &&
    uv run python -m scripts.memory_contract_report --kernel "$1" \
      --contract frame-preserving --layouts all --enforce
  ' _ "$run/recovered.json"
```

The default deterministic budgets are 12 for FLOW calendar discovery, 5 for affine startup selection, 1 for operand sharing, and 95 for the final contraction and encoding. The standalone affine startup CLI accepts an existing FLOW calendar seed and exposes `--prefer-forward-slack`.
