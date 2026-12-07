"""Project an exact free LOAD rank calendar with one conditional VALU window."""

from argparse import ArgumentParser
from collections import Counter
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from runpy import run_path

from ortools.sat.python import cp_model


FIRST, LAST, CAPACITY = 37, 100, 2
FLOOR = 123
VALU_FIRST, VALU_LAST, VALU_CAPACITY = 3, 43, 6
DONOR_SHA = "d8532baf56f42fc58f2cc0b8a77a955cc071427411053e495132b9f1c5791a86"


def geometry(study):
    proof_study = study / "late-bit-load-precedence"
    check = run_path(str(proof_study / "check.py"))
    raw = gzip.decompress((study / "late-bit-affine-join/open.pb.gz").read_bytes())
    source, anchors, receipt = check["prove"](raw, "open", json.loads((proof_study / "load-122.json").read_text()))
    loads = [source.constraints[row].interval.start.vars[0] for row in receipt["load_intervals"]]
    if receipt["bound"] != FLOOR or len(loads) != CAPACITY * (LAST - FIRST + 1):
        raise ValueError("source has no certified saturated LOAD band")
    (goal,) = source.objective.vars
    zero = len(source.variables)
    facts = check["differences"](source)
    plain = facts[()] + [(goal, zero, -FLOOR)]
    by_load = plain + anchors
    close = check["close"]

    def dates(edges):
        return (
            close(zero + 1, edges, zero),
            close(zero + 1, [(v, u, d) for u, v, d in edges], zero),
        )

    early, late = dates(by_load)
    domains = {i: (max(FIRST, early[i]), min(LAST, -late[i])) for i in loads}
    groups = check["alternatives"](source, 7)
    for original, alternate in groups:
        branches = [
            dates(check["selected_edges"](facts, known) + anchors + [(goal, zero, -FLOOR)])
            for known in ({original, ~alternate}, {~original, alternate})
        ]
        for i, (lo, hi) in domains.items():
            domains[i] = max(lo, min(h[i] for h, _ in branches)), min(hi, max(-t[i] for _, t in branches))
    reverse = [(v, u, d) for u, v, d in by_load]
    reverse_plain = [(v, u, d) for u, v, d in plain]
    valu_jobs, valu_cap = check["jobs"](source, "cumul_valu")
    if valu_cap != VALU_CAPACITY:
        raise ValueError("unexpected native VALU capacity")
    valu_release, valu_finish = dates(plain)
    eligible = {i for i in valu_jobs if valu_release[i] >= VALU_FIRST}
    fixed = {i for i in eligible if -valu_finish[i] <= VALU_LAST}
    prerequisites = {i: {} for i in eligible - fixed}
    lags = {}
    for load in loads:
        distances = close(zero + 1, reverse, load)
        lo, hi = domains[load]
        for pred in loads:
            if pred != load and distances.get(pred, -(10**9)) > lo - domains[pred][1]:
                lags[pred, load] = distances[pred]
        plain_distances = close(zero + 1, reverse_plain, load)
        for valu in sorted(eligible - fixed):
            deadline = VALU_LAST + plain_distances.get(valu, -(10**9))
            if deadline >= hi:
                fixed.add(valu)
            elif deadline >= lo:
                prerequisites[valu][load] = deadline
    implications = {i: rows for i, rows in prerequisites.items() if i not in fixed and rows}
    return source, goal, loads, domains, lags, fixed, implications


def transitive_reduction(lags):
    forward = {}
    for (before, after), lag in lags.items():
        forward.setdefault(before, []).append((after, lag))
    return {
        (before, after): lag
        for (before, after), lag in lags.items()
        if not any(
            d > 0 and lags.get((middle, after), 0) > 0 and d + lags[middle, after] >= lag
            for middle, d in forward[before]
        )
    }


def forced(fixed, implications, dates):
    return fixed | {i for i, terms in implications.items() if any(dates[load] <= t for load, t in terms.items())}


def check_assignment(loads, domains, lags, dates):
    if any(type(tick) is not int for tick in dates.values()):
        raise ValueError("LOAD calendar dates must be integers")
    actual = Counter(dates.values())
    if set(dates) != set(loads) or actual != {t: CAPACITY for t in range(FIRST, LAST + 1)}:
        raise ValueError("calendar does not fill the saturated LOAD band")
    if any(not domains[i][0] <= dates[i] <= domains[i][1] for i in loads):
        raise ValueError("calendar violates a source date")
    if any(dates[before] + d > dates[after] for (before, after), d in lags.items()):
        raise ValueError("calendar violates a source LOAD lag")


