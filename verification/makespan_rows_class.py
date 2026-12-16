"""Class proof of the makespan rows (``--cpsat-makespan-rows``, cpsat_scheduler/makespan_rows.rs),
by local lemmas.

``verification/makespan_rows.py`` (MR1 to MR3) checks the rows on small random graphs: tests.
This file proves them for the CLASS: every dependency DAG (data and memory edges) of any size,
every capacity vector, every vector length, every value of the shift, select-path and
ConstChoice literals, both lane models. Each lemma is a Z3 query with every size symbolic;
the induction over a topological order and the per-window sum that compose them are ARGUED
(below). No lemma samples an instance.

The claim (soundness, all schedules): every row the module adds is satisfied by every
solution of the model, with the new auxiliaries (``prefix_end_k``, ``suffix_start_k``, the
chained work sums) set to their least / greatest admissible values. So the rows remove no
solution.

Notation as in op_times.rs: ``c`` issue, lanes ``L``, ``comp`` completion (shiftable ops),
``fma = c + 1`` (selects with a multiply_add cycle variable), ``M`` makespan. Static paths
(makespan_rows.rs:128): ``head(o) = max(head(p) + lat)``, ``tail(o) = max(tail(s) + lat)``,
``lat`` 1 on data edges except 0 out of an eliminable vbroadcast, and the memory edge's own
latency (0 for WAR or ordered WAW, 1 otherwise).

Lemmas (expected UNSAT unless marked SAT):

* MRC1-head-edge: for an edge p -> o of any kind (data, memory, out of an eliminable
  vbroadcast, out of a select on either path, shifted or not, free or pinned lanes), if every
  time variable of p (``c``, lanes, completion) is ``>= head(p)`` and ``fma(p) >= head(p) + 1``,
  then every time variable of o is ``>= head(p) + lat``. With ``head(o)`` the maximum over the
  predecessors (attained by one of them) every variable of o is ``>= head(o)``.
* MRC2-tail-edge: for an edge o -> s of any kind, if ``c(s) <= M - 1 - tail(s)`` then ``c(o)``,
  ``comp(o)`` and every lane of o are ``<= M - 1 - (tail(s) + lat)`` and ``fma(o) <= M -
  (tail(s) + lat)``. Base (a sink): ``max_cycle`` covers ``c``, ``comp`` and ``fma``
  unconditionally (model.rs:3655-3667), lanes are at most ``comp``.
* MRC3-count: at most ``cap`` units per cycle in ``[a, b]`` gives ``units <= cap * (b - a + 1)``
  (base and step of the induction over ``b``). The lemma also covers the constant row's
  rounding and the joint per-cycle capacity ``VLEN * VALU + ALU``.
* MRC4-op-work: ``op_work`` (makespan_rows.rs:331) is at most the units the op occupies on
  each engine for every literal value: a shiftable op, a SelectChoice on any path (Flow
  only; VALU work is left out), a ConstChoice in every mode (binary Load/AddImm, N-way Load,
  AddImm, ALU derivations, forced), and ordinary ops on their own engine. The same
  lemma checks that ``min_work`` is a lower bound for each engine and the joint row.
* MRC5-prefix-end: each finish term ``v`` of an op (issue, completion: ``early = 0``;
  ``fma``: ``early = 1``) satisfies ``M >= v + 1 + max(0, tail - early)``, so ``prefix_end_k =
  max of the finish terms`` satisfies ``makespan_ge_prefix_end_k`` (the term of the op that
  attains the maximum dominates ``min_tail``), and every slot of a prefix op is in ``[0,
  prefix_end_k]``.
* MRC5-fma-without-early (SAT): the same row with ``early = 0`` for the multiply_add term is
  violated (a select on the vselect path at ``M - 1 - tail``), so the check can tell.
* MRC6-suffix-start: ``suffix_start_k = min start`` (lanes when shifted, issue otherwise) is
  in its domain ``[k * BUCKET_CYCLES, horizon - 1]`` because every candidate start is at
  least its head and at most ``M - 1 <= horizon - 1``. The suffix minimum is at most every
  such start and therefore at most every occupied slot (a select's later FMA slot also
  follows its issue cycle).

Composition (ARGUED): (1) heads by induction over the topological order with MRC1, tails by
induction over the reverse order with MRC2: every slot of o lies in ``[head(o), M - 1 -
tail(o)]`` (the multiply_add slot in ``[head + 1, M - tail]``, but its VALU work is not
counted). (2) A window ``head >= t`` / ``tail >= q`` then holds its ops' slots in ``[t, M - 1 -
q]``; MRC4 bounds the counted work by the occupied units, MRC3 by ``cap * (M - t - q)``: the
constant row with ``min_work`` and the literal rows with ``op_work``. (3) The bucketed energy rows are the same count over ``[0, prefix_end_k]``
and ``[suffix_start_k, M - 1]`` (MRC5, MRC6); the chain rows hold for a max / min over
growing sets; the work sums are exact and within ``[0, max_total]`` (each ``op_work`` is
non-negative).

The projected floor uses these facts conditional on each op being present. In
``adjacent_floor``, a mandatory neighbor or one in the same form is then present.
For another group the maximum lag over neighbors in its selected form suffices,
so their minimum is safe. A form without relevant edges contributes zero.
If the union is cyclic, the fallback only propagates distances from mandatory
neighbors or within the same form. MRC7 checks that the sum of two groups' minimum
demands is bounded by the sum for the selected forms. Add the same inequality
independently for each additional group.

Sweep composition (ARGUED). After inserting all ops with head >= t, let W(q) be
their mandatory demand at tail >= q plus each group's minimum at that threshold.
Between distinct heads W is unchanged, so only the largest t in each interval matters.

* In descending order of unit tails, the k-th tail is >= q iff at least k units
  meet q. Use -1 for a missing rank. MRC8-rank checks that taking the minimum
  k-th tail over two forms preserves this equivalence for the minimum count.
  Fold over forms, then count the qualifying ranks for the group's share of W(q).
* A tree leaf with w > 0 slots scores cap*q + w. Empty leaves score zero. At a
  merge, every left threshold gains all right slots. MRC9-merge checks that an
  occupied bin beats any given cutoff in the parent iff one child has such a bin
  after that adjustment. Induct up the tree for the maximum, then descend left first with
  cutoff cap*(k-1) to find the smallest q attaining k = ceil(max_score / cap).
  An unoccupied bin below the next occupied one has the same suffix work and a
  smaller q. Higher empty bins have no work and cannot justify a bound. Thus
  the root gives exactly max(q + ceil(W(q) / cap)) for W(q) > 0.

Saturated windows (MRC10). For an unprojected single-engine window each
mandatory unit occupies its issue cycle. Sort the W clocks by distance from
the first tick, then repeat from the last tick. In either order the j-th
slot (zero based) at distance d implies j + 1 <= C*(d + 1) by MRC3. MRC10
proves the distance is at least floor(j/C), and the induction step for
summing these minima. Starting from D(0) = 0, the total distance is at
least D(W) = C*k*(k-1)/2 + r*k for W = C*k + r, 0 <= r < C. Subtracting
from the last tick or adding to the first gives the two Rust inequalities.
With r = 0 and the window exactly k ticks wide they coincide.

Assumed, not derived (file:line at the commit of this file):

* A1. Edge rows as encoded in ``_edge``: ``c(o) >= end(p) + 1`` for every data edge,
  unconditionally (model.rs:1073, 1337; +1 more after an FMA-delay select, 1812); lane rows
  ``>= L(p) + 1`` (p shifted) or ``>= c(p) + 1`` (otherwise), unconditional in o's shift
  (model.rs:1300); memory edges ``c(o) >= c(p) + lat`` between memory ops, which are never
  shifted or selects (model.rs:1083, op_times.rs ``memory_access``).
* A2. ``max_cycle >= c, comp, fma`` for every op, unconditionally, and ``M = max_cycle + 1``
  (model.rs:3651-3667); ``M <= horizon`` in the same section; ``fma = c + 1``
  (``select_fma_end``); ``comp >= c, L``.
* A3. Every interval op_work counts is in its engine's cumulative (model.rs:1872-2177,
  ALU derivations at 1995). Not true of a window probe's pruned ops.
* A4. The classes passed (model.rs:4379) are the model's shiftable and eliminable sets, and
  the N-way literal vector is (Load, AddImm, ALU derivations...) (model.rs:1495-1510).
* A5. The Rust code computes the paths, thresholds and sums as stated (port tests MR1-MR3).

Run:
    uv run python -m verification.makespan_rows_class
"""

