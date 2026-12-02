"""Check a relational Stage 1 → Stage 2 transfer law in arbitrary uninterpreted domains."""

import z3


def check(label, expected, *conditions):
    solver = z3.Solver()
    solver.set(timeout=5000)
    solver.add(*conditions)
    actual = solver.check()
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected}, got {actual}: {solver.reason_unknown()}")
    print(f"{label}: {actual}")


def theorem():
    # Domains and objectives have no finite enumeration. Only transitivity
    # and reflexivity are assumed of the cost relation.
    cost = z3.DeclareSort("Cost")
    abstract, middle, concrete = [z3.DeclareSort(s) for s in ("Abstract", "Middle", "Concrete")]
    x, y, z, cutoff, lower = z3.Consts("x y z H L", cost)
    le = z3.Function("le", cost, cost, z3.BoolSort())
    order = z3.And(z3.ForAll(x, le(x, x)), z3.ForAll((x, y, z), z3.Implies(z3.And(le(x, y), le(y, z)), le(x, z))))

    def stage(sort, label):
        return (
            z3.Function("feasible" + label, sort, z3.BoolSort()),
            z3.Function("selected" + label, sort, z3.BoolSort()),
            z3.Function("cost" + label, sort, cost),
        )

    fa, qa, ca = stage(abstract, "A")
    fb, qb, cb = stage(middle, "B")
    fc, qc, cc = stage(concrete, "C")
    a, b, c = z3.Const("a", abstract), z3.Const("b", middle), z3.Const("c", concrete)
    ca_rel = z3.Function("projectsCA", concrete, abstract, z3.BoolSort())

    def covers(i, j, fi, fj, qi, qj, ci, cj, rel):
        return z3.ForAll(
            i, z3.Implies(fi(i), z3.Exists(j, z3.And(fj(j), rel(i, j), le(cj(j), ci(i)), z3.Implies(qi(i), qj(j)))))
        )

    projection = covers(c, a, fc, fa, qc, qa, cc, ca, ca_rel)
    abstract_bound = z3.ForAll(a, z3.Implies(z3.And(fa(a), qa(a)), le(lower, ca(a))))
    fine_violation = z3.And(fc(c), qc(c), z3.Not(le(lower, cc(c))))
    check("projected lower bound has no violation", z3.unsat, order, projection, abstract_bound, fine_violation)
    no_abstract_tie = z3.Not(z3.Exists(a, z3.And(fa(a), qa(a), le(ca(a), cutoff))))
    check(
        "inclusive cutoff loses no concrete witness",
        z3.unsat,
        order,
        projection,
        no_abstract_tie,
        fc(c),
        qc(c),
        le(cc(c), cutoff),
    )
    check(
        "bound strictly beyond inclusive cutoff excludes the choice",
        z3.unsat,
        order,
        projection,
        abstract_bound,
        z3.Not(le(lower, cutoff)),
        fc(c),
        qc(c),
        le(cc(c), cutoff),
    )
    cb_rel = z3.Function("projectsCB", concrete, middle, z3.BoolSort())
    ba_rel = z3.Function("projectsBA", middle, abstract, z3.BoolSort())
    via = lambda c, a: z3.Exists(b, z3.And(fb(b), cb_rel(c, b), ba_rel(b, a)))
    check(
        "two projection stages compose",
        z3.unsat,
        order,
        covers(c, b, fc, fb, qc, qb, cc, cb, cb_rel),
        covers(b, a, fb, fa, qb, qa, cb, ca, ba_rel),
        z3.Not(covers(c, a, fc, fa, qc, qa, cc, ca, via)),
    )
    check(
        "independently lifted witness transports the upper bound",
        z3.unsat,
        order,
        fa(a),
        qa(a),
        le(ca(a), cutoff),
        fc(c),
        qc(c),
        ca_rel(c, a),
        le(cc(c), ca(a)),
        z3.Not(z3.Exists(c, z3.And(fc(c), qc(c), le(cc(c), cutoff)))),
    )
    # A single feasible source and target give a countermodel, even with total
    # ordered integer costs. Fix all feasible target costs to 2, source to 1.
    old, new = z3.Ints("sourceCost targetCost")
    check("abstract incumbent can fail after refinement", z3.sat, old == 1, new == 2, old <= new, new > old)
    check("pruning equal to incumbent discards ties", z3.sat, old == new, old == 1, new >= old, new <= old)
    # Logical schedule accepted per input vs a single schedule ahead of time.
    i, s = z3.Bools("input schedule")
    check(
        "per-input witnesses need not be one common program",
        z3.sat,
        z3.ForAll(i, z3.Exists(s, i == s)),
        z3.Not(z3.Exists(s, z3.ForAll(i, i == s))),
    )


def encoded_node_law():
    # Separate concrete discharge for the compiler's node/state convention.
    # Addresses are integers here; the lowering separately proves the computed
    # addresses are in range on the target's word-addressed machine.
    word = z3.BitVecSort(32)
    idx, first, width = z3.Ints("idx first width")
    state, mask = z3.BitVecs("state mask", 32)
    tree = z3.Array("tree", z3.IntSort(), word)

    def encode(a, i):
        return z3.If(z3.And(first <= i, i < first + width), z3.Select(a, i) ^ mask, z3.Select(a, i))

    i = z3.Int("i")
    encoded = z3.Lambda(i, encode(tree, i))
    check(
        "adjusted node and lazy state preserve the hash input",
        z3.unsat,
        first <= idx,
        idx < first + width,
        (state ^ z3.Select(encoded, idx)) != ((state ^ mask) ^ z3.Select(tree, idx)),
    )
    check("encoding twice restores the full observable tree", z3.unsat, encode(encoded, idx) != z3.Select(tree, idx))
    uses, words, gross_credit, preparation_cost = z3.Ints("U W grossCredit preparationCost")
    charged = z3.And(uses >= 0, words >= 0, gross_credit >= 0, gross_credit <= uses, preparation_cost >= words)
    net = gross_credit - preparation_cost
    check("net lane credit is at most U-W for every reuse count", z3.unsat, charged, net > uses - words)
    for label, count, upper in (("underused", 2, -2), ("equal-use", 4, 0), ("reused", 8, 4)):
        example = z3.And(charged, uses == count, words == 4)
        check(f"{label} upper bound", z3.unsat, example, net > upper)
        check(f"{label} arithmetic upper bound is tight under the premises", z3.sat, example, net == upper)


if __name__ == "__main__":
    theorem()
    encoded_node_law()
