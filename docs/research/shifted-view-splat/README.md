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

Run in the repository Python environment. The ordinary tape is archived. The current input is the full 883 gather candidate with digest recorded above. Use the [public cache procedure](../public-kernels/README.md) for the 865 input. `--out` optionally writes a patched tape per input into an existing output directory using fresh filenames.

```sh
study=docs/research/shifted-view-splat
python "$study/replay.py" docs/research/target860-resource/native.kernel.json.gz \
  "$CURRENT_883" --reference artifacts/public-kernels/865.kernel.json \
  --screen-880 docs/research/packed-pooled-880/kernel.json.gz > shifted-replay.json
diff -u "$study/receipt.json" shifted-replay.json
```
