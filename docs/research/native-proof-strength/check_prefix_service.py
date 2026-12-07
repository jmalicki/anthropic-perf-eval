"""Check signed optional charges and the inactive makespan guard on a finite projection."""

from itertools import product

from ortools.sat import cp_model_pb2

from check_prefix_work import valid
from joint_flow import replay
from prefix_service import add_service_curve
from scripts.research.cpsat_schedule_crossover import verify_assignment


def main():
    model = cp_model_pb2.CpModelProto()
    for upper in (3, 2, 1, 1, 1):
        model.variables.add(domain=[0, upper])
    # A numeric value can be inside the interval hull while lying outside the integer domain.
    for invalid in (1.5, 1.0, True):
        for check in (replay, verify_assignment):
            try:
                check(model, [invalid, 0, 0, 0, 0])
            except ValueError as error:
                assert "assignment" in str(error)
            else:
                raise AssertionError(f"{check.__name__} accepted {invalid!r}")
    add_service_curve(model, prefix=0, credit=1, optional={2: 2, ~3: 1}, floor=2, guard=4)
    for prefix, credit, positive, negative, short in product(range(4), range(3), range(2), range(2), range(2)):
        values = [prefix, credit, positive, negative, short]
        assert valid(model, values) == (not short or prefix + credit >= 2 + 2 * positive + (1 - negative))


if __name__ == "__main__":
    main()
