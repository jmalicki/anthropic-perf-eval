# Benchmark progress

Status as of 2026-11-30. Every number on this page is **benchmark simulator cycles**: `machine.cycle` on the local `problem.Machine` and on the frozen upstream Machine. The benchmark is 16 rounds, batch 256, height 10. Schedule lengths are diagnostics and do not appear here. [PR #132](https://github.com/jmalicki/anthropic-perf-eval/pull/132) makes this the only number the tools report.

## Where things stand

| | Cycles | Where | Plan | Study |
|---|---:|---|---|---|
| Original scalar baseline | 147,734 | main | `scripts/measure_baseline.py` | [BASELINE_TO_BEST_GAP.md](BASELINE_TO_BEST_GAP.md) |
| Best on main | **935** | main `4aef10e6` | [stage1-packet-935-plan.json](studies/stage1-packet-935-plan.json) | [composed-packet-plans.md](studies/composed-packet-plans.md) |
| Best in an open PR | **902** | [#131](https://github.com/jmalicki/anthropic-perf-eval/pull/131) head `8abd0443` | [stage1-portable-address-902-plan.json](studies/stage1-portable-address-902-plan.json) | [stage1-portable-address-carry.md](studies/stage1-portable-address-carry.md) |
| Public reference (Sakauma) | 880 | not ours | [pinned source](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d) | [REFERENCE_880_KERNEL.md](REFERENCE_880_KERNEL.md) |

The 902 kernel:

- runs on both header layouts (the local 8-word header and the frozen upstream 7-word header);
- passes `./scripts/check_upstream.sh --strict`;
- leaves memory outside the index array unchanged on both layouts;
- was proved by machine-to-SSA replay and by temporal SSA equivalence against the matched 906 control, on both layouts. [Source](studies/stage1-portable-address-carry.md#reproduction)

The 935 and 902 kernels are **values-only**. They store the final values, not the final indices. The upstream tests compare only values. The best kernel that also stores indices is 971 on main ([EMISSION_STRUCTURE_MODEL.md](EMISSION_STRUCTURE_MODEL.md#choosing-a-two-level-packet-band), plan `docs/emission_plans/packet26.json`).

All of these come from **Stage 1** plan search (`scripts/emission_structure.py refine`), with every proposal scheduled by the shaped greedy. No whole-program CP-SAT schedule produced any of them. See [ARCHITECTURE.md](ARCHITECTURE.md).

## What is on main and what is in open PRs

The open PRs form one stack. Each row lists the PR's head commit.

| PR | Branch | Head | Base | Adds |
|---|---|---|---|---|
| main | `main` | `4aef10e6` | | Stage 1 to 935 ([composed-packet-plans.md](studies/composed-packet-plans.md)) |
| [#129](https://github.com/jmalicki/anthropic-perf-eval/pull/129) | `study/joint-bank-pointer-sol` | `5dad022c` | main | Packet grandchild banks and portable carried deep pointers: 934 ([stage1-bank-pointer.md](studies/stage1-bank-pointer.md), [deep-pointer-chains.md](studies/deep-pointer-chains.md)) |
| [#130](https://github.com/jmalicki/anthropic-perf-eval/pull/130) | `fix/dead-vector-alias-allocation` | `47cc9fda` | main | Allocator fix: dead vector aliases no longer take scratch |
| [#131](https://github.com/jmalicki/anthropic-perf-eval/pull/131) | `study/iter2-measured-improvements` | `8abd0443` | #129 | Includes #130. Reference projection (919, 918), two-bit paths (913), physical address carry (906, 902) |
| [#132](https://github.com/jmalicki/anthropic-perf-eval/pull/132) | `fix/benchmark-cycle-headline` | `0e3c0ec0` | #131 | Reports the simulator count as the only cycle number. Emitted kernels unchanged |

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

Run from a checkout of `study/iter2-measured-improvements` (#131).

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

- **Arithmetic.** The 902 kernel issues 6,690.75 arithmetic equivalents (one VALU slot, or eight ALU slots, is one equivalent). An 880-cycle kernel has two pause bundles and 878 issue cycles. That gives 6,585 equivalents of capacity. The shortfall is 105.75.
- **Flow.** The 902 kernel uses 814 flow slots, which leaves 66 spare at 880 cycles.
- **Shallow overlap is not enough on its own.** Converting all 64 shallow sites to the overlapping-window consumer would still leave a 41.75-equivalent shortfall. It would also leave 2 flow slots of slack and an optimistic floor of 886 cycles including pauses. [Overlap replay and audit](studies/shallow-overlap-consumer.md)

### Local experiment, 2026-11-30 (no PR, no checked-in artifact)

An overlap experiment ran locally today. Its results are not in any PR, so they are stated here without a link.

- **Round 15, group 1.** Splicing the overlap consumer into the 902 schedule is proved infeasible as a local change. Flow slots block it, and ALU slots block it independently.
- **Round 15, group 3.** The splice fits. The kernel still runs at **902 cycles**. ALU slots go from 10,646 to 10,638 and flow slots from 814 to 815. **There is no cycle gain.**

A ranked plan for the next trials, written against the verified 902 and 880 captures, is summarised below.

## Next planned trials (design, not measured)

This summarises the "Astra" plan: local commits `15b3f09`, `48ad8fae` and `2a38b49` (final), file `docs/studies/902-frontier/README.md`. It is not pushed, and its audit scripts read captures that are not in the repository, so it is not linked. All numbers below are the plan's per-site estimates, made before setup or scheduling effects. **No combined schedule and no 880 result has been demonstrated.** The plan has the macro model choose among these regions jointly ([ARCHITECTURE.md](ARCHITECTURE.md#2-the-intended-design-two-cp-sat-models)).

1. **First three-bit packet address and its carry (A, B).** Select one of four shared offsets from the first two bits, then add the last bit in one FMA.
   - At 30 sites this saves 1 equivalent for 1 flow slot each (A ≤ 30).
   - At the two FMA-form sites it saves 2 for 3 flow slots each (B ≤ 2).
   - The gross envelope is −34 equivalents and +36 flow slots.
2. **Shared child and grandchild bank (C).** Reuse one restored bank and one predicate address for the round-6 child and the round-7 grandchild.
   - Each site saves 1 equivalent and 1 flow slot. It adds 1 load and 16 stores (C ≤ 32).
   - The capture shows no free load slot in group 30's critical interval. A fixed splice therefore fails, and neighbouring loads must be able to move.
   - An earlier disjoint-pool child bank regressed to 1,010 ([full-packet-bank-comparison.md](studies/full-packet-bank-comparison.md#two-way-child-bank-experiment)).
3. **Shallow overlap (S).** Each site saves 1 equivalent for 1 flow slot (S ≤ 64). Only one site (round 15, group 3) has a whole-kernel feasibility witness. It is the no-gain local result above.

Savings total S + C + A + 2B. Against the 105.75-equivalent shortfall:

| Case | Gross equivalents saved | Added flow | Arithmetic capacity left at 880 |
|---|---:|---:|---:|
| 32 shallow, 32 shared banks, all addresses | 98 | 36 | −7.75 |
| 48 shallow, 24 shared banks, all addresses | 106 | 60 | +0.25 |
| 64 shallow, 32 shared banks, all addresses | 130 | 68 | +24.25 |

- Even with every bank and address site, at least 40 shallow sites are needed at perfect packing.
- The last row also needs two flow slots reclaimed, for example by re-encoding two constant `add_imm`s as loads.
- The 902 greedy schedule leaves 59.25 arithmetic equivalents unused. Even the full-coverage case must recover 35 of those.
