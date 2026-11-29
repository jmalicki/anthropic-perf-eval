# Transform pipeline: what was built instead

Status: 2026-11-25. This note lists where the implementation departs from
[TRANSFORM_PIPELINE_DESIGN.md](TRANSFORM_PIPELINE_DESIGN.md),
[TRANSFORM_RULE_CATALOGUE.md](TRANSFORM_RULE_CATALOGUE.md) and
[BASELINE_TO_BEST_GAP.md](BASELINE_TO_BEST_GAP.md). Those three documents stay as written on
2026-11-24 (the design before implementation). Their rule numbers and coupling ids (C1-C18)
are frozen, because code comments cite them.

The implementation is the PR stack:

| PR | Branch | What it adds |
|---|---|---|
| #68 | `transform/region-tags` | Region tags on ops; merged into main |
| #71 | `transform/tree-access-costs` | Tree-access cost table derived by instantiation |
| #72 | `transform/apply-plan` | Applying a tree-access plan to the canonical program |
| #75 | `transform/hash-merge-rule` | Rule 3 |
| #77 | `transform/prune-values-rules` | Rules 5-7 and 9 |
| #80 | `transform/select-bits-mirrored-rules` | Rule 11 |
| #81 | `transform/mirror-index-rule` | Rule 8 |
| #70 | `ssa-equivalence-checker` | The SSA equivalence checker |
| #106 | `transform/critical-path-rules` | The critical-path rewrites R16 to R18 (not in the catalogue) |

As of 2026-11-26 (main at 0bc5324) all eight PRs are merged into main, not only #68.

## Where the transforms run

- **Design (section 1):** one `transform(program, spec)` between `build()` and
  `PipelineContext::new`.
- **Built:** `TransformPass` (`pipeline/passes/transform.rs`) is the first pass inside
  `run_greedy_pipeline` and `run_cpsat_pipeline` (`pipeline/mod.rs`; on
  main at 0bc5324, lines 293 and 362). It runs before
  `ComputeDependenciesPass`, on the program exactly as emitted.

## Tree access

