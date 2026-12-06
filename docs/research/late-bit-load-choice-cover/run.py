"""Run the matched VALU row ablation after promoting either-arm LOAD lags."""

from argparse import ArgumentParser
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from runpy import run_path

from choice_cover import compile_cover


LATER_DEADLINES = {
    "c609": 41,
    "c626": 45,
    "c643": 49,
    "c999": 69,
    "c660": 53,
    "c677": 57,
    "c694": 60,
    "c711": 64,
}


def source_difference_extensions(study, calendar):
    prior = study / "late-bit-load-precedence"
    checker = run_path(str(prior / "check.py"))
    raw = gzip.decompress((study / "late-bit-affine-join/open.pb.gz").read_bytes())
    source, anchors, _ = checker["prove"](raw, "open", json.loads((prior / "load-122.json").read_text()))
    facts = checker["differences"](source)
    groups = checker["alternatives"](source, 7)
    names = {v.name: i for i, v in enumerate(source.variables)}
    zero = len(source.variables)
    (goal,) = source.objective.vars
    limits = anchors + [(goal, zero, -123), (zero, goal, 123)]
    for name, value in calendar.items():
        i = names[name]
        limits.extend(((zero, i, value), (i, zero, -value)))
    possible = []
    for choices in product(range(2), repeat=len(groups)):
        known = {group[k] if c == k else ~group[k] for group, c in zip(groups, choices, strict=True) for k in range(2)}
        arcs = checker["selected_edges"](facts, known) + limits
        for literal in known:
            i, value = (literal, 1) if literal >= 0 else (~literal, 0)
            arcs.extend(((zero, i, value), (i, zero, -value)))
        values = [v.domain[0] for v in source.variables] + [0]
        for _ in range(zero + 1):
            changed = False
            for a, b, d in arcs:
                if values[a] + d > values[b]:
                    values[b] = values[a] + d
                    changed = True
            if values[zero] > 0:
                break
            if not changed:
                if any(values[a] + d > values[b] for a, b, d in arcs):
                    raise ValueError("not a valid difference assignment")
                possible.append(choices)
                break
        else:
            raise ValueError("source difference completion did not converge")
    return possible


def later_valu_gap(study, source, calendar, gap):
    window = gap["window"]
    deadlines = gap["deadlines"]
    if (
        window != [3, 47]
        or any(type(tick) is not int for tick in window)
        or type(gap["horizon"]) is not int
        or gap["horizon"] != 123
        or deadlines != LATER_DEADLINES
        or any(type(tick) is not int for tick in deadlines.values())
    ):
        raise ValueError("unexpected later VALU window or deadline assumptions")
    helper = run_path(str(study / "late-bit-load-precedence/check.py"))
    jobs, capacity = helper["jobs"](source, "cumul_valu")
    loads, _ = helper["jobs"](source, "cumul_load")
    names = {v.name: i for i, v in enumerate(source.variables)}
    zero = len(source.variables)
    (goal,) = source.objective.vars
    edges = helper["differences"](source)[()] + [(goal, zero, -123)]
    for name, deadline in deadlines.items():
        clock = names[name]
        domain = source.variables[clock].domain
        if clock not in loads or not domain[0] <= deadline <= domain[-1] or calendar[name] > deadline:
            raise ValueError("does not meet the VALU overload's LOAD deadlines")
        edges.append((clock, zero, -deadline))
    lower = helper["close"](zero + 1, edges, zero)
    negative_upper = helper["close"](zero + 1, [(v, u, lag) for u, v, lag in edges], zero)
    first, last = gap["window"]
    charged = sorted(slot for i, slot in jobs.items() if lower[i] >= first and -negative_upper[i] <= last)
    slots = capacity * (last - first + 1)
    if len(charged) <= slots or charged != gap["intervals"] or len(charged) != gap["charges"] or slots != gap["slots"]:
        raise ValueError("VALU window proof did not reproduce")
    return {"window": [first, last], "charges": len(charged), "slots": slots}


