"""Reconstruct the sufficient source-row subset and check H<=53 feasibility."""

import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_proto_ops import to_solver_model

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent / "cpsat-lab-three-round"


def main():
    raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    receipt = json.loads((HERE / "core-receipt.json").read_text())
    core = receipt["assumption_core"]["constraints"]
    keep = {item["index"]: item["name"] for item in core}
    if any(proto.constraints[i].name != name for i, name in keep.items()):
        raise ValueError("source rows differ from recorded core")
    for i, row in enumerate(proto.constraints):
        kind = row.WhichOneof("constraint")
        if kind == "interval" or row.name == "cumul_flow" or i in keep:
            continue
        if kind:
            row.ClearField(kind)
    proto.ClearField("solution_hint")
    proto.ClearField("objective")  # feasibility of this relaxation is sufficient
    makespan = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
    cap = proto.constraints.add().linear
    cap.vars.append(makespan)
    cap.coeffs.append(1)
    cap.domain.extend([-(1 << 63), 53])
    model = to_solver_model(proto)
    if error := model.validate():
        raise ValueError(error)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1
    status = solver.status_name(solver.solve(model))
    print(
        json.dumps(
            {
                "status": status,
                "source_rows": len(keep),
                "dtime": solver.response_proto.deterministic_time,
                "branches": solver.response_proto.num_branches,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
