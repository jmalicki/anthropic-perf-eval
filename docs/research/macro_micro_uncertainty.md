# What uncertainty can macro CP-SAT pass to micro CP-SAT?

Research note, November 2026. Speculative. No code, defaults or schemas change.

The plan of record splits one optimization into two bounded CP-SAT models. Both optimize
execution cycles, and they exchange interface constraints; a greedy schedule may supply an
incumbent or hints. (That plan lives only in local commit 2a38b49, which is not on GitHub; this
note restates the part it needs.)
A **macro** model chooses a cover: which encoding each site uses, plus coarse resource allowances.
A **micro** model realizes a bounded window exactly: issue cycles, engines, scratch, boundary.
This note asks one question. What can macro tell micro, or a post-processor, so that micro need
not reopen every decision, without cutting off better programs?

Every claim carries one label:

- **THEOREM**: holds in general. A proof sketch follows it.
- **SCOPED**: holds within a stated scope (a model, a version, an instance). The scope is given.
- **CONJECTURE**: not proved. A test that would settle it is in section 6.
- **OBSERVATION**: measured in today's experiment (section 7). Not a claim about other instances.

## 1. Vocabulary and guarantees

Fix the setting first.

- The **exact problem** has feasible programs `s` in a set `S`, and an objective `f(s)`: benchmark
  simulator cycles.
- The **interface** is a map `pi(s)`: the encoding literal of every site, plus the activation of
  each shared definition. Macro and micro must agree on `pi`, or nothing below transfers.
- A **model** `M` has its own feasible set `F_M`, its own objective `g`, and its own assumptions
  (pins, windows, caps, summaries).
- A **target** `T` is an objective threshold. "At target T" means "among solutions with objective
  `<= T`".

### D1. Primal choice, or hint

A value for some decision variables. Example: "site 1939 takes c".

- Guarantee: **none**. A hint is a starting point for search.
- A choice from a model that solved OPTIMAL is still only a choice, unless that model is exact.

### D2. Feasible witness

A full solution, **of one named model**.

- A macro witness is a full solution of the macro model. It is not a program.
- A micro witness is a full solution of the micro model, under its pins and summaries.
- Only a stitched program that passes whole-machine simulation is a witness of `S`. Only that gives
  an upper bound on `f`.
- **THEOREM.** A witness of `M` certifies an upper bound on the exact objective, without further
  checking, when `M` is a *restriction* of the exact problem: every solution of `M` maps to a
  program in `S` with `f <= g`. Sketch: the definition. A witness of a model that relaxes something
  (counts without time, live words instead of addresses) may still be realizable by luck, but it
  certifies nothing until it is realized and simulated. Section 2, example 1, witness `ABBB` shows
  one that is not realizable at its macro value.

### D3. Certified cardinality bounds

A statement of the form: "every solution with objective `<= T` has between `L` and `U` sites of
cohort `K` on encoding `b`". It is always conditional on two things:

1. the **interface** `pi` (which sites, which encodings, which shared definitions exist);
2. the **objective target** `T`, *and the objective it is measured in*.

A bound proved in model `M` at target `T` is a statement about `{m in F_M : g(m) <= T}`. Section 3
says when it also holds for `{s in S : f(s) <= T}`.

### D4. Symmetry or identity information

"Sites `i` and `j` are interchangeable." Two kinds differ sharply.

- **Proved quotient.** A permutation `sigma` of sites that is an automorphism of the model being
  solved: it maps feasible solutions to feasible solutions with the same objective. Fixing orbit
  representatives (lex-leader) then preserves at least one optimum of *that model*.
- **Assumed quotient.** An identity that holds in a coarser model, or "looks the same", and is
  applied in a finer one. Guarantee: none in the finer model.

The repo already records one case of the second kind: the declared `sym_ord`/`sym_lex` rows, which
are not justified by a proven symmetry (`BUGS.md`; `verification/group_symmetry.py` shows they can
raise the optimum on small instances; `scheduler_rs/src/cpsat_scheduler/group_symmetry.rs` gives the
checked alternative).

### D5. UNKNOWN

The solver stopped on its budget with no solution and no proof.

- **THEOREM.** UNKNOWN carries no information about the model's feasible set. Sketch: the status
  depends on the budget and, outside deterministic mode, on load. The same model returns FEASIBLE
  or INFEASIBLE with a larger budget. A rule "UNKNOWN implies exclude" therefore excludes feasible
  literals for some budget, including, possibly, the optimum.
- FEASIBLE without OPTIMAL is a witness (D2) plus a bracket `[best_objective_bound, objective]`. Only
  the bound end is a certificate.

### D6. Scoped exclusion

A literal (or a conjunction of literals) proved infeasible in `M` at target `T` under assumptions
`A`. It is a **conditional no-good**: `A and (objective <= T) => not (l1 and ... and lk)`.

- Its guarantee is exactly its scope. Dropping any part of the scope (the pins, the target, the
  objective, the interface) makes it an assumption, not a proof.

## 2. A worked example that fits on one page

