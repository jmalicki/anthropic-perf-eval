# Count relaxation, certified exclusion, exact residual: a general decomposition method

Status: reviewed by an independent reviewer (ppd-oracle), with no blocking findings. Citation status:
the reconciled table at the top of section 6.

Provenance: the theorem checks are vendored in [general_method_checks/](general_method_checks/) and
run from this commit. Some evidence (section 8) and some table entries come from unpublished
research branches of this repository; their commit ids and file names are given for provenance only.

The theory reconciles three background notes:

- [stage1_pareto_frontiers.md](stage1_pareto_frontiers.md) ("SPF", also "P" in section 4);
- [macro_micro_uncertainty.md](macro_micro_uncertainty.md) ("MMU", also "N");
- [pareto_bound_sets.md](pareto_bound_sets.md) ("PBS").

Inputs come from the PPD research lanes:

| Topic | Reviewer |
|---|---|
| Theorems | l4-presolve |
| Scheduling | l1-macro |
| Routing | l2-materialise |
| Compilers | ov-d-docs |
| Publishability and experiments | l6-checker |
| OBBT / presolve | rs-pareto |
| Multiobjective methods | rs-uncertainty |
| Compiler evidence | this lane, l5-experiment |

Prior art (section 6) marks a location VERIFIED only when the named reviewer read the primary text.

## 1. Problem class

The method applies to an optimisation problem with these parts:

- **Sites.** A set of sites. Each site picks exactly one **alternative** from a small set. Each
  alternative is a known bundle of work (operations, jobs or arcs) with known resource use.
- **Shared setup.** Some work is charged once if any chosen alternative needs it. The activation is an
  OR over readers, and can be forced on by outside readers.
- **Exact model.** Given the choices, an exact model places the chosen work: time, machines or
  vehicles, storage. Its optimum is the objective (makespan, cost).
- **Counts suffice for a useful bound.** Sites fall into **cohorts**, and how many sites of a cohort
  take each alternative is enough to state a non-trivial lower bound. Examples are resource energy,
  critical chains and setup charged once.
  - This is a *modelling assumption*. It fails when sites are not interchangeable: ppd-oracle's
    `adv_nonfungible` has equal counts but values 5 and 6 depending on placement.
  - Count intervals are only an outer box (row 14 / MMU T5): on ppd-oracle's `adv_correlated`, 6 of the
    9 box points are infeasible.

Three applications share this shape. For the compiler application, see the benchmark context at the
start of section 8: a published, verified score of 860 simulator (benchmark) cycles (per the project
maintainer, no link recorded here; neither the kernel nor the verification inspected here), and 880 as
the public reference kernel. Neither is a solver cutoff.

| | Sites | Alternatives | Shared setup | Exact model |
|---|---|---|---|---|
| Compiler | Instruction patterns, here the 32 address computations of a kernel | Equivalent instruction sequences | A broadcast constant | Cycle-level schedule with slot limits and register (scratch) allocation |
| Multi-mode RCPSP | Activities | Modes | None in the standard problem | Resource-constrained schedule; flexible job shop is the job-shop analogue (plain job shop has no mode choice) |
| Network design / routing | Demands or arcs | Routes or capacity modules | Opening a facility or arc | Routing or flow |

## 2. The method

**Terminology** (VERIFIED: Hoen, Oertel, Gleixner and Nordström, arXiv:2401.09277, sections 3 and 3.3,
read in the PDF by l1-macro):

> "Weak dual reductions preserve all optimal solutions... Strong dual reductions may remove also
> optimal solutions as long as at least one optimal solution is preserved."

In these terms:

- The count intervals at `<= U` used here are **weak** reductions.
- Dominance and symmetry breaking are **strong**.
- Gleixner et al. 2017, section 1.2 (VERIFIED by ppd-oracle, rs-pareto and rs-uncertainty), defines
  optimality-based reductions as keeping at least one optimum, and calls eq. (5) optimality-based.
- That eq. (5) with the non-strict cutoff `<= U` keeps every solution of cost `<= U` is *our
  inference*. It is immediate from the constraint, and SCIP 8, section 2.7, says the same of its
  eq. (10).

1. **Stage 1: a count relaxation.** Variables are counts per (cohort, alternative), setup activation
   bits and an objective variable `M`. There are no time, lane, vehicle or address variables. Every row
   must hold for the projection of every exact solution (R1), and `M` must be a lower bound on the exact
   objective (R2) (MMU section 3).
2. **Incumbent `U`.** `U` is the exact objective of a *checked feasible witness* in the same instance and
   units. A heuristic estimate is not a witness. A number from a different scope (for example a
   whole-program cost used for a sub-problem) is not a witness either.
   - **T2 (witnesses do not transfer upward).** A Stage 1 (relaxation) witness of value `z`
     certifies *nothing* about the exact problem until it is realised and validated.
     - Only a realised, checked witness gives an upper bound.
     - No witness ever gives an exclusion.
     - Source, MMU section 3: "**THEOREM T2 (witnesses do not transfer upward).** A macro witness with
       `g = z` does not imply a program with `f <= z`, nor any program with that interface value."
       Example 1: macro witness `ABBB` with `g = 3`, best program 4.
3. **OBBT at the cutoff.** For each count, minimise and maximise it over Stage 1 with `M <= U`. This is
   tie-preserving: solutions equal to `U` are kept.
   - An endpoint narrows the interval if it is OPTIMAL, or if it is a timed-out query's *proven* best
     bound (ppd-oracle N4).
   - Otherwise the eligibility bound is kept.
4. **Fold only proved exclusions.** Proved exclusions are a count at 0, a site whose alternatives are
   all excluded except one, and setup that no remaining alternative reads *and* that has no external
   readers. A setup with external readers stays forced on.
   - Every fold must be a set-equivalence on the solutions of cost `<= U` (row C2). Dropping a
     definitional row such as `y = OR(x)` is the counterexample. Folding means the exact model
   is built without them. Nothing heuristic is fixed.
5. **Stage 2: the exact model over the residual.** It is optionally split into branches whose union
   covers the residual. A coverage log records each branch as pruned (with its certificate), solved
   exactly, or open.
6. **Pareto frontiers instead of scalar ranking** wherever the final objective is not monotone in a
   single proxy. For example, max(arithmetic, FLOW) cannot be ranked by either coordinate alone
   (SPF section 5).

## 3. Hypotheses and assumptions

- **H1 (economy).** A Stage 1 with far fewer variables than the exact model certifies exclusions that
  shrink Stage 2 enough to pay for Stage 1. This is the hypothesis under test, not a claim.
