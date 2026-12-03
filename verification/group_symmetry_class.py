"""Checked group symmetry (``--cpsat-symmetry-rows checked``, cpsat_scheduler/group_symmetry.rs):
what is proved for the class, and a counterexample to the claim as implemented.

The claim is a PRESERVATION claim (verification/README.md, second notion), not an
all-schedules claim: the anchor chain ``anchor(G_1) <= anchor(G_2) <= ...`` removes schedules,
but for every feasible schedule it keeps one of the same objective value, so the optimum of
the model is unchanged. It rests on one premise, P: for every pair (representative r, member
g) the check accepts, the swap ``sigma_rg`` (k-th op of r <-> k-th op of g, every other op
fixed, applied to every variable of those ops) is an automorphism of the model: it maps the
feasible set onto itself and leaves the objective unchanged. The domain union
(``symmetric_domains``) is part of making P true; it only widens domains, so the model it
gives contains the one without it (the bounds it widens are either implied by the rows,
which admit nothing new, or the greedy ALAP cap, a heuristic restriction it relaxes).

Proved for the class (Z3, every size symbolic), given P:

* GSC1-conjugation: the swap of two non-representative members g, h equals
  ``sigma_rg . sigma_rh . sigma_rg``, so every transposition of the orbit, hence every
  permutation, is a composition of checked swaps and an automorphism. Groups and positions
  are uninterpreted; the orbit size is unbounded.
* GSC2-lex-descent: if the anchor times violate the chain at i (``t_i > t_{i+1}``), the
  swap of members i and i+1 gives a sequence that is lexicographically smaller and equal
  before i. A feasible optimal schedule whose anchor sequence is lexicographically least
  (a least element exists: the sequences are integer vectors in a finite box) therefore
  satisfies the chain (ARGUED: one line, the existence of the least element).
* GSC3-orbits-independent: a swap within one orbit fixes every op of another orbit's
  groups, so sorting the orbits one after another keeps the earlier chains.

Premise P (ARGUED, per row family of model.rs, against the data check_identical compares):
the row audit is a written argument. The counterexample below applies to the previous check:

* GSC-keep-live-reader (COUNTEREXAMPLE, an instance; expected SAT then UNSAT): the check
  compares the readers of a group's ops only over ``dep_ids`` (group_symmetry.rs:189-194),
  and ``dep_ids`` come from ``srcs`` alone (emit_ssa.rs:1295). The scratch rows of the model
  also count a ``keep_live`` entry and a SelectChoice's ``delta_vreg`` as reads
  (``scratch_readers_by_vreg``, model.rs:304; round_budget.rs:56). An op outside both
  groups that keeps a value of group A live, with nothing keeping B's corresponding value
  live, is invisible to the check, so the swap is not an automorphism. Instance: two groups
  ``vload -> vstore``, and a third (singleton-size-3) group ``X1 -> X2 -> K`` whose last op
  K has ``keep_live = [A's vload value]``. Scratch 12 words (two vectors do not fit). Without
  the chain the optimum is 3 cycles (B first); with the chain ``c(load_A) <= c(load_B)``
  (ties order members by index, model.rs:1210) no 3-cycle schedule exists: optimum 4. The
  corrected check counts every scratch reader (``srcs``, ``delta_vreg``, ``keep_live``,
  alias-resolved) with its role (group_symmetry.rs ``Context::readers``, fixed with this file;
  Rust test ``test_a_keep_live_reader_of_one_group_breaks_the_symmetry``).

Audit of P after the fix (ARGUED; row family of model.rs -> per-op data it reads -> where
check_identical compares it or why it is symmetric):

* domains (asap/alap, greedy ALAP cap, resource and scratch tightening; lanes, completion,
  multiply_add and CSE-subtract domains derive from them) -> unioned by ``symmetric_domains``
  on both the tightened and the untightened maps (model.rs:918, 926).
* precedence (``prec_raw``, ``prec_delta``, lane rows, ``consumer_after_completion``, FMA-delay
  selects, vbroadcast elimination) -> mapped dependency sets for unconditional, vselect-only,
  and FMA-only edges, opcode (shiftability), ``sub_temp`` and ``delta_vreg`` presence (select
  delay), structure (eliminable vbroadcasts). Each conditional edge to a fixed reader keeps
  its form guard.
* memory ordering -> incoming and outgoing ``mem_deps`` with their kind, both directions.
* engine cumulatives -> engine, opcode, select and const encodings.
* ConstChoice derivations -> encodings with producers mapped, and derivation users compared
  per encoding so a fixed consumer's distinct enforcement literals cannot be interchanged.
* CSE groups -> mapped position by position.
* scratch -> destination widths, vector-group lanes and aliases, and every reader with its
  role (operand, delta, keep_live), resolved with the model's scratch alias resolver.
  Each one-form scratch read keeps its form guard under the swap.
  Write aliases spanning a candidate group boundary are rejected because they could couple
  a moved value to a fixed lane in a scratch-pool interval.
* objective -> makespan and a sum of completion cycles with equal weights: symmetric.
* excluded by the gate at model.rs:909 (no checked rows at all): window probes, forced
  shifts, live-ins, live-outs, live-throughs, dead-store hints. The tuning validator also
  requires symmetry mode ``none`` when any per-site encoding restrictions are present.

Run:
    uv run python -m verification.group_symmetry_class
"""