from __future__ import annotations

import time

from z3 import And, Bool, If, Implies, Int, Not, Or, Solver

TIMEOUT_MS = 20_000


def _result(name: str, s: Solver, start: float) -> tuple[str, str, float, dict]:
    s.set("timeout", TIMEOUT_MS)
    r = s.check()
    stats: dict = {}
    if str(r) == "sat":
        m = s.model()
        stats["model"] = {str(d): str(m[d]) for d in m.decls()}
    return name, str(r), time.time() - start, stats


def _prove(name: str, s: Solver, goal, start: float) -> tuple[str, str, float, dict]:
    """UNSAT when ``goal`` follows; ``vacuous`` when the hypotheses are unsatisfiable."""
    s.set("timeout", TIMEOUT_MS)
    if str(s.check()) != "sat":
        return name, "vacuous", time.time() - start, {}
    s.add(Not(goal))
    return _result(name, s, start)


class _Op:
    def __init__(self, tag, ctx):
        n = lambda x: f"{x}_{tag}"  # noqa: E731
        self.shiftable = Bool(n("shiftable"), ctx)
        self.shifted = Bool(n("shifted"), ctx)
        self.select = Bool(n("select"), ctx)  # a select with a multiply_add cycle variable
        self.fma_path = Bool(n("fma_path"), ctx)
        self.fma_delay = Bool(n("fma_delay"), ctx)  # result at c + 2 on the multiply-add path
        self.memory = Bool(n("memory"), ctx)
        self.vb_elim = Bool(n("eliminable_vb"), ctx)
        self.c = Int(n("c"), ctx)
        self.lane = Int(n("lane"), ctx)
        self.comp = Int(n("comp"), ctx)
        self.fma = Int(n("fma"), ctx)

    def end(self):
        return If(self.shiftable, self.comp, self.c)

    def invariants(self):
        return And(
            Implies(self.shifted, self.shiftable),
            Implies(self.shiftable, And(Not(self.select), Not(self.memory), Not(self.vb_elim))),
            Implies(self.memory, And(Not(self.select), Not(self.vb_elim))),
            Implies(self.vb_elim, Not(self.select)),
            Implies(self.fma_delay, self.select),
            self.comp >= self.c,
            self.comp >= self.lane,
            self.fma == self.c + 1,
            self.c >= 0,
            self.lane >= 0,
        )

    def time_vars(self):
        """Variables that carry a slot or a finish term (lanes only for shiftable ops)."""
        return [self.c, self.comp, self.lane]


