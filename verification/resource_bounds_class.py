"""Class proof of resource-aware issue-cycle bounds (``--asap-alap-tightening energetic``,
``scheduler_rs/src/cpsat_scheduler/resource_bounds.rs``), by local lemmas.

``verification/resource_bounds.py`` (RB0 to RB3) checks the bounds on random and crafted small
graphs: tests. This file proves them for the CLASS: every dependency DAG of any size, every
capacity vector (each capacity >= 1 where it is divided by), every vector length, every
horizon, every assignment of the encoding literals (shift, vbroadcast elimination, select path,
ConstChoice encoding) and both lane models (free, pinned). Z3 cannot take "every DAG" as one
query, so the proof is a set of local lemmas, each proved by Z3 with every size symbolic, and a
composition by induction over a topological order that is ARGUED (written out below and in
docs/DOMINANCE_PRUNING.md). No lemma samples an instance.

The claim (soundness, an all-schedules claim; verification/README.md, first notion): let S be
the set of solutions of the CP-SAT model in which every issue cycle lies in the bounds that
were passed in (``asap``/``alap``; for ``energetic`` these include the symmetry-aware pass,
whose bounds hold on the solutions that satisfy the declared ordering rows). Then every
solution in S has, for every op ``o``,

    issue(o) >= issue_lb(o)                         (head)
    every lane variable of o >= lane_lb(o)          (shiftable o, shifted or not)
    exec_end(o) <= horizon - 1 - finish_tail(o)     (tail; issue(o) <= exec_end(o))

so ``tighten_asap_alap_by_resources`` (resource_bounds.rs:316) removes no solution in S.

Notation (op_times.rs): ``c`` issue cycle; a shiftable op has lanes ``L_k`` and a completion
``comp`` with ``comp >= c`` and ``comp >= L_k`` (``completion_ge_*``); ``end`` = ``comp`` if
shiftable else ``c``. Slots: a shifted op occupies its lanes on the ALU; an unshifted shiftable
op or another vector op one VALU slot at ``c``; scalar/load/store/flow ops one slot of their
engine at ``c``; selects, ConstChoices, eliminated vbroadcasts and CSE subtracts are counted
as no work by the rule (``min_work``).

Lemmas (all expected UNSAT: Z3 finds no counterexample for any value of the symbols):

* RBC1-count-step: if at most ``cap`` units fall in each cycle, the units in ``[r, t)`` are at
  most ``cap * (t - r)``: base and inductive step in ``t``, ``cap``, ``r`` symbolic.
* RBC2-ceil: ``W <= cap * L`` with ``cap >= 1`` gives ``L >= (W + cap - 1) div cap``, the
  rounding resource_bounds.rs:204 uses.
* RBC3-joint-capacity: weighting a VALU slot as VLEN units and an ALU slot as one, a cycle
  holds at most ``VLEN * valu_cap + alu_cap`` units (RowCaps::of(Joint)).
* RBC4-min-work: for every op kind the rule distinguishes and every value of the encoding
  literals, the units the op occupies on each row engine are at least ``min_work``
  (makespan_rows.rs:189). Covers: a vector op counts VLEN joint units whether or not it is
  shifted; an eliminable vbroadcast counts nothing; the rule's optional-vbroadcast set (every
  vbroadcast when anything is shiftable) contains the model's eliminable set.
* RBC5-edge-head: one dependency edge p -> o, every kind of p and o and every literal
  value, both lane models: from the induction hypothesis on p and the rows the model states
  for the edge, (a) every slot of p and ``end(p)`` are before ``c(o)``, and ``c(o) <= end(o)``;
  (b) ``c(o) >= issue_lb(p) + 1``; (c) every lane of a shiftable o is at least the rule's
  ``lane_ready(p)``; (d) ``lane_ready(p) <= issue_lb(p) + 1``.
* RBC6-node-head: one op o with the rule's definitions (``issue_lb``, ``lane_lb = min(issue_lb,
  from_producers)`` for shiftable o, ``lane_ready``): from (b), (c), (d) on every predecessor
  (``from_producers`` is attained by one of them, or 0 without predecessors) and the window
  bound, the induction hypothesis holds for o.
* RBC7-edge-tail-chain: for a dependency edge x -> s, ``end(x) < c(s) <= end(s)``, so the
  rule's ``finish_tail(x) >= finish_tail(s) + 1`` is sound given the hypothesis on s.
* RBC8-descendant-lanes: for an op i that is neither shiftable nor a vbroadcast, every lane
  variable and the issue cycle of every descendant is at least ``c(i) + 1`` (base edge and
  inductive edge, both lane models), so every slot of every descendant is after ``end(i)``.
  For a shiftable op or a vbroadcast the rule counts only unshiftable descendants, whose only
  slot is ``c(d) > end(i)`` by RBC7 chained.

Composition (ARGUED):

1. Head, induction over the topological order the rule itself uses (resource_bounds.rs:252).
   Hypothesis IH(p): ``c(p) >= issue_lb(p)``; every lane variable of a shiftable p is
   ``>= lane_lb(p)``; ``lane_lb(p) <= issue_lb(p)`` with equality when p is not shiftable;
   ``lane_ready(p) <= issue_lb(p) + 1``. Every slot of p is then ``>= lane_lb(p)``.
   For o, RBC5(a) chained along any path (``end(x) < c(y) <= end(y)``) puts every slot of
   every ancestor before ``c(o)``; IH puts it at or after the ancestor's ``lane_lb``. So for
   any r the ancestors with ``lane_lb >= r`` occupy, on each engine, at least their summed
   ``min_work`` units (RBC4) inside ``[r, c(o))``; RBC1 (by induction on t) and RBC3 bound
   those units by ``cap * (c(o) - r)``, and RBC2 gives ``c(o) >= r + ceil(W / cap)``, the
   window term (resource_bounds.rs:171-211). The input asap holds on S by definition of S,
   and RBC5(b) gives the predecessor term. RBC6 then gives IH(o).
2. Tail, induction over the reverse order (resource_bounds.rs:277). Hypothesis: ``end(d) <=
   H - 1 - finish_tail(d)``, and every slot of d is at most ``end(d)`` (lanes and the VALU
   slot by ``completion_ge_*``; the second cycle of a select on the multiply-add path is not
   a slot the rule counts, min_work 0). Base: ``end(d) <= H - 1`` because the domains of
   ``c``, the lanes and the completion are within ``[0, H - 1]`` (assumption A3). RBC7 gives
   the successor term; RBC8 puts every counted descendant's slots in ``[end(i) + 1, H - 1 -
   q]`` for the descendants with ``finish_tail >= q``, and RBC1-RBC4 give the window term.
3. ``tighten_asap_alap_by_resources`` intersects with the incoming bounds and leaves an op
   alone when the intersection is empty (then S is empty; nothing is removed either way).

Assumed, not derived (read from the code at the commit of this file; cite file:line in the
ledger):

* A1. The rows of an edge p -> o are at least the ones encoded in ``_edge_rows``: the issue
  rows ``prec_raw_*`` (model.rs:1073), ``consumer_after_completion_*`` (model.rs:1337) and the
  FMA-delay select rows of section 5d (model.rs:1812) all give ``c(o) >= end(p) + 1``,
  unconditionally in every literal; the lane rows ``shift_alu_prec_*`` (model.rs:1300) are
  unconditional in o's shift literal and give ``L_k(o) >= L_k(p) + 1`` when p is shifted and
  ``>= c(p) + 1`` otherwise (``OpTimes::lane_ready``, op_times.rs:467; same lane index,
  ``element_dep_map``). The exported-model checks in ``tests/test_cpsat_lane_model.py`` verify
  these issue and lane inequalities for every hard dependency of the exercised models
  against the scheduler's SSA records. The check uses the uncompacted rows. Redundant
  precedence compaction preserves the inequalities by implication.
* A2. Every slot the model creates is in its engine's cumulative (section 8, model.rs:1872).
  Window probes omit some intervals (``CpsatWindow::pruned_ops``). The model still runs
  energetic tightening when its mode is enabled for a probe. Alternative-group expansion
  removes every dependency touching an optional op from the bounds graph. Those optional
  ops then contribute no work to an ancestor or descendant window. The proof here covers
  the whole-program and section models with mandatory ops.
* A3. Every issue, lane and completion variable has a domain inside ``[0, horizon - 1]``
  (op_times.rs:251-264), with the same ``horizon`` passed to the rule (model.rs:738).
* A4. The rule gets the model's shiftable set (model.rs:553 and model.rs:744 use the same
  ``shiftable_set``), and the model's eliminable vbroadcasts exist only when that set is non
  empty (model.rs:1020). The greedy pipeline's call (compute_bounds.rs:107) feeds the greedy,
  not the CP-SAT domains.
* A5. Memory edges (``mem_deps``) and scratch are not used by the rule: dropping rows can only
  enlarge S, so the claim holds with or without them.
* A7. No vbroadcast is shiftable (``Opcode::can_shift_to_alu``, types.rs:316; asserted in
  resource_bounds.rs). The rule's ``lane_ready`` of an optional vbroadcast is the
  ``from_producers`` term, which a shifted vbroadcast's own lanes would not respect:
  RBC5-shiftable-vbroadcast (SAT) is the counterexample when this assumption is dropped.
* A6. The Rust code computes the definitions above (port test RB0 in resource_bounds.py; the
  correspondence is by reading resource_bounds.rs:245-296).

Run:
    uv run python -m verification.resource_bounds_class
"""

