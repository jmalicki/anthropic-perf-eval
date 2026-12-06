"""Schedule a native R9/R10 paired window under original and paid bank routes."""

import argparse
import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256

from ortools.sat.python import cp_model

import problem as local
from upstream.tests import frozen_problem as frozen

N = 8
BANK, SAVED, R7_ADDRESS = 0, 8, 16
BIT, HIGH, MINUS, SCALE, BIAS, MASK = 24, 32, 40, 48, 56, 64
ADDR9, ADDR10, WINDOW9, WINDOW10 = 72, 80, 88, 104
PACKED, RESULT9, RESULT10, PAD, OBSERVED, LITERALS = 120, 128, 136, 144, 152, 160


def row(base, count=N):
    return tuple(range(base, base + count))


@dataclass(frozen=True)
class Action:
    engine: str
    slot: tuple
    reads: tuple = ()
    writes: tuple = ()
    memory_reads: tuple = ()
    memory_writes: tuple = ()


def actions(bank_route, probe_lanes=(0, 1, 2)):
    yield Action("load", ("vload", SAVED, BANK), (BANK,), row(SAVED), row(0))
    # An actual R7 overread position, measured on both ABIs. The scratch access
    # stays wide, but only these observed values constrain memory versions.
    assert all(0 <= lane < N for lane in probe_lanes)
    yield Action("load", ("vload", PAD, R7_ADDRESS), (R7_ADDRESS,), row(PAD), tuple(lane - 3 for lane in probe_lanes))
    for lane in probe_lanes:
        yield Action(
            "alu", ("^", OBSERVED + lane, PAD + lane, MASK + lane), (PAD + lane, MASK + lane), (OBSERVED + lane,)
        )
    if bank_route:
        for lane in range(1, N):
            yield Action("load", ("const", LITERALS + lane, lane), writes=(LITERALS + lane,))
            yield Action("alu", ("+", BANK + lane, BANK, LITERALS + lane), (BANK, LITERALS + lane), (BANK + lane,))
    else:
        yield Action("valu", ("multiply_add", ADDR9, BIT, MINUS, HIGH), row(BIT) + row(MINUS) + row(HIGH), row(ADDR9))

    address9 = HIGH if bank_route else ADDR9
    for stride, address, window, output in ((1, address9, WINDOW9, RESULT9), (2, ADDR10, WINDOW10, RESULT10)):
        if stride == 2:
            yield Action(
                "valu",
                ("multiply_add", ADDR10, address9, SCALE, BIAS),
                row(address9) + row(SCALE) + row(BIAS),
                row(ADDR10),
            )
        for lane in reversed(range(N)):
            yield Action("load", ("vload", window + lane, address + lane), (address + lane,), row(window + lane))
            if bank_route:
                # These scratch words expire as soon as a lower window
                # overwrites them. The solver may place capture in that bundle.
                origin = window + lane + N - 1 - stride
                yield Action("store", ("store", BANK + lane, origin), (BANK + lane, origin), memory_writes=(lane,))
        if bank_route:
            yield Action("load", ("vload", PACKED, BANK), (BANK,), row(PACKED), row(0))
            yield Action(
                "flow",
                ("vselect", output, BIT, PACKED, window + N - 1),
                row(BIT) + row(PACKED) + row(window + N - 1),
                row(output),
            )
    yield Action("store", ("vstore", BANK, SAVED), (BANK,) + row(SAVED), memory_writes=row(0))


def dependencies(ops, bank_route):
    """Derive bundle read-before-write constraints from ordered word effects."""
    edges = {}
    for fields in (("reads", "writes"), ("memory_reads", "memory_writes")):
        latest = {}
        read_since_write = defaultdict(set)
        for index, op in enumerate(ops):
            for word in getattr(op, fields[0]):
                if word in latest:
                    edges[latest[word], index] = 1
                read_since_write[word].add(index)
            for word in getattr(op, fields[1]):
                if word in latest:
                    edges[latest[word], index] = 1
                for reader in read_since_write.pop(word, ()):
                    if reader != index:
                        edges.setdefault((reader, index), 0)
                latest[word] = index
    # The native R10 bias is calculated through the R9 node's hash. The
    # fixture materializes its actual value at entry and models only a one
    # bundle handoff, a lower bound on readiness for both routes.
    handoff = RESULT9 if bank_route else WINDOW9
    release = next(i for i, op in enumerate(ops) if op.writes == row(handoff))
    next_address = next(i for i, op in enumerate(ops) if op.writes == row(ADDR10))
    edges[release, next_address] = 1
    return edges


