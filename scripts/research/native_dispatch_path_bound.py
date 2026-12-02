"""Bound one executed path of the fixed two-lane dispatch fragment.

This finite model keeps the emitted operations and scratch hazards, permits
arbitrary reordering under unit latency and machine slot limits, and enforces
the four chained control transfers. It assumes no setup is already hoisted,
ignores all surrounding work and is not a bound on alternative instruction sets
or the end-to-end kernel.
"""

from ortools.sat.python import cp_model
from scripts.research.native_dispatch_pair import materialize_from_bits


def access(engine, slot):
    operation, *operands = slot
    if engine == "alu":
        return {operands[1], operands[2]}, {operands[0]}
    if engine == "load":
        return set(), {operands[0]}
    if engine == "valu":
        destination, *sources = operands
        reads = set()
        for position, address in enumerate(sources):
            reads.update(
                [address] if operation == "vbroadcast" else range(address, address + 8)
            )
        return reads, set(range(destination, destination + 8))
    if engine == "flow":
        return ({operands[0]} if operation == "jump_indirect" else set()), set()
    raise ValueError(engine)


def solve(time_limit_seconds=20):
    program = materialize_from_bits()
    selected = list(program[:11]) + [
        program[11],
        program[75],
        program[139],
        program[203],
    ]
    operations = []
    last_write = {}
    last_reads = {}
    dependencies = {}

    def add_dependency(source, target, latency):
        pair = (source, target)
        dependencies[pair] = max(dependencies.get(pair, 0), latency)

    stage_operations = []

    for tick, successor in enumerate(selected):
        batch = []
        for engine, slots in successor.items():
            for slot in slots:
                index = len(operations)
                reads, writes = access(engine, slot)
                operations.append((engine, slot, tick))
                batch.append((index, reads, writes))
                for address in reads:
                    if address in last_write:
                        add_dependency(last_write[address], index, 1)
                for address in writes:
                    if address in last_write:
                        add_dependency(last_write[address], index, 1)
                    for prior in last_reads.get(address, []):
                        add_dependency(prior, index, 0)
        for index, reads, writes in batch:
            for address in writes:
                last_write[address] = index
                last_reads[address] = []
        for index, reads, writes in batch:
            for address in reads:
                last_reads.setdefault(address, []).append(index)
    stage_operations = [
        [index for index, record in enumerate(operations) if record[2] == cycle]
        for cycle in range(15)
    ]
    flows = [
        next(
            index for index in stage_operations[cycle] if operations[index][0] == "flow"
        )
        for cycle in (10, 11, 12, 13, 14)
    ]
    model = cp_model.CpModel()
    start_times = [
        model.NewIntVar(0, 14, f"t{index}") for index in range(len(operations))
    ]
    for (address, successor), latency in dependencies.items():
        model.Add(start_times[successor] >= start_times[address] + latency)
    for index in range(4):
        for operation in stage_operations[11 + index]:
            model.Add(start_times[operation] >= start_times[flows[index]] + 1)
            model.Add(start_times[operation] <= start_times[flows[index + 1]])
    for index in range(4):
        model.Add(start_times[flows[index + 1]] >= start_times[flows[index]] + 1)
    for engine, capacity in [("alu", 12), ("valu", 6), ("load", 2), ("flow", 1)]:
        intervals = [
            model.NewFixedSizeIntervalVar(start_times[index], 1, f"int{index}")
            for index, record in enumerate(operations)
            if record[0] == engine
        ]
        model.AddCumulative(intervals, [1] * len(intervals), capacity)
    finish = model.NewIntVar(0, 14, "finish")
    model.AddMaxEquality(finish, start_times)
    model.Minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.num_search_workers = 8
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return {"status": solver.StatusName(status), "operation_count": len(operations)}
    control = []
    for index in range(4):
        for operation in stage_operations[11 + index]:
            if operation != flows[index + 1]:
                control.append((flows[index], operation))
        control.append((flows[index], flows[index + 1]))
    edges = dict(dependencies)
    for edge in control:
        edges[edge] = max(edges.get(edge, 0), 1)
    dist = [1] * len(operations)
    prev = [None] * len(operations)
    for index in range(len(operations)):
        for (address, successor), latency in edges.items():
            if successor == index and dist[address] + latency > dist[successor]:
                dist[successor] = dist[address] + latency
                prev[successor] = address
    index = max(range(len(operations)), key=lambda index: dist[index])
    chain = []
    while index is not None:
        chain.append(index)
        index = prev[index]
    return {
        "status": solver.StatusName(status),
        "lower_cycles": solver.BestObjectiveBound() + 1,
        "cycles": solver.ObjectiveValue() + 1,
        "operation_count": len(operations),
        "critical_path": [(index, operations[index]) for index in reversed(chain)],
    }


if __name__ == "__main__":
    import json

    print(json.dumps(solve(), indent=2))
