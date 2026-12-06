# CP-SAT model sizes on the benchmark kernel

**Measured 2026-12-01 at `eadfe8486ece79242c3f8976a23421ae83c1c8f1` (equal to `origin/main` at the time).** Instance: the 895-cycle native incumbent, plan [`stage1-graded-address-895-plan.json`](studies/stage1-graded-address-895-plan.json) (16 rounds, batch 256, height 10, graded contract, values only). No model below was solved: each was built, exported and presolved only. Reproduce with [`scripts/cpsat_model_sizes.py`](../scripts/cpsat_model_sizes.py) (commands at the end).

## Answer

| Stage | Model | Built on the 895 path? | Variables (Bool / int) | Constraints excl. intervals | Intervals | After presolve: variables / constraints incl. intervals |
|---|---|---|---:|---:|---:|---:|
| 1 | Access-count model (`emission_structure.solve_plan`, `main` phase) | Only when `refine --budget` > 0 or there is no seed | 111 (56 / 55) | 112 | 0 | 109 / 127 |
| 1 | Access-count model, tie-break phase (same model, objective changed) | Same | 111 (56 / 55) | 113 | 0 | 108 / 125 |
| 1 | R7 bank-site provider selection (`count_bounds.providers.solve` on the R7 projection) | Yes: the 895 replay command (`--provider-family r7-banks`) | 201 (136 / 65) | 229 | 0 | 6 / 6 |
| 2 | Whole-program scheduling model, warm start = the 895 greedy schedule (`--cpsat-greedy-bounds policy-only --cpsat-split-shift-hint`) | Not by default: the incumbent is greedy-only; this is the model a CP-SAT run on its plan builds | **79,744 (4,673 / 75,071)** | **343,045** | **57,624** | **79,028 / 274,843** |
| 2 | Whole-program scheduling model, default CP-SAT warm start (`--cpsat-greedy-bounds full`, a 912-cycle greedy) | Not by default | 79,744 (4,673 / 75,071) | 343,045 | 57,624 | 79,028 / 276,673 |
| 2 | Per-section repair model | **Not built**: the greedy peak (1,532 words) is within the 1,535-word budget, and with `--greedy-barriers none` the kernel is one section | — | — | — | — |
| 2 | Window probe, all-fixed check (every op pinned) | Only with `CPSAT_WINDOW_PROBE` | 75,485 (4,674 / 70,811) | 362,510 | 57,624 | 886 / 5,747 |
| 2 | Window probe, W = 50 at cycles [430, 480), encodings free, reduced model (2,664 of 13,347 ops) | Only with `CPSAT_WINDOW_PROBE` | 14,568 (895 / 13,673) | 66,378 | 10,749 | 4,348 / 13,778 |