def _edge(p: _Op, o: _Op, memory_edge, mem_lat, pinned):
    """Rows of the model for an edge p -> o (assumption A1)."""
    data = And(
        o.c >= p.end() + 1 + If(And(p.fma_delay, p.fma_path), 1, 0),
        Implies(
            o.shiftable,
            If(
                p.shiftable,
                If(Or(pinned, p.shifted), o.lane >= p.lane + 1, o.lane >= p.c + 1),
                o.lane >= p.c + 1,
            ),
        ),
        Implies(And(pinned, p.shiftable, Not(p.shifted)), p.lane == p.c),
    )
    mem = And(p.memory, o.memory, Or(mem_lat == 0, mem_lat == 1), o.c >= p.c + mem_lat)
    return If(memory_edge, mem, data)


def _lat(p: _Op, memory_edge, mem_lat):
    return If(memory_edge, mem_lat, If(p.vb_elim, 0, 1))


def check_head_edge(ctx=None):
    """MRC1: every time variable of o >= head(p) + lat, given the hypothesis on p."""
    start = time.time()
    s = Solver(ctx=ctx)
    p, o = _Op("p", ctx), _Op("o", ctx)
    memory_edge, mem_lat, pinned, head_p = (
        Bool("memory_edge", ctx),
        Int("mem_lat", ctx),
        Bool("pinned", ctx),
        Int("head_p", ctx),
    )
    s.add(p.invariants(), o.invariants(), _edge(p, o, memory_edge, mem_lat, pinned))
    s.add(head_p >= 0, p.c >= head_p, p.comp >= head_p, Implies(p.shiftable, p.lane >= head_p))
    bound = head_p + _lat(p, memory_edge, mem_lat)
    goal = And(o.c >= bound, o.comp >= bound, o.fma >= bound + 1, Implies(o.shiftable, o.lane >= bound))
    return _prove("MRC1-head-edge", s, goal, start)