Unit-time operations. A result is visible the next cycle. Two engines, `V` and `F`, one slot each per
cycle. Makespan = last issue cycle + 1.

### Example 1: four sites, two encodings

- Sites `s1..s4`. Each takes encoding `A` or `B`.
- `A` = two `V` operations in a chain (the second issues at least one cycle after the first).
- `B` = one `F` operation.
- Site `s1`'s inputs arrive at cycle 2 (release 2). The others have release 0.

**Exact optimum by hand.** Let `a` be the number of `A` sites. `V` carries `2a` operations and `F`
carries `4 - a`. So `T >= max(2a, 4 - a)`. Only `a = 1` gives 3. Every other `a` gives at least 4.
With `a = 1`, putting `A` on `s1` gives a chain at cycles 2 and 3, so `T = 4`. So `T = 3` needs
exactly one `A`, on `s2`, `s3` or `s4`. Witness `BABB`: `V` runs `s2` at cycles 0 and 1; `F` runs
`s3` at 0, `s4` at 1, `s1` at 2. Makespan 3.

**Macro M0, counts only.** One literal per site. Rows: `2a <= T`, `4 - a <= T`, `T >= 2` if `a >= 1`.
No releases, no slots in time. It is a relaxation (every row holds for every exact solution).

- M0's optimum is 3. That is a valid lower bound, and it is tight here.
- M0 certifies at `T = 3`: `L = U = 1` for the count of `A`. This carries over (section 3, T1).
- M0 is symmetric: every permutation of `s1..s4` is an automorphism of M0.
- M0's witness `ABBB` has `g = 3`. As a program it takes 4. **A macro witness is not a program
  (D2).**
- A materializer that uses M0's quotient ("the four sites are interchangeable, give the `A` to the
  first one") builds `ABBB` and gets 4. **The quotient is proved in M0 and assumed in the exact
  model (D4).**

**Macro M1, counts plus releases.** Add `T >= r_i + len(x_i)` per site. Still a relaxation. At
`T = 3` it certifies `s1 = B`, which carries over.

**Counterexample A: correlated counts.** Split the sites into cohorts `X = {s1, s2}` and
`Y = {s3, s4}`. At `T = 3`, M1 certifies:

- `#A in X` is in `[0, 1]`;
- `#A in Y` is in `[0, 1]`;
- jointly, `(#A in X, #A in Y)` is `(0, 1)` or `(1, 0)`. Both `(0, 0)` and `(1, 1)` take 4.

The per-cohort intervals are true, and so is their conjunction. Adding both as constraints loses no
solution. What fails is reading the box as a menu. A materializer that fills each cohort
independently ("X may take one `A`, so it does; Y may take one `A`, so it does") builds `BAAB` and
gets 4. A per-cohort `min`/`max` plan format cannot carry the coupling `#A_X + #A_Y = 1`.

**Counterexample B: a heuristic macro objective.** Suppose the macro estimates
`Z_h(a) = max(2a, 4 - a) + beta * max(0, (4 - a) - absorb)`, with `beta = 2`, `absorb = 2`. The
penalty is a plausible engineering choice: it charges `F` contention that counts do not see, and it
can be calibrated to match measured incumbents.

| `a` | valid floor `max(2a, 4-a)` | `Z_h` | exact best |
|---|---|---|---|
| 0 | 4 | 8 | 4 |
| 1 | 3 | 5 | 3 |
| 2 | 4 | 4 | 4 |
| 3 | 6 | 6 | 6 |
| 4 | 8 | 8 | 8 |

The macro's OPTIMAL plan is `a = 2` with `Z_h = 4`. Its "certificate" at `Z_h <= 4` is "exactly two
`A`". The exact optimum has one `A`. The heuristic priced the optimum's encoding count out, and
"nothing below 4" is a statement about `Z_h`, not about cycles.

### Example 2: a fixed boundary

One site `s` whose address must issue by cycle 2. Other operations:

- `S`: a shared `V` definition (think "offset vector"). Its external reader `Z` is an `F` operation.
- `X`: a `V` operation that must issue at cycle 0 or 1.
- `W1`, `W2`: free `V` operations.
- `A` = two chained `V` operations. `B` = one `F` operation that reads `S`.

`V` carries `S, X, W1, W2` plus 2 if `s = A`. So `A` needs `T >= 6` and `B` needs `T >= 4`.

- `B` witness: `V` runs `S` 0, `X` 1, `W1` 2, `W2` 3; `F` runs `B` 1, `Z` 2. Makespan **4**.
- Incumbent with `A`: `V` runs `X` 0, `A` 1 and 2, `S` 3, `W1` 4, `W2` 5; `F` runs `Z` 4. Makespan **6**.

Pin everything except `s`'s own operations at their incumbent cycles. `S` sits at cycle 3, so `B`
cannot issue before 4, after its deadline. The pinned presolve proves "`s` cannot take `B`". The
proof is correct **under the pins**. Promoted to a global exclusion, it cuts off the unique optimum
(4 against 6). This is the shape of the presolve counterexample in section 7.

