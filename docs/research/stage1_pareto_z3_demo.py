"""Exact Z3 frontier proofs on a tiny discrete example (docs/research/stage1_pareto_frontiers.md, section 10).

Research demo. Not used by any build or test. Run: uv run python docs/research/stage1_pareto_z3_demo.py

Part 1: frontier of a two-site plan space in (arithmetic, FLOW).
  - Each site picks A = (0, 5), B = (5, 0) or C = (3, 3).
  - A and B use incompatible layouts of one shared table, so they cannot be mixed.
  - Plan objective vector f(x) = sum of the two site vectors.
Part 2: the totals frontier is complete, yet a schedule shows the off-frontier plan wins
  (witness (b) of the note: the R17 shape, bit released at cycle 2).
"""
from z3 import And, Distinct, If, Int, Not, Or, Solver, sat

# ---------------------------------------------------------------- part 1: the plan space
OPTS = {"A": (0, 5), "B": (5, 0), "C": (3, 3)}
NAMES = list(OPTS)
x1, x2 = Int("x1"), Int("x2")  # site choices, index into NAMES
a, f = Int("arith"), Int("flow")


def coord(x, k):
    """Coordinate k of the option chosen by site variable x (if-then-else chain)."""
    expr = OPTS[NAMES[-1]][k]
    for i in range(len(NAMES) - 2, -1, -1):
        expr = If(x == i, OPTS[NAMES[i]][k], expr)
    return expr


def model_constraints():
    iA, iB = NAMES.index("A"), NAMES.index("B")
    return [
        0 <= x1, x1 < len(NAMES), 0 <= x2, x2 < len(NAMES),           # fixed integer domains
        Not(Or(And(x1 == iA, x2 == iB), And(x1 == iB, x2 == iA))),    # A and B incompatible
        a == coord(x1, 0) + coord(x2, 0),
        f == coord(x1, 1) + coord(x2, 1),
        0 <= a, a <= 10, 0 <= f, f <= 10,                             # objective domains
    ]


def solver():
    s = Solver()
    s.add(*model_constraints())
    return s


def plan(m):
    return NAMES[m[x1].as_long()] + NAMES[m[x2].as_long()]


FRONT = [(0, 10), (3, 8), (6, 6), (8, 3), (10, 0)]

print("Part 1: two sites, options A=(0,5) B=(5,0) C=(3,3), A/B incompatible; f = (arith, flow)")
print("1. feasibility witness for each listed point (expect sat):")
for p in FRONT:
    s = solver()
    s.add(a == p[0], f == p[1])
    r = s.check()
    print("   ", p, r, "plan", plan(s.model()) if r == sat else "-")

print("2. strict nondomination: feasible f <= p, f != p (expect unsat):")
for p in FRONT:
    s = solver()
    s.add(a <= p[0], f <= p[1], Or(a != p[0], f != p[1]))
    print("   ", p, s.check())


def coverage(points):
    """sat iff some feasible f(x) is not weakly dominated by any listed point."""
    s = solver()
    for p in points:
        s.add(Or(a < p[0], f < p[1]))
    return s


print("3. coverage: exists feasible x with, for every listed p, some f_i(x) < p_i")
s = coverage(FRONT)
print("    full front:", s.check(), "(unsat = every feasible vector is weakly dominated by a listed point)")
partial = [p for p in FRONT if p != (6, 6)]
s = coverage(partial)
r = s.check()
print("    front without (6, 6):", r, "witness", (s.model()[a].as_long(), s.model()[f].as_long()),
      "plan", plan(s.model()))
uncovered = set()
while s.check() == sat:  # enumerate every uncovered vector
    m = s.model()
    v = (m[a].as_long(), m[f].as_long())
    uncovered.add(v)
    s.add(Or(a != v[0], f != v[1]))
print("    all uncovered vectors:", sorted(uncovered))

print("realisations per vector (many plans, one vector):")
for p in FRONT:
    s, plans = solver(), []
    s.add(a == p[0], f == p[1])
    while s.check() == sat:
        m = s.model()
        plans.append(plan(m))
        s.add(Or(x1 != m[x1], x2 != m[x2]))
    print("   ", p, sorted(plans))

picked = set()
for k in range(101):
    w = k / 100
    picked.add(min(FRONT, key=lambda p: (w * p[0] + (1 - w) * p[1], p)))
print("weighted sum (w = 0.00 .. 1.00) ever picks:", sorted(picked))

# ---------------------------------------------------------------- part 2: totals vs timing
print()
print("Part 2: witness (b). Totals (V ops, longest path): A=(2,2), B=(3,3)")
TOT = {"A": (2, 2), "B": (3, 3)}
p_ = Int("p")
s = Solver()
s.add(Or(p_ == 0, p_ == 1))
tv = [Int("ops"), Int("depth")]
for k in range(2):
    s.add(tv[k] == If(p_ == 0, TOT["A"][k], TOT["B"][k]))
s.add(Or(tv[0] < 2, tv[1] < 2))
print("    coverage of totals by front {A=(2,2)}:", s.check(), "(unsat = complete)")

H = 10
R_BIT = 2


def schedule(plan_name, T):
    """One V slot per cycle, unit latency, bit released at R_BIT; makespan <= T?"""
    s = Solver()
    if plan_name == "A":
        a1, a2 = Int("a1"), Int("a2")
        ops = [a1, a2]
        s.add(a1 >= R_BIT, a2 >= a1 + 1)
    else:
        c, b1, b2 = Int("c"), Int("b1"), Int("b2")
        ops = [c, b1, b2]
        s.add(c >= 0, b1 >= c + 1, b2 >= b1 + 1, b2 >= R_BIT)
    s.add(*[And(o >= 0, o < H, o + 1 <= T) for o in ops], Distinct(*ops))
    return s


for name in "AB":
    for T in (3, 4):
        s = schedule(name, T)
        r = s.check()
        times = sorted((str(d), s.model()[d].as_long()) for d in s.model()) if r == sat else "-"
        print("    plan %s makespan <= %d: %s %s" % (name, T, r, times))