def check_tail_edge(ctx=None):
    """MRC2: c(s) <= M - 1 - tail(s) bounds every time variable of o by tail(s) + lat."""
    start = time.time()
    sv = Solver(ctx=ctx)
    o, s_ = _Op("o", ctx), _Op("s", ctx)
    memory_edge, mem_lat, pinned = Bool("memory_edge", ctx), Int("mem_lat", ctx), Bool("pinned", ctx)
    makespan, tail_s = Int("M", ctx), Int("tail_s", ctx)
    sv.add(o.invariants(), s_.invariants(), _edge(o, s_, memory_edge, mem_lat, pinned))
    sv.add(tail_s >= 0, s_.c <= makespan - 1 - tail_s)
    # Lanes of a shiftable op are at most its completion (invariant); a memory op has none.
    q = tail_s + _lat(o, memory_edge, mem_lat)
    goal = And(
        o.c <= makespan - 1 - q,
        Implies(o.shiftable, And(o.comp <= makespan - 1 - q, o.lane <= makespan - 1 - q)),
        Implies(o.select, o.fma <= makespan - q),
    )
    return _prove("MRC2-tail-edge", sv, goal, start)


def check_count(ctx=None):
    """MRC3: count step over [a, b] and the rounding of the constant row."""
    start = time.time()
    s = Solver(ctx=ctx)
    cap, a, b, units, n_b, w, length = (Int(x, ctx) for x in ("cap", "a", "b", "U", "n_b", "W", "L"))
    vlen, valu, alu, valu_cap, alu_cap = (Int(x, ctx) for x in ("VLEN", "valu", "alu", "valu_cap", "alu_cap"))
    s.add(cap >= 1, b >= a - 1, units <= cap * (b - a + 1), n_b >= 0, n_b <= cap)
    s.add(length >= 0, w >= 1, w <= cap * length)
    s.add(vlen >= 1, valu >= 0, alu >= 0, valu <= valu_cap, alu <= alu_cap)
    goal = And(
        units + n_b <= cap * (b + 1 - a + 1),
        (w + cap - 1) / cap <= length,
        vlen * valu + alu <= vlen * valu_cap + alu_cap,
    )
    return _prove("MRC3-count", s, goal, start)