from __future__ import annotations

import time

from z3 import (
    And,
    Const,
    DeclareSort,
    ForAll,
    Function,
    If,
    Implies,
    Int,
    IntSort,
    Not,
    Or,
    Solver,
    Sum,
)

TIMEOUT_MS = 20_000


def _result(name: str, s: Solver, start: float) -> tuple[str, str, float, dict]:
    s.set("timeout", TIMEOUT_MS)
    r = s.check()
    return name, str(r), time.time() - start, {}


def _prove(name: str, s: Solver, goal, start: float) -> tuple[str, str, float, dict]:
    s.set("timeout", TIMEOUT_MS)
    if str(s.check()) != "sat":
        return name, "vacuous", time.time() - start, {}
    s.add(Not(goal))
    return _result(name, s, start)


# ----------------------------------------------------------------------------
# GSC1 to GSC3: the sorting argument, given P
# ----------------------------------------------------------------------------


def check_conjugation(ctx=None):
    """GSC1: sigma_gh = sigma_rg . sigma_rh . sigma_rg on every op, for groups r, g, h distinct.

    An op is (group, position) or shared. sigma_ab maps (a, k) -> (b, k), (b, k) -> (a, k),
    anything else to itself. Groups are an uninterpreted sort; positions are integers.
    """
    start = time.time()
    s = Solver(ctx=ctx)
    group = DeclareSort("Group", ctx)
    r, g, h = (Const(n, group) for n in ("r", "g", "h"))
    x = Const("x", group)  # the op's group (when it is in a group)
    in_group = Int("in_group", ctx)  # 1 when the op is in a group

    def swap(a, b, grp):
        return If(grp == a, b, If(grp == b, a, grp))

    s.add(r != g, r != h, g != h, Or(in_group == 0, in_group == 1))
    lhs = If(in_group == 1, swap(g, h, x), x)
    rhs = If(in_group == 1, swap(r, g, swap(r, h, swap(r, g, x))), x)
    return _prove("GSC1-conjugation", s, lhs == rhs, start)


def check_lex_descent(ctx=None):
    """GSC2: swapping an inverted adjacent pair (i, i+1) gives a lexicographically smaller
    anchor sequence that agrees before i. Sequences are arrays over an unbounded index."""
    start = time.time()
    s = Solver(ctx=ctx)
    t = Function("t", IntSort(ctx), IntSort(ctx))
    i, j = Int("i", ctx), Int("j", ctx)

    def t2(k):
        return If(k == i, t(i + 1), If(k == i + 1, t(i), t(k)))

    s.add(i >= 0, t(i) > t(i + 1))
    goal = And(
        ForAll([j], Implies(And(j >= 0, j < i), t2(j) == t(j))),
        t2(i) < t(i),
        t2(i + 1) > t2(i),  # the pair is now in chain order
    )
    return _prove("GSC2-lex-descent", s, goal, start)


