# Compiler substrates: the layers under the benchmark

Status: 2026-12-01, audit of `origin/main` at `476e8cbe`. A design note: nothing here changes code.
**Every `file:line` in this note is at `476e8cbe`**; main has moved since (e.g. `cpsat_scheduler/config.rs:498` is now `:519`, `kernel_builder/config.rs:1789` is now `:1897` with 31 `TransformKind` variants, the capacity-floor call at `model.rs:634` is now `:644`).
[DOMINANCE_PRUNING.md](DOMINANCE_PRUNING.md) (#329) covers dominance and pruning in depth. Theory:
[research/general_decomposition_method.md](research/general_decomposition_method.md) ("GDM") and
[research/stage1_pareto_frontiers.md](research/stage1_pareto_frontiers.md) ("SPF").

The user's direction: *"don't just make something that works; establish a compiler as something
that can reuse substrates of basic tools"*, and *"the greedy might be doing some of this?"*

Labels: **THEOREM** (proved, with the proof named), **SCOPED GUARANTEE** (holds under stated
conditions), **CONJECTURE** (believed, not proved), **OBSERVATION** (measured or read in the code),
**PROPOSAL** (what this note recommends). "Generic" means: a different kernel on the same machine
could use it unchanged. "Machine" means: specific to this VLIW ISA, but not to the tree-hash
kernel. "Instance" means: a fact about the tree-hash benchmark.

## 0. Summary

- **Ten substrates** (section 1). Four are in good shape as substrates: the CP-SAT scheduling model,
  the memory contract, the count-bound choice instances (`solver/count_bounds`), and verification by
  replay. Three are half-way: the IR, the rewrite-rule framework, the reference ladder. Three are
  not yet substrates: the machine description, the list scheduler (greedy), and address assignment.
- **The scheduler core is mostly generic; the program definition is not** (section 2). The CP-SAT
  model has no tree, round, hash or header facts in it. The leaks concentrate in four places:
  `ProblemSpec` (49 fields, about 45 of them benchmark emission switches), the IR's `MemRegion`
  and `RegionKind` enums in `types.rs`, the rule framework's `Proposal` (round, group, depth as
  fields), and the machine model, which is hard-coded three times outside `MachineConfig`.
- **The greedy does two jobs that should be separated** (section 3): a generic list scheduler with
  pluggable priorities (good, and already partly a trait), and a set of rules that constrain
  CP-SAT or stand in for choices the model lacks. One greedy rule (`a + b` ALU-derived constants)
  is an *alternative the CP-SAT model does not have*; the ALAP cap is a restriction without proof.
- **The pattern** (section 4): every phase hands the next an *offer*: an open set of alternatives,
  a certificate for each removal, a bound pair, and a hint that never constrains. Today five
  phases commit without a certificate.
- **Classical vs solver** (section 5): today a crossover. The solver already wins as bound
  provider, plan-level chooser and rule prover, and as scheduler below a few hundred ops; the list
  scheduler still produces every full-size incumbent. The experiments that would move or settle the
  cutoff are listed per problem.
