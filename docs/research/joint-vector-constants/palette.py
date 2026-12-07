"""Ask whether the compiler's nine constant vectors fit a given issue budget."""

from collections import defaultdict
from itertools import product

from ortools.sat.python import cp_model

MASK = 2**32 - 1
TARGETS = {v & MASK for v in (1, 2, 3, 9, 16, 19, 33, -7, -3)}


def results(words):
    for a, b in product(sorted(words), repeat=2):
        for value in (a + b, a - b, a * b, a ^ b, a & b, a | b):
            yield value & MASK, (a, b)
        if b < 32:
            yield (a << b) & MASK, (a, b)
        for c in sorted(words):
            yield (a * b + c) & MASK, (a, b, c)


def reachable(depth):
    words = {1}  # Cycle one is the equality seed.
    for _ in range(1, depth):
        words = words | {value for value, _ in results(words)}
    return words


def decide(horizon, limit):
    words = TARGETS | {0, MASK, 4, 5, 6, 8}
    recipes = defaultdict(set)
    for value, args in results(words):
        if value in words and value not in args:
            recipes[value].add(tuple(sorted(set(args))))
    model = cp_model.CpModel()
    issue = {(v, t): model.new_bool_var("") for v, t in product(sorted(words), range(horizon))}
    for v in sorted(words):
        count = sum(issue[v, t] for t in range(horizon))
        model.add(count == 1 if v in TARGETS else count <= 1)
        model.add(issue[v, 0] == (v == 1))
    for t in range(1, horizon):
        for v in sorted(words - {1}):
            forms = []
            for parents in sorted(recipes[v]):
                form = model.new_bool_var("")
                forms.append(form)
                for p in parents:
                    model.add(sum(issue[p, earlier] for earlier in range(t)) >= form)
            model.add(sum(forms) == issue[v, t])
    for t in range(horizon):
        model.add(sum(issue[v, t] for v in words) <= 6)
    model.add(sum(issue.values()) <= limit)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 2
    status = solver.solve(model)
    return solver.status_name(status), solver.response_proto.deterministic_time


if __name__ == "__main__":
    for depth in (1, 2, 3):
        signed = sorted(v if v < 2**31 else v - 2**32 for v in reachable(depth))
        print(f"Reachable by cycle {depth}: {signed}")
    for horizon, instructions in ((6, 9), (5, 9), (5, 10), (4, 10), (4, 11), (3, 15)):
        status, work = decide(horizon, instructions)
        print(f"{horizon} cycles, {instructions} issues: {status}, {work:.9f} deterministic units")
