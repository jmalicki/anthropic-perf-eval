"""Check scratch and slot legality of the fixed-image prefix fusion.

The solver fixes all dispatch and moved-original operation times, models
pre-bundle reads, latency and capacities, and requires moved work to occur
before the first indirect transfer. The constructor separately checks memory
aliasing. This checks one case path with uniform case instruction shapes.
"""

import json
from pathlib import Path
from ortools.sat.python import cp_model
from scripts.research.native_dispatch_splice import splice


def footprint(engine, slot):
    opcode, *address = slot
    if engine == "alu":
        return set(address[1:]), {address[0]}
    if engine == "valu":
        return set().union(
            *(
                set([value]) if opcode == "vbroadcast" else set(range(value, value + 8))
                for value in address[1:]
            )
        ), set(range(address[0], address[0] + 8))
    if engine == "load":
        return (set() if opcode == "const" else {address[1]}), set(
            range(address[0], address[0] + (8 if opcode == "vload" else 1))
        )
    if engine == "flow":
        if opcode == "jump_indirect":
            return {address[0]}, set()
        if opcode == "jump":
            return set(), set()
        if opcode == "vselect":
            return set().union(
                *(set(range(value, value + 8)) for value in address[1:])
            ), set(range(address[0], address[0] + 8))
        raise ValueError(slot)
    if engine == "store":
        return {address[0]} | set(range(address[1], address[1] + 8)), set()
    raise ValueError(engine)


def verify(
    fixture, search_four=False, replicated_relaxation=False, free_fragment=False
):
    if free_fragment and not replicated_relaxation:
        raise ValueError("free-fragment search requires replicated relaxation")
    if replicated_relaxation and not search_four:
        raise ValueError("replicated relaxation requires four-bundle search")
    image, metadata = splice(fixture)
    baseline = json.loads((Path(fixture) / "graded.kernel.json").read_text())["instrs"]
    batches = (
        [
            {engine: list(slots) for engine, slots in bundle.items()}
            for bundle in image[831:837]
        ]
        + [image[index] for index in [837, 901, 965, 1029]]
        + [baseline[831], baseline[832], baseline[833]]
        + ([baseline[834]] if search_four else [])
    )
    # Recover dispatch-only work and retain the constructor's fixed placement.
    placement = {}
    for source_offset, target_tick, engine, slot in metadata["fusion_placements"]:
        batches[target_tick][engine].remove(slot)
        placement[(source_offset, engine, tuple(slot))] = target_tick

    operations = []
    stages = []
    last_write = {}
    last_reads = {}
    dependencies = {}

    def edge(address, target, latency):
        dependencies[address, target] = max(
            latency, dependencies.get((address, target), 0)
        )

    for cycle, bundle in enumerate(batches):
        stage = []
        for engine, slots in bundle.items():
            for slot in slots:
                index = len(operations)
                reads, writes = footprint(engine, slot)
                operations.append((engine, slot, cycle, reads, writes))
                stage.append(index)
                for address in reads:
                    if address in last_write:
                        edge(last_write[address], index, 1)
                for address in writes:
                    if address in last_write:
                        edge(last_write[address], index, 1)
                    for prior in last_reads.get(address, []):
                        edge(prior, index, 0)
        stages.append(stage)
        for index in stage:
            for address in operations[index][4]:
                last_write[address] = index
                last_reads[address] = []
        for index in stage:
            for address in operations[index][3]:
                last_reads.setdefault(address, []).append(index)
    original_stages = stages[-4:] if search_four else stages[-3:]
    # Preserve each original bundle's read-before-write semantics.
    for stage in original_stages:
        for index in stage:
            for other in stage:
                if index != other and operations[index][3] & operations[other][4]:
                    edge(index, other, 0)
    # Conservatively order each original store before all later memory work.
    for source_offset, stage in enumerate(
        original_stages if not replicated_relaxation else []
    ):
        for later_stage in original_stages[source_offset + 1 :]:
            for index in stage:
                for other in later_stage:
                    if operations[index][0] == "store" and operations[other][0] in (
                        "load",
                        "store",
                    ):
                        edge(index, other, 1)
    flows = [
        next(index for index in stages[cycle] if operations[index][0] == "flow")
        for cycle in (5, 6, 7, 8, 9)
    ]
    model = cp_model.CpModel()
    start_times = [
        model.NewIntVar(0, 9 if free_fragment else 10, f"t{index}")
        for index in range(len(operations))
    ]
    for (address, target), latency in dependencies.items():
        model.Add(start_times[target] >= start_times[address] + latency)
    for other in range(4):
        for opcode in stages[6 + other]:
            model.Add(start_times[opcode] >= start_times[flows[other]] + 1)
            model.Add(start_times[opcode] <= start_times[flows[other + 1]])
    for stage in original_stages:
        for index in stage:
            boundary = flows[-1] if replicated_relaxation else flows[0]
            model.Add(start_times[index] <= start_times[boundary])
    for engine, capacity in [
        ("alu", 12),
        ("valu", 6),
        ("load", 2),
        ("flow", 1),
        ("store", 2),
    ]:
        intervals = [
            model.NewFixedSizeIntervalVar(start_times[index], 1, f"i{index}")
            for index, o in enumerate(operations)
            if o[0] == engine
        ]
        model.AddCumulative(intervals, [1] * len(intervals), capacity)
    for index, opcode in enumerate(operations):
        if opcode[2] < 10 and not free_fragment:
            model.Add(start_times[index] == opcode[2])
        elif not search_four:
            model.Add(
                start_times[index]
                == placement[(opcode[2] - 10, opcode[0], tuple(opcode[1]))]
            )
    finish = model.NewIntVar(0, 10, "end")
    model.AddMaxEquality(finish, start_times)
    model.Minimize(finish)
    slot = cp_model.CpSolver()
    slot.parameters.max_time_in_seconds = 30
    slot.parameters.num_search_workers = 8
    status = slot.Solve(model)
    return {
        "status": slot.StatusName(status),
        "cycles": slot.ObjectiveValue() + 1
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        else None,
    }


if __name__ == "__main__":
    import sys

    print(json.dumps(verify(sys.argv[1]), sort_keys=True))
