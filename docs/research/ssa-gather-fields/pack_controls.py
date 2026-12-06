"""Solve and replay matched scalar and packed gather ADD controls."""

import hashlib
from itertools import pairwise
import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from types import ModuleType
from typing import cast

from ortools import __version__ as ortools_version
from ortools.sat.python import cp_model

import problem
from solver.gather_packing import apply, dest, discover
from upstream.tests import frozen_problem

WIDTH = 8
CAPACITY = {"load": 2, "alu": 12, "valu": 6, "store": 2}
BUDGET = 0.1
HORIZON = 7
SEEDS = (123, 9241)
BANK_PTR = 8
LEFT, RIGHT, OUTPUT = 64, 416, 768
WORD_MASK = (1 << 32) - 1


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def operand(reg, vector=False):
    return {"VReg": {"id": reg, "width": "vector" if vector else "scalar"}}


def gather_program():
    """A closed gather fragment with externally supplied pointers and RHS lanes."""
    groups = {"40": list(range(20, 28)), "41": list(range(30, 38))}
    ops = []

    def emit(engine, opcode, dest_reg, inputs, parents=()):
        ops.append(
            {
                "id": len(ops),
                "engine": engine,
                "opcode": opcode,
                "dest": None if dest_reg is None else f"v{dest_reg}_s",
                "srcs": inputs,
                "dep_ids": list(parents),
            }
        )

    for i in range(WIDTH):
        emit("load", "load", 10 + i, [operand(i)])
        emit("alu", "+", 30 + i, [operand(10 + i), operand(20 + i)], [2 * i])
    emit(
        "store",
        "vstore",
        None,
        [operand(BANK_PTR), operand(41, vector=True)],
        range(1, 16, 2),
    )
    return ops, groups


@dataclass(frozen=True)
class Job:
    engine: str
    slot: tuple
    parents: tuple[int, ...] = ()


def lower(ops, groups):
    """Bind each scalar to its fixed word and check every vector is contiguous."""
    words = (
        {i: i for i in range(9)}
        | {10 + i: 16 + i for i in range(WIDTH)}
        | {20 + i: 24 + i for i in range(WIDTH)}
        | {30 + i: 32 + i for i in range(WIDTH)}
    )

    def address(reg):
        if reg in words:
            return words[reg]
        lanes = [words[lane] for lane in groups[str(reg)]]
        require(
            lanes == list(range(lanes[0], lanes[0] + WIDTH)),
            "noncontiguous physical vector",
        )
        return lanes[0]

    by_id = {op["id"]: i for i, op in enumerate(ops)}
    require(len(by_id) == len(ops), "duplicate job IDs")
    jobs = []
    for op in ops:
        args = [address(x["VReg"]["id"]) for x in op["srcs"]]
        if dest(op) is not None:
            args.insert(0, address(dest(op)))
        jobs.append(
            Job(
                op["engine"],
                (op["opcode"], *args),
                tuple(by_id[i] for i in op["dep_ids"]),
            )
        )
    return jobs


def pressure(engine, count):
    """Real, separately observed ADDs on disjoint ingress and output words."""
    width = WIDTH if engine == "valu" else 1
    return [
        Job(engine, ("+", OUTPUT + i, LEFT + i, RIGHT + i))
        for i in range(0, count * width, width)
    ]


