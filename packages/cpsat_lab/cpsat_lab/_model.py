"""Model snapshots and feasibility probes shared by CP-SAT Lab diagnostics."""

import sys
from pathlib import Path


def validate_budget(budget: float) -> None:
    if type(budget) not in (int, float) or not 0 < budget <= sys.float_info.max:
        raise ValueError("deterministic_budget must be finite and positive")


def snapshot(source) -> bytes:
    if isinstance(source, bytes):
        return source
    if isinstance(source, (str, Path)):
        return Path(source).read_bytes()
    from google.protobuf import text_format
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    if isinstance(source, cp_model.CpModel):
        source = text_format.Parse(str(source.proto), cp_model_pb2.CpModelProto())
    if isinstance(source, cp_model_pb2.CpModelProto):
        return source.SerializeToString(deterministic=True)
    raise TypeError("expected a CpModel, CpModelProto, binary protobuf bytes, or file path")


def feasibility_proto(data: bytes, fix, upper):
    """Build a private feasibility model with the specified named equalities and bounds."""
    from ortools.sat import cp_model_pb2

    proto = cp_model_pb2.CpModelProto.FromString(data)
    if proto.HasField("floating_point_objective") or proto.objective.domain:
        raise ValueError("export an explicit feasibility model preserving any objective domain first")
    proto.ClearField("objective")
    proto.ClearField("solution_hint")
    for mapping in (fix, upper):
        for name, value in mapping.items():
            if not isinstance(name, str) or not name or type(value) is not int or not -(2**63) <= value < 2**63:
                raise ValueError("probe assignments require a named variable and a signed 64-bit integer")
    names = {}
    requested = fix.keys() | upper.keys()
    if requested:
        for index, var in enumerate(proto.variables):
            if var.name in requested:
                if var.name in names:
                    raise ValueError(f"ambiguous probe variable name: {var.name!r}")
                names[var.name] = index
    bounds = [(name, value, value) for name, value in fix.items()]
    bounds.extend((name, -(2**63), value) for name, value in upper.items())
    for name, lower, limit in bounds:
        if name not in names:
            raise ValueError(f"unknown probe variable {name!r}")
        row = proto.constraints.add().linear
        row.vars.append(names[name])
        row.coeffs.append(1)
        row.domain.extend([lower, limit])

    return proto


def load_model(proto):
    from google.protobuf import text_format
    from ortools.sat.python import cp_model

    # OR-Tools 9.15 exposes a pybind-backed model and a separate wire-format protobuf.
    model = cp_model.CpModel()
    model.proto.parse_text_format(text_format.MessageToString(proto))
    error = model.validate()
    if error:
        raise ValueError(error)
    return model
