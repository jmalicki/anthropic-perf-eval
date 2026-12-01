"""Shared helpers for experiments on exported whole-program CP-SAT models.

The scheduler (scheduler_rs/src/cpsat_scheduler/op_times.rs) names each op's primary time
variables by the op's index in the model's op list:

- ``c{idx}``: issue cycle (for a shifted op, the cycle CP-SAT reports as the op's cycle);
- ``shift_{idx}``: the op runs as 8 scalar-ALU lanes;
- ``alu_c{idx}_{lane}``: lane cycles of the scalar alternative;
- ``completion_c{idx}``: completion of a shiftable op.

Everything else (liveness, makespan, choice literals, tie-breaker auxiliaries) is derived from
these by the model's constraints. Fixing the primary variables of an op therefore pins it.

Import OR-Tools only through this module's functions, never at module import time of a test
(pip OR-Tools and the scheduler_rs extension cannot share a process).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_C = re.compile(r"^c(\d+)$")
_SHIFT = re.compile(r"^shift_(\d+)$")
_LANE = re.compile(r"^alu_c(\d+)_(\d+)$")
_COMPL = re.compile(r"^completion_c(\d+)$")


@dataclass
class OpVars:
    idx: int
    c: int | None = None
    shift: int | None = None
    lanes: list[int] = field(default_factory=list)
    completion: int | None = None

    def primary(self) -> list[int]:
        out = [v for v in (self.c, self.shift) if v is not None]
        return out + self.lanes


def load_model(path: str):
    from ortools.sat import cp_model_pb2

    m = cp_model_pb2.CpModelProto()
    with open(path, "rb") as f:
        m.ParseFromString(f.read())
    return m


def save_model(model, path: str) -> None:
    with open(path, "wb") as f:
        f.write(model.SerializeToString())


def index_ops(model) -> tuple[dict[int, OpVars], dict[str, int]]:
    """Map op index -> its primary variables, and name -> variable index."""
    ops: dict[int, OpVars] = {}
    names: dict[str, int] = {}
    lanes: dict[int, dict[int, int]] = {}
    for vi, v in enumerate(model.variables):
        if not v.name:
            continue
        names[v.name] = vi
        if m := _C.match(v.name):
            ops.setdefault(int(m[1]), OpVars(int(m[1]))).c = vi
        elif m := _SHIFT.match(v.name):
            ops.setdefault(int(m[1]), OpVars(int(m[1]))).shift = vi
        elif m := _LANE.match(v.name):
            lanes.setdefault(int(m[1]), {})[int(m[2])] = vi
        elif m := _COMPL.match(v.name):
            ops.setdefault(int(m[1]), OpVars(int(m[1]))).completion = vi
    for idx, ls in lanes.items():
        ops.setdefault(idx, OpVars(idx)).lanes = [ls[k] for k in sorted(ls)]
    return ops, names


def set_domain(model, var: int, lo: int, hi: int) -> None:
    d = model.variables[var].domain
    del d[:]
    d.extend([lo, hi])


def domain_contains(model, var: int, value: int) -> bool:
    d = model.variables[var].domain
    return any(d[i] <= value <= d[i + 1] for i in range(0, len(d), 2))


def objective_var_makespan(model, names: dict[str, int]) -> int | None:
    return names.get("makespan")


def make_makespan_only(model, names: dict[str, int]) -> None:
    """Replace the objective by `makespan` alone (in place).

    Note: this is NOT the `--cpsat-objective makespan` model: the tie-breaker's auxiliary
    variables and their rows stay (docs/CPSAT_CONFIG_ABLATION.md section 4.3: one of them
    restricts selects at their latest cycle). Prefer a model exported with that flag.
    """
    ms = names["makespan"]
    model.objective.Clear()
    model.objective.vars.append(ms)
    model.objective.coeffs.append(1)


def drop_named_constraints(model, prefixes: tuple[str, ...]) -> int:
    """Remove constraints whose name starts with one of `prefixes`; return how many."""
    keep = [c for c in model.constraints if not c.name.startswith(prefixes)]
    n = len(model.constraints) - len(keep)
    if n:
        del model.constraints[:]
        model.constraints.extend(keep)
    return n


def to_solver_model(model):
    """pip OR-Tools 9.15 wraps the C++ proto (no binary parse); go through text format."""
    from google.protobuf import text_format
    from ortools.sat.python import cp_model

    cm = cp_model.CpModel()
    cm.proto.parse_text_format(text_format.MessageToString(model))
    return cm


def solve(model, *, dtime: float, workers: int = 1, wall: float = 600.0, params: dict | None = None,
          log: bool = False):
    """Solve a CpModelProto; return (status_name, objective, bound, response, solver)."""
    from ortools.sat.python import cp_model

    cm = to_solver_model(model)
    s = cp_model.CpSolver()
    s.parameters.max_deterministic_time = dtime
    s.parameters.max_time_in_seconds = wall
    s.parameters.num_workers = workers
    s.parameters.log_search_progress = log
    for k, v in (params or {}).items():
        if isinstance(v, list):
            getattr(s.parameters, k).extend(v)
        else:
            setattr(s.parameters, k, v)
    st = s.solve(cm)
    name = s.status_name(st)
    resp = s.response_proto
    obj = resp.objective_value if name in ("OPTIMAL", "FEASIBLE") else None
    return name, obj, resp.best_objective_bound, resp, s
