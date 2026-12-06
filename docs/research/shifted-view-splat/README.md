# Using shifted VSELECT views to broadcast a scalar

Seven startup broadcasts on each of two native 883 tapes can run as overlapping VSELECT views. The checked patch removes seven VALU issues and adds 31 scalar ALU issues, saving **25 pooled arithmetic lanes**. Both runs still take 883 bundles with 1,655 LOAD, 861 FLOW and 95 STORE issues. Structural replay proves equality of final memory and the written-address set on both benchmark headers. Both native variants pass the strict frozen grader and complete machine and protected-frame replays on seeds 123 and 9241. [Replay receipt](receipt.json)

| Full tape | ALU before → after | VALU before → after | Pooled arithmetic before → after |
| --- | ---: | ---: | ---: |
| Ordinary 883, `4e516339…` | 10,471 → 10,502 | 5,273 → 5,266 | 52,655 → 52,630 |
| Current gather 883, `5c09684d…` | 10,479 → 10,510 | 5,272 → 5,265 | 52,655 → 52,630 |

## Shifted operands in the public 865

An alternating mask has nonzero even lanes and zero odd lanes. The carrier has copies of a word `x` at offsets 1, 3, 5 and 7. `vselect d, mask, carrier+1, carrier` reads `x` from the first view on even lanes and the second view on odd lanes. The two views span nine words including their unselected fields. If a scalar producer writes the first selected carrier word directly, three `+ 0` copies suffice. This lowering costs three ALU issues and one FLOW issue in addition to the existing scalar producer, versus eight arithmetic lanes and one VALU issue for `vbroadcast`.

