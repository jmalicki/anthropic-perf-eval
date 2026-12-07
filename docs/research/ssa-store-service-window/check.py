"""Exact independent two-arm probe of a conditional release and drain STORE window."""

from itertools import product

from ortools.sat.python import cp_model

from measure import service


def check(routes):
    count = 2 + 2 * sum(routes)
    horizon = 4 + count // 2
    model = cp_model.CpModel()
    end = model.new_int_var(1, 20, "end")
    body = []
    clocks = {}
    stores = []

    def op(group, engine, opcode, tick, *, parent=None, memory=False):
        uid = len(body)
        clock = model.new_int_var(0, 19, "")
        model.add(end >= clock + 1)
        row = dict(
            id=uid,
            engine=engine,
            opcode=opcode,
            region={"group": group},
            source_info={"round": None},
            cycle=tick,
            dep_ids=[],
        )
        if parent is not None:
            model.add(clock >= clocks[parent] + 1)
            if memory:
                row["mem_deps"] = [dict(kind="raw", source=parent, latency=1)]
            else:
                row["dep_ids"] = [parent]
        if engine == "store":
            stores.append(model.new_fixed_size_interval_var(clock, 1, ""))
        body.append(row)
        clocks[uid] = clock
        return uid

    seen = 0
    for group, route in enumerate(routes):
        start = op(group, "load", "const", 0)
        addr = op(group, "alu", "+", 1, parent=start)
        for _ in range(1 + 2 * route):
            tick = 2 + seen // 2
            seen += 1
            write = op(group, "store", "store", tick, parent=addr)
            read = op(group, "load", "load", tick + 1, parent=write, memory=True)
            op(group, "alu", "+", tick + 2, parent=read)
    source = {"ssa_ops": body, "ops": body, "total_cycles": horizon}
    model.add_cumulative(stores, [1] * count, 2)
    model.minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 0.125
    assert solver.solve(model) == cp_model.OPTIMAL and solver.value(end) == horizon
    measured = service(source, {"raw"}, local=True)
    assert measured["floor"] == horizon and measured["count"] == count
    assert service(source, set(), local=True)["floor"] == horizon - 2
    return routes, horizon, solver.response_proto.deterministic_time


if __name__ == "__main__":
    for routes in product((0, 1), repeat=2):
        print(*check(routes))
