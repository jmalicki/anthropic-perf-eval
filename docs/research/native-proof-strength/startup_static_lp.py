"""Reproduce the native five-tick static LP and audit issue-channel strengthening."""

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import WEIGHTED_CAPACITY, read_model, require
from global_service import geometry
from load_startup import startup_projection
from startup_compare import unique_variable

from cpsat_lab import build_boolean_lp, check_boolean_lp_bound, check_boolean_lp_point, diagnose_boolean_lp
from cpsat_lab._model import snapshot

HERE = Path(__file__).resolve().parent
WIDTH = 5
NATIVE_SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
PROJECTION_SHA = "6f04de6adef63ab25ec8bf93f1eb90f667e7cc24dd3d70d9e05b7905222b19da"


def neg(literal):
    return not literal if isinstance(literal, bool) else ~literal


def value(literal, point):
    if isinstance(literal, bool):
        return int(literal)
    index = literal.index
    return point[index] if index >= 0 else 1 - point[~index]


def channels(model, symbols, width=WIDTH):
    """Audit the actual source clauses and recover each active issue family."""
    proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
    clauses = {
        frozenset(c.bool_or.literals) for c in proto.constraints if c.HasField("bool_or") and not c.enforcement_literal
    }

    def check(*literals):
        if any(x is True for x in literals):
            return
        required = frozenset(x.index for x in literals if x is not False)
        require(required in clauses, f"missing original channel clause {sorted(required)}")

    lows = symbols["clock_bounds"]
    n = symbols["clock_count"]
    thresholds = symbols["thresholds"]
    guards = symbols["guards"]

    def threshold(clock, tick):
        if tick < lows[clock]:
            return False
        if tick >= -lows[n + clock] or tick >= width:
            return True
        return thresholds[clock, tick]

    by_clock = defaultdict(list)
    for (clock, tick), flag in thresholds.items():
        by_clock[clock].append((tick, flag))
    for ordered in by_clock.values():
        ordered.sort()
        for (_, older), (_, newer) in zip(ordered, ordered[1:]):
            check(~older, newer)

    grouped = defaultdict(list)
    for (task, tick), issue in symbols["issues"].items():
        resource, clock, guard = symbols["tasks"][task]
        if guard is None:
            present = True
        else:
            present = guards[guard] if guard >= 0 else ~guards[~guard]
        after, before = threshold(clock, tick), threshold(clock, tick - 1)
        check(~issue, after)
        check(~issue, neg(before))
        check(~issue, present)
        check(issue, neg(after), before, neg(present))
        grouped[task].append((tick, resource, issue, after, before, present))
    for slots in grouped.values():
        ticks = [row[0] for row in slots]
        require(ticks == list(range(ticks[0], ticks[-1] + 1)), "expected consecutive issue ticks")
    return grouped


def strengthen(model, grouped, variant):
    rows = Counter()
    for slots in grouped.values():
        if variant in ("telescope", "joint"):
            for _, _, issue, after, before, _ in slots:
                # A constant endpoint already exposes this individual upper
                # side via one of the audited unit implications.
                if not isinstance(after, bool) and not isinstance(before, bool):
                    model.add(issue <= after - before)
                    rows["telescope"] += 1
        if variant in ("total", "joint"):
            present = slots[0][-1]
            total = sum(row[2] for row in slots)
            if len(slots) > 1:
                model.add(total <= int(present) if isinstance(present, bool) else total <= present)
                rows["total"] += 1
            if variant == "joint" and not isinstance(present, bool) and len(slots) > 1:
                after, before = slots[-1][3], slots[0][4]
                after = int(after) if isinstance(after, bool) else after
                before = int(before) if isinstance(before, bool) else before
                # Telescoping reduces the block lower side to its endpoints.
                model.add(after - before - total <= 1 - present)
                rows["optional_block_lower"] += 1
    return dict(rows)


def fractional_diagnostics(symbols, grouped, report, clock_names):
    point = tuple(Fraction(x) for x in report["point"])

    def count(family):
        return {"symbols": len(family), "fractional": sum(value(v, point).denominator > 1 for v in family)}

    per_resource = defaultdict(list)
    per_tick = defaultdict(Fraction)
    transitions = Counter()
    totals = Counter()
    examples = {}
    total_examples = {}
    c10 = None
    for task, slots in grouped.items():
        for tick, resource, issue, after, before, _ in slots:
            per_resource[resource].append(issue)
            per_tick[resource, tick] += value(issue, point)
            difference = value(after, point) - value(before, point)
            if value(issue, point) > difference:
                transitions[resource] += 1
                examples.setdefault(
                    resource,
                    {
                        "source_interval_in_projection": task,
                        "tick": tick,
                        "issue_variable": issue.index,
                        "issue": str(value(issue, point)),
                        "threshold_difference": str(difference),
                    },
                )
        total = sum(value(row[2], point) for row in slots)
        presence = value(slots[0][-1], point)
        engine = slots[0][1]
        if engine == "cumul_valu" and clock_names[symbols["tasks"][task][1]] == "c10":
            require(c10 is None, "duplicate c10 vector issue family")
            c10 = {
                "ticks": [row[0] for row in slots],
                "presence": str(presence),
                "total": str(total),
                "issue_mass": [str(value(row[2], point)) for row in slots],
                "threshold_mass": [str(value(row[3], point)) for row in slots],
            }
        if total > presence:
            totals[engine] += 1
            total_examples.setdefault(
                engine,
                {
                    "projection_task_index": task,
                    "native_clock": clock_names[symbols["tasks"][task][1]],
                    "issue_total": str(total),
                    "presence": str(presence),
                },
            )
    return {
        "fractional_families": {
            "clock_threshold": count(list(symbols["thresholds"].values())),
            "mode": count(list(symbols["guards"].values())),
            "issue_by_resource": {name: count(flags) for name, flags in sorted(per_resource.items())},
        },
        "transition_violations_by_resource": dict(transitions),
        "family_total_violations_by_resource": dict(totals),
        "first_transition_violation_by_resource": examples,
        "first_total_violation_by_resource": total_examples,
        "c10_vector": c10,
        "issue_mass_by_resource_tick": {f"{r}@{t}": str(v) for (r, t), v in sorted(per_tick.items())},
    }


