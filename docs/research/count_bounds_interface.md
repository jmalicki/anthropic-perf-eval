# Choice-site interface for count bounds (producers' contract)

Status: draft v1 for the vertical slice `generate_ssa_kernel.py` -> Stage 1 bounds -> restricted
Stage 2 CP-SAT -> materialisation -> replay. Owner: the `feat/compiler-count-bounds` branch. The
instance format is checked by `solver/count_bounds/instance.py:check_format`; anything it rejects is
out of contract.

## 1. Site identity

- A site is one SSA op of one emitted program. Its key is `ssa:<id>`, where `<id>` is the op's id
  in `ssa_ops` of the scheduler output JSON (`generate_ssa_kernel.py --output-json`).
- Ids are stable for one emission: the same emission options and the same git sha give the same ids
  (determinism rule, CLAUDE.md). They are NOT stable across emission options. Every certificate
  therefore records the JSON's `git_sha`, its `run_options` and the instance's sha256, and a
  consumer must reject a certificate whose emission does not match.
- In an instance JSON, `sites[].id` is the decimal SSA id. `cohort_key` is the matcher's kind (for
  example `select_choice`), never a hand-chosen group.
- A compound producer key, such as lane B's select id + (round, group), maps to the single SSA id.
  Every SSA op already has its own id, distinct for each round and group. The compound part goes
  in the informational `kind`/`ext` fields; no model reads it.
- Every key at every level must be in the v1 whitelist (`instance.KEYS`), or `check_format`
  rejects the instance. A field the models silently dropped would leave `validate` and Stage 2
  looser than the producer's real problem.

## 2. Alternatives

- `sites[].alts`: `{encoding name: {ops, out}}`. `sites[].baseline` names the form the emitter
  produces when nothing is chosen (SelectChoice: `vselect`; ConstChoice: `load`). It is
  informational: no bound may prefer it.
- Every alternative a Stage 2 schedule of the target model can take MUST be listed. Leaving one
  out makes Stage 1 stop being a relaxation, and its bounds become unsound. If an alternative cannot
  be described, the producer must refuse the site (keep it out of the instance as a fixed op, or
  refuse the cut), never omit the alternative.
- Matched kinds today (`solver/count_bounds/from_ssa.py`):
  - `select_choice`: `vselect` = 1 FLOW op; `fma` = 1 VALU `multiply_add` (precomputed delta,
    `select_fma_vector_ops == 1`). Sites with 2 FMA ops (a SUB that a CSE group may share) are
    refused until the shared SUB is modelled.
  - `const_choice`: `load` = 1 LOAD op; `add_imm` = 1 FLOW op. The ALU-derived alternative is not
    modelled, so a full-program Stage 1 accepts ConstChoice sites only when the run fixes
    `--const-choice load|add_imm`. Otherwise the alternative would be missing (see above).

## 3. Per-alternative resources, ops, edges, latencies

- `ops[]`: `{id, engine, preds, release?, shiftable?, words?}`.
  - `engine`: one of `alu`, `valu`, `load`, `store`, `flow`, or `none` (a zero-slot timing point,
    used for pinned boundary readers).
  - `shiftable`: only on `valu` ops. Such an op takes 1 VALU slot or 8 ALU slots (60 lane slots per
    cycle in the arithmetic energy row).
  - `words`: scratch footprint (8 vector, 1 scalar, 0 for an op that produces no scratch value).
- The resource vector of an alternative is the sum over its ops. Stage 1 charges each op to its own
  engine; nothing is charged to the site's nominal engine.
