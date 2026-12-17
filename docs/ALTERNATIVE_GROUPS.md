# Alternative groups in the CP-SAT model

Status: approved design (team-lead, 2026-12-01); step 1 implemented in `scheduler_rs/src/cpsat_scheduler/alt_groups.rs`.
It generalises #293 (vector-constant choice), which is the first instance.

## Construct

An **alternative group** G is a set of SSA ops that one choice replaces, plus K **implementations**
I_1..I_K. Each implementation is a small DAG of **implementation ops**. Each implementation op has:
- an engine;
- its operands, which are values outside G or other ops of the same implementation;
- its internal precedences, with latencies.

G has **outputs**: the values that ops outside G read. Every implementation defines every output, as
the result of one of its ops. G also has **inputs**: the values its implementations read, which may
differ between implementations.

#293's vector-constant choice fits this: K = 2 (Broadcast, Ones or Derive), one op per implementation,
and one output (the vector).

## Model (generalising #293's pieces)

| Piece | #293 today | General form |
|---|---|---|
| Choice literal | one Bool per site (`vc_alt_*`) | one-hot u_{G,k}, `sum_k u = 1` (or `= present_G` if the group itself is optional) |
| Ops | the site keeps its one issue var | each implementation op gets its own issue var and optional interval on its engine, present iff u_{G,k} (shifted ops excepted, see below) |
| Internal precedences | none | `issue(b) >= issue(a) + lat(a,b)`, enforced by u_{G,k} |
| Input precedences | root (Broadcast) / operands (Derive), each under its literal | `issue(op) >= visible(producer)` for each input an implementation op reads, enforced by u_{G,k} |
| Output visibility | the site's own issue var | `out_visible_G = visible(defining op of I_k)` under u_{G,k}; readers outside G wait on `out_visible_G` |
| Optional producers | scalar root whose only readers are sites: presence literal, encodings sum to presence, scratch interval optional | any op read only by G's implementations: `present >= u_{G,k}` for each k reading it, `present <= sum`; generalises to producers of several groups |
| Domains and static bounds | ASAP/ALAP, tightening, static paths on ops with the sites' edges removed | bounds on a relaxed graph: each output's ASAP is the min over implementations (an implementation's earliest is computed on its own DAG), and inputs get no successor edge into G |
| Capacity rows / floor | optional roots left out of the counts | an implementation op's demand counts only under its literal (min over k in the floor, never a sum); same rule as N-way ConstChoices (#297) |
| Scratch | reads of the root (on Broadcast) and of operands (on Derive) only under the literal; optional root interval | each implementation op's result is an optional value interval; reads of inputs under u_{G,k}; outputs as today |
| Hint | every site on Broadcast, every root present | the implementation the greedy built (k_0), all its ops at their greedy cycles; other implementations' ops get any cycle in their domain (absent intervals) |
| After the solve | `resolve()`: rewrite sites, drop absent roots; post-solve checks on the resolved view | `resolve()`: replace G's ops by the chosen implementation's ops (new op ids, VRegs from a reserved pool), drop absent producers; checks on the resolved view |

The solver indexes schedule constraints by the expanded program, which includes absent ops and
appends templates. When a builder resolves the chosen implementations, it translates precedence,
ordering and domain rows through the stable SSA op IDs. Rows referring to absent ops are dropped.
The exported rows, cycle assignments and bulk-move op list then use the same resolved order.

## Open points (W3 / cpsat-search)

1. **Where implementations come from.** The emitter or a transform attaches them, as `vector_const_alternatives`
   does today (`SsaOp::alternative_group: Option<GroupId>` plus a program-level table of implementations).
   W3: the select digit (2 FLOW | 1 FMA), D9 offset (3 FLOW + add | 3 VALU), affine (3 FLOW + FMA | 2 MA),
   two-op selects. Is each group's output set fixed, and are the inputs value-level (VRegs), not ops?

   *W3's group kinds.* Every kind has one fixed output (a vector VReg). Inputs are VRegs. Every op
   below is a vector op with latency 1 (visible the next cycle), so no implementation needs a non-unit
   latency; the only internal edges are ordinary RAW edges.

   | Kind (emitter / transform) | Inputs | Implementations (ops in order) | Ops per site, by alternative |
   |---|---|---|---|
   | Two-op select (SelectChoice without delta; today hand-coded) | cond, t, f | (1) `vselect(cond, t, f)`; (2) `d = t - f`, `fma(cond, d, f)` | FLOW 1 / VALU 2 |
   | One-op select (shared delta; chain bilinear step, D9 inner selects, R9 addend, affine inner selects) | cond, base, delta (true = base + delta) | (1) `vselect(cond, true, base)`; (2) `fma(cond, delta, base)` | FLOW 1 / VALU 1 |
   | Anchored digit 2b + b' (ssa_emit `[anchor]`, chain D5->D7) | b, b' (0/1 vectors) | (1) `h = vselect(b', 3, 2)`, `vselect(b, h, b')`; (2) `fma(b, 2, b')` | FLOW 2 / VALU 1 |
   | Chain D9 address p7 - 2b7 - b8 + K (continue_pointer) | b7, b8, p7 | (1) `x = vselect(b8, K-1, K)`, `y = vselect(b8, K-3, K-2)`, `o = vselect(b7, y, x)`, `p7 + o`; (2) `t = K - b8`, `h = fma(b7, -2, p7)`, `h + t` | FLOW 3 + VALU 1 / VALU 3 |
   | Affine packet address base + s (4 b0 + 2 b1 + b2) (affine-packet-address transform) | b0, b1, b2, base, s | (1) the transform's 3 vselects over shared offsets, then `fma(b2, s, prefix)`; (2) the original index form `fma(fma(b0, 2, b1), 2, b2)`, then `fma(path, s, base)` | FLOW 3 + VALU 1 / VALU 3 |

   *Optional producers.* The constant vectors (2, 3, K - j, the offsets and deltas) are read only by
   one implementation: optional producers, as #293's roots. The affine kind is harder: implementation
   (2) reads the mirrored-index chain (`n' = 2n + b` over the earlier rounds of the visit), which
   nothing else reads once the address uses (1). So presence must propagate along a chain of
   producers over several rounds: `present(op) >= present(reader)` for every reader in the chain.
   The general rule is the one in the table ("generalises to producers of several groups"); it must
   be transitive.

   *Shifted ops.* All the VALU ops above are shiftable today (sub, add, fma). The first version can
   forbid shifting inside implementations (point 3). That costs only the ALU fallback for a few ops
   per group.

   *Group-level costs for the joint rows.* Per group and alternative, the (FLOW, VALU) demand in the
   last column, so W2's joint bound and cpsat-bounds' rows read one table.
2. **SelectChoice and ConstChoice today.** These are hand-coded alternative groups. Fold them in later or
   leave them alone? Proposal: leave them as they are; the construct must reproduce their model byte-for-byte
   only if we migrate them (identity matrix).
3. **Shifted VALU ops inside an implementation.** Allowed? Proposal: no in the first version. An
   implementation op is not shiftable, which keeps lanes out of the construct.
4. **Model size and search (cpsat-search).** Each group adds sum_k |I_k| issue vars and optional intervals, plus one
   literal per implementation. At 16 rounds × 32 groups × ~4 select sites, that is ~2–3k extra intervals.

   *Size (measured basis).* The 16-round exports (cpsat-bench/r16-vc9-*, r16-all64, r16-chainc*) have 72–75k
   variables, 386–404k constraints, ~57k intervals; presolve ~35 s. ~500 groups × (K literals + 2–3 optional
   intervals + ~10 conditional rows) is +2–5k variables and +5–10k rows: under 5%. Size is not the constraint.
   Per-call cost is: at 16 rounds a 30-deterministic-time solve takes 4–26 min of wall time, and every LNS
   fragment copies the whole model, so add no per-alternative auxiliaries that are not needed (no
   tie-break/"chosen cycle" variables per alternative; one such variable already excluded the FMA path at a
   select's latest cycle, CPSAT_CONFIG_ABLATION.md 4.3).

   *Search (measured).* Choice literals are not flipped by search from a greedy hint: on all64 neither the
   portfolio (lns-only, 30 dtime) nor window/group LNS flipped one of 288 SelectChoices; from a hint that already
   had 40 on multiply-add, 2 flipped. Whatever the groups offer is reached through the hint and through stages
   or neighbourhoods that fix the split, not by branching. Hence two hard requirements:
   - **Complete hints.** Every implementation op of every alternative, chosen or not, gets a hinted issue
     cycle (absent ones: any cycle in domain, e.g. ASAP), and every literal is hinted. Partial hints ended
     UNKNOWN (no solution in 15–30 dtime) twice at 16 rounds when encodings were fixed or changed.
   - **Single source of costs.** Redundant rows (capacity_valu/load/alu, the capacity floor, makespan rows)
     must read each alternative's per-engine demand from the group table. Two overcounts came from rows that
     hard-code an alternative's cost: capacity_load (#297) and capacity_valu, which charges a 1-op (delta)
     SelectChoice as 2 VALU ops and cut W3's PROVED CHAINC v2 897 schedule (the only violated row;
     scripts/research/check_hint_rows.py).

   *Objections / risks.* (a) Static bounds on the relaxed graph (min over implementations) widen domains;
   measure the presolved bound and propagation, not just size. (b) Implementations with equal cost and shape
   are symmetric; break by a fixed order only with a proof. (c) Decision strategy: keep choice literals first
   (harmless), but do not expect it to fix the plateau.

   *Measurement.* With and without groups, same op graph and warm start, deterministic budgets: (1) model
   identity when no group is offered (scripts/cpsat_model_identity.py: byte-identical); (2) size before/after
   presolve (scripts/cpsat_model_sizes.py stats --presolve); (3) the log's hint line ("complete and is
   feasible"; else the violated rows from check_hint_rows.py); (4) time and deterministic time to the first
   solution and incumbents at 10/30 dtime (scripts/research/cpsat_plain.py --preset lns-only / no-lp, trajectory);
   (5) literal flips against the hint (scripts/research/count_flips.py). Small shapes first: r3b64 and r4b64
   with groups must reach the same OPTIMAL as without, at no more solver work; then r16-vc9-s9 and r16-all64.
5. **Symmetry and window probe.** Checked symmetry refuses offering ops (#293 does); the window probe solves
   no choices (#293: whole-kernel only). Keep both restrictions in the first version.

## Decisions merged from W5's outline and NW-B's answers

- **Representation: a side table.** The program carries `alternative_groups: Vec<Group>`. Each Group
  holds the op ids it replaces, its output VRegs, and K implementations. Each implementation is a list of
  template SsaOps with pre-reserved ids and VRegs, so `resolve()` only splices them in. #293's per-op
  offer stays as it is until the first multi-op group lands, and is then ported as K = 2 one-op groups.
- **Bounds valid for every alternative.** Compute sections 0–2 (ASAP/ALAP, energetic tightening,
  symmetry domains, static head/tail) with each group removed, as `Plan::relaxed_ops` does. Then set
  each output's ASAP to the minimum over implementations of that implementation's longest path from its
  inputs' ASAPs. Implementation ops take domains from their own DAG, between the inputs' ASAP and the
  readers' ALAP.
- **Capacity rows and floors use the minimum over implementations, never a sum.** They read each
  implementation's per-engine demand from the group table, as one source (cpsat-search; #297;
  capacity_valu).
- **The greedy picks per group.** This generalises today's select overflow (`valu`, `valu2`): take the
  cheaper implementation for the engines that are free this cycle, with slots, latency and live words per
  implementation. Its pick is k0 in the hint, and the hint must be complete (every literal and every
  implementation op).
- **Model identity.** With no group offered, or only single-implementation groups, the model is
  byte-identical (`scripts/cpsat_model_identity.py`).
- **Order of work.**
  1. The group table plus `resolve()`, with #293 unchanged.
  2. The one-op shared-delta select and the two-op select as the first groups: they replace nothing yet,
     they are only offered.
  3. The paired forms (digit, D9, affine), each behind its emitter option. These carry the
     `_select_choice_forms` code (gated today) into the construct.
  4. Port #293.
  Each step is small-shape first: r3b64 and r4b64 reach the same OPTIMAL at no more solver work, then
  the chain rungs at 1 and 4 groups, against the hand fragment.

## Fifth kind: eight scalar lanes ↔ one vector op (team-lead (b), W3's chain-cone rung)

**Case.** The hand fragment does one node-XOR round as ONE vector XOR, where the compiler emits 8 scalar ALU
XORs after the 8 scalar loads. On the chain cone at 1 group this is compiler 27 against hand 24, both OPTIMAL.

**Decision: no new group kind.** The existing shift literal is made bidirectional by changing what the
emitter writes, not the model.
- **The emitter writes the vector form.** Each round becomes `xor(v, node)`, where `node` is an assembled
  vector group: the 8 scalar loads write their lanes directly, through `fresh_vector_group`, which is
  already used by the scatter-load path.
- **The vector op is shiftable.** CP-SAT's shift literal then chooses between 1 VALU op at one cycle and
  8 ALU ops at their own lane cycles, each lane waiting only on its own load. The lane-precedence rows of
  shifted ops against decomposed producers already exist (element-wise dep map, section 5a/5b). Today's
  8-scalar form is the shifted branch, so no schedule is lost. The vector branch is the hand fragment's.
- **"Assembling the operand" costs nothing extra.** The loads land in the group's 8 contiguous words, and
  scratch models a write group as one 8-word value from its first lane write. The vector branch's only
  extra requirement is that all 8 lanes are visible before the one VALU issue. That is the precedence the
  literal already selects.

**Why not a group.** A group would duplicate the shift machinery: lanes, completion, split-shift lane hints
and the scratch start at the first lane. The shift literal is the one place that already models
"1 vector op ↔ 8 scalar ops".

**Restriction H5.** This only applies when every scalar lane op has the same opcode and one lane-aligned
operand per input (a true lane map). Irregular lane groups, for example ones mixing opcodes, need a real
group (out of scope for v1).

**Owner.** NW-B, as an emitter change after step 1, accepted on the chain-cone rung. W3 provides the op lists.
**Acceptance.** With the vector form emitted, CP-SAT reaches 24 on the chain cone, or the missing choice is
named.

## Restrictions in force (list them in results until removed)

- **H-shift:** no shifting inside a group implementation (v1).
- **H-sym:** checked symmetry refuses offering ops.
- **H-window:** the window probe solves no choices; offers are whole-kernel only.
- **H-uses:** group-defined values require direct SSA operands. The solver rejects uses through
  vector-group aliases, SelectChoice deltas, or liveness-only references.
- **H-CSE:** a solve that offers alternatives cannot also carry shared CSE groups. Their producer
  and consumer indices refer to the inline program.
- **H-encodings:** constant derivations and broadcast elimination use producers present in every
  implementation. Broadcasts with optional presence cannot also be eliminated.
- **H1 (#276):** at most two new header-lane derivations per constant.
- **H5:** the bidirectional shift only applies to true lane maps.

## What in #293 changes for this (NW-B)

Nothing blocks the generalisation. What moves:
- `vector_const_choice::Plan` becomes the first group kind.
- `Vars.alt` becomes a Vec per group.
- `conditional_reads` and `resolve_scratch_values` take (value, reader, literal) triples from any group.
- `apply_resolution` dispatches by group kind.

#293 ships as is (one-op implementations, same engine), and the refactor comes with the first W3 group.

## Let CP-SAT choose with `--greedy-alt-policy tag`

Use `tag` on a whole-kernel CP-SAT build. Greedy schedules the original SSA. The tag pass runs after section repair, barrier elision and hint capture so it sees the final operation IDs, lane dates and constant encodings. It offers groups before the existing solve. The greedy implementation is the hint for each group, and CP-SAT can change it while assigning slots, precedences and scratch lifetimes. Only the returned solution is resolved and lowered. There is no preliminary solve or floor scoring.

`kernel_builder/pipeline/passes/tag_alt_groups.rs` coordinates discovery for both Rust scheduling entry points. The pass offers the following choices in order, skipping incompatible sites.

- Shared constant recipes, including authenticated header lanes for literal broadcasts. The build must promise matching header words in its memory contract for a header-derived recipe.
- Boolean-select FMAs with shared deltas. The existing factored shallow option can also be requested.
- Add or subtract for a multiply-add with a proved unit coefficient.
- Equivalent loaded address fields and affine packet address computations. Earlier groups retain their inline operations when sites overlap.

A shared producer costs one issue when any chosen implementation needs it. An original broadcast can disappear when no selected consumer needs it. This does not turn on speculative scalar reads through `--enable-eliminate-vbroadcast`. The ordinary group presence and resolution code makes both decisions. A shared operand or a retiring broadcast does not add an independent group.

The default remains `off`. The whole-kernel mode excludes greedy-only builds, emit-only exports, subprograms, window probes, window contraction and certificate stages that assume fixed instructions. Automatic layout screening keeps the original greedy trials and enables tags on the selected CP-SAT build. In Python, `dict(stats["transform_sites"])` reports `tag-offers`, `tag-taken`, per-family offers and selections, `tag-shared-producers`, `tag-optional-broadcasts` and `tag-broadcasts-retired`.

### Matched 883-plan check

The [native driver](research/native-883-cpsat.md) used the recorded R3 address forms, graded execution, frame-preserving memory, split-shift hints, policy-only greedy bounds and the static floor. The control uses `--debug-ablation disable-pooled-issue`. The pooled runs use `--debug-ablation disable-launch-bound` to reproduce the earlier defaults. All runs used one worker, seed zero, interleaving and four deterministic units. The regression in `tests/test_greedy_alt_policy.py` supplies the tagged options.

| Policy | Bounds | Variables | Constraints | Deterministic units consumed | Cycles | Solver lower bound |
|---|---|---:|---:|---:|---:|---:|
| off | Control | 71,133 | 345,127 | 4.001090 | 883 | 880 |
| off | Pooled | 71,133 | 345,141 | 4.000686 | 883 | 881 |
| off | Default | 71,133 | 345,142 | 4.001673 | 883 | 882 |
| tag | Control | 77,064 | 361,524 | 4.000928 | 883 | 872 |
| tag | Pooled | 77,064 | 361,538 | 4.000828 | 883 | 879 |
| tag | Default | 77,064 | 361,539 | 4.001607 | 883 | 880 |

The 214 open groups were 124 Boolean selects, 2 constant recipes, 32 unit FMAs and 56 affine addresses. No loaded-address field matched. Three original broadcasts could retire. All six runs accepted the complete 883 hint and returned the same instruction digest. CP-SAT retained the inline form in every group. The default adds 15 constraints and no variables to each model. Neither model reached a proof of optimality at this budget.

On the reduced ten-select test in `boolean_select_fma.rs`, both arms start with identical greedy dates. The tagged solve selected all ten FMAs, shared one delta setup, retired the unused broadcast and reached a proved 9 cycles against 15 with fixed implementations. The test replays the lowered memory writes.

### Pricing startup and drain capacity

Eligible whole-kernel solves automatically use FLOW weight 4, one-cycle startup and drain windows, the terminal store proof and a three-cycle startup proof. This applies with or without structural groups. Use `--greedy-alt-policy tag` to offer the groups on the 883 plan. The tagging policy remains opt-in.

Use `--debug-ablation` for controlled comparisons. Repeat it to combine controls on an eligible solve. For example, `--debug-ablation disable-issue-flow --debug-ablation disable-makespan-floor` keeps arithmetic windows while removing mixed FLOW rows and the static floor.

| Value | Effect |
|---|---|
| `disable-launch-bound` | Skip the startup proof and its FLOW deadline. Keep pooled rows and the terminal store proof. |
| `disable-pooled-issue` | Remove pooled, terminal store and startup rows, retaining the original static floor. |
| `disable-makespan-floor` | Omit the original static floor only. |
| `disable-makespan-bounds` | Shorthand for `disable-makespan-floor` and `disable-pooled-issue`. |
| `disable-issue-windows` | Remove issue windows and the launch proof. Keep whole-calendar pooling. |
| `disable-issue-flow` | Remove mixed FLOW rows from both whole-calendar and windowed pooling. Use arithmetic pricing for the launch proof. |
| `disable-issue-windows-and-flow` | Shorthand for `disable-issue-windows` and `disable-issue-flow`. |

The schedule records these bounds choices in `run_options.cpsat_tuning.debug_ablation`. This is `null` by default, a string for a single name, or an array for combinations. Equivalent pairs use their historical shorthand. Repeating the same choice has no further effect.

The [pooled issue rows](research/joint-bias-model/native-pooling.md) count one unit per ALU issue, eight per VALU and the configured weight per FLOW. Each of the 56 address groups can exchange one VALU for two extra FLOW issues. Weight four gives both forms the same price once their shared setup is counted. The individual engine constraints still enforce the actual slot limits.

With window width `N`, the scheduler counts issues proved to lie in `[N, M)`, `[0, M−N)` and `[N, M−N)` for makespan `M`. It uses projected dependency paths and clock domains. Each interval retains its own presence literal. Shifted lanes count individually and the second issue of an FMA uses its own clock. Windows that could have negative length are skipped. A positive FLOW weight adds both a matching FLOW window and a version with the whole FLOW calendar, since FLOW can be busy before arithmetic operands are ready. The tuning flags `--cpsat-pooled-issue-flow-weight` and `--cpsat-pooled-issue-window` accept positive integers. The scheduler skips pooling for sections, window probes, issue calendars and separate vector-constant or literal-splat alternatives. Tagged constant groups are supported. If dependency paths cannot be established, only the whole-calendar pooled rows are used.

A successful terminal store proof also limits arithmetic in the last three cycles. Only issue intervals identified by that proof can use the two cycles preceding the final store tick in this inequality. Other charged arithmetic must finish earlier. On this graph the proof recovers 56 arithmetic slots of unavoidable idle capacity beyond the one-cycle drain row.

| Tagged model | Added constraints | Deterministic units consumed | Best cycles | Solver lower bound |
|---|---:|---:|---:|---:|
| Control | 0 | 4.000928 | 883 | 872 |
| FLOW weight 4 | 2 | 4.001661 | 883 | 876 |
| Weight 4 and width 3 | 11 | 4.001141 | 883 | 876 |
| Weight 4 and width 1 | 11 | 4.001488 | 883 | 878 |
| Weight 4, width 1 and terminal store proof | 14 | 4.000828 | 883 | 879 |
| Default with startup proof | 15 | 4.001607 | 883 | 880 |

These runs used the tagged plan above with zero gap tolerance, one interleaved worker, seed zero and a four-unit deterministic limit. All were feasible with 77,064 variables and all 214 groups open. Removing the added rows from each export reproduced the control protobuf byte for byte. All returned the same 883-cycle kernel, which passed dataflow verification for both header layouts and strict upstream checks. The width-three rows leave more work outside their compulsory intervals. The startup proof reduces the remaining gap from four cycles to three. In the reduced ten-select test, width one and weight four preserve the proved nine-cycle optimum and all ten FMA selections.

### Proving startup and FLOW capacity together

After a successful terminal store proof, the scheduler can solve a small relaxation of the first three ticks. Each feasible source schedule supplies a consistent assignment to the copied choice literals, clock thresholds and per-tick issue indicators. This preserves competition for early LOAD slots and the dependencies they impose on arithmetic. The relaxation drops other constraints, so its minimum can underestimate the compulsory work.

For the 883 plan, let `W` count selected arithmetic with at least three ticks of tail or covered by the terminal store proof. Let `E` count the same issues in ticks 0 through 2. Let `F` count FLOW issues with at least ten ticks of proved tail. An optional FLOW producer can qualify through its readers only if its presence requires a reader and every possible reader proves the necessary dependency and tail. With makespan `M`, the two capacity inequalities are

```text
W - E <= 60 (M - 6) + 64
F     <= M - 10
```

The middle ticks supply 60 arithmetic units each. The terminal proof allows at most 64 across the last three ticks. The implementation derives these quantities from the machine and graph. Without groups, minimizing `W - E` gave 52,581 and the bound `ceil((52581 + 296) / 60) = 882`. With groups, minimizing `W - E + 4 F` gave 55,952 and `ceil((55952 + 336) / 64) = 880`. The choices are shared between work and startup credit. Only the resulting inequality on makespan enters the main model.

The proof uses one worker and at most 0.2 deterministic units of budget, capped at 10% of a specified deterministic limit. These runs spent 0.039756 and 0.045276 respectively, included in the totals above. The main search receives the remaining budget. An unsupported graph, insufficient budget, incomplete proof or non-improving bound leaves the pooled model intact. Export-only builds include the proof and skip the main search. Use matching budgets and debug flags for byte-checked replay.

## Greedy-only resolution (`--greedy-alt-policy`)

A greedy-only build used to offer no groups, so it always scheduled implementation 0. `kernel_builder/pipeline/passes/resolve_alt_groups.rs` lets it choose once, before the greedy runs. It offers groups, picks one implementation per group, and rewrites the program with `unplaced_resolution` (absent producers computed to a fixpoint), `resolve` and `install_resolved`. The greedy then schedules an ordinary program; the greedy core is unchanged. The controls below are greedy-only. Use `tag` to leave the choices open for CP-SAT. The default is `off`.

| Policy | Choice |
| --- | --- |
| `off` (default) | nothing offered |
| `first` | implementation 0 everywhere; the program comes back unchanged |
| `floor` | group by group, the implementation with the lowest capacity floor of the emission (pooled arithmetic lanes, LOAD, FLOW, STORE); ties keep implementation 0 |
| `last` | every group's last implementation (ablation; exercises the resolution path end to end) |

Offered today, in this order:
- **Constant recipes:** `constant_materialization`, the shared constant-DAG form, available with the `cpsat` feature even in greedy builds. Header broadcasts require `pre=header-matches-shape` in the memory contract and a match to this build. Only words 0 through 3 can be constants. The plain frame-preserving contract still allows the other recipes. The available implementations include `add_imm(zero, w)`, `const w`, a broadcast header lane, or one op on known constant words. Covered by R42, R30, R21 and R25.
- **Boolean-select FMAs:** `boolean_select_fma`, single deltas. Covered by R24 and R4, plus the delta step: a wrapping u32 difference of affine offsets, taken from a proved scalar, as `zero - x`, or by `const`.

Not offered, because no class lemma covers their implementations: `semantic_splat`, `resident_scalar_const`. A later source plugs in by appending its groups in `resolve_alt_groups::offer` and naming its lemma.

Each source is checked end to end on its own Rust test fixture (`assert_each_implementation_preserves_memory`). Each group is resolved to each of its implementations in turn, and the interpreted memory before and after must agree. On the constant fixtures this includes `absolute-flow`, `literal-load`, `header-broadcast`, direct, shared and earlier recipes, and a vector shift.

The `Floor` policy re-resolves the whole expansion for each implementation of each group, roughly groups × implementations × ops × fixpoint passes. That is seconds for hundreds of groups at 16 rounds; thousands would need an incremental floor.

`greedy_alt_policy` is always recorded in the scheduler JSON's run options, as `"off"` by default. The CLI also always passes it to the binding, whose default is `"off"`, so an older binding without the keyword fails loudly rather than silently ignoring it.

On the stage-1 883 plan (`tests/test_greedy_alt_policy.py`), 126 groups are offered: 2 constant-recipe and 124 select groups.
- `first` gives the recorded 883 byte for byte.
- `floor` takes none and gives the same 883. An FMA adds eight vector lanes, arithmetic lanes bind this emission's floor, and neither constant group lowers it.
- `last` takes all 126: 899 cycles, PROVED and PASSED.

Only 2 constant groups appear on this program. The non-shared form finds none: it synthesizes only through the shared form's users map, and the plan's remaining constants are shiftable VALU ops or ConstChoices. This source does not reproduce the window-lane gains of the physical header-materialization steps (`docs/research/packed-pooled-880`); `floor` takes neither group, and the arithmetic lanes are unchanged (52,655).
