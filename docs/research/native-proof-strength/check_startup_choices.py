"""Check the copy of source Boolean rows exhaustively, including signed enforcement."""

from itertools import product

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from check_prefix_work import valid
from optimizer import linear, new_var
from startup_choices import encoding_rows


def main():
    source = cp_model_pb2.CpModelProto()
    for i in range(5):
        new_var(source, str(i), 0, 1)
    linear(source, "choose", [(0, 1), (1, 1), (2, 1)], 1, 1)
    linear(source, "positive_enforcement", [(0, 1), (3, -2)], -1, 0, 4)
    source.constraints.add(enforcement_literal=[~3]).bool_or.literals.extend([~0, 4])
    # A noncontiguous linear domain must survive exactly.
    row = source.constraints.add(enforcement_literal=[~4]).linear
    row.vars.extend([1, 2, 3])
    row.coeffs.extend([1, 1, 1])
    row.domain.extend([0, 0, 2, 3])
    projection = cp_model.CpModel()
    guards = {3: projection.new_bool_var("known")}
    counts = encoding_rows(source, projection, guards)
    assert counts == {"linear": 3, "bool_or": 1}
    copied = text_format.Parse(str(projection.proto), cp_model_pb2.CpModelProto())
    for values in product(range(2), repeat=5):
        mapped = [0] * len(copied.variables)
        for i, event in guards.items():
            mapped[event.index] = values[i]
        assert valid(source, values) == valid(copied, mapped)


if __name__ == "__main__":
    main()
