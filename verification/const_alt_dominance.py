"""Dominance among ALU-derived ConstChoice alternatives (docs/DOMINANCE_PRUNING.md, section 5).

A ConstChoice op ``C`` materialises one constant value. Its alternatives are Load, AddImm and
ALU derivations ``Add{a, b}``, ``Sub{a, b}``, ``Mul{a, b}``, ``Shift{base, s}``: one scalar ALU op
that reads the registers holding two constant values (``ConstEncoding::dependencies`` in
``scheduler_rs/src/types.rs``; the shift amount is a register too). Branch
``feat/const-alt-dominance`` (214ffb55, fixed in fb825495, ``compute_const_alu_alternatives``;
unmerged, never compiled, no PR) offers every
such derivation and removes an alternative X when another alternative Y reads a subset of X's
operand values. The question proved here is whether that removal is a dominance: every
schedule of the CP-SAT model that chooses X maps to one that chooses Y and is at least as good.

The mapping is: same cycle for every op, ``C`` switches from X to Y. The checks encode the rows
of ``scheduler_rs/src/cpsat_scheduler/model.rs`` (section 6b, "N-way") that mention the
alternative, plus the scratch rule of address assignment:

* exactly one encoding; the chosen ALU alternative has an optional interval of size 1 at
  ``t = issue(C)`` on the scalar ALU cumulative (capacity 12);
* the alternative is switched off (``const_choice_off_*``) unless both operand values have a
  producing op in the model (``value_to_producer_idx``): an operand that is the reserved zero
  word, or one produced in an earlier section of a section solve, turns it off;
* chosen => ``t >= visible(producer(v))`` for both operand values (``const_choice_prec_*``);
* consumers of ``C`` and the makespan see ``t``: every encoding is issued at ``t`` and visible at
  ``t + 1`` (``op_times.rs``), so no other row depends on which alternative is chosen;
* scratch: each produced operand value's word lives ``[def, end)``; reading it at ``t`` extends
  ``end`` to at least ``t + delta`` (address assignment's AluDerive pass, ``address_assign.rs``;
  ``delta`` = 0 on the phase timeline, 1 on the cycle timeline). The reserved zero word has a
  fixed address and no interval. (The CP-SAT scratch cumulative itself has no term for these
  reads, ``scratch_readers_by_vreg``; then the alternative changes no scratch row at all, which
  the check covers as the case where every operand's other readers end later.)

The CLASS of CA1 / CA1-zero-excluded: any operand values (unbounded integers, any sign, zero
included, equal operands included), any producer map (uninterpreted ``has``, ``vis``, ``def``,
``oend``: whole-kernel and section solves), any issue cycle, any other ALU load, any consumer and
makespan, both scratch timelines. Nothing is sampled. What the checks take as given (not
derived): every ALU alternative is one op with one ALU slot and latency 1 (types.rs
``engine()``; the ISA); the only rows that name an alternative are the ones above (read from
model.rs at the commit this file was written against; ``tests`` do not pin it); each
alternative computes the value (exact integer identities; the branch has a Rust test,
``alu_alternatives_are_exact_and_undominated``, that has never been compiled or run). The proof
covers the filter as specified here, not the uncompiled implementation. One swap preserves feasibility
from ANY feasible schedule, so swapping every dominated choice in turn (induction over the
ConstChoice ops) keeps the whole schedule feasible with the same cycles: the makespan and the
tie-breaker (a sum of cycles) are unchanged.

* CA1-subset-swap (expected UNSAT): operand sets include every value read, zero included.
  No feasible schedule using X becomes infeasible by using Y. Proof for the class.
* CA1-zero-excluded (expected SAT): the set as 214ffb55 defined it (``const_alu_operand_set``
  dropped 0). To keep the witness realisable, this check also requires X to be an ``Add`` and Y a
  ``Sub`` of the SAME value (``xa + xb = ya - yb``). Z3 then finds Y = Sub{0, b} with b one of
  X's operands, switched off because 0 has no producer (reserved zero) while X is on; when 0 IS
  produced (``emit_const_choice(0)``), Y can instead wait for that producer. CA3 is a concrete
  instance of the first case.
* CA2-filter-order (expected UNSAT): the removal relation "S_y strictly inside S_x, or equal
  with y earlier" is irreflexive and transitive for sets of any size (Z3 arrays), so in every
  finite candidate list each removed alternative has a KEPT one that dominates it.
* CA3-instance-optimum (expected SAT, an instance, not a class proof): available {0, 3, -6}
  with the zero word reserved, value -3. As written the filter keeps only Sub{0, 3}, which the
  model switches off; the corrected filter keeps Add{-6, 3} too. On three loads and one flow
  op beside the three constants, Z3 finds a 2-cycle schedule with Add{-6, 3}; without it, no
  2-cycle schedule exists and a 3-cycle one does (all three solver-checked).
* CA4-capacity-floor-instance (expected UNSAT, an instance; regression check): not about the
  filter. The makespan domain's lower bound ``compute_capacity_lower_bound_global`` is called
  with ``load_count - n_nway`` since #297 (9e767965; class proof T14-capacity-floor-nway in
  theorems.py). On the same instance (one N-way ConstChoice) the ported floor is 2 and no
  schedule is shorter. Before #297 it counted every ConstChoice on Load or Flow: floor 3,
  above the 2-cycle schedule (``port_capacity_lower_bound(n_nway=0)`` reproduces that).

Run:
    uv run python -m verification.const_alt_dominance
    uv run python -m verification.verify -t CA1-subset-swap
"""