- **H2 (witness availability).** A feasible witness with a competitive `U` can be obtained cheaply,
  for example from an existing heuristic or compiler.
- **A1 (relaxation direction, R1).** The projection of every exact solution is feasible in Stage 1.
  Pins, greedy caps and heuristic commitments violate this.
- **A2 (monotone objective, R2).** Stage 1's objective is at most the exact objective, in the same
  units.
  - A constant offset between units is allowed only if it is *proved* for the instance family.
  - In this repository the offset between model makespan and simulator cycles is a CONJECTURE
    (MMU section 3, condition 2). Our certificates therefore stay in instance-local schedule cycles.
- **A3 (same interface).** The projection is defined on every solution the exact model can produce.
- **A4 (scope).** Every certificate carries its scope: instance, pins, background. A pinned certificate
  never closes an unpinned branch (MMU T3).

## 4. Theorems

The table below is l4-presolve's research (3) table, reproduced verbatim apart from the path
shorthands. Its checks are vendored in [general_method_checks/](general_method_checks/), and both
re-run with 0 failed checks on this commit:

- [`general_checks.py`](general_method_checks/general_checks.py): non-compiler, exhaustive (G1-G6).
- [`formal_checks.py`](general_method_checks/formal_checks.py): compiler. It runs the real lane 2 and
  lane 4 code, vendored in [`ppd_models/`](general_method_checks/ppd_models/).

**Status values.**

- PROVED: proof given or checked; holds under the listed hypotheses.
- SCOPED: proved only within the stated scope.
- REFUTED: counterexample given.
- ERRATUM: a statement on main that is false, or missing a hypothesis, as written.

**Preserves.**

- ALL: all optimal solutions.
- ALL/G: all optima up to orbit, with regeneration.
- ONE: the optimal value plus one witness.

**Locations.**

- S = `general_method_checks/`.
- P = [stage1_pareto_frontiers.md](stage1_pareto_frontiers.md), at main 6d2ca310.
- N = [macro_micro_uncertainty.md](macro_micro_uncertainty.md), at main 6d2ca310.
- T = the PPD lane 1 theory note (unpublished research branch, last change de36a299).

**Setting.**

- Minimise `f` over a feasible set `X`. `pi: X -> Z` is the projection.
- A relaxation `(M, g)` has `pi(x) ∈ F_M` and `g(pi(x)) <= f(x)`.
- `U = f(x0)` for a verified feasible `x0`, and `X_U = {x : f(x) <= U}`.

| # | Statement | Preserves | Hypotheses | Status | Proof / counterexample | Where |
|---|---|---|---|---|---|---|
| C1 | Proved count intervals [lo,hi] of k over {g <= U} hold for every x in X_U | ALL | relaxation; U from a verified solution; <= U; endpoints OPTIMAL or INFEASIBLE | PROVED | g(pi(x)) <= f(x) <= U. Strict < U refuted by G1: P2‖Cmax, jobs {3,2,2,1}, empty at U = OPT | S/general_checks.py G1; P "Count intervals" |
| C2 | Folding proved exclusions keeps all optima of the branch | ALL | every fold is a set-equivalence on X_U ∩ B | PROVED iff equivalence; REFUTED otherwise | G2, facility location: folding y_F:=1 and dropping y_F=OR(x_cF) gives 8 vs exact 12. The compiler instance was caught in s2-fold synthetic tests (unpublished s2-fold branch, 3838e5dd) | S/general_checks.py G2 |
| C3 | Aggregate (count) dominance implies objective dominance | — | — | REFUTED | G3, project scheduling with a late material: makespan 4 vs 3. Compiler: witness (b); measured cabb weakly dominates aabb yet runs 898 vs 897 | S G3; formal C3; P 5.2, 11.6 |
| C4 | A cohort relaxation is valid with "n_{C,a} >= 1 => y_S if ANY member's a uses S" | — | — | REFUTED. Sound rule: n_{C,a} >= nonusers+1 => y_S (exhaustive, m <= 5) | G4, logistics: lb 6 vs exact 4. Compiler: ppd_models/l2_stage1.py:259; cohort OBBT gives n[a]=[0,0] where the optimum has n[a]=1; branch lb 13 vs exact 2. No recorded instance has a mixed cohort, so P example 2 stands | S G4; formal C4, C7 (the instance is built in formal_checks.py) |
| C5 | Pareto-only pruning on a non-exact Stage 1 keeps an optimum | ONE only if f is weakly monotone in the coordinates on every completion | monotonicity | REFUTED in general | G5, routing with a deadline: lateness 3 vs 0. Compiler: witness (b) | S G5; formal C3 |
| C6 | Symmetry breaking keeps all optima up to orbit | ALL/G | G an automorphism group of the EXACT problem; one consistent order; orbit regeneration | PROVED with hypotheses; REFUTED without | G6, parallel machines: lex keeps 1 of 2, orbit gives 2. Lex plus anti-lex leaves nothing. Assumed symmetry (unequal availability) gives 3 vs 2. Safe with <= U exclusions, not with strict ones | S G6; formal C2 |
| 1 | All-optima criterion: Q_le(R,U) UNSAT => every optimum has pi in R; iff when U = OPT | ALL (up to regeneration) | exact S, c, pi; validated U; <= U | PROVED | formal C1; P section 10 Part 3 | P first section |
| 2 | Strict query Q_lt | ONE (via the incumbent) | < U | PROVED | formal C1: at U = OPT keeps no optimal projection; at OPT+1 keeps all | P first section |
| 3 | Two-sided bounds: U(A) < L(B) excludes B | ALL | L valid over all completions; U(A) validated; same unit and scope | PROVED | P sketch, checked | P "Two-sided bounds" |
| 4 | Count-interval theorem (cost_M <= c, containment) | ALL | as C1 | PROVED | as C1 | P "Count intervals" |
| 5 | Count dominance does not imply cycles | — | — | PROVED | formal C3 | P 2.1 |
| 6 | Envelope dominance implies every realisation "dominates" (strict, 2.1) | — | — | ERRATUM (false as written) | Only weak dominance follows. Equal envelopes "dominate" each other, so a dominance pruner drops both (formal C6). Fix: "weakly dominates", and prune only strict dominance or keep one per tie class | P 2.2 |
| 7 | Epsilon transfers to the floor | floor only | floor = max_e ceil(d_e/cap_e) | PROVED (Z3 lemma, formal C7); ERRATUM (missing hypothesis) | A per-engine VALU floor is not a lower bound under VALU->ALU shifting; use pooled 8V+A | P 2.4 |
| 8 | Placement-wise substitution | ONE | conditions 1-5 per placement and time | PROVED (sketch checked) | Not ALL: drops B's optima | P 3 |
| 9 | Additive composition (no coupling, no shared charges) | vector front | strict per-site dominance | PROVED | converse refuted in P | P 4 |
| 10 | Weighted sums give supported points; epsilon-constraint exact in N+1 solves | vectors | bi-objective, integer | PROVED | formal C5: measured (eq, FLOW) points; no weight picks the 897 (848 vs segment 844); epsilon-constraint finds all-b, 897, P1 | P 6.1 |
| 11 | Ledger recall invariant | d-front, NOT objective optima | rules 1-3 | PROVED as stated | The "dominated" closure is C5's mechanism and can drop the objective optimum | P 6.2 |
| 12 | Reversal theorem | diagnostic | complete coordinates, scope, monotonicity | PROVED | P sketch | P 9 |
| 13 | T1 transfer: relaxation (R1) plus monotone objective (R2) | ALL at T | no pins | PROVED | C4 is an R1 violation | N 3 |
| 14 | T2-T5, D2 (witnesses, scoped transfer, mixed models, box). T2: a relaxation witness certifies nothing until realised and checked; see section 2, step 2 | — | as stated | PROVED | N sketches | N 1, 3 |
| 15 | T6(a) lex-leader | ONE per model; ALL/G with regeneration | automorphism of the model solved | PROVED; ERRATUM (missing hypothesis) | Must add "one consistent breaking per group": lex plus anti-lex lose the value (formal C2, G6) | N 3 T6 |
| 16 | T6(b-d) invariant properties; non-invariant facts and relaxation symmetries do not transfer | — | — | PROVED | N sketches | N 3 T6 |
| 17 | Thresholds: strict ceil(lb) >= U; tie-preserving ceil(lb) >= U+1 | strict ONE; tie ALL | valid lb; OPTIMAL/INFEASIBLE only | PROVED | formal C1 | T T1 |
| 18 | Relaxation rows R1a (60T >= 8V+A), R2 (chains), R3 (tail energy) | relaxation | rows implied by validity | PROVED; R1b and the base counts are SCOPED (S2) | R3 checked on 300 random DAGs, 0 violations (formal C7) | T T3 |
| 19 | OR-activation of shared setup, charged once | relaxation | site granularity | PROVED at site; NEEDS FIX for cohorts (add the C4 rule) | external-setup tail counterexample: l1_cex_ext_setup.json | T T4, "Setup ops in R2/R3" |
| 20 | Pinned results are scoped | — | — | PROVED | presolve CE1: pinned:902 excludes choices that 898/897 use | T T5, CE1 |
| 21 | Composition of a covering partition proves optimality | ALL (tie-preserving) / value (strict) | cover; verified U; leaves PRUNED or SOLVED_EXACT without extra pins | PROVED | T sketch | T T6 |
| 22 | Timeouts and priority: FEASIBLE/UNKNOWN are not proofs; priority only orders | — | — | PROVED | T sketches | T T7, T8 |