from __future__ import annotations

import time

from z3 import And, Bool, BoolVal, If, Implies, Int, Not, Or, Solver

TIMEOUT_MS = 20_000


def _solve(name: str, s: Solver, start: float) -> tuple[str, str, float, dict]:
    s.set("timeout", TIMEOUT_MS)
    r = s.check()
    stats: dict = {}
    if str(r) == "sat":
        m = s.model()
        stats["counterexample"] = {str(d): str(m[d]) for d in m.decls()}
    return name, str(r), time.time() - start, stats


# ----------------------------------------------------------------------------
# RBC1 to RBC3: counting
# ----------------------------------------------------------------------------


def check_count_step(ctx=None):
    """RBC1: N(r) = 0, N(t+1) = N(t) + n(t), 0 <= n(t) <= cap  =>  N(t) <= cap * (t - r)."""
    start = time.time()
    s = Solver(ctx=ctx)
    cap, r, t, n_t, units = (Int(x, ctx) for x in ("cap", "r", "t", "n_t", "N_t"))
    base_ok = 0 <= cap * (r - r)  # N(r) = 0
    s.add(cap >= 0, t >= r, units >= 0, units <= cap * (t - r), n_t >= 0, n_t <= cap)
    return _prove("RBC1-count-step", s, And(base_ok, units + n_t <= cap * (t + 1 - r)), start)