from __future__ import annotations

from z3 import (
    And,
    Array,
    BoolSort,
    Function,
    If,
    Implies,
    Int,
    IntSort,
    IsSubset,
    Not,
    Or,
    Solver,
    Sum,
)

ALU_CAP = 12


def _result(name: str, solver: Solver) -> tuple[str, str, float, dict]:
    return (name, str(solver.check()), 0.0, {})


# ----------------------------------------------------------------------------
# CA1: one swap X -> Y keeps every row (class proof)
# ----------------------------------------------------------------------------


def _swap_violation(zero_in_set: bool, same_value: bool = False, ctx=None) -> Solver:
    """Solver whose models are schedules that use X feasibly, where Y passes the filter's
    subset test, and where using Y instead breaks some row."""
    s = Solver(ctx=ctx)
    has = Function("has", IntSort(ctx), BoolSort(ctx))  # value has a producing op in this model
    vis = Function("vis", IntSort(ctx), IntSort(ctx))  # cycle its producer's result is visible
    dfn = Function("def", IntSort(ctx), IntSort(ctx))  # first cycle its word is live
    oend = Function("oend", IntSort(ctx), IntSort(ctx))  # live end from every other reader
    xa, xb, ya, yb = (Int(n, ctx) for n in ("xa", "xb", "ya", "yb"))
    t, delta, alu_other, u, makespan = (Int(n, ctx) for n in ("t", "delta", "alu_other", "u", "makespan"))
    v, tau = Int("v", ctx), Int("tau", ctx)

    def enabled(a, b):
        return And(has(a), has(b))

    def prec(a, b):
        return And(t >= vis(a), t >= vis(b))

    def end(a, b, w):
        reads = And(has(w), Or(w == a, w == b))
        return If(And(reads, oend(w) < t + delta), t + delta, oend(w))

    def live(a, b, w, at):
        return And(dfn(w) <= at, at < end(a, b, w))

    def in_set(w, a, b):
        member = Or(w == a, w == b)
        return member if zero_in_set else Or(w == 0, member)

    def rows(a, b):
        return And(
            enabled(a, b),
            prec(a, b),
            alu_other + 1 <= ALU_CAP,  # C's own ALU slot at t
            u >= t + 1,  # every consumer of C
            makespan >= t + 1,
        )

    s.add(Or(delta == 0, delta == 1))
    if same_value:  # X = Add{xa, xb} and Y = Sub{ya, yb} derive the same constant
        s.add(xa + xb == ya - yb, yb != 0)
    s.add(rows(xa, xb))
    # Filter's test: Y's operand set is a subset of X's (as Y's set is defined by the variant).
    # As written (zero_in_set=False), Y's set omits 0: a 0 operand of Y is not tested at all.
    s.add(in_set(ya, xa, xb), in_set(yb, xa, xb))
    s.add(Not(And(rows(ya, yb), Implies(live(ya, yb, v, tau), live(xa, xb, v, tau)))))
    return s