**Additional verified facts, outside the table.**

- **SCOPED (OR-Tools 9.15.6755):** default CP-SAT presolve fixings are not "true in every solution".
  Dual reductions keep one optimum only. Source: MMU section 3, with its snippet.

**The compiler instance of C4** (row C4 above):

- **CE1: setup activation aggregated over a cohort.** Verified by cb-review (production reviewer) and
  reproduced with the script
  [`general_method_checks/adv_setup.py`](general_method_checks/adv_setup.py).
  - Setup: two sites in one cohort. A shared setup with release 10 is read only by site 1's
    alternative `a`.
  - The exact unique optimum is 2, at `{s1: b, s2: a}`.
  - A cohort-level Stage 1 activates the setup when *any* member takes `a`. Its OBBT at `U = 2` "proves"
    `n[C][a] = [0, 0]`. The site-level Stage 1 gives `[1, 1]`. So the cohort-level Stage 1 excludes the
    optimum, and violates A1.
  - It is sound when every member's alternative reads the same setups (as on adv_flow4, whose
    81 -> 6 reduction stands).
  - General rule: aggregation may only *weaken* a bound, for example by taking the minimum over
    members. It must never charge a member for work its own alternative does not contain.

**Errata on main** (l4-presolve; all minor, and none changes a result):

1. P 2.2: "dominates" should be "weakly dominates".
2. P 2.4: the floor must pool 8V+A under shifting.
3. N T6: add "one consistent breaking per group".

## 5. What is preserved, and when

**Preservation ladder** (rs-uncertainty), from strongest to weakest:

1. **(F)** all feasible solutions;
2. **(F≤U)** all solutions of objective `<= U`;
3. **(I)** the non-dominated image, with one solution per point;
4. **(1)** at least one optimum;
5. **(V)** the value only.

In the vocabulary of section 4:

- "ALL" needs (F≤U) at `U >= OPT`.
- "ONE" is (1).
- Frontier and decision-diagram reductions give (I): they drop solutions that tie on the vector, by
  design.

**Consequences for certification** (rs-uncertainty):

- Certify two-sided count bounds only with (F≤U) tools:
  - OBBT or probes at a non-strict cutoff `<= U`; or
  - feasibility solves with objective `<= U` as a hard constraint, plus
    `keep_all_feasible_solutions_in_presolve`.
- Default CP-SAT tightened domains and strict-cutoff fixings are (1). They are fine for search, but
  never usable as certificates.
- Apply (1)-class reductions (dual fixing, dominance breaking, symmetry, dual presolve) only *after*
  the certificates are read, or when the certified quantity is invariant under them (Margot, section
  9.1.1).
- Keeping all optimal solutions of a frontier point needs the full preimage of that vector.
- Use epsilon-constraint, not weighted sums, where unsupported points matter. The 897 is unsupported
  in (arithmetic, FLOW) (row 10).

The table below gives the classes of the theorem rows, in the weak/strong terms of section 2.