def reconstruct(raw):
    native_digest = sha256(raw).hexdigest()
    archive = json.loads(gzip.decompress((HERE / "load-startup-root.json.gz").read_bytes()))
    require(native_digest == NATIVE_SOURCE_SHA == archive["source_sha256"], "unexpected native source digest")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    anchor = unique_variable(original, "c1")
    add_choice_lags(original, {i for i, v in enumerate(original.variables) if list(v.domain) == [0, 1]})
    _, _, optional, drain, _ = geometry(raw)
    tail_start, tail_end = drain["interval"]
    middle_ticks = 882 - WIDTH - (tail_end - tail_start)
    required = (
        drain["required_arithmetic_lanes"] - WEIGHTED_CAPACITY * middle_ticks - drain["three_clock_arithmetic_upper"]
    )
    require(required == 151, "unexpected native service requirement")
    symbols = {}
    baseline, _, _, _ = startup_projection(original, anchor, set(optional), 3, 0, artifacts=symbols)
    require(sha256(snapshot(baseline)).hexdigest() == PROJECTION_SHA, "five-tick projection changed")
    grouped = channels(baseline, symbols)
    previous = next(x for x in archive["startup"] if x["minimum_load_tick"] == 3 and x["minimum_k"] == 0)
    integer_witness = tuple(bytes.fromhex(previous["assignment_hex"]))
    require(previous["status"] == "OPTIMAL" and previous["net_upper"] == 146, "unexpected CP-SAT reference")
    metadata = {
        "native_source_sha256": native_digest,
        "minimum_load_tick": 3,
        "minimum_optional_choices": 0,
        "native_net_requirement": required,
        "integer_reference": {k: previous[k] for k in ("net_upper", "status", "deterministic_time")},
    }
    return baseline, symbols, grouped, integer_witness, [v.name for v in original.variables], metadata


def variants(baseline, grouped, integer_witness):
    for variant in ("clauses", "total", "telescope", "joint"):
        model = baseline.clone()
        added = strengthen(model, grouped, variant)
        lp = build_boolean_lp(model)
        require(check_boolean_lp_point(lp, integer_witness) == 146, "strengthening rejected original CP-SAT witness")
        yield variant, model, lp, added


def replay_certificate(lp, result):
    require(result["source_sha256"] == lp.source_sha256, "certificate model differs")
    value = check_boolean_lp_point(lp, result["point"])
    bound = check_boolean_lp_bound(lp, result["bound_multipliers"])
    require(
        str(value) == result["exact_point_objective"] == result["exact_directional_bound"] == str(bound),
        "certificate does not prove the recorded LP optimum",
    )
    return value


def run(raw, deterministic_budget, iterations):
    baseline, symbols, grouped, integer_witness, names, metadata = reconstruct(raw)
    arms = {}
    for variant, model, lp, added in variants(baseline, grouped, integer_witness):
        result = diagnose_boolean_lp(model, deterministic_budget=deterministic_budget, iteration_limit=iterations)
        objective = replay_certificate(lp, result)
        arms[variant] = {"rows_added": added, "lp": result}
        if variant == "clauses":
            arms[variant]["diagnostics"] = fractional_diagnostics(symbols, grouped, result, names)
        print(variant, objective, result["iterations"], added, flush=True)
    return metadata | {"arms": arms}


def check_receipt(raw, receipt):
    baseline, symbols, grouped, integer_witness, names, metadata = reconstruct(raw)
    require(all(receipt[k] == v for k, v in metadata.items()), "receipt source or branch differs")
    for variant, _, lp, added in variants(baseline, grouped, integer_witness):
        arm = receipt["arms"][variant]
        require(arm["rows_added"] == added, "recorded added row counts differ")
        objective = replay_certificate(lp, arm["lp"])
        if variant == "clauses":
            require(
                arm["diagnostics"] == fractional_diagnostics(symbols, grouped, arm["lp"], names),
                "recorded fractional diagnostics differ",
            )
        print(variant, objective, "verified", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--check", action="store_true", help="replay the supplied receipt without a solver")
    parser.add_argument("--budget", type=float, default=4)
    parser.add_argument("--iterations", type=int, default=20_000)
    args = parser.parse_args()
    raw = read_model(args.source)
    if args.check:
        check_receipt(raw, json.loads(gzip.decompress(args.output.read_bytes())))
    else:
        with args.output.open("xb") as output:
            report = run(raw, args.budget, args.iterations)
            output.write(gzip.compress((json.dumps(report, indent=2) + "\n").encode(), mtime=0))


if __name__ == "__main__":
    main()
