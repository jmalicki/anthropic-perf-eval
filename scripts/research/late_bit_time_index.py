"""Pinned-implementation, source-projected time-indexed native calendar.

This is a relaxation: drop scratch, nonlinear/multi-variable rows, and rows
with unpinned guards; keep every source unary/difference/lin-max lower side,
including latent variables, plus every active unit engine interval.  Infeasible
would exclude this fixed seven-choice mode at the selected horizon only.
"""

from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter, defaultdict
from hashlib import sha256
from math import isfinite
from pathlib import Path
from runpy import run_path

from ortools.sat.python import cp_model

ROOT = Path(__file__).resolve().parents[2]
STUDY = ROOT / "docs/research"
ENGINE = {"valu": 6, "alu": 12, "load": 2, "store": 2, "flow": 1}


def build(horizon: int, encoding: str):
    check = run_path(str(STUDY / "late-bit-load-precedence/check.py"))
    raw = gzip.decompress((STUDY / "late-bit-affine-join/open.pb.gz").read_bytes())
    if sha256(raw).hexdigest() != check["SOURCES"]["open"]:
        raise ValueError("native source digest mismatch")
    proto = check["pb"].CpModelProto.FromString(raw)
    (goal,) = proto.objective.vars
    if proto.variables[goal].name != "makespan" or list(proto.objective.coeffs) != [1]:
        raise ValueError("unexpected objective")
    groups = check["alternatives"](proto, 7)
    # All-original implementation only. Unknown source guards are not assumed.
    selected = {literal for a, b in groups for literal in (a, ~b)}
    facts = check["differences"](proto)
    edges = check["selected_edges"](facts, selected)
    zero = len(proto.variables)
    edges.append((goal, zero, -horizon))
    for original, alternate in groups:
        edges.extend(
            (
                (zero, original, 1),
                (original, zero, -1),
                (zero, alternate, 0),
                (alternate, zero, 0),
            )
        )
    early = check["close"](zero + 1, edges, zero)
    late = check["close"](zero + 1, [(v, u, lag) for u, v, lag in edges], zero)
    jobs = defaultdict(list)
    for name, expected in ENGINE.items():
        rows = [r for r in proto.constraints if r.name == f"cumul_{name}"]
        if (
            len(rows) != 1
            or rows[0].enforcement_literal
            or not rows[0].HasField("cumulative")
        ):
            raise ValueError(f"unexpected {name} cumulative")
        cumul = rows[0].cumulative
        if cumul.capacity.vars or cumul.capacity.offset != expected:
            raise ValueError(f"unexpected {name} capacity")
        for index, demand in zip(cumul.intervals, cumul.demands, strict=True):
            row = proto.constraints[index]
            if not set(row.enforcement_literal) <= selected:
                continue
            interval = row.interval
            if (
                not row.HasField("interval")
                or demand.vars
                or demand.offset != 1
                or list(interval.start.coeffs) != [1]
                or len(interval.start.vars) != 1
                or interval.start.offset != 0
                or interval.end.vars != interval.start.vars
                or list(interval.end.coeffs) != [1]
                or interval.end.offset != 1
                or interval.size.vars
                or interval.size.offset != 1
            ):
                raise ValueError(f"non-unit {name} interval {index}")
            jobs[name].append(interval.start.vars[0])
    model = cp_model.CpModel()
    clocks = [
        model.new_int_var(v.domain[0], v.domain[-1], f"v{i}")
        for i, v in enumerate(proto.variables)
    ]
    for u, v, lag in edges:
        if u == zero:
            model.add(clocks[v] >= lag)
        elif v == zero:
            model.add(clocks[u] <= -lag)
        else:
            model.add(clocks[v] >= clocks[u] + lag)
    active = {i for row in jobs.values() for i in row}
    by_clock = {}
    for clock in sorted(active):
        lo, hi = early[clock], -late[clock]
        if not (0 <= lo <= hi < horizon):
            raise ValueError(f"invalid issue window {clock}: {lo}..{hi}")
        model.add_linear_constraint(clocks[clock], lo, hi)
        if encoding == "indexed":
            flags = {
                tick: model.new_bool_var(f"issue_{clock}_{tick}")
                for tick in range(lo, hi + 1)
            }
            model.add_exactly_one(flags.values())
            model.add(clocks[clock] == sum(t * flag for t, flag in flags.items()))
            by_clock[clock] = flags
    for name, capacity in ENGINE.items():
        if encoding == "indexed":
            for tick in range(horizon):
                issues = [
                    by_clock[clock][tick]
                    for clock in jobs[name]
                    if tick in by_clock[clock]
                ]
                if issues:
                    model.add(sum(issues) <= capacity)
        else:
            intervals = [
                model.new_fixed_size_interval_var(clocks[clock], 1, f"{name}_{i}")
                for i, clock in enumerate(jobs[name])
            ]
            model.add_cumulative(intervals, [1] * len(intervals), capacity)
    receipt = {
        "source_sha256": sha256(raw).hexdigest(),
        "horizon": horizon,
        "mode": "all-original",
        "encoding": encoding,
        "selected_literals": sorted(selected),
        "source_difference_edges": len(edges),
        "active_issues": {name: len(row) for name, row in jobs.items()},
        "distinct_active_clocks": len(active),
        "time_booleans": sum(map(len, by_clock.values())),
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
    }
    return model, receipt, (proto, groups, edges, jobs, early, late)