def solve(variant, probe_lanes=(0, 1, 2), probe_after_first_word_zero_write=False):
    model = cp_model.CpModel()
    choice = model.new_bool_var("bank")
    if variant != "open":
        model.add(choice == (variant == "paid"))
    makespan = model.new_int_var(1, 80, "makespan")
    engines = defaultdict(list)
    graph = {}
    for route in (False, True):
        enabled = choice if route else ~choice
        ops = list(actions(route, probe_lanes))
        times = [model.new_int_var(0, 79, f"cycle_{route}_{i}") for i in range(len(ops))]
        for op, time in zip(ops, times, strict=True):
            engines[op.engine].append(model.new_optional_fixed_size_interval_var(time, 1, enabled, time.name))
            model.add(makespan >= time + 1).only_enforce_if(enabled)
            model.add(time == 0).only_enforce_if(~enabled)
        edges = dependencies(ops, route)
        if route and probe_after_first_word_zero_write:
            probe = next(i for i, op in enumerate(ops) if op.writes == row(PAD))
            writer = next(i for i, op in enumerate(ops) if op.memory_writes == (0,))
            model.add(times[probe] > times[writer]).only_enforce_if(enabled)
        for (src, dst), latency in edges.items():
            model.add(times[dst] >= times[src] + latency).only_enforce_if(enabled)
        graph[route] = ops, times, edges
    for engine, intervals in engines.items():
        model.add_cumulative(intervals, [1] * len(intervals), frozen.SLOT_LIMITS[engine])
    model.minimize(makespan)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1.0
    status = solver.solve(model)
    if variant == "paid" and probe_after_first_word_zero_write and 3 in probe_lanes:
        assert status == cp_model.INFEASIBLE
        return (
            None,
            None,
            {"status": solver.status_name(status), "deterministic_time": solver.response_proto.deterministic_time},
        )
    assert status == cp_model.OPTIMAL, (variant, solver.status_name(status), solver.response_proto.deterministic_time)
    route = solver.boolean_value(choice)
    ops, times, edges = graph[route]
    bundles = [defaultdict(list) for _ in range(solver.value(makespan))]
    for op, time in zip(ops, times, strict=True):
        bundles[solver.value(time)][op.engine].append(op.slot)
    for (src, dst), latency in edges.items():
        assert solver.value(times[src]) + latency <= solver.value(times[dst])
    return (
        route,
        bundles,
        {
            "optimal_cycles": len(bundles),
            "solver_bound": int(solver.best_objective_bound),
            "deterministic_time": solver.response_proto.deterministic_time,
            "selected": "paid" if route else "original",
            "issues": dict(sorted(Counter(op.engine for op in ops).items())),
            "schedule_sha256": sha256(json.dumps(bundles, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        },
    )


def replay(bank_route, tape, probe_lanes):
    count = 0
    digest = sha256()
    for machine_model in (frozen, local):
        for seed in (123, 9241, 46028, 88201):
            random.seed(seed)
            tree = machine_model.Tree.generate(10)
            case = machine_model.Input.generate(tree, 256, 16)
            image = machine_model.build_mem_image(tree, case)
            history = {}
            list(machine_model.reference_kernel2(image.copy(), history))
            for group in range(32):
                machine = machine_model.Machine(image.copy(), tape, machine_model.DebugInfo(scratch_map={}), n_cores=1)
                machine.enable_pause = False
                machine.enable_debug = False
                scratch = machine.cores[0].scratch
                scratch[BANK] = bank = image[6] + 248
                scratch[R7_ADDRESS] = bank - 3
                for lane in range(N):
                    item = group * N + lane
                    j = history[7, item, "idx"] - 127
                    b7, b8, b9 = [2 * history[r, item, "idx"] + 2 - history[r + 1, item, "idx"] for r in (7, 8, 9)]
                    hi9 = image[4] + 507 + 4 * j - 2 * b7
                    hi10 = image[4] + 1023 + 8 * j - 4 * b7 - b9
                    scratch[BIT + lane] = b8
                    scratch[HIGH + lane] = hi9
                    scratch[MINUS + lane] = 0xFFFFFFFF
                    scratch[SCALE + lane] = 2
                    scratch[BIAS + lane] = (hi10 - 2 * hi9) & 0xFFFFFFFF
                    scratch[MASK + lane] = 0
                machine.run()
                assert machine.mem == image
                for lane in probe_lanes:
                    assert scratch[OBSERVED + lane] == image[bank - 3 + lane]
                outputs = (RESULT9, RESULT10) if bank_route else (WINDOW9 + N - 1, WINDOW10 + N - 1)
                for rnd, dest in zip((9, 10), outputs, strict=True):
                    expected = [history[rnd, group * N + lane, "node_val"] for lane in range(N)]
                    assert scratch[dest : dest + N] == expected
                    digest.update(json.dumps(expected, separators=(",", ":")).encode())
                count += 1
    return {"arms": count, "payload_sha256": digest.hexdigest()}


def price():
    batches = 32
    pooled_limit = 860 * (12 + 6 * 8)
    free_other_work = 51_887
    native_flow = 849
    # Two extra bank reloads, sixteen scalar stores, two vector selectors
    # and one fewer address FMA per group. A bank-base Values address and
    # frame-setting accesses are already present in the source kernel.
    rows = []
    for groups in range(batches + 1):
        retired = 8 * groups + 8 * (groups == batches)
        setup = 7 * bool(groups)
        rows.append(
            {
                "groups": groups,
                "load": 1667 + 2 * groups + setup,
                "store": 95 + 16 * groups,
                "flow": native_flow + 2 * groups,
                "native_pooled": 52_655 - retired + setup,
                "optimistic_pooled": free_other_work - retired + setup,
            }
        )
    assert min(row["optimistic_pooled"] for row in rows) == 51_630 > pooled_limit
    return {
        "pooled_limit": pooled_limit,
        "original": rows[0],
        "forced_bank": rows[-1],
        "open_under_flow_cap": min((r for r in rows if r["flow"] <= 860), key=lambda r: r["optimistic_pooled"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tapes", action="store_true")
    args = parser.parse_args()
    receipt = {"full_kernel_conditional_resource_screen": price()}
    for name, observations, variant in (
        ("original", (0, 1, 2), "original"),
        ("paid", (0, 1, 2), "paid"),
        ("open", (0, 1, 2), "open"),
        ("paid_live_alias_control", (0, 1, 2, 3), "paid"),
    ):
        # First bank lane and the first true overlapped word are the same.
        ops = list(actions(True, observations))
        edges = dependencies(ops, True)
        probe = next(i for i, op in enumerate(ops) if op.writes == row(PAD))
        writers = [i for i, op in enumerate(ops) if op.memory_writes == (0,)]
        aliases = sum(edges.get((probe, writer)) == 0 for writer in writers)
        assert aliases == (3 in observations)
        route, tape, entry = solve(variant, observations)
        entry["first_bank_word_zero_writer_war"] = aliases
        entry["physical_replays"] = replay(route, tape, observations)
        if args.tapes:
            entry["instrs"] = tape
        receipt[name] = entry
    for name, observations in (
        ("paid_after_word_zero_write", (0, 1, 2)),
        ("live_alias_after_word_zero_write", (0, 1, 2, 3)),
    ):
        route, tape, entry = solve("paid", observations, probe_after_first_word_zero_write=True)
        if tape is not None:
            entry["physical_replays"] = replay(route, tape, observations)
            if args.tapes:
                entry["instrs"] = tape
        receipt[name] = entry
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