def check_ceil(ctx=None):
    """RBC2: W <= cap * L, cap >= 1, L >= 0  =>  (W + cap - 1) div cap <= L."""
    start = time.time()
    s = Solver(ctx=ctx)
    w, cap, length = (Int(x, ctx) for x in ("W", "cap", "L"))
    s.add(cap >= 1, length >= 0, w >= 1, w <= cap * length)
    return _prove("RBC2-ceil", s, (w + cap - 1) / cap <= length, start)


def check_joint_capacity(ctx=None):
    """RBC3: v <= V, a <= A, VLEN >= 1  =>  VLEN*v + a <= VLEN*V + A."""
    start = time.time()
    s = Solver(ctx=ctx)
    vlen, v, a, vcap, acap = (Int(x, ctx) for x in ("VLEN", "v", "a", "V", "A"))
    s.add(vlen >= 1, v >= 0, a >= 0, v <= vcap, a <= acap)
    return _prove("RBC3-joint-capacity", s, vlen * v + a <= vlen * vcap + acap, start)


# ----------------------------------------------------------------------------
# RBC4: min_work is at most what every encoding occupies
# ----------------------------------------------------------------------------

ENGINES = ("valu", "alu", "load", "store", "flow")


def _min_work(engine, opcode, shiftable, rb_optional_vb, vlen):
    """Port of makespan_rows.rs:189 for op engine `engine` (Int 0..4) and row engine name."""
    is_choice = Or(opcode == 1, opcode == 2)  # SelectChoice, ConstChoice
    vector = And(engine == 0, Not(rb_optional_vb))
    out = {
        "valu": If(And(vector, Not(shiftable)), 1, 0),
        "alu": If(engine == 1, 1, 0),
        "load": If(engine == 2, 1, 0),
        "store": If(engine == 3, 1, 0),
        "flow": If(engine == 4, 1, 0),
        "joint": If(vector, vlen, If(engine == 1, 1, 0)),
    }
    return {k: If(is_choice, 0, v) for k, v in out.items()}


