"""Read the necessary scalar-shift count at a target makespan from native CP-SAT rows."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import gzip
import json
import math
from pathlib import Path
import re

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_proto_ops import index_ops
from scripts.research.consumer_lane_minimum import share_consumer_minima

CAPACITY = {"capacity_valu": (6, 1), "capacity_alu": (12, -8)}
MAX_INT = (1 << 63) - 1


@dataclass
class ShiftCapacity:
    indices: list[int]
    makespan: int
    rows: dict[str, int]

    @classmethod
    def from_model(cls, model):
        ops, names = index_ops(model)
        indices = sorted(op.shift for op in ops.values() if op.shift is not None)
        if (
            sum(re.fullmatch(r"shift_\d+", v.name) is not None for v in model.variables) != len(indices)
            or sum(v.name == "makespan" for v in model.variables) != 1
        ):
            raise ValueError("ambiguous native shift or makespan name")
        if (
            not indices
            or "makespan" not in names
            or any(list(model.variables[i].domain) not in ([0, 1], [0, 0], [1, 1]) for i in indices)
        ):
            raise ValueError("expected native Boolean shifts and makespan")
        rows = {}
        shifts = set(indices)
        for i, row in enumerate(model.constraints):
            if row.name not in CAPACITY:
                continue
            if row.name in rows or row.enforcement_literal or not row.HasField("linear"):
                raise ValueError(f"expected one unconditional linear {row.name} row")
            linear = row.linear
            terms = dict(zip(linear.vars, linear.coeffs, strict=True))
            coeff_h, coeff_shift = CAPACITY[row.name]
            if (
                list(linear.domain) != [0, MAX_INT]
                or len(terms) != len(linear.vars)
                or any(var < 0 or var >= len(model.variables) for var in terms)
                or terms.get(names["makespan"]) != coeff_h
                or any(terms.get(var) != coeff_shift for var in shifts)
            ):
                raise ValueError(f"unsupported {row.name} coefficients or domain")
            rows[row.name] = i
        if rows.keys() != CAPACITY.keys():
            raise ValueError("missing native arithmetic capacity row")
        return cls(indices, names["makespan"], rows)

    def hinted_count(self, model):
        hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
        values = []
        for i in self.indices:
            domain = model.variables[i].domain
            if i in hint:
                values.append(hint[i])
            elif domain[0] == domain[-1]:
                values.append(domain[0])
            else:
                return None
        return sum(values)

    def bounds(self, model, horizon):
        """Maximize each row's other terms separately, granting every other choice."""
        if horizon < 1:
            raise ValueError("a positive makespan is required")
        shifts = set(self.indices)
        lo = sum(model.variables[i].domain[0] for i in shifts)
        hi = sum(model.variables[i].domain[-1] for i in shifts)
        for name, row_id in self.rows.items():
            coeff_h, coeff_shift = CAPACITY[name]
            residual = horizon * coeff_h
            row = model.constraints[row_id].linear
            for var, coeff in zip(row.vars, row.coeffs, strict=True):
                if var == self.makespan or var in shifts:
                    continue
                domain = model.variables[var].domain
                residual += coeff * (domain[-1] if coeff > 0 else domain[0])
            if coeff_shift > 0:
                lo = max(lo, -(residual // coeff_shift))
            else:
                hi = min(hi, residual // -coeff_shift)
        return lo, hi

    def factor(self, model):
        """Give every original assignment the unique extension total = sum(shifts)."""
        hint = self.hinted_count(model)
        shifts = set(self.indices)
        total = len(model.variables)
        model.variables.add(name="total_shifted_ops", domain=[0, len(shifts)])
        for name, i in self.rows.items():
            row = model.constraints[i].linear
            other = [(v, c) for v, c in zip(row.vars, row.coeffs, strict=True) if v not in shifts]
            del row.vars[:]
            del row.coeffs[:]
            for var, coeff in other + [(total, CAPACITY[name][1])]:
                row.vars.append(var)
                row.coeffs.append(coeff)
        equation = model.constraints.add(name="total_shifted_ops_definition").linear
        equation.vars.extend([*self.indices, total])
        equation.coeffs.extend([1] * len(shifts) + [-1])
        equation.domain.extend([0, 0])
        if hint is not None:
            model.solution_hint.vars.append(total)
            model.solution_hint.values.append(hint)

    def joint_arithmetic(self, model):
        """Add the integer consequence 8 * capacity_valu + capacity_alu >= 0."""
        coefficients = Counter()
        rhs = 0
        for name, multiplier in (("capacity_valu", 8), ("capacity_alu", 1)):
            row = model.constraints[self.rows[name]].linear
            for i, coeff in zip(row.vars, row.coeffs, strict=True):
                domain = model.variables[i].domain
                if domain[0] == domain[-1]:
                    rhs -= multiplier * coeff * domain[0]
                else:
                    coefficients[i] += multiplier * coeff
        terms = sorted((i, c) for i, c in coefficients.items() if c)
        divisor = math.gcd(*(c for _, c in terms)) or 1
        rhs = -(-rhs // divisor)
        terms = [(i, c // divisor) for i, c in terms]
        activity = sum(
            abs(c) * max(abs(model.variables[i].domain[0]), abs(model.variables[i].domain[-1])) for i, c in terms
        )
        if abs(rhs) >= MAX_INT or activity >= MAX_INT:
            raise ValueError("combined row exceeds the native integer range")
        cut = model.constraints.add(name="capacity_joint_arithmetic").linear
        cut.vars.extend(i for i, _ in terms)
        cut.coeffs.extend(c for _, c in terms)
        cut.domain.extend([rhs, MAX_INT])
        return len(terms)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--horizon", type=int, nargs="+", required=True)
    parser.add_argument(
        "--form", choices=("original", "shift-count", "consumer-minimum", "joint-arithmetic"), default="original"
    )
    parser.add_argument("--out", type=Path, help="write the selected formulation")
    parser.add_argument("--dtime", type=float, help="solve the selected formulation with one worker")
    parser.add_argument("--presolve-only", action="store_true", help="stop the timed run before search")
    args = parser.parse_args()
    if args.presolve_only and args.dtime is None:
        parser.error("--presolve-only requires --dtime")
    if args.dtime is not None and (not math.isfinite(args.dtime) or args.dtime <= 0):
        parser.error("--dtime must be finite and positive")
    data = args.model.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(gzip.decompress(data) if args.model.suffix == ".gz" else data)
    capacity = ShiftCapacity.from_model(model)
    report: dict[str, object] = dict(
        shifts=len(capacity.indices),
        hint=capacity.hinted_count(model),
        intervals={h: capacity.bounds(model, h) for h in args.horizon},
        form=args.form,
    )
    if args.form == "shift-count":
        capacity.factor(model)
    elif args.form == "consumer-minimum":
        report.update(share_consumer_minima(model))
    elif args.form == "joint-arithmetic":
        report.update(joint_terms=capacity.joint_arithmetic(model))
    report.update(variables=len(model.variables), constraints=len(model.constraints))
    if args.out:
        result = model.SerializeToString()
        with args.out.open("xb") as f:
            f.write(gzip.compress(result, mtime=0) if args.out.suffix == ".gz" else result)
    if args.dtime is not None:
        from scripts.research.cpsat_proto_ops import solve
        from scripts.research.solver_budget import budget_stop

        wall_backstop = 900.0
        status, objective, bound, response, _ = solve(
            model,
            workers=1,
            dtime=args.dtime,
            wall=wall_backstop,
            params=dict(
                interleave_search=True,
                linearization_level=2,
                randomize_search=True,
                cp_model_probing_level=2,
                stop_after_presolve=args.presolve_only,
            ),
        )
        report.update(
            status=status,
            presolve_only=args.presolve_only,
            objective=objective,
            bound=bound,
            deterministic_time=response.deterministic_time,
            branches=response.num_branches,
            conflicts=response.num_conflicts,
            stop=budget_stop(status, response.deterministic_time, args.dtime, response.wall_time, wall_backstop),
        )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
