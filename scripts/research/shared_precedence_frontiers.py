"""Share readiness times among sources with identical unconditional outgoing precedences."""

from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.share_lane_readiness import _compact_rows

_HIGH = 2**63 - 1
_LOW = -(2**63)


def _edge(row):
    if row.enforcement_literal or not row.HasField("linear"):
        return None
    expr = row.linear
    if len(expr.vars) != 2 or min(expr.vars) < 0 or expr.vars[0] == expr.vars[1] or len(expr.domain) != 2:
        return None
    a, b = expr.vars
    if tuple(expr.coeffs) == (-1, 1):
        a, b = b, a
    elif tuple(expr.coeffs) != (1, -1):
        return None
    lo, hi = expr.domain
    if hi == _HIGH and lo != _LOW:
        return b, a, lo
    if lo == _LOW and hi != _HIGH and hi != _LOW:
        return a, b, -hi
    return None


def _edge_row(model, source, target, lag):
    row = model.constraints.add(name="frontier_precedence")
    row.linear.vars.extend((target, source))
    row.linear.coeffs.extend((1, -1))
    row.linear.domain.extend((lag, _HIGH))


def share_frontiers(model, minimum_saving=128, exact=False):
    """Factor complete bipartite edge sets, preserving every original schedule."""
    if minimum_saving <= 0:
        raise ValueError("minimum saving must be positive")
    if model.HasField("symmetry"):
        raise ValueError("cannot extend a model with explicit symmetry")
    outgoing = defaultdict(dict)
    for i, row in enumerate(model.constraints):
        if (edge := _edge(row)) is not None:
            src, dst, lag = edge
            outgoing[src][dst, lag] = i
    classes = defaultdict(list)
    for src, edges in outgoing.items():
        if len(edges) >= 2:
            classes[tuple(sorted(edges))].append(src)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    removed = set()
    added = 0
    count = 0
    for edges, sources in classes.items():
        n, m = len(sources), len(edges)
        if n < 2 or n * m - n - m < minimum_saving:
            continue
        lower = max(model.variables[src].domain[0] for src in sources)
        upper = max(model.variables[src].domain[-1] for src in sources)
        front = len(model.variables)
        model.variables.add(name=f"precedence_frontier_{front}", domain=(lower, upper))
        hinted = [
            hint.get(
                src,
                model.variables[src].domain[0]
                if model.variables[src].domain[0] == model.variables[src].domain[-1]
                else None,
            )
            for src in sources
        ]
        if all(x is not None for x in hinted):
            model.solution_hint.vars.append(front)
            model.solution_hint.values.append(max(x for x in hinted if x is not None))
        if exact:
            row = model.constraints.add(name="frontier_max")
            row.lin_max.target.vars.append(front)
            row.lin_max.target.coeffs.append(1)
            for src in sources:
                term = row.lin_max.exprs.add()
                term.vars.append(src)
                term.coeffs.append(1)
        else:
            for src in sources:
                _edge_row(model, src, front, 0)
        for dst, lag in edges:
            _edge_row(model, front, dst, lag)
        removed.update(outgoing[src][edge] for edge in edges for src in sources)
        added += m + (1 if exact else n)
        count += 1
    if removed:
        _compact_rows(model, removed)
    return {"frontiers": count, "removed": len(removed), "added": added, "net_saved": len(removed) - added}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--minimum-saving", type=int, default=128)
    parser.add_argument("--exact", action="store_true")
    args = parser.parse_args()
    data = args.model.read_bytes()
    if args.model.suffix == ".gz":
        data = gzip.decompress(data)
    model = cp_model_pb2.CpModelProto.FromString(data)
    stats = share_frontiers(model, args.minimum_saving, args.exact)
    # Adding even one individually valid clock can exceed CP-SAT's global
    # int64 domain-sum limit. Validate before reserving the requested output.
    from scripts.research.cpsat_proto_ops import to_solver_model

    if error := to_solver_model(model).validate():
        parser.error(f"rewritten model is invalid: {error}")
    out = model.SerializeToString()
    with args.out.open("xb") as f:
        f.write(gzip.compress(out, mtime=0) if args.out.suffix == ".gz" else out)
    print(
        json.dumps(
            stats | {"input_sha256": hashlib.sha256(data).hexdigest(), "output_sha256": hashlib.sha256(out).hexdigest()}
        )
    )


if __name__ == "__main__":
    main()