def check_min_work(ctx=None):
    """RBC4: per row engine, min_work <= units occupied, for every kind and literal."""
    start = time.time()
    s = Solver(ctx=ctx)
    engine, opcode, vlen = Int("engine", ctx), Int("opcode", ctx), Int("VLEN", ctx)
    # opcode: 0 other, 1 SelectChoice, 2 ConstChoice, 3 vbroadcast
    shiftable, shifted = Bool("shiftable", ctx), Bool("shifted", ctx)
    any_shiftable = Bool("any_shiftable", ctx)
    model_elim, eliminated = Bool("model_eliminable", ctx), Bool("eliminated", ctx)
    s.add(vlen >= 1, engine >= 0, engine <= 4, opcode >= 0, opcode <= 3)
    s.add(Implies(opcode == 3, engine == 0))  # vbroadcast is a vector op
    s.add(Implies(shiftable, And(engine == 0, opcode != 1, opcode != 2, any_shiftable)))
    s.add(Implies(shifted, shiftable))
    # Model: eliminable vbroadcasts exist only with shifting on (model.rs:1020); RB treats
    # every vbroadcast as optional then (resource_bounds.rs:235).
    s.add(Implies(model_elim, And(opcode == 3, any_shiftable)))
    s.add(Implies(eliminated, model_elim))
    rb_optional = And(opcode == 3, any_shiftable)
    # Units the model's intervals occupy (section 8; choices and their optional intervals are
    # left at 0 occupied units, the weakest case).
    choice = Or(opcode == 1, opcode == 2)
    present_vector = And(engine == 0, Not(choice), Not(eliminated))
    occ = {
        "valu": If(And(present_vector, Not(shifted)), 1, 0),
        "alu": If(And(engine == 1, Not(choice)), 1, 0) + If(shifted, vlen, 0),
        "load": If(And(engine == 2, Not(choice)), 1, 0),
        "store": If(And(engine == 3, Not(choice)), 1, 0),
        "flow": If(And(engine == 4, Not(choice)), 1, 0),
    }
    occ["joint"] = vlen * occ["valu"] + occ["alu"]
    mw = _min_work(engine, opcode, shiftable, rb_optional, vlen)
    return _prove("RBC4-min-work", s, And([mw[e] <= occ[e] for e in occ]), start)


# ----------------------------------------------------------------------------
# RBC5 / RBC6: head induction step
# ----------------------------------------------------------------------------


