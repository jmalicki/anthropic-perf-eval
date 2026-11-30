"""Research (3), domain-independent: tiny NON-compiler instances for the general conjectures.

Pure Python, exhaustive. Each section states the general claim, builds a small scheduling /
logistics instance, and checks the claim or its counterexample. Run: python general_checks.py
"""
import itertools
import sys

FAILED = 0


def check(name, cond):
    global FAILED
    print(("   OK   " if cond else "   FAIL ") + name)
    FAILED += 0 if cond else 1


def head(t):
    print("\n== " + t)


# ---------------------------------------------------------------- G1 count intervals at <= U vs < U
def g1():
    head("G1 count-interval exclusion: P2||Cmax, jobs {3,2,2,1} on 2 identical machines")
    jobs = [3, 2, 2, 1]
    sols = []
    for asg in itertools.product((0, 1), repeat=len(jobs)):
        loads = [sum(p for p, m in zip(jobs, asg) if m == k) for k in (0, 1)]
        sols.append((asg, max(loads)))
    OPT = min(v for _, v in sols)
    U = OPT  # validated incumbent
    k = lambda asg: sum(1 for m in asg if m == 0)  # noqa: E731  projection: #jobs on machine 0
    # relaxation M: g = ceil(load bound) <= true makespan; here g = max(load_0, ceil(total/2)) (valid)
    g = lambda asg: max(sum(p for p, m in zip(jobs, asg) if m == 0), -(-sum(jobs) // 2))  # noqa: E731
    assert all(g(a) <= v for a, v in sols)
    le = [k(a) for a, _ in sols if g(a) <= U]
    lt = [k(a) for a, _ in sols if g(a) < U]
    opt_k = sorted({k(a) for a, v in sols if v == OPT})
    lo, hi = min(le), max(le)
    print(f"   OPT {OPT}; optimal projections k = {opt_k}; interval at <= U: [{lo},{hi}]; at < U: {sorted(set(lt))}")
    check("<= U interval contains every optimal projection (and every optimal solution)",
          all(lo <= x <= hi for x in opt_k))
    check("< U keeps no solution at U = OPT: ties lost (value only via the incumbent)", not lt)


# ---------------------------------------------------------------- G2 folding proved exclusions
def g2():
    head("G2 folding: facility f opened iff some customer uses it (y_f = OR x_cf); branch y_f = 1")
    # customers c1, c2; facilities F (fixed 5) and G (fixed 1); assignment costs
    cost = {("c1", "F"): 5, ("c1", "G"): 1, ("c2", "F"): 5, ("c2", "G"): 1}
    fixed = {"F": 5, "G": 1}

    def solve(require_or_for_F, branch_yF=1):
        best = None
        for a1, a2 in itertools.product("FG", repeat=2):
            for yF, yG in itertools.product((0, 1), repeat=2):
                used = {a1, a2}
                if yG != int("G" in used):
                    continue
                if "F" in used and not yF:
                    continue
                if require_or_for_F and yF != int("F" in used):
                    continue
                if yF != branch_yF:
                    continue
                v = cost["c1", a1] + cost["c2", a2] + fixed["F"] * yF + fixed["G"] * yG
                if best is None or v < best[0]:
                    best = (v, a1, a2)
        return best
    exact = solve(True)
    bad = solve(False)   # y_F folded to constant 1, its OR link dropped
    print(f"   branch y_F=1 exact {exact}; folded without the OR link {bad}")
    check("an equivalence-preserving fold keeps the branch value; dropping the definitional link "
          "changes it (superset: value lower, solution not in the branch)", bad[0] < exact[0])
    # sound fold: y_F = 1 is kept as the row OR(x_cF) >= 1
    good = min((cost["c1", a1] + cost["c2", a2] + 5 + fixed["G"] * int("G" in {a1, a2}), a1, a2)
               for a1, a2 in itertools.product("FG", repeat=2) if "F" in {a1, a2})
    check("folding y_F := 1 while keeping OR(x_cF) >= 1 gives the exact branch value", good[0] == exact[0])


# ---------------------------------------------------------------- G3 aggregate dominance vs objective
def g3():
    head("G3 aggregate dominance: two recipes for one product; a material arrives at t = 2; one machine")

    def mk(recipe, arrival):
        # unit tasks on one machine; 'needs' = task that consumes the late material
        if recipe == "A":   # 2 tasks, the FIRST needs the material
            tasks = [("a1", arrival, []), ("a2", 0, ["a1"])]
        else:               # 3 tasks, only the LAST needs the material
            tasks = [("b1", 0, []), ("b2", 0, ["b1"]), ("b3", arrival, ["b2"])]
        best = None
        for perm in itertools.permutations(tasks):
            t, done, ok = 0, {}, True
            for n, r, pre in perm:
                if any(p not in done for p in pre):
                    ok = False
                    break
                t = max(t, r, *[done[p] + 1 for p in pre]) if pre else max(t, r)
                done[n] = t
                t += 1
            if ok:
                best = t if best is None else min(best, t)
        return best
    a, b = mk("A", 2), mk("B", 2)
    print(f"   aggregate (tasks, chain length): A (2,2) < B (3,3); makespan A {a}, B {b}")
    check("A dominates B on every aggregate yet B is strictly better", a > b)


# ---------------------------------------------------------------- G4 cohort vs member-level setup
def g4():
    head("G4 cohort relaxation: orders o1, o2; 'express' for o1 needs a rented truck (fixed 10), "
         "for o2 a courier (no truck)")
    opt_cost = {("o1", "std"): 3, ("o1", "exp"): 1, ("o2", "std"): 3, ("o2", "exp"): 1}
    uses_truck = {("o1", "exp")}
    exact = min(opt_cost["o1", x] + opt_cost["o2", y] + 10 * int(("o1", x) in uses_truck)
                for x, y in itertools.product(("std", "exp"), repeat=2))

    def cohort_lb(rule):
        best = None
        for n_exp in range(0, 3):
            base = n_exp * 1 + (2 - n_exp) * 3   # min per-option cost over members, times count
            if rule == "any":
                truck = n_exp >= 1                 # any member's express uses the truck
            else:
                nonusers = 1                       # o2's express does not
                truck = n_exp >= nonusers + 1
            v = base + 10 * truck
            best = v if best is None else min(best, v)
        return best
    a, s = cohort_lb("any"), cohort_lb("sound")
    print(f"   exact optimum {exact}; cohort lb with 'any member' {a}; with 'n >= nonusers + 1' {s}")
    check("'any member' cohort activation gives lb > exact optimum (false prune of the whole space)", a > exact)
    check("'n >= nonusers + 1' keeps lb <= exact", s <= exact)


# ---------------------------------------------------------------- G5 Pareto-only pruning, non-exact Stage 1
def g5():
    head("G5 Pareto-only pruning: two routes to a customer with a deadline; Stage 1 sees (distance, vehicles)")
    routes = {"A": dict(dist=5, vehicles=1, opens=6),   # shorter, but a bridge opens at t = 6
              "B": dict(dist=6, vehicles=1, opens=0)}
    deadline = 8
    arrive = {r: d["opens"] + d["dist"] for r, d in routes.items()}
    lateness = {r: max(0, arrive[r] - deadline) for r in routes}
    dom = all(routes["A"][k] <= routes["B"][k] for k in ("dist", "vehicles")) and routes["A"]["dist"] < routes["B"]["dist"]
    print(f"   A dominates B in (distance, vehicles): {dom}; lateness A {lateness['A']}, B {lateness['B']}")
    check("Pareto-only pruning removes B, the unique optimum (value lost)", dom and lateness["B"] < lateness["A"])


# ---------------------------------------------------------------- G6 symmetry: all optima up to orbit
def g6():
    head("G6 symmetry: jobs {2,1} on 2 machines")

    def opt(avail, keep=lambda loads: True):
        res = []
        for asg in itertools.product((0, 1), repeat=2):
            loads = [sum(p for p, m in zip((2, 1), asg) if m == k) for k in (0, 1)]
            cmax = max(avail[k] + loads[k] for k in (0, 1) if loads[k]) if any(loads) else 0
            if keep(loads):
                res.append((asg, cmax))
        if not res:
            return None, []
        v = min(c for _, c in res)
        return v, sorted(a for a, c in res if c == v)
    v, full = opt((0, 0))
    vr, red = opt((0, 0), lambda L: L[0] >= L[1])
    orbit = sorted({a for x in red for a in (x, tuple(1 - m for m in x))})
    print(f"   identical machines: OPT {v} at {full}; breaking load0 >= load1 keeps {red}; orbit {orbit}")
    check("proved symmetry: one per orbit, value kept, orbit regenerates every optimum", vr == v and orbit == full)
    vb, _ = opt((0, 0), lambda L: L[0] >= L[1] and L[0] <= L[1])
    check("two individually valid breakings (load0 >= load1 and load0 <= load1) together: no solution", vb is None)
    va, fa = opt((0, 1))
    vab, _ = opt((0, 1), lambda L: L[0] <= L[1])
    print(f"   machine 1 available from t = 1: OPT {va} at {fa}; assumed-symmetry breaking load0 <= load1 -> {vab}")
    check("assumed symmetry (machines differ in availability) loses the optimal value", vab > va)


if __name__ == "__main__":
    for f in (g1, g2, g3, g4, g5, g6):
        f()
    print("\nFAILED CHECKS:", FAILED)
    sys.exit(1 if FAILED else 0)
