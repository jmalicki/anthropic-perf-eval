"""Compute and physically replay the optima with and without the greedy+15 deadlines."""

from functools import cache
import json

import problem
from upstream.tests import frozen_problem

LANES = 8
N = 2 * LANES
CHAIN = 16


def schedule(horizon, slack):
    """A deadline-feasible assignment for this exact fixed-instruction graph."""
    if horizon < 2 * N:
        return None

    def allowed(tick, hint):
        return slack is None or tick <= hint + slack

    @cache
    def order(b, c):
        tick = b + c
        if tick == 2 * N:
            return ()
        # Within each class the jobs have identical timing successors and
        # increasing deadlines, so earliest-deadline order loses no schedule.
        if c < N and tick < horizon - CHAIN and allowed(tick, N + c):
            suffix = order(b, c + 1)
            if suffix is not None:
                return (("C", c), *suffix)
        if b < N and allowed(tick, b):
            suffix = order(b + 1, c)
            if suffix is not None:
                return (("B", b), *suffix)
        return None

    choices = order(0, 0)
    if choices is None:
        return None
    tail_start = 1 + max(t for t, (kind, _) in enumerate(choices) if kind == "C")
    assert all(allowed(tail_start + i, 2 * N + i) for i in range(CHAIN))
    tape = [{} for _ in range(max(2 * N, tail_start + CHAIN))]
    for tick, (kind, i) in enumerate(choices):
        dst = (16 if kind == "C" else 32) + i
        tape[tick]["flow"] = [("add_imm", dst, 0, dst)]
    for i in range(CHAIN):
        src = 16 if i == 0 else 64 + (i - 1) * LANES
        tape[tail_start + i]["valu"] = [("+", 64 + i * LANES, src, 24)]
    return tape


def replay(tape, model):
    machine = model.Machine([0], tape, model.DebugInfo({}))
    machine.run()
    scratch = machine.cores[0].scratch
    assert scratch[16:48] == list(range(16, 48))
    for i in range(CHAIN):
        assert scratch[64 + i * LANES : 64 + (i + 1) * LANES] == [(16 + j) + (i + 1) * (24 + j) for j in range(LANES)]
    assert machine.cycle == len(tape)
    return machine.cycle


def main():
    for slack, expected in ((None, 32), (15, 48)):
        for horizon in range(1, 2 * N + CHAIN + 1):
            tape = schedule(horizon, slack)
            if tape is not None:
                break
        assert tape is not None and horizon == expected
        print(
            json.dumps(
                dict(slack=slack, optimum=horizon, local=replay(tape, problem), frozen=replay(tape, frozen_problem))
            )
        )


if __name__ == "__main__":
    main()
