# Benchmark progress

**Current numbers are in [PERFORMANCE.md](PERFORMANCE.md): 880 overall (the 883 plan below, CP-SAT retiming to 881, then physical tape passes), reproduced from main on 2026-12-08. This page is the history up to 891.**

The native plan incumbent when this page was last revised was **891 simulator cycles** ([plan](studies/stage1-graded-891-plan.json), pinned by `tests/test_891_incumbent_pin.py`; predecessor 894, [plan](studies/stage1-graded-address-894-plan.json); the 895 plan below is an earlier incumbent). The [frontier closeout](research/compiler-frontier-closeout.md) records the stronger-frame 888 reconstruction, indirect dispatch, and the evidence and remaining obligations for 860. The sections on the 902 plan below preserve its historical measurements and design proposals.

The 902 milestone was recorded on 2026-11-30. Kernel scores on this page use **benchmark simulator cycles** (`machine.cycle`). The benchmark is 16 rounds, batch 256, height 10. Schedule lengths are diagnostics and do not appear here. [PR #132](https://github.com/jmalicki/anthropic-perf-eval/pull/132) ("Report the simulator count as the headline cycle number", merged) made this the only number the tools report.

All comparisons on this page use the **frozen benchmark**: the unmodified upstream harness and simulator, with the 7-word header (`./scripts/check_upstream.sh --strict`). That is where the public 880 is measured. Our portable kernels (902 and the others) are also verified separately on the local 8-word layout. The 880 kernel faults there with an IndexError, so it has no local number ([REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md#frame-and-portability)).

## Where things stand

| | Cycles | Where | Plan | Study |
|---|---:|---|---|---|
| Original scalar baseline | 147,734 | main | `scripts/measure_baseline.py` | [BASELINE_TO_BEST_GAP.md](BASELINE_TO_BEST_GAP.md) |
| Previous best on main | 935 | main (merged at `4aef10e6`) | [stage1-packet-935-plan.json](studies/stage1-packet-935-plan.json) | [composed-packet-plans.md](studies/composed-packet-plans.md) |
| Earlier native milestone | 902 | main, from [#131](https://github.com/jmalicki/anthropic-perf-eval/pull/131) (merged) | [stage1-portable-address-902-plan.json](studies/stage1-portable-address-902-plan.json) | [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md) |
| Earlier native incumbent | 895 | main | [895 plan](studies/stage1-graded-address-895-plan.json) | [R7 bank-site replay](studies/stage1-r7-bank-sites.md) |
| Native incumbent when this page was last revised | **891** | main, from [#291](https://github.com/jmalicki/anthropic-perf-eval/pull/291) | [891 plan](studies/stage1-graded-891-plan.json) | pin `tests/test_891_incumbent_pin.py` |
| Public reference (Sakauma) | 880 | not ours | [pinned source](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d) | [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md) |

The 902 kernel:

- runs on both header layouts (the local 8-word header and the frozen upstream 7-word header);
- passes `./scripts/check_upstream.sh --strict`;
- leaves memory outside the index array unchanged on both layouts;
- was proved by machine-to-SSA replay and by temporal SSA equivalence against the matched 906 control, on both layouts. [Source](studies/stage1-portable-address-carry.md#reproduction)

The production builder on main reproduces 902 from the 902 plan. The 897-cycle kernel in [research/897-witness](research/897-witness/README.md) is a recorded experimental replay of a pilot overlay (`aabb` plus 28 `b`) that main does not regenerate.

**Benchmark context.** A verified score of 860 simulator (benchmark) cycles on the same benchmark contract has been published, per the project maintainer (no link recorded here); the kernel implementation itself is not public, and this repository has inspected neither the kernel nor the verification. 880 is the public, inspectable reference kernel and an intermediate milestone. Nothing is inferred about the unpublished kernel's implementation, portability or pause behaviour, and 860 is not used as a solver cutoff: Stage 1's cutoff is each instance's own validated incumbent, and its bounds hold only for that instance's emission and contract (never bounds on the problem).

The 863 quoted in [BOUND_GAP_ANALYSIS.md](BOUND_GAP_ANALYSIS.md) is a different kind of number. 863 was the top community-leaderboard score (paradigm.xyz) when docs/BOUND_GAP_ANALYSIS.md was written (November 2026, per its header); a later fetch ([part4_hls_and_compilers.md](research/recent_or_parts/part4_hls_and_compilers.md)) lists 861, 861, 863, 863. One 861 entry now has a public instruction tape, independently checked alongside the public 864 and 880 kernels. See the [public calendar comparison](research/public-reference-calendars.md) for the pinned source and grader scope. By contrast, the 860 score's publication is attested by the project maintainer (above). The 880 is Sakauma's public kernel, captured and checked here ([REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md)).

The 935 and 902 kernels are **values-only**. They store the final values, not the final indices. The upstream tests compare only values. The best kernel that also stores indices is 971 ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#choosing-a-two-level-packet-band), plan `docs/emission_plans/packet26.json`).

All of these come from **Stage 1** plan search (`scripts/emission_structure.py refine`), with every proposal scheduled by the shaped greedy. No whole-program CP-SAT schedule produced any of them. See [ARCHITECTURE.md](ARCHITECTURE.md).

### Stage 2 model-size milestone

The 32-site address experiment built a CP-SAT scheduling model with **2,870 variables**, about **1/38 of the 109,240** in the historical whole-kernel run. Pinning work outside the slice made a smaller scheduling job possible. The slice excludes the original 902 placement (one setup op before its start, one carry reader after its horizon), so these counts measure model size, not a feasible re-schedule of the kernel. In the same slice, restricting the address choices reduced the variables remaining after presolve from 2,128 to 1,018. Both slice runs started with 2,870 variables. [Architecture and solver records](ARCHITECTURE.md#measured-reduction-in-stage-2-model-size)

## How the 902 work reached main

All five PRs below are merged into main (2026-11-30). They were not one linear stack: #129 and #130 each based on main; #131 based on #129 and merged in #130; #132 and this docs PR (#133) based on #131 and were retargeted to main after it landed.

```text
main ─┬─ #129 study/joint-bank-pointer-sol ──┬─ #131 study/iter2-measured-improvements ─┬─ #132 fix/benchmark-cycle-headline
      └─ #130 fix/dead-vector-alias-allocation ┘   (base #129, merges #130)              └─ #133 docs/resume-guide
```

This page names PRs by number and title only.

| PR | Title | Base when opened | Adds |
|---|---|---|---|
| main before these | | | Stage 1 to 935 ([composed-packet-plans.md](studies/composed-packet-plans.md)), at `4aef10e6`. |
| [#129](https://github.com/jmalicki/anthropic-perf-eval/pull/129) (merged) | Study packet banks and carried deep pointers in Stage 1 | main | Packet grandchild banks and portable carried deep pointers: 934 ([stage1-bank-pointer.md](studies/stage1-bank-pointer.md), [deep-pointer-chains.md](studies/deep-pointer-chains.md)) |
| [#130](https://github.com/jmalicki/anthropic-perf-eval/pull/130) (merged) | Exclude dead vector aliases from scratch allocation | main | Allocator fix: dead vector aliases no longer take scratch |
| [#131](https://github.com/jmalicki/anthropic-perf-eval/pull/131) (merged) | Find a portable 902-cycle kernel in Stage 1 | #129, merges #130 | Reference projection (919, 918), two-bit paths (913), physical address carry (906, 902) |
| [#132](https://github.com/jmalicki/anthropic-perf-eval/pull/132) (merged) | Report the simulator count as the headline cycle number | #131 | The simulator count becomes the only cycle number. Emitted kernels unchanged. |
| [#133](https://github.com/jmalicki/anthropic-perf-eval/pull/133) (merged) | Docs: resume guide with progress, architecture, 880 reference and cleanup proposal | #131 | This page and the other entry points |

## How the number came down

Each step is a checked-in plan or study, measured on the simulator. Steps before 961 store values and indices. Steps from 961 on are values-only.

| Cycles | Change | Where | Source |
|---:|---|---|---|
| 1,014 | Path-bit plan, critical-path rewrites R16 to R18, `--greedy-justify 10` | main | [CRITICAL_PATH.md](CRITICAL_PATH.md) |
| 995 | Stage 1 refinement with measured issue demand, placement and rewrite choice | main | [EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#cp-sat-refinement-with-measured-issue-demand-november-29-2026) |
| 971 | Two-level packet band, 26 groups | main | [same, packet band](EMISSION_STRUCTURE_MODEL.md#choosing-a-two-level-packet-band) |
| 961 | Final index stores dropped (values-only) | main | [same, dead index stores](EMISSION_STRUCTURE_MODEL.md#eliminating-dead-final-index-stores) |
| 953 | Shallow packets and root XOR chosen jointly | main | [same, shallow packets](EMISSION_STRUCTURE_MODEL.md#choosing-shallow-packets-and-the-root-xor) |
| 950 | Selective pure CSE | main | [950-to-880-attribution.md](studies/950-to-880-attribution.md) |
| 935 | Affine packet address and packet-XOR consumer | main | [composed-packet-plans.md](studies/composed-packet-plans.md) |
| 934 | Portable flow-selected deep pointer from round 9 | #129 | [deep-pointer-chains.md](studies/deep-pointer-chains.md) |
| 919 | Full packet coverage, 32 grandchild banks, pointers from round 8 (needs the #130 allocator fix) | #131 | [reference-oracle-projection.md](studies/reference-oracle-projection.md) |
| 918 | Same with 32 affine address sites | #131 | same |
| 913 | Plus 30 two-bit path sites | #131 | [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md) |
| 906 | Plus 64 physical packet-address carries | #131 | same |
| **902** | Same carries with the wider flow bias | #131 | same |

Earlier history, written as "schedule / simulator" from before the one-number rule, is in [round-progress.md](round-progress.md#16-rounds).

## Reproduce 902

Run from a checkout of main. Set `STUDY_DIR` to an output directory first (for example `STUDY_DIR=$(mktemp -d)`).

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine --budget 0 \
  --seed-plan docs/studies/stage1-portable-address-902-plan.json \
  --out "$STUDY_DIR/902.plan.json" --save-kernel "$STUDY_DIR/902.kernel.json"
sh scripts/check_upstream.sh --strict --kernel "$STUDY_DIR/902.kernel.json"
```

`refine --budget 0` replays the saved plan without proposing new ones. The study page has the commands for the proofs on both layouts and for the search that found the plan: [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md#reproduction).

## What stands between 902 and 880

The capacity accounting is from [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md#remaining-work-toward-880).

- **Arithmetic.** The 902 kernel issues 6,690.75 arithmetic equivalents. One VALU slot, or eight ALU slots, is one equivalent, so a cycle holds 7.5 (6 VALU + 12 ALU / 8). The capacity at 880 cycles depends on pause bundles:
  - **If an 880-cycle kernel keeps our two standalone pause bundles,** it has 878 issue cycles and 878 × 7.5 = 6,585 equivalents of capacity. The shortfall against 6,690.75 is **105.75**. This is the figure in the study.
  - **If both standalone pause bundles go away,** as in the public 880 (which has none), capacity is 880 × 7.5 = 6,600 and the shortfall is **90.75**. The [pause comparison](#pause-bundles-measured-scratch-only-variants-not-shipped) below shows why our shipped kernel keeps them.
- **Flow.** The 902 kernel uses 814 flow slots, including its two pause bundles. With the pauses kept that leaves 66 spare at 880 cycles. Without them it leaves 68.
- **Shallow overlap is not enough on its own.** These figures assume our two standalone pause bundles. Converting all 64 shallow sites to the overlapping-window consumer would still leave a 41.75-equivalent shortfall (26.75 without the pauses). It would leave 2 flow slots of slack and an optimistic floor of 886 cycles including the two pauses. [Overlap replay and audit](studies/shallow-overlap-consumer.md)

### Local experiment, 2026-11-30 (no PR, no checked-in artifact)

An overlap experiment ran locally today. Its results are not in any PR, so they are stated here without a link.

- **Round 15, group 1.** Splicing the overlap consumer into the 902 schedule is proved infeasible as a local change. Flow slots block it, and ALU slots block it independently.
- **Round 15, group 3.** The splice fits. The kernel still runs at **902 cycles**. ALU slots go from 10,646 to 10,638 and flow slots from 814 to 815. **There is no cycle gain.**

## Pause bundles: measured scratch-only variants, not shipped

**902 stays the shipped result (#131, on main).** The rows below were measured on 2026-11-30 on the 902 kernel by editing only its pause bundles. The emitter was not changed. They are not results, and the variants are not checked in.

"Strict" is `./scripts/check_upstream.sh --strict` (the frozen harness). "Per-yield" is the local interface in `perf_takehome.py`, which checks memory after each `reference_kernel2` yield.

| Kernel | Pause ops | Cycles | Strict | Per-yield |
|---|---|---:|---|---|
| Public 880 (Sakauma `cb2e0554`, captured with `scripts/capture_public_kernel.py`) | 0 | 880 | passes | fails: frozen simulator at yield 1; local simulator IndexError (8-word header) |
| 902 as shipped | 2, both standalone (bundles 0 and 901) | 902 | passes | passes |
| 902, both pauses removed | 0 | 900 | passes | fails at yield 1 |
| 902, trailing pause co-issued into the last bundle, leading pause standalone | 2 | 901 | passes | passes on both simulators |

- The leading pause cannot be co-issued in this schedule. Bundle 1's flow slot is taken, and no bundle before the first store (bundle 45) has a free flow slot.
- **Why pauses cost cycles.** The frozen harness sets `enable_pause = False` and calls `run()` once (`upstream/tests/submission_tests.py:41-43`). A disabled pause is still a flow slot, so its bundle counts as a cycle (`problem.py:219-221`, `321-322`).
- **Why the shipped kernel keeps them.** The local interface calls `run()` once per `reference_kernel2` yield (`perf_takehome.py:61-62`). It therefore needs a pause before the first values store and one at the end.

## Historical proposals from the 902 study

The next trials are planned in the Astra plan (local commit `2a38b49`, not yet pushed). It names three candidate changes on the 902 kernel:

1. Re-form the first three-bit packet address and its later carry with shared offsets.
2. Share one restored bank and one predicate address between the round-6 child and the round-7 grandchild. An earlier disjoint-pool child bank regressed ([full-packet-bank-comparison.md](studies/full-packet-bank-comparison.md#two-way-child-bank-experiment)).
3. Add shallow overlap only at sites shown feasible.

The plan has the macro model choose among them jointly ([ARCHITECTURE.md](ARCHITECTURE.md#2-the-intended-design-two-cp-sat-models)). No combined schedule has been built. This page quotes none of the plan's estimates, because no checked-in document states them.

> **TODO (coordinator):** link the Astra plan (local commit `2a38b49`, `docs/studies/902-frontier/README.md`, not yet pushed) once it is on a branch this page's base can reach.