- **Design:** tree access (rule 10) is found as sites in the canonical program.
- **Built:** its alternatives are instantiated by the emitter's own per-encoding builders
  (`instantiate_tree_access` in `transform/cost.rs`, #71). The emitter dispatches per
  encoding in `ssa_emit.rs` (dispatch ending around line 696 on main). A plan is applied to
  the canonical program by `apply_tree_access_plan` (#72).

## Selection

- **Design (section 4):** a stage-1 solver chooses one alternative per site, with the choice
  floor as the objective.
- **Built:** `--transform RULE` is an ordered list, and each rule rewrites every site it
  matches (`CompilerConfig::transforms`). No solver chooses per site. The strategy flags
  therefore remain, under a new name: `--transform hash-merge` stands for
  `--merge-hash-stages`, and so on.
- **Section 4's objective was found not to work as planned.** Stage-1 scores cannot rank
  plans near the optimum: the level-enumerated top-k search on `startup-and-stall-loop` (#83)
  found more than 100 plans that score at or below each best known plan.

## Evidence instead of a rewrite certificate

- **Design (section 6):** a replayable certificate of every rewrite.
- **Built:** no certificate exists. The evidence is:
  - parity tests: the rewritten program equals the flag emission op for op, after dead code
    elimination (`check_parity` in `transform/tests_index.rs`);
  - concrete interpreters: `transform/interp.rs`, and the full-memory one in
    `transform/tests_interp.rs`, compared against the reference kernel;
  - the separate SSA equivalence checker (`verification/ssa_equivalence.py`, #70);
  - `kernel_dataflow` PROVED and `--validate` PASSED on built kernels.

## Data model

- **Region:** `SsaOp::region` (a `RegionTag`, #68) instead of extending `VarSource`.
- **Rules:** the `Rule` trait (`transform/rule.rs`) has `propose` / `match_site` /
  `alternatives`, with a `Proposal` from tags or from ops alone, instead of
  matcher / precondition / builder.
- **Facts:** each fact names one of four sources (`FactSource`): `Structure`, `Program`,
  `Tag` and `Assumption`. The design had analysis, tags and assumptions. Assumptions are
  `values::Assumption` (`InitialIndicesZero`, `IndicesNotObserved`).

## Catalogue entries that turned out differently

- **Rules 8 (mirrored index) and 11 (`select_bit_source`).** The catalogue says
  "Peephole on raw SSA today: No".
  - Both were implemented as rewrites of the finished SSA: `transform/mirror_index.rs` (#81)
    and `transform/select_bits.rs` (#80).
  - The depths and bit paths they need come from bit-path forms proved on the ops (Pos/Zero
    forms, proof `R15-bit-path-steps`), not from the emitter's tags.
  - Rule 8 rewrites every index value or none.
- **Rule 7** is not a separate rule. It is the cascade of the prune-index rewrite
  (`transform/prune_index.rs`, #77).
- **The port order table** is the original plan. The order actually built:
  - tree access (#71, #72);
  - hash merge (#75);
  - prune-index and values-only (#77);
  - select-bits-path (#80);
  - mirror-index (#81).

## Critical-path rewrites (R16 to R18): rules outside the catalogue

The catalogue predates the critical-path rewrites (#91, docs/CRITICAL_PATH.md), which were
emitter options only. They are now also rules on finished SSA
(`transform/critical_path.rs`); the emitter options remain.

| `--transform` | Stands for | Match (on the ops) | Proof |
|---|---|---|---|
| `reassociate-gather-xor` | `--reassociate-gather-xor` | a vector XOR `val ^ x`, `x = node ^ K` read by it only, `node` a vector group written lane by lane by loads; `K` any vector | R16, `R16-gather-xor-reassociation-general` (added: any `K`, either operand order) |
| `index-early-final` | `--index-early-terms final` | a vector SUB `V - n`, `n = multiply_add(p, 2, b)`, every reader a store | R17 |
| `index-early-first-gather` | `--index-early-terms first-gather` | the above, and such a SUB that is a gather address (decomposed, every reader a load) when no gather address is computed from `p` | R17 |
| `select-xor-pushdown-first-pass` | `--select-xor-pushdown first-pass` | a vector XOR `val ^ s`, `s` a `SelectChoice` read by it only, round label at most the forest height | R18 |
| `select-xor-pushdown-all` | `--select-xor-pushdown all` | the same in every round | R18 |

- **Parity is exact.** For each rule, and for the three together in every order, the rewrite
  of the emission without the flags equals the emission with them op for op after dead code
  elimination (`transform/tests_critical_path.rs`): on the default emission (R16), mirrored
  and bit-driven emissions, and the two best-kernel configurations (merged hash, mirrored
  index, `flow90.json`, and `path_flow90.json` with path bits). Before dead code elimination
  only R16 is equal: with `--index-early-terms` the emitter still writes the last index
  update, which nothing reads, and the rewrite removes it.
- **Sites at 16 rounds** (path plan / index plan): R16 236 / 241; R17 final 32 / 32,
  first-gather 96 / 96 (32 final + 64); R18 first-pass 116 / 79, all 212 / 143.
- **The best kernels.** With `--transform reassociate-gather-xor --transform index-early-final
  --transform select-xor-pushdown-first-pass` in place of the three flags, the path and index
  configurations give the same SSA program and the same schedule, cycle for cycle (1,012 /
  1,014 and 1,033 / 1,035, greedy with `--greedy-justify 10`, PROVED and PASSED;
  `tests/test_transform_critical_path.py`, ci_only).
- **SSA equivalence checker** (`verification/ssa_equivalence.py`, transformed program against
  the emission without the rewrites, 16 rounds, batch 256, both plans): PROVED for
  `reassociate-gather-xor`, `index-early-final`, `index-early-first-gather`,
  `select-xor-pushdown-all`, and for R16 + R17 + R18-all together (2 to 4 s each).
  **`select-xor-pushdown-first-pass` at 16 rounds gave no verdict**: the run was stopped
  after 17 minutes (batch 256) and after 90 s (batch 8), in a Z3 query that does not return
  at the checker's timeout. The emitter's `--select-xor-pushdown first-pass` behaves the
  same (it is the same program), so this is a limit of the checker, present before this
  change; the cause was not found. At 12 rounds (no select round after the wrap) first-pass
  is PROVED. For the first-pass kernels the evidence is therefore: identical to the flag
  emission, `kernel_dataflow` PROVED and validation PASSED on the built kernels, and the
  interpreter tests.
- **No preconditions.** The three identities hold for every operand value, so the rules
  declare no assumption. The new select of R18 has the old select's condition.
- **Standard selection is not rewritten.** `--select-xor-pushdown` is an error with
  `--cached-select standard`. There the top `SelectChoice` is read by `sel ^ K` (the deferred
  constant folded into the node), and the round XOR reads that. `sel ^ K` has the shape of a
  site, but its other operand is a broadcast, not the round value; the rule rejects it, so it
  rewrites nothing on standard selection, like the flag.
- **Site choice, not semantics, uses a tag in one place.** `first-pass` reads the XOR's round
  label. Every matched site is valid whatever the label says; an unlabelled site is not
  rewritten. The other choices are structural: "final" is a SUB that only stores read, "first
  gather" is a gather address whose index was not used for a gather address a round earlier.
- **Applying a rule twice changes nothing more** (tested for the five rules on standard,
  bits and bits-flow selection). R18 leaves an XOR that is already an input of a select
  (otherwise a second application would push it another level down, doubling the XORs), and
  R17 recognises the early form of the previous round's address.
- **Sites are independent.** They are matched on the original program and applied together;
  a site that reads or edits an op an earlier accepted site removes or edits is rejected
  ("overlaps"), as are `x ^ x` shapes. A removed or dying op that is traced or kept live
  rejects its site, not the rule. The emitter writes none of these.

## BASELINE_TO_BEST_GAP.md

- **"Our best kernel is about 1,100 cycles" is dated.** The best since then is 1,012 cycles
  with path bits and 1,033 with index bits: greedy plus justification, #93.
- **Row C1's "emitter-only (flags)" no longer holds for rules 3, 5-9 and 11.** Those are
  transforms on finished SSA (#75, #77, #80, #81). The critical-path rewrites R16 to R18 are
  too (above).
