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
    """Neutralise constraints whose name starts with one of `prefixes` (each becomes an empty, always
    true bool_and, keeping its index: intervals are referenced by constraint index, so deleting a
    constraint before an interval would re-point every later reference); return how many."""
    n = 0
    for c in model.constraints:
        if c.name.startswith(prefixes):
            name = c.name
            c.Clear()
            c.name = f"dropped_{name}"
            c.bool_and.SetInParent()
            n += 1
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
    s.parameters.interleave_search = True  # reproducible with several workers (overridable)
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


def structural_chains(ssa_ops: list[dict]) -> dict[int, int]:
    """Position in ssa_ops -> chain rank, as the wavefront greedy finds chains (wavefront.rs).

    Sinks are ops nothing depends on; an op reaching more sinks than the median op is shared
    (constants, cached tree vectors); chains are the connected components of the other
    (private) ops along dependency edges, ranked by their first op. Shared ops are absent from
    the result.
    """
    pos = {op["id"]: i for i, op in enumerate(ssa_ops)}
    n = len(ssa_ops)
    consumers: list[list[int]] = [[] for _ in range(n)]
    for i, op in enumerate(ssa_ops):
        for d in op.get("dep_ids") or []:
            if d in pos:
                consumers[pos[d]].append(i)
    # topological order: ssa_ops are in emission order, deps precede consumers; verify
    order = list(range(n))
    if any(pos.get(d, -1) > i for i, op in enumerate(ssa_ops) for d in (op.get("dep_ids") or [])):
        indeg = [0] * n
        for i in range(n):
            for c in consumers[i]:
                indeg[c] += 1
        order, stack = [], [i for i in range(n) if indeg[i] == 0]
        while stack:
            i = stack.pop()
            order.append(i)
            for c in consumers[i]:
                indeg[c] -= 1
                if indeg[c] == 0:
                    stack.append(c)
    sinks = [i for i in range(n) if not consumers[i]]
    bit = {s: 1 << k for k, s in enumerate(sinks)}
    reach = [0] * n
    for i in reversed(order):
        r = bit.get(i, 0)
        for c in consumers[i]:
            r |= reach[c]
        reach[i] = r
    counts = [bin(r).count("1") for r in reach]
    nz = sorted(c for c in counts if c > 0)
    shared_above = nz[(len(nz) - 1) // 2] if nz else 0
    private = [0 < c <= shared_above for c in counts]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i in range(n):
        if private[i]:
            for c in consumers[i]:
                if private[c]:
                    a, b = find(i), find(c)
                    if a != b:
                        parent[max(a, b)] = min(a, b)
    roots: dict[int, int] = {}
    for i in range(n):
        if private[i]:
            roots.setdefault(find(i), i)
    rank = {r: k for k, r in enumerate(sorted(roots, key=lambda r: roots[r]))}
    return {i: rank[find(i)] for i in range(n) if private[i]}


def tagged_groups(ssa_ops: list[dict]) -> dict[int, int]:
    """Position in ssa_ops -> group, from the emitter's group tags on tree-access ops.

    An untagged op belongs to group g when g is the only group among the tagged ops it reaches
    (descendants); an op with no tagged descendant (the last round's hash, the stores) takes the
    only group among its tagged ancestors. Ops reaching or reached from several groups (shared
    constants, tables) are absent.
    """
    pos = {op["id"]: i for i, op in enumerate(ssa_ops)}
    n = len(ssa_ops)
    preds: list[list[int]] = [[pos[d] for d in (op.get("dep_ids") or []) if d in pos] for op in ssa_ops]
    cons: list[list[int]] = [[] for _ in range(n)]
    for i, ps in enumerate(preds):
        for p in ps:
            cons[p].append(i)
    indeg = [len(p) for p in preds]
    order, stack = [], [i for i in range(n) if indeg[i] == 0]
    while stack:
        i = stack.pop()
        order.append(i)
        for c in cons[i]:
            indeg[c] -= 1
            if indeg[c] == 0:
                stack.append(c)
    tag = [((op.get("source_info") or {}).get("group")) for op in ssa_ops]
    own = [(1 << t) if t is not None else 0 for t in tag]
    down = [0] * n
    for i in reversed(order):
        r = own[i]
        for c in cons[i]:
            r |= down[c]
        down[i] = r
    up = [0] * n
    for i in order:
        r = own[i]
        for p in preds[i]:
            r |= up[p]
        up[i] = r
    out = {}
    for i in range(n):
        m = down[i] or up[i]
        if m and m & (m - 1) == 0:
            out[i] = m.bit_length() - 1
    return out


def select_fma_literals(model) -> dict[int, int]:
    """Op index -> literal (signed var index, CP-SAT convention) meaning "this SelectChoice runs as
    multiply_add", read from the enforcement literal of `makespan_ge_select_fma_{idx}`."""
    out = {}
    for c in model.constraints:
        if c.name.startswith("makespan_ge_select_fma_") and len(c.enforcement_literal) == 1:
            out[int(c.name.rsplit("_", 1)[1])] = c.enforcement_literal[0]
    # selects whose literal is a named Boolean `select_choice_{idx}` (e.g. one-op selects with a
    # precomputed delta, which have no makespan_ge_select_fma row)
    for vi, v in enumerate(model.variables):
        if v.name.startswith("select_choice_") and v.name[len("select_choice_"):].isdigit():
            idx = int(v.name[len("select_choice_"):])
            out.setdefault(idx, vi)
    return out


def lit_value(lit: int, values) -> int:
    """Value of a CP-SAT literal (negative = negation of var -lit-1) in a full assignment."""
    return values[lit] if lit >= 0 else 1 - values[-lit - 1]
