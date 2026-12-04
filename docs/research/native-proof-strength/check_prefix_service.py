"""Check signed optional charges and the inactive makespan guard on a finite projection."""

from itertools import product

from ortools.sat import cp_model_pb2

from check_prefix_work import valid
from prefix_service import add_service_curve


def main():
    model = cp_model_pb2.CpModelProto()
    for upper in (3, 2, 1, 1, 1):
        model.variables.add(domain=[0, upper])
    add_service_curve(model, prefix=0, credit=1, optional={2: 2, ~3: 1}, floor=2, guard=4)
    for prefix, credit, positive, negative, short in product(range(4), range(3), range(2), range(2), range(2)):
        values = [prefix, credit, positive, negative, short]
        assert valid(model, values) == (not short or prefix + credit >= 2 + 2 * positive + (1 - negative))


if __name__ == "__main__":
    main()