### Script and output

The tables above were checked with this OR-Tools CP-SAT script (OR-Tools 9.15, one worker). It is
not a repository file.

```python
import itertools
from ortools.sat.python import cp_model

H = 12
CAP = {"V": 1, "F": 1}

def solve(ops, enc_lits, fixed=None, T=None, assume=None, pins=None):
    m = cp_model.CpModel()
    x = {(s, e): m.NewBoolVar(f"{s}={e}") for s, es in enc_lits.items() for e in es}
    for s, es in enc_lits.items():
        m.AddExactlyOne(x[s, e] for e in es)
    st, pres, iv = {}, {}, {}
    for n, o in ops.items():
        lo, hi = o.get("rel", 0), o.get("dl", H - 1)
        if pins and n in pins:
            lo = hi = pins[n]
        st[n] = m.NewIntVar(lo, hi, n)
        pres[n] = x[o["enc"]] if o.get("enc") else m.NewConstant(1)
        iv[n] = m.NewOptionalFixedSizeIntervalVar(st[n], 1, pres[n], "i" + n)
    for eng, c in CAP.items():
        ivs = [iv[n] for n, o in ops.items() if o["engine"] == eng]
        m.AddCumulative(ivs, [1] * len(ivs), c)
    mk = m.NewIntVar(0, H, "mk")
    for n, o in ops.items():
        m.Add(mk >= st[n] + 1).OnlyEnforceIf(pres[n])
        for p in o.get("preds", []):
            m.Add(st[n] >= st[p] + 1).OnlyEnforceIf([pres[n], pres[p]])
    if T is not None:
        m.Add(mk <= T)
    for (s, e) in (fixed or {}).items():
        m.Add(x[s, e] == 1)
    if assume:
        m.AddAssumptions([x[a] for a in assume])
    else:
        m.Minimize(mk)
    sv = cp_model.CpSolver(); sv.parameters.num_workers = 1
    r = sv.Solve(m)
    ok = r in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    ch = {s: e for (s, e), v in x.items() if ok and sv.Value(v)}
    core = [str(m.GetBoolVarFromProtoIndex(i))
            for i in sv.ResponseProto().sufficient_assumptions_for_infeasibility]
    return sv.StatusName(r), (sv.Value(mk) if ok else None), ch, core

# Example 1
REL = {"s1": 2, "s2": 0, "s3": 0, "s4": 0}
ops1 = {}
for s, r in REL.items():
    ops1[s + "A1"] = dict(engine="V", rel=r, enc=(s, "A"))
    ops1[s + "A2"] = dict(engine="V", rel=r, enc=(s, "A"), preds=[s + "A1"])
    ops1[s + "B"] = dict(engine="F", rel=r, enc=(s, "B"))
E1 = {s: ["A", "B"] for s in REL}
best = {"".join(c): solve(ops1, E1, fixed=dict(zip(REL, c)))[1]
        for c in itertools.product("AB", repeat=4)}
for k, v in sorted(best.items(), key=lambda kv: (kv[1], kv[0])):
    print(" ", k, v)
opt = [k for k, v in best.items() if v == 3]
print("assignments with T<=3:", opt)
print("joint (X,Y) #A pairs:", sorted({(k[:2].count("A"), k[2:].count("A")) for k in opt}))
print("probe s1=A, T<=3:", solve(ops1, E1, T=3, assume=[("s1", "A")])[0::3])
print("probe s2=A,s3=A, T<=3:", solve(ops1, E1, T=3, assume=[("s2", "A"), ("s3", "A")])[0::3])

# Example 2
ops2 = dict(
    S=dict(engine="V"), Z=dict(engine="F", preds=["S"]),
    X=dict(engine="V", dl=1), W1=dict(engine="V"), W2=dict(engine="V"),
    sA1=dict(engine="V", enc=("s", "A")),
    sA2=dict(engine="V", enc=("s", "A"), preds=["sA1"], dl=2),
    sB=dict(engine="F", enc=("s", "B"), preds=["S"], dl=2),
)
E2 = {"s": ["A", "B"]}
inc = dict(X=0, sA1=1, sA2=2, S=3, W1=4, W2=5, Z=4)
pin = {k: v for k, v in inc.items() if k not in ("sA1", "sA2", "sB")}
for e in "AB":
    print("s=%s free:" % e, solve(ops2, E2, fixed={"s": e})[:2],
          " pinned:", solve(ops2, E2, fixed={"s": e}, pins=pin)[:2])
```

Output:

```text
  BABB 3
  BBAB 3
  BBBA 3
  AABB 4
  ABAB 4
  ABBA 4
  ABBB 4
  BAAB 4
  BABA 4
  BBAA 4
  BBBB 4
  AAAB 6
  AABA 6
  ABAA 6
  BAAA 6
  AAAA 8
assignments with T<=3: ['BABB', 'BBAB', 'BBBA']
joint (X,Y) #A pairs: [(0, 1), (1, 0)]
probe s1=A, T<=3: ('INFEASIBLE', ['s1=A'])
probe s2=A,s3=A, T<=3: ('INFEASIBLE', ['s2=A', 's3=A'])
s=A free: ('OPTIMAL', 6)  pinned: ('OPTIMAL', 6)
s=B free: ('OPTIMAL', 4)  pinned: ('INFEASIBLE', None)
```

