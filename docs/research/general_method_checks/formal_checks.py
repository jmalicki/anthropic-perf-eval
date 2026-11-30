"""Research (3): formal checks of all-optima / all-projections / one-optimum claims.

Exact by brute force (unit-latency list scheduling, enumerating every schedule up to a horizon),
plus the real lane 2 Stage 1 and lane 4 exact model for the cohort case, vendored in ppd_models/
(l2_stage1.py, l4_stage2.py). Run: python formal_checks.py
"""
import itertools
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

CAP = {"V": 1, "F": 1}


# ---------------------------------------------------------------- exact brute force
def schedules(ops, T):
    """All feasible schedules (dict name -> cycle) with every issue < T. ops: name -> (eng, rel, preds)."""
    names = list(ops)
    out = []
    st, use = {}, {}

    def rec(i):
        if i == len(names):
            out.append(dict(st))
            return
        n = names[i]
        eng, rel, preds = ops[n]
        est = max([rel] + [st[p] + 1 for p in preds])
        for t in range(est, T):
            if use.get((eng, t), 0) < CAP[eng]:
                use[eng, t] = use.get((eng, t), 0) + 1
                st[n] = t
                rec(i + 1)
                use[eng, t] -= 1
                del st[n]
    rec(0)
    return out


def makespan(s):
    return max(s.values()) + 1 if s else 0


def all_solutions(build, choices, T=8):
    """[(projection, schedule, makespan)] over every choice string and every schedule < T."""
    sols = []
    for proj in choices:
        ops = build(proj)
        for s in schedules(ops, T):
            sols.append((proj, s, makespan(s)))
    return sols


def summary(sols, keep=lambda p: True):
    kept = [x for x in sols if keep(x[0])]
    if not kept:
        return dict(value=None, opt_schedules=0, opt_projections=[])
    v = min(m for _, _, m in kept)
    return dict(value=v, opt_schedules=sum(1 for _, _, m in kept if m == v),
                opt_projections=sorted({p for p, _, m in kept if m == v}))


# Witness (a) of #135: three sites, P = one F op, Q = two chained V ops.
def witness_a(rel_q2=(0, 0, 0)):
    def build(proj):
        ops = {}
        for i, c in enumerate(proj):
            if c == "P":
                ops[f"s{i}p"] = ("F", 0, [])
            else:
                ops[f"s{i}q1"] = ("V", rel_q2[i], [])
                ops[f"s{i}q2"] = ("V", 0, [f"s{i}q1"])
        return ops
    return build, ["".join(c) for c in itertools.product("PQ", repeat=3)]


def head(title):
    print("\n== " + title)


def check(name, cond):
    print(("   OK   " if cond else "   FAIL ") + name)
    if not cond:
        check.failed += 1


check.failed = 0


# ---------------------------------------------------------------- C1 strict vs <= U
def c1():
    head("C1 strict '< U' vs tie-preserving '<= U' (witness (a); exact per-projection bounds)")
    build, choices = witness_a()
    sols = all_solutions(build, choices)
    full = summary(sols)
    U = full["value"]  # validated incumbent = OPT
    lb = {p: summary(sols, lambda q, p=p: q == p)["value"] for p in choices}  # the best possible bound
    strict_keep = {p for p in choices if lb[p] < U}          # prune iff lb >= U
    tie_keep = {p for p in choices if lb[p] <= U}            # prune iff lb > U
    print(f"   OPT {U}; optimal projections {full['opt_projections']}, optimal schedules {full['opt_schedules']}")
    print(f"   exact per-projection lb: {lb}")
    s, t = summary(sols, lambda p: p in strict_keep), summary(sols, lambda p: p in tie_keep)
    print(f"   strict keeps {sorted(strict_keep)} -> {s}")
    print(f"   tie-preserving keeps {sorted(tie_keep)} -> {t}")
    check("strict at U = OPT keeps NO optimal projection (value survives only through the incumbent)",
          not (strict_keep & set(full["opt_projections"])))
    check("tie-preserving keeps every optimal projection and every optimal schedule",
          t["opt_projections"] == full["opt_projections"] and t["opt_schedules"] == full["opt_schedules"])
    U3 = U + 1
    strict3 = {p for p in choices if lb[p] < U3}
    check("strict with a loose U = OPT + 1 keeps every optimum (strict loses ties only when U = OPT)",
          set(full["opt_projections"]) <= strict3)


