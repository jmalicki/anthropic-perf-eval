"""Replay the graded contract on the unextended benchmark input frames."""

import random
import problem
from upstream.tests import frozen_problem

MUTABLE_TREE_WORDS = 511


def replay(tape):
    for e, cap in problem.SLOT_LIMITS.items():
        assert all(len(b.get(e, ())) <= cap for b in tape)
    results = []
    for model in (problem, frozen_problem):
        for seed in (1, 67, 123, 9241):
            r = random.Random(seed)
            tree = model.Tree(10, [r.randrange(1 << 30) for _ in range(2047)])
            inputs = model.Input([0] * 256, [r.randrange(1 << 30) for _ in range(256)], 16)
            memory = model.build_mem_image(tree, inputs)
            machine = model.Machine(memory.copy(), tape, model.DebugInfo({}))
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            expected = list(model.reference_kernel2(memory.copy()))[-1]
            value = memory[6]
            bad = sum(a != b for a, b in zip(expected[value : value + 256], machine.mem[value : value + 256]))
            header = memory[4]
            assert machine.mem[:header] == memory[:header]
            assert (
                machine.mem[header + MUTABLE_TREE_WORDS : memory[5]] == memory[header + MUTABLE_TREE_WORDS : memory[5]]
            )
            changed_tree = sum(
                a != b
                for a, b in zip(
                    memory[header : header + MUTABLE_TREE_WORDS], machine.mem[header : header + MUTABLE_TREE_WORDS]
                )
            )
            print("replay", model.__name__, seed, machine.cycle, bad, "changed Tree words", changed_tree, flush=True)
            assert not bad
            results.append((model.__name__, seed, machine.cycle))
    return results


def frozen_grader(tape):
    import sys
    import unittest
    from pathlib import Path
    from types import SimpleNamespace

    sys.path.insert(0, str(Path("upstream/tests").resolve()))
    import submission_tests
    from frozen_problem import DebugInfo

    submission_tests.kernel_builder = lambda *_: SimpleNamespace(instrs=tape, debug_info=lambda: DebugInfo({}))
    suite = unittest.defaultTestLoader.loadTestsFromModule(submission_tests)
    return unittest.TextTestRunner().run(suite).wasSuccessful()


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--grader", action="store_true")
    args = parser.parse_args()
    tape = json.loads(args.tape.read_text())
    if args.grader:
        raise SystemExit(not frozen_grader(tape))
    replay(tape)