def verify_incumbent(context):
    proto, groups, edges, jobs, early, late = context
    assignments = json.loads(
        gzip.decompress(
            (STUDY / "late-bit-affine-join/assignments.json.gz").read_bytes()
        )
    )
    values = assignments["result-original"]
    if len(values) != len(proto.variables):
        raise ValueError("wrong incumbent length")
    extended = values + [0]
    if any((values[a], values[b]) != (1, 0) for a, b in groups):
        raise ValueError("incumbent is not all-original")
    if any(extended[v] < extended[u] + lag for u, v, lag in edges):
        raise ValueError("incumbent violates a retained source edge")
    peaks = {}
    for name, clocks in jobs.items():
        counts = Counter(values[c] for c in clocks)
        peaks[name] = max(counts.values(), default=0)
        if peaks[name] > ENGINE[name] or any(
            not early[c] <= values[c] <= -late[c] for c in clocks
        ):
            raise ValueError(f"incumbent violates {name} dates/capacity")
    (goal,) = proto.objective.vars
    return {
        "incumbent": "result-original",
        "objective": values[goal],
        "engine_peaks": peaks,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--horizon", type=int, default=123)
    parser.add_argument("--budget", type=float, default=4.0)
    parser.add_argument(
        "--encoding", choices=("indexed", "interval"), default="indexed"
    )
    parser.add_argument(
        "--pair",
        action="store_true",
        help="solve interval then indexed under one lease",
    )
    parser.add_argument("--export-only", action="store_true")
    parser.add_argument(
        "--verify-incumbent",
        action="store_true",
        help="check archived 134 incumbent without solving",
    )
    args = parser.parse_args()
    if args.horizon <= 0 or not isfinite(args.budget) or args.budget <= 0:
        parser.error("positive finite horizon and deterministic budget required")
    for encoding in ("interval", "indexed") if args.pair else (args.encoding,):
        model, receipt, context = build(args.horizon, encoding)
        if args.verify_incumbent:
            receipt["incumbent_check"] = verify_incumbent(context)
        elif not args.export_only:
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.random_seed = 0
            solver.parameters.max_deterministic_time = args.budget
            status = solver.solve(model)
            receipt.update(
                status=solver.status_name(status),
                deterministic_time=solver.response_proto.deterministic_time,
                branches=solver.num_branches,
                conflicts=solver.num_conflicts,
                budget=args.budget,
            )
        print(json.dumps(receipt, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
