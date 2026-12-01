# Temporary main memory as a compiler optimization

Let a rule on finished SSA propose a value in scratch or an equivalent sequence of reads and writes to main memory. Give the memory alternative a physical backing range, prove what every reader sees, then schedule both alternatives. The first performance experiment should target lane assembly. Storing to a computed address lets a branch bit choose a vector lane's value, and a contiguous reload assembles the result. A separate experiment can use exactly the same storage mechanism to shorten a scratch live range.

The public-kernel analysis identifies 464 fixed-address and 976 bit-addressed stores with symbolic may-flow paths to 314 vector loads in the 880-cycle kernel. It also identifies a tree layout used by hundreds of later packet reads. The 899-cycle capture shows both techniques. The traces analyzed here are the 880 and 899 kernels. The separately [verified public 861 trace](research/public-reference-calendars.md) shows vector-store address muxing as another memory-routing mechanism. Their measured short-lived working sets were 108 and 50 words. This motivates looking for data movement that replaces other operations, even when scratch fits. [Kernel measurements](PUBLIC_KERNEL_RESCHEDULE.md#how-the-880-and-899-kernels-use-main-memory-mid-kernel) · [Leaderboard observations](research/recent_or_parts/part4_hls_and_compilers.md)

## Representation and pass placement

1. Analyze finished SSA in program order, before scheduling. Start from `SsaGraph`, `ValueFacts`, `MemoryLayout` and the existing `MemLocation`. Describe each memory access by its pointer origin, possible starting offsets, access width, and read or write effect. An exact address, a bounded interval and a finite choice of addresses cover the initial cases. Distinguish **may touch** from **definitely writes the same word**. Two equal may-touch sets do not imply equal pointers on a particular input.
2. A temporary request belongs to a candidate rewrite. It specifies a width, the required initialized lanes, first write, last use, and any conditional-address sink. Placement maps it to a slice of a real array. Base pointers come from the target layout. The first allocator tries bounded, fixed slices in deterministic address order. A proposal and its setup, reader replacements and cleanup commit atomically or the original graph is retained.
3. For each word identify the definitions that can reach a load. A definite overwrite kills the preceding version. A conditional overwrite produces a choice between the new and preceding values. A possible alias invalidates a simple forwarding match. Initial memory and final observable memory are endpoints of this analysis. Begin with straight-line programs and fixed or finite footprints. A conservative bounding interval is sufficient for ordering but cannot establish that every enclosed word was written.
4. Lower the chosen alternative to ordinary SSA loads, stores and address arithmetic through the transform framework. Resolve every footprint to its **physical** backing before `ComputeDependenciesPass`. A temporary in `Indices` aliases other `Indices` accesses, including final output stores. Reuse `Surgery` and rebuild definitions, vector groups and dependencies. Use a scoped consumer rewrite when splitting a live range so the store still consumes the original value. Keep every store as a DCE root until a specific dead-store proof justifies removal. Recompute memory facts after each accepted edit. Audit other enabled transforms that fold loads or assume a read-only region, and initially place memory materialization last.
5. Keep the existing scheduler contract. RAW has one cycle of latency, WAR zero and WAW one. Reads in a bundle see the start-of-cycle state. The last temporary reader may share a cycle with a later overwrite. A reader of the new value must wait until the following cycle. Check that greedy scheduling, justification, barrier elision, segmented scheduling and CP-SAT preserve those edges. First limit candidates to supported straight-line sections where a cross-section obligation cannot be verified.

These choices fit the existing transform and dependency passes. They also permit memory-to-scratch promotion and scratch-to-memory materialization to share the same reaching-definition and bounds facts. [Transform framework](TRANSFORM_PIPELINE_AS_BUILT.md) · [Compiler memory dependencies](../scheduler_rs/src/kernel_builder/memory_deps.rs) · [Existing layout analysis](../scheduler_rs/src/kernel_builder/transform/values.rs)

## Where temporary words come from

Start with a slice of the input/output index or value array. In the full-output contract a common legal window opens when the old input has had its last possible read, and closes when an unconditional final store writes the required output. Check every word in that window and every overlapping access, including vector tails. A path-dependent store cannot establish full restoration. If final memory is observed and no later store restores a word, require an explicit save/restore with its cost or reject the placement. In values-only mode, permit an index word to stay overwritten only under the declared output contract and after its old value is dead. The frame outside the authorized words must still be preserved.

For two candidates sharing backing, prove the old value dies before the next write in program order and derive physical memory edges after assignment. Include overlap with existing packet tables. A bank can be reused after its last reader, but doing so may serialize two otherwise independent groups. Evaluate a second bank or skip the second placement if serialization dominates. Give each lane a distinct sink for the first bank-select implementation. Later sharing needs an explicit unobserved-write and ordering proof.

Upstream uses a seven-word header and ends at the last output value. The local image uses an eight-word header and retains extra capacity. In particular, address 7 is the tree root upstream. Use the loaded array pointers and prove all additions, widths and tails in bounds under the selected layout, including discarded vector lanes. A `vload` at offset 93 of a three-word-stride packet table reads through offset 100 even if the setup wrote only offsets 0–95. Prove initialization for consumed lanes and preserve the semantics of every other lane that has a use. Exclude header, tree and appended workspace from initial placement. Tree overwrites can be added later with explicit contracts for all remaining original readers. [Upstream layout](../upstream/tests/frozen_problem.py) · [Local layout](../problem.py)

## Rewrite rules and selection

| Rule family | Structural match and replacement | Required evidence |
|---|---|---|
| Store-to-load forwarding | Replace an in-bounds reload with the matching SSA value from a reaching store of the same width. Generalize later to lanes or adjacent reads. | Same runtime address and lane order, one reaching value on every path, no intervening clobber. Price the longer scratch lifetime. |
| Temporary lane assembly | Match a vector select with available lane operands. Initialize a bank with false values. For lane i, store its true value at bank+i or sink+i according to its condition. Reload the bank as a vector. | Boolean/address relation, distinct bank lanes, sinks outside the bank, all possible addresses initialized where read and in bounds. Cost a single initial vstore if a false vector already exists. |
| Spill and reload | Split a value with early and late users. Store after definition and reload for selected late users. | Reload reads that definition and all replacements preserve vector-group and lane uses. Count address scratch and live source words through the store. |
| Shared read layout | Recognize multiple reads from a common bounded source that can use one materialized layout. Populate a temporary once and replace the matched readers with contiguous or indexed loads. | Prove source-to-destination word mapping, unchanged source versions and each consumer's lane/address mapping. Account for all setup stores, reads, tail padding and remaining original readers. |
| Coalescing and dead stores | Combine adjacent accesses or drop an overwritten store after identifying its physical reaching readers. | Preserve overlapping scalar/vector reads, trap behavior, final observation and unaffected lanes. An unobserved final word can still have intermediate readers. |

Retain the scratch alternative at every site. Do not immediately forward a reload introduced to deliberately shorten a live range. Generate candidates from the same input, or run cleanup before materialization and evaluate the entire replacement as a unit. Score a candidate with changes to load, store, flow, VALU and ALU demand, setup amortization, dependency-chain length and scratch pressure. For example, one bank-select with vector initialization costs one vstore, eight conditional scalar stores, one vload and address computation. That can lose against one vselect even when the store engine has headroom. Favor sites where it also removes lane assembly or where flow slots lie on a binding path.

Use deterministic enumeration, an unchanged baseline, and a bounded shortlist. Schedule and simulate the shortlist with the same options and output contract. Compare actual cycles, peak scratch words, code size, per-engine counts, temporary footprint and additional memory edges. A lower operation count or capacity floor alone cannot establish a win. Include compile/proof time and rejected-site reasons. Shared setup should be charged once to the selected group of users. [Catalogue entries N1 and N2](TRANSFORM_RULE_CATALOGUE.md#rules-we-do-not-have-yet)

## Correctness gates

- **Rewrite semantics.** Add functional memory to canonical-versus-transformed SSA equivalence. Evaluate each load against prior writes in SSA order, use guarded updates for conditional addresses, and check bounds, declared outputs and frame in both layouts. Keep the existing single-write fast path. Discharge local identities separately with symbolic lane values and arbitrary initial memory. Bounds, placement and the connection between a matched SSA region and that identity still require checks on each application.
- **Scheduling and lowering.** Independently replay machine operands and physical addresses bundle by bundle. Buffer writes until bundle commit. Compare the actual kernel to transformed SSA. In particular an address chosen by the runtime bit must update exactly one destination. Test symbolic final stores even when no later load exposes the mistake. Confirm emitted memory dependencies cover every potentially conflicting pair by an edge or sufficient precedence path.
- **Adversarial fixtures.** Alter the branch polarity, move a reload into its producer's bundle, collide a sink with a live lane, inject an original reader inside a borrow, overwrite a single lane before a reload, omit final output restoration, forge a footprint, and cross the backing extent with the high lane of a vector load. Require a counterexample or explicit rejection. Include neighboring disjoint windows and reuse in the same cycle at a WAR boundary as positive controls.
- **End to end.** Run the Rust transform tests, the repository proof suite, SSA equivalence, `--validate` and the frozen upstream check. Exercise minimum supported shapes, short runs and 16 rounds / 256 inputs with both output contracts, plus a small greedy and CP-SAT fixture with nonempty memory edges. Where the upstream harness observes only values, separately compare full-output indices when required. Run off/on against the same post-merge baseline and keep opt-in status until there is a reproducible, verified win. An equivalence query that times out leaves the candidate unproved.

## Worktree and integration plan

The independent work started at `25eeb57` on main. Replay started at `dd54a08` on #108. Both #108 and #110 subsequently landed on main at or before `8ee923c`, so the replay and packet adapter can now target main. PR numbers below identify the prerequisite changes across merges. Each implementation agent owns one worktree with its own build outputs. The integration owner reconciles shared CLI/config changes and records the selected base SHA and benchmark command.

| Branch or proposed worktree | Base | Owner and handoff |
|---|---|---|
| `design/temporary-memory-transforms` | main | Design and integration owner. This document and the acceptance matrix. |
| `transform/memory-forward` | main | SSA agent. First independently usable rewrite, conservative scalar/vector store forwarding and regression tests. |
| `transform/temporary-memory-leases` | main | Compiler analysis agent. Query legal fixed index/value windows on finished SSA, with full-output preservation. Hand off the physical range and its valid use interval. |
| `proof/temporary-memory-banks` | main | Proof agent. Parameterized bank select and reload identities, frame checks and counterexamples. |
| `proof/temporary-memory-replay` | #108 deep packets | Replay agent. Extend #108's fixed-store memory replay to bounded conditional stores. Reuse its buffered bundle writes and packet regression tests. |
| Proposed `proof/temporary-memory-equivalence` | Replay branch if sharing its ordered-memory implementation, otherwise main for the independent SSA interpreter | Verifier agent. Add target-specific layouts, frame and temporal memory to SSA equivalence. Preserve independent execution of SSA and machine instructions and keep the old fast path. |
| Proposed `transform/memory-bank-select` | Lease branch, with proof and replay/equivalence prerequisites integrated before validation | Rule agent. Materialize one structurally matched site, introduce footprint support for finite offsets, and prove a complete transformed kernel. Extend to values-only borrowing on #107 or its merged commit. |
| Proposed `transform/packet-layout` | Branch containing #108 and #110 plus the placement API | Layout agent. Port one existing packet layout to the general shared-materialization rule. Use the existing emitter as a differential oracle. Match costs and full-output restoration before expanding layout search. |
| Proposed `planner/memory-alternatives` | Integrated rules plus the planner stack (#111, #112 and #113, or their merged equivalents) | Experiment owner. Enumerate scratch/memory alternatives, benchmark individually and jointly, and retain measured winners. Add spill/reload and coalescing as separate experiments. |

Branch from main for changes with no feature prerequisite. For stacked work, branch from the prerequisite head, target that branch for review, and retarget to main after the prerequisite lands. If a prerequisite is squash-merged, replay only the child commits onto updated main and compare the old and new patch ranges. Where two prerequisites are needed, wait for one to land or use a clearly identified local integration base. Keep unrelated planner and packet patches out of foundation reviews.

Initial implementation results on these branches:

- The placement query accepts a physical index/value slice, SSA lifetime and one covering output overwrite. It rejects any unknown overlapping access before restoration. Three focused tests passed, including legal windows in a two-round SSA program. This first implementation can back a vector bank with one output store. A longer table needs per-word coverage or several separately checked slices. [Placement review](https://github.com/jmalicki/anthropic-perf-eval/pull/118)
- The symbolic suite has five proved identities and six expected counterexamples. The complete repository proof suite passed. [Proof review](https://github.com/jmalicki/anthropic-perf-eval/pull/115)
- The opt-in rule uses the most recent matching store, requires a proved fixed footprint and matching width, and declines intervening writes. Its dispatch fixtures cover scalar and vector reloads. [Forwarding review](https://github.com/jmalicki/anthropic-perf-eval/pull/116)
- Physical replay supports a scalar store with two fixed, in-bounds address alternatives. The focused replay and packet suites passed 38 tests. A 16-round greedy build and a 7-round packet build passed replay and simulation. On the same saved 16-round kernel, replay took 3.74 seconds versus 0.60 seconds on its base. The new run checked both supported layouts under their benchmark input assumptions. [Replay review](https://github.com/jmalicki/anthropic-perf-eval/pull/117)

The first milestone is a verified fixed-range borrow and reload that passes both output contracts. The next is a conditional-store select that survives scheduling, with control fixtures that distinguish correct and incorrect store order. The performance milestone is a side-by-side result against the same best post-merge plan. A measured loss is a valid outcome and should keep the scratch alternative selected.

## Integrated bank-select experiment (November 29, 2026)

A local integration of main `8ee923c`, the 953 search stack #113 at `8d5c832`, bank-select `879d4e4`, and temporal replay/equivalence `d684cbe` was built in a separate worktree. The integration tree can be reconstructed from those commits by checking out `8d5c832`, merging `879d4e4` and then `d684cbe` with `git merge --no-ff --no-edit`. The resulting tree is `11cfc4245f8397264e6cc88e2a7861093a97215e`. Rebuild with `sh scripts/build_scheduler_rs.sh --release`. `memory-bank-select-force-one` forces at most one eligible site; the normal `memory-bank-select` policy remains conservative and does not choose this expensive alternative. These measurements are single deterministic builds, not a search over placements.

| Configuration, same options off/on | Schedule cycles off → on | Simulator cycles off → on | Peak live words off → on |
|---|---:|---:|---:|
| 2 rounds, 16 inputs, height 3, greedy, full output | 44 → 53 | 45 → 54 | 181 → 193 |
| Same, values only | 42 → 51 | 43 → 52 | 171 → 178 |
| Same, full output, CP-SAT, one worker, 20 s limit | 36 → 45 | 38 → 47 | 205 → 205 |
| 16 rounds, 256 inputs, height 10, 953 values-only plan, shaped greedy | 951 → 952 | **953 → 954** | 1330 → 1306 |
| 16 rounds, 256 inputs, height 10, full output, greedy bits/mirrored, depth 4 | 2663 → 2684 | see note below | 1499 → 1506 |

Both small CP-SAT solves reported OPTIMAL. The full-output bits/mirrored case was a separate genuine hit (op 10947, indices bank +0, sink +8); its frozen on-kernel ran in 2671 simulator cycles and passed upstream correctness, although six speed thresholds failed. The full-size default emitter did not find a legal site, illustrating that a zero-hit run is not an ablation of the rewrite.

For the 953-plan pair, issued ALU/VALU/load/store/flow slots were respectively `11275/5656/1816/47/732` off and `11282/5657/1827/56/737` on, including flow pauses. The on SSA has one forced rewrite (40 additional pre-lowering SSA operations); schedule output contains 19524 versus 19557 lowered operations. The transformed kernel is one simulator cycle slower, so this experiment does not support selecting it. The lower measured peak live count is a scheduler/allocation outcome, not a claim that the replacement reduces intrinsic scratch demand.

Canonical-versus-transformed temporal SSA equivalence proved the 2-round pair under each output contract on both the frozen seven-word and local eight-word layouts. It also proved the 953-plan pair in values-only mode and the 16-round bits/mirrored pair in full-output mode on both layouts, including the appropriate memory frame. The 953 proof normalized 393059/393060 terms and used no Z3 queries; its stated preconditions still apply. Independent bundle replay and numerical `--validate` passed both small pairs, both CP-SAT kernels, and both 953-plan kernels. Replay for the transformed 16-round full-output bits case also passed on both layouts. Replay assumes benchmark headers and zero initial indices; it is not an unrestricted proof for arbitrary machine memory. The transformed 953 kernel passed the frozen upstream correctness test and all strict speed thresholds; the upstream harness observes values, so the full-output index comparison comes from local `--validate` and the full-output equivalence check.

Run both builds below to reproduce the small full-output pair. Use `--values-only` in place of `--full-output` for the values-only contract. For the small CP-SAT case, replace `--use-greedy` with `--cpsat-time-limit 20 --cpsat-workers 1`.

```sh
uv run python generate_ssa_kernel.py --forest-height 3 --rounds 2 --batch-size 16 \
  --use-greedy --full-output --output-json off.ssa.json --save-kernel off.kernel.json
uv run python generate_ssa_kernel.py --forest-height 3 --rounds 2 --batch-size 16 \
  --use-greedy --full-output --transform memory-bank-select-force-one \
  --output-json on.ssa.json --save-kernel on.kernel.json
uv run python -m verification.ssa_equivalence off.ssa.json on.ssa.json --temporal-memory
uv run python -m verification.kernel_dataflow --kernel on.kernel.json --scheduler on.ssa.json
```

Add `--values-only` to equivalence for the values-only pair. The 953 pair used the same command with height 10, rounds 16, batch 256 and `--values-only --emission-plan docs/emission_plans/values_tree_xor.json`, plus `--greedy-barriers none --greedy-priority wavefront --greedy-split-shift --pressure-inflation-threshold 0.95 --greedy-load-priority final-last --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 --merge-hash-stages --index-form mirrored --greedy-justify 10 --greedy-flow-priority chain-first --greedy-alu-priority native-first --reassociate-gather-xor --index-early-terms final --select-xor-pushdown none --select-bit-source path --packet-groups 32 --raw-root-groups 31 --shallow-packet-groups 2 32`. Run once with and once without the forced transform, then use `--temporal-memory --values-only` for equivalence and `sh scripts/check_upstream.sh --strict --kernel on.kernel.json` for the frozen check. The full-output bits case uses `--use-greedy --full-output --tree-reduce-max-depth 4 --cached-select bits --index-form mirrored`, with the same size and optional forced transform.

## Shared-load coalescing on the same plan

An independent opt-in `coalesce-loads` experiment at [commit 136dc1e](https://github.com/jmalicki/anthropic-perf-eval/commit/136dc1e4e1fcbf7114a224bbb3320dabe117a4ed) in [PR #116](https://github.com/jmalicki/anthropic-perf-eval/pull/116) replaces eligible consecutive scalar reads with a vector read from the existing source. It requires an in-bounds window and rejects intervening uncertain or overlapping stores and barriers; it needs no temporary backing. The test used the coalescing patch on its merged base `e511177` and the 953 plan from #113. Four windows were selected in each on build, removing 27 SSA loads and 51 SSA ALU operations after DCE.

| Output contract | Simulator cycles off → on | Schedule cycles off → on | Peak live words off → on |
|---|---:|---:|---:|
| Values only | **953 → 951** | 951 → 949 | 1330 → 1306 |
| Full output | **971 → 968** | 969 → 966 | 1429 → 1478 |

The values-only issued ALU/VALU/load/store/flow counts were `11275/5656/1816/47/732` off and `11264/5651/1791/47/730` on, counting pause flow slots. The full-output counts were `11507/5761/1817/79/733` off and `11472/5759/1792/79/731` on. All four builds passed local numerical validation and symbolic machine replay on both layouts. Temporal canonical-versus-transformed equivalence at verifier `d684cbe` also proved both pairs on both layouts, including the applicable memory frame; the proofs were structural and needed no Z3 queries. All passed frozen upstream correctness and all eight strict speed thresholds; local full-output validation also compared indices. Four focused Rust tests and 71 Python packet/CLI tests passed. A small 4-round CP-SAT pair was optimal at 74 simulator cycles in both modes, with one retained memory edge each and 212 → 199 machine operations. These are single matched builds; the full-output scratch increase warrants checking other workloads and allocator settings before generalizing the win.

For the coalescing ablation, use the packet-window checkout pinned below, including its rebuilt extension and the [953 plan](https://github.com/jmalicki/anthropic-perf-eval/blob/b1edab9e1bc71493b03f3ecf6937bd37415eee09/docs/emission_plans/values_tree_xor.json). Run the commands in a POSIX shell.

```sh
common='--use-greedy --forest-height 10 --batch-size 256 --rounds 16
  --emission-plan docs/emission_plans/values_tree_xor.json
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift
  --pressure-inflation-threshold 0.95 --greedy-load-priority final-last
  --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 --merge-hash-stages
  --index-form mirrored --greedy-justify 10 --greedy-flow-priority chain-first
  --greedy-alu-priority native-first --reassociate-gather-xor --select-bit-source path'
uv run python generate_ssa_kernel.py $common --values-only --output-json values-off.ssa.json --save-kernel values-off.kernel.json
uv run python generate_ssa_kernel.py $common --values-only --transform coalesce-loads --output-json values-on.ssa.json --save-kernel values-on.kernel.json
uv run python generate_ssa_kernel.py $common --full-output --index-early-terms final --output-json full-off.ssa.json --save-kernel full-off.kernel.json
uv run python generate_ssa_kernel.py $common --full-output --index-early-terms final --transform coalesce-loads --output-json full-on.ssa.json --save-kernel full-on.kernel.json
sh scripts/check_upstream.sh --strict --kernel values-on.kernel.json
sh scripts/check_upstream.sh --strict --kernel full-on.kernel.json
```

The plan file supplies the 32 deep packet groups, shallow groups `[2, 32]`, and 31 raw-root groups. A next targeted layout experiment can investigate sharing a multi-level depth-5–7 layout and fusing extraction, with setup and dependencies charged to the same schedule.

## Three-level packets and fused extraction: matched ablation

The [ablation source](https://github.com/jmalicki/anthropic-perf-eval/tree/b1edab9e1bc71493b03f3ecf6937bd37415eee09) combined main `cb36d18`, coalescing at `136dc1e`, the packed three-level packet implementation `32e51bc`, and fused-load-window `5467737`. The extension was rebuilt from that integration. These are single deterministic shaped-greedy builds of the same 953 plan, not a global search. The packet arm uses all 32 packet groups, three levels, packed layout, and the plan's shallow `[2, 32]` and raw-root 31. The fused arm applies `fused-load-window`; the right half additionally applies `coalesce-loads` after it. The capacity floor is for each emitted program and ignores precedence and scratch, not a lower bound on the problem.

| Coalescing | Arm | Simulator / schedule cycles | Capacity / head-tail floor | Peak live words | Issued ALU / VALU / load / store / flow |
|---|---|---:|---:|---:|---|
| off | none | 953 / 951 | 943 / 945 | 1330 | 11275 / 5656 / 1816 / 47 / 730 |
| off | packet | 966 / 964 | 954 / 956 | 1506 | 11418 / 5722 / 1576 / 63 / 826 |
| off | fused | 952 / 950 | 943 / 945 | 1466 | 11259 / 5658 / 1816 / 47 / 730 |
| off | both | 966 / 964 | 954 / 956 | 1506 | 11418 / 5722 / 1576 / 63 / 826 |
| on | none | 951 / 949 | 942 / 944 | 1306 | 11264 / 5651 / 1791 / 47 / 728 |
| on | packet | 963 / 961 | 953 / 955 | 1498 | 11391 / 5719 / 1551 / 63 / 824 |
| on | fused | 951 / 949 | 942 / 944 | 1338 | 11264 / 5651 / 1791 / 47 / 728 |
| on | both | 963 / 961 | 953 / 955 | 1498 | 11391 / 5719 / 1551 / 63 / 824 |

Flow counts exclude the two pause bundles; simulator counts include them. All eight passed local values validation, symbolic bundle replay on both layouts, and the strict frozen harness. The full packet variant saves 240 load slots but adds setup and selection work; the capacity floor rises 11 cycles. Fused extraction alone improves the uncoalesced schedule by one cycle, but ties the coalesced baseline and uses more peak scratch in these runs. The 12-build local sensitivity check held the same plan and coalescing, varying raw-root 29, 30, 32; shallow prefixes `[1,32]`, `[3,32]`, `[2,29]`, `[2,30]`, `[2,31]`, plus combinations `(raw, shallow)=(30,[1,32]),(32,[3,32])` and fused runs at `(29,[2,32]),(31,[3,32])`. No build beat 951 cycles; `[2,29]` and `[2,30]` took 1018 and 1017 respectively, and the others took 951 or 952. This bounded check does not establish an optimum.

Fetch `origin study/packet-window-ablation`, check out `b1edab9e1bc71493b03f3ecf6937bd37415eee09`, and rebuild its extension. The plan supplies the packet and shallow group counts. Add `--packet-levels 3 --packet-layout packed` for packet, `--transform fused-load-window` for fused, and `--transform coalesce-loads` for coalescing, preserving that transform order. Use POSIX shell word splitting:

```sh
sh scripts/build_scheduler_rs.sh --release
common='--use-greedy --forest-height 10 --batch-size 256 --rounds 16
  --emission-plan docs/emission_plans/values_tree_xor.json
  --greedy-barriers none --greedy-priority wavefront --greedy-split-shift
  --pressure-inflation-threshold 0.95 --greedy-load-priority final-last
  --greedy-groups-in-flight 32 --greedy-stagger-cycles 9 --merge-hash-stages
  --index-form mirrored --greedy-justify 10 --greedy-flow-priority chain-first
  --greedy-alu-priority native-first --reassociate-gather-xor --select-bit-source path'
uv run python generate_ssa_kernel.py $common --values-only --packet-levels 3 --packet-layout packed \
  --transform fused-load-window --transform coalesce-loads --validate \
  --output-json both.ssa.json --save-kernel both.kernel.json
sh scripts/check_upstream.sh --strict --kernel both.kernel.json
```

For the same coalesced plan in full-output mode (`--full-output --index-early-terms final`), fused off and on both took 968 simulator / 966 schedule cycles with capacity / head-tail floors 960 / 962; peak live words increased from 1478 to 1525. Both passed local validation of values and indices, replay on both layouts, and the strict frozen harness (whose correctness assertion observes values). Temporal SSA equivalence using #117's verifier proved the fused values-only pairs with and without coalescing, and the full-output coalesced pair, on both layouts including the appropriate memory frame, with no Z3 queries. A smaller height-8, 9-round, batch-256 two-group three-level packet pair also proved on both layouts; this proof needed three Z3 queries per layout. The full-sized packet-versus-baseline temporal proof has not completed, so the full-sized packet results rely on numeric validation and bundle replay rather than that independent SSA equivalence check. Replay and equivalence use benchmark headers and zero initial indices, not arbitrary machine memory.

The combined arms did exercise both changes: the fused transform reported 96 matched mirrored-gather sites, with the same count in fused-only and packet-plus-fused builds; the coalesced combined arm also reported four coalesced windows. Although the packet and combined arms have identical issued counts here, the fusion is present. Temporal SSA equivalence proved packet versus packet-plus-fused for the full 16-round shape on both layouts, both with and without coalescing, without Z3 queries. The smaller packet-plus-fused pair likewise proved on both layouts.

The full 32-group packet-versus-baseline temporal attempt was stopped after ten minutes without a result, using the verifier defaults of 20 seconds per Z3 query and a 4000-node query budget. This is an unproved comparison, not a counterexample or a successful proof; the verifier had not returned either layout's result. Its resident memory stayed below approximately 520 MB. The eight full-size machine-to-SSA replays did complete successfully on both layouts as noted above.

## Joint stage-one memory study

The [integration at `a1ebe84`](https://github.com/jmalicki/anthropic-perf-eval/tree/a1ebe84a882265ed0ab5ef8024d39e8c5887e802) combined #116–#121 and the stage-one planner. From the 953-cycle `values_tree_xor.json` seed, `--memory-budget 24` made 24 CP-SAT proposals in addition to the forced seed measurement. The solver jointly chose deep and shallow packet prefixes, raw-root coverage, seven transform flags, packet depth and layout, and third-level coverage; the compiler and exact simulator measured each complete proposal. The [full trace](studies/stage1-memory-24-trace.json) records each point, solver status, transform-site counts, and scores. It includes both packed and aligned layouts at two and three levels, and third-level coverages 8, 16, 24, 30, and 32 groups. This is a bounded search, not an optimality claim.

Eight proposals applied fused-load-window at 96 sites; seven applied coalesce-loads at four sites. Force-one bank and scratch routing each fired in three proposals; bank routing fired in one of three proposals. Memory-forward and conservative bank-select were proposed but rewrote zero sites on these candidates. For example, proposal 1 combined three-level aligned packets (24 deep and third-level groups), fused-load-window (96 sites), coalesce-loads (four sites), memory-forward (zero), and bank routing (zero); it scored 1026 simulator cycles. A zero site count is a refused or inapplicable rewrite, not an applied optimization.

The retained winner was the original seed, at **953 simulator / 951 schedule cycles**, 1,330 peak live words, with 32 deep groups, raw-root 31, shallow coverage `[2, 32]`, two-level packed packets and no added memory transforms. Two other proposals tied 953; the search retained the first minimum. The saved winner passed strict frozen upstream correctness and all eight speed checks at 953 cycles. The search did not rediscover the previously measured standalone coalescing improvement; these 24 joint proposals do not exhaust the combinations. Existing temporal proof results above apply to their separately tested pairs; no new temporal proof is claimed for this search.

Fetch `origin study/empirical-memory-integration` and check out the linked `a1ebe84` commit for the initial run. Rebuild the native scheduler in each experiment's checkout.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine \
  --seed-plan docs/emission_plans/values_tree_xor.json --budget 0 --memory-budget 24 \
  --out winner.json --save-kernel winner-kernel.json --trace trace.json
sh scripts/check_upstream.sh --strict --kernel winner-kernel.json
```

The follow-up planner at [integration commit `73a2870`](https://github.com/jmalicki/anthropic-perf-eval/tree/73a2870cdeda906130e9c130d7e5d94543f9eed0) used CP-SAT to calibrate each supported individual transform before joint proposals. A fresh 24-proposal run from the 953 seed selected coalesce-loads at four sites on proposal 3 and retained **951 simulator / 949 schedule cycles**. Another 951-cycle proposal tied it. See the [calibrated trace](studies/stage1-memory-calibrated-24-trace.json). The seven calibration proposals count toward the 24, followed by 17 joint proposals; this addresses the missed single-transform point in the initial run above.

A separate eight-proposal run from the serialized coalesced 951 incumbent found **950 simulator / 948 schedule cycles** on proposal 7 by adding `route-lanes-bank-one`: coalescing rewrote four sites and bank routing rewrote one. The [incumbent trace](studies/stage1-memory-incumbent-8-trace.json) records all eight proposals and the [950 plan](studies/stage1-memory-950-plan.json) records the winner. Exact replay of that serialized plan without search reproduced 950 / 948. It passed local values validation, machine-to-SSA dataflow replay on both benchmark header layouts, frozen upstream correctness, and all eight strict speed tests. Temporal-memory SSA equivalence from the 951 coalesced build to the 950 build proved values and memory outside indices on both the 7-word and 8-word layouts, structurally with zero Z3 queries. These checks use benchmark headers and zero initial indices. This is one measured configuration, not a speed guarantee or a global optimum.

Check out the integrated source at [`73a2870`](https://github.com/jmalicki/anthropic-perf-eval/tree/73a2870cdeda906130e9c130d7e5d94543f9eed0) and rebuild its native extension. The replay uses the [published route winner](https://github.com/jmalicki/anthropic-perf-eval/blob/73a2870cdeda906130e9c130d7e5d94543f9eed0/docs/emission_plans/stage1_memory_950.json). The following commands create the coalesced seed and run both searches and the replay.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python - <<'PYCODE'
import json
from pathlib import Path
plan = json.loads(Path("docs/emission_plans/values_tree_xor.json").read_text())
plan["build_options"]["transform"] = ["coalesce-loads"]
Path("coalesced.json").write_text(json.dumps(plan, indent=2) + "\n")
PYCODE
uv run python -m scripts.emission_structure refine --seed-plan docs/emission_plans/values_tree_xor.json \
  --budget 0 --memory-budget 24 --out cold.json --trace cold-trace.json
uv run python -m scripts.emission_structure refine --seed-plan coalesced.json \
  --budget 0 --memory-budget 8 --out winner.json --trace incumbent-trace.json
uv run python -m scripts.emission_structure refine --seed-plan docs/emission_plans/stage1_memory_950.json \
  --budget 0 --out replay.json --save-kernel replay-kernel.json
sh scripts/check_upstream.sh --strict --kernel replay-kernel.json
```

For the equivalence proof, keep the `common` options from the matched ablation, add `--values-only --index-early-terms final`, and save scheduler JSON for each build. Use `values_tree_xor.json` with `--transform coalesce-loads` for the baseline. Use the recorded route winner as `--emission-plan` with `--transform coalesce-loads --transform route-lanes-bank-one` for the winner. Then run `uv run python -m verification.ssa_equivalence baseline.ssa.json winner.ssa.json --temporal-memory --values-only`.

At [integration commit `6c42749`](https://github.com/jmalicki/anthropic-perf-eval/tree/6c42749ad398597aa1cfce397c9289a1132e4cee), a further 12-proposal search started from the serialized 950 winner, now exposing per-round early-branch-bit prefixes and a reported bank-route site ordinal. The [trace](studies/stage1-memory-mixed-12-trace.json) contains the forced seed and all 12 CP-SAT proposals. One mixed proposal requested one group per round, and the compiler reported 13 eligible early-bit rewrites (16 requested; three had no qualifying site), plus one coalesced window and one bank route; it measured 967 simulator cycles. Another selected bank route ordinal 30 from 32 reported candidates, actually rewrote the reported round-15/group-1 source, and combined 96 fused windows and four coalesced windows with that route for 951 cycles. The incumbent 950 plan remained the winner. Requested coverage is not a claim that every requested position was eligible; the trace records applied sites separately. The exact selected early-bit test and planner tests passed after integrating the R19 verifier normalization, 12 tests total. This small run demonstrates actual selectable instances; it does not prove a globally optimal site or policy.

Check out `6c42749` for this run. Its [published seed](https://github.com/jmalicki/anthropic-perf-eval/blob/6c42749ad398597aa1cfce397c9289a1132e4cee/docs/emission_plans/stage1_memory_950.json) is the route winner.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine --seed-plan docs/emission_plans/stage1_memory_950.json \
  --budget 0 --memory-budget 12 --out mixed-winner.json --save-kernel mixed-kernel.json --trace mixed-trace.json
```

## Sharing versus recomputation

At [integration commit `21e0114`](https://github.com/jmalicki/anthropic-perf-eval/tree/21e01141913963b11279bf207102c326895d1f69), pure-CSE exposes 34 discovered expression classes on the measured plan and CP-SAT can select a signed subset. Starting from the 950 coalesced-and-bank-route incumbent, a 21-proposal run measured the following; CSE class selections were solver proposals, and each row retains the same access and packet settings. ALU and VALU are actual issued slots; peak is live scratch words. See the [complete trace](studies/stage1-cse-diverse-21-trace.json).

| CSE choice | Classes shared / 34 | Simulator cycles | Peak live | ALU / VALU slots |
|---|---:|---:|---:|---:|
| Off | 0 | 950 | 1378 | 11255 / 5651 |
| All | 34 | 950 | 1289 | 11246 / 5647 |
| CP-SAT balanced | 17 | 950 | 1378 | 11262 / 5648 |
| CP-SAT ranked | 33 | 950 | 1289 | 11254 / 5647 |
| CP-SAT sparse | 9 | 950 | 1394 | 11254 / 5650 |

The first equal-scoring incumbent was retained. These measurements show that changing sharing changes allocation and scheduling, and do not establish an optimum or a general scratch saving. The run included 21 proposals plus the seed; eight policy calibrations and joint early-bit and route-site proposals also consumed budget. The transform remains opt-in.

A separate [12-proposal run](studies/stage1-cse-951-12-trace.json) started from the coalesced 951-cycle plan with no bank route. Off / all 34 / CP-SAT-selected 33 classes measured 951 / 951 / **950** simulator cycles, peak 1306 / 1297 / 1361, and ALU slots 11264 / 11255 / 11247. VALU slots were 5651 / 5647 / 5649. The mixed mask selected IDs 0–32 under signature `pure-cse/1:a03e1f20c6360801`. The earlier bank-route proposal tied 950 first and was retained by the search; the mixed CSE proposal was separately serialized and replayed at 950 / 948 schedule cycles. It passed strict frozen correctness and all eight speed tests. Temporal SSA equivalence from the 951 coalesced baseline to that mixed mask proved output values and memory outside indices on both benchmark layouts with no Z3 queries, subject to benchmark headers and zero initial indices.

Check out `21e0114` for the bounded 950 study and mixed-CSE replay. Its [route seed](https://github.com/jmalicki/anthropic-perf-eval/blob/21e01141913963b11279bf207102c326895d1f69/docs/emission_plans/stage1_memory_950.json) and [mixed-CSE winner](https://github.com/jmalicki/anthropic-perf-eval/blob/21e01141913963b11279bf207102c326895d1f69/docs/emission_plans/stage1_cse_950.json) are available in that checkout. Recreate `coalesced.json` there as above for the 12-proposal run.

```sh
sh scripts/build_scheduler_rs.sh --release
uv run python -m scripts.emission_structure refine --seed-plan docs/emission_plans/stage1_memory_950.json \
  --budget 0 --memory-budget 21 --out cse-winner.json --trace cse-trace.json
uv run python -m scripts.emission_structure refine --seed-plan coalesced.json \
  --budget 0 --memory-budget 12 --out cse-from-951.json --trace cse-from-951-trace.json
uv run python -m scripts.emission_structure refine --seed-plan docs/emission_plans/stage1_cse_950.json \
  --budget 0 --out cse-replay.json --save-kernel cse-kernel.json
sh scripts/check_upstream.sh --strict --kernel cse-kernel.json
```

On a checkout containing the integrated compiler and this study, replay either 950-cycle result by passing the checked-in [route plan](studies/stage1-memory-950-plan.json) or [mixed-CSE plan](studies/stage1-cse-950-plan.json) as `--seed-plan` to the zero-budget replay above.