def check_orbits_independent(ctx=None):
    """GSC3: a swap of two groups of one orbit fixes every op whose group is in another orbit."""
    start = time.time()
    s = Solver(ctx=ctx)
    group = DeclareSort("Group", ctx)
    orbit = Function("orbit", group, IntSort(ctx))
    a, b, x = (Const(n, group) for n in ("a", "b", "x"))
    s.add(orbit(a) == orbit(b), orbit(x) != orbit(a))
    image = If(x == a, b, If(x == b, a, x))
    return _prove("GSC3-orbits-independent", s, image == x, start)


# ----------------------------------------------------------------------------
# GSC-keep-live-reader: counterexample to P as implemented
# ----------------------------------------------------------------------------

SCRATCH = 12
VLEN = 8


def _keep_live_instance(horizon: int, chain: bool, ctx=None) -> Solver:
    """Schedules of the instance (rows of model.rs: precedence, slots, phase-timeline scratch).

    Ops: LA, SA (group A: vload, vstore), LB, SB (group B), X1, X2, K (scalar ALU chain;
    K keeps LA's value live). Values: LA, LB (8 words), X1, X2 (1 word). K's own result and
    the stores have no reader. A value occupies [def, last read) (ScratchTime::Phase).
    """
    s = Solver(ctx=ctx)
    names = ["LA", "SA", "LB", "SB", "X1", "X2", "K"]
    c = {n: Int(n, ctx) for n in names}
    for v in c.values():
        s.add(v >= 0, v < horizon)
    for prod, cons in [("LA", "SA"), ("LB", "SB"), ("X1", "X2"), ("X2", "K")]:
        s.add(c[cons] >= c[prod] + 1)
    engine = {"LA": "load", "LB": "load", "SA": "store", "SB": "store", "X1": "alu", "X2": "alu", "K": "alu"}
    caps = {"load": 2, "store": 2, "alu": 12}
    for t in range(horizon):
        for e, cap in caps.items():
            s.add(Sum([If(c[n] == t, 1, 0) for n in names if engine[n] == e]) <= cap)
    readers = {"LA": ["SA", "K"], "LB": ["SB"], "X1": ["X2"], "X2": ["K"]}
    width = {"LA": VLEN, "LB": VLEN, "X1": 1, "X2": 1}
    for t in range(horizon):
        live = []
        for v, rs in readers.items():
            end = c[rs[0]]
            for r in rs[1:]:
                end = If(c[r] > end, c[r], end)
            live.append(If(And(c[v] <= t, t < end), width[v], 0))
        s.add(Sum(live) <= SCRATCH)
    if chain:
        s.add(c["LA"] <= c["LB"])  # group_sym row, members tied -> index order (A first)
    return s


def check_keep_live_reader_counterexample(ctx=None):
    """GSC-keep-live-reader: 3 cycles feasible without the chain (SAT), not with it (UNSAT),
    4 with it (SAT). Result string lists the three."""
    start = time.time()
    results = []
    for horizon, chain in [(3, False), (3, True), (4, True)]:
        s = _keep_live_instance(horizon, chain, ctx)
        s.set("timeout", TIMEOUT_MS)
        results.append(str(s.check()))
    ok = results == ["sat", "unsat", "sat"]
    return (
        "GSC-keep-live-reader",
        "sat" if ok else "unexpected",
        time.time() - start,
        {"free 3 / chain 3 / chain 4": results},
    )


GROUP_SYMMETRY_CLASS_CHECKS = [
    ("GSC1-conjugation", "Swaps with the representative generate every swap of the orbit", check_conjugation),
    ("GSC2-lex-descent", "Swapping an inverted adjacent pair is a lexicographic descent", check_lex_descent),
    ("GSC3-orbits-independent", "A swap in one orbit fixes the groups of every other orbit", check_orbits_independent),
    (
        "GSC-keep-live-reader",
        "Counterexample: a keep_live reader outside the groups; the chain cuts 3 -> 4 (SAT)",
        check_keep_live_reader_counterexample,
    ),
]

EXPECT_SAT = {"GSC-keep-live-reader"}


if __name__ == "__main__":
    import sys

    failed = 0
    for name, desc, fn in GROUP_SYMMETRY_CLASS_CHECKS:
        _, result, secs, stats = fn()
        want = "sat" if name in EXPECT_SAT else "unsat"
        failed += result != want
        print(f"{'PASS' if result == want else 'FAIL'} [{name}] {desc}: {result} ({secs:.2f}s) {stats or ''}")
    sys.exit(1 if failed else 0)