# ---------------------------------------------------------------- C2 symmetry
def c2():
    head("C2 symmetry breaking: one representative per orbit")
    order = {"P": 0, "Q": 1}
    lex = lambda p: all(order[p[i]] <= order[p[i + 1]] for i in range(2))       # noqa: E731
    antilex = lambda p: all(order[p[i]] >= order[p[i + 1]] for i in range(2))  # noqa: E731
    build, choices = witness_a()
    sols = all_solutions(build, choices)
    full = summary(sols)
    red = summary(sols, lex)
    print(f"   full {full}\n   lex-leader x0<=x1<=x2 {red}")
    check("(proved automorphism: sites identical) lex-leader keeps the optimal value",
          red["value"] == full["value"])
    check("lex-leader keeps 1 of 3 optimal projections (one per orbit), so NOT all optimal projections",
          len(red["opt_projections"]) == 1 and len(full["opt_projections"]) == 3)
    orbit = {"".join(q) for p in red["opt_projections"] for q in itertools.permutations(p)}
    check("regenerating the orbit by G recovers every optimal projection (all optima up to symmetry)",
          orbit == set(full["opt_projections"]))
    both = summary(sols, lambda p: lex(p) and antilex(p))
    print(f"   lex AND anti-lex (each valid alone) {both}")
    check("two individually valid breakings with incompatible orders lose the optimal value",
          both["value"] > full["value"])
    # assumed (not proved) symmetry: site 2's Q released late, counts identical
    build2, _ = witness_a(rel_q2=(0, 0, 1))
    sols2 = all_solutions(build2, choices)
    f2, r2 = summary(sols2), summary(sols2, lex)
    print(f"   site 2 Q released at 1: full {f2}; lex-leader {r2}")
    check("assumed symmetry (equal counts, different interface) loses the optimal VALUE",
          r2["value"] > f2["value"])


# ---------------------------------------------------------------- C3 dominance on counts vs cycles
def c3():
    head("C3 dominance on counts is not dominance on cycles (witness (b), R17 shape)")
    def alt(name, r_bit, extra):
        if name == "A":
            ops = {"a1": ("V", r_bit, []), "a2": ("V", 0, ["a1"])}
        else:
            ops = {"c": ("V", 0, []), "b1": ("V", 0, ["c"]), "b2": ("V", r_bit, ["b1"])}
        for k in range(extra):
            ops[f"ctx{k}"] = ("V", 0, [])
        return ops
    for r_bit, extra in [(2, 0), (0, 2)]:
        sols = all_solutions(lambda p: alt(p, r_bit, extra), ["A", "B"], T=8)
        f = summary(sols)
        pr = summary(sols, lambda p: p == "A")
        print(f"   bit release {r_bit}, {extra} context ops: full {f}; Pareto-only (A) {pr}")
        if r_bit == 2:
            check("count-dominated B is the unique optimum; Pareto-only pruning loses the VALUE",
                  f["opt_projections"] == ["B"] and pr["value"] > f["value"])
    print("   measured (ov-e-address, simulator): cabb (6,658.75 eq, 847 FLOW, 1,525 peak) weakly dominates "
          "aabb (6,658.75, 848, 1,533) yet is 898 vs 897 cycles")


# ---------------------------------------------------------------- C5 weighted sums vs epsilon-constraint
def c5():
    head("C5 weighted sums vs epsilon-constraint on the measured (eq, FLOW) points")
    pts = {"all-b": (6655.75, 850), "aabb (897)": (6658.75, 848), "P1": (6660.75, 840)}
    picked = set()
    for k in range(1, 10000):
        w = k / 10000
        best = min(pts, key=lambda n: (w * pts[n][0] + (1 - w) * pts[n][1], n))
        picked.add(best)
    print(f"   weighted sums (w in (0,1)) ever pick: {sorted(picked)}")
    check("no positive weighting picks the 897 (unsupported point)", "aabb (897)" not in picked)
    front, eps = [], 10 ** 9
    while True:
        feas = [n for n in pts if pts[n][1] <= eps]
        if not feas:
            break
        best = min(feas, key=lambda n: pts[n])
        front.append(best)
        eps = pts[best][1] - 1
    print(f"   epsilon-constraint finds: {front}")
    check("epsilon-constraint enumerates all three, including the 897", len(front) == 3)
    y = 850 + (6658.75 - 6655.75) / (6660.75 - 6655.75) * (840 - 850)
    check(f"897 lies strictly above the all-b..P1 segment (FLOW {y:.0f} < 848)", y < 848)


