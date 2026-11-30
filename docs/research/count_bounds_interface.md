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
  - `words`: scratch footprint (8 vector, 1 scalar).
- The resource vector of an alternative is the sum over its ops. Stage 1 charges each op to its own
  engine; nothing is charged to the site's nominal engine.
- `preds`: op ids of the same alternative, `inputs` names, `setup` names, or `site:<id>` (the
  output of another site's chosen alternative). Every edge has latency 1. Shorter real latencies
  (an eliminable broadcast, latency 0) must be refused, because Stage 1 assumes at least 1.
- `out`: the op whose result the site's readers and dependent sites read.
- `readers[]`: ops that read `out` whatever the encoding, with optional `deadline` and `release`.

## 4. Guard, lease and order facts

- Not modelled in v1. An ordering fact must be expressed as a pred edge (latency 1). A producer
  whose correctness needs a guard or a lease (a value that must stay unclobbered for a window, a
  pause that must be observable) must refuse until v2 adds those fields. `check_format` rejects
  unknown op keys `guard`, `lease`, `order`.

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

## 7. Materialisation

A producer registers, per site kind, how a chosen or forbidden encoding reaches the emitter and
scheduler (`solver/count_bounds/producers.py`, `MATERIALISERS`). For the existing kinds, the
restrictions go into the Rust CP-SAT model as constraints on its own choice literals: forbidden or
forced encodings per SSA id, and count rows. This is the same way `forced_shifts` enters the
binding. Lowering, address assignment and replay are then the existing ones. In practice they are written to the
scheduler as `--choice-restrictions` (`CpsatTuning.choice_restrictions`: `fix_not` per SSA id and
`count_rows`, encodings `vselect`/`fma`; any other site or encoding is an error). A new producer
must provide an equivalent per-site switch in the emitter and in the model's choice literals
before its sites can be folded. Until then its sites can be described (Stage 1) but not
restricted.