class _Op:
    """Symbolic op: kind flags, times, one generic lane index, the rule's values."""

    def __init__(self, tag, ctx):
        n = lambda x: f"{x}_{tag}"  # noqa: E731
        self.shiftable = Bool(n("shiftable"), ctx)
        self.shifted = Bool(n("shifted"), ctx)
        self.vb_opt = Bool(n("vb_optional"), ctx)  # in the rule's optional-vbroadcast set
        self.c = Int(n("c"), ctx)
        self.lane = Int(n("lane"), ctx)  # lane k of the op, k arbitrary
        self.comp = Int(n("comp"), ctx)
        self.ilb = Int(n("issue_lb"), ctx)
        self.llb = Int(n("lane_lb"), ctx)
        self.ready = Int(n("lane_ready"), ctx)
        self.fp = Int(n("from_producers"), ctx)

    def end(self):
        return If(self.shiftable, self.comp, self.c)

    def invariants(self):
        return And(
            Implies(self.shifted, self.shiftable),
            Implies(self.shiftable, And(self.comp >= self.c, self.comp >= self.lane)),
            self.c >= 0,
            self.lane >= 0,
        )

    def slot_ge(self, bound):
        """Every slot of the op is >= bound."""
        return If(And(self.shiftable, self.shifted), self.lane >= bound, self.c >= bound)

    def slot_lt(self, bound):
        return If(And(self.shiftable, self.shifted), self.lane < bound, self.c < bound)

    def ih(self):
        """Head induction hypothesis."""
        return And(
            self.c >= self.ilb,
            Implies(self.shiftable, self.lane >= self.llb),
            self.llb <= self.ilb,
            Implies(Not(self.shiftable), self.llb == self.ilb),
            self.ready <= self.ilb + 1,
            self.ilb >= 0,
        )


def _edge_rows(p: _Op, o: _Op, pinned):
    """Rows the model states for a dependency p -> o (assumption A1)."""
    lane_ready_row = If(
        p.shiftable,
        If(pinned, o.lane >= p.lane + 1, If(p.shifted, o.lane >= p.lane + 1, o.lane >= p.c + 1)),
        o.lane >= p.c + 1,
    )
    pin = Implies(And(pinned, p.shiftable, Not(p.shifted)), p.lane == p.c)
    return And(o.c >= p.end() + 1, Implies(o.shiftable, lane_ready_row), pin)


def _edge_head(name, vb_shiftable, ctx):
    start = time.time()
    s = Solver(ctx=ctx)
    p, o = _Op("p", ctx), _Op("o", ctx)
    pinned = Bool("pinned", ctx)
    s.add(p.invariants(), o.invariants(), _edge_rows(p, o, pinned), p.ih())
    if not vb_shiftable:
        # A vbroadcast is never shiftable: Opcode::can_shift_to_alu (types.rs:316) excludes it.
        s.add(Implies(p.vb_opt, Not(p.shiftable)))
    # The rule's lane_ready of p (resource_bounds.rs:269).
    s.add(p.ready == If(p.vb_opt, p.fp, p.llb + 1))
    s.add(Implies(p.vb_opt, p.fp <= p.ilb))  # part of IH(p) for an optional vbroadcast (RBC6)
    conclusions = And(
        p.slot_lt(o.c),
        p.end() < o.c,
        o.c <= o.end(),
        o.c >= p.ilb + 1,
        Implies(o.shiftable, o.lane >= p.ready),
        p.slot_ge(p.llb),
    )
    return _prove(name, s, conclusions, start)


def check_edge_head(ctx=None):
    """RBC5: one edge p -> o; the conclusions (a) to (d) for every kind and literal."""
    return _edge_head("RBC5-edge-head", False, ctx)


def check_edge_head_shiftable_vbroadcast(ctx=None):
    """RBC5-shiftable-vbroadcast (SAT, expected): the rule relies on no vbroadcast being
    shiftable. If one were, a reader's lane could precede the rule's lane_ready of it."""
    return _edge_head("RBC5-shiftable-vbroadcast", True, ctx)