# ---------------------------------------------------------------- C4 cohort setup activation (real code)
COHORT_INSTANCE = {
    "name": "cex_cohort_setup",
    "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
    "scratch_words": 1536, "horizon": 30,
    "inputs": {"x": {"ready": 0, "words": 8}},
    "setup": {"S": {"engine": "valu", "words": 8, "release": 10, "external_readers": False}},
    "sites": [
        {"id": "1", "cohort_key": "select",
         "alts": {"a": {"ops": [{"id": "o", "engine": "valu", "preds": ["S"]}], "out": "o"},
                  "b": {"ops": [{"id": "o", "engine": "valu", "preds": ["x"]}], "out": "o"}},
         "readers": [{"id": "r", "engine": "load"}]},
        {"id": "2", "cohort_key": "select",
         "alts": {"a": {"ops": [{"id": "o", "engine": "valu", "preds": ["x"]}], "out": "o"},
                  "b": {"ops": [{"id": "o1", "engine": "valu", "preds": ["x"]},
                                {"id": "o2", "engine": "valu", "preds": ["o1"]},
                                {"id": "o3", "engine": "valu", "preds": ["o2"]},
                                {"id": "o", "engine": "valu", "preds": ["o3"]}], "out": "o"}},
         "readers": [{"id": "r", "engine": "load"}]},
    ],
}


def c4():
    head("C4 cohort vs site granularity: cohort setup activation via ANY member (l2_stage1.py:259)")
    sys.path.insert(0, str(HERE / "ppd_models"))
    import l2_stage1 as s1
    import l4_stage2 as s2
    inst = COHORT_INSTANCE
    # The counterexample instance is written to the system temp dir so a run leaves the tree clean.
    import tempfile
    json.dump(inst, open(Path(tempfile.gettempdir()) / "cex_cohort_setup.json", "w"), indent=1)
    ex = s2.solve(inst, {}, time_limit=30)
    print(f"   exact (l4_stage2): {ex['status']} value {ex.get('value')} encoding {ex.get('encoding')}")
    an = s1.analyse(inst)
    for g in ("site", "cohort"):
        r = s1.stage1_lb(inst, an, {}, granularity=g)
        print(f"   Stage 1 {g:6s}: lb {r['lb']} ({r['status']})")
        check(f"{g} granularity, root: lb <= exact optimum", r["lb"] <= ex["value"])
    br = {"counts": {"select": {"a": [1, 1]}}}
    exb = s2.solve(inst, br, time_limit=30)
    for g in ("site", "cohort"):
        r = s1.stage1_lb(inst, an, br, granularity=g)
        print(f"   branch n[a]=1: exact {exb['status']} {exb.get('value')}; Stage 1 {g}: lb {r['lb']} ({r['status']})")
        if g == "site":
            check("site granularity, branch n[a]=1: lb <= exact", r["lb"] <= exb["value"])
        else:
            check("cohort granularity, branch n[a]=1: lb > exact -> FALSE PRUNE of the optimal branch "
                  "at any U in [2, lb-1]", r["lb"] > exb["value"])
    U = ex["value"]
    ob = s1.obbt_counts(inst, U, granularity="cohort")["intervals"]
    print(f"   cohort OBBT at U = {U}: n[select][a] = {ob['n[select][a]']['interval']} "
          f"({ob['n[select][a]']['min']['status']}/{ob['n[select][a]']['max']['status']})")
    na = sum(1 for v in ex["encoding"].values() if v == "a")
    iv = ob["n[select][a]"]["interval"]
    check(f"cohort OBBT interval excludes the exact optimum's count n[a] = {na}",
          iv[0] is None or not (iv[0] <= na <= iv[1]))
    obs = s1.obbt_counts(inst, U, granularity="site")["intervals"]
    ivs = obs["n[select][a]"]["interval"]
    check(f"site OBBT interval {ivs} contains it", ivs[0] is not None and ivs[0] <= na <= ivs[1])


