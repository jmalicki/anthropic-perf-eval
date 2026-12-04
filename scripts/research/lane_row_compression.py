"""Prepare matched sorted-lane CP-SAT models with and without implied rows."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re

from ortools.sat import cp_model_pb2 as pb


LANE = re.compile(r"alu_c(\d+)_([0-7])")
LOWER = re.compile(r"shift_alu_prec_\d+_\d+_dep_\d+_(?:valu|off)")
START = re.compile(r"scratch_shifted_start_ge_alu_\d+_\d+")
UPPER = re.compile(r"completion_ge_alu_\d+_\d+")


def lanes(model):
    groups = {}
    for i, var in enumerate(model.variables):
        match = LANE.fullmatch(var.name)
        if match:
            op, lane = map(int, match.groups())
            groups.setdefault(op, {})[lane] = i
    if not groups or any(set(group) != set(range(8)) for group in groups.values()):
        raise ValueError("expected eight lanes for every shiftable op")
    return tuple(tuple(group[i] for i in range(8)) for group in groups.values())


def exact_rows(model):
    """Canonicalize row representation without changing enforcement or domain."""
    for i, row in enumerate(model.constraints):
        if row.HasField("linear"):
            terms = tuple(sorted(zip(row.linear.vars, row.linear.coeffs, strict=True)))
            yield i, row.name, (tuple(sorted(row.enforcement_literal)), tuple(row.linear.domain), terms)


def add_lane_orders(model):
    if any(c.name.startswith("lane_order_") for c in model.constraints):
        raise ValueError("expected free lanes")
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    for group in lanes(model):
        if any(hint.get(a, 0) > hint.get(b, 0) for a, b in zip(group, group[1:])):
            raise ValueError("input hint has unsorted lanes")
        for a, b in zip(group, group[1:]):
            row = model.constraints.add(name=f"lane_order_{a}_{b}")
            row.linear.vars.extend([a, b])
            row.linear.coeffs.extend([-1, 1])
            row.linear.domain.extend([0, 2**63 - 1])


def implied_rows(model):
    """Drop only a directed substitution that has an exact, retained witness."""
    rows = list(exact_rows(model))
    by_signature = {signature for _, _, signature in rows}
    member = {}
    for group in lanes(model):
        for a, b in zip(group, group[1:]):
            order = ((), (0, 2**63 - 1), tuple(sorted(((a, -1), (b, 1)))))
            if order not in by_signature:
                raise ValueError("missing unconditional lane order")
        member.update((var, group) for var in group)
    drop = {}
    for i, name, (enforced, domain, terms) in rows:
        if LOWER.fullmatch(name) or START.fullmatch(name):
            kind, keep, coeff = ("scratch" if START.fullmatch(name) else "dependency"), 0, 1
        elif UPPER.fullmatch(name):
            kind, keep, coeff = "completion", -1, -1
        else:
            continue
        used = [(var, scale) for var, scale in terms if var in member]
        if (
            len(used) != 1
            or used[0][1] != coeff
            or len(domain) != 2
            or domain[0] > domain[1]
            or domain[1] != 2**63 - 1
        ):
            continue
        var, _ = used[0]
        extreme = member[var][keep]
        if var == extreme:
            continue
        witness = tuple(sorted((extreme if x == var else x, k) for x, k in terms))
        if (enforced, domain, witness) in by_signature:
            drop[i] = kind
    return drop


def remove_rows(model, drop):
    old = list(model.constraints)
    del model.constraints[:]
    remap = {}
    for i, row in enumerate(old):
        if i not in drop:
            remap[i] = len(model.constraints)
            model.constraints.add().CopyFrom(row)
    for row in model.constraints:
        if row.HasField("cumulative"):
            refs = [row.cumulative.intervals]
        elif row.HasField("no_overlap"):
            refs = [row.no_overlap.intervals]
        elif row.HasField("no_overlap_2d"):
            refs = [row.no_overlap_2d.x_intervals, row.no_overlap_2d.y_intervals]
        else:
            continue
        for field in refs:
            field[:] = [remap[i] for i in field]


def compare(out, dtime):
    from scripts.research.cpsat_proto_ops import solve

    for name in ("sorted", "compressed"):
        model = pb.CpModelProto.FromString((out / f"{name}.pb").read_bytes())
        status, incumbent, bound, response, _ = solve(
            model,
            dtime=dtime,
            params={"random_seed": 0, "randomize_search": True, "linearization_level": 2, "cp_model_probing_level": 2},
            log=True,
        )
        print(
            json.dumps(
                {
                    "arm": name,
                    "status": status,
                    "incumbent": incumbent,
                    "bound": bound,
                    "deterministic_time": response.deterministic_time,
                    "branches": response.num_branches,
                    "conflicts": response.num_conflicts,
                    "int_propagations": response.num_integer_propagations,
                }
            ),
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("free", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--deterministic-time", type=float, default=0)
    args = parser.parse_args()
    if not math.isfinite(args.deterministic_time) or args.deterministic_time < 0:
        parser.error("deterministic time must be finite and nonnegative")
    args.out.mkdir()
    model = pb.CpModelProto.FromString(args.free.read_bytes())
    initial = len(model.constraints)
    add_lane_orders(model)
    (args.out / "sorted.pb").write_bytes(model.SerializeToString())
    drop = implied_rows(model)
    remove_rows(model, drop)
    (args.out / "compressed.pb").write_bytes(model.SerializeToString())
    print(
        json.dumps(
            {
                "free_rows": initial,
                "sorted_rows": len(model.constraints) + len(drop),
                "compressed_rows": len(model.constraints),
                "drops": dict(Counter(drop.values())),
            },
            indent=2,
        ),
        flush=True,
    )
    if args.deterministic_time:
        compare(args.out, args.deterministic_time)


if __name__ == "__main__":
    main()
