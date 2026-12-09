# Performance by approach

This page lists the expected performance of each major approach on the benchmark: forest height 10, batch 256, 16 rounds. Every cycle count here is benchmark simulator cycles (`machine.cycle`), the number `./scripts/check_upstream.sh --strict` prints. Speedups are over the 147,734-cycle scalar baseline (`scripts/measure_baseline.py`).

Each approach keeps its own best row, even when another approach beats it overall, so that each one can be improved later. A second row appears only when it is better on another axis that matters: a stricter contract, or reproducibility from main. Recipes dominated within their approach are not listed.

**Best overall: 880 cycles (167.9x)**, our own kernel, frame-preserving on both header layouts, reproduced end to end from main on 2026-12-08 ([row 1](#the-table), [recipe](#reproduce-the-880-kernel)).

## Terms

- **Execution contract** (`docs/EXECUTION_CONTRACT.md`): `graded` has no pause bundles and is exactly what the upstream harness runs (`enable_pause=False`). `per-yield-wrapped` (the generator default) adds a leading and a trailing pause bundle; both are counted as cycles, so it scores 2 more than the same schedule under `graded`. Both pass the upstream tests.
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
| 2 | Ordinary compiler, automatic choice (`--auto-joint-packet-portfolio`, no hand plan) | 888 | 166.4x | graded / frame-preserving, values-only | yes (63) | shaped greedy; whole-program CP-SAT (2 det. units) returns the same 888, bound 885 | PROVED; PASSED; strict; frame holds on both layouts | yes | reproduced (instr `8418d02a…`, matches the doc) |
| 3 | With jumps (indirect dispatch at one late cut) | 890 | 166.0x | not stated; memory checked against the ordinary tape, reference values and the protected prefix and tail | yes | ordinary 883 tape plus a regional CP-SAT solve over the dispatch splice | local and frozen machines on 4 seeds; strict harness not stated | no: input tapes come from scripts at pinned commits `4f8b795c` and `1a91d6d1` (in main's history, not in the current tree) | documented, [native-dispatch-boundary-schedule](research/native-dispatch-boundary-schedule/README.md) |
| 4 | No intermediate stores (only output stores) | 990 | 149.2x | per-yield-wrapped / frame-preserving, full output | none (64 output stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds | yes | reproduced (`no_packet_990.json`) |
| 5 | Full output (values and indices stored and checked) | 971 | 152.1x | per-yield-wrapped / frame-preserving, full output | yes (12 packet setup stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds | yes | reproduced (`packet26.json`) |
| 5a | Full output, a different plan (`values_tree_xor.json` in full-output mode) with `coalesce-loads`; the same plan without it runs 971 | 968 | 152.6x | per-yield-wrapped / frame-preserving, full output | yes (79 store slots; row 5 has 76) | shaped greedy | per the doc: local validation, machine replay on both layouts, temporal SSA equivalence, strict | documented at a pinned checkout; not tried on current main | documented, [TEMPORARY_MEMORY_TRANSFORMS.md](TEMPORARY_MEMORY_TRANSFORMS.md#shared-load-coalescing-on-the-same-plan) |
| 6 | Generator flags and a pre-Stage 1 emission plan (no Stage 1 plan, no packets) | 1,014 | 145.7x | per-yield-wrapped / frame-preserving, full output | none (64 output stores) | shaped greedy, justify 10 | PROVED; PASSED; strict; frame holds; pinned by `tests/test_justify_on_best_pin.py` | yes | reproduced |

Whole-program CP-SAT is not a separate row because it has never beaten its greedy start at 16 rounds. Row 2's CP-SAT run is the current example: it accepts the complete 888 hint, proves a bound of 885 for that emission and returns 888 at 2 deterministic units. CP-SAT does contribute to row 1, as windowed retiming and fixed-calendar encoding solves on the physical tape.

Row 4 is full output. The values-only kernels without intermediate stores on record are older and slower: 1,152 cycles (`--merge-hash-stages --index-form mirrored --cached-select bits --values-only`) and 1,149 (the same with `mobius`), in [EMISSION_ABLATION.md](EMISSION_ABLATION.md). Not rerun. A values-only version of the 990 plan has not been measured.

## What limits each row, and what might improve it

Only what the docs or these runs support; "not known" otherwise. Every bound below is for one fixed emission or physical graph, never a bound on the problem.

1. **880:** the [879-cycle price certificate](research/packed-pooled-880/target-879.json) (re-checked in this run: 52,534 priced units against 52,512 capacity) proves 880 optimal for this fixed graph, including synchronous VALU-to-ALU shifts. Going lower needs different instructions, scratch layout or memory dependencies ([packed-pooled-880](research/packed-pooled-880/README.md)). The [dual16 sparse 880](research/dual16-existing-carriers/README.md) tape issues 13 fewer arithmetic lanes at the same 880 cycles.
   - 1a, **881:** the [880 certificate](research/881-constant-issue/target-880.json) proves 881 optimal for that graph; the tape passes of row 1 change the graph.
   - 1b, **883:** the expanded compiler graph has a proved lower bound of 882 ([target860-resource](research/target860-resource/README.md)). The physical passes that reach 881 and 880 run on the emitted tape, outside the compiler ([881 README](research/881-constant-issue/README.md)); moving them into the compiler is open.
2. **888:** for this emission the generator prints a capacity floor of 883 and a static head/tail bound of 885, and CP-SAT proves 885 in 2 units. The gap to row 1b's 883 lies in the choices the hand plan makes; which ones is not known.
3. **890:** at the fixed cut, the dispatch keeps a 7-tick penalty against ordinary code. Its causes are the late dispatch key and fixed scratch-address reuse; changing either one alone need not recover it (doc). With both implementations available, the regional optimum keeps the ordinary code (883).
4. **990:** adding packet bands (intermediate stores) took the same plan family to 971 (row 5). A values-only variant is not measured.
5. **971:** `coalesce-loads` has not been measured on this plan (`packet26.json`); on `values_tree_xor.json` it took 971 to 968 (row 5a). Dropping the final index stores (values-only) with the same 26 packet groups gives 962; 961 also needed CP-SAT to reselect the coverage, to 23 groups ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#eliminating-dead-final-index-stores)). Not known for full output beyond that.
6. **1,014:** the generator prints a load-bound emission floor of 995 for this run. Later approaches lowered it by changing the emission (Stage 1 plans, packets).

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
  --validate --save-kernel flags1014.kernel.json
```

Then run `sh scripts/check_upstream.sh --strict --kernel K` and `uv run python -m scripts.memory_contract_report --kernel K --layouts all` on each kernel. `refine` itself refuses to write a plan unless the rebuilt kernel is PROVED by dataflow replay and PASSES validation (`scripts/justify_on_best_sweep.py`, `build`).

## What the reproduction found

- **The headline was stale.** Before this page, CLAUDE.md, README.md and PROGRESS.md gave 891 as the best on main. Main already pinned plans down to 883 in `tests/test_891_incumbent_pin.py` (#406), and documented runnable recipes for 881 ([native-cold-route.md](research/881-constant-issue/native-cold-route.md)) and 880 ([packed-pooled-880](research/packed-pooled-880/README.md)). The closeout's opening sentence ("895") was older still.
- **The 880 chain had no single recipe.** Its steps were documented separately, with inputs named by placeholders. Assembled in order (above), every step reproduced its documented digest exactly, and the final tape is byte-identical to the checked-in one.
- **One archived input remains:** the pooled reallocation step reads `docs/research/packed-pooled-880/memory.json.gz` (memory edges indexed by the source tape's physical operations; `--audit-memory` checks it against the tape). No documented command regenerates that file.
- **Deterministic time differs, output does not.** `cold_native_retiming` consumed 79.55 deterministic units on this machine, against 81.99 in native-cold-route.md: the final contraction took 70.41 units, against 72.85. The emitted 881 tape is identical. Deterministic time is therefore not exactly portable between machines or OR-Tools builds, even when the result is.
- **The record-chain 888 now has a reproduction.** [ordinary-record-chain](research/ordinary-record-chain/README.md) said its full-size 889 to 888 figures were "not receipted". The documented command reproduced them on `f07406999`: greedy 888 with digest `8418d02a…` (the documented digest), choice `3/5/7/child-first`, and CP-SAT 888 with bound 885 at 2.00012 deterministic units (documented: 888 / 885, 2.00012). The greedy build takes about 8 minutes of wall time, mostly portfolio trials.
- **Recipes that need more than main:** row 3 (dispatch) builds its inputs with scripts from pinned older commits; row 5a (968) is documented at a pinned checkout and has not been tried on current main; the public-body 888 under our frame needs third-party sources fetched into an ignored directory.

Full logs, kernels and scheduler JSONs from these runs are outside the repository (local run directory `ape-best-run-2026-12-09`).