- **Migration** (section 6): eight PR-sized steps, each output-identical, starting with the machine
  model (which every reduced-ladder rung on a different width needs), the alternative-group
  interface (#327), and a phase-offer record on the sub-program entry point.

## 1. The substrates

Each row: the job in one sentence, the basic tool behind it, the interface today, the interface it
should have.

| # | Substrate | Job | Basic tool |
|---|---|---|---|
| S1 | Machine description | What one bundle can issue, latencies, vector width, scratch size | data (a table) |
| S2 | IR with alternatives | A dataflow program whose ops may carry encoding alternatives and whose regions may carry alternative implementations | SSA graph; alternative groups |
| S3 | Rewrite rules with proofs | Produce semantically equal alternatives for matched sites, each backed by a class proof | pattern matcher + Z3 (class proofs); e-graph later |
| S4 | Dominance and pruning with certificates | Remove alternatives, domain values or symmetric copies only with a certificate | Z3 class proofs, symmetry detection, exchange arguments |
| S5 | Bound providers | Certified lower bounds (and witnessed upper bounds) on the objective, per scope | LP, CP-SAT relaxations, longest path, energetic reasoning |
| S6 | Coarse choice (Stage 1) | Choose counts / covers of alternatives against a relaxation, hand the residual set onward | CP-SAT over a count model |
| S7 | Scheduling model + backends | Cycle, engine and lane binding of every op, choosing encodings | CP-SAT (exact), list scheduling (hint provider), windows |
| S8 | Liveness and address assignment | Scratch lifetimes and physical addresses | interval colouring / pools; later CP-SAT placement |
| S9 | Verification | The kernel equals its SSA; the SSA equals the reference; the contract holds | symbolic replay, Z3 equivalence, simulator |
| S10 | Contracts and the reference ladder | What is observed and allowed (execution, memory); what each reduced rung must match, and the feedback when it does not | data + harness |

### S1. Machine description

| | |
|---|---|
| Today | `Architecture::issue_capacity` (`scheduler_rs/src/architecture.rs:21`) and `MachineConfig` (`scheduler_rs/src/types.rs:123`), plus `VLEN` / `SCRATCH_SIZE` constants (`architecture.rs:39`). CP-SAT reads `MachineConfig` (`cpsat_scheduler/model.rs:494`). **OBSERVATION:** the greedy's `SlotTracker::fits` hard-codes `2 / 2 / 12 / 6 / 1` (`kernel_builder/ssa_greedy/mod.rs:566-572`, also `mod.rs:3162`, `mod.rs:3192`), and justification repeats them as private constants (`ssa_greedy/justify.rs:48-56`). Python repeats `SLOT_LIMITS`, `VLEN`, `SCRATCH_SIZE` in about 300 lines (grep, `.py`, excluding `upstream/`). Latency is implicit (always 1); the shift (VALU op as 8 ALU ops) is a property of `Engine` and `can_ssa_valu_shift_to_alu`. |
| Should be | One `Machine` value (issue widths per class, vector width, scratch words, latency per opcode, which vector ops may run lane-wise on the scalar ALU and at what cost), passed to every consumer: greedy, justify, CP-SAT, bounds, lowering, simulator check. Python reads the same table (one JSON emitted by Rust, or the reverse). A toy machine in a test must reach the greedy too: today a CP-SAT test on a 1-VALU machine gets a hint built for 6 VALU slots. |

### S2. IR with encoding alternatives and alternative groups

| | |
|---|---|
| Today | `SsaOp` (`types.rs:1346`): engine, opcode, `dep_ids` (RAW), `mem_deps` (exact memory edges), `mem_loc`. Two built-in alternative kinds are opcodes: `ConstChoice` (`types.rs:215`, alternatives in `const_alternatives`) and `SelectChoice` (`types.rs:216`, flow `vselect` vs VALU `multiply_add`). The shift alternative is implicit per opcode. Region-level alternatives exist only as tree-access sites built as dead code (`transform/cost.rs`, `transform/apply.rs`) and, in review, as **alternative groups** (#327, open; `cpsat_scheduler/alt_groups.rs` on branch `feat/alt-groups-core`, not on main: inline implementation plus templates, one literal per implementation, optional producers). Metadata fields that name this benchmark: `VarSource { round, tree_depth, iter, group, phase }` (`types.rs:1298`), `VarType::{TreeCache, HashState, BatchData, RoundState}` (`types.rs:1175`), `RegionTag { kind: RegionKind, round, group, depth }` with `RegionKind::{TreeAccess, CachedLevelSetup, NodeXor, Hash, IndexStep}` (`types.rs:1458-1523`), and `MemRegion::{Header, Tree, Indices, Values, InputStorage, SplitPacket, ExtraRoom, TreeAndIndexTail}` (`types.rs:1546`). |
| Should be | Three alternative levels with one shape: *op* (encoding literal: shift, select form, constant form), *group* (#327: k implementations of one interface, each an op list with its outputs), *plan* (Stage 1 covers). `ConstChoice` and `SelectChoice` become two built-in group templates rather than opcodes the model special-cases (373 lines in `cpsat_scheduler/` name them). Labels become opaque: `RegionTag { id, kind: String, labels: BTreeMap<String, i64> }`, `MemRegion` becomes `RegionId(u32)` resolved by the instance's region map (as the memory contract already does by name). |

### S3. Rewrite rules with proofs

| | |
|---|---|
| Today | `Rule` trait (`kernel_builder/transform/rule.rs:86`): `propose`, `match_site`, `alternatives() -> [AlternativeSpec { name, proofs }]`; facts carry a `FactSource` (`Structure`, `Program`, `Tag`, `Assumption`, `rule.rs:19`). Nine rules implement it (`critical_path.rs` x5, `prune_index.rs`, `select_bits.rs`, `hash_merge.rs`, `tree_access.rs`); the other ~20 `TransformKind`s (`config.rs:1789`, 30 variants) are functions dispatched by `pipeline/passes/transform.rs` (82 `TransformKind::` arms). Proofs: the R-numbered Z3 checks in `verification/rewrites.py`, run by `./scripts/test.sh proofs`. **OBSERVATION:** `Proposal` has `round`, `group`, `depth` fields (`rule.rs:59-70`); a rule rewrites *every* matched site (TRANSFORM_PIPELINE_AS_BUILT.md, "Selection"), so applying a rule is a commitment, not an offer, except tree access (plan per site). |
| Should be | `Rule::alternatives(site) -> Vec<Implementation>` that *adds* an alternative group (S2) instead of replacing the site; the scheduler or Stage 1 chooses. A rule's proof is named by id with the class it covers (sizes, preconditions), as the R-registry already does. `Proposal` keeps only `ops` and an opaque label map. Longer term the tool is an e-graph (egg-style; section 4.3): rules saturate, extraction is the CP-SAT choice. |

### S4. Dominance and pruning with certificates

| | |
|---|---|
| Today | Scattered, by kind. Proved: energetic ASAP/ALAP (`cpsat_scheduler/resource_bounds.rs`, Z3 `RB*` in `verification/resource_bounds.py`); lane-model rows (`verification/lane_model.py`); memory edges filtered by Z3 alias (`kernel_builder/memory_deps.rs`); dead code under the contract's observed outputs (`values_only.rs`). Unproved but on by default: declared `sym_ord`/`sym_lex` rows (`cpsat_scheduler/config.rs:271`, BUGS.md), the greedy ALAP cap (S7). The optional `checked` group symmetry is a search restriction at this snapshot (D3). The certificate is a comment or a doc, never a value that travels with the model. |
| Should be | A `Certificate` record attached to every removal: `{ kind: ClassProof(id, class) | Bound(lb, scope) | Symmetry(proof, orbit) | Contract(rule) | Heuristic(reason) }`. The model builder refuses a removal without one; `Heuristic` is allowed but printed in every result ("optimal for the restricted model"). DOMINANCE_PRUNING.md owns the catalogue. |

### S5. Bound providers

| | |
|---|---|
| Today | Capacity floor (`compute_capacity_lower_bound_global`, defined in `cpsat_scheduler/bounds.rs`, called at `cpsat_scheduler/model.rs:634`), static head/tail rows (`makespan_rows.rs`, proof `verification/makespan_rows.py`), energetic bounds (`resource_bounds.rs`), the time-indexed LP bound as a CP-SAT makespan floor (#319, merged after `476e8cbe`: `--cpsat-bound-stage`, docs/research/cpsat-bound-stage.md; exact Farkas check of infeasibility below the bound, model-to-relaxation validity argued, not machine-proved), Stage 1 count bounds (`solver/count_bounds/bounds.py`, `stage1.py`), `scripts/schedule_report.py` floors. Each prints a number; scopes are stated in prose ("per emission"). |
| Should be | `trait BoundProvider { fn lower(&self, m: &ModelView) -> Bound; }` with `Bound { value, scope: Scope { emission_hash, pins, restrictions } , proof }`. A bound is comparable only within its scope; the reduced ladder and Stage 1 consume the same record. |

### S6. Coarse choice (Stage 1)

| | |
|---|---|
| Today | Two generations. `scripts/emission_structure.py` (2,070 lines; plans keyed `rounds x groups`, encodings `gather/bits/bits-flow/mobius`, `solver/emission_plan.py:10-16`) and family choice modules (`scripts/emission_*choices.py`). The newer `solver/count_bounds/` is a **generic choice instance** format (`instance.py:1-27`: `resources`, `sites` with `alts`, `setup` charged once, `background`, `pinned_windows`), with `stage1.py`, `stage2.py`, `oracle.py`; only about 2% of its lines name the benchmark. **OBSERVATION:** Stage 1 proposals are ranked by greedy-scheduled simulator cycles (ARCHITECTURE.md section 1, "How Stage 1 works"). |
| Should be | `solver/count_bounds` is the substrate; `emission_structure.py` becomes an *instance adapter* that writes such instances from the emitter's calibration. Stage 1's output is an offer (section 4): open sites, certified exclusions (GDM rule 4), the bound `M`, and an incumbent cover as hint. |

### S7. Scheduling model and solver backends

| | |
|---|---|
| Today | CP-SAT: `schedule_ssa_cpsat(ops, SsaCpsatConfig, SsaCpsatHints, ...)` (`cpsat_scheduler/model.rs:461`), windows (`window.rs`), op-time definitions (`op_times.rs`), tuning (`config.rs`). Greedy: `schedule_ssa_greedy_shaped` (`ssa_greedy/mod.rs:1748`) with `GreedyShape` (`mod.rs:62`), `PressurePolicy` trait (`pressure_policy/mod.rs:127`), wavefront (`wavefront.rs`), justification (`justify.rs:887`). Orchestration: `run_greedy_pipeline` / `run_cpsat_pipeline` (`pipeline/mod.rs:340`, `:402`) and per-section repair in `tick_tock_ssa/mod.rs`. Sub-program entry point in progress (#334, open, branch `feat/subprogram-schedule`, `kernel_builder/subprogram.rs`, not on main). Two schedule verifiers: `cpsat_scheduler/validation.rs:277` and `justify.rs:243`. |
| Should be | `trait Scheduler { fn schedule(&self, p: &Program, m: &Machine, offer: &Offer) -> Outcome }` where `Outcome = { schedule?, status: Optimal|Feasible|Unknown|Infeasible, bound, restrictions_used }`. CP-SAT, windowed CP-SAT and list scheduling are implementations; the list scheduler's output is typed `Hint` (and `Witness` once verified), never a constraint. One verifier for every backend. The sub-program entry point is the natural seam: a sub-program is a `Program` plus a boundary. |

### S8. Liveness and address assignment

| | |
|---|---|
| Today | `assign_addresses` (`address_assign.rs:889`), live intervals (`:344`), pools (`:840`), `--scratch-model words|pools`, scratch time `phase|cycle` (proof A8 in `verification/allocation_conjectures.py`). **OBSERVATION:** packet-specific placement inside the allocator (`assign_packet_windows`, `address_assign.rs:1047`; `packet_select` scratch edges at `:934-939`); metadata by `VarType` and round for reports (`:1640-1707`). |
| Should be | Generic: values with widths and alignment, live intervals, *bound windows* (a value that must sit at a fixed offset relative to another, which is what packet windows are), and a placement backend (colouring today, CP-SAT placement in the micro model later, ARCHITECTURE.md section 2). Packet semantics move to the instance that declares the windows. |

### S9. Verification by replay and equivalence

| | |
|---|---|
| Today | `verification/kernel_dataflow.py` (kernel vs its SSA, all inputs), `verification/ssa_equivalence.py` (SSA vs SSA, final memory under preconditions), `verification/rewrites.py` (rule identities), the simulator and `scripts/check_upstream.sh --strict`. **OBSERVATION:** both checkers embed this benchmark's memory layout: `ssa_equivalence.Layout.from_params(rounds, batch_size, forest_height)` builds the image from `build_mem_image` (`ssa_equivalence.py:137-152`), and `kernel_dataflow.py:461` computes the end of memory as `header[6] + header[2]`. |
| Should be | Both take the memory layout from the problem instance (`ProblemInstance.ranges`, as the memory contract does) and the preconditions from the contract. Then a second kernel gets replay and equivalence for free. |

### S10. Contracts and the reference ladder

| | |
|---|---|
| Today | **The model to follow.** Generic `MemoryContract` / `ProblemInstance` (`solver/memory_contract/__init__.py`, 0% benchmark terms) with the benchmark as one instance (`benchmark.py`), and a 30-line toy instance in `tests/test_memory_contract.py`; Rust `RegionMap` trait (`kernel_builder/memory_contract/mod.rs:141`) and `check_store_legality` (`:208`), instance in `benchmark.rs`. Ladder: `scripts/reduced_ladder.py` (`Rung`, `register`, verdicts MATCH/LOSE/...). **OBSERVATION:** even this split leaks one way: `RegionMap::regions_of(&MemLocation)` takes the IR's benchmark-specific `MemRegion` enum (S2), so a second problem cannot declare regions without editing `types.rs`. |
| Should be | `MemLocation.region` becomes an id the instance owns (migration step 3). The ladder's verdict feeds S4/S6: a class-A rung (CP-SAT optimal, worse than reference) produces a *missing alternative* entry; a class-B rung produces a *formulation* entry (the coordinator's worker rules, not in the repo: a reduced rung where "CP-SAT proves an optimum that is worse than the reference" means "the model lacks CHOICES"; one where "CP-SAT cannot prove an optimum at small scale" means "the MODEL IS POORLY EXPRESSED"). |

## 2. Generic versus kernel-specific, measured

### 2.1 Method

Two greps, both on `origin/main` excluding test files. (a) A broad term density: lines matching
`hash|forest|tree|depth|round|n_nodes|batch_size|gather|header|wrap|mirror|mobius|packet|group|stage`
per file. It over-counts (`HashMap`, "vector group", `f64::round`), so it is a ranking, not a
fraction. (b) Specific leaks per scheduler module, read by hand.

### 2.2 The table

"Generic share" is my reading of each module after (b), rounded; it is an estimate (OBSERVATION of
the code, not a measurement).

| Module | Lines | Broad-term lines | Generic share | What leaks |
|---|---|---|---|---|
| `cpsat_scheduler/` (model, bounds, op_times, makespan_rows, resource_bounds, window, group_symmetry, validation, config) | ~13,300 | 5% (model.rs) | ~90% generic, ~10% machine | No round/tree/header/`VarSource`/`RegionKind` use at all (one `f64::round`). Machine: `SelectChoice` / `ConstChoice` special cases (373 lines), shift = 8 lanes. Instance: declared symmetry rows come from emission |
| `kernel_builder/ssa_greedy/` (mod, wavefront, justify, pressure_policy) | ~6,200 | 6% | ~75% generic, ~15% machine, ~10% instance | Hard-coded slot limits (S1); packet WAR co-issue in justify (`justify.rs:754`, `mod.rs:2042`); reports by round and `VarType` (`mod.rs:781-881`); load/flow priorities named for gathers and selects but defined structurally |
| `address_assign.rs` | 3,311 | 8% | ~80% generic | Packet windows (`:934-986`, `:1047`); round/`VarType` metadata for reports |
| `types.rs` | 2,919 | 8% | ~70% generic | `MemRegion`, `RegionKind`, `VarSource`, `VarType`, `ConstChoice`/`SelectChoice` opcodes |
| `kernel_builder/pipeline/` | ~3,100 | 3-23% | ~80% generic | `transform.rs` pass passes `batch_size`, `n_nodes` per rule (`passes/transform.rs:78-134`); barriers |
| `kernel_builder/transform/` (rules, excl. tests) | ~14,000 | 5-29% | ~25% generic (`rule.rs`, `graph.rs`, `surgery.rs`, `pure_cse.rs`, `interp.rs`, `values_only.rs`), ~75% instance rules | `MemRegion::{Tree,Header,Values,Indices}` (88 lines), forest/n_nodes/batch (147 lines), round labels (68 lines); `Proposal { round, group, depth }` |
| `kernel_builder/config.rs` | 2,947 | 31% | ~30% | `HASH_STAGES` with the six constants (`config.rs:15-25`); `ProblemSpec` (`:330`): 49 fields, about 45 benchmark emission switches (`cached_select`, `packet_*` x12, `deep_pointer_*`, `index_form`, ...) |
| `ssa_emit.rs`, `emit_ssa.rs`, `context_ssa.rs`, `packet_setup.rs`, `tree_select.rs` | ~6,100 | 6-37% | ~0% (they *are* the instance) | Correctly kernel-specific; the issue is that nothing marks them as an instance and the generic IR imports their enums (`RegionKind::TreeAccess(AccessEncoding)`, `types.rs:1462`) |
| `round_budget.rs`, `tick_tock_ssa/` | ~3,400 | 6-7% | ~70% | Sections are rounds: per-section repair splits on emitter barriers |
| `python.rs` (binding) | 1,485 | 14% | ~30% | Signature is the benchmark: `forest_height, n_nodes, batch_size, rounds, merge_hash_stages, ...` (`python.rs:300`, `:1309`) |
| `solver/memory_contract/` | 683 | 0% / 28% | generic + instance, separated | The model split (S10) |
| `solver/count_bounds/` | ~8,900 | 1-3% (instance, stage1, providers) | ~85% generic | Instance files are data; some providers (`packet_readout.py`, `grandchild_banks.py`) are family-specific by name |
| `verification/kernel_dataflow.py`, `ssa_equivalence.py` | 2,417 | 3% | ~90% | Benchmark memory image (S9) |
| `verification/rewrites.py` | 1,508 | 9% | n/a (proof library) | Proofs are of identities; most are generic bit-vector identities stated at the benchmark's constants |

### 2.3 Best and worst

| | Where | Why |
|---|---|---|
| **Best: memory contract** | `solver/memory_contract/{__init__,benchmark}.py`, `kernel_builder/memory_contract/{mod,benchmark}.rs` | Generic API names no region; instance is one file; toy second instance tests the generic layer. Only gap: `MemLocation.region` (S10) |
| **Best: choice instances** | `solver/count_bounds/instance.py` | A kernel-free format (sites, alts, setup, background) with exact and relaxed solvers over it |
| **Best: CP-SAT core** | `cpsat_scheduler/` | No instance facts; machine via `MachineConfig`; structural symmetry detection available (`checked`; soundness scope in D3) |
| **Worst 1: the program definition** | `ProblemSpec` (`config.rs:330`) + `python.rs` signature | 45 benchmark switches in the struct every pass sees; the binding *is* the benchmark. A second kernel cannot be built without a new entry point |
| **Worst 2: the IR's labels** | `MemRegion`, `RegionKind`, `VarSource`, `VarType` (`types.rs`) | Generic code (memory edges, contract check, transforms, reports) imports benchmark enums; the memory contract inherits the leak |
| **Worst 3: the machine model** | `ssa_greedy/mod.rs:566`, `justify.rs:48`, ~300 Python lines | Three copies outside the one table; the greedy cannot target another width, so neither can the hint CP-SAT starts from |
| Also: an implicit size precondition | Packet record tables placed in the index region (`region: MemRegion::Indices`, `kernel_builder/config.rs:592`, `:603`); per `w2-endpoints`, deep packet tables take 232 words and shallow ones 256 | Packet plans silently assume `batch_size >= 256`: a size fact about this instance, neither checked nor declared as a contract precondition. #320 uses a packet-free base below that size. It belongs in the contract's preconditions (EXECUTION_CONTRACT.md, "Preconditions") so a smaller rung refuses, rather than corrupts, the plan |
| Also: plans keyed by numbering | Saved recipes and seed maps key choices by VReg or op id, e.g. `address_forms` in `docs/studies/stage1-graded-address-895-plan.json` and the other incumbent plans (reported by `nwb-broadcasts`) | An emission change that only renumbers ids silently retargets or breaks a recipe (`tests/test_graded_root_prefixes.py` on #338; #338 reserves ids as a stopgap). The planned re-key by (round, group, role) is still instance-labelled; the substrate fix is a *site key*: the matched rule id plus the site's structural anchor and its opaque labels (S2/S3), so a plan names sites the way a rule finds them |
| Also | `Proposal { round, group, depth }` (`rule.rs:59`); packet logic in the allocator and justify; per-section repair on round barriers | Each small, each blocks reuse of a substrate that is otherwise generic |

## 3. The greedy audit

"The greedy might be doing some of this?" Yes: it does three different things, and only the first
belongs in it.

1. A **generic list scheduler** (ready list, slot tracker, priority hooks, budget check,
   forward-backward justification).
2. **Policies** that order the ready list: heuristics, legitimately a hint provider's business.
3. **Decisions that belong to the model**: choices CP-SAT does not have, and cuts CP-SAT receives
   from the greedy without proof.

### 3.1 Decision rules inside the greedy

Classes: **D?** = candidate dominance (claim stated; needs the named proof before any CP-SAT use);
**H** = heuristic, hint only; **A** = an alternative only the greedy has (the model lacks a choice);
**R** = restriction on CP-SAT without proof (debt). "Kind": G = generic list-scheduler mechanism,
M = machine, I = encodes this kernel.

| Rule (flag; code) | Kind | Class | Note |
|---|---|---|---|
| Ready order FIFO (`GreedyPriority::Fifo`, `wavefront.rs:40`) | G | H | |
| Wavefront key `depth + stagger * chain_rank`, groups in flight, early stagger (`wavefront.rs:1-31`, `:57`) | G for SPMD programs | H | Chains found structurally (median sink count), so it applies to any batch of independent chains; I only in its tuning (stagger 9-12, 32 in flight). The corresponding model rule orders anchors of interchangeable chains (D3) |
| Split shift (`GreedyShape::split_shift`) | M | not a rule | A richer alternative; CP-SAT has it through the lane model (`--cpsat-lane-model`) |
| Shift when VALU full (`ShiftPolicy::WhenFull`, `mod.rs:285`) | M | **D?** | Claim D1 below |
| Shift reserve / pace (`ShiftPolicy::{Reserve, Pace}`) | M | H | Measured worse than `WhenFull` (GREEDY_SHAPE_ABLATION.md section 11) |
| Const policy default: `add_imm` when flow idle else load (`ConstPolicy::Default`, `mod.rs:203`) | M | H | CP-SAT models the choice |
| Const policy `alu-first`: derive from live constants, *including `a + b` of any two live constants* (`mod.rs:203-214`) | M | **A** | The emitter's `ConstEncoding` alternatives are in the model; the `a + b` pairs are not, and the CP-SAT pipeline keeps `Default`. A choice only the greedy can make. Class-A debt: add as `ConstChoice` alternatives (or an alt group, #327) with the dominance filter of `feat/const-alt-dominance` |
| Select overflow to `multiply_add` (`SelectOverflow`, `mod.rs:228`) | M | H | CP-SAT models `SelectChoice` both ways |
| Load priority `tail` / `final-last` (`LoadPriority`, `mod.rs:250`) | G (structural) | H | Defined by "no later load depends on it", not by gather; the names are kernel flavoured |
| Flow priority `feeds-load-first` / `chain-first` (`FlowPriority`, `mod.rs:179`) | G | H | |
| ALU priority `native-first` (`AluPriority`, `mod.rs:216`) | M | H | |
| Store fan-out first (`store_fanout_first`) | G | H | |
| Pressure policies (Greedy, Throttled, Gated, Adaptive, Cascade; `PressurePolicy` trait `pressure_policy/mod.rs:127`) with thresholds 0.80 / 0.85 / 0.95, ASAP inflation (`min_inflation_slack=3`, `max_inflation_cycles=10`, `MIN_PASS_THROUGH=3`, `mod.rs:2864`), net-liveness guard, empty-cycle breaker | G | H | Already pluggable; the right shape for policies |
| Budget force `same-cycle` / `stall` (`BudgetForce`, `mod.rs:160`), headroom | G | H | `same-cycle` can produce schedules over the budget (then not a witness) |
| Scratch pools retry (`pool_caps`) | G | H | Pools condition is a SCOPED GUARANTEE of allocatability (`pools` model) |
| Round barriers (`--greedy-barriers round`) | I | H (greedy) / **R** (sections) | CP-SAT never sees barriers, but per-section repair is cut on them, so the repaired hint is shaped by rounds |
| Dead-store skip (negative cycle) | G | D (contract) | Valid under the observed-outputs contract; CP-SAT still counts every op (`model.rs:307`) |
| `GreedyBoundsUsage::Full`: ASAP deferral and clamping into CP-SAT domains (`mod.rs:382`) | G | H | Keeps the hint inside the domains |
| Justification (`--greedy-justify N`, `justify.rs`) | G (+ packet co-issue, I) | H, with **D?** | Claim D2 below. The procedure is a heuristic; the property it approaches is a dominance candidate |
| Hint passes (const / select / shift) and `--schedule-with-fixed-choices` (`pipeline/passes/hint_passes.rs`) | G | H | Hints only: CP-SAT keeps the choices open unless `--*-choice` fixes them |

**Candidate dominance claims** (CONJECTURES; each needs a class proof, Z3 over a parametric local
model, before it becomes a CP-SAT row):

- **D1 (unshift when a vector slot is free).** For the CP-SAT model with `--cpsat-lane-model free`
  and the `words` scratch model: if a feasible schedule has an op `v` run unsplit as 8 scalar
  lanes all in cycle `t`, and fewer than `VALU` vector slots are used in `t`, then the schedule
  with `v` on a vector slot in `t` is feasible with the same makespan and the same scratch
  occupancy. Hence some optimum has `shifted(v) at t => valu_used(t) = VALU` for unsplit shifts.
  The exchange is local (same cycle, same destination words, same visibility, fewer scalar slots
  used). Class needed: all ops, all machines with the shift rule; and the proof must cover *split*
  shifts (lanes in `t-1` and `t`), where the claim as stated does not apply: there a free vector
  slot in `t` does not absorb lanes already issued in `t-1`. The greedy's `WhenFull` is not this
  rule (it is a priority artefact), but the rule would let CP-SAT drop a large part of the
  shift-literal space. Watch the objective: under `makespan+tiebreak` the tie-breaker sums
  completion cycles, which the exchange leaves unchanged.
- **D2 (left-justified schedules).** For a regular objective and renewable resources only, some
  optimal schedule is *active* (no op can start earlier without delaying another): Sprecher,
  Kolisch and Drexl, EJOR 80(1), 1995, doi:10.1016/0377-2217(93)E0294-8 (bibliographic record
  verified; the theorem statement is from memory, unverified against the text). **It does not
  transfer as is**: scratch is not a renewable resource whose use is fixed per op; starting a
  producer earlier lengthens its value's lifetime. Scoped claim worth proving: active-schedule
  dominance holds for the model with the scratch cumulative removed (`--no-scratch-constraint`),
  and therefore justification is a valid *bound-preserving* improvement there but only a heuristic
  under the budget. What CP-SAT could use: a "no idle start" row per op restricted to ops whose
  value is dead on issue (stores), for which scratch is not affected. CONJECTURE.
- **D3 (isomorphic chains in order).** **SCOPED GUARANTEE.** An anchor chain preserves a
  makespan optimum if every swap used to generate the orbit is an automorphism of the full
  model, including scratch lifetimes and the objective. The `checked` detector at the audit
  snapshot misses scratch readers from `keep_live` and select deltas. [#342](https://github.com/jmalicki/anthropic-perf-eval/pull/342)
  shows a missed reader that removes a 3-cycle optimum and proposes a fix. Its class lemmas
  prove the sorting argument given the automorphism premise. The implementation's coverage of
  that premise is assessed by a row-family audit. Treat `checked` and default `declared`
  rows as search restrictions for this snapshot. Greedy `chain_rank` is a heuristic.

### 3.2 How the greedy constrains CP-SAT

| Mechanism | Code | Class | Status |
|---|---|---|---|
| Warm-start hint: every cycle, shift, lane cycle, select and const choice | `pipeline/passes/cpsat.rs:39-105` | H | Correct use |
| Horizon `greedy makespan + 20` (then raised by guards) | `cpsat_scheduler/model.rs:598-615` | SCOPED GUARANTEE | Keeps every schedule of makespan <= the greedy's, *if* the greedy schedule is feasible in the model (a weak reduction at the cutoff, GDM section 2 step 3). A greedy run over the scratch budget is not a witness; then the horizon is unproved (R) unless per-section repair made it feasible |
| ALAP cap `greedy cycle + 15` | `model.rs:653-690`, default `cpsat_scheduler/config.rs:498` | **R** | The code says so: "a search restriction rather than a valid bound". "OPTIMAL" with it on means optimal in a neighbourhood of the greedy. `--cpsat-greedy-alap-slack none` removes it |
| Domain widening to include greedy values | `model.rs:860-890` | safe | Widens only |
| Per-section repair on round sections; its schedule becomes the hint | `tick_tock_ssa/mod.rs`, `round_budget.rs` | H (sections are I) | |
| `--cpsat-greedy-bounds full` makes the hinting greedy a different, longer schedule | `GreedyBoundsUsage::Full` | H | |
| Stage 1 judged by greedy-scheduled simulator cycles | ARCHITECTURE.md section 1 | **R** on Stage 1 | A greedy number is a valid incumbent `U` (an upper bound) but not an exclusion; dropping a plan because the greedy is slower is a heuristic cut. The `nogood` mode (floor-based) is sound |
| Declared symmetry rows (emission) also feed symmetry-aware ASAP/ALAP | `cpsat_scheduler/bounds.rs:1117`, `cpsat_scheduler/config.rs:271` | **R** | An emitter-supplied search restriction. `checked` detects candidate orbits structurally and has the separate soundness limitation in D3 |

### 3.3 Generic list scheduler vs this kernel

**PROPOSAL.** Split `ssa_greedy` into `list_sched/` (generic: slot tracker from `Machine`, ready
list, budget check, the `PressurePolicy` trait, a `Priority` trait that wavefront, FIFO and the
load/flow/ALU orders implement, justification without packet code) and an instance policy module
(chain stagger tuning, packet WAR co-issue, `a + b` constant derivation until it moves into the
model). The `PressurePolicy` trait is already the right pattern: `sort_ready` plus
`compute_asap_inflation` over a `SchedulingCandidate` / `SchedulingContext`.

## 4. The pattern as a compiler design

### 4.1 The phase interface

The pattern is *deferred commitment with certified pruning*. Every phase consumes and produces an
**offer**:

```rust
/// What a phase hands the next. Nothing outside `open` may be chosen later; everything in
/// `open` may be. Removal from `open` needs an entry in `removed`.
struct Offer<P> {
    /// The program with every remaining alternative (op encodings, alternative groups, covers).
    open: P,
    /// One record per removed alternative, domain value or symmetric copy.
    removed: Vec<Removal>,
    /// Certified lower bound and witnessed upper bound, each with its scope.
    bound: BoundPair,
    /// A suggested assignment. Never a constraint; may be infeasible.
    hint: Option<Assignment>,
}

struct Removal { what: Selector, why: Certificate }

enum Certificate {
    ClassProof { id: RuleId, class: ClassSpec },        // Z3, parametric (THEOREM)
    Bound { lb: i64, cutoff: i64, scope: Scope },       // removed because every completion > U
    Symmetry { proof: RuleId, orbit: OrbitId },         // keep one per orbit
    Contract { rule: ContractRule },                    // unobserved output, declared precondition
    Heuristic { reason: String },                       // allowed, but makes "OPTIMAL" scoped
}

struct BoundPair {
    lower: Option<(i64, Scope, ProofRef)>,
    upper: Option<(i64, Witness)>,          // a checked, executed schedule of the same scope
}

trait Phase<In, Out> {
    fn run(&self, input: Offer<In>, machine: &Machine, contract: &Contract) -> Result<Offer<Out>, PhaseError>;
}
```

THEOREM (from GDM section 2, rules R1/R2 and T2, scoped as there): if every `Removal` is a
`ClassProof`, `Bound` at a non-strict cutoff, `Symmetry` with a proof, or `Contract`, then every
optimum of the original problem of cost `<= U` has an image (up to the proved symmetry) in `open`;
a `Heuristic` removal voids that, and the result must say "optimal for the restricted model".

### 4.2 Today's pipeline mapped onto it

| Phase | Today's code | Open set it hands on | Removals and their certificates | Commits early without certificate? |
|---|---|---|---|---|
| P1 Stage 1 plan | `scripts/emission_structure.py`, family choosers, `solver/count_bounds` | One plan (a cover), not a set | Floor no-goods (Bound, sound); proposals dropped because the greedy was slower (Heuristic, unrecorded) | **Yes**: hands one plan, not a residual set |
| P2 Emission | `ssa_emit.rs`, `emit_ssa.rs` | Op-level choices (`ConstChoice`, `SelectChoice`, shift) | Flags choose encodings (`ProblemSpec`) | **Yes**: every emitter flag is an unrecorded choice |
| P3 Transforms | `pipeline/passes/transform.rs` | Rewritten program | Rule applied at every site; semantics proved (R-registry) but the *choice to apply* is not | **Yes** (except tree access per site and #327 groups) |
| P4 DCE, dependencies | `dce.rs`, `compute_deps.rs`, `memory_deps.rs` | Same | Contract (values-only), exact memory edges via Z3 alias | No |
| P5 Bounds | `compute_bounds.rs`, `bounds.rs`, `resource_bounds.rs` | Domains | Energetic (ClassProof `RB*`); symmetry-aware tightening on declared rows (Heuristic) | Partly |
| P6 Greedy + justify + hint passes | `ssa_greedy/`, `hint_passes.rs` | Hint | None (correct) | No, if typed as a hint |
| P7 Per-section repair | `tick_tock_ssa/` | Hint | None | No |
| P8 CP-SAT | `cpsat_scheduler/model.rs` | Schedule + choices | ALAP cap (Heuristic), horizon (Bound, scoped), declared symmetry (Heuristic), `checked` symmetry (search restriction at this snapshot, D3) | **Yes**, by default (ALAP cap, declared rows) |
| P9 Address assignment | `address_assign.rs` | Addresses | Placement chosen after the schedule; a schedule optimal under `words` can be unallocatable | **Yes** (phase order; `pools` makes it a scoped guarantee) |
| P10 Lowering, verification | `ssa_lower.rs`, `kernel_dataflow.py`, simulator, `check_upstream.sh` | Kernel | Replay proof, validation | No |

### 4.3 Prior art

The [vectorization literature audit](research/vectorization-prior-work.md) compares the gather experiments with work on scalar/vector resource balance, integrated VLIW code generation, and schedule-aware extraction of equivalent expressions.

| System | What it does | Relation | Source status |
|---|---|---|---|
| Denali (Joshi, Nelson, Randall, PLDI 2002, doi:10.1145/512529.512566) | Builds an E-graph of equivalent expressions from user axioms, then encodes the cycle-level choice as SAT and searches for the shortest program | The closest ancestor of S2+S3+S7: alternatives from proved axioms, choice and timing in one solver. Optimal only relative to the axioms, exactly as our "optimal for the offered alternatives" | Verified (paper page and listing, web) |
| egg / equality saturation (Willsey et al., POPL 2021, PACMPL 5, doi:10.1145/3434304) | E-graphs with rebuilding and e-class analyses, Rust library | The tool for S3: rules add to e-classes instead of rewriting; extraction is a separate step, which for us is the CP-SAT choice (alternative groups are a flattened e-class) | Verified (arXiv / NSF record, web) |
| Unison (Castañeda Lozano et al., TOPLAS 41(3) 2019, doi:10.1145/3332373) | CP model of combined instruction scheduling and register allocation, with optional ops and decomposition | The design centre of S7+S8 joined: integrated scheduling and allocation beat sequential optimal phases by 0.7-7.2% (Table 4). Its decomposition keeps one optimum | Verified by ov-d-docs (GDM section 6.3), not re-read here |
| Alive2 (Lopes et al., PLDI 2021) | Bounded translation validation of LLVM transformations with SMT | S9 and S3's proofs: we prove rewrite *rules* for a class (Alive's original style) and replay *kernels* (Alive2's style) | Verified (paper page, web) |
| Sprecher, Kolisch, Drexl 1995 | Formal semi-active / active / non-delay schedule classes for RCPSP | D2 | Record verified, theorem from memory |
| BURS / tree-pattern instruction selection (e.g. iburg) | DP over tree covers with costs, dynamic-programming optimal per tree | S6 at tree granularity: our alternative groups over a DAG are the generalisation; DP is optimal only for trees, which is why the DAG goes to CP-SAT | From memory, unverified |
| LLVM MachineScheduler (GenericScheduler) | List scheduler with pluggable strategy, register-pressure tracking, bidirectional scheduling | S7's list scheduler: pluggable `SchedStrategy` is what `PressurePolicy` + a `Priority` trait should be | From memory, unverified |
| Superoptimisers (Massalin 1987; STOKE, Schkufza et al. 2013) | Exhaustive or stochastic search for the shortest equivalent sequence | Source of alternatives for small fragments (S3), checked by S9 | From memory, unverified |
| Hjort Blindell et al., CP 2015; Kessler and Bednarski 2001 | Separate match identification from selection; DP state folding | GDM section 6.3, verified there | Verified by reviewers in GDM |

### 4.4 What a second kernel would supply

Kernel: **batched Horner evaluation with a coefficient-table lookup**. 256 lanes, `k` rounds; each
lane keeps `x` and `acc`; in round `r` it loads coefficient `c[sel(acc, r)]` from a 64-word table
(data-dependent gather, as here), then `acc = acc * x + c` (a `multiply_add`), then a mixing step
(shift/xor). Same machine. It exercises gathers, selects of cached table entries, `multiply_add`,
and the shift, with no tree, no index update, no header pointers beyond inputs.

| Substrate | What the kernel supplies | Breaks today |
|---|---|---|
| S1 | nothing (same machine) | nothing |
| S2 | an emitter producing `SsaOp`s | `MemRegion` has no `CoeffTable`/`X`/`Acc`; would be shoehorned into `Tree`/`Values`, so memory edges and the contract check misname regions. `RegionKind` has no kinds for it. `VarSource` fields mean nothing |
| S3 | its rules (e.g. Horner vs Estrin split, table-select forms) with proofs | Rules can be written; `Proposal` fields are unused; a rule cannot become an *offer* unless written as an alt group |
| S4 | class proofs for its own dominance claims | Nothing generic to plug them into (no `Certificate` type) |
| S5 | nothing beyond the program | Works (floors, energetic, head/tail rows are generic) |
| S6 | a calibration adapter writing `count_bounds` instances | `emission_structure.py` cannot be reused (plans are rounds x groups x tree encodings); `count_bounds` can |
| S7 | priorities (optional) | CP-SAT works on its ops. The greedy works but its wavefront assumes chains (fine here). **Entry point breaks:** `build_tick_tock_kernel_ssa(forest_height, n_nodes, batch_size, rounds, ...)` builds the tree-hash program; there is no "schedule this program" binding (the sub-program entry point on `feat/subprogram-schedule` is the first one) |
| S8 | nothing | Works, unless it uses windows (packet code is benchmark-shaped) |
| S9 | its memory layout and reference | `ssa_equivalence` and `kernel_dataflow` build the tree-hash image (S9) |
| S10 | a `ProblemInstance` (regions, layouts, presets, reference), ladder rungs | Python side works (the toy instance proves it); Rust `RegionMap` needs its `MemRegion` variants |

## 5. Classical algorithm vs solver component

The user's question, verbatim: *"this effort should also consider classical specific compiler
algorithms vs. generalizations one can give to solvers; the underlying idea is that general solvers
have greatly advanced over time and we should consider if the cutoff point has been reached where
compilers use these as components rather than developing their own algorithms".*

### 5.1 Where this repository stands, in both directions

- **OBSERVATION (full size, the classical side wins today).** Every best 16-round kernel is a
  greedy (list-scheduled) schedule: the incumbent 891 and its predecessors 935, 902, 895 all come
  from Stage 1 plan search with every proposal scheduled by the shaped greedy (docs/PROGRESS.md,
  "All of these come from Stage 1 ... No whole-program CP-SAT schedule produced any of them"). No
  whole-program CP-SAT solve at 16 rounds has improved on its greedy start (CLAUDE.md, Performance
  Status). The model on the 895 path has 79,744 variables, 343,045 constraints and 57,624
  intervals for 13,347 ops (docs/CPSAT_MODEL_SIZES.md).
- **OBSERVATION (small size, the solver wins).** At 4 rounds, batch 64, CP-SAT returned 118 cycles
  against the greedy's 143 (FEASIBLE, deterministic time 20, `--cpsat-symmetry-rows none`;
  docs/CPSAT_CONFIG_ABLATION.md section 10). On the cpsat-bench set (open models: no ALAP cap, no
  declared rows), CP-SAT proves r2b16 optimal at 28; it does not prove r3b64 or r4b64 (bounds 47
  and 66, incumbents 55 and 76; greedy 57 and 80) (`docs/research/cpsat-bound-diagnosis.md` on branch `study/cpsat-bounds` (not on main), gap table).
- **OBSERVATION (small size, compiler + CP-SAT against public kernels).** Prefix rungs reported by
  `w1b-ladder-fixes` (height 10, batch 8G, K rounds, values stored; native = compiler + CP-SAT on
  the model with the `checked` search restriction, makespan objective, 4 workers; reference = the public
  tape cut to G groups and K rounds, at the best of its original, greedy and CP-SAT-OPTIMAL
  schedules on its own graph). The 1- and 4-group measurements below are recorded in the
  [reduced ladder](research/reduced-ladder.md) (#333) as comparisons to public prefix slices.
  OPTIMAL applies to each measured model with its stated restrictions. The larger-group
  search results below are reported separately.

  | G x K | Native (variant) | Status | dtime to OPTIMAL | 880 slice | 864 slice | 865 slice |
  |---|---:|---|---:|---:|---:|---:|
  | 1 x 3 | 37 (base + transforms) / 35 (891 recipe) | OPTIMAL | 0.07 / 0.03 | 37 | 38 | 42 |
  | 1 x 4 | 48 (base + transforms) | OPTIMAL | 0.33 | 52 | 55 | 61 |
  | 4 x 3 | 39 / 37 (891 recipe) | OPTIMAL | 3.2 / 3.2 | 51 | 48 | 54 |
  | 4 x 4 | 50 (base + transforms) | OPTIMAL | 4.5 | 74 | 80 | 75 |

  Base emission alone gives 39 / 50 / 41 / 52, all OPTIMAL; at 1 x 3 it loses to the 880 slice by
  2 and to the 864 slice by 1, so the transforms are what close the smallest rung. From 8 groups
  CP-SAT stops proving at a budget of 30 dtime: 8 x 3 incumbent 51, bound 44 (3,374 variables,
  14,031 constraints; it still beats the 880 slice at 83 and the 864 at 66); 8 x 4 73 / 65;
  16 x 3 94 / 83; 16 x 4 193 / 124; 32 x 3 233 / 162; 32 x 4 470 / 244 (incumbent / bound).
- **OBSERVATION (the solver as certifier, already winning).** The strongest lower bounds we have
  are relaxations solved by an LP code, not classical bounds: time-indexed LP bound 53 at r3b64
  (certified: infeasibility below it checked exactly by a Farkas certificate,
  docs/research/cpsat-bound-stage.md on main) and LP bound 71 at r4b64 (not certified), against
  capacity floors 46 / 65 and static head-tail rows 49 / 68. That every model schedule is a point of
  the relaxation is argued and checked on each instance's own schedule, not machine-proved. At 16 rounds the bucketed GLOP value is 887 against static rows 881, but that
  value is **not certified** (cpsat-bound-stage.md).

So the answer today is a crossover, not a verdict: the solver wins below a few hundred ops and as a
bound provider at every size; the list scheduler wins as a full-size producer.

### 5.2 Per problem

"Guarantee" is what the method promises on its own. "Evidence here" cites this repository only.
"Stops at" is the scale where it stops proving or stops being competitive *in this repository*.

| Problem | Classical algorithm, guarantee | Solver formulation, guarantee | Evidence here | Stops at | Preprocessing that moves the cutoff | Role the loser keeps |
|---|---|---|---|---|---|---|
| Instruction selection / encoding choice | BURS / tree-pattern DP: optimal per tree, linear time (from memory); greedy flags: none | CP-SAT literals per op (`ConstChoice`, `SelectChoice`, shift) and per group (#327); Stage 1 count model (111-201 vars); e-graph + extraction (Denali): optimal relative to the axioms | All incumbents' encodings were chosen by CP-SAT Stage 1 (count model) plus greedy judging; the count model cannot rank near the optimum (>100 plans at or below the best score, TRANSFORM_PIPELINE_AS_BUILT.md "Selection"). Choices inside Stage 2 are CP-SAT's whenever CP-SAT runs | Count model: no size limit seen, but its *ranking* fails because capacity counts miss precedence and scratch (ARCHITECTURE.md, "Known limits") | Certified exclusion at the cutoff (GDM steps 3-4); proved dominance among forms (`feat/const-alt-dominance`); Pareto fronts instead of scalar scores (SPF) | Classical DP: candidate generation and fast cost estimates; greedy: incumbent `U` |
| Instruction scheduling | List scheduling with priorities (our greedy + wavefront), forward-backward justification: no optimality guarantee; within 2x for identical machines (Graham, from memory) | CP-SAT with cumulatives, optional intervals, lanes: optimal for the model when it proves; time-indexed IP: stronger root (OBSERVATION here: LP 53 vs CP-SAT's own bound 47 at r3b64), same search problem | Greedy wins at 16 rounds (891); CP-SAT wins at 4x64 (118 vs 143) and proves r2b16 | CP-SAT proves up to ~100s of ops (r2b16: 105 ops); fails to prove at 431 ops (r3b64) and fails to *improve* at 13,347 | Candidate dominance (D1), anchor ordering under the D3 premise, time-indexed bound as floor (#319), decomposition into windows / sub-programs (`window.rs`, `feat/subprogram-schedule`) with pinned boundaries (provisional results, GDM A4) | Greedy: warm start, horizon, incumbent; CP-SAT: window improver and certifier |
| Scratch (register) allocation | Two-pass interval allocation after scheduling (`address_assign.rs`); linear scan / graph colouring in general: no optimality, fast (from memory) | Scratch cumulative in CP-SAT (`words`: necessary, not sufficient for a layout; `pools`: sufficient, docs/ALLOCATION_CONJECTURES.md); placement inside the model: design only (ARCHITECTURE.md section 2) | Allocation has not been the binding problem at the incumbent (greedy peak 1,532 of 1,535 words, CPSAT_MODEL_SIZES.md); integrated placement is needed for overlapping vector windows that no allocator here expresses (ARCHITECTURE.md, "Known limits") | Untested in CP-SAT at any size for placement | Pools condition (a SCOPED GUARANTEE that turns allocation into a count); windows | Classical allocator: final placement post-pass; solver: the budget row |
| CSE and constant materialisation | Hash-consing GVN (`pure_cse.rs`): exact for pure ops; greedy const policy (`add_imm` / load / `a + b` of live constants): none | `ConstChoice` N-way alternatives in CP-SAT; eliminable vbroadcasts (`cse_groups.rs`) | `alu-first` moved 23 of 35 load-engine constants on `path_flow90.json` and changed no cycle count without justification (CLAUDE.md, `--greedy-const-policy`); the `a + b` alternatives exist only in the greedy (section 3.1, class A) | n/a | Dominance filter on constant forms (`feat/const-alt-dominance`) to keep the alternative set small | GVN stays classical (exact, linear); the choice of form belongs to the solver |
| Strength reduction / peephole rewriting | Hand-written rules, trusted by review | SMT-proved rules (Z3 identities in `verification/rewrites.py`, Alive-style); superoptimisation (Souper: verified from abstract; STOKE: from memory); equality saturation (egg: verified from abstract) | Every rewrite here (R1-R39) is a hand-found rule with a Z3 proof; none was found by a synthesizer; "RESEARCH-SYNTH" ladder rungs (hand-modelled forms + CP-SAT) do not count as compiler wins (reduced_ladder.py) | Z3 proof of one rule: seconds; one whole-program equivalence (R18 first-pass at 16 rounds) gave no verdict after 17 minutes (TRANSFORM_PIPELINE_AS_BUILT.md) | Class proofs parametric in sizes, so one proof covers every instance (coordinator rule, not in the repo: Z3's job is "to prove dominance for a whole CLASS of problems ... so the fixing/pruning is applied without re-solving each time") | Hand rules: the source of alternatives; solver: the proof |
| Symmetry | Hand ordering (declared `sym_ord` / `sym_lex` rows, greedy `chain_rank`): no proof | Structural orbit detection + one anchor chain per orbit (`group_symmetry.rs`; soundness scope in D3) | At 4x64 (one seed, FEASIBLE): `none` 118, `checked` 126, `declared` 129 (CPSAT_CONFIG_ABLATION.md section 10). The unproved hand rows were the worst | Isomorphism check is polynomial; not measured at 16 rounds | n/a (this *is* preprocessing) | Hand ordering: none (replace it) |
| Lower bounds | Critical path, capacity floor, head/tail (`makespan_rows.rs`, Z3-proved): valid, weak | Time-indexed LP (GLOP), CP-SAT's own LP + cuts | LP 53 vs floor 46 (r3b64; certified by exact Farkas check, cpsat-bound-stage.md), 887 vs 881 (16 rounds; bucketed GLOP value, **not certified**); CP-SAT's internal bound 47 at r3b64, *weaker* than the LP and flat from dtime 5 to 60 | Exact TI LP: r6b64 (1,018 ops); bucketed form reaches 16 rounds in 7-10 minutes per horizon | Bucketing (still valid), fixed heads/tails | Classical bounds: cheap floors and sanity checks |

### 5.3 Unison as the dated reference point

Source status in this section and 5.4: "verified" means confirmed from a search result (abstract, publisher record, results page or snippet), not from reading the full text; nothing was fetched in full. Anything else is labelled from memory.

The user's framing: *"solvers have come a long way since unison"*. Unison is therefore the
baseline to measure against, not the state of the art.

| | Unison | Since then |
|---|---|---|
| Publications | TOPLAS 41(3) 2019 (verified from search: publisher record and arXiv 1804.02452, first posted 2018); the earlier CP 2012 and LCTES 2014 papers: from memory, as cited in GDM section 6.3 | |
| Problem | Integrated instruction scheduling + register allocation per function; evaluated on Hexagon V4 with MediaBench (verified, search snippet of arXiv 1804.02452). The allocation subproblems it covers (spilling, live-range splitting, coalescing, register packing), instruction choice among alternatives, and the other targets (ARM, MIPS) are **from memory, unverified** | |
| Solver | A decomposition-based solver written on Gecode, plus Chuffed (lazy clause generation) as an off-the-shelf solver (verified, search snippet of arXiv 1804.02452; solver versions not found) | CP-SAT: CP on a SAT core with lazy clause generation (Chuffed-inspired), a simplex LP relaxation of the linear part, presolve, cuts, reduced-cost fixing, and a parallel portfolio of complete, LNS and local-search workers (Perron, Didier, Gay, CP 2023, doi:10.4230/LIPIcs.CP.2023.3, abstract-level) |
| Reported scale | Optimal for functions up to 946 instructions under a fixed time limit; an earlier arXiv version: optimal up to 647, improved solutions up to 874 (verified, arXiv abstract via search; full text not read) | |
| Solve times | **Not verified**: the per-function time limit is in the paper, which was not read | |
| General-solver progress | | (Verified from the minizinc.org results pages via search summaries; pages not read in full.) MiniZinc Challenge: OR-Tools gold in Fixed, Free, Parallel and Open in 2018; Free / Parallel / Open in 2020; Fixed / Free in 2021; Fixed / Free / Parallel in 2022 and 2023; "OR-Tools CP-SAT" gold in all four in 2024 and Fixed / Free / Parallel (plus Local Search) in 2025 (minizinc.org results pages; 2019 not retrieved; entries before 2024 are labelled "OR-Tools", not "CP-SAT"). MIP (verified from abstract, arXiv 2206.09787): Koch, Berthold, Pedersen, Vanaret (EURO J. Comput. Optim. 10, 2022) estimate 2001-2020 speedups of about 50x algorithmic and 20x hardware for MILP, about 1,000x combined, with very high variance |

**The question, made testable.** At what instance size does a current solver prove optimality for
combined selection + scheduling + (scratch) allocation, compared with what Unison reported, and how
much of the remaining gap is closed by domain preprocessing with proofs (class proofs, pattern
libraries, instance preprocessing: levels 1-3 of the dominance frame) rather than by the solver?

| Instance | Ops | Scope of the model | Status | Source |
|---|---:|---|---|---|
| Unison, largest function proved optimal | 946 instructions | scheduling + full register allocation + instruction choice, general-purpose targets, one function | OPTIMAL (time limit not read) | TOPLAS 2019 abstract |
| Unison, earlier version | 647 proved, 874 improved | same | | arXiv 1804.02452 earlier version |
| Ours, r2b16 | 105 | scheduling + encoding choice (shift, select, constant) + scratch cumulative (count, not placement), VLIW with 5 engines | OPTIMAL (28) | cpsat-bound-diagnosis.md (branch `study/cpsat-bounds`) |
| Ours, 1-4 groups x 3-4 rounds | not reported | same, with the `checked` search restriction | OPTIMAL in 0.03-4.5 dtime | w1b prefix rungs (5.1) |
| Ours, r3b64 (8 groups x 3 rounds, cpsat-bench emission) | 431 | same | not proved: 55 / 47 (time-indexed LP root: 53) | cpsat-bound-diagnosis.md (branch `study/cpsat-bounds`) |
| Ours, 8 x 3 prefix rung (w1b emission) | not reported (3,374 variables) | same | not proved: 51 / 44 at 30 dtime | w1b prefix rungs (5.1) |
| Ours, r4b64 | 627 | same | not proved: 76 / 66 | cpsat-bound-diagnosis.md (branch `study/cpsat-bounds`) |
| Ours, 16 rounds | 13,347 | same | no improvement on the greedy start | CPSAT_MODEL_SIZES.md |

**Caveats (OBSERVATION).** The problems differ in ways that cut both directions. Unison's
instances are whole functions of general-purpose code with real register assignment, spilling and
control flow between blocks; ours are one straight-line kernel whose scratch is modelled as a
count, without placement (allocation is a post-pass), on a machine with 22 issue slots per cycle,
data-parallel structure, and massive symmetry (32 near-identical groups). Unison's instruction
counts and our op counts are not the same unit (a shifted vector op here is 8 scalar issues; a
SelectChoice is two forms). Per instruction, our model is denser (79,744 variables for 13,347
ops at 16 rounds), and the symmetric structure is what makes the bound weak: the proving range
stopped between 4 and 8 groups, not at a fixed op count.

**CONJECTURE.** Today's CP-SAT on our model proves at a *smaller* size than Unison reported (431
ops not proved vs 946 instructions proved), so the solver alone has not moved the cutoff on this
problem; the difference is the formulation (weak root: CP-SAT's internal bound 47 against a
time-indexed LP of 53 at r3b64) and symmetry, not solver age. The experiment that separates the two
is the proving-range experiment in 5.6 run with and without the level 1-3 preprocessing.

### 5.4 Literature on the cutoff itself

| Work | What it shows about the cutoff | Status |
|---|---|---|
| Wilken, Liu, Heffernan, PLDI 2000, doi:10.1145/349299.349318 | IP with graph transformations schedules basic blocks optimally in reasonable time, reported up to about 1,000 instructions | Abstract-level, verified by search; full text not read |
| Malik, McInnes, van Beek (ICTAI 2006; IJAIT 2007); Malik PhD thesis 2008 | CP scheduler for multiple-issue basic blocks; thesis abstract: optimal and "fast enough for production compilers", basic-block scheduling solved for 97.5% of SPEC 2000 blocks; scaling came from model and propagation improvements | Abstracts verified by search |
| Unison, Castañeda Lozano, Carlsson, Hjort Blindell, Schulte, TOPLAS 41(3) 2019, doi:10.1145/3332373 | Integrated CP allocation + scheduling solves functions optimally up to 946 instructions under a time limit (earlier version: 647 optimal, improved up to 874); beats sequential optimal phases by 0.7-7.2% | Abstract verified by search (arXiv 1804.02452); Table 4 via GDM section 6.3 |
| Goodwin and Wilken 1996 (0-1 IP global register allocation) | First practical combinatorial allocator; slower than heuristics; Appel and George's draft notes it can take hundreds of seconds on large procedures | Verified through a survey (arXiv 1409.7628) and the Appel-George draft; original not read |
| Appel and George, optimal spilling (ILP for spills, heuristic colouring) | Split the problem: solver where it pays (spilling), classical where it is fast (coalescing / colouring) | Draft verified; venue not confirmed |
| PBQP allocation (Scholz and Eckstein LCTES 2002; Hames and Scholz 2006), shipped in LLVM since 2.4 | A solver formulation in a production compiler, with a *heuristic* PBQP solver; on AArch64 17% slower compile, about 1% slower code than LLVM's greedy allocator (2014 LLVM dev meeting slides) | Verified by search (LLVM source header, slides) |
| Denali, PLDI 2002 | E-graph of axiom-equivalent forms + SAT for the cycle-level choice; optimal relative to the axioms; high running time | Verified (section 4.3) |
| egg (POPL 2021); Cranelift ægraph (EGRAPHS 2023 talk) | Equality saturation as a component; Cranelift ships an acyclic e-graph mid-end that replaced its separate GVN / LICM / rematerialisation passes, but does not run full saturation | Verified by search |
| Souper (Sasnauskas et al., arXiv 1711.04422) | SMT synthesis found ~7,900 LLVM optimisations; some were then implemented by hand: the solver as a *discovery* tool, classical code as the shipped form | Verified by search |
| Alive2 (PLDI 2021); Tristan and Leroy, POPL 2008 | Solver-backed translation validation of a classical pass (Alive2: LLVM; Tristan-Leroy: a Coq-verified validator for list and trace scheduling) instead of verifying the algorithm | Verified by search |
| What production compilers ship | Heuristic list scheduling and greedy / linear-scan allocation by default (LLVM, GCC); solvers appear as optional allocators (PBQP), e-graph mid-ends (Cranelift), offline rule discovery (Souper) and validation (Alive2) | From memory except the cited items |

**CONJECTURE (the pattern in the literature).** Solvers entered production compilers in three
roles before the fourth: (1) certifier / validator (Alive2, translation validation), (2) offline
discoverer of rules (Souper), (3) representation for alternatives (e-graphs), and only rarely
(4) the online optimiser of a whole phase (PBQP, optional). Exact online scheduling and allocation
stayed in research (Unison, Wilken, van Beek) because of compile-time budgets measured in
milliseconds per function, a constraint this project does not have.

### 5.5 The claim

- **Supported (OBSERVATION, scoped to this repository):** for this machine and kernel, a solver is
  already the better *component* for (a) lower bounds (the certified LP bound beats the reported
  classical floors at r3b64; the higher LP values at r4b64 and 16 rounds are uncertified),
  (b) encoding choice at the plan level (every incumbent's plan came from CP-SAT Stage 1),
  (c) rule correctness (Z3 class proofs), and (d) scheduling up to 4 groups: optima for the measured models that
  match or beat the 880 / 864 / 865 slices at 1 and 4 groups x 3-4 rounds (recorded in the
  reduced ladder), r2b16 proved, 118 vs 143 at 4x64.
- **Not supported:** that a solver is the better *whole-program scheduler* at the benchmark size.
  No 16-round solve has beaten its greedy start, and from 8 groups (431 ops at r3b64) the model
  does not prove optima: a smaller proving range than Unison reported in 2019 for a different
  problem. Nor that solver progress since Unison is what closes our gap: the measured gap is
  formulation (bound) and symmetry.
- **CONJECTURE (what we expect, and why the cutoff should move):** with certified dominance and symmetry,
  the time-indexed root (#319, merged), and decomposition into sub-programs with offers (section 4), the
  solver's proving range extends from ~100 ops to the windows the decomposition hands it, and the
  list scheduler's role shrinks to warm start and horizon. That is the claim to test, not to assert.

### 5.6 Experiments that would settle it (smallest rung first)

| Problem | Smallest experiment | Settles |
|---|---|---|
| Scheduling | Proving range: dtime-to-OPTIMAL for 1, 2, 4, 6, 8 groups x 3 rounds (prefix rungs), open model, with and without (a) `checked` symmetry, (b) D1 rows, (c) the time-indexed floor (#319, `--cpsat-bound-stage`); same CP-SAT version and portfolio | Where proving stops, and how each preprocessing change affects the result for its model; the row to put beside Unison's 946 |
| Scheduling | Same 4x64 instance: greedy, greedy + justify 10, CP-SAT (same dtime, 3 seeds) | Whether the 118 vs 143 gap is stable across seeds |
| Encoding choice | One rule as an alternative group (migration step 2) on r3b64: superset test, then CP-SAT optimum with and without the group | Whether solver choice per site beats the flag on a provable instance |
| Allocation | r2b16 with addresses in the model (placement rows) vs post-pass: same optimum? | Whether integrated allocation changes optima at all on this machine |
| Constants | r3b64 with the `a + b` forms as `ConstChoice` alternatives (after the dominance filter) | Whether the greedy-only alternative is worth model size |
| Peephole | Run a bounded synthesizer on the hash-tail fragment (`hash-tail/fragment` rung) and compare to R28 | Whether a solver finds a rule we did not |
| Symmetry | `none` / `checked` / `declared` at r3b64 to OPTIMAL, dtime to proof | How symmetry rows affect solve time and the resulting model bounds (the 4x64 comparison is FEASIBLE-only, one seed) |
| Bounds | TI LP vs CP-SAT internal bound at each rung of the proving-range experiment | Whether the bound or the search is what fails first |

## 6. Migration path

Each step is one PR, moves one leak behind an interface, and keeps default output identical:
`scripts/cpsat_model_identity.py record/compare` on the matrix, pinned kernels
(`tests/test_justify_on_best_pin.py`, ci-only) unchanged, `./scripts/test.sh proofs` green. Ordered
by value for the current work: the small-reference ladder, alternative groups (#327), the
sub-program entry point (`feat/subprogram-schedule`), and Stage 1 literals.

| # | Step | Moves | Why now | Identity check |
|---|---|---|---|---|
| 1 | **One `Machine` everywhere.** Greedy `SlotTracker` and justify read `MachineConfig` (and VLEN); Python reads a JSON dump of it. | S1 leak (`ssa_greedy/mod.rs:566`, `justify.rs:48`) | Ladder rungs on other widths, and CP-SAT toy-machine tests, need a hint built for the same machine; sub-program solves on fragments need it | Model and kernel identity on the default machine; new test: greedy on a 1-VALU machine never exceeds 1 |
| 2 | **Alternative groups as the offer type.** Land #327; then express one existing rule (R16 `reassociate-gather-xor`) as `Rule::alternatives -> AltGroup` behind a switch, so the solver chooses per site | S3 commitment (P3) | The user's ruling: features are CP-SAT alternatives, not flags. #327 is the mechanism; one real rule proves the interface | Switch off: identical. Switch on: superset test (control's solution fixed in the new model, feasible at the same makespan) |
| 3 | **Region ids owned by the instance.** `MemLocation.region: RegionId`; the benchmark's `MemRegion` becomes a table in `memory_contract/benchmark.rs`; `RegionMap` maps ids to names | S2/S10 leak (`types.rs:1546`) | Completes the user-approved model split; ladder fragments (`FragmentMemory`) can then share it (EXECUTION_CONTRACT.md "Relation") | Memory edges byte-identical (`mem_deps` dump on the matrix) |
| 4 | **Typed phase record on the sub-program entry point.** `subprogram.rs` returns `Outcome { status, bound, restrictions_used, hint_source }` and takes `Offer` (open groups, removals with certificates); restrictions (ALAP cap, declared rows) are listed in every report | S4/S7 (P8) | The sub-program path is where class A/B verdicts are computed; it must say which restrictions were on | Output unchanged; reports gain fields |
| 5 | **Verification takes the instance's layout.** `ssa_equivalence.Layout` and `kernel_dataflow`'s end-of-memory from `ProblemInstance.ranges` | S9 leak | Ladder fragments with their own memory need replay and equivalence | Same verdicts on the pinned kernels and the equivalence tests |
| 6 | **`Certificate` on removals in the CP-SAT builder.** ALAP cap, horizon, declared and checked symmetry, energetic bounds each register a removal and its justification status; the solver log and scheduler JSON print the list | S4 | "OPTIMAL for the restricted model" becomes mechanical; DOMINANCE_PRUNING.md's catalogue becomes code | Model identity (bookkeeping only) |
| 7 | **Stage 1 emits an offer.** `solver/count_bounds` Stage 1 writes its residual (open counts per cohort, folded exclusions with certificates, `M`, `U`) as the JSON the sub-program / alt-group path reads, instead of one plan | S6 (P1) | Stage 1 literals: the residual becomes CP-SAT choice literals rather than a fixed plan | Default build path unchanged (new path behind a flag) |
| 8 | **Split the list scheduler.** `list_sched/` (generic, `Priority` + `PressurePolicy` traits, justification without packet code) and an instance policy module; move `a + b` constant derivation into the model as `ConstChoice` alternatives (class A debt) under `feat/const-alt-dominance`'s filter | S7 leak, greedy-only alternative | Last: it is the largest and pays only once the greedy is purely a hint provider | Greedy schedules identical on the pinned configurations |

Not proposed: renaming `tick_tock_ssa`, splitting `ProblemSpec` wholesale, or rewriting the
emitter. `ProblemSpec`'s 45 switches shrink by themselves as steps 2 and 7 turn flags into offered
alternatives; each switch that becomes an alternative stays as an ablation flag (user ruling
relayed in the coordinator's rules, not in the repo: "It is good to have options for ablation but we should
not be picking options as optimization that should be left for cpsat").

## Sources

- [Denali: A Goal-directed Superoptimizer](https://people.csail.mit.edu/randall/papers/abstracts/denali.html) and [PLDI 2002 listing](https://bibtex.github.io/PLDI-2002-JoshiNR.html)
- [egg: Fast and Extensible Equality Saturation (arXiv 2004.03082)](https://arxiv.org/abs/2004.03082)
- [Alive2: Bounded Translation Validation for LLVM (PLDI 2021)](https://pldi21.sigplan.org/details/pldi-2021-papers/5/Alive2-Bounded-Translation-Validation-for-LLVM)
- [Sprecher, Kolisch, Drexl 1995 (EJOR record)](https://ideas.repec.org/a/eee/ejores/v80y1995i1p94-102.html)
- [Unison, arXiv 1804.02452](https://www.arxiv.org/abs/1804.02452) ([PDF](https://arxiv.org/pdf/1804.02452)); [survey, arXiv 1409.7628](https://arxiv.org/pdf/1409.7628)
- [Wilken, Liu, Heffernan, PLDI 2000](https://www.academia.edu/74643148/Optimal_instruction_scheduling_using_integer_programming)
- [Malik, McInnes, van Beek, ICTAI 2006](https://cs.uwaterloo.ca/~vanbeek/Publications/ictai06.pdf); [Malik thesis](https://uwspace.uwaterloo.ca/handle/10012/3612)
- [Appel and George, optimal spilling (draft)](https://www.cs.princeton.edu/~appel/papers/spill.pdf)
- [LLVM RegAllocPBQP.cpp](https://llvm.org/docs/doxygen/RegAllocPBQP_8cpp_source.html); [PBQP update and in the wild (2014)](https://LLVM.org/devmtg/2014-10/Slides/PBQP-update-and-in-the-wild.pdf)
- [Cranelift ægraphs, EGRAPHS 2023](https://pldi23.sigplan.org/details/egraphs-2023-papers/2/-graphs-Acyclic-E-graphs-for-Efficient-Optimization-in-a-Production-Compiler)
- [Souper, arXiv 1711.04422](https://arxiv.org/abs/1711.04422)
- [Tristan and Leroy, POPL 2008](https://hal.archives-ouvertes.fr/inria-00289540)
- [The CP-SAT-LP Solver, CP 2023](https://doi.org/10.4230/LIPIcs.CP.2023.3)
- MiniZinc Challenge results: [2018](https://www.minizinc.org/challenge/2018/results/), [2020](https://www.minizinc.org/challenge/2020/results/), [2021](https://minizinc.org/challenge/2021/results), [2022](https://www.minizinc.org/challenge/2022/results/), [2023](https://minizinc.org/challenge/2023/results), [2024](https://www.minizinc.org/challenge/2024/results), [2025](https://minizinc.org/challenge/2025/results)
- [Koch et al., Progress in mathematical programming solvers 2001-2020, arXiv 2206.09787](https://arxiv.org/abs/2206.09787)
- Unison, Hjort Blindell, Kessler and Bednarski: as verified in [general_decomposition_method.md](research/general_decomposition_method.md) section 6.3.