The exact public 865 executes nine of these three-copy VSELECTs and six VSELECT splats using carriers supplied by VLOAD. The trace checks their four reaching data words and their common mask on both seeds. The four nonzero mask words come from already-needed literals 4097, `0x7ed55d16`, `0xc761c23c` and `0xe9f8cc1d`. The odd mask words retain initial scratch zero. [Public capture provenance](../public-kernels/README.md) · [Pinned builder](https://github.com/Kiet1308/take-home-fork/blob/2a13debc6420b43e65e2f9f16e79836321ffb537/perf_takehome.py)

## Full tape cost and placement

Both native tapes have 30 broadcasts and zero open FLOW slots before their last first broadcast use. The patch takes seven existing FLOW immediate clocks. Three displaced definitions rebind their scalar readers to an already existing equal word. Both tapes use the loaded header rounds value 16 and a separate loaded 32. The ordinary tape also uses a lane of a computed 33 vector. The current tape uses a previously loaded 64 with sufficient lifetime. The other four displaced definitions become scalar ALU instructions in available earlier slots.

The four paid mask literals retain their issue clocks and migrate to four even words in fresh scratch, with all reaching scalar readers redirected. The last literal also serves as the first carrier word at one site. The patch adds three copies there and four at each of the other six sites, or 27 copies. Those copies and the four new immediate computations account for all 31 introduced ALUs. The proof follows every retained result version across its new write window and checks every generated bundle's issue widths and scratch writes. The reserved prologue region starts at scratch 1302 on the ordinary tape and 1257 on the current tape. Its last selected consumer executes at tick 11 or 12, respectively.

A separate cold fixture finds the latency cost. With one arbitrary scalar already in a carrier word and with the dedicated mask charged, ordinary broadcast and VSTORE take two bundles. Three copies and four comparisons can coissue, then FLOW and VSTORE take one bundle each, for a total of three. Both machines reproduce the same eight observable words on 35 inputs, including zero and the largest u32.

The archived packed 880 tape has 29 broadcasts and a latest replacement deadline of tick 174. Its first vacant FLOW slot is tick 761. With the original reaching scalar versions and all other instruction dates fixed, none of the 29 broadcasts has even one vacant ALU copy slot before its deadline while its scalar is available. This screen leaves a fresh retime outside its scope. [Archived 880 tape](../packed-pooled-880/README.md)

The replayer is a post-placement research prototype with separately bound sites on each full tape. A native SSA alternative needs an allocator constraint for two overlapping operand views, the shared mask lifetime and initial-zero words, and an explicit charge for the FLOW slot. That representation would allow selection between the alternatives before assigning scratch and dates.

The same construction also composes with staging-bank relocation on dual16, saving eight arithmetic lanes and two LOAD issues at 887 cycles. [Dual16 replay](dual16.md)

## Reproduce

The ordinary and packed 880 tapes are tracked. To regenerate the gather 883 tape, use the [integrated compiler](https://github.com/jmalicki/anthropic-perf-eval/commit/d07ccde6fa953a33e1f499e9b4cf573289d5c5b9) from [#759](https://github.com/jmalicki/anthropic-perf-eval/pull/759), its [pinned Python driver](https://github.com/jmalicki/anthropic-perf-eval/blob/f014c26fd9439e6e4f0c6874a73355b32294d529/docs/research/native-gather-pack/run.py), and the [#756 origin certificate](https://github.com/jmalicki/anthropic-perf-eval/blob/69c993dbf6eacf02139a72d11ffa1c3f065ab25e/docs/research/native-origin-bridge/certificate.json.gz). The compiler commit includes the origin bridge and is reachable from `repro/shifted-view-gather-883`.

The driver expands the committed `docs/studies/stage1-graded-883-plan.json` and its R3 address encodings for height 10, batch 256 and 16 rounds. Build against native OR-Tools 9.15.9999. The run uses the warm scalar incumbent, open gather and Boolean select/FMA choices, one worker, seed 0, interleaving, the makespan objective and a zero gap target. The run uses 12 deterministic units. The recorded open arm consumed 12.000065 deterministic units and kept the 883-cycle tape. A repeat at these pins regenerated the exact tape digest and the shifted-view receipt. [Native model and matched arms](https://github.com/jmalicki/anthropic-perf-eval/blob/f014c26fd9439e6e4f0c6874a73355b32294d529/docs/research/native-gather-pack/README.md)

```sh
export PYTHONPATH=.
gather=$(mktemp -d)
git fetch origin refs/heads/repro/shifted-view-gather-883 \
  f014c26fd9439e6e4f0c6874a73355b32294d529 69c993dbf6eacf02139a72d11ffa1c3f065ab25e
git worktree add --detach "$gather/compiler" d07ccde6fa953a33e1f499e9b4cf573289d5c5b9
git show f014c26fd9439e6e4f0c6874a73355b32294d529:docs/research/native-gather-pack/run.py \
  > "$gather/run.py"
git show 69c993dbf6eacf02139a72d11ffa1c3f065ab25e:docs/research/native-origin-bridge/certificate.json.gz \
  | gzip -dc > "$gather/certificate.json"
printf '%s  %s\n' 7b88140cdbeb0d1ae487be195ca322e3c5efbb3d44b144be759b47e14f721293 \
  "$gather/certificate.json" | shasum -a 256 -c -
(
  cd "$gather/compiler"
  uv run --locked python -m scripts.build_slot run --slot any-build \
    --who shifted-view-replay --purpose "Build pinned gather exporter" --minutes 10 \
    -- sh scripts/build_scheduler_rs.sh --release
  uv run --locked python -m scripts.build_slot run --slot S \
    --who shifted-view-replay --purpose "Export pinned gather 883" --minutes 8 \
    -- "$PWD/.venv/bin/python" "$gather/run.py" native open "$gather/open" \
    --certificate "$gather/certificate.json" --budget 12
)
CURRENT_883="$gather/open/tape.json"
printf '%s  %s\n' 5c09684d7d2f5b400a3518946e75f515368226a09d1243e9d156dff4b0d49b02 \
  "$CURRENT_883" | shasum -a 256 -c -
```

Use the [public cache procedure](../public-kernels/README.md) for the 865 input, then invoke the study from this checkout. `--out` optionally writes a patched tape per input into an existing output directory using fresh filenames.

```sh
study=docs/research/shifted-view-splat
uv run --locked python "$study/replay.py" docs/research/target860-resource/native.kernel.json.gz \
  "$CURRENT_883" --reference artifacts/public-kernels/865.kernel.json \
  --screen-880 docs/research/packed-pooled-880/kernel.json.gz > shifted-replay.json
diff -u "$study/receipt.json" shifted-replay.json
```