def verify(study, previous, data, donor, cover, receipt):
    source, _, loads, domains, lags, fixed, implications = data
    by_name = {v.name: i for i, v in enumerate(source.variables)}
    arms = receipt["arms"]
    if cover != receipt["cover"] or len(arms) != 2 or receipt["dtime_limit"] != 1.5:
        raise ValueError("unexpected matched control or choice-cover receipt")
    for limited, arm in zip((False, True), arms, strict=True):
        if arm["prefix_capacity"] is not limited or arm["status"] not in ("FEASIBLE", "OPTIMAL"):
            raise ValueError("unexpected experimental arm")
        model, _, hint, metrics = previous["build"](data, donor, limited)
        metrics.update(
            variables=len(model.proto.variables),
            rows=len(model.proto.constraints),
            hint_forced_valu=len(previous["forced"](fixed, implications, hint)),
        )
        if any(type(arm[key]) is not int or arm[key] != value for key, value in metrics.items()):
            raise ValueError("unexpected model metrics")
        calendar = {by_name[i]: d for i, d in arm["calendar"].items()}
        previous["check_assignment"](loads, domains, lags, calendar)
        demand = len(previous["forced"](fixed, implications, calendar))
        changed = sum(calendar[i] != hint[i] for i in loads)
        if demand != arm["forced_valu"] or changed != arm["changed_load_dates"] or (limited and demand > 246):
            raise ValueError("unexpected rank or VALU charge result")
        choices = source_difference_extensions(study, arm["calendar"])
        if [list(values) for values in choices] != arm["source_difference_modes"]:
            raise ValueError("unexpected complete difference-mode coverage")
    gap = later_valu_gap(study, source, arms[1]["calendar"], receipt["later_valu_gap"])
    return {"cover": cover, "verified_arms": len(arms), "later_valu_gap": gap}


def main():
    arg = ArgumentParser(description=__doc__)
    arg.add_argument("study", type=Path)
    arg.add_argument("archive", type=Path)
    arg.add_argument("receipt", type=Path)
    arg.add_argument("--verify", action="store_true")
    args = arg.parse_args()
    if not args.verify and (not args.receipt.parent.is_dir() or args.receipt.exists() or args.receipt.is_symlink()):
        arg.error("a fresh receipt path in an existing directory is required")
    previous = run_path(str(args.study / "late-bit-free-load-order/rank.py"))
    raw = args.archive.read_bytes()
    if sha256(raw).hexdigest() != previous["DONOR_SHA"]:
        raise ValueError("unexpected source hint archive")
    donor = json.loads(gzip.decompress(raw))["original"]
    data, cover = compile_cover(args.study, previous["geometry"](args.study))
    if args.verify:
        with gzip.open(args.receipt, "rt") as handle:
            receipt = json.load(handle)
        if receipt["donor_sha256"] != sha256(raw).hexdigest():
            raise ValueError("receipt refers to a different hint archive")
        print(json.dumps(verify(args.study, previous, data, donor, cover, receipt)))
        return
    record = {"cover": cover, "dtime_limit": 1.5, "donor_sha256": sha256(raw).hexdigest(), "arms": []}
    print(json.dumps(cover), flush=True)
    for limited in (False, True):
        result = previous["solve"](data, donor, limited, 1.5)
        if "calendar" in result:
            result["source_difference_modes"] = source_difference_extensions(args.study, result["calendar"])
        record["arms"].append(result)
        print(
            json.dumps({k: v for k, v in result.items() if k not in {"calendar", "source_difference_modes"}}),
            flush=True,
        )
        if "source_difference_modes" in result:
            print("difference-calendar modes", len(result["source_difference_modes"]), flush=True)
    with args.receipt.open("x") as handle:
        json.dump(record, handle)


if __name__ == "__main__":
    main()
