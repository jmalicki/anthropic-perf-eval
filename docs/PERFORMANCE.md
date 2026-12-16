# Performance by approach

This page lists the expected performance of each major approach on the benchmark: forest height 10, batch 256, 16 rounds. Every cycle count here is benchmark simulator cycles (`machine.cycle`), the number `./scripts/check_upstream.sh --strict` prints. Speedups are over the 147,734-cycle scalar baseline (`scripts/measure_baseline.py`).

Each approach keeps its own best row, even when another approach beats it overall, so that each one can be improved later. A second row appears only when it is better on another axis that matters: a stricter contract, or reproducibility from main. Recipes dominated within their approach are not listed.

**Default greedy** runs in 1,990 cycles (74.2x, graded). Enabling [automatic selection phases 1–3](AUTO_PHASES.md) reaches **884 cycles** from the ordinary input with no caller-supplied layout, plan or tape. CP-SAT shortlists implementations before greedy scheduling. The [historical ladder](#what-the-compiler-finds-on-its-own) measures the earlier approaches.

**Best overall: 880 cycles (167.9x)**, our own kernel, frame-preserving on both header layouts, reproduced end to end from main on 2026-12-08 ([row 1](#the-table), [recipe](#reproduce-the-880-kernel)).

**External context.** According to the project maintainer, a verified score of **860 cycles** has been published on the same upstream benchmark contract; the kernel behind it is not public, and no public source for it is linked here. 860 is therefore the best known result, not 880, and 880 is not the target. Public, inspectable tapes exist at 861, 864 and 880 (Sakauma, [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md)); all three, with a public 865, passed strict frozen correctness and the eight speed tests on the frozen seven-word-header simulator ([public-reference-calendars](research/public-reference-calendars.md); that doc does not establish portable memory behaviour), and none is frame-preserving (they overwrite header and tree). Our 880 is frame-preserving on both layouts. Community leaderboard entries of 861 to 863 are a separate matter and are not evidence about the 860.

## Benchmark workflow

From the project root, build the extension with `./scripts/build_scheduler_rs.sh --release --features cpsat`.
Run `./scripts/test.sh benchmark` for the native 883 build from its saved plan and the archived 880 replay.
Both require strict upstream success at height 10, batch 256, 16 rounds and frame preservation on both layouts.
The native build also requires symbolic dataflow replay. Deep CI separately reports rebuilding 880 from
the saved 881 tape and trying to recover 881 from 883 with a fresh solver run. A cold recovery xfail
leaves the archived result intact.

For a new candidate, use `generate_ssa_kernel.py --execution-contract graded --memory-contract frame-preserving --validate --save-kernel candidate.json`
with your build options. Require PROVED and PASSED, then run `sh scripts/check_upstream.sh --strict --kernel candidate.json`
and `uv run python -m scripts.memory_contract_report --kernel candidate.json --contract frame-preserving --layouts all --enforce`.
Only the final simulator count is the score. For checkpoint debugging request `--execution-contract per-yield`.
Reproduce older wrapped numbers with `--execution-contract per-yield-wrapped`. Never correct an old score by
subtracting two. Empty bundles and control flow matter.

For a small solver comparison:

```sh
uv run python -m scripts.run_cpsat_ablation --instances 2x16@5 --config baseline: --config makespan:--cpsat-objective=makespan --out-dir build/compare
python3 scripts/audit_ablation_runs.py build/compare
```

Match seeds, workers, input, contracts and total deterministic budget. Record actual consumption.
The ablation runner defaults to solver seed 1, graded execution and frame-preserving memory.
Format 2 results use `cycles` for the simulator and `scheduled_cycles` for the solver schedule.
Bounds are in scheduled ticks. Editing a plan in place invalidates cached solves.
For legacy cells, `--report-only` requires a validated log matching the saved workload, options,
budget, deterministic time and schedule. A newer log can belong to an interrupted rerun, so the
report leaves that score blank. Use the auditor to inspect the raw evidence. Repeats with mixed
execution or memory contracts receive no combined score or delta.
An early or backstop stop is incomplete even if the kernel validates. The auditor flags budget
overshoots above 25% for review and exits 1 on concerns or unrecognized logs. It does not run a
solver or certify a result. Use `--json` for all rows.

For a local inventory, run `python3 scripts/project_snapshot.py` (cached refs) or add `--live` (GitHub CLI
and origin). Capture `--live --json` outside the checkout and pass it back with `--live --since FILE`.
This compares PR and worktree metadata and path lists. It cannot detect edits that leave paths
and status unchanged. Local reports contain file paths and do not establish that cleanup is safe.

## Terms

- **Execution contract** (`docs/EXECUTION_CONTRACT.md`): `graded` (generator CLI default) has no pause bundles and is exactly what the upstream harness runs (`enable_pause=False`). `per-yield-wrapped` adds a leading and a trailing pause bundle; both are counted as cycles, so it scores 2 more than the same schedule under `graded`. Both pass the upstream tests.
- **Memory contract**: `frame-preserving` (header and tree unchanged at exit, Indices region free to use under values-only) is stricter than `graded` (only what the upstream harness observes). "Values-only" means the final indices are not part of the output (the upstream tests compare only values); "full output" means the final indices are stored and checked too (`indices=must-equal`).
- **Stores and reloads** means stores other than the output stores: packet records, banks or spills written to the Indices region and loaded back. A values-only kernel has 32 output stores; a full-output kernel has 64.
- **Reproduced** rows were rebuilt by the commands below from a clean worktree of main, with a release extension built in that worktree. **Documented** rows were not rerun; their numbers come from the cited doc.

Reproduced numbers were measured on main `f07406999` (2026-12-08). Main `4b5e241a6` (#929) differs from it only in the study scripts under `docs/research/ordinary-record-chain/`, which none of these builds use. The 880, 881 and 883 rows were also reproduced, byte for byte, on `f11c88c73` earlier the same day.

## The table

All rows are straight-line (no jumps) unless the approach says otherwise. All rows pass the unmodified upstream simulator and tests (`./scripts/check_upstream.sh --strict`, correctness plus all eight speed thresholds) unless marked.

| # | Approach | Cycles | Speedup | Execution / memory contract, output | Intermediate stores | Scheduler | Validation | From main alone? | Status |
|---|---|---:|---:|---|---|---|---|---|---|
| 1 | **Stage 1 plan, native compiler, then physical tape passes (best overall)** | **880** | 167.9x | graded / frame-preserving (both layouts), values-only | yes (63) | shaped greedy, then CP-SAT window retiming, then fixed-calendar CP-SAT encodings and pooled list rescheduling | 883 source PROVED; each pass: paired-header symbolic memory equality with its parent; PASSED; strict; frame enforced; 879 certificate re-checked | yes; one archived input (`packed-pooled-880/memory.json.gz`) | reproduced, byte-identical to `docs/research/packed-pooled-880/kernel.json.gz` |
| 1a | same, stopping after CP-SAT retiming (no research tape passes) | 881 | 167.7x | graded / frame-preserving, values-only | yes (63) | shaped greedy, then `cold_native_retiming` (CP-SAT) | 883 source PROVED; retimed tape verified on both headers by the tool; strict; frame enforced | yes | reproduced (instr `a7c4d095…`) |
| 1b | same, compiler only (plan replay) | 883 | 167.3x | graded / frame-preserving, values-only | yes (63) | shaped greedy (`--greedy-justify 10`, reserve shifts) | PROVED (dataflow replay, both layouts); PASSED; strict; pinned in CI by `tests/test_891_incumbent_pin.py` | yes | reproduced, byte-identical to the pin |
| 2 | Ordinary compiler, automatic packet choice (`--auto-joint-packet-portfolio`) with hand-chosen general flags, no saved plan ([which flags](#what-the-compiler-finds-on-its-own)) | 888 | 166.4x | graded / frame-preserving, values-only | yes (63) | shaped greedy; whole-program CP-SAT (2 det. units) returns the same 888, bound 885 | PROVED; PASSED; strict; frame holds on both layouts | yes | reproduced (instr `8418d02a…`, matches the doc) |
| 3 | With jumps (indirect dispatch at one late cut, retained-table arm) | 890 | 166.0x | graded (as its parent 883 kernel) / frame-preserving on frozen7 and local8 (2 seeds), values-only | yes | ordinary 883 tape plus a regional CP-SAT solve over the dispatch splice | strict upstream: correctness and all 8 speed tests at 890; frame-preserving holds; local and frozen machines on 4 seeds (doc) | yes, with two caveats: the study's byte-pinned SSA digest (`84b67184`) cannot match a rebuild, because the scheduler JSON embeds the git sha and the growing `run_options`, so it had to be relaxed (the kernel pin kept); and `study.py` needed a patched copy to write the tapes out. The build commit is likely `f07406999` (the only scheduler JSON embedding a sha says `f07406999f17`; the run's worktree is gone). The input tapes still come from scripts at pinned commits `4f8b795c` and `1a91d6d1` | reproduced by a separate run from main at the time of the run (2026-12-08; build commit likely `f07406999`) (tape `e8d1cbaf`, byte-identical to the checked-in receipts), [native-dispatch-boundary-schedule](research/native-dispatch-boundary-schedule/README.md) |
| 4 | No intermediate stores (only output stores) | 990 | 149.2x | per-yield-wrapped / frame-preserving, full output | none (64 output stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds | yes | reproduced (`no_packet_990.json`) |
| 5 | Full output (values and indices stored and checked) | 971 | 152.1x | per-yield-wrapped / frame-preserving, full output | yes (12 packet setup stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds | yes | reproduced (`packet26.json`) |
| 5a | Full output, a different plan (`values_tree_xor.json` in full-output mode) with `coalesce-loads`; the same plan without it runs 971 | 968 | 152.6x | per-yield-wrapped / frame-preserving, full output | yes (79 store slots; row 5 has 76) | shaped greedy | per the doc: local validation, machine replay on both layouts, temporal SSA equivalence, strict | documented at a pinned checkout; not tried on current main | documented, [TEMPORARY_MEMORY_TRANSFORMS.md](TEMPORARY_MEMORY_TRANSFORMS.md#shared-load-coalescing-on-the-same-plan) |
| 6 | Generator flags and a pre-Stage 1 emission plan (no Stage 1 plan, no packets) | 1,014 | 145.7x | per-yield-wrapped / frame-preserving, full output | none (64 output stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds; pinned by `tests/test_justify_on_best_pin.py` | yes | reproduced |

Whole-program CP-SAT is not a separate row because it has never beaten its greedy start at 16 rounds. Row 2's CP-SAT run is the current example: it accepts the complete 888 hint, proves a bound of 885 for that emission and returns 888 at 2 deterministic units. CP-SAT does contribute to row 1, as windowed retiming and fixed-calendar encoding solves on the physical tape.

Row 4 is full output. The values-only kernels without intermediate stores on record are older and slower: 1,152 cycles (`--merge-hash-stages --index-form mirrored --cached-select bits --values-only`) and 1,149 (the same with `mobius`), in [EMISSION_ABLATION.md](EMISSION_ABLATION.md). Not rerun. A values-only version of the 990 plan has not been measured.

## What limits each row, and what might improve it

Only what the docs or these runs support; "not known" otherwise. Every bound below is about one fixed set of instructions: it says no reordering of exactly those instructions can be faster. A different set of instructions (another emission, other scratch addresses, other memory ordering) may be faster, as the 860 shows.

1. **880:** no reordering of this exact set of instructions finishes in 879 cycles, even allowing any vector ALU operation that can run as eight scalar ALU operations to do so. The [879-cycle price certificate](research/packed-pooled-880/target-879.json) proves it (re-checked in this run: the work needs 52,534 priced units, 879 cycles supply 52,512). A different set of instructions may be faster; going lower needs different instructions, scratch layout or memory dependencies ([packed-pooled-880](research/packed-pooled-880/README.md)). The [dual16 sparse 880](research/dual16-existing-carriers/README.md) tape issues 13 fewer arithmetic lanes at the same 880 cycles.
   - 1a, **881:** no reordering of the 881 tape's instructions finishes in 880 ([certificate](research/881-constant-issue/target-880.json)); the tape passes of row 1 change the instructions, which is how they reach 880.
   - 1b, **883:** for the compiler's expanded set of instruction choices, no schedule finishes in 881 or less; the proved lower bound is 882 ([target860-resource](research/target860-resource/README.md)), and whether 882 is reachable is open. The physical passes that reach 881 and 880 run on the emitted tape, outside the compiler ([881 README](research/881-constant-issue/README.md)); moving them into the compiler is open.
2. **888:** for these emitted instructions no schedule can finish before 885: the generator prints a capacity floor of 883 and a static head/tail bound of 885, and CP-SAT proves 885 in 2 units. Whether 885 to 887 is reachable is open. The gap to row 1b's 883 lies in choices the saved plan makes and the automatic path cannot take; [the attribution below](#where-the-gap-comes-from) measures them one at a time, and the coupled ones remain unattributed.
3. **890:** at the fixed cut, the dispatch keeps a 7-tick penalty against ordinary code. Its causes are the late dispatch key and fixed scratch-address reuse; changing either one alone need not recover it (doc). With both implementations available, the regional optimum keeps the ordinary code (883). This is the limit of one splice on one fixed-register graph, not a limit on jumps: a restructured emission designed around dispatch is outside what was measured. On the current emission, further sites gave 947 to 963 (documented), the kernel is arithmetic-bound (about 68 arithmetic lanes per site) and FLOW is busy through cycle 735, so splicing more dispatch into today's instructions is unlikely to beat 880. The public 861 (dispatch) and 864 (straight-line) are different kernels by different authors, so their difference is not what jumps are worth.
4. **990:** adding packet bands (intermediate stores) took the same plan family to 971 (row 5). A values-only variant is not measured.
5. **971:** `coalesce-loads` has not been measured on this plan (`packet26.json`); on `values_tree_xor.json` it took 971 to 968 (row 5a). Dropping the final index stores (values-only) with the same 26 packet groups gives 962; 961 also needed CP-SAT to reselect the coverage, to 23 groups ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#eliminating-dead-final-index-stores)). Not known for full output beyond that.
6. **1,014:** the generator prints a load-bound emission floor of 995 for this run. Later approaches lowered it by changing the emission (Stage 1 plans, packets).

## What the compiler finds on its own

See [automatic greedy selection](AUTO_PHASES.md) for the opt-in Phase 1–3 search and a cumulative ablation command. The historical ladder below predates those switches.

The rows above all use human input: the 880 replays a chain of tape passes, the 883 replays a saved Stage 1 plan, and even the 888 needs hand-picked flags. This section measures what the compiler finds from the benchmark problem alone, with no saved plan, recipe file, archived input or hand-picked site argument, and then what each piece of human input is worth.

Measured on `f07406999` (main `4b5e241a6` has identical compiler code), 2026-12-08, under the historical wrapped execution contract unless a rung sets another. Every kernel listed with a cycle count is PROVED by dataflow replay, PASSES numeric validation and passes upstream correctness; "speed" says how many of the eight upstream speed thresholds it meets. Memory contract: frame-preserving held on both layouts for every kernel. Greedy runs are deterministic. CP-SAT runs used `--cpsat-deterministic-time 60` with the wall-clock backstop at one hour.

### The ladder

| Rung | What was given | Cycles | Speedup | Execution contract | Speed thresholds | Notes |
|---|---|---:|---:|---|---|---|
| 1a | Historical default: `generate_ssa_kernel.py --rounds 16 --use-greedy --execution-contract per-yield-wrapped` | **1,992** | 74.2x | per-yield-wrapped (then default) | 3 of 8 | values-only (the default output contract) |
| 1b | Nothing, CP-SAT path (the default scheduler), budget 60 | not completed | | per-yield-wrapped | | **Stopped by the user:** the first run grew to about 34 GB resident (reported by the project owner when they killed it by hand; not in the logs) and was killed after about 33 minutes, at the greedy hint's makespan (1,992 scheduled; bound 1,257). A retry that had started before the stop instruction reached this run ended at 1,993 (3 of 8 speed thresholds) on the one-hour wall-clock backstop, not on the 60-unit deterministic budget (it reported 421.8 units), so that number depends on machine load and is not a measurement to rely on; its memory was not recorded. |
| 2a | One automatic switch: `--auto-joint-packet-portfolio` | refused | | | | "automatic packet bands require mirrored index and path bits"; the next check in `require_ordinary` (`solver/ordinary_packet_layout.py`) also requires graded execution and the ordinary shallow cache (`tree_reduce_max_depth` 3), read from the code and not hit in this run. `--auto-packet-band` and `--auto-cached-pair-high` are included in it; `--auto-xor-masks` cannot be combined with packet bands. |
| 2b | The switch plus the four flags it requires (`--index-form mirrored --select-bit-source path --cached-select bits-flow --execution-contract graded`), greedy | refused | | graded | | scratch budget exceeded (1,570 > 1,536 words). Same without the switch. |
| 2c | Same, CP-SAT path, budget 60 (a first attempt was stopped by the user at 44 s; this is the retry) | failed | | graded | | the chooser kept the ordinary layout ("Joint packet choice: ordinary": its greedy trials do not fit either), then the per-section scratch repair of section 2 ended UNKNOWN at the 60-unit budget and the build stopped. A larger budget might let the repair finish; not measured. The error message quotes the 1,800 s wall-clock limit, but the solve ended on the 60-unit deterministic budget (status UNKNOWN). |
| 2d | Same four flags, no switch, CP-SAT path, budget 60 | failed | | graded | | the same section-2 scratch repair (same model fingerprint) ends UNKNOWN and the build stops |
| 2e | Stage 1 search tool from scratch: `emission_structure refine --budget 40 --place --rewrites`, no seed plan | **1,004** | 147.1x | per-yield-wrapped | 8 of 8 | 12 minutes. The search chooses the tree-access encoding per group and round itself, but builds every candidate with the hand-selected shaped greedy and rewrites built into `scripts/justify_on_best_sweep.py`; its first global solve gave 1,049. |
| 3a | Hand-selected general flags, no saved plan, no switch: the four flags, `--merge-hash-stages`, the seven shaped-greedy flags, `--physical-scratch-retime` | 1,103 | 133.9x | graded | 8 of 8 | |
| 3c | 3a plus the saved plan's scheduler options and rewrites (`--greedy-justify 10`, chain-first, native-first, reserve shifts, R16, R17 final) | 1,094 | 135.0x | graded | 8 of 8 | |
| 3b | 3a plus `--auto-joint-packet-portfolio` (the documented recipe, row 2 above) | **888** | 166.4x | graded | 8 of 8 | about 8 minutes; CP-SAT returns the same 888 (earlier run recorded in the ordinary-record-chain note: 888, bound 885, 2.00012 deterministic units; not part of this ladder) |
| plan | Saved Stage 1 plan (row 1b above) | 883 | 167.3x | graded | 8 of 8 | |
| chain | Saved plan, CP-SAT retiming, tape passes (row 1 above) | 880 | 167.9x | graded | 8 of 8 | |

**What the automatic rung may keep.** Only contract settings should be allowed (`--execution-contract graded`, `--memory-contract frame-preserving`). That is not enough: the automatic switch also requires `--index-form mirrored`, `--select-bit-source path` and a bit-select cache mode (`--cached-select bits-flow` here), and with exactly those it produces no kernel (2b, 2c). Every flag beyond them in the 888 recipe (rung 3b) is a hand choice: `--merge-hash-stages`, the seven shaped-greedy flags and `--physical-scratch-retime`.

**The gap.** The default greedy CLI now finds 1,990 graded cycles (1,992 with the historical wrappers), a gap of 1,110 to 880. The CP-SAT rung was not completed. The automatic modes cannot start without hand-selected prerequisites, and with only those prerequisites they do not produce a kernel (rungs 2b, 2c). The Stage 1 search tool gets to 1,004 (124 above 880) but carries hand-selected scheduler settings. Hand-selected general flags without any saved plan reach 888 (8 above 880) once the automatic packet portfolio is switched on.

### Where the gap comes from

Each override of a higher rung was removed from it one at a time, and added alone to the rung below, using cheap greedy builds. Numbers are cycles after the change; the effects interact, so they do not add up. CP-SAT conclusions might differ, but on these emissions CP-SAT returned its greedy start unchanged (row 2), so the greedy is representative of what the default pipeline delivers.

**Rung 1 to rung 3 (flags added alone to the bare defaults, 1,992):**

| Added alone | Cycles | Effect |
|---|---:|---|
| `--execution-contract graded` | 1,990 | −2 (the two pause bundles) |
| `--merge-hash-stages` | 1,958 | −34 |
| `--index-form mirrored` | 1,953 | −39 |
| `--greedy-justify 10` | 1,992 | 0 |
| `--cached-select bits-flow` | 2,242 | +250 |
| `--cached-select bits-flow --select-bit-source path` | refused | scratch budget (1,570 words) |
| the seven shaped-greedy flags | refused | scratch budget (1,638 words) |
| the four flags the switch requires | refused | scratch budget (1,570 words) |
| the four flags plus the seven shape flags | 1,112 | −880, only together |
| the same plus `--merge-hash-stages` | 1,108 | |

Path bits and the shaped greedy each fail on their own and work only together: the default greedy cannot fit path bits in scratch, and the shaped greedy cannot fit the default emission.

**Rung 3b (888) with one hand flag removed:**

| Removed | Cycles | Effect |
|---|---:|---|
| `--greedy-barriers none` | 1,525 | +637 |
| wavefront priority with its stagger, groups-in-flight and load priority | 1,059 | +171 |
| `--auto-joint-packet-portfolio` (= rung 3a) | 1,103 | +215 |
| `--pressure-inflation-threshold .95` | 974 | +86 |
| `--merge-hash-stages` | 956 | +68 |
| `--greedy-groups-in-flight 32`, `--greedy-stagger-cycles 9`, `--greedy-load-priority final-last`, `--physical-scratch-retime` (each) | 888 | 0 |
| `--greedy-split-shift` | 887 | −1 |

Added alone to rung 2b (switch plus the four required flags, refused at default shape): `--merge-hash-stages`, `--pressure-inflation-threshold .95`, `--greedy-split-shift` and `--physical-scratch-retime` each still exceed the scratch budget; the wavefront family alone (with `--greedy-barriers none`) gives 1,022.

**883 saved plan versus 888:** the plan's scheduler options and rewrites, added one at a time to the 888 recipe: `--greedy-justify 10` 887, chain-first 887, native-first 888, R17 final 888, R16 889, reserve shifts **985**. The plan's emission fields cannot be added: the automatic path refuses caller-supplied plans, transforms, packet records and site prefixes (`require_ordinary` in `solver/ordinary_packet_layout.py`). It does apply its own fixed transform list (the build log shows coalesce-loads, pure-cse, affine-packet-address, vector-constants, hash-tail-fold, header-read and pointer-increments).

Removing one field from the 883 plan (reverting it to the compiler default) gives:

| Removed from the plan | Cycles | | Removed from the plan | Cycles |
|---|---:|---|---|---:|
| `packet_strided_selects` | 917 | | transform `pointer-increments` | 886 |
| `greedy_alu_priority` native-first | 939 | | transform `coalesce-loads` | 886 |
| `merge_hash_stages` | 951 | | transform `vector-constants` | 885 |
| `pressure_inflation_threshold` | 921 | | transform `header-read` | 885 |
| `greedy_justify` 10 | 917 | | transforms `pure-cse`, `hash-tail-fold`, `late-pure-cse` (each) | 884 |
| `greedy_split_shift` | 901 | | `packet_address_full_bias_sites`, `cached_pair_high`, reserve shifts, stagger 9 (each) | 884 |
| saved address encoding (`aabb…`) | 888 | | access mix → ordinary, `affine_packet_limit`, `two_bit_path_prefix`, R16, R17, chain-first, final-last, groups 32 (each) | 883 |
| `raw_root_groups` | 888 | | wavefront shape → default | allocation fails |

`affine-packet-address`, `two-bit-path`, the deep pointers, `packet_address_reuse_prefix` and `packet_records` cannot be removed alone: other fields of the plan require them. Their contribution is not attributed.

**883 to 880:** CP-SAT retiming of the physical tape takes 883 to 882 (FLOW calendar and affine startup) and 882 to 881 (contraction and encoding); the eight tape passes keep 881; pooled reallocation takes 881 to 880. Whether pooled reallocation alone would shorten the retimed 881 tape is not attributed: its memory-edge input exists only for the final source tape.

### Weak pieces, ranked by cycles at stake

| # | Piece | What the human supplies | What the compiler does instead | Cycles at stake | Kind |
|---|---|---|---|---:|---|
| 1 | Greedy schedule shape | `--greedy-barriers none`, wavefront priority, inflation 0.95 | round barriers and FIFO order, which serialise rounds | 637 (barriers) and 171 (wavefront) on the 888 recipe; with the default shape the better emissions do not fit in scratch at all | mechanism exists, not the default and not chosen automatically |
| 2 | Prerequisites of the automatic modes | mirrored index, path bits, bits-flow cache, graded contract | refuses to start | the whole gap from 1,992 to 888 depends on them | missing mechanism: the automatic modes cannot pick their own prerequisites |
| 3 | Packet layout choice | `--auto-joint-packet-portfolio` | ordinary emission, no packets | 215 (1,103 to 888) | search exists, not run by default; at the default shape it chooses the ordinary layout because its trials do not fit |
| 4 | Scratch repair on the CP-SAT path | (nothing; the shaped greedy avoids the repair) | per-section CP-SAT repair, UNKNOWN at budget 60 | a failed build (rung 2c) | search runs and does not finish in budget |
| 5 | Hash-stage merge (R8, proved) | `--merge-hash-stages` | 11 vector ops per hash | 68 on the 888 recipe, 34 on defaults | mechanism exists, not the default |
| 6 | Scheduler options per emission | justify, native-first, reserve shifts, chosen for the 883 plan | defaults | interacting: native-first is worth 56 on the plan and 0 on the 888; reserve is worth 1 on the plan and costs 97 on the 888 | no search: options are fixed by hand per emission |
| 7 | Plan-specific emission choices | packet strided selects, address encoding, root groups, transform list, deep pointers, two-bit paths | the automatic path's own fixed choices | 5 cycles net (888 to 883); removing single plan fields costs up to 34 (strided selects) | missing mechanism: the automatic path cannot take or search these choices |
| 8 | Physical tape passes | separate research tools run in order | not part of the compiler | 3 (883 to 880) | missing mechanism (integration) |
| 9 | Whole-program CP-SAT | — | returns its greedy start (888 on the recipe); on the defaults the run reached about 34 GB (reported by the project owner; not in the logs) and was stopped by the user | 0 measured | search runs and does not improve within the budgets tried; on the default emission it also overran its deterministic budget and the machine's memory |

The ablation drivers (a remove-one script over the plan's fields using `scripts.research.greedy_neighbourhood.build_one`, and shell queues over `generate_ssa_kernel.py`) and every log are in the local run directory, not in the repository.

Not attributed: the coupled plan fields listed above, the split of 883 to 880 between the passes, and anything the CP-SAT path would decide differently with larger budgets.

## Not in the table: other contracts and third-party kernels

These numbers are under a different contract or are not ours. Do not compare them with the rows above without naming the contract.

- **Public kernels:** Sakauma's 880 passes the strict upstream harness but overwrites the header and tree, so it is not frame-preserving ([REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md)). Public 861 and 864 also overwrite them; reconstructed under our frame they take 912 and 903. Of the community-leaderboard entries of 861 to 863, one 861 has a public instruction tape that was replayed here ([public-reference-calendars](research/public-reference-calendars.md)); that does not validate the other entries.
- **Public kernel body under our stronger frame (not our own emission):** 888 cycles (166.4x) with the strong frozen7 frame (header and tree preserved and final values correct, after backup and restore), 7-word layout only, intermediate stores used. It assumes the fixed frozen7 header and **four early-read index words that are zero at entry**. The public schedule is combined with compiled hash bands and packet code; 132 strong-frame replays and the strict harness pass. Documented, not rerun; it needs the public sources fetched into the ignored `artifacts/public-kernels/` (`scripts/public_kernel_archive`) ([frozen-packet-strong-frame.md](research/frozen-packet-strong-frame.md)). Combining the larger 80-band body with this frame reached a scratch-placement failure in first-fit allocation ([closeout](research/compiler-frontier-closeout.md)).
- **860:** a published 860 score, reported by the project maintainer; its kernel is unpublished, and the community leaderboard is not evidence for it.
- **Graded memory contract (tree writes allowed):** for example [relative-stored](research/ssa-gather-fields/relative-stored.md) 885. Row 1 is faster under the stricter contract.
- **Per-yield execution contract** (pauses ordered before stores, for the `enable_pause=True` harness): the best shipped record is 902. An unshipped 901 variant of it (trailing pause co-issued into the last bundle, both pauses kept) also passes per-yield on both simulators ([PROGRESS.md](PROGRESS.md#pause-bundles-measured-scratch-only-variants-not-shipped)). Neither was rerun.
- **Relaxed scratch** (`--scratch-budget-override`, `--no-scratch-constraint`): analysis only; never results.

## How the number came down

Moved here from CLAUDE.md, with the steps after 891 added. Paths are relative to the repository root.

| Configuration | Cycles | Source |
|---|---|---|
| Default emission, default greedy (`--rounds 16 --use-greedy`) | 1,994 (74.1x) | docs/GREEDY_SHAPE_ABLATION.md section 1 |
| + shape options (`--greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95`) | 1,315 | same |
| + `--greedy-justify 10` | 1,281 (115.3x) | same, section 13 |
| Emission flags (`--merge-hash-stages --index-form mirrored --cached-select bits`), shaped greedy | 1,155 | docs/EMISSION_ABLATION.md |
| Emission plan `flow90.json`, `--greedy-load-priority final-last`, stagger 9, 32 groups in flight | 1,041 | docs/GREEDY_SHAPE_ABLATION.md sections 0.1 and 11 |
| Path bits, R16 to R18, justify 10 | 1,014 (145.7x) | docs/CRITICAL_PATH.md, "Justification on the best kernels" |
| Stage 1 refinement (`emission_structure refine --full-output`), then packet band | 995, then 971 | docs/EMISSION_STRUCTURE_MODEL.md |
| Values-only Stage 1 plans: final index stores dropped, packets, CSE, packet address and consumer | 961 down to 935 (158.0x) | docs/PROGRESS.md |
| Banks, carried pointers, two-bit paths, physical address carry (#129, #131) | 934 down to 902 (163.8x) | docs/PROGRESS.md |
| Graded-contract plans (#271: 894; #291: 891; later plans down to 883, #406) | 894, 891, then 883 (167.3x) | `tests/test_891_incumbent_pin.py` |
| CP-SAT retiming of the 883 physical tape | 881 (167.7x) | docs/research/881-constant-issue/native-cold-route.md |
| Physical tape passes and pooled reallocation | **880 (167.9x)** | docs/research/packed-pooled-880/README.md |

## Reproduce the 880 kernel

From a clean worktree of main, with the release extension built there (`sh scripts/build_scheduler_rs.sh --release`). Each step prints or writes a kernel whose compact instruction SHA-256 is given after it. That is `sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True))`, the digest the docs quote. Every digest below matched in both runs.

Measured times on an Apple-silicon Mac under moderate load: release build about 2.5 minutes in a fresh worktree, step 1 under 10 seconds, step 2 about 4 minutes, steps 3 to 11 about 6 minutes in total.

```sh
R=$(mktemp -d)
P=docs/research/881-constant-issue/target-880.json
D=docs/research/packed-pooled-880
slot() { s=$1; p=$2; shift 2; uv run python scripts/build_slot.py run --slot "$s" --who you --purpose "$p" --minutes 10 -- "$@"; }

# 1. Native compiler, Stage 1 plan: 883 (instr 4e516339…, kernel file d282b6b6…)
slot any-build "native 883" uv run python -m scripts.research.greedy_neighbourhood \
  --plan docs/studies/stage1-graded-883-plan.json --control-only --only plan/justify10 --out "$R/native"
N="$R/native/control.plan.justify10.kernel.json"
# 2. CP-SAT retiming: 881 (a7c4d095…)
slot S "cold retiming" uv run python -m scripts.research.cold_native_retiming "$N" \
  --out "$R/881.json" --report "$R/stages.json"
# 3-10. Physical tape passes, each 881 cycles
slot S "early uniform" uv run python -m scripts.research.priced_port_materialization "$R/881.json" "$P" --early-uniform --out "$R/c1.json"     # c8715c1b…
uv run python -m scripts.research.startup_port_exchange "$R/c1.json" "$P" --out "$R/c2.json"                                                # d024ade6…
slot S "ports" uv run python -m scripts.research.priced_port_materialization "$R/c2.json" "$P" --out "$R/c3.json"                            # 312d46a7…
slot S "header vector" uv run python -m scripts.research.header_vector_materialization "$R/c3.json" --prefer flow 9 10 --prefer alu 15 16 --out "$R/c4.json"  # ab138af9…
slot S "VSELECT recovery" uv run python -m scripts.research.inverse_affine_flow "$R/c4.json" --out "$R/c5.json"                              # 343392ed…
slot S "header scalar" uv run python -m scripts.research.header_vector_materialization "$R/c5.json" --engine alu --prefer alu 2 877 --out "$R/c6.json"         # 91a10e39…
slot S "lane packing" uv run python -m scripts.research.early_header_lane_packing "$R/c6.json" --output "$R/c7.json" --clocks "$R/c7-clocks.json"  # dbb19d41…
slot S "literal ports" uv run python -m scripts.research.constant_splat_calendar "$R/c7.json" --mode literal-ports --out "$R/c8.json" --report "$R/c8-report.json"  # 490003c5…
gzip -dc "$D/source.json.gz" | cmp - "$R/c8.json"
# 11. Pooled reallocation: 880 (98fd3b71…)
slot any-build "pooled 880" uv run --locked python -m scripts.research.pooled_physical_record "$R/c8.json" "$D/memory.json.gz" "$R/c9" --audit-memory
gzip -dc "$D/kernel.json.gz" | cmp - "$R/c9/kernel.json"
# Checks
sh scripts/check_upstream.sh --strict --kernel "$R/c9/kernel.json"
uv run python -m scripts.memory_contract_report --kernel "$R/c9/kernel.json" --contract frame-preserving --layouts all --enforce
uv run python generate_ssa_kernel.py --validate-only "$R/c9/kernel.json"
uv run python -m scripts.research.retiming_price_certificate "$R/c9/kernel.json" "$D/target-879.json"
```

Steps 3 to 10 are documented separately in [mixed-port-881](research/mixed-port-881/README.md), [startup-exchange](research/mixed-port-881/startup-exchange.md), [header-vector-materialization](research/header-vector-materialization.md), [inverse-affine](research/mixed-port-881/inverse-affine.md), [early-header-lane-packing](research/early-header-lane-packing/README.md) and [literal-ports-881](research/literal-ports-881.md). Those pages name their inputs by placeholders (`$early_uniform`, `$STARTUP_TAPE`, `$RECOVERED_SELECT_TAPE`, `$header_vector_source`, `mixed-scalar.json`); the chain above is the order that connects them, and each step's output digest matches the input digest the next page states.

Kernel dataflow replay (`verification.kernel_dataflow`) needs an SSA program, and only the 883 kernel has one. From step 2 on, each tool checks its output against its input tape symbolically on both header layouts instead. Numeric validation and the strict harness run on the final tape.

## Reproduce the other rows

```sh
# Row 2: ordinary compiler, automatic choice (greedy: about 8 minutes; the CP-SAT variant about 4.5 minutes)
common=(--index-form mirrored --select-bit-source path --merge-hash-stages
  --cached-select bits-flow --execution-contract graded --memory-contract frame-preserving
  --greedy-priority wavefront --greedy-barriers none --greedy-groups-in-flight 32
  --greedy-stagger-cycles 9 --greedy-load-priority final-last
  --pressure-inflation-threshold .95 --greedy-split-shift
  --auto-joint-packet-portfolio --physical-scratch-retime)
uv run python generate_ssa_kernel.py "${common[@]}" --use-greedy --validate --save-kernel auto.kernel.json
# CP-SAT final solve: add the trial options from docs/research/ordinary-record-chain/README.md, "Reproduction"

# Row 4 (990) and row 5 (971): a few seconds each
uv run python -m scripts.emission_structure refine --full-output --seed-plan docs/emission_plans/no_packet_990.json \
  --budget 0 --out np990.plan.json --save-kernel np990.kernel.json
uv run python -m scripts.emission_structure refine --full-output --seed-plan docs/emission_plans/packet26.json \
  --budget 0 --out p26.plan.json --save-kernel p26.kernel.json

# Row 6 (1,014): a few seconds
uv run python generate_ssa_kernel.py --rounds 16 --use-greedy --full-output \
  --emission-plan docs/emission_plans/path_flow90.json --select-bit-source path \
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95 \
  --greedy-load-priority final-last --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 \
  --merge-hash-stages --index-form mirrored --greedy-flow-priority chain-first --greedy-alu-priority native-first \
  --reassociate-gather-xor --index-early-terms final --select-xor-pushdown first-pass --greedy-justify 10 \
  --execution-contract per-yield-wrapped --validate --save-kernel flags1014.kernel.json
```

Then run `sh scripts/check_upstream.sh --strict --kernel K` and `uv run python -m scripts.memory_contract_report --kernel K --layouts all` on each kernel. `refine` itself refuses to write a plan unless the rebuilt kernel is PROVED by dataflow replay and PASSES validation (`scripts/justify_on_best_sweep.py`, `build`).

## What the reproduction found

- **The headline was stale.** Before this page, CLAUDE.md, README.md and PROGRESS.md gave 891 as the best on main. Main already pinned plans down to 883 in `tests/test_891_incumbent_pin.py` (#406), and documented runnable recipes for 881 ([native-cold-route.md](research/881-constant-issue/native-cold-route.md)) and 880 ([packed-pooled-880](research/packed-pooled-880/README.md)). The closeout's opening sentence ("895") was older still.
- **The 880 chain had no single recipe.** Its steps were documented separately, with inputs named by placeholders. Assembled in order (above), every step reproduced its documented digest exactly, and the final tape is byte-identical to the checked-in one.
- **One archived input remains:** the pooled reallocation step reads `docs/research/packed-pooled-880/memory.json.gz` (memory edges indexed by the source tape's physical operations; `--audit-memory` checks it against the tape). No documented command regenerates that file.
- **Deterministic time differs, output does not.** `cold_native_retiming` consumed 79.55 deterministic units on this machine, against 81.99 in native-cold-route.md: the final contraction took 70.41 units, against 72.85. The emitted 881 tape is identical. Deterministic time is therefore not exactly portable between machines or OR-Tools builds, even when the result is.
- **The record-chain 888 now has a reproduction.** [ordinary-record-chain](research/ordinary-record-chain/README.md) said its full-size 889 to 888 figures were "not receipted". The documented command reproduced them on `f07406999`: greedy 888 with digest `8418d02a…` (the documented digest), choice `3/5/7/child-first`, and CP-SAT 888 with bound 885 at 2.00012 deterministic units (documented: 888 / 885, 2.00012). The greedy build takes about 8 minutes of wall time, mostly portfolio trials.
- **The jumps row reproduces from main at the time of the run** (separate run, 2026-12-08; build commit likely `f07406999`): see row 3 for the SSA-digest relaxation and the patched `study.py` copy it needed; the strict harness was given the tape with the 883 kernel's metadata keys added.
- **The deterministic budget was not enforced on the default whole-program model, and the model used about 34 GB.** With `--cpsat-deterministic-time 60` on the default 16-round emission, the first run reached about 34 GB resident (reported by the project owner when they killed it by hand; not in the logs) and was stopped after about 33 minutes. A retry ran until the one-hour wall-clock backstop and reported 421.8 deterministic units, although OR-Tools printed `max_deterministic_time: 60` in its parameters. The per-section repairs and the smaller models stopped at their budgets. Not investigated further; 16-round whole-program CP-SAT runs need the user's say-so on this machine.
- **Recipes that need more than main:** row 5a (968) is documented at a pinned checkout and has not been tried on current main; the public-body 888 under our frame needs third-party sources fetched into an ignored directory.

Full logs, kernels and scheduler JSONs from these runs are outside the repository (local run directory `ape-best-run-2026-12-09`).
