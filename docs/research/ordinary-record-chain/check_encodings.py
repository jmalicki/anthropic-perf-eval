"""Exhaustive controls for the exact threshold model and Hall pruning."""

from itertools import product
from types import SimpleNamespace

from ortools.sat.python import cp_model

from hall_encoding import hall_domains
from order_encoding import build
from verify_hall_encoding import replay


def main():
    horizon = 3
    resources = ("work", "work", "work", "inspect")
    capacities = {"work": 1, "inspect": 1}
    edges = {(1, 3): 1, (3, 2): 0}
    ops = [SimpleNamespace(index=i, engine=e) for i, e in enumerate(resources)]
    graph = SimpleNamespace(n=len(ops), ops=ops, edges=edges)
    windows = {i: (1, 1) if i == 0 else (0, 0) for i in range(len(ops))}
    expected = {
        slots
        for slots in product(range(horizon), repeat=len(resources))
        if slots[0] == 1
        and len(set(slots[:3])) == 3
        and all(slots[b] >= slots[a] + lag for (a, b), lag in edges.items())
    }
    assert expected
    model, prefixes, tails = build(graph, windows, horizon, capacities)

    class Schedules(cp_model.CpSolverSolutionCallback):
        solutions = set()

        def on_solution_callback(self):
            self.solutions.add(
                tuple(
                    next((windows[i][0] + j for j, prefix in enumerate(row) if self.boolean_value(prefix)), tails[i])
                    for i, row in enumerate(prefixes)
                )
            )

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.enumerate_all_solutions = True
    control = Schedules()
    assert solver.solve(model, control) == cp_model.OPTIMAL
    assert control.solutions == expected
    domains, proof = hall_domains(graph, windows, horizon, capacities)
    assert domains is not None and not domains[1] & (1 << 1)
    assert all(all(domains[i] & (1 << tick) for i, tick in enumerate(slots)) for slots in expected)
    assert replay(graph, windows, horizon, capacities, proof)["refuted"] is False

    impossible = windows | {1: (1, 1)}
    domains, proof = hall_domains(graph, impossible, horizon, capacities)
    assert domains is None
    certified = replay(graph, impossible, horizon, capacities, proof)
    assert certified == {"refuted": True, "engine": "work", "interval": [1, 1], "jobs": 2, "slots": 1}
    print(f"exhaustive projection matched {len(expected)} calendars. Hall overload independently checked")


if __name__ == "__main__":
    main()
