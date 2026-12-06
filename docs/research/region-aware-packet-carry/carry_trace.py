"""Validate the observed R5, R7 and R9 addresses on both ABI layouts."""

import random
from collections import Counter

import problem
from upstream.tests import frozen_problem

SEEDS = (1, 67, 123, 9241)
ROUNDS = (5, 7, 9)


def carry_sites(schedule, *, bank_reload_round=None):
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
        producer = from_id[parent_id]
        if (
            bank_reload_round is not None
            and r == bank_reload_round
            and lane == 6
            and producer["opcode"] == "vload"
            and producer["srcs"] == [{"VReg": {"id": 0, "width": "scalar"}}]
        ):
            r = "bank"
        sites[key] = (r, info["group"], lane)
    expected = {(r, g, lane) for r in ROUNDS for g in range(32) for lane in range(8)}
    if bank_reload_round is not None:
        expected.update(("bank", g, 6) for g in range(32))
    if set(sites.values()) != expected or len(sites) != len(expected):
        raise ValueError("carry census does not cover all expected lanes")
    return sites


def replay_carries(tape, schedule, *, tree):
    def address(entry, r, node):
        if r == 5:
            return entry[5] + 24 + 3 * (node - 31)
        if r == 7:
            origin, offset = (entry[4], 119) if tree else (entry[5], 120)
            return origin + offset + 3 * (node - 127)
        return entry[4] + node - 7

    return replay_addresses(tape, schedule, address)


def replay_addresses(tape, schedule, address_for, *, bank_reload_round=None):
    """Compare all three gather addresses with an independent reference traversal."""
    sites = carry_sites(schedule, bank_reload_round=bank_reload_round)
    expected_counts = Counter(r for r, _, _ in sites.values())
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
                    expected = entry[6] if r == "bank" else address_for(entry, r, before[r][8 * group + lane])
                    actual = core.scratch[slot[2]]
                    if actual != expected:
                        raise ValueError((abi.__name__, seed, machine.cycle, identity, actual, expected))
                    seen[r] += 1
                return original_step(bundle, core)

            machine.step = step
            machine.run()
            if seen != expected_counts or machine.mem[entry[6] : entry[6] + 256] != words:
                raise ValueError((abi.__name__, seed, seen))
            observations.append(dict(abi=abi.__name__, seed=seed, cycles=machine.cycle, addresses=dict(seen)))
    random.setstate(previous_random_state)
    return observations
