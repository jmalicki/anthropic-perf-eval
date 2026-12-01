# CP-SAT primal search: diagnosis (December 2026)

Question (user, 2026-12-01): "CP-SAT should be finding optimums." At 16 rounds no
whole-program solve has improved on its greedy start, while the greedy itself swings between 891
and ~932 cycles on the same op graph depending on one stagger setting. This note asks why CP-SAT
does not find the better schedules (the primal side); the sibling study `cpsat-bounds` takes
lower bounds and proofs.

Tags: **[M]** measured (command given), **[P]** proved (argument or solver OPTIMAL/INFEASIBLE),
**[C]** conjectured. "Optimal for the restricted model" is written whenever a heuristic
restriction (ALAP cap, declared symmetry rows) is active.

Prior results not repeated here: docs/CPSAT_CONFIG_ABLATION.md (makespan-only objective helps;
nothing else moved the makespan at budget 20; the warm start dominates), section 10 of it
(`--cpsat-symmetry-rows none` beats `declared` by 8 to 17 cycles at 4 and 6 rounds / batch 64
with the makespan-only objective), docs/CPSAT_FEATURE_SURVEY.md (at 16 rounds the full-problem
workers spend the whole budget replaying the hint; the LNS ran 14 times), docs/WINDOW_OPTIMALITY_PROBE.md
and docs/STARTUP_WINDOW_PROBE.md (full-model rolling passes on the 1,012 / 1,033 kernels: every
window proved, 0 saved).

## 1. The 891 / 932 pair: what the collapse is

Same op graph (13,202 SSA ops; ids, opcodes and destinations identical), greedy settings differ
only in stagger (10 -> 891 cycles, 9 -> 932). Files:
`~/src/ape-wt/w2-int2/artifacts/integration_vc12/r16/CP+FOLD+HR+PI+R15-8+R4-8+VC/*.{stagger10,plan}.justify10.ssa.json`.

**[M]** Per 50-cycle bucket, both schedules fill the vector ALU completely (300 of 300 slots in
every full bucket). Both do the same work, 6,640 vector-op equivalents (VALU ops + scalar-ALU
lanes / 8). They differ only in how much of it runs on the scalar ALU:

| | cycles | VALU ops | scalar-ALU lanes | idle scalar-ALU lanes |
|---|---:|---:|---:|---:|
| stagger 10 | 891 | 5,321 | 10,553 | 339 |
| stagger 9 (collapsed) | 932 | 5,408 | 9,857 | 2,799 |

(2,799 - 339) / 8 / 7.5 = 41 cycles: the whole gap is idle scalar-ALU lanes, at cycles 50 to 250
(no shiftable op ready to fill them) and in the tail. The kernel is bound by the combined
VALU + ALU throughput (6 + 12/8 = 7.5 vector-op equivalents per cycle; 6,640 / 7.5 = 885.3), so
the schedule's quality is whether shiftable work is ready early enough to fill scalar lanes. That
is a global property of the start-up shape (which groups run ahead), not a local reordering, which
is consistent with full-model rolling windows finding nothing on the 1,012 kernels.

**[M] Where the idle lanes come from: the tail is a staircase.** `scripts/research/group_shape.py`
prints each group's first and last cycle. Groups start about the same in both (stagger 9 starts
the later groups slightly earlier), but they finish differently:

| group | 891: start, end | 932: start, end |
|---:|---|---|
| 24 | 464, 869 | 448, 853 |
| 27 | 547, 873 | 531, 881 |
| 29 | 600, 877 | 586, 903 |
| 31 | 655, 881 | 642, 922 |

In the 891 schedule groups 24 to 31 finish together (869 to 881). In the 932 one they finish 10
cycles apart (853 to 922), because the wavefront key keeps favouring earlier groups: the last
group takes 280 cycles from first to last op instead of 226. When only a few groups remain, the
work left is a latency chain and the scalar ALU idles. The fix is a global property (advance the
last groups earlier so all finish together); a window that keeps earlier cycles pinned can repair
only the part that lies inside the window.

## 2. Heuristic restrictions confine the model to the hint's neighbourhood

| Restriction | Status | Argument |
|---|---|---|
| Horizon `max(greedy makespan + 20, ...)` | **dominated [P]** | Every schedule longer than the greedy one is beaten by the greedy schedule, which is in the model. Removing the guard loses no optimum. |
| ALAP cap: latest cycle = greedy cycle + 15 | **heuristic** | Not a dominance argument. See 2.1. |
| `declared` symmetry rows (`sym_ord`, `sym_lex`) | **heuristic** (BUGS.md: not justified by a proven symmetry) | `checked` rows are proved (verification/group_symmetry.py). |
| Energetic ASAP/ALAP (`resource_bounds.rs`) | proved within the horizon (Z3 `RB*`) | But computed from the capped ALAP, so it inherits the cap. |

### 2.1 The cap built from one greedy point excludes the others [M]

`scripts/research/cap_superset_check.py HINT.ssa.json TARGET.ssa.json` (arithmetic, no solve):

| Hint (model built from) | Target | ops the cap excludes | slack needed to admit the target |
|---|---|---:|---:|
| stagger 9, 932 | stagger 10, 891 | 602 | 436 |
| load-key, 934 | stagger 10, 891 | 842 | 455 |
| stagger 8, 892 | stagger 10, 891 | 2,792 | 61 |
| VC9 recipe (13,203 ops): stagger 8, 932 | VC9 plan point (stagger 9), 891 | 731 | 444 |
| VC9: alu-key, 941 | VC9 plan point, 891 | 530 | 459 |

(VC12 rows: `artifacts/integration_vc12/...`, VC9 rows: `artifacts/integration_vc9b/...`, both in
`~/src/ape-wt/w2-int2`; the VC9 plan kernel is the frontier 891, `~/.cache/anthropic-perf-eval/frontier/891/VC9_plan_justify10.*`.)

From the collapsed 932 hint, the 891 schedule has 8,553 ops earlier, 692 at the same cycle and
3,957 later; 602 of the later ones are beyond the cap (413 of them setup ops with no group).
**So whole-program CP-SAT started from a collapsed greedy point cannot reach the 891 schedule:
the cap removes it.** Its "OPTIMAL" or bound would be for the restricted model.

(Remaining sections are filled in as the measurements land.)
