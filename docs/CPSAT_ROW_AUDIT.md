# Audit of the CP-SAT redundant and bound rows against what lowering emits (2026-12-01)

**Why.** Two "redundant" rows cut valid schedules: `capacity_load` (#297, N-way ConstChoices) and
`capacity_valu` (this PR, selects with a precomputed delta; the PROVED 897 on CHAINC v2 was infeasible
in the model). A redundant row is only safe if, for every op and every alternative, it charges at most
what the schedule actually uses. The source of truth is lowering (`kernel_builder/ssa_lower.rs`) and the
engine cumulatives built from the same alternatives (`model.rs` section 8); per-select VALU ops now
have one definition, `SsaOp::select_fma_valu_ops`.

**Rule.** Undercounting weakens a row (allowed); overcounting cuts schedules (a bug). Each row below
lists what it charges per op kind and alternative.

## Per-op demand (lowering, and the cumulatives)

| Op kind | Alternative | Lowering emits | Cumulative charges |
|---|---|---|---|
| vector op, not shiftable | — | 1 VALU | 1 VALU |
| vector op, shiftable | VALU / shifted | 1 VALU / 8 ALU (lanes, any cycles) | optional 1 VALU / 8 optional ALU |
| vbroadcast, eliminable | kept / eliminated | 1 VALU / none | optional 1 VALU (presence = not eliminated) |
| SelectChoice | vselect | 1 FLOW | optional 1 FLOW |
| SelectChoice | multiply-add, `delta_vreg` set | 1 VALU (multiply_add) | optional 1 VALU |
| SelectChoice | multiply-add, CSE consumer | 1 VALU + the group's shared SUB (1 VALU per active group) | optional 1 VALU + 1 per active group |
| SelectChoice | multiply-add, otherwise | 2 VALU (sub, multiply_add) | optional 2 VALU |
| SelectChoice | multiply-add, no delta and no `sub_temp_vreg` (false value 0) | intended: 1 (`multiply_add(cond, true, 0)`); today's lowering expects a `sub_temp_vreg` and would panic | optional 2 VALU: **open**, an overcount if this form is ever taken; the rows charge 1 (safe) |
| ConstChoice | load / add_imm / ALU derivation | 1 LOAD / 1 FLOW / 1 ALU | optional intervals on each |
| scalar ALU, load, store, flow op | — | 1 slot | 1 slot |

## Rows

| Row (group) | Charges | Status |
|---|---|---|
| `capacity_valu` | `6M + s >= valu_count + select terms`; before: 2 per non-CSE select on the multiply-add path, and every vbroadcast in `valu_count` | **mismatch, fixed here**: per-select `select_fma_valu_ops`, minus the elimination literals (Z3 `T15-valu-row-delta-selects`; the old row `T15-valu-row-two-per-select` SAT) |
| capacity floor, VALU term (makespan domain LB) | `2z` without CSE; with CSE groups every select as a consumer; every vbroadcast | **mismatch, fixed here**: `min_valu_from_selects` (exhaustive subset test), `valu_count - eliminable vbroadcasts` (`T14-capacity-floor-delta-selects`) |
| `capacity_load`, floor load term, `makespan_ge_load_lb` (`redundant_linear_bounds`) | every ConstChoice in `load_count`, only binary AddImm literals subtracted | **mismatch, fixed in #297** (`T15-load-row-nway`, `T14-capacity-floor-nway`) |
| `capacity_alu` | `12M >= alu_count + 8s` | undercounts ALU-derived constants and shifted CSE SUBs: valid, weaker |
| `capacity_flow` | `M >= flow_base - z + y` (selects are FLOW ops in `flow_base`; `y` = binary AddImm) | N-way ConstChoices on add_imm not counted: valid, weaker |
| `makespan_ge_store_lb` | `ceil(stores / 2)` | match |
| floor ALU / flow / store terms | as the rows above | match or undercount |
| `conditional_makespan` | `M >= finish + 1` per op | duplicates `lin_max`: exact |
| `flow_cumulative` | capacity-1 cumulative over the FLOW intervals | duplicates `no_overlap_flow`: exact |
| makespan rows (`--cpsat-makespan-rows`, `makespan_rows.rs`) | constant row: cheapest encoding (selects, constants 0); literal rows: select FLOW `not fma`, ConstChoice per encoding literal, shift literals; eliminable vbroadcast 0 | match or undercount (Z3 MR1 to MR3). With a pending change to `makespan_rows.rs` (not in this PR): select `fma` 1 VALU and 8 joint lanes (never above the actual 1 or 2), ALU-derived constants 1 joint lane (MR1 to MR3 still UNSAT, MR4 negative check SAT) |
| declared symmetry rows (`sym_ord`, `sym_lex`, default) | ordering between groups | **not justified by a proven symmetry** (BUGS.md); an H restriction. `checked` (proved) or `none` for valid models |
| greedy ALAP cap (`greedy cycle + 15`, default) | domain restriction | H restriction, not a row |

Follow-ups (non-blocking): `capacity_valu` and `capacity_alu` hard-code 6 and 12 instead of `valu_cap` / `alu_cap` (right for this machine, wrong if the capacities change); the verbose binding diagnostic (`model.rs`, "Direct VALU") omits the vbroadcast-elimination term, so it can report a binding row that is not.

## Could the overcount have cut schedules in past whole-program CP-SAT runs?

Yes, where the emission has selects with a precomputed delta: the default `--cached-select standard`
emits its depth-1 selects with a delta (`ssa_emit.rs` `select_2way_with_delta`), and the 895 plan has 192
of 352 selects with one. The row charged one VALU op too many for each such select the solver put on the
multiply-add path; the VALU row is one aggregate inequality, so it bit only when VALU work was close to
`6M` after shifts, which is the regime of the best kernels (pooled arithmetic saturated). The greedy hint
satisfied it (the build reports the hint feasible), so it removed improving neighbours, not the start;
how much of "no whole-program CP-SAT run has improved on its greedy start" it explains is not measured.
`--cached-select bits` leaf selects are plain multiply_adds, not SelectChoices; its SelectChoices have no
delta (the r4b64 benchmark model: 32 selects, all two-op).

## Standing guard

`tests/test_cpsat_hint_complete.py` gains deep cases with delta selects on the multiply-add path
(`--greedy-select-overflow valu`) and split shifts, every redundant group enabled: the hint must be reported
feasible. ALU-derived constants are not covered: `--greedy-const-policy` is greedy-only and the CP-SAT hint
cannot name an ALU derivation, so no hint exercises the rows' ALU-derived terms (open). The exported benchmark models
(`~/.cache/anthropic-perf-eval/frontier/cpsat-bench`) and known-valid schedules (the 897 on CHAINC v2)
are checked with `scripts/check_cpsat_hint.py` (all variables fixed to the hint).
