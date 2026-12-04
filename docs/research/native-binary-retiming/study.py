#!/usr/bin/env python3
"""One-tick, fixed-mode native neighborhood with explicit boundary deltas."""

import argparse
import gzip
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
CLOCK = re.compile(r"(?:c\d+|alu_c\d+_\d+)\Z")


def active(lits, hint):
    return all(hint[x] == 1 if x >= 0 else hint[-x - 1] == 0 for x in lits)


def build(p, *, redundant=True):
    hint = dict(zip(p.solution_hint.vars, p.solution_hint.values, strict=True))
    for i, v in enumerate(p.variables):
        if i not in hint and len(v.domain) == 2 and v.domain[0] == v.domain[1]:
            hint[i] = v.domain[0]
    if len(hint) != len(p.variables):
        raise ValueError("incomplete native hint")
    original_n = len(p.variables)
    for i, v in enumerate(p.variables[:original_n]):
        if list(v.domain) == [0, 1] and not CLOCK.fullmatch(v.name):
            v.domain[:] = [hint[i], hint[i]]
    bits = {}
    for i, v in enumerate(p.variables[:original_n]):
        if not CLOCK.fullmatch(v.name):
            continue
        b = p.variables.add(name="advance_" + v.name)
        b.domain.extend([0, 1])
        bits[i] = len(p.variables) - 1
        ct = p.constraints.add(name="binary_clock_link")
        ct.linear.vars.extend([i, bits[i]])
        ct.linear.coeffs.extend([1, 1])
        ct.linear.domain.extend([hint[i], hint[i]])
        p.solution_hint.vars.append(bits[i])
        p.solution_hint.values.append(0)
    zero_rows = 0
    rows = list(p.constraints)
    for ct in rows:
        if (
            not redundant
            or not ct.HasField("linear")
            or len(ct.linear.vars) != 2
            or not active(ct.enforcement_literal, hint)
        ):
            continue
        a, b = ct.linear.vars
        ca, cb = ct.linear.coeffs
        if a not in bits or b not in bits or sorted([ca, cb]) != [-1, 1]:
            continue
        val = ca * hint[a] + cb * hint[b]
        lo, hi = ct.linear.domain
        if val == lo or val == hi:
            # Original row remains in place; this derived row expresses the same bound on bits.
            row = p.constraints.add(name="zero_slack_advance")
            row.linear.vars.extend([bits[a], bits[b]])
            row.linear.coeffs.extend([-ca, -cb])
            row.linear.domain.extend(
                [lo - val if lo > -(1 << 62) else -(1 << 63), hi - val if hi < (1 << 62) else (1 << 63) - 1]
            )
            zero_rows += 1
    boundaries = 0
    for ct in rows:
        if not redundant or not ct.HasField("cumulative") or ct.name == "cumul_scratch":
            continue
        capacity = ct.cumulative.capacity
        if capacity.vars:
            raise ValueError("nonconstant engine capacity")
        occupancy = defaultdict(int)
        delta = defaultdict(lambda: defaultdict(int))
        for index, demand in zip(ct.cumulative.intervals, ct.cumulative.demands, strict=True):
            interval = p.constraints[index]
            if not active(interval.enforcement_literal, hint):
                continue
            st, en, sz = interval.interval.start, interval.interval.end, interval.interval.size
            if (
                demand.vars
                or len(st.vars) != 1
                or list(st.coeffs) != [1]
                or sz.vars
                or sz.offset != 1
                or list(en.vars) != list(st.vars)
                or list(en.coeffs) != [1]
                or en.offset != st.offset + 1
            ):
                raise ValueError("unsupported active engine interval")
            clock = st.vars[0]
            tick = hint[clock] + st.offset
            weight = demand.offset
            occupancy[tick] += weight
            if clock in bits:
                delta[tick][bits[clock]] -= weight
                delta[tick - 1][bits[clock]] += weight
        for tick in sorted(set(occupancy) | set(delta)):
            terms = [(v, c) for v, c in delta[tick].items() if c]
            if not terms:
                continue
            row = p.constraints.add(name=f"engine_boundary_{ct.name}_{tick}")
            row.linear.vars.extend(v for v, _ in terms)
            row.linear.coeffs.extend(c for _, c in terms)
            row.linear.domain.extend([-(1 << 63), capacity.offset - occupancy[tick]])
            boundaries += 1
    obj = p.objective.vars[0]
    cap = p.constraints.add(name="target_882")
    cap.linear.vars.append(obj)
    cap.linear.coeffs.append(1)
    cap.linear.domain.extend([-(1 << 63), 882])
    return len(bits), zero_rows, boundaries


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--budget", type=float, default=4)
    ap.add_argument("--no-redundant", action="store_true")
    args = ap.parse_args()
    raw = gzip.decompress(args.model.read_bytes())
    if hashlib.sha256(raw).hexdigest() != SHA:
        raise ValueError("wrong native model")
    p = cp_model_pb2.CpModelProto.FromString(raw)
    counts = build(p, redundant=not args.no_redundant)
    args.output.mkdir()
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(p))
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_deterministic_time = args.budget
    solver.parameters.max_time_in_seconds = 600
    solver.parameters.linearization_level = 2
    solver.parameters.cp_model_probing_level = 2
    solver.parameters.log_search_progress = True
    status = solver.solve(model)
    r = solver.response_proto
    report = dict(
        status=solver.status_name(status),
        source_sha256=SHA,
        binary_clocks=counts[0],
        zero_slack_rows=counts[1],
        engine_boundary_rows=counts[2],
        deterministic_time=r.deterministic_time,
        branches=r.num_branches,
        conflicts=r.num_conflicts,
        integer_propagations=r.num_integer_propagations,
        lp_iterations=r.num_lp_iterations,
    )
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        (args.output / "solution.json").write_text(
            json.dumps(list(r.solution[: len(cp_model_pb2.CpModelProto.FromString(raw).variables)]))
        )
    (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