The two assumption probes show the cheap form of a conditional no-good (section 4): one solve each,
and the core names the conjunction.

## 3. When do macro proofs carry over to the exact micro?

Write `S_T = {s in S : f(s) <= T}` and `M_T = {m in F_M : g(m) <= T}`. A **certificate at T** is a
property `Phi` with `Phi(m)` for every `m` in `M_T`.

Define **relaxation at T**: `pi(S_T)` is contained in `M_T`. Two conditions together suffice:

- **(R1) relaxation direction.** For every exact program `s`, `pi(s)` is feasible in `M` (after
  choosing macro auxiliaries suitably). Every macro row is a valid inequality. No pins, no greedy
  caps, no "heuristic" commitments.
- **(R2) monotone objective.** `g(pi(s)) <= f(s)` for every `s`. The macro objective is a lower
  bound on cycles, not an estimate.

**THEOREM T1 (transfer).** Under R1 and R2, every certificate of `M` at `T` holds for `pi(s)` for
every exact `s` with `f(s) <= T`, and also at every `T' <= T`. Sketch: `s` in `S_T` gives `pi(s)` in
`M_T` by R1 and R2; `Phi` holds on `M_T`. For `T' <= T`, `M_T'` is contained in `M_T`.

Corollaries, same conditions:

- macro INFEASIBLE at `T` implies no program with `f <= T`;
- macro `best_objective_bound` is a lower bound on `f`;
- macro count bounds `[L, U]` at `T` hold for every program with `f <= T`;
- macro no-goods at `T` hold for every program with `f <= T`.

The conditions behind R1 and R2, spelled out:

1. **Same interface.** `pi` must be defined on every program micro can produce. If lowering
   reveals a new route or a new shared definition, programs using it are outside `pi`'s domain, and
   a macro exclusion says nothing about them.
2. **Shared or dominated objective.** If `g` and `f` differ by a known monotone map (for example
   simulator cycles = schedule makespan + a constant), certificates transfer through the map.
   **CONJECTURE**: in this repo the offset between model makespan and simulator cycles is constant
   across encodings of one family. Every figure in this note is simulator cycles, including the
   two standalone pause bundles that every kernel of this pipeline carries. Test in section 6.
3. **Targets match.** A certificate at `T` says nothing at `T + 1`. Count intervals widen as `T` grows.
4. **No pins.** See T3.

**THEOREM T2 (witnesses do not transfer upward).** A macro witness with `g = z` does not imply a
program with `f <= z`, nor any program with that interface value. Sketch: example 1, M0 witness
`ABBB`, `g = 3`, best program 4.

**THEOREM T3 (scoped transfer).** A certificate proved in `M` under assumptions `A` is a certificate
of `M and A`. It transfers at least to the programs that satisfy `A` (given R1 and R2 for the
rest). Sketch: definition. It may happen to hold elsewhere, but nothing proves that. Example 2 shows that removing `A` breaks it.

**THEOREM T4 (mixed-direction models certify neither side).** A model that restricts some decisions
(pins, a window, a capped shift of the after-block) and relaxes others (scratch as live words
instead of addresses, timing summaries) gives neither a lower bound (the restriction removed
programs) nor an upper bound (the relaxation may not be realizable). Its OPTIMAL means "optimal
inside this neighbourhood, under this summary". Sketch: each direction alone breaks one side of
the inequality. Its chosen solution becomes an upper bound only after realization and simulation.
Note: live words is a relaxation of address feasibility, because values live at the same point
occupy distinct words, provided liveness is measured as the allocator measures it
(`--cpsat-scratch-time`). The reverse fails; see the scratch-model notes in `CLAUDE.md`.

**THEOREM T5 (box is an outer approximation).** Per-cohort intervals that are each certificates at
`T` form a box. Every program in `S_T` lies in the box, so adding all of them as constraints is
sound. A point of the box need not be achievable. Sketch: intersection of valid constraints is
valid; example 1 gives the box `[0,1] x [0,1]` with two corners unachievable.

**THEOREM T6 (symmetry).** Let `G` be a group of automorphisms of model `M` (feasibility and
objective preserved).

- (a) Lex-leader reduction by `G` keeps at least one optimum of `M`. Sketch: take an optimum.
  Its orbit is finite and every member is optimal. The lex-minimal member of the orbit satisfies
  every lex-leader row.
- (b) A `G`-invariant property (for example a count over a cohort that `G` maps to itself) holds on
  all solutions iff it holds on the reduced solutions. Sketch: every orbit has a representative with
  the same value of the property.
- (c) A non-invariant property (a per-site literal) proved on the reduced set says nothing about
  the full set.
