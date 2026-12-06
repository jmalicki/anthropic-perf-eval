"""Validate the observed R5, R7 and R9 addresses on both ABI layouts."""

import random
from collections import Counter

import problem
from upstream.tests import frozen_problem

SEEDS = (1, 67, 123, 9241)
ROUNDS = (5, 7, 9)


def carry_sites(schedule):
    from_id = {op["id"]: op for op in schedule["ssa_ops"]}
    sites = {}
    for physical in schedule["ops"]:
        ssa = from_id.get(physical["id"], {})
        info = ssa.get("source_info") or {}
        r = info.get("round")
        if physical["opcode"] != "vload" or r not in ROUNDS or info.get("phase") != "tree_access":
            continue
        (parent_id,) = ssa["dep_ids"]
        group_vreg = from_id[parent_id]["dest"].split("_")[0][1:]
        scalar_vreg = ssa["srcs"][0]["VReg"]["id"]
        lane = schedule["vector_group_lanes"][group_vreg].index(scalar_vreg)
        key = physical["cycle"], tuple(physical["slot"])
        if key in sites:
            raise ValueError(f"ambiguous physical VLOAD at {key}")
        sites[key] = (r, info["group"], lane)
    if Counter(r for r, _, _ in sites.values()) != {5: 256, 7: 256, 9: 256}:
        raise ValueError("carry census does not cover all expected lanes")
    return sites


def replay_carries(tape, schedule, *, tree):
    sites = carry_sites(schedule)
    observations = []
    previous_random_state = random.getstate()
    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            random.seed(seed)
            forest = abi.Tree.generate(10)
            inp = abi.Input.generate(forest, 256, 16)
            entry = abi.build_mem_image(forest, inp)
            nodes, words = list(inp.indices), list(inp.values)
            before = {}
            for r in range(inp.rounds):
                before[r] = nodes[:]
                for i, node in enumerate(nodes):
                    words[i] = abi.myhash(words[i] ^ forest.values[node])
                    child = 2 * node + 1 + (words[i] & 1)
                    nodes[i] = child if child < len(forest.values) else 0
            machine = abi.Machine(entry, tape, abi.DebugInfo(scratch_map={}), n_cores=abi.N_CORES)
            machine.enable_pause = machine.enable_debug = False
            original_step = machine.step
            seen = Counter()

            def step(bundle, core):
                for slot in bundle.get("load", ()):
                    identity = sites.get((machine.cycle, tuple(map(str, slot))))
                    if identity is None:
                        continue
                    r, group, lane = identity
                    node = before[r][8 * group + lane]
                    if r == 5:
                        expected = entry[5] + 24 + 3 * (node - 31)
                    elif r == 7:
                        origin, offset = (entry[4], 119) if tree else (entry[5], 120)
                        expected = origin + offset + 3 * (node - 127)
                    else:
                        expected = entry[4] + node - 7
                    actual = core.scratch[slot[2]]
                    if actual != expected:
                        raise ValueError((abi.__name__, seed, machine.cycle, identity, actual, expected))
                    seen[r] += 1
                return original_step(bundle, core)

            machine.step = step
            machine.run()
            if seen != {5: 256, 7: 256, 9: 256} or machine.mem[entry[6] : entry[6] + 256] != words:
                raise ValueError((abi.__name__, seed, seen))
            observations.append(dict(abi=abi.__name__, seed=seed, cycles=machine.cycle, addresses=dict(seen)))
    random.setstate(previous_random_state)
    return observations