def check_op_work(ctx=None):
    """MRC4: both work tables underestimate occupied units for every op kind and encoding."""
    start = time.time()
    s = Solver(ctx=ctx)
    vlen = Int("VLEN", ctx)
    kind = Int("kind", ctx)  # 0 other, 1 shiftable, 2 SelectChoice, 3 ConstChoice
    engine = Int("engine", ctx)  # 0 valu 1 alu 2 load 3 store 4 flow
    eliminable = Bool("eliminable_vb", ctx)
    eliminated = Bool("eliminated", ctx)
    shift, fma_lit = Bool("shift", ctx), Bool("fma", ctx)
    sel_mode = Int("select_mode", ctx)  # 0 never (vselect), 1 always (fma), 2 chosen
    const_mode = Int("const_mode", ctx)  # 0 force load, 1 force add_imm, 2 binary, 3 n-way
    add_imm = Bool("add_imm", ctx)  # binary literal
    n_load, n_imm, n_alu = Int("n_load", ctx), Int("n_imm", ctx), Int("n_alu", ctx)  # n-way literals
    s.add(vlen >= 1, kind >= 0, kind <= 3, engine >= 0, engine <= 4)
    s.add(sel_mode >= 0, sel_mode <= 2, const_mode >= 0, const_mode <= 3)
    s.add(Implies(kind == 1, engine == 0), Implies(eliminable, And(kind == 0, engine == 0)))
    s.add(Implies(eliminated, eliminable))
    s.add(n_load >= 0, n_imm >= 0, n_alu >= 0, n_load <= 1, n_imm <= 1, n_load + n_imm + n_alu == 1)
    on_fma = Or(sel_mode == 1, And(sel_mode == 2, fma_lit))
    # Occupied units (model section 8; select VALU slots and other optional extras ignored).
    occ = {
        "valu": If(kind == 1, If(shift, 0, 1), If(And(kind == 0, engine == 0, Not(eliminated)), 1, 0)),
        "alu": If(kind == 1, If(shift, vlen, 0), If(And(kind == 0, engine == 1), 1, 0))
        + If(And(kind == 3, const_mode == 3), n_alu, 0),
        "load": If(And(kind == 0, engine == 2), 1, 0)
        + If(
            kind == 3, If(const_mode == 0, 1, If(const_mode == 2, If(add_imm, 0, 1), If(const_mode == 3, n_load, 0))), 0
        ),
        "store": If(And(kind == 0, engine == 3), 1, 0),
        "flow": If(And(kind == 0, engine == 4), 1, 0)
        + If(And(kind == 2, Not(on_fma)), 1, 0)
        + If(
            kind == 3, If(const_mode == 1, 1, If(const_mode == 2, If(add_imm, 1, 0), If(const_mode == 3, n_imm, 0))), 0
        ),
    }
    # op_work (makespan_rows.rs:331).
    work = {
        "valu": If(kind == 1, If(shift, 0, 1), If(And(kind == 0, engine == 0, Not(eliminable)), 1, 0)),
        "alu": If(kind == 1, If(shift, vlen, 0), If(And(kind == 0, engine == 1), 1, 0))
        + If(And(kind == 3, const_mode == 3), n_alu, 0),
        "load": If(And(kind == 0, engine == 2), 1, 0)
        + If(
            kind == 3, If(const_mode == 0, 1, If(const_mode == 2, If(add_imm, 0, 1), If(const_mode == 3, n_load, 0))), 0
        ),
        "store": If(And(kind == 0, engine == 3), 1, 0),
        "flow": If(And(kind == 0, engine == 4), 1, 0)
        + If(kind == 2, If(sel_mode == 0, 1, If(sel_mode == 2, If(fma_lit, 0, 1), 0)), 0)
        + If(
            kind == 3, If(const_mode == 1, 1, If(const_mode == 2, If(add_imm, 1, 0), If(const_mode == 3, n_imm, 0))), 0
        ),
    }
    # min_work uses only unconditional work. A shiftable op still occupies VLEN units
    # in the joint row, regardless of the engine it chooses.
    minimum = {resource: If(kind == 0, work[resource], 0) for resource in work}
    minimum_joint = If(Or(kind == 1, And(kind == 0, engine == 0, Not(eliminable))), vlen, minimum["alu"])
    occupied_joint = vlen * occ["valu"] + occ["alu"]
    goal = And(
        *(And(work[e] >= 0, work[e] <= occ[e], minimum[e] >= 0, minimum[e] <= occ[e]) for e in work),
        minimum_joint >= 0,
        minimum_joint <= occupied_joint,
    )
    return _prove("MRC4-op-work", s, goal, start)