| Rule | Preserves | Reduction type | Condition |
|---|---|---|---|
| Count intervals / OBBT at `<= U`; exclusion at `ceil(lb) >= U + 1` (C1, 1, 3, 4, 17) | ALL | weak | proved endpoints; a valid relaxation (R1, with the C4 rule for cohorts); U verified, same unit and scope |
| Folding (C2) | ALL | weak | every fold is a set-equivalence on `X_U ∩ B` |
| Covering partition with PRUNED / SOLVED_EXACT leaves (21) | ALL in tie-preserving mode; the value in strict mode | weak / strong | no pins beyond the branch definitions |
| Strict exclusion `ceil(lb) >= U`, or `< U` queries (2, 17) | ONE (the incumbent carries the value) | strong | |
| Symmetry breaking (C6, 15) | ALL/G with regeneration, ONE without | strong | a proved group of the exact problem; one consistent breaking |
| Placement-wise substitution (8) | ONE | strong | conditions 1-5 of P 3 |
| Default solver presolve / dual reductions | ONE | strong | OR-Tools 9.15, SCOPED |
| Pareto / aggregate dominance on incomplete coordinates (C3, C5) | nothing guaranteed | — | |
| Heuristic fixing or ranking (22) | nothing (order only) | — | |

**All projections** (every macro state that some feasible solution reaches) is preserved only by
exclusions of projections that have *no feasible completion* (INFEASIBLE or EMPTY branches). No
cost-based rule preserves it.

## 6. Closest prior art per mechanism

Citation rule:

- VERIFIED: a named reviewer read the primary text (most via `pdftotext`) and gives the location.
- Otherwise the source is cited by bibliographic reference only, and its location is marked UNVERIFIED.

**Reconciled citation status** (the single list; sections 2 and 6 follow it):

| Status | Sources (verifier) |
|---|---|
| VERIFIED | Hooker 2007, eqs. (8)-(11), B1-B2, Thm 1 (ppd-oracle, rs-pareto) |
| | SCIP 8, section 2.7, eq. (10), p. 16 (coordinator, ppd-oracle) |
| | Gleixner et al. 2017, sections 1.2-1.3, eqs. (2)-(5) (ppd-oracle, rs-pareto, rs-uncertainty; l2-materialise on the ZIB 15-16 preprint) |
| | Hoen et al. arXiv:2401.09277: the quote is in the section 3 introduction; section 3.3 is "Dual Reductions" (l1-macro, ppd-oracle) |
| | Unison TOPLAS sections 10.1, 10.2 and 11.2 / Table 4 (ov-d-docs, ppd-oracle) |
| | Araujo et al., section 3.2 (l1-macro, ppd-oracle) |
| | Baldacci, Mingozzi and Roberti 2012, section 2.2.2 (l2-materialise, ppd-oracle) |
| | Shobaki and Wilken 2004, sections 3.1 and 4 (ppd-oracle) |
| | Kessler and Bednarski 2001, Theorem 1 (ppd-oracle, ov-d-docs; read from its use) |
| | Saule and Giegerich 2015, Lemma 3.2 (ppd-oracle, Europe PMC full text) |
| | Hooker and Ottosson 2003, sections 3, 5 and 6 (rs-pareto, ov-d-docs) |
| | Codato and Fischetti 2006, section 2 (rs-pareto) |
| | Achterberg et al. 2020, sections 4.4, 6.4, 7.1 and 8.2 (rs-pareto, rs-uncertainty) |
| | Gamrath et al. 2015, section 4.1 (rs-pareto) |
| | OR-Tools v9.15 protos (rs-uncertainty) |
| | Chu and Stuckey 2015 (rs-uncertainty) |
| | Margot 2010 (rs-uncertainty) |
| | van Hoeve 2024 (rs-uncertainty) |
| | Bergman et al. arXiv:1802.08637 (rs-uncertainty, ppd-oracle) |
| | Stürck 2017: verified by l1-macro on the HSU repository PDF, sha256 prefix bf9658d5; ppd-oracle could not reach it |
| | Stürck, PMS 2020 (l1-macro) |
| | Bianchessi, Gschwind and Irnich 2024, Prop. 1 (l2-materialise) |
| | Hjort Blindell et al., CP 2015, section 4 (ov-d-docs) |
| | Eriksson and Kessler 2012, section 3.3 (ov-d-docs, ppd-oracle) |
| UNVERIFIABLE so far | Gadegaard, Nielsen and Ehrgott 2019; Parragh and Tricoire 2019 |
| Bibliographic only (no location claimed) | BCM 2008 (strictness unverified); Irnich et al. 2010; Benders 1962; Sprecher et al. 1997; Laborie et al. 2018; Szeredi and Schutt 2016; Graham 1966; Martins 1984; Haimes 1971; Chankong and Haimes 1983; Ehrgott 2005; VIPR (abstract only); Wilken 2000; Wilson et al.; Heffernan and Wilken 2005 |
- Vocabulary in this section: "tie-preserving" means prune iff `lb > U`, and "strict" means prune iff
  `lb >= U`. Some reviewers use "strict" for the inequality `lb > U` itself; their statements are
  translated here.

### 6.1 The all-optima rule and its one-optimum variants (OR / MIP)

**Weak vs strong reductions.** Hoen, Oertel, Gleixner and Nordström, arXiv:2401.09277, sections 3 and
3.3. VERIFIED by l1-macro.

- This is certified presolve, and the closest analogue of our certificate discipline.
- Quoted in section 2.

**OBBT with an objective cutoff.** Gleixner, Berthold, Müller and Weltge, *J. Global Optim.* 67(4)
(2017), doi:10.1007/s10898-016-0450-4.

- Read by:
  - rs-uncertainty and rs-pareto: https://optimization-online.org/2016/03/5356/
  - ov-d-docs;
  - l2-materialise: ZIB-Report 15-16, a preprint. In that preprint the reduction classes are in
    section 1.1, p. 3. Equation numbers were not checked against the journal version.
- Eq. (4): plain OBBT keeps all feasible solutions (F).
- Eq. (5): `min/max{x_k | x ∈ R, c^T x <= U}`, valid "for all x ∈ R ∩ {c^T x <= U}". The cutoff is
  non-strict, so it keeps (F≤U): ALL optima, ties included. This is our count-interval theorem.
- Eq. (3): a relaxation bound `L̃ > U` excludes a region "for all optimal solutions" (family `LB > U`).
- Eq. (2), marginals / reduced-cost tightening: valid only "for all solutions with better (lower)
  objective function value than U". This is strict: ONE.
- Sections 1.2 / 1.1: "optimality-based reductions ... may discard ... even optimal solutions as long
  as ... at least one optimal solution remains".

**SCIP Optimization Suite 8.0 report (MINLP), section 2.7, eq. (10), p. 16.** VERIFIED by the
coordinator and ppd-oracle.

