"""Compare window calendars with matched time-indexed transfers on native select pairs."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
from itertools import product
import json
import math
from pathlib import Path
import sys

from google.protobuf import text_format
import ortools
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

RESEARCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(RESEARCH / "native-proof-strength"),
    str(RESEARCH / "discover-flow-pairs"),
    str(RESEARCH.parents[1]),
]
from discover import discover
from endpoint import objective_cap, require, tighten
from prefix import CAPACITY, task_list
from startup_choices import encoding_rows
from scripts.research.cpsat_schedule_crossover import verify_assignment

SOURCE = "fcbf5951f3ed721bade7d1a87326ff0f8c95ccbf9fefdb123a0da33dbd24ba34"
NATIVE = RESEARCH / "cpsat-lab-three-round"
H53_WINDOW_WITNESS = Path(__file__).with_name("native-h53-window-witness.json.gz")
CUBES = tuple(product((0, 1), repeat=2))
CAP_FAMILIES = ("cumul_flow", "cumul_valu")


@dataclass(frozen=True)
class Select:
    stem: int
    bit: int
    vector: int
    release: int
    offset: int


@dataclass(frozen=True)
class Pair:
    first: Select
    second: Select
    lag: int
    second_lag: int
    tail: int

    def signature(self):
        return (
            self.first.release,
            self.second.release,
            self.first.offset,
            self.second.offset,
            self.lag,
            self.second_lag,
            self.tail,
        )


def load_source(path):
    raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    require(sha256(raw).hexdigest() == SOURCE, "expected the pinned three-round native source")
    return cp_model_pb2.CpModelProto.FromString(raw)


def extract(proto):
    """Recover and verify each exact source pairing and both actual issue coordinates."""
    found = discover(proto)
    best = found["best"]
    require(best is not None and best["pairs"] == 4, "expected four disjoint discovered pairs")
    names = {var.name: i for i, var in enumerate(proto.variables) if var.name}
    intervals = Counter(task_list(proto))
    vector_rows = defaultdict(list)
    for resource in proto.constraints:
        if resource.name == "cumul_valu":
            for i in resource.cumulative.intervals:
                row = proto.constraints[i]
                if row.enforcement_literal:
                    vector_rows[row.interval.start.vars[0], row.enforcement_literal[0]].append(i)
    equal = defaultdict(list)
    for i, row in enumerate(proto.constraints):
        if row.HasField("linear") and not row.enforcement_literal:
            a = row.linear
            if len(a.vars) == 2 and sorted(a.coeffs) == [-1, 1] and len(a.domain) == 2 and a.domain[0] == a.domain[1]:
                target = a.vars[list(a.coeffs).index(1)]
                source = a.vars[list(a.coeffs).index(-1)]
                equal[source, target].append((a.domain[0], i))
                equal[target, source].append((-a.domain[0], i))

    def get_select(stem, bit):
        require(intervals["cumul_flow", stem, ~bit] == 1, "missing complementary FLOW issue")
        vectors = [i for engine, i, lit in intervals if engine == "cumul_valu" and lit == bit]
        require(len(vectors) == 1 and intervals["cumul_valu", vectors[0], bit] == 1, "missing unique FMA issue")
        vector = vectors[0]
        require(equal[stem, vector], "missing unconditional FLOW-to-FMA issue-clock channel")
        offset, channel = equal[stem, vector][0]
        require(all(value == offset for value, _ in equal[stem, vector]), "inconsistent select clock channel")
        require(offset == 1 and list(proto.variables[bit].domain) == [0, 1], "unexpected select timing")
        (vector_row,) = vector_rows[vector, bit]
        return Select(stem, bit, vector, proto.variables[stem].domain[0], offset), channel, vector_row

    pairs = []
    evidence = []
    for member in best["members"]:
        selects, channels, physical_rows = zip(
            *(
                get_select(names[clock], names[choice])
                for clock, choice in zip(member["clocks"], member["selectors"], strict=True)
            ),
            strict=True,
        )
        first, second = selects
        first_mode = proto.constraints[member["mode_rows"][0]].linear
        require(first_mode.domain[0] == best["first_lag"], "discovered first mode lag differs")
        pairs.append(Pair(first, second, best["first_lag"], best["second_lag"], best["tail"]))
        evidence.append(
            member
            | {
                "issue_clock_channel_rows": list(channels),
                "actual_valu_interval_rows": list(physical_rows),
                "actual_valu_clocks": [proto.variables[s.vector].name for s in selects],
            }
        )
    vec_bits = {lit for engine, _, lit in intervals if engine == "cumul_valu" and lit is not None and lit >= 0}
    select_clocks = {
        clock
        for engine, clock, lit in intervals
        if engine == "cumul_flow" and lit is not None and lit < 0 and ~lit in vec_bits
    }
    candidate_pairs = []
    for row_index, row in enumerate(proto.constraints):
        if row.HasField("linear"):
            a = row.linear
            if (
                len(a.vars) == 3
                and sorted(a.coeffs) == [-1, -1, 1]
                and any(i in select_clocks and k == -1 for i, k in zip(a.vars, a.coeffs, strict=True))
                and any(i in select_clocks and k == 1 for i, k in zip(a.vars, a.coeffs, strict=True))
            ):
                candidate_pairs.append(row_index)
    require(
        set(candidate_pairs) == {item["mode_rows"][0] for item in evidence},
        "some direct select-to-select rows lack a checked match",
    )
    require(
        len({s.stem for p in pairs for s in (p.first, p.second)}) == 2 * len(pairs)
        and len({s.bit for p in pairs for s in (p.first, p.second)}) == 2 * len(pairs),
        "source clock/selector matching is not disjoint",
    )
    return pairs, {
        "candidate_mode_edges": found["candidate_mode_edges"],
        "flow_fma_select_clocks": len(select_clocks),
        "direct_select_to_select_mode_rows": candidate_pairs,
        "source_members": evidence,
        "source_four_pair_bound": best["bound"],
    }


def calendar_window(pair, cube, side, horizon, joint):
    x, y = cube
    ra, rb, oa, ob, d1, d2, tail = pair.signature()
    if side == 0:
        return ra + oa * x, horizon - d1 - x - d2 - tail - (y if joint else 0) + oa * x
    release = max(rb, ra + d1 + x) if joint else rb
    return release + ob * y, horizon - d2 - y - tail + ob * y


def issue_windows(proto, picked, horizon):
    """Independent resource windows conditioned only on each original presence."""
    capped = cp_model_pb2.CpModelProto()
    capped.CopyFrom(proto)
    objective_cap(capped, horizon)
    _, _, bounds, _, _, conditional = tighten(capped)
    n = len(capped.variables)
    buckets = defaultdict(list)
    for resource, clock, literal in task_list(capped):
        if (resource, clock, literal) not in picked:
            active = conditional.get(literal, {})
            lo = max(bounds[clock], active.get(clock, bounds[clock]))
            hi = -max(bounds[n + clock], active.get(n + clock, bounds[n + clock]))
            buckets[resource, literal, lo, hi].append(clock)
    return buckets


def build(proto, pairs, horizon, arm, scope):
    model = cp_model.CpModel()
    bins = defaultdict(list)
    mode = {}
    cohorts = defaultdict(list)
    states = {}
    histograms, events, residual = {}, {}, {}
    picked = set()
    for pair in pairs:
        cohorts[pair.signature()].append(pair)
        for select in (pair.first, pair.second):
            mode[select.bit] = model.new_bool_var(f"mode_{select.bit}")
            picked.update({("cumul_flow", select.stem, ~select.bit), ("cumul_valu", select.vector, select.bit)})
    if scope == "native":
        encoding_rows(proto, model, mode)
    for g, members in enumerate(cohorts.values()):
        for p, pair in enumerate(members):
            for cube in CUBES:
                states[g, p, cube] = model.new_bool_var(f"case_{g}_{p}_{cube[0]}{cube[1]}")
            model.add(sum(states[g, p, cube] for cube in CUBES) == 1)
            model.add(sum(states[g, p, cube] for cube in CUBES if cube[0]) == mode[pair.first.bit])
            model.add(sum(states[g, p, cube] for cube in CUBES if cube[1]) == mode[pair.second.bit])
        for cube in CUBES:
            count = model.new_int_var(0, len(members), f"count_{g}_{cube[0]}{cube[1]}")
            histograms[g, cube] = count
            model.add(count == sum(states[g, p, cube] for p in range(len(members))))
            schedules = []
            for side in (0, 1):
                lo, hi = calendar_window(members[0], cube, side, horizon, arm == "joint_windows")
                schedule = {}
                for tick in range(lo, hi + 1):
                    event = model.new_int_var(0, len(members), f"start_{g}_{cube[0]}{cube[1]}_{side}_{tick}")
                    schedule[tick] = event
                    events[g, cube, side, tick] = event
                    bins[CAP_FAMILIES[cube[side]], tick].append(event)
                model.add(sum(schedule.values()) == count)
                schedules.append(schedule)
            if arm == "transfer":
                a, b = schedules
                _, _, oa, ob, d1, _, _ = members[0].signature()
                lag = d1 + cube[0] + ob * cube[1] - oa * cube[0]
                for tick in b:
                    model.add(
                        sum(v for t, v in b.items() if t <= tick) <= sum(v for t, v in a.items() if t <= tick - lag)
                    )

    if scope == "native":
        for (engine, literal, lo, hi), clocks in issue_windows(proto, picked, horizon).items():
            total = len(clocks)
            index = max(literal, ~literal) if literal is not None else None
            if index is not None and index not in mode:
                mode[index] = model.new_bool_var(f"mode_{index}")
            active = 1 if literal is None else (mode[index] if literal >= 0 else 1 - mode[index])
            variables = {}
            for tick in range(lo, hi + 1):
                count = model.new_int_var(0, min(total, CAPACITY[engine]), f"other_{len(residual)}_{tick}")
                variables[tick] = count
                bins[engine, tick].append(count)
            model.add(sum(variables.values()) == total * active)
            residual[engine, literal, lo, hi] = variables, clocks
    for (engine, _), starts in bins.items():
        model.add(sum(starts) <= CAPACITY[engine])
    return model, (cohorts, mode, states, histograms, events, residual, bins)


def in_domain(v, repeated):
    bounds = list(repeated)
    return any(lo <= v <= hi for lo, hi in zip(bounds[::2], bounds[1::2], strict=True))


def check_assignment(model, values):
    require(len(values) == len(model.proto.variables), "projection assignment is incomplete")
    for var, value in zip(model.proto.variables, values, strict=True):
        require(
            type(value) is int and in_domain(value, var.domain), "projection variable must be an integer in its domain"
        )

    def lit(i):
        return values[max(i, ~i)] == int(i >= 0)

    for row in model.proto.constraints:
        if all(lit(i) for i in row.enforcement_literal):
            if row.has_linear():
                expr = row.linear
                lhs = sum(a * values[i] for i, a in zip(expr.vars, expr.coeffs, strict=True))
                require(in_domain(lhs, expr.domain), "projection linear row violated")
            elif row.has_bool_or():
                require(any(lit(i) for i in row.bool_or.literals), "projection disjunction violated")
            elif row.has_bool_and():
                require(all(lit(i) for i in row.bool_and.literals), "projection conjunction violated")
            else:
                raise ValueError("unexpected aggregate row type")


def assignment_from_source(model, symbols, source_values):
    cohorts, mode, states, histograms, events, residual, _ = symbols
    values = [0] * len(model.proto.variables)
    for i, symbol in mode.items():
        values[symbol.index] = source_values[i]
    for g, members in enumerate(cohorts.values()):
        for p, pair in enumerate(members):
            cube = source_values[pair.first.bit], source_values[pair.second.bit]
            values[states[g, p, cube].index] = 1
            values[histograms[g, cube].index] += 1
            for side, select in enumerate((pair.first, pair.second)):
                clock = select.vector if cube[side] else select.stem
                values[events[g, cube, side, source_values[clock]].index] += 1
    for (_, literal, _, _), (variables, clocks) in residual.items():
        if literal is None or source_values[max(literal, ~literal)] == int(literal >= 0):
            for clock in clocks:
                values[variables[source_values[clock]].index] += 1
    check_assignment(model, values)
    return values


def calendar(symbols, values):
    _, _, _, histograms, _, _, bins = symbols
    return {
        "mode_histograms": {
            str(group): {
                "".join(map(str, cube)): values[var.index] for (g, cube), var in histograms.items() if g == group
            }
            for group in sorted({g for g, _ in histograms})
        },
        "occupied_slots": {
            engine: {
                str(tick): sum(values[v.index] for v in starts)
                for (e, tick), starts in sorted(bins.items())
                if e == engine and any(values[v.index] for v in starts)
            }
            for engine in sorted({e for e, _ in bins})
        },
    }


def model_digest(model):
    wire = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    return sha256(wire.SerializeToString(deterministic=True)).hexdigest()


def replay_native_h53_windows(proto, pairs, source_values):
    wire = H53_WINDOW_WITNESS.read_bytes()
    saved = json.loads(gzip.decompress(wire))
    model, symbols = build(proto, pairs, 53, "individual_windows", "native")
    require(
        saved["source_sha256"] == SOURCE
        and saved["horizon"] == 53
        and saved["scope"] == "native"
        and saved["arm"] == "individual_windows"
        and saved["model_sha256"] == model_digest(model),
        "archived H53 calendar belongs to a different source or projection",
    )
    values = saved["assignment"]
    check_assignment(model, values)
    counted = calendar(symbols, values)
    require(counted == saved["calendar"], "archived H53 calendar counts differ")
    changed = {
        str(i): values[symbol.index] for i, symbol in symbols[1].items() if values[symbol.index] != source_values[i]
    }
    require(changed == saved["changed_source_boolean_values"], "H53 projected mode changes differ")
    return {
        "scope": "native",
        "arm": "individual_windows",
        "horizon": 53,
        "status": "CONSTRUCTIVE_WITNESS_REPLAYED",
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
        "model_sha256": saved["model_sha256"],
        "witness_sha256": sha256(wire).hexdigest(),
        "changed_source_boolean_values": changed,
        "calendar": counted,
    }


def run(proto, pairs, source_values, scope, arm, horizon, budget):
    model, symbols = build(proto, pairs, horizon, arm, scope)
    report = {
        "scope": scope,
        "arm": arm,
        "horizon": horizon,
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
        "model_sha256": model_digest(model),
    }
    if horizon == 54:
        values = assignment_from_source(model, symbols, source_values)
        report.update(status="ARCHIVED_WITNESS_REPLAYED", calendar=calendar(symbols, values))
        return report
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 90
    status = solver.solve(model)
    response = solver.response_proto
    require(status != cp_model.MODEL_INVALID, response.solution_info)
    report.update(
        status=solver.status_name(status),
        deterministic_budget=budget,
        deterministic_time=response.deterministic_time,
        branches=response.num_branches,
        conflicts=response.num_conflicts,
    )
    if status == cp_model.UNKNOWN and response.wall_time >= 90:
        report["status"] = "INCOMPLETE_WALL_BACKSTOP"
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        values = list(response.solution)
        check_assignment(model, values)
        report["calendar"] = calendar(symbols, values)
    return report


def signature_groups(pairs):
    report = []
    for key, count in Counter(pair.signature() for pair in pairs).items():
        ra, rb, oa, ob, d1, d2, tail = key
        report.append(
            {
                "matched_pairs": count,
                "stem_releases": [ra, rb],
                "valu_clock_offsets": [oa, ob],
                "stem_lags_before_mode_bits": [d1, d2],
                "unconditional_tail_lag": tail,
                "physical_transfer_lag_by_mode_cube": {f"{x}{y}": d1 + x + ob * y - oa * x for x, y in CUBES},
            }
        )
    return report


def h53_capacity_certificate(pairs):
    """Check the contradiction by local date support and FLOW quota arithmetic."""
    slots = set()
    minimum_issues = 0
    for pair in pairs:
        permitted = []
        for cube in CUBES:
            x, y = cube
            a = calendar_window(pair, cube, 0, 53, False)
            b = calendar_window(pair, cube, 1, 53, False)
            lag = pair.lag + x + pair.second.offset * y - pair.first.offset * x
            if a[0] <= a[1] and b[0] <= b[1] and a[0] + lag <= b[1]:
                permitted.append(cube)
                for choice, (lo, hi) in zip(cube, (a, b), strict=True):
                    if choice == 0:
                        slots.update(range(lo, hi + 1))
        minimum_issues += min(cube.count(0) for cube in permitted)
    capacity = len(slots) * CAPACITY["cumul_flow"]
    require(minimum_issues > capacity, "matched H53 quotas do not imply a strict FLOW overload")
    return {"required_flow_issues": minimum_issues, "flow_ticks": sorted(slots), "flow_capacity": capacity}


def static_separations(proto, pairs, source_values):
    h53 = source_values.copy()
    h54 = source_values.copy()
    for index, pair in enumerate(pairs):
        for side, select in enumerate((pair.first, pair.second)):
            h53[select.bit] = 1
            h53[select.vector] = 38 + side
            h54[select.bit] = int(index != 0)
            if index == 0:
                h54[select.stem] = 39 - side
            else:
                h54[select.vector] = 38 + 2 * side
    report = {}
    for horizon, arm, values in ((53, "individual_windows", h53), (54, "joint_windows", h54)):
        baseline, baseline_symbols = build(proto, pairs, horizon, arm, "pairs")
        aggregate = assignment_from_source(baseline, baseline_symbols, values)
        transferred, symbols = build(proto, pairs, horizon, "transfer", "pairs")
        try:
            assignment_from_source(transferred, symbols, values)
        except ValueError as error:
            require(str(error) == "projection linear row violated", "unexpected transfer failure")
        else:
            raise ValueError("expected an explicit calendar rejected by the transfer rows")
        report[f"h{horizon}"] = {
            "admitted_by": arm,
            "rejected_by": "transfer",
            "calendar": calendar(baseline_symbols, aggregate),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=NATIVE / "native-model.pb.gz", type=Path)
    parser.add_argument("--budget", default=1.0, type=float)
    parser.add_argument("--replay-only", action="store_true", help="skip H53 solver arms")
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("expected a positive finite deterministic budget")
    source = load_source(args.source)
    source_values_raw = gzip.decompress((NATIVE / "native-54.solution.json.gz").read_bytes())
    source_values = json.loads(source_values_raw)
    verify_assignment(source, source_values)
    require(
        len(source_values) == len(source.variables) and source_values[source.objective.vars[0]] == 54,
        "unexpected archived H54 assignment",
    )
    pairs, evidence = extract(source)
    print(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "h54_assignment_sha256": sha256(source_values_raw).hexdigest(),
                "ortools_version": ortools.__version__,
                "num_workers": 1,
                "random_seed": 0,
                "signature_groups": signature_groups(pairs),
                **evidence,
            }
        ),
        flush=True,
    )
    print(
        json.dumps(
            {
                "static_separations": static_separations(source, pairs, source_values),
                "h53_transfer_capacity_certificate": h53_capacity_certificate(pairs),
            }
        ),
        flush=True,
    )
    print(json.dumps(replay_native_h53_windows(source, pairs, source_values)), flush=True)
    for scope in ("pairs", "native"):
        for arm in ("individual_windows", "joint_windows", "transfer"):
            for horizon in (54,) if args.replay_only else (53, 54):
                print(json.dumps(run(source, pairs, source_values, scope, arm, horizon, args.budget)), flush=True)


if __name__ == "__main__":
    main()
