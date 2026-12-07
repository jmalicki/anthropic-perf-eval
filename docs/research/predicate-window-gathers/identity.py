"""Check demand, alias and predicate obligations for early speculative windows."""

import z3
from problem import VLEN


def check():
    word = z3.BitVecSort(32)
    memory = z3.Array("memory", word, word)
    high, bit, delta, lane, addr, written = z3.BitVecs("high bit delta lane addr written", 32)
    # Positive delta is the distance between the two source windows.
    geometry = [z3.UGE(delta, 1), z3.ULT(delta, VLEN), z3.ULT(lane, VLEN), z3.UGE(lane, delta)]
    boolean = z3.Or(bit == 0, bit == 1)
    demanded = high + lane - bit * delta
    select = z3.If(bit != 0, z3.Select(memory, high + lane - delta), z3.Select(memory, high + lane))
    source = z3.Select(z3.Store(memory, addr, written), demanded)
    disjoint = z3.And(addr != high + lane, addr != high + lane - delta)

    def verify(conditions, expected):
        solver = z3.Solver()
        solver.add(*conditions)
        if solver.check() != expected:
            raise ValueError("unexpected Z3 result for the speculative VLOAD obligation")

    verify([*geometry, boolean, disjoint, source != select], z3.unsat)
    verify([*geometry, bit == 2, disjoint, source != select], z3.sat)
    verify([*geometry, boolean, addr == demanded, source != select], z3.sat)
    # Memories can agree on the entire vector while differing at a missing lane.
    unseen = high + lane - delta
    differs = z3.Store(memory, unseen, written)
    verify(
        [
            delta == 4,
            lane == 3,
            z3.Select(memory, unseen) != written,
            *(z3.Select(memory, high + i) == z3.Select(differs, high + i) for i in range(VLEN)),
        ],
        z3.sat,
    )


if __name__ == "__main__":
    check()
    print("Universal selected-lane identity and three counterexamples checked.")