# ---------------------------------------------------------------- C6 envelope dominance is weak
def c6():
    head("C6 #135 2.2: envelope dominance gives WEAK dominance only")
    env = {"A": {"arith": (5, 5), "flow": (2, 2)}, "B": {"arith": (5, 5), "flow": (2, 2)}}
    edom = lambda X, Y: all(env[X][k][1] <= env[Y][k][0] for k in env[X])   # noqa: E731
    check("A envelope-dominates B and B envelope-dominates A (equal point envelopes)", edom("A", "B") and edom("B", "A"))
    strict = lambda a, b: all(a[k] <= b[k] for k in a) and any(a[k] < b[k] for k in a)  # noqa: E731
    ra, rb = {k: v[0] for k, v in env["A"].items()}, {k: v[0] for k, v in env["B"].items()}
    check("yet neither realisation strictly dominates the other (2.1's definition): 'dominates' is false",
          not strict(ra, rb) and not strict(rb, ra))
    kept = [x for x in env if not any(y != x and edom(y, x) for y in env)]
    check("a pruner that drops every envelope-dominated entry drops BOTH", kept == [])


# ---------------------------------------------------------------- C7 Z3 / brute-force lemmas
def c7():
    head("C7 lemmas: ceil subadditivity (2.4), sound cohort activation rule, tail-energy row (theory R3)")
    import z3
    a, b, c = z3.Ints("a b c")
    cdiv = lambda x, y: (x + y - 1) / y  # noqa: E731  (z3 integer division floors for y > 0)
    sv = z3.Solver()
    sv.add(a >= 0, b >= 0, c >= 1, cdiv(a + b, c) > cdiv(a, c) + cdiv(b, c))
    check("Z3: ceil((a+b)/c) <= ceil(a/c) + ceil(b/c) for a, b >= 0, c >= 1 (unsat negation)",
          sv.check() == z3.unsat)
    # cohort activation: members m, of which u read setup S under encoding a.
    bad_any = good = 0
    for m in range(1, 6):
        for u in range(0, m + 1):
            for na in range(0, m + 1):
                # can n[a] = na be realised with NO user taking a?  (possible iff na <= m - u)
                no_user_possible = na <= m - u
                any_rule = u >= 1 and na >= 1           # l2 rule: n>=1 forces y
                sound_rule = na >= (m - u) + 1          # proposed: n >= nonusers+1 forces y
                if any_rule and no_user_possible:
                    bad_any += 1
                if sound_rule and no_user_possible:
                    good += 1
    check(f"'ANY member' rule forces y in {bad_any} (m,u,n) cases where no user need take a (unsound)", bad_any > 0)
    check("rule 'n[C,a] >= nonusers + 1 => y' never forces y without a user (sound, exhaustive m <= 5)", good == 0)
    # tail-energy row T >= k + ceil(N_{E,k}/cap) on random small DAGs, exact makespan by brute force
    import random
    rng = random.Random(0)
    viol = 0
    for trial in range(300):
        n = rng.randint(2, 6)
        ops = {}
        for i in range(n):
            preds = [f"o{j}" for j in range(i) if rng.random() < 0.35]
            ops[f"o{i}"] = (rng.choice("VF"), rng.randint(0, 2), preds)
        best = min(makespan(s) for s in schedules(ops, 12))
        succ = {o: [p for p in ops if o in ops[p][2]] for o in ops}
        tail = {}
        def t(o):
            if o not in tail:
                tail[o] = max((1 + t(x) for x in succ[o]), default=0)
            return tail[o]
        for e in "VF":
            for k in range(0, 6):
                N = sum(1 for o in ops if ops[o][0] == e and t(o) >= k)
                if N and k + -(-N // CAP[e]) > best:
                    viol += 1
    check("theory R3 tail-energy row never exceeds the exact optimum (300 random DAGs)", viol == 0)


if __name__ == "__main__":
    for f in (c1, c2, c3, c5, c6, c7, c4):
        f()
    print("\nFAILED CHECKS:", check.failed)
    sys.exit(1 if check.failed else 0)