def build(data, donor, limited):
    source, goal, loads, domains, lags, fixed, implications = data
    if len(donor) != len(source.variables) or donor[goal] != 129:
        raise ValueError("expected archived complete 129-coordinate donor")
    ordered = sorted(loads, key=lambda i: (donor[i], i))
    hint = {i: FIRST + r // CAPACITY for r, i in enumerate(ordered)}
    check_assignment(loads, domains, lags, hint)
    model = cp_model.CpModel()
    flags = {}
    dates = {}
    for i, (lo, hi) in domains.items():
        clock_flags = {}
        for t in range(lo, hi):
            q = model.new_bool_var(f"load_{i}_by_{t}")
            flags[i, t] = q
            clock_flags[t] = q
            model.add_hint(q, int(hint[i] <= t))
            if t > lo:
                model.add_implication(clock_flags[t - 1], q)
        dates[i] = lo + sum(1 - q for q in clock_flags.values())

    def flag(i, t):
        lo, hi = domains[i]
        if t < lo:
            return False
        if t >= hi:
            return True
        return flags[i, t]

    for t in range(FIRST, LAST):
        model.add(sum(flag(i, t) for i in loads) == CAPACITY * (t - FIRST + 1))

    reduced = transitive_reduction(lags)
    for (before, after), d in reduced.items():
        lo, hi = domains[after]
        for t in range(lo, hi + 1):
            a, b = flag(after, t), flag(before, t - d)
            if a is False or b is True:
                continue
            if b is False:
                if a is True:
                    model.add_bool_or([])
                else:
                    model.add(a == 0)
            elif a is True:
                model.add(b == 1)
            else:
                model.add_implication(a, b)

    charged = []
    implication_edges = 0
    for valu, terms in implications.items():
        # If one trigger entails another in the exact LOAD graph, its
        # VALU implication is redundant. Keep the weaker trigger.
        terms = {
            i: t
            for i, t in terms.items()
            if not any(
                j != i and lags.get((j, i), -(10**9)) >= t - s and (lags.get((i, j), -(10**9)) < s - t or j < i)
                for j, s in terms.items()
            )
        }
        if not terms:
            raise ValueError("all VALU triggers removed")
        why = [flags[i, t] for i, t in terms.items()]
        due = model.new_bool_var(f"valu_{valu}_in_prefix")
        for item in why:
            model.add_implication(item, due)
        model.add_bool_or(why).only_enforce_if(due)
        model.add_hint(due, int(any(hint[i] <= t for i, t in terms.items())))
        implication_edges += len(why)
        charged.append(due)
    if limited:
        model.add(sum(charged) + len(fixed) <= VALU_CAPACITY * (VALU_LAST - VALU_FIRST + 1))
    return (
        model,
        dates,
        hint,
        {
            "pair_lags": len(reduced),
            "threshold_flags": len(flags),
            "valu_implications": implication_edges,
            "possible_valu": len(charged) + len(fixed),
            "always_due_valu": len(fixed),
        },
    )


def solve(data, donor, limited, budget):
    model, variables, hint, receipt = build(data, donor, limited)
    source, goal, loads, domains, lags, fixed, implications = data
    solver = cp_model.CpSolver()
    p = solver.parameters
    p.num_workers = 1
    p.random_seed = 0
    p.max_deterministic_time = budget
    p.max_time_in_seconds = 90
    p.linearization_level = 2
    status = solver.solve(model)
    result = {
        "prefix_capacity": limited,
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "variables": len(model.proto.variables),
        "rows": len(model.proto.constraints),
        "hint_forced_valu": len(forced(fixed, implications, hint)),
        **receipt,
    }
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        dates = {i: solver.value(var) for i, var in variables.items()}
        check_assignment(loads, domains, lags, dates)
        count = len(forced(fixed, implications, dates))
        if limited and count > VALU_CAPACITY * (VALU_LAST - VALU_FIRST + 1):
            raise ValueError("result violates prefix VALU count")
        result.update(
            {
                "forced_valu": count,
                "changed_load_dates": sum(dates[i] != hint[i] for i in loads),
                "calendar": {source.variables[i].name: dates[i] for i in loads},
            }
        )
    return result


def check_guarded_gap(study, source, calendar, paths):
    """Check a missing two-arm source LOAD lag independently of the solver."""
    check = run_path(str(study / "late-bit-load-precedence" / "check.py"))
    facts = check["differences"](source)
    group = check["alternatives"](source, 7)[0]
    names = {v.name: i for i, v in enumerate(source.variables)}
    total = []
    for i, records in enumerate(paths):
        flags = {group[i], ~group[1 - i]}
        visible = set(check["selected_edges"](facts, flags))
        current = names["c623"]
        length = 0
        for before, after, delay in records:
            if names[before] != current or (current, names[after], delay) not in visible:
                raise ValueError("guarded lag path is not a source path")
            current = names[after]
            length += delay
        if current != names["c1020"]:
            raise ValueError("unexpected end of guarded lag")
        total.append(length)
    delta = calendar["c1020"] - calendar["c623"]
    if total != [23, 24] or delta >= min(total):
        raise ValueError("projected calendar does not exhibit the verified gap")
    return {"arm_lags": total, "calendar_lag": delta}


def verify_run(data, study, donor, archive):
    source, _, loads, domains, lags, fixed, implications = data
    names = {v.name: i for i, v in enumerate(source.variables)}
    trials = archive["prefix_ablation"]
    arms = trials["arms"]
    if len(arms) != 2 or not isfinite(trials["dtime_limit"]) or trials["dtime_limit"] <= 0:
        raise ValueError("expected both matched ablation arms and a positive deterministic budget")
    for limited, recorded in zip((False, True), arms, strict=True):
        if recorded["prefix_capacity"] is not limited or recorded["status"] not in ("OPTIMAL", "FEASIBLE"):
            raise ValueError("unexpected ablation arm or missing projected witness")
        model, _, hint, metrics = build(data, donor, limited)
        metrics.update(
            variables=len(model.proto.variables),
            rows=len(model.proto.constraints),
            hint_forced_valu=len(forced(fixed, implications, hint)),
        )
        if any(type(recorded[k]) is not int or recorded[k] != v for k, v in metrics.items()):
            raise ValueError("recorded model metrics mismatch")
        dates = {names[c]: t for c, t in recorded["calendar"].items()}
        check_assignment(loads, domains, lags, dates)
        demand = len(forced(fixed, implications, dates))
        if demand != recorded["forced_valu"] or (limited and demand > VALU_CAPACITY * (VALU_LAST - VALU_FIRST + 1)):
            raise ValueError("recorded VALU charge mismatch")
        if sum(dates[i] != hint[i] for i in loads) != recorded["changed_load_dates"]:
            raise ValueError("recorded calendar difference mismatch")
    return check_guarded_gap(study, source, archive["prefix_ablation"]["arms"][1]["calendar"], archive["guard_paths"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path)
    parser.add_argument("calendar_archive", type=Path)
    parser.add_argument("result", type=Path, nargs="?")
    parser.add_argument("--dtime", type=float, default=1.5)
    parser.add_argument("--verify-receipt", type=Path)
    args = parser.parse_args()
    if not isfinite(args.dtime) or args.dtime <= 0:
        parser.error("--dtime must be finite and positive")
    if not args.verify_receipt:
        if not args.result or not args.result.parent.is_dir() or args.result.exists() or args.result.is_symlink():
            parser.error("a fresh result path in an existing directory is required for the solver run")
    raw = args.calendar_archive.read_bytes()
    if sha256(raw).hexdigest() != DONOR_SHA:
        raise ValueError("unexpected source hint bytes")
    donor = json.loads(gzip.decompress(raw))["original"]
    data = geometry(args.study)
    if args.verify_receipt:
        with gzip.open(args.verify_receipt, "rt") as handle:
            archive = json.load(handle)
        if sha256(raw).hexdigest() != archive["prefix_ablation"]["donor_sha256"]:
            raise ValueError("unexpected source hint bytes")
        print(json.dumps(verify_run(data, args.study, donor, archive)))
        return
    record = {"donor_sha256": sha256(raw).hexdigest(), "dtime_limit": args.dtime, "arms": []}
    for limited in (False, True):
        result = solve(data, donor, limited, args.dtime)
        record["arms"].append(result)
        print(json.dumps({k: v for k, v in result.items() if k != "calendar"}), flush=True)
    with args.result.open("x") as handle:
        json.dump(record, handle)


if __name__ == "__main__":
    main()