- (d) An automorphism of a relaxation is not an automorphism of the exact model. Sketch: example 1,
  M0 versus releases.

So counts computed after symmetry breaking stay valid only if the group maps each counted cohort to
itself. Per-site fixings from a reduced model are not certificates.

**SCOPED (OR-Tools 9.15.6755, the snippet below).** CP-SAT presolve fixings are not, by default,
"true in every solution". Dual reductions keep at least one optimum. With
`keep_all_feasible_solutions_in_presolve` the tightened domains cover all feasible solutions.

```python
from ortools.sat.python import cp_model
for keep in (False, True):
    m = cp_model.CpModel()
    y = m.NewBoolVar("y"); z = m.NewIntVar(0, 5, "z")
    m.Add(z >= 2)
    m.Minimize(z + y)
    s = cp_model.CpSolver(); s.parameters.num_workers = 1
    s.parameters.fill_tightened_domains_in_response = True
    s.parameters.keep_all_feasible_solutions_in_presolve = keep
    s.parameters.stop_after_presolve = True
    s.Solve(m)
    print("keep_all=%s tightened:" % keep,
          [(v.name, list(v.domain)) for v in s.ResponseProto().tightened_variables])
```

```text
keep_all=False tightened: [('y', [0, 0]), ('z', [2, 2])]
keep_all=True tightened: [('y', [0, 1]), ('z', [2, 5])]
```

`y = 1, z = 5` is feasible, yet default presolve reports `y` fixed to 0. Reading those fixings as
exclusions would be the same error as T3, with the objective as the hidden assumption.

## 4. Certificates from ordinary results, and what needs probes

"Valid in M" means: transfer to the exact problem needs R1 and R2 (T1) and matching scope (T3).

### Free: read from an ordinary solve

| Result | What it certifies | Condition |
|---|---|---|
| Incumbent of a realized, simulated program | upper bound on `f` | none beyond the simulation |
| Incumbent of any other model | a witness of that model only (D2) | — |
| `best_objective_bound` | lower bound on `g` in `M` | lower bound on `f` only under R1, R2 |
| OPTIMAL | `g* = bound` in `M` | scoped to `M` and its assumptions |
| INFEASIBLE with `objective <= T` as a hard row | no solution of `M` at `T` | — |
| `tightened_variables` (with `fill_tightened_domains_in_response`) | domains of all feasible solutions **only** with `keep_all_feasible_solutions_in_presolve`; otherwise "some optimum exists" | presolve strength only: weak |
| INFEASIBLE under assumptions, with `sufficient_assumptions_for_infeasibility` | conditional no-good over the reported literals; not necessarily minimal | one solve; assumptions disable shared-tree workers (`docs/research/cpsat_9_15_internals.md`, section 4.3) |
| Every solution seen during search (solution callback) | each literal set in it is *possible* at that solution's objective | the "possible" side of a backbone only |

### Probes: need their own budget

Rough costs. Macro solves in today's experiment took about 0.01 s (OBSERVATION). Micro window solves
took 0.04 s to 8.8 s (OBSERVATION).

| Probe | Certifies | Solves | Cost at macro scale | Cost at micro scale |
|---|---|---|---|---|
| min and max of a count, target `T` as a hard row | `[L, U]` per cohort and encoding; use `best_objective_bound`, not the incumbent, if not OPTIMAL | 2 per (cohort, encoding) | 4 cohorts x 3 encodings x 2 = 24 solves: under a second | minutes |
| per-literal backbone at `T` | which literals are forced or excluded | at most one per literal not yet seen in a witness | 32 sites x 3 = 96 at most: about a second | 12 free literals x up to 9 s: about 2 minutes; any UNKNOWN leaves the literal open |
| pairwise joint probes | detect correlated counts (T5) | quadratic in candidates | restrict to the residual: seconds | rarely affordable |
| assumption probes for a no-good | a conditional no-good, D6 | 1 | negligible | one window solve |
| LNS neighbourhoods | better incumbents only; no proof unless the neighbourhood itself is solved OPTIMAL, and then only a scoped guarantee for it | per neighbourhood | — | the window probe already does this (`scripts/window_optimality_probe.py`, `docs/WINDOW_OPTIMALITY_PROBE.md`) |

All costs above are **CONJECTURE** beyond today's instance sizes.

## 5. Passing uncertainty downstream without giving micro every decision

Each option below keeps micro small. Each carries a failure mode that sections 2 and 3 predict.

### 5.1 Cardinality intervals plus ranked residual candidates

Macro hands `[L_k, U_k]` per cohort at target `T`, plus a ranking of sites for the free part.

- Pros: compact. Sound as constraints under R1 and R2 (T1, T5). Already the shape of the
  experiment's plan format.
- Cons: the box loses coupling (T5). The ranking is heuristic.
- Failure modes: independent per-cohort materialization lands on an infeasible corner (example 1,
  `BAAB`). Intervals computed under a heuristic objective are not certificates (counterexample B).
  The ranking follows an assumed quotient (example 1, `ABBB`).