def _prefix_end(name, early_fma, ctx):
    start = time.time()
    s = Solver(ctx=ctx)
    o = _Op("o", ctx)
    makespan, tail = Int("M", ctx), Int("tail", ctx)
    s.add(o.invariants(), tail >= 0)
    # Path bounds of o (MRC2 composed) and the max_cycle rows (A2).
    q = tail
    s.add(o.c <= makespan - 1 - q, o.comp <= makespan - 1 - q, o.fma <= makespan - q)
    s.add(o.c <= makespan - 1, o.comp <= makespan - 1, o.fma <= makespan - 1)

    def ok(v, early):
        slack = If(tail - early > 0, tail - early, 0)
        return makespan >= v + 1 + slack

    goal = And(ok(o.c, 0), Implies(o.shiftable, ok(o.comp, 0)), Implies(o.select, ok(o.fma, early_fma)))
    return _prove(name, s, goal, start)


def check_prefix_end(ctx=None):
    """MRC5: every finish term v has M >= v + 1 + max(0, tail - early)."""
    return _prefix_end("MRC5-prefix-end", 1, ctx)


def check_prefix_end_without_early(ctx=None):
    """MRC5-fma-without-early (SAT): early = 0 for the multiply_add term is too strong."""
    return _prefix_end("MRC5-fma-without-early", 0, ctx)


def check_suffix_start(ctx=None):
    """MRC6: each candidate start is in the suffix domain and bounds any later FMA slot."""
    start = time.time()
    s = Solver(ctx=ctx)
    o = _Op("o", ctx)
    makespan, horizon, head, lo = (Int(n, ctx) for n in ("M", "H", "head", "lo"))
    s.add(o.invariants(), head >= lo, lo >= 0, makespan <= horizon)
    s.add(o.c >= head, o.comp >= head, Implies(o.shiftable, o.lane >= head))  # MRC1 composed
    s.add(o.c < makespan, o.comp < makespan, Implies(o.select, o.fma < makespan))
    # For a shifted op, lane stands for an arbitrary one of its lanes. For a select,
    # the issue is the start on both paths, and any separate FMA slot follows that start.
    candidate = If(And(o.shiftable, o.shifted), o.lane, o.c)
    goal = And(lo <= candidate, candidate < horizon, candidate < makespan, Implies(o.select, o.fma >= candidate))
    return _prove("MRC6-suffix-start", s, goal, start)


def _projected_demand(use_max, ctx):
    start = time.time()
    s = Solver(ctx=ctx)
    s.set("rlimit", 100_000)
    mandatory, capacity = (Int(name, ctx) for name in ("mandatory", "capacity"))
    actual = mandatory
    projected = mandatory
    s.add(mandatory >= 0)
    for group in range(2):
        first, second = (Int(f"work_{group}_{k}", ctx) for k in range(2))
        choose_first = Bool(f"choose_{group}_0", ctx)
        s.add(first >= 0, second >= 0)
        actual += If(choose_first, first, second)
        comparison = first >= second if use_max else first <= second
        projected += If(comparison, first, second)
    s.add(capacity >= actual)
    tag = "MRC7-max-over-forms" if use_max else "MRC7-min-over-forms"
    return _prove(tag, s, capacity >= projected, start)


def check_projected_minimum(ctx=None):
    return _projected_demand(False, ctx)


def check_projected_maximum(ctx=None):
    return _projected_demand(True, ctx)


def check_projected_rank(ctx=None):
    """One rank k and one threshold q, including ranks absent from a form."""
    start = time.time()
    s = Solver(ctx=ctx)
    k, q, a, b, wa, wb = (Int(name, ctx) for name in ("k", "q", "tail_a", "tail_b", "work_a", "work_b"))
    s.add(k >= 1, q >= 0, a >= -1, b >= -1, wa >= 0, wb >= 0)
    s.add((a >= q) == (wa >= k), (b >= q) == (wb >= k))
    goal = (If(a <= b, a, b) >= q) == (If(wa <= wb, wa, wb) >= k)
    return _prove("MRC8-rank", s, goal, start)