- `preds`: op ids of the same alternative, `inputs` names, `setup` names, or `site:<id>` (the
  output of another site's chosen alternative). Every edge has latency 1. Shorter real latencies
  (an eliminable broadcast, latency 0) must be refused, because Stage 1 assumes at least 1.
- `out`: the op whose result the site's readers and dependent sites read.
- `readers[]`: ops that read `out` whatever the encoding, with optional `deadline` and `release`.

## 4. Pinned temporary-memory leases

An instance with a `PINNED` scope may declare
`pinned_windows: {name: {read_before, cover_after, layout_proof}}`. Each entry names
a fixed memory window with owner read and cover cycles. For pack-XOR this window is the
combined bank and sink footprint, including every possible conditional override target.
`layout_proof: "L"` is the caller's attestation that the combined footprint fits wholly within
one array under both header layouts. The instance checks the proof name. The caller must also
ensure that every pair of distinct named windows is disjoint, including bank-to-sink and
sink-to-sink aliases across sites, and that all other accesses during the owner epoch are
disjoint from the entire footprint. Sites sharing any leased word must use the same window
identity and its lease ordering. See `verification/temporary_memory.py` for the word-level
store/reload proof and its lease premises.

A leasing alternative declares `lease: {window, from, to}`. The `from` list names its first
stores, every store must transitively follow one of those stores or be a first store, and
`to` names a reload that depends on every store. The existing unit-latency edges separate
a default store from its override and separate all stores from the reload.

Stage 2 permits the first store in the owner read's cycle and requires the reload to precede the
cover. Two active leases of the same window are ordered so one reload issues at or before the
other lease's first store. Reads precede write commits within a bundle. The independent oracle
and validator check these same constraints. Stage 1 can ignore the leases because omitting them
only admits more schedules. Its certificate carries the pinned scope.

The pinned pack-XOR producer uses live-ins for the already-computed addresses. Replaying its
selection in the compiler requires traced physical windows and a materialiser that carries the
chosen lease and placement into lowering. Generic guard and explicit order fields are refused.

## 5. Shared setup

- `setup`: `{name: {engine, words, release, external_readers}}`. A setup op is present iff some
  chosen alternative reads it, or always with `external_readers`. Stage 1 keeps this per site
  (`y[s] = OR` of the site literals that read s). Cohort-level setup activation is unsound and must
  not be used (docs/research/count_bounds.md).

## 6. Scope and certificate

`bounds.derive` returns, and the scheduler JSON records under `run_options.count_bounds`:

| field | meaning |
|---|---|
| `instance`, `instance_sha256` | the instance the proofs are about |
| `U`, `U_source` | validated feasible incumbent of THIS instance (never a benchmark or remembered number) |
| `cutoff` | `makespan <= U`, inclusive: tied optima are kept |
| `relaxation` | which Stage 1 rows |
| `scope` | `SCOPED: ...` plus pins (windows: `PINNED boundary ...`) |
| `endpoints` | every min/max solve with its status; only OPTIMAL ones prove anything |
| `restrictions` | `fix_not {site: [enc]}`, `count_rows [{sites, enc, lo, hi}]` |
| `contradiction` | present if a proof contradicts the incumbent; then `restrictions` is empty |

## 7. Materialisation (implemented for SelectChoice)

A producer registers, per site kind, how a chosen or forbidden encoding reaches the emitter and
scheduler (`solver/count_bounds/producers.py`, `MATERIALISERS`). For the existing kinds, the
restrictions go into the Rust CP-SAT model as constraints on its own choice literals: forbidden or
forced encodings per SSA id, and count rows. This is the same way `forced_shifts` enters the
binding. Lowering, address assignment and replay are then the existing ones. The generator passes
the restrictions as `CpsatTuning.choice_restrictions` (`fix_not` per SSA id and
`count_rows`, encodings `vselect`/`fma`; any other site or encoding is an error). A new producer
must provide an equivalent per-site switch in the emitter and in the model's choice literals
before its sites can be folded. Until then its sites can be described (Stage 1) but not
restricted.

### Scope rules for restricting the scheduler

- A window certificate (PINNED boundary) never constrains the full-kernel model.
  `producers.to_scheduler` refuses it.
- The generator applies only full-program certificates produced by `--count-bounds` in the same
  invocation. It checks their recorded `model_options` (emission, choice modes, shift, scratch).
  Saved certificates lack a verified identity for the new emission. The `--choice-restrictions`
  CLI accepts explicitly manual constraints for oracle enumeration.
- The v1 cut for the scheduler refuses:
  - VALU->ALU shifting of any kind (per-lane cycles, split shifts, forced shifts): use
    `--valu-shift valu`;
  - vbroadcast elimination;
  - a free ConstChoice;
  - the 2-op FMA path;
  - memory edges.
- Restrictions with content need `--cpsat-symmetry-rows none`; Rust `CpsatTuning::validate` rejects
  the declared ordering rows together with any restriction.
- Fail-open: a refused cut, no U, a contradiction, an incumbent that does not replay, or a
  restricted solve that is not proved optimal each give the default kernel.

## 8. Producer needs refused in v1 (each says what v2 needs)

| Need (producer) | v1 | v2 needs |
|---|---|---|
| Latency-0 "not after" edge, same bundle allowed (lane A root reads; lane B WAR read-before-commit) | refused (unknown key) | per-edge preds `{op, lat: 0, kind: RAW/WAR/WAW}`; Stage 1 head/tail with latency 0; Stage 2 and validate allow the same cycle only for those edges; adversarial test where it binds |
| Latency 2 (the 2-op FMA path, no delta) | refused (the select is cut out) | a SUB shared per CSE group: a setup entry with one presence literal (R2), then the 2-op chain |
| Multi-op output without a join (lane A: 8 scalar XORs) | refused (`out` is one op) | `out: [ids]`, reader head = max + 1, per-op scratch lifetimes |
| Several output groups per site (lane A roots) | refused | `outputs: {name: {ops, readers}}`, `site:<id>/<name>` preds, a tail per group |
| Alternatives with different consumer sets | refused (readers are common to every alternative) | readers per alternative |
| Lease windows, two layouts, shared bank window | pinned owner cycles supported in Stage 2 (§4) | movable owner ops, traced background footprints, and materialising the window and placement |
| Nested choices (lane B trees) | refused | flattened alternatives or a nested site kind |
| Lowering through a transform (lane B `pack_select_bank`) | no materialiser | a materialiser whose output is proved by `verification/ssa_equivalence.py` |
| ConstChoice ALU-derive (preds on other live values, which extend their lifetimes) | refused (fix `--const-choice`) | the derive alternative with its operand preds |
| Hoisted or shared startup constants (p-loop) | expressible as `setup` (presence = OR of readers) | a materialiser that hoists or shares in the emitter |
| Pause placement (p-hash): a WHEN-choice with global effect | not expressible as a site | an op with a placement window in the schedule (pause as an op), not a site alternative |
| Split shifts, per-lane cycles, forced shifts | refused (`--valu-shift valu`) | Stage 1 lane rows that relax per-lane timing (60 lane slots per cycle already hold) |
| Eliminated broadcasts (latency 0) | refused | latency-0 edges (see the first row) |
| Memory edges | refused | memory edges with their latencies |
| Window boundary pins; scratch of values live across a window | window certificates only (PINNED); never applied to the kernel | a cut that models live-across values as background scratch blocks |
| Record-order literal (lane A; engine none, 0 words) | refused: a setup entry needs a slot engine | allow engine `none` for setup |
| Guard `cond01`, allocator offset-linked vregs (lane A) | refused | guard facts; linked-address constraints in Stage 2 scratch |
