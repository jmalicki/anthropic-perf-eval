"""Check the exact count flag and the finite terminal-role enumeration without search."""

from collections import Counter
from itertools import product

from ortools.sat import cp_model_pb2

from joint_flow import replay
from terminal_ancestry_cut import equality_flag, five_choice_shift_patterns


def main():
    m = cp_model_pb2.CpModelProto()
    for _ in range(3):
        m.variables.add(domain=[0, 1])
    equality_flag(m, "sum_is_two", [(0, 1), (1, 1), (2, 1)], 2, [0, 0, 0])
    for bits in product(range(2), repeat=3):
        legal = [flag for flag in range(2) if not replay(m, [*bits, flag])["violations"]]
        assert legal == [int(sum(bits) == 2)]
    assert Counter(five_choice_shift_patterns()) == {(0, 0): 1, (0, 1): 2, (1, 0): 6, (1, 1): 12}


if __name__ == "__main__":
    main()