"Bool" counts variables with domain inside [0, 1] (it includes one constant 0 that CP-SAT's log lists separately). "Constraints excl. intervals" counts every other constraint row; CP-SAT's own `PresolvedNumConstraints` (last column) includes intervals. Presolve ran on its own, one worker, no time limit, `stop_after_presolve`, with the pip OR-Tools 9.15.6755 (33.5 s wall for each whole-program model).

**Stage 1 is CP-SAT, but its models are tiny.** They choose counts and covers over a precomputed cost table or projection; they have no time index. The R7 model presolves to 6 variables because its phase-issue and live-word selection bounds (16 + 7 rows) fix almost every provider. The scheduling work lives entirely in Stage 2.

**The whole-program model barely shrinks in presolve** (79,744 to 79,028 variables), unlike a window, where pinning removes most of it (14,568 to 4,348).

## Stage 2 whole-program breakdown (895 warm start)

SSA ops scheduled: **13,347** (13,428 after the transforms, 81 removed by DCE; 19,563 lowered ops in the greedy schedule because 888 shifted vector ops become 8 scalar ops). 6,220 VALU ops (3,908 shiftable), 352 SelectChoice ops, 63 ConstChoice ops, 36,583 memory edges kept (2,722 memory ops). Critical path 216 cycles; horizon 13,347 (raised to the op count by `horizon_at_least_num_ops`).

Taken from CP-SAT's log summaries, not from the `stats` table: the "Before" column is the `Initial optimization model` summary in the Rust-side build log (`stage2`; OR-Tools from Homebrew `or-tools 9.15_17`, reported as v9.15.9999), and the "After" column the `Presolved optimization model` summary of the full presolve that `stats --presolve` runs with pip OR-Tools 9.15.6755 (the in-run presolve stops on the 0.01 budget). `stats` stores the latter per model under `presolved.by_type` in its `--json` output. The log command is under Reproduce.

| Constraint type | Before presolve | After presolve |
|---|---:|---:|
| `kLinear2` (precedence and memory edges, conditional precedence) | 313,248 (97,800 enforced) | 200,364 |
| `kLinear3` | 25,516 | 13,092 |
| `kLinear1` | 514 | 192 |
| `kLinearN` (capacity rows, objective links) | 12 (22,168 terms) | 2 |
| `kLinMax` (completion / makespan) | 3,588 | 3,556 |
| `kBoolOr` / `kExactlyOne` | 160 / 0 | 0 / 9 |
| `kInterval` | 57,624 (36,340 optional) | 57,622 |
| `kCumulative` (ALU, VALU, Load, Store, Flow, scratch) | 6 | 5 |
| `kNoOverlap` (Flow) | 1 (895 intervals) | 1 |

Variables before presolve: 4,672 Booleans, 75,065 integer, 7 constants; 54,346 primary.

Options that set the size (the defaults at measurement time, except for the warm start): `asap_alap_tightening=energetic`, `greedy_alap_slack=15`, `horizon_at_least_max_latency_path=true`, `horizon_at_least_num_ops=true`, `lane_model=free`, `symmetry_rows=declared` (232 ordering rows, 112 lex rows over 16 streams), `makespan_rows=none`, `makespan_interval=false`, `objective=makespan+tiebreak`, no disabled constraint groups. Reproducing these measurements requires explicitly setting `greedy_alap_slack=15` and `symmetry_rows=declared`. Workers (1) and the deterministic budget (0.01) do not change the model. The two warm starts give the same variables and rows; only domains, hints and the presolved `kLinear2` count differ.

With a 0.01 deterministic budget the in-run presolve stops early (79,188 variables, 278,587 constraints) and the solve returns UNKNOWN, so the build raises "CP-SAT scheduling failed" after the export; that is expected for a measurement run. The hint is complete and feasible (objective 8.95005792e11, makespan 895), and the window probe's all-fixed check proves the 895 schedule is a solution of the model (OPTIMAL, makespan 895).

## Historical figures (other emissions and formulations; not comparable as a reduction)

| Figure | Source | What it was |
|---|---|---|
| 109,240 variables, 584,831 constraints | [WINDOW_OPTIMALITY_PROBE.md](WINDOW_OPTIMALITY_PROBE.md) | Whole-program model of an older 16-round emission: 12,356 SSA ops, 1,399-cycle warm start. Today: 13,347 ops and 79,744 variables / 400,669 rows including intervals, so about 6.0 variables per op against 8.8 then. Not attributed: the model changed in between (#79, #84, #92 and later), and the emission is different. |
| 4,082 variables, 13,716 constraints after presolve | same | W = 50 reduced window on that emission. Today's W = 50 window: 4,348 / 13,778, about the same. |
| 96,924 / 97,002 variables, 224,140 / 224,494 constraints | [native-core-guided-retiming.md](studies/native-core-guided-retiming.md) | Research retiming assumption models (header 7 / 8), not the production scheduler. |
| 2,870 variables, 10,607 constraints | [ARCHITECTURE.md](ARCHITECTURE.md#measured-reduction-in-stage-2-model-size) | 32-site address slice pinned to the 902 schedule; a slice, not a feasible re-schedule. |

## Stage 1 models not built on this path

Each `refine` family flag builds its own small model only when asked: `--rewrites`, `--place`, `--packet-budget` / `--joint-packet-budget` / `--paired-packet-proposals`, `--tree-prefix-budget`, `--memory-budget`, `--bank-pointer-budget`, `--two-bit-budget`, `--packet-address-budget`, `--provider-family address|packet-records|record-groups` (also `providers.solve`), `--terminal-payload`. The research count-bound models in `solver/count_bounds/` (`stage1.py`, `stage2.py`, `boundary_choice.py`; [stage1-boundary-selection.md](research/stage1-boundary-selection.md)) are not on the production path. None of them was measured here; `capture` (below) measures any of them from its command.

## Inputs and digests

The access-count model uses refine's cached calibration `artifacts/emission_structure/costs_ba2942ffb60d.json` (sha256 `eacd30b8c79a…`, calibrated 2026-11-29; values-only tables are calibrated, `derive_table` does not cover them). Its size depends on the context and table, not on a seed. The R7 run used `--budget 1` (one proposal; the 895 command uses 4, which re-solves the same model with added no-good rows); it reproduced the 895 incumbent and the 912 all-scratch control, and its own report gives the same 201 variables / 229 constraints.

Exported models are not checked in. sha256:

| Model | sha256 |
|---|---|
| Stage 1 count, main | `f5b5f8567397c70552aca21d2d7de58ade2812816acb592035c4e8efbd409f09` |
| Stage 1 count, tie-break | `49cbb1a1b18c55b4b37ec0ecb1cf1fc1a609e72a9acb1c9edf375252def9527c` |
| Stage 1 R7 provider selection | `5ce82e61dc337f6df6f1bdf8be393c283367eb1b6ab50cdc93e42df2a9f15555` |
| Stage 2 whole, 895 warm start | `a0de64a9a096a2f0644b31665309f5582447fbaed6dd1f6ee9225be76ccc0015` |
| Stage 2 whole, default warm start | `cc8e4f0eff708259c3d304818fe3bab3f65409e5adfc021c200f275a343cc2e1` |
| Window probe, all-fixed check | `ee6dee7dcd8e2778cee6e085eb506205a0ae75fa451ca7044ddb5691f2683b97` |
| Window probe, W = 50 at 430 | `91361c5b256d6ddd8fd2ee0bcb67b6c96438a102264aa67e5839e86c0cfaa9d8` |

## Reproduce

```sh
./scripts/build_scheduler_rs.sh --release
P=docs/studies/stage1-graded-address-895-plan.json
O=$(mktemp -d)
# Stage 1
uv run python -m scripts.cpsat_model_sizes count-model --out $O/s1-count
uv run python -m scripts.cpsat_model_sizes capture --out $O/s1-r7 -- \
    scripts.research.r7_bank_choices --out $O/r7-run --budget 1          # about 4 minutes (builds)
# Stage 2 (seconds each; the build ends with "CP-SAT scheduling failed" after the export)
# --set takes KEY=JSON: these two start CP-SAT from the 895 greedy schedule.
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out $O/s2-whole \
    --set 'cpsat_greedy_bounds="policy-only"' --set cpsat_split_shift_hint=true
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out $O/s2-whole-default
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out $O/s2-window --window 50 --window-start 430 \
    --set 'cpsat_greedy_bounds="policy-only"' --set cpsat_split_shift_hint=true
# Constraint-type breakdown (the kLinear2/kLinear3 table): CP-SAT's own summaries in the stage2 log
uv run python -m scripts.cpsat_model_sizes stage2 --plan $P --out $O/s2-whole \
    --set 'cpsat_greedy_bounds="policy-only"' --set cpsat_split_shift_hint=true 2>&1 \
  | grep -E "^(Initial|Presolved) optimization model|^#Variables|^ *- .* Booleans|^#k"
# The "After" column: presolved.by_type in the --json output of stats --presolve below.
# Table (presolve about 35 s per whole-program model)
uv run python -m scripts.cpsat_model_sizes stats --presolve --markdown --json $O/sizes.json $O/s1-count $O/s1-r7 \
    $O/s2-whole $O/s2-whole-default $O/s2-window
```

`capture` runs any Python entry point and writes every model its spawned workers hand to `CpSolver.solve`; the pipeline already solves every Python model in a spawned worker because pip OR-Tools and `scheduler_rs` cannot share a process. Stage 2 models come from `CPSAT_EXPORT_MODEL_DIR`.
