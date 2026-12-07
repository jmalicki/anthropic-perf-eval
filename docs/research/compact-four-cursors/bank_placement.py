"""Choose shared temporary memory banks from a compiler-generated issue calendar."""

from dataclasses import asdict, dataclass
from itertools import combinations, product
from math import ceil
import gzip
import json
from pathlib import Path

from ortools.sat.python import cp_model


@dataclass(frozen=True)
class Epoch:
    first_op: int
    last_op: int
    first_write: int
    reload: int


def epochs(schedule):
    """Recognize stores followed by one bank reload within each gather stage."""
    stages = {}
    for op in schedule["ssa_ops"]:
        region = op.get("region") or {}
        if region.get("kind") == "tree_access:gather" and op["cycle"] >= 0:
            stages.setdefault((region.get("round"), region.get("group")), []).append(op)
    by_owner = {}
    for (_, group), ops in stages.items():
        writers = [op for op in ops if op["engine"] == "store"]
        if not writers:
            continue
        final_write = max(op["id"] for op in writers)
        reads = sorted(
            (op for op in ops if op["engine"] == "load" and op["opcode"] != "const_choice"), key=lambda op: op["id"]
        )
        if not reads or reads[0]["id"] <= final_write or reads[0]["opcode"] != "vload":
            raise ValueError("expected a gather stage to reload the bank after its writes")
        read = reads[0]
        # The other VLOADs in a continuation gather the records addressed by the reload.
        key = read["dest"][1:-2]
        lanes = set(schedule["vector_group_lanes"].get(key, []))
        if any(
            op["opcode"] != "vload" or len(op["srcs"]) != 1 or op["srcs"][0].get("VReg", {}).get("id") not in lanes
            for op in reads[1:]
        ):
            raise ValueError("stage contains a load outside the detected bank and its record readout")
        if max(op["cycle"] for op in writers) >= read["cycle"]:
            raise ValueError("the bank read needs a strictly earlier committed write epoch")
        by_owner.setdefault(group, []).append(
            Epoch(min(op["id"] for op in writers), read["id"], min(op["cycle"] for op in writers), read["cycle"])
        )
    return by_owner


def conflicts(earlier, later):
    for left, right in product(earlier, later):
        first, second = sorted((left, right), key=lambda ep: ep.first_op)
        if first.last_op >= second.first_op or first.reload > second.first_write:
            return True
    return False


def solve(owners, budget=1.0):
    """Minimize backing allocations while respecting the supplied epoch calendar."""
    keys = sorted(owners)
    if not keys or any(not owners[key] for key in keys):
        raise ValueError("expected nonempty bank lifetimes")
    m = cp_model.CpModel()
    color = {k: m.NewIntVar(0, len(keys) - 1, f"bank_{k}") for k in keys}
    last = m.NewIntVar(0, len(keys) - 1, "last")
    edges = [(a, b) for a, b in combinations(keys, 2) if conflicts(owners[a], owners[b])]
    for a, b in edges:
        m.Add(color[a] != color[b])
    m.AddMaxEquality(last, list(color.values()))
    m.Add(color[keys[0]] == 0)
    m.Minimize(last)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.Solve(m)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise ValueError(f"no placement found: {solver.StatusName(status)}")
    groups = {}
    for key in keys:
        groups.setdefault(solver.Value(color[key]), []).append(key)
    assignment = sorted(groups.values())
    if any(conflicts(owners[a], owners[b]) for users in assignment for a, b in combinations(users, 2)):
        raise ValueError("returned allocation merges conflicting leases")
    return dict(
        banks=assignment,
        bound=1 + ceil(solver.BestObjectiveBound()),
        status=solver.StatusName(status),
        deterministic_time=solver.ResponseProto().deterministic_time,
        edges=edges,
        epochs={k: [asdict(e) for e in owners[k]] for k in keys},
    )


def from_schedule(path):
    path = Path(path)
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt") as data:
        return solve(epochs(json.load(data)))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", type=Path)
    print(json.dumps(from_schedule(parser.parse_args().schedule), indent=2))