- `min / max{x_k : ..., c⊤x <= U, ...}`.
- The cutoff "excludes solutions with objective value worse than the current incumbent", i.e. it is
  tie-preserving.

**Logic-based Benders.**

- Hooker and Ottosson, *Math. Programming* 96 (2003), doi:10.1007/s10107-003-0375-9. VERIFIED by
  rs-pareto and ov-d-docs.
  - Inference dual: section 3, eq. (2).
  - Algorithm: section 5, eqs. (6)-(9).
  - Theorem 1: cut validity B1. Theorem 2: B2, finite termination.
  - Classical Benders: section 6, eqs. (10)-(12).
  - Result: the value and ONE optimum; nothing is said about ties.
- Hooker, *Oper. Res.* 55(3) (2007), <https://johnhooker.tepper.cmu.edu/planning2.pdf>. VERIFIED by
  rs-pareto and ppd-oracle.
  - Eqs. (8)-(11) define B1-B2. B1 "provides a valid lower bound on f(x,y) for any given x".
  - Theorem 1: "converges to the optimal value".
  - Section 6, eq. (13): greedily minimised infeasible-set cuts.
  - It is "important to include a relaxation of the subproblem within the master". This is the closest
    precedent for our Stage 1 / Stage 2 split.
- rs-pareto's inference: B1-valid cuts keep every optimal master assignment at termination. A
  non-strict `Q_le` stop, plus enumeration of the surviving region, would keep ties. That combination
  is the new element relative to LBBD.

**Combinatorial Benders.** Codato and Fischetti, *Oper. Res.* 54(4) (2006), section 2, eq. (21).
VERIFIED by rs-pareto.

- Minimal-infeasible-subsystem no-goods are exact.
- With the objective in the slave, they add `d^T y <= UB − ε`: a STRICT cutoff, which keeps the value
  but cuts tied optima.

**MIP presolve.** Achterberg et al., *INFORMS J. Comput.* 32(2) (2020); Gamrath et al., MPC 2015.
VERIFIED by rs-pareto and rs-uncertainty.

- Dual fixing (A20, section 4.4) and dominated columns (A20, section 6.4, Def. 6 / Thm 1; Gamrath et
  al., section 4.1, Thm 1, "there always exists an optimal solution ...") keep ONE optimum. They are
  per-coefficient exchange arguments, not aggregate ones.
- Orbital fixing (A20, section 7.1, Def. 7; section 8.2): one representative per orbit.

**Dominance breaking.** Chu and Stuckey, *Constraints* 20(2) (2015). VERIFIED by rs-uncertainty.

- Def. 2: a dominance relation is transitive and irreflexive.
- Thm 1: pruning keeps the value (1).
- Thm 3: a tie-breaking refined objective prunes solutions that tie in `f`.

**Symmetry.** Margot 2010. VERIFIED by rs-uncertainty.

- Thm 2: a fundamental region keeps an optimum.
- Thm 4: isomorphism pruning keeps the lexicomax member of each orbit.
- Section 9.1.1: other reductions are compatible only if a lexicomax optimum survives. Compare row C6
  and erratum 3.

**CP-SAT v9.15.** VERIFIED by rs-uncertainty in the source.

- `sat_parameters.proto`, lines 1427-1435: default presolve keeps (1);
  `keep_all_feasible_solutions_in_presolve` keeps (F).
- `cp_model.proto`, lines 767-775: tightened variables in an optimisation problem are valid only for
  *improving* solutions (strict).