def check_subset_swap(ctx=None):
    return _result("CA1-subset-swap", _swap_violation(zero_in_set=True, ctx=ctx))


def check_zero_excluded(ctx=None):
    return _result("CA1-zero-excluded", _swap_violation(zero_in_set=False, same_value=True, ctx=ctx))


# ----------------------------------------------------------------------------
# CA2: the removal relation is a strict partial order (any set sizes)
# ----------------------------------------------------------------------------


def check_filter_order(ctx=None):
    """Violation: R irreflexive fails, or R(z,y), R(y,x) and not R(z,x)."""
    s = Solver(ctx=ctx)
    sets = {n: Array(f"S{n}", IntSort(ctx), BoolSort(ctx)) for n in "xyz"}
    idx = {n: Int(f"i{n}", ctx) for n in "xyz"}

    def rel(a, b):  # a removes b
        sa, sb = sets[a], sets[b]
        return Or(And(IsSubset(sa, sb), sa != sb), And(sa == sb, idx[a] < idx[b]))

    s.add(Or(rel("x", "x"), And(rel("z", "y"), rel("y", "x"), Not(rel("z", "x")))))
    return _result("CA2-filter-order", s)


# ----------------------------------------------------------------------------
# Instances (labelled as such): a port of the filter and a tiny schedule
# ----------------------------------------------------------------------------