def check_node_head(ctx=None):
    """RBC6: the rule's definitions for o, given (b)-(d) on every predecessor, give IH(o).

    The maximum predecessor issue bound and the maximum lane-ready bound can come
    from different predecessors. The lane-ready predecessor is ``q``. A node without
    predecessors has ``from_producers = 0``.
    """
    start = time.time()
    s = Solver(ctx=ctx)
    o, q = _Op("o", ctx), _Op("q", ctx)
    has_preds = Bool("has_preds", ctx)
    window, asap, pred_issue = (Int(name, ctx) for name in ("window", "asap", "pred_issue"))
    s.add(o.invariants())
    # RBC5(b) holds at the predecessor attaining the issue max, and RBC5(c)-(d) at q.
    s.add(
        Implies(
            has_preds,
            And(
                o.c >= pred_issue,
                pred_issue >= q.ilb + 1,
                q.ready <= q.ilb + 1,
                Implies(o.shiftable, o.lane >= q.ready),
            ),
        )
    )
    # Window bound and input asap hold on S (composition step 1); lanes have domain >= 0.
    s.add(o.c >= window, o.c >= asap, o.c >= 0)
    # The rule (resource_bounds.rs:253-269): issue_lb is the max of these terms (>= each);
    # from_producers is q's lane_ready, or 0 without predecessors.
    s.add(o.ilb >= asap, o.ilb >= 0, o.ilb >= window)
    s.add(Implies(has_preds, o.ilb >= pred_issue))
    s.add(Or(o.ilb == asap, o.ilb == 0, o.ilb == window, And(has_preds, o.ilb == pred_issue)))
    s.add(o.fp == If(has_preds, q.ready, 0))
    s.add(o.llb == If(o.shiftable, If(o.ilb < o.fp, o.ilb, o.fp), o.ilb))
    s.add(o.ready == If(o.vb_opt, o.fp, o.llb + 1))
    goal = And(o.ih(), Implies(o.vb_opt, o.fp <= o.ilb))
    return _prove("RBC6-node-head", s, goal, start)


# ----------------------------------------------------------------------------
# RBC7 / RBC8: tail
# ----------------------------------------------------------------------------


def check_edge_tail_chain(ctx=None):
    """RBC7: edge x -> s, end(s) <= H-1-ft(s)  =>  end(x) <= H-1-(ft(s)+1), slots(x) <= end(x)."""
    start = time.time()
    sv = Solver(ctx=ctx)
    x, s_ = _Op("x", ctx), _Op("s", ctx)
    pinned = Bool("pinned", ctx)
    horizon, ft_s = Int("H", ctx), Int("ft_s", ctx)
    sv.add(x.invariants(), s_.invariants(), _edge_rows(x, s_, pinned))
    sv.add(s_.end() <= horizon - 1 - ft_s)
    goal = And(
        x.end() <= horizon - 1 - (ft_s + 1),
        If(And(x.shiftable, x.shifted), x.lane <= x.end(), x.c <= x.end()),
    )
    return _prove("RBC7-edge-tail-chain", sv, goal, start)


def check_descendant_lanes(ctx=None):
    """RBC8: i neither shiftable nor a vbroadcast: every descendant's lanes and issue > c(i).

    Base: edge i -> d. Step: edge x -> d where x is a descendant with c(x) >= c(i) + 1 and
    (shiftable x) lane(x) >= c(i) + 1.
    """
    start = time.time()
    s = Solver(ctx=ctx)
    i, x, d = _Op("i", ctx), _Op("x", ctx), _Op("d", ctx)
    pinned = Bool("pinned", ctx)
    base = Bool("base", ctx)
    s.add(i.invariants(), x.invariants(), d.invariants())
    s.add(Not(i.shiftable), Not(i.vb_opt))
    # Base edge i -> d, or inductive edge x -> d.
    s.add(Implies(base, _edge_rows(i, d, pinned)))
    s.add(
        Implies(
            Not(base),
            And(
                _edge_rows(x, d, pinned),
                x.c >= i.c + 1,
                Implies(x.shiftable, x.lane >= i.c + 1),
                Implies(And(pinned, x.shiftable, Not(x.shifted)), x.lane == x.c),
            ),
        )
    )
    goal = And(d.c >= i.end() + 1, Implies(d.shiftable, d.lane >= i.end() + 1))
    return _prove("RBC8-descendant-lanes", s, goal, start)