**Arc elimination with an all-optima guarantee.** Bianchessi, Gschwind and Irnich, *IJOC* (2024),
Prop. 1 (preprint pp. 2-3,
https://air.unimi.it/bitstream/2434/1015768/3/main-submission_2023_07_06.pdf). VERIFIED by
l2-materialise.

- Prop. 1: "c̃x(π) > UB − LB(π) ⇒ x = 0 in every optimal solution". This is tie-preserving.
- Their section 6.1 runs branch-price-and-cut with UB = opt + 1.
- They restate Irnich et al. 2010 (doi:10.1287/ijoc.1090.0341) as `LB[ij](π) > UB` (p. 4). The 2010
  original is UNVERIFIED.

**Route enumeration.** Baldacci, Christofides and Mingozzi, *Math. Program.* 115 (2008).

- Per Baldacci, Mingozzi and Roberti, *EJOR* 218 (2012), section 2.2.2, step 2, p. 3 (VERIFIED by
  l2-materialise, published layout): "replace the route set R with the largest subset R̂ ⊆ R such that
  c'_ℓ < z_UB − z'".
- This is our *strict* form: ONE optimum, with the incumbent carrying the value.
- The 2008 original is UNVERIFIED (paywalled). l6-checker withdrew its earlier "all optima when
  gap-inclusive" reading; an inclusive variant (`<=`) would keep all optima.
- Capacity inequalities (eq. (14), section 2.2.2.1): `Σ ξ_ℓ >= ⌈q(S)/Q⌉`. They hold for every feasible
  solution.

**Proof logging.** VIPR: Cheung, Gleixner and Steffy, IPCO 2017, https://arxiv.org/abs/1611.08832
(abstract level, l6-checker).

**UNVERIFIED** (not read in the primary text):

- Benders 1962;
- Laborie et al. 2018;
- Hooker's LBBD book.

### 6.2 Scheduling (RCPSP, job shop)

- **Closest precedent.** Stürck 2017, HSU research paper 17-01, section 2, eq. (1). VERIFIED by
  l1-macro on the HSU repository PDF (sha256 prefix bf9658d5).
  - It deletes a mode if ES + d > LC(T), where T is a feasible makespan.
  - It is per activity, uses precedence only, and is weak (tie-preserving). This is our mechanism at
    site granularity.
  - Table 1: 2,026 of 4,320 MMLIB instances are reduced, losing 13-18% of their modes. There is no
    exact-solver runtime study.
- **Incumbent-based (job, mode) time windows.** Araujo et al., arXiv:1909.02737, section 3.2
  (weak; the upper bound is "obtained from any feasible solution"). VERIFIED by l1-macro and
  ppd-oracle (instance count 754; the introduction says 755).
- **Mode-aggregate capacity bound.** Stürck, PMS 2020, eqs. (12)-(16): a knapsack over mode vectors.
  It is the closest analogue of our count rows, but it is a bound, not an exclusion.
- **Inefficient-mode dominance.** Sprecher, Hartmann and Drexl 1997. It is strong (one optimum), and
  per Stürck 2017, section 3.1, it has no effect on MMLIB.
- UNVERIFIED (paywalled): Laborie et al. 2018 (CP Optimizer); Szeredi and Schutt, CP 2016.
- **Gap, as an application.** In the sources read, no reviewer found a published case of cutoff-OBBT
  applied to mode or encoding *count* aggregates over an energy relaxation, with a check that all
  optima are kept.
  - This is an application, not a new operator. Cutoff-OBBT applies to any variable or aggregate
    (SCIP 8, section 2.7; Gleixner eq. (5)).
  - Stürck and Araujo already remove modes and windows using an incumbent.
- **Failure modes** (l1-macro):
  - no aggregate structure (heterogeneous jobs);
  - a loose U;
  - the binding constraint is not in the relaxation;
  - mode feasibility under non-renewable resources is NP-hard;
  - ties.

### 6.3 Compilers

All entries were read in full via `pdftotext` by ov-d-docs, unless marked.

- **Unison as a general decomposition.** Unison, *TOPLAS* 41(3) (2019), doi:10.1145/3332373,
  arXiv:1804.02452.
  - Problem class: a separable objective `Σ_b w_b·cost_b(x_b, y)`. Blocks are independent given the
    boundary register assignment `y`; section 5, constraint C6, and objective eq. (5).
  - Method, section 10.1 (earlier forms: CP 2012 section 7; LCTES 2014):
    - the master is a *satisfaction* problem over `y`, with no objective and no relaxation;
    - each block is solved exactly for a fixed `y`, including instruction choice and timing;
    - after each round it adds the strict bound `objective < f(s)` and a no-good on `y`.
  - Per-block relaxation lower bounds: section 10.2.
  - Guarantee: the value, and ONE optimum. The strict bound and the value-precedence / dominance
    breaking drop ties, and the paper makes no all-optima claim.
  - Two items are ov-d-docs's inference, not stated in the paper: how the proof holds under the local
    block time limits of LCTES 2014 (UNVERIFIED); and that CP 2012, section 9, lists Benders-like
    feedback as future work.
  - Contrast with our method: instruction choice sits in Unison's *subproblem*, not in a count-level
    master.
- **Separated instruction selection loses.** Eriksson and Kessler, section 3.3.2: separated selection
  loses in 6% and 27% of instances. Caveat (ppd-oracle): both methods ran under a 2-minute limit, so
  this is a time-limited comparison, not optimal against optimal.
- **Instruction selection.** Hjort Blindell et al., CP 2015, doi:10.1007/978-3-319-23219-5_42,
  section 4. Separating complete match identification from selection is "an optimality-preserving
  decomposition", exact only if identification is complete. Its dominance rules break ties
  lexicographically, keeping ONE optimum.
- **DP state folding.** Kessler and Bednarski, LCTES 2001, doi:10.1145/384197.384219, Theorem 1:
  "keep just one optimal target-schedule" per (subDAG, time profile). This is folding by a sufficient
  statistic, and keeps ONE optimum.
- **Sequential phases are not exact.**
  - Unison TOPLAS section 11.2, Table 4 (Disunion): the integrated optimum beats optimal register
    allocation followed by optimal scheduling by 0.7-7.2%.
  - Eriksson and Kessler, *TECS* (2012), doi:10.1145/2180887.2180896, section 3.3: separated
    instruction selection loses in 6% and 27% of instances.
- **Shobaki and Wilken 2004**, section 3.1 (forward and reverse lower bounds) and section 4
  (enumeration framework). VERIFIED by ppd-oracle.
- **Kessler and Bednarski 2001**, section 4 (time profiles) and Theorem 1. VERIFIED by ppd-oracle and
  ov-d-docs. The theorem statement is garbled in the PDF text and was read from its use.
- **Eriksson and Kessler 2012**, Theorem 3.7 and Corollary 3.8: they bound tmax, making the II search
  exact. This keeps the value, not all optima (ov-d-docs).
- **Wilken line**, by the survey's account only (Castañeda Lozano and Schulte, *ACM CSUR* 52(3) 2019,
  section 4.1). Partitioning and dominance edges "preserve the optimality", i.e. at least one optimum.
- **Separability is the key difference from Unison** (ov-d-docs).
  - Unison's blocks are independent once the boundary assignment is fixed.
  - Our windows share engine capacity and scratch with their neighbours, so window results depend on
    pinned boundaries. Hence the proved-versus-provisional distinction and LBBD's B1.
- UNREAD: Wilken PLDI 2000; Heffernan and Wilken 2005; Wilson et al. 1994/2002; Kessler and
  Bednarski, CPE 2006 / LCTES 2002; Hjort Blindell, TECS 2017 and thesis.

### 6.4 Multiobjective and frontier methods

- **Decision diagrams.** Bergman, Bodur, Cardonha and Ciré, arXiv:1802.08637, sections 3, 5 and 6.3.
  VERIFIED by rs-uncertainty.
  - A "valid" diagram represents the same Pareto frontier.
  - Its reductions keep the non-dominated vectors, with one solution each, not all solutions.
- **Decision diagrams, further.** Bergman et al., section 5, Theorem 2: deciding whether any single arc
  can be removed while keeping the Pareto frontier is NP-hard. Section 6.3, Prop. 3: label filtering
  drops a label equal to another (ties dropped).
- **Decision-diagram taxonomy.** Van Hoeve, INFORMS TutORials 2024, Defs. 1-3 (VERIFIED by
  rs-uncertainty):
  - exact;
  - relaxed: a superset, giving a dual bound;
  - restricted: a subset, giving a primal bound.
- **Weighted sums vs epsilon-constraint.** Bergman et al., section 1: weighted sums find only
  supported points, and epsilon-constraint finds the rest (secondary for Haimes 1971). arXiv:2104.13878,
  section 4.2 (secondary for Chankong and Haimes 1983): a single epsilon-constraint solve is only weakly
  efficient unless augmented. Matches row 10.
- **Saule and Giegerich 2015**, Lemma 3.2 (VERIFIED by ppd-oracle): "Bellman's principle implies the
  strict monotonicity of the scoring functions ... when all optimal solutions ... are desired,
  monotonicity must be strict".
- UNVERIFIABLE so far: Gadegaard, Nielsen and Ehrgott 2019; Parragh and Tricoire 2019.
- UNVERIFIED (paywalled): Martins 1984; Haimes 1971; Chankong and Haimes 1983; Ehrgott 2005; Bergman
  and Ciré, CP 2016.