def port_alternatives(value: int, available: set[int], zero_in_set: bool) -> list[tuple]:
    """Port of ``compute_const_alu_alternatives`` (214ffb55, types.rs): candidates in the same
    order, then the subset filter. ``zero_in_set=False`` is the branch as written."""
    avail = sorted(available)
    cands: list[tuple] = []
    cands += [("Add", a, value - a) for a in avail if a <= value - a and (value - a) in available]
    cands += [("Sub", value + b, b) for b in avail if b != 0 and (value + b) in available]
    if value > 0:
        cands += [
            ("Shift", value >> s, s)
            for s in range(1, 32)
            if s in available and value % (1 << s) == 0 and (value >> s) > 0 and (value >> s) in available
        ]
        cands += [
            ("Mul", a, value // a)
            for a in avail
            if a >= 2 and value % a == 0 and value // a >= a and (value // a) in available
        ]

    def opset(c):
        return {c[1], c[2]} if zero_in_set else {c[1], c[2]} - {0}

    sets = [opset(c) for c in cands]
    return [
        c
        for x, c in enumerate(cands)
        if not any(y != x and sy <= sets[x] and (len(sy) < len(sets[x]) or y < x) for y, sy in enumerate(sets))
    ]


# Instance: constants P (value 3) and Q (value -6), each Load or AddImm; C (value -3) Load,
# AddImm or, if offered, Add{-6, 3}; three plain loads and one plain flow op. Caps: load 2,
# flow 1, ALU 12.
LOAD_CAP, FLOW_CAP = 2, 1


def _instance_schedule(s: Solver, makespan: int, alu_offered: bool, ctx=None) -> None:
    def op(name, engines):
        c = Int(f"c_{name}", ctx)
        e = Int(f"e_{name}", ctx)  # index into engines
        s.add(0 <= c, c < makespan, 0 <= e, e < len(engines))
        return c, e, engines

    ops = [op("P", ["load", "flow"]), op("Q", ["load", "flow"])]
    c_engines = ["load", "flow"] + (["alu"] if alu_offered else [])
    ops.append(op("C", c_engines))
    ops += [op(f"L{i}", ["load"]) for i in range(3)] + [op("F", ["flow"])]
    (cp, _, _), (cq, _, _), (cc, ec, _) = ops[0], ops[1], ops[2]
    if alu_offered:
        s.add(Implies(ec == 2, And(cc >= cp + 1, cc >= cq + 1)))
    for cyc in range(makespan):
        for eng, cap in (("load", LOAD_CAP), ("flow", FLOW_CAP), ("alu", ALU_CAP)):
            uses = [
                If(And(c == cyc, e == k), 1, 0) for c, e, engines in ops for k, en in enumerate(engines) if en == eng
            ]
            if uses:
                s.add(Sum(uses) <= cap)


def check_instance_optimum(ctx=None):
    """SAT when the instance shows the as-written filter raising the optimum: a 2-cycle
    schedule exists with Add{-6, 3}; without it none of 2 cycles and one of 3 exist; and the port of the filter keeps only
    Sub{0, 3} as written (switched off: 0 has no producer) but Add{-6, 3} when corrected."""
    as_written = port_alternatives(-3, {0, 3, -6}, zero_in_set=False)
    corrected = port_alternatives(-3, {0, 3, -6}, zero_in_set=True)
    if as_written != [("Sub", 0, 3)] or ("Add", -6, 3) not in corrected:
        return ("CA3-instance-optimum", f"unexpected filter output {as_written} / {corrected}", 0.0, {})
    with_alu, without, without3 = Solver(ctx=ctx), Solver(ctx=ctx), Solver(ctx=ctx)
    _instance_schedule(with_alu, 2, alu_offered=True, ctx=ctx)
    _instance_schedule(without, 2, alu_offered=False, ctx=ctx)
    _instance_schedule(without3, 3, alu_offered=False, ctx=ctx)  # optimum without it is exactly 3
    got = (str(with_alu.check()), str(without.check()), str(without3.check()))
    return (
        "CA3-instance-optimum",
        "sat" if got == ("sat", "unsat", "sat") else "/".join(got),
        0.0,
        {},
    )


def port_capacity_lower_bound(load_count: int, flow_base: int, const_choice_count: int, n_nway: int) -> int:
    """``compute_capacity_lower_bound_global`` (bounds.rs) with no VALU, ALU, store, shiftable
    or select ops, called as model.rs does since #297: every ConstChoice is on the Load engine in
    ``load_count``, the N-way ones (``n_nway``, those with ALU alternatives) are passed as
    neither (``load_count - n_nway``), and y of them move to Flow. ``n_nway=0`` is the call
    before #297."""
    loads = max(load_count - n_nway, 0)
    return min(max(-(-max(loads - y, 0) // LOAD_CAP), flow_base + y) for y in range(const_choice_count + 1))


def check_capacity_floor_instance(ctx=None):
    """UNSAT when no schedule of the instance is shorter than the floor model.rs uses (#297);
    also requires the pre-#297 floor (3) to be above the 2-cycle schedule it once cut."""
    before = port_capacity_lower_bound(load_count=3 + 3, flow_base=1, const_choice_count=3, n_nway=0)
    floor = port_capacity_lower_bound(load_count=3 + 3, flow_base=1, const_choice_count=3, n_nway=1)
    if (before, floor) != (3, 2):
        return ("CA4-capacity-floor-instance", f"floors {before}/{floor}", 0.0, {})
    s = Solver(ctx=ctx)
    _instance_schedule(s, floor - 1, alu_offered=True, ctx=ctx)
    return ("CA4-capacity-floor-instance", str(s.check()), 0.0, {})


CONST_ALT_CHECKS = [
    (
        "CA1-subset-swap",
        "ConstChoice: Y reads a subset of X's operands (zero included) => swap X->Y keeps every row",
        check_subset_swap,
    ),
    (
        "CA1-zero-excluded",
        "ConstChoice: operand set without 0 (214ffb55 as written) breaks the swap (SAT = counterexample)",
        check_zero_excluded,
    ),
    (
        "CA2-filter-order",
        "ConstChoice filter's removal relation is a strict partial order (kept dominator exists)",
        check_filter_order,
    ),
    (
        "CA3-instance-optimum",
        "Instance: as-written filter raises the optimum 2 -> 3 (SAT = shown)",
        check_instance_optimum,
    ),
    (
        "CA4-capacity-floor-instance",
        "Instance: capacity floor (#297) is not above the shortest schedule (pre-#297 floor was)",
        check_capacity_floor_instance,
    ),
]

EXPECT_SAT = {"CA1-zero-excluded", "CA3-instance-optimum"}


def main() -> int:
    failures = 0
    for name, desc, check in CONST_ALT_CHECKS:
        _, result, _, _ = check()
        want = "sat" if name in EXPECT_SAT else "unsat"
        ok = result == want
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}: {result} (want {want}) - {desc}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