def lower_bound(jobs):
    # All eight loads must issue, then their results pass through an ADD and
    # the live memory STORE. A chosen arm also pays all actual engine issues.
    issues = Counter(job.engine for job in jobs)
    gather_path = (WIDTH + CAPACITY["load"] - 1) // CAPACITY["load"] + 2
    return max(
        gather_path, *((n + CAPACITY[e] - 1) // CAPACITY[e] for e, n in issues.items())
    )


def check_calendar(jobs, clocks, horizon):
    require(len(clocks) == len(jobs), "incomplete calendar")
    occupied = Counter(
        (job.engine, tick) for job, tick in zip(jobs, clocks, strict=True)
    )
    require(
        all(0 <= t < horizon and n <= CAPACITY[e] for (e, t), n in occupied.items()),
        "issue capacity",
    )

    # All writes in each bundle commit after reads. Independently check that
    # every scratch read has the same origin as in source job order.
    def versions(items):
        state = {}
        seen = {}
        for batch in items:
            pending = {}
            for i in batch:
                job = jobs[i]
                if job.engine == "load":
                    _, output, pointer = job.slot
                    reads, writes = [pointer], [output]
                elif job.engine == "store":
                    _, pointer, base = job.slot
                    reads, writes = [pointer, *range(base, base + WIDTH)], []
                else:
                    _, output, lhs, rhs = job.slot
                    width = WIDTH if job.engine == "valu" else 1
                    reads = [*range(lhs, lhs + width), *range(rhs, rhs + width)]
                    writes = range(output, output + width)
                seen[i] = tuple(state.get(w, (None, w)) for w in reads)
                for lane, word in enumerate(writes):
                    require(word not in pending, "overlapping writes")
                    pending[word] = i, lane
            state.update(pending)
        return seen, state

    source = versions(([i] for i in range(len(jobs))))
    scheduled = versions(
        ([i for i, t in enumerate(clocks) if t == tick] for tick in range(horizon))
    )
    require(source == scheduled, "scratch versions changed")
    require(
        all(clocks[p] < clocks[i] for i, job in enumerate(jobs) for p in job.parents),
        "source precedence changed",
    )


def solve(arms, work, fixed):
    model = cp_model.CpModel()
    selected = {name: model.new_bool_var(name) for name in arms}
    model.add_exactly_one(selected.values())
    if fixed is not None:
        model.add(selected[fixed] == 1)
    finish = model.new_int_var(1, HORIZON, "finish")
    intervals = defaultdict(list)
    dates = {}
    for name, jobs in arms.items():
        active = selected[name]
        ticks = [
            model.new_int_var(0, HORIZON - 1, f"{name}_{i}") for i in range(len(jobs))
        ]
        for i, (job, tick) in enumerate(zip(jobs, ticks, strict=True)):
            intervals[job.engine].append(
                model.new_optional_fixed_size_interval_var(tick, 1, active, tick.name)
            )
            model.add(tick + 1 <= finish).only_enforce_if(active)
            model.add(tick == 0).only_enforce_if(~active)
            for parent in job.parents:
                model.add(ticks[parent] < tick).only_enforce_if(active)
        # The independent, disjoint pressure jobs can be permuted without
        # changing resource use. This ordering breaks their timing symmetry.
        for a, b in pairwise(ticks[len(jobs) - len(work) :]):
            model.add(a <= b).only_enforce_if(active)
        dates[name] = ticks
    for engine, boxes in intervals.items():
        model.add_cumulative(boxes, [1] * len(boxes), CAPACITY[engine])
    model.minimize(finish)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = BUDGET
    status = solver.solve(model)
    require(
        status == cp_model.OPTIMAL,
        f"{solver.status_name(status)} at {solver.response_proto.deterministic_time}",
    )
    name = next(name for name, flag in selected.items() if solver.boolean_value(flag))
    length = solver.value(finish)
    expected = (
        lower_bound(arms[fixed])
        if fixed
        else min(lower_bound(jobs) for jobs in arms.values())
    )
    require(
        length == solver.best_objective_bound == expected,
        "analytical lower bound and witness differ",
    )
    clocks = [solver.value(tick) for tick in dates[name]]
    jobs = arms[name]
    check_calendar(jobs, clocks, length)
    tape = [{} for _ in range(length)]
    for job, tick in zip(jobs, clocks, strict=True):
        tape[tick].setdefault(job.engine, []).append(job.slot)
    return tape, {
        "status": solver.status_name(status),
        "selected": name,
        "cycles": length,
        "bound": expected,
        "deterministic_time": round(solver.response_proto.deterministic_time, 12),
        "issues": dict(Counter(job.engine for job in jobs)),
        "calendar": clocks,
        "tape_sha256": digest(tape),
    }


def replay(tape, work):
    witnesses = []
    simulators = (cast(ModuleType, frozen_problem), cast(ModuleType, problem))
    for simulator in simulators:
        require(
            all(simulator.SLOT_LIMITS[e] == n for e, n in CAPACITY.items()),
            "engine capacity changed",
        )
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = simulator.Tree(10, [rng.randrange(1 << 32) for _ in range(2047)])
            case = simulator.Input(
                [0] * 256, [rng.randrange(1 << 32) for _ in range(256)], 16
            )
            image = simulator.build_mem_image(tree, case)
            forest, bank = image[4], image[6] + 8
            addresses = [forest + i for i in rng.sample(range(2047), WIDTH)]
            operands = [rng.randrange(1 << 32) for _ in range(WIDTH)]
            result = [
                (image[a] + b) & WORD_MASK
                for a, b in zip(addresses, operands, strict=True)
            ]
            expected = image.copy()
            expected[bank : bank + WIDTH] = result
            machine = simulator.Machine(
                image.copy(), tape, simulator.DebugInfo({}), n_cores=1
            )
            machine.enable_pause = machine.enable_debug = False
            scratch = machine.cores[0].scratch
            scratch[:WIDTH] = addresses
            scratch[BANK_PTR] = bank
            scratch[24:32] = operands
            width = WIDTH if work and work[0].engine == "valu" else 1
            length = len(work) * width
            left = [rng.randrange(1 << 32) for _ in range(length)]
            right = [rng.randrange(1 << 32) for _ in range(length)]
            scratch[LEFT : LEFT + length] = left
            scratch[RIGHT : RIGHT + length] = right
            machine.run()
            pressure_result = [
                (a + b) & WORD_MASK for a, b in zip(left, right, strict=True)
            ]
            require(
                machine.mem == expected and machine.cycle == len(tape),
                "physical memory or cycle mismatch",
            )
            require(
                scratch[OUTPUT : OUTPUT + length] == pressure_result,
                "pressure output mismatch",
            )
            witnesses.append(
                {
                    "abi": image[4],
                    "seed": seed,
                    "checked_words_sha256": digest(result + pressure_result),
                }
            )
    return witnesses


def main():
    ops, groups = gather_program()
    packs = discover(ops, groups)
    require(len(packs) == 1 and packs[0].code == "+", "gather ADD was not recognized")
    rewritten, packed_groups = apply(ops, groups, packs)
    base, packed = lower(ops, groups), lower(rewritten, packed_groups)
    receipt = {
        "source_sha256": digest((ops, groups)),
        "ortools": ortools_version,
        "worker_count": 1,
        "seed": 0,
        "deterministic_budget": BUDGET,
        "horizon": HORIZON,
        "workloads": {},
    }
    for label, engine, count in (
        ("isolated", "alu", 0),
        ("alu_pressure", "alu", 72),
        ("valu_pressure", "valu", 36),
    ):
        work = pressure(engine, count)
        arms = {"original": base + work, "packed": packed + work}
        cases = {}
        for fixed in ("original", "packed", None):
            tape, row = solve(arms, work, fixed)
            row["replays"] = replay(tape, work)
            cases[fixed or "open"] = row
        require(
            cases["original"]["replays"]
            == cases["packed"]["replays"]
            == cases["open"]["replays"],
            "matched controls disagree on witnessed payloads",
        )
        receipt["workloads"][label] = {
            "pressure_engine": engine if count else None,
            "pressure_issues": count,
            **cases,
        }
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