### 6.5 Novelty

Consensus of l6-checker, l1-macro and ov-d-docs: the general method is **not new**. Each mechanism has
a precedent:

| Mechanism | Precedent |
|---|---|
| Aggregate relaxation and gap filtering, then an exact restricted solve | BCM 2008 / BMR 2012 |
| Cutoff OBBT | Gleixner 2017 |
| All-optima arc elimination | Bianchessi et al. 2024 |
| Incumbent-based mode exclusion | Stürck 2017 |
| Certified presolve | Hoen et al. |
| Exact block decomposition | Unison |

Tie-safe steps in the literature are exactly these (rs-pareto):

- B1-valid bounds;
- infeasibility no-goods;
- non-strict `<= U` cutoffs (OBBT eq. (5); SCIP 8 eq. (10));
- `L > U` exclusions (Gleixner eq. (3); Bianchessi et al. Prop. 1);
- proved symmetry with regeneration.

Tie-unsafe steps:

- strict `UB − ε` cutoffs (Codato and Fischetti);
- "better than U" tightening (Gleixner eq. (2); CP-SAT tightened domains);
- exchange-based dual reductions (presolve, dominance).

None of the decomposition methods read claims to preserve all optima.

What may be new (low confidence):

- **An application, not a technique.** Cutoff-OBBT on encoding/mode *count* aggregates over an
  energy relaxation, with an all-optima check. We claim no new technique.
  - No published instance was found in the sources read.
  - ov-d-docs found no compiler source that uses a count-level master or keeps ties.
- **Composing heterogeneous solvers through typed, scoped certificates** with an oracle-audited
  coverage log, where a timeout is UNKNOWN and never a proof. Unison and LCTES leave local timeouts
  unexplained.
- **The measured negative result on the compiler address family.** Stage 1 is 61-71% of the
  monolith's variables before presolve: 1,748 (cohort) or 2,028 (site) against 2,870, at lane 2's
  ec627bb1 on iso32 and real32/dense32. The models differ: the monolith has exact scratch addresses.
  The iso32 root proof consists of critical-path and load rows only.

## 7. Cross-domain evaluation plan

**Protocol** (carried over from section 8):

- equal workers and equal total budget, counting Stage 1, OBBT, folding and every Stage 2 solve;
- every instance file hashed, with the hash recorded in the results;
- 3 seeds (repeats) per instance and arm, reporting the median;
- no time ratio is claimed for an instance whose monolith or composed median wall is below 1 s;
- statuses kept distinct (OPTIMAL, INFEASIBLE, FEASIBLE, UNKNOWN);
- every exclusion labelled with its certificate and scope;
- monolith and composed run on the same exact model;
- an independent oracle where the instance is small enough.

**H1 decision rule.** The template is ppd-oracle's (B3). The numbers are the synthesis author's
proposal, aligned with G2, and are open to change. H1 is **refuted on a domain** if either of these holds:

- On >= 60% of N >= 20 hashed instances from the G2 families, the composed wall time is >= the
  monolith's. Composed wall time counts Stage 1, OBBT, folding and every Stage 2 solve; both sides run
  with 1 worker and an equal budget (G2's per-domain budget). The statistic is the per-instance median
  over 3 seeds.
- Stage 1 excludes nothing at the witnessed U on >= 60% of the instances.

H1 is **supported** on a domain only if G2's threshold is met there.

**Experiments G1-G6** (l6-checker, quoted). For each: the setup, the threshold, and when the claim is
wrong.

- **G1 Soundness** (all domains).
  - Domains:
    - compiler windows: generated slices, exhaustive oracle;
    - PSPLIB MRCPSP j10: "about 536" instances (l6-checker; the count is UNVERIFIED). Enumerate all
      optimal mode vectors with CP-SAT no-goods;
    - small CVRP: n <= 12, brute force;
    - fixed-charge network design: <= 20 arcs.
  - Aggregates: encoding counts per class; modes per resource class; number of routes or arcs per class.
  - Threshold: 0 optimal solutions outside the certified intervals, over >= 1,000 instances in total.
  - Wrong if: any violation. That would mean the relaxation or the setup and shared-cost handling is
    unsound.
- **G2 Gain over the host solver's own presolve.**
  - Per domain, >= 20 instances at the edge of the monolith's reach: PSPLIB j20/j30 MRCPSP;
    CVRPLIB A-n32 to n45; compiler windows of 16 to 32 sites; SNDlib-sized network design.
  - Baselines: monolith CP-SAT (probing level 2) or a MIP with presolve and reduced-cost fixing. For
    CVRP, also route enumeration with gap filtering.
  - Threshold: composed total <= 0.5 x baseline in >= 60% of instances, in at least 2 of 3 domains.
  - Wrong if: the baseline is equal or faster, or every literal our intervals fix is already fixed by
    the baseline.
- **G3 Economy scaling.**
  - Report Stage 1 variables / monolith variables before presolve, as n grows from 4 to 32.
  - "Compact" holds if the ratio is <= 0.25 at the largest n and Stage 1 time grows more slowly.
  - Measured on the compiler family: 0.61-0.71 at 32 sites, so the prediction is failure there. The test
    is whether another domain passes.
- **G4 Cost and value of tie-preservation.**
  - Compare retained branches and time at cutoff U against U+1. Report the number of optimal solutions
    per instance.
  - "All optima cheaply" holds if tie mode costs <= 1.5 x strict in >= 80% of instances, AND the
    optimal set is large enough to matter (median > 1).
  - MRCPSP is expected to have massive degeneracy (expectation, not measurement), so it is the domain
    where keeping all optima either matters or becomes unaffordable.
  - Compiler data so far: slower in 15 of 16 tie pairs in lb-first order (16 of 16 in the other
    orders); 1 to 3 optimal macro states.
- **G5 Reversal prevalence.**
  - Sample plan pairs where A is componentwise <= B in every aggregate.
  - Threshold for "reversal is real": makespan(A) > makespan(B) in >= 5% of pairs.
  - Prediction: the rate is 0 in PSPLIB (fixed durations, monotone resources). The phenomenon would then
    be specific to shared setup, scratch or anomaly-prone cases (Graham's anomalies, BSTJ 1966), and the
    claim must be scoped to that domain feature.
- **G6 Certificate acceptance.**
  - Re-check every pruning certificate with an independent checker (VIPR-style, or an SMT/Z3
    reproduction).
  - Threshold: 0 rejections, and checker time <= 10% of solve time.
  - Wrong if: any rejection, or checker time comparable to solving.

**Domain-specific additions.**

- **Routing** (l2-materialise, final).
  - Instances: CVRP A/E/P with n <= 32; Solomon 25-customer instances; Canad R for network design.
  - U comes from a heuristic. [K_lo, K_hi] by OBBT with the cutoff `<= U`, on a 2-index LP plus
    capacity cuts.
  - Ground truth: the exact opt(K) for every K. Compare the optimal-K sets, restricted against
    unrestricted.
  - Controls that should lose ties: `<= U − 1` and `< gap`.
  - Failure modes:
    - no fixed vehicle cost: wide bounds, no pruning;
    - VRPTW: time windows bind K, and are invisible to count relaxations;
    - weak big-M LPs in fixed-charge network design;
    - lexicographic objectives (the count *is* level 1);
    - floating-point tolerances that turn ">" into ">=";
    - a vacuous heuristic U.
- **RCPSP** (l1-macro).
  - Instances: PSPLIB MRCPSP j10, j12 and j14. Every instance there has a proven optimum, verified on
    the PSPLIB page by l1-macro. j30 has 0 of 552 proven (per l1-macro, from the same page), so it is
    out of scope for the all-optima check.
  - Arms: OBBT, Stürck 2017, Sprecher dominance, and none.
  - Stage 2: a CP-SAT interval model at equal workers and budget.
  - Check: enumerate all optimal mode vectors on j10.
  - Prediction: OBBT removes 0 optima; Sprecher (strong) removes some.
  - Taillard job shop is a negative control, since it has no modes. Flexible job shop is the real
    analogue.

## 8. Evidence so far (compiler; scoped to pinned slices of one kernel)

**Benchmark context (compiler application).** A verified score of 860 simulator (benchmark) cycles on the same benchmark contract has been published, per the project maintainer (no link recorded here); the kernel implementation itself is not public, and this repository has inspected neither the kernel nor the verification. 880 is the public, inspectable reference kernel and an intermediate milestone. Nothing is inferred about the unpublished kernel's implementation, portability or pause behaviour, and 860 is not used as a solver cutoff: Stage 1's cutoff is each instance's own validated incumbent, and its bounds hold only for that instance's emission and contract (never bounds on the problem).

The 880 reference kernel: [REFERENCE_880_KERNEL.md](../REFERENCE_880_KERNEL.md) (Sakauma, [pinned source `cb2e0554`](https://github.com/Sakauma/my_original_performance_takehome/tree/cb2e0554735ef7d0dfde1a04bc2c12c4bb2ed38d)).

- **Small slices (2 to 4 sites; equal budget, 1 worker; PPD lane 6).**
  - The composition beat the monolith clearly only with strict pruning and a tight Stage 1: 2.3-5.7x
    faster on iso4, iso4fma, adv_scratch4 and adv_scratch4_128.
    - These are single runs, with walls of 0.08-1.15 s. The range spans the original run and one rerun.
    - Stage 1 pruned 14/15 and 35/36 branches.
  - Tie-preserving pruning was slower than the monolith in 15 of 16 instance/Stage 1 pairs in
    lb-first order (the exception: lane 2 on dense4, 0.26 vs 0.31 s), and in 16 of 16 in the
    lexicographic and oracle-seeded orders.
  - Two different Stage 1 relaxations pruned complementary instance families. One used chain and
    energy rows; the other used background capacity.
  - Exact per-branch models were as large as the monolith before presolve. Source: lane 6's result
    files (unpublished), e.g. iso4 has 380 variables for both the monolith and the Stage 2 branch
    model.
- **32-site slice `dense32`, 902 background, 300 s.**
  - Instance: lane 4's dense32, sha256 7a58a33b... Lane 6's copy 365c3658... differs only in one
    provenance field.
  - Neither side found a feasible solution.
  - Stage 1 gave a far stronger lower bound (676 against 257), but pruned nothing, because there was
    no incumbent to prune against.
- **The corrected slice `dense32w`**, with a checked witness: the compiler's own schedule, projected
  and validated, gives `U` = 718 instance-local cycles.
  - Instance sha256 6fa256b6...
  - It is not the same instance as `dense32`. The cut starts at the setup op (t0 = 10 instead of 15),
    the horizon is 747 instead of 706, and setup ops are excluded from the background.
  - So the 300 s results above and this U are not directly comparable.
  - OBBT on the 30-site cohort's FLOW-form counts gave `[0, 30]` for every count: vacuous.
  - At a realistic `U`, this Stage 1 excludes nothing on this slice.
  - The run used cohort granularity. On this slice every select-form site's alternative `a` reads the
    same setup, and `b` and `c` read none, so the condition of H holds. (The interval was vacuous in
    any case.)
- **Whole kernel (pipeline experiment).** A bounded micro model over 4 residual sites returned a
  restricted INFEASIBLE for the choice that the compiler realised at 897 cycles. This is T3/T4 in
  practice: a restricted failure is not a global one.

## 9. Outstanding questions

1. **Does any domain pass G3 (economy)?** On the compiler family, Stage 1 is 0.61-0.71 of the monolith
   before presolve, and the cutoff OBBT at the witnessed U was vacuous (section 8). The candidate
   domains are MRCPSP and CVRP.
2. **What does tie-preservation cost (G4)?** On compiler slices it was slower in 15 of 16 pairs (lb-first; 16 of 16 in the other orders). The
   question is whether degenerate domains (MRCPSP) make all-optima unaffordable.
3. **Does the method beat the host solver's presolve (G2)?** Equivalently: does OBBT on *counts* fix
   anything that per-variable reduced-cost fixing and probing do not?
4. **Unison's local timeouts.** How does its optimality proof hold when block solves time out
   (UNVERIFIED in the paper)? The coverage-log rule "timeout = UNKNOWN" is our answer. Whether that
   answer is new is open.
5. **Primary-text checks still owed:**
   - BCM 2008's inequality (`<` or `<=`);
   - Irnich et al. 2010;
   - Hooker 2007;
   - Achterberg et al. 2020;
   - Gadegaard et al. and Parragh and Tricoire (unverifiable so far).
6. **Floating-point solvers.** With an LP-based Stage 1, tolerances can turn `>` into `>=`
   (l2-materialise). An exact or verified check (VIPR, G6) would be needed for an all-optima claim.
7. **Mixed cohorts.** The sound cohort setup rule (`n >= nonusers + 1`) is weaker than the per-site
   one. How much does the cohort economy keep once it is applied?