def check_shiftable_tail_needs_restriction(ctx=None):
    """RBC8-shiftable-source (SAT, expected): for a shiftable i, a shifted descendant's lane can
    run before end(i). This is why the rule counts only unshiftable descendants there."""
    start = time.time()
    s = Solver(ctx=ctx)
    i, d = _Op("i", ctx), _Op("d", ctx)
    s.add(i.invariants(), d.invariants(), _edge_rows(i, d, BoolVal(False, ctx)))
    s.add(i.shiftable, i.shifted, d.shiftable, d.shifted)
    s.add(d.lane < i.end() + 1)
    return _solve("RBC8-shiftable-source", s, start)


def _prove(name: str, s: Solver, goal, start: float) -> tuple[str, str, float, dict]:
    """UNSAT when ``goal`` follows from the hypotheses in ``s``. Reports ``vacuous`` (a
    failure) when the hypotheses themselves are unsatisfiable, so a lemma cannot pass by
    assuming something contradictory."""
    s.set("timeout", TIMEOUT_MS)
    if str(s.check()) != "sat":
        return name, "vacuous", time.time() - start, {}
    s.add(Not(goal))
    return _solve(name, s, start)


RESOURCE_BOUND_CLASS_CHECKS = [
    ("RBC1-count-step", "Units in [r, t) with <= cap per cycle are <= cap*(t-r) (induction step)", check_count_step),
    ("RBC2-ceil", "W <= cap*L gives L >= ceil(W/cap) as resource_bounds.rs rounds it", check_ceil),
    ("RBC3-joint-capacity", "A cycle holds <= VLEN*valu_cap + alu_cap joint units", check_joint_capacity),
    ("RBC4-min-work", "min_work is at most what every encoding of every op kind occupies", check_min_work),
    ("RBC5-edge-head", "Head step over one edge, every kind and literal, both lane models", check_edge_head),
    ("RBC6-node-head", "The rule's issue_lb, lane_lb, lane_ready keep the head hypothesis", check_node_head),
    ("RBC7-edge-tail-chain", "Tail step over one edge: end(x) < c(s) <= end(s)", check_edge_tail_chain),
    ("RBC8-descendant-lanes", "Descendants of an unshiftable op run after it, lanes included", check_descendant_lanes),
    (
        "RBC5-shiftable-vbroadcast",
        "Guard: a shiftable vbroadcast would break the head step (SAT)",
        check_edge_head_shiftable_vbroadcast,
    ),
    (
        "RBC8-shiftable-source",
        "A shifted reader's lane can precede a shiftable producer's end (SAT)",
        check_shiftable_tail_needs_restriction,
    ),
]

EXPECT_SAT = {"RBC5-shiftable-vbroadcast", "RBC8-shiftable-source"}


if __name__ == "__main__":
    import sys

    failed = 0
    for name, desc, fn in RESOURCE_BOUND_CLASS_CHECKS:
        _, result, secs, stats = fn()
        want = "sat" if name in EXPECT_SAT else "unsat"
        failed += result != want
        detail = stats.get("counterexample") if result != want else ""
        print(f"{'PASS' if result == want else 'FAIL'} [{name}] {desc}: {result} ({secs:.2f}s) {detail or ''}")
    sys.exit(1 if failed else 0)