- Mitigation: also pass the sum rows that couple cohorts, or pass a few joint witnesses (each a
  point known feasible in the macro).

### 5.2 Conditional no-goods

Pass `A and (g <= T) => not (l1 and ... and lk)`, harvested from assumption cores.

- Pros: exact, composable, cheap (one solve). The scope is explicit in the statement.
- Cons: cores are not minimal, so no-goods are weak. Their number grows. Each is tied to one target.
- Failure modes: the scope is dropped on the way downstream (example 2). A no-good from a pinned
  model is applied after micro moves the pins.

### 5.3 Scoped exclusion records, "under interface I and target T"

A record `{literal or conjunction, model id, interface hash, target, objective, pins, summaries,
proof}`. A consumer checks the scope mechanically before using it.

- Pros: misuse becomes detectable. Records can be re-proved cheaply when the scope changes.
- Cons: exact-match scopes are invalidated by nearly every change. Partial order on scopes ("this
  scope is weaker than that one") needs care: fewer pins is weaker, a different summary is
  incomparable.
- Failure modes: an incomplete scope (for example, "scratch relaxed" or "after-block shift in
  [-4, 4]" not recorded) makes a record look global.

### 5.4 Residual budget sized by certificate width

Give micro as many free literals as the certificates leave open: `sum_k (U_k - L_k)` or the
number of literals not fixed by the backbone.

- Pros: adaptive. Width zero means micro needs no encoding freedom. Width is computable from
  probes in section 4.
- Cons: wide certificates give a large residual; capping it reintroduces a heuristic. Width is
  only meaningful at a fixed target.
- Failure modes: width zero because the certificate was proved under pins or a heuristic
  objective, so micro gets no freedom where the better program lies (section 7, pinned-902 tier).

### 5.5 Distinct macro portfolios

The plan of record already asks for several portfolios via no-good cuts. Combined with 5.1 it
gives joint witnesses that partly repair T5.

- Failure mode: portfolios ranked by a heuristic objective all share its blind spot
  (counterexample B).

## 6. Open questions

| Question | Cost to answer | How to validate | What would falsify |
|---|---|---|---|
| Q1. Is there a macro objective that is a valid lower bound (max of engine floors, critical path, windowed energy) and still ranks plans usefully? **CONJECTURE: yes for this family.** | Replace the estimate by `g = max(valid floors)`; recompute the four calibration plans; minutes. | Check `g <= measured` on every measured kernel; compare rank order with measured order. | A measured kernel with `g > f` (then `g` is not a lower bound: a bug); or rank order no better than the incumbent order. |
| Q2. How wide are certified count intervals at `T = incumbent - 1` for the address family? **CONJECTURE: narrow (width <= 4) for most cohorts.** | 24 macro solves with a valid `g`; seconds. | Every verified kernel's counts lie inside the intervals. | A verified kernel outside an interval: R1 or R2 is violated. |
| Q3. Does a residual budget sized by width (5.4) contain the better kernels found by enumeration? **CONJECTURE.** | Q2 plus one materialization; minutes. | Check that the sites where 897 differs from the plan are open in the residual. | A better kernel that differs on a site the certificates fixed. |
| Q4. Is the pause count the same in every kernel of one family, so that model makespan and simulator cycles differ by a constant? **CONJECTURE.** | Count standalone pause bundles in a handful of existing kernels; minutes. | Compare the counts across encodings. | Two kernels of the same family with different pause counts. |
| Q5. How often do conditional no-goods from a pinned window survive when the pins move by a few cycles? **CONJECTURE: rarely, when the pinned op is a shared definition.** | Re-prove each no-good with pins widened by +-delta; one solve each. | Count survivors per delta. | Most no-goods survive at moderate delta: then pinned no-goods are more reusable than this note assumes. |
| Q6. Does `keep_all_feasible_solutions_in_presolve` make macro presolve fixings useful at acceptable cost? **CONJECTURE: fixings stay weak; cost small at macro size.** | Two presolve-only runs per macro; seconds. | Compare fixings and presolve time with and without it. | No fixings either way (then the option buys nothing here). |
| Q7. Do count-model classes survive if time enters only as coarse buckets (deadline buckets)? **CONJECTURE: they split into the bucket classes, no further.** | Recompute automorphisms of the bucketed macro; seconds. | Run an automorphism check on the bucketed macro, as `scheduler_rs/src/cpsat_scheduler/group_symmetry.rs` does for vector groups. | A bucketed macro that is not symmetric within a bucket. |

## 7. Background evidence from today's experiment

**OBSERVATION.** These come from a macro, materialize, micro prototype on the 32 round-3 packet
address sites (encodings `a`, `b`, `c`) of the 902-cycle kernel. The data are local, uncommitted
experiment artifacts (the shared brief, macro plan, assignment, presolve and micro result files).
They are **not reproducible from the repository** and cannot be checked from GitHub. They are cited
as observations only. Nothing in sections 1 to 6 depends on them.

- **O1.** The macro predicted nothing below 898. Its lowest estimate was 897.78, which rounds up
  to 898. That estimate came from the `k = 0` plan and from its calibration of the all-b kernel.
  The `k = 4` plan used downstream was estimated at 898.45 (899). The objective was a calibrated
  estimate: the incumbent minus savings, plus a penalty on `F` overflow with an absorb threshold,
  described in the plan file as "pessimistic for the residual". By T1 and counterexample B, "nothing below 898"
  is a statement about that estimate, not about cycles.
- **O2.** A compiler enumeration over 4 residual sites found a verified 897-cycle kernel that uses
  encoding `a` at 2 sites. Two macro plans matter. The plan with no free sites (`k = 0`) committed
  no `a` anywhere. The plan used downstream (`k = 4`) also committed no `a`, but its first cohort
  allowed up to 4 `a` among its free sites. The materializer handed 4 sites on as the residual,
  and the enumeration found the 897 inside it. So the macro's point estimate never selected `a`.
  Only its flexibility budget left `a` possible. Same shape as counterexample B.
- **O3.** Micro, pinned to a window, proved OPTIMAL (restricted) on a choice that measures 898. That
  choice is the materializer's program: `c c c c` on groups 0 to 3 and `b` on the other 28 sites.
  It is neither P1 nor all-b.
  Its scope: cycles before the window pinned, the after-block shifted as one block by at most 4,
  non-residual encodings fixed, scratch summarized as live words, one worker, 8.8 s, 2,623
  variables, 12 free encoding literals. By T4 this is neither a lower nor an upper bound; the 898
  came from realizing and simulating the choice. Micro chose `c c c c` for the residual, which is
  the program it started from. With the 897's choice (`a a b b`) fixed under the same window and pins, micro
  returned INFEASIBLE in presolve. That is a scoped exclusion (D6) that must not be promoted. See
  section 8.
- **O4.** A presolve showed that exclusions proved with every 902 operation pinned would cut off the
  P1 kernel (898 cycles; 16 site and encoding pairs, all used by P1). The cause: the offset
  broadcasts sat late in 902 and early in P1. Exclusions proved with P1 pinned would cut off the
  897. Nothing was excluded
  globally. Same shape as example 2 and T3.
- **O5.** The presolve proved 30 select-form sites interchangeable in the counts model (equal engine
  deltas and shared-activation sets), and recorded that the class splits into singletons in any
  model with deadlines or slots. Same shape as example 1 and T6 (d).

## 8. The 897 as a worked uncertainty example

**OBSERVATION.** These are decoded facts from the same experiment. They come from local experiment
branches (the enumeration lane is local branch `pilot/l5-experiment` at commit 7d9af967). Until
PR #135 merges, neither the kernels nor the replays are on GitHub. The 902 control is the kernel
of main (commit 8abd0443, contained in main 4c4cff73). Only simulator replays were run. Site groups 0 to 3 are the residual.
In the 897 and all-b kernels, every other site takes `b`.

| Kernel | Groups 0-3 | Simulator cycles | FLOW | Arithmetic (vector-op equivalents) | Peak live words (of 1,536) | FLOW before bundle 650 |
|---|---|---:|---:|---:|---:|---:|
| 897, first | `a a b b` | 897 | 848 | 6,658.75 | 1,533 | 644 |
| 897, second | `a b a b` | 897 | 848 | 6,658.75 | 1,533 | n/d |
| all-b | `b b b b` | 898 | 850 | 6,655.75 | 1,485 | 640 |
| P1 | `c b c c` (also `c` at groups 4-5, `b` elsewhere) | 898 | 840 | 6,660.75 | 1,477 | 628 |
| 902 control | `a` everywhere | 902 | 814 | 6,690.75 | 1,485 | 613 |

The second 897 has the same counts of `a` and `b` as the first, so its FLOW and arithmetic follow.
Its FLOW before bundle 650 was not measured (n/d).

Both kernels run in 897 simulator cycles, including two standalone pauses.
Against all-b, the 897 switches two
early sites from `b` to `a`. That costs 2 fewer FLOW ops and 3 more arithmetic equivalents: the
broadcast of 3 comes back, because only `a` sites read it. The changes sit at about cycles 26 to 70.

Read in this note's terms, each stage produced a different kind of statement.

1. **The macro's "nothing below 898" bounds only its own objective (D3, T1, counterexample B).** The
   objective was a calibrated estimate, not a lower bound, so R2 fails and nothing transfers. On
   static measures the 897 trades against each 898. Against all-b it has 3 more arithmetic
   equivalents and 2 fewer FLOW ops. Against P1 it has 2 fewer arithmetic equivalents and 8 more
   FLOW ops. In (arithmetic, FLOW) it is dominated by neither. But it is *unsupported*: it lies above
   the segment from all-b to P1, which gives 844 FLOW at 6,658.75 equivalents. So, among these
   kernels, no positive weighted sum of the two counts selects it, and neither does an arithmetic
   floor. An epsilon-constraint front would keep it. Against both 898s it also uses 48 to 56 more
   words of peak scratch for one fewer cycle. A trade-off in (cycles, scratch) is not a reversal of
   any dominance. Comparing such vectors is the
   topic of PR #135, not of this note.
2. **The micro's OPTIMAL holds only under its pins (D6, T3, T4).** In every kernel above, FLOW is
   full, 67 of 67 slots, in bundles 11 to 77 of the 897, all-b and 902 kernels. P1 uses 62 of the
   67 there. The `a a b b` choice needs 6 more FLOW ops than the
   micro's base program (`c c c c`, then `b`). FLOW has spare slots only after about bundle 650. A window ending at cycle 74,
   whose after-block may move by at most 4 cycles, can see that extra FLOW only as lateness.
   **OBSERVATION:** with `a a b b` fixed under the same window and pins, micro returned INFEASIBLE in
   presolve (scope: restricted). The 897's compiler schedule moves other FLOW ops out of the window,
   which the restriction forbids. This is a correct exclusion under its pins and a false one
   globally: the textbook case of D6. The micro lane attributes it to the rigid after-block; no run
   isolated that one pin. Test: widen the window to bundle 650, or release the after-block, and
   re-solve.
3. **The 897 is a feasible witness, so it gives an upper bound (D2).** It came from exact compiler
   enumeration of the residual: 81 choices for groups 0 to 3, giving 2 at 897, 77 at 898 and 2 at
   899. Each kernel was built, verified and simulated, so it is a witness of the exact problem. The
   enumeration proves nothing below 897, even inside the residual. Each choice was realized by the
   compiler's heuristic schedule, not by an exact solve, and the other 28 sites were fixed.
   The other side of the bracket is separate. Three lower bounds apply, all in simulator cycles,
   each including the two standalone pauses. Each is **SCOPED** to the 897's emitted ops (this
   family), not to the problem.
   - **Capacity floor, shifts free: 890.** `ceil(6,658.75 pooled equivalents / 7.5 per cycle) =
     888`, plus 2 pauses. This is `scripts/schedule_report.py`'s capacity floor.
   - **VALU-only floor, engine assignment fixed: 891.** `ceil(5,332 VALU ops / 6) = 889`, plus 2
     pauses. It holds only while this realization's shift decisions stay fixed. PR #135's witness
     README quotes it.
   - **Static head/tail bound, shifts and encodings free: 892.** `schedule_report.py` reports 890
     (row ALU+VALU, one cycle of head and one of tail, pooled work), plus 2 pauses. Its soundness
     argument is `verification/makespan_rows.py`.

   The strongest bound that holds with shifts free is 892. So the optimum for these emitted ops
   lies in [892, 897], and neither end is known to be tight. The quotas `a = 2, b = 30, c = 0` describe the
   observed winners, not a certified count interval (D3): no probe proved them. PR #135 ships the
   897 witness: the kernel, the 81-row enumeration CSV and a README. See PR #135,
   `docs/research/897-witness/`, once merged.
4. **The pinned exclusions would have cut off both improvements (T3, example 2).** Exclusions proved
   with every 902 op pinned would forbid P1 (898). Exclusions proved with P1 pinned would forbid
   the 897. Each is a correct conditional no-good. Promoting either to a global fact loses the next
   improvement.
5. **Scratch had 3 words of headroom.** The 897 peaks at 1,533 of 1,536 words (P1 at 1,477, all-b
   at 1,485). Two different summaries apply here, and only one of them loses the 897.
   - A **safety margin**, requiring more than 3 words of headroom, would have excluded the 897.
   - **8-word bucketing** (rounding live words up to a multiple of 8) keeps it:
     `ceil(1533 / 8) * 8 = 1,536` still fits.

   Live words is a relaxation (T4), so a margin must come from proof, not from caution.

What the example adds to sections 1 to 7: the residual the materializer handed on (groups 0 to 3,
from the earliest cohort's flexibility budget) did contain the 897's sites. The losses came from a
heuristic price (stage 1), a pinned window (stage 2) and pinned exclusions (stage 4). In each case a
scoped statement was taken for a global one. Only the exhaustive enumeration over the open
residual, plus simulation, crossed them.

## 9. Summary

- **THEOREM.** Macro certificates (bounds, counts, no-goods) transfer to the exact problem exactly
  when the macro is a relaxation (R1), its objective is a lower bound on cycles (R2), the interface
  is the same, and the target matches. Witnesses never transfer upward.
- **THEOREM.** Per-cohort count intervals are sound as constraints, never as a menu.
- **THEOREM.** Pinned or windowed proofs are conditional no-goods. A model that both pins and
  summarizes certifies neither bound.
- **THEOREM.** A quotient is safe only in the model whose automorphism it is; counts survive
  symmetry breaking only when invariant.
- **SCOPED.** Default CP-SAT presolve fixings keep one optimum, not all solutions.
- **THEOREM.** UNKNOWN carries nothing.
- **CONJECTURE.** A lower-bound macro objective plus width-sized residuals would have left the 897's
  sites open. Section 6, Q1 to Q3, tests it.