def check_tail_merge(ctx=None):
    """Check TailTree's merge and first_above descent even when one child is empty."""
    start = time.time()
    s = Solver(ctx=ctx)
    left, right, ls, rs, cutoff = (Int(name, ctx) for name in ("left", "right", "score_l", "score_r", "cutoff"))
    for slots, score in ((left, ls), (right, rs)):
        s.add(slots >= 0, score >= slots, Implies(slots == 0, score == 0))
    total = left + right
    merged = If(ls + right >= rs, ls + right, rs)
    # The effective cutoff already subtracts the slots to the right of this subtree.
    hit = Or(And(left > 0, ls > cutoff - right), And(right > 0, rs > cutoff))
    goal = And(merged >= total, Implies(total == 0, merged == 0), And(total > 0, merged > cutoff) == hit)
    return _prove("MRC9-merge", s, goal, start)


def check_saturated_window(ctx=None):
    """MRC10: minimum distance by rank and the sum through a partial batch."""
    start = time.time()
    s = Solver(ctx=ctx)
    c, k, r, d = (Int(name, ctx) for name in ("C", "k", "r", "distance"))
    j = c * k + r
    s.add(c > 0, k >= 0, 0 <= r, r < c, d >= 0, j + 1 <= c * (d + 1))

    # Double D to keep this polynomial. Consecutive integers k and k-1
    # have an even product, so the integer division in Rust is exact.
    def twice(batches, remainder):
        return c * batches * (batches - 1) + 2 * remainder * batches

    after = If(r + 1 == c, twice(k + 1, 0), twice(k, r + 1))
    goal = And(d >= k, after == twice(k, r) + 2 * k, Implies(r == 0, twice(k, r) == j * (k - 1)))
    return _prove("MRC10-saturated-window", s, goal, start)


MAKESPAN_ROW_CLASS_CHECKS = [
    ("MRC1-head-edge", "Head step over one edge of any kind: every time variable >= head", check_head_edge),
    ("MRC2-tail-edge", "Tail step over one edge of any kind: every time variable <= M - 1 - tail", check_tail_edge),
    ("MRC3-count", "Units in a window of cycles are at most cap times its length; rounding", check_count),
    ("MRC4-op-work", "Both work tables are lower bounds for every kind and encoding", check_op_work),
    ("MRC5-prefix-end", "makespan_ge_prefix_end holds for every finish term", check_prefix_end),
    (
        "MRC5-fma-without-early",
        "Guard: counting the multiply_add term without its early cycle is unsound (SAT)",
        check_prefix_end_without_early,
    ),
    ("MRC6-suffix-start", "suffix_start is in its domain and below every suffix slot", check_suffix_start),
    ("MRC7-min-over-forms", "Selected work covers the sum of each group's minimum", check_projected_minimum),
    ("MRC7-max-over-forms", "Guard: charging the maximum over forms is unsound (SAT)", check_projected_maximum),
    ("MRC8-rank", "Minimum tail by rank yields the minimum window demand", check_projected_rank),
    ("MRC9-merge", "A merge preserves whether any occupied tail beats a cutoff", check_tail_merge),
    ("MRC10-saturated-window", "Minimum sum of distances from either end of a window", check_saturated_window),
]

EXPECT_SAT = {"MRC5-fma-without-early", "MRC7-max-over-forms"}


if __name__ == "__main__":
    import sys

    failed = 0
    for name, desc, fn in MAKESPAN_ROW_CLASS_CHECKS:
        _, result, secs, stats = fn()
        want = "sat" if name in EXPECT_SAT else "unsat"
        failed += result != want
        detail = stats.get("model") if result != want else ""
        print(f"{'PASS' if result == want else 'FAIL'} [{name}] {desc}: {result} ({secs:.2f}s) {detail or ''}")
    sys.exit(1 if failed else 0)
