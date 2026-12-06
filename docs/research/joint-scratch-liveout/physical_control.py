"""Physically exercise one shared boundary handoff and two anchor detaches."""

import json
import random

from bound import solve
from upstream.tests import frozen_problem as machine


def fixture():
    # The two width-eight stores use overlapping scratch slices. Their
    # anchors lie at opposite ends. One native live-out lies in the overlap.
    return {
        "clock_windows": [[0, 0, 0, 0], [1, 2, 2, 2], [2, 3, 3, 3]],
        "raw_lags": [],
        "blocks": [
            {
                "block": i,
                "store": i + 1,
                "anchor_version": anchor,
                "blockers": [{"definition": 0, "version": 100, "word": 10}],
            }
            for i, anchor in enumerate((4, 15))
        ],
    }


def build(detach, repair):
    bases = [16 if 0 in detach else 4, 24 if 1 in detach else 8]
    parked = 32 if repair else 10
    tape = [{"alu": [("+", parked, 58, 0)]}, {}, {}, {}]
    for i, base in enumerate(bases):
        writer, reader = i + 1, i + 2
        lane_of_anchor = 0 if i == 0 else 7
        fixed_anchor = 4 if i == 0 else 15
        writes = []
        for lane in range(8):
            if lane == lane_of_anchor and i not in detach:
                continue
            source = fixed_anchor if lane == lane_of_anchor else 40 + 8 * i + lane
            writes.append(("+", base + lane, source, 0))
        tape[writer].setdefault("alu", []).extend(writes)
        tape[reader].setdefault("store", []).append(("vstore", i + 1, base))
    if repair:
        # Reads precede writes, so the handoff can share the last VSTORE tick.
        tape[3].setdefault("alu", []).append(("+", 10, parked, 0))
    for bundle in tape:
        for engine, rows in bundle.items():
            if len(rows) > machine.SLOT_LIMITS[engine]:
                raise ValueError("toy exceeds real machine issue slots")
    return tape


def simulate(tape, header, seed):
    rng = random.Random(seed)
    values = [[rng.getrandbits(32) for _ in range(8)] for _ in range(2)]
    blocker = 17
    values[0][6] = 23
    values[1][2] = 29
    memory = [rng.getrandbits(32) for _ in range(40)]
    run = machine.Machine(memory, tape, machine.DebugInfo({}), n_cores=1)
    run.enable_pause = run.enable_debug = False
    scratch = run.cores[0].scratch
    scratch[1:3] = [header, header + 8]
    scratch[4], scratch[15], scratch[58] = values[0][0], values[1][-1], blocker
    for i, vector in enumerate(values):
        scratch[40 + 8 * i : 48 + 8 * i] = vector
    run.run()
    expected = memory[:]
    expected[header : header + 16] = values[0] + values[1]
    return run.mem == expected, (scratch[4], scratch[10], scratch[15]) == (values[0][0], blocker, values[1][-1])


def main():
    for allow_handoff in (False, True):
        outcome = solve(fixture(), True, allow_handoff, 2)
        expected_cost = 1 if allow_handoff else 2
        if outcome["optimum"] != expected_cost:
            raise ValueError("wrong isolated placement optimum")
        repair = bool(outcome["repaired_liveouts"])
        tape = build(outcome["detached_blocks"], repair)
        for header in (7, 8):
            for seed in (123, 9241):
                if simulate(tape, header, seed) != (True, True):
                    raise ValueError("paid layout corrupts memory or live-out")
        outcome["physical_replays"] = 4
        print(json.dumps(outcome), flush=True)
    unpaid = build((), False)
    if simulate(unpaid, 7, 123) != (True, False):
        raise ValueError("unpaid control should preserve memory but damage the native live-out")
    print(json.dumps({"unpaid_memory_preserved": True, "unpaid_liveouts_preserved": False}))


if __name__ == "__main__":
    main()
