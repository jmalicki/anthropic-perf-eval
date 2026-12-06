"""Check actual R7 and R9 address issues on the full native signed-row recipe."""

from collections import Counter
import random

import problem
from upstream.tests import frozen_problem

SEEDS = (1, 67, 123, 9241)


def address_sites(schedule, *, unit):
    by_id = {op["id"]: op for op in schedule["ssa_ops"]}
    sites = {}
    defs = {7: {}, 9: {}}
    for physical in schedule["ops"]:
        if physical["opcode"] != "vload":
            continue
        ssa = by_id.get(physical["id"], {})
        source = ssa.get("source_info") or {}
        rnd = source.get("round")
        if rnd not in defs or source.get("phase") != "tree_access":
            continue
        (parent_id,) = ssa["dep_ids"]
        parent = by_id[parent_id]
        group = source["group"]
        if defs[rnd].setdefault(group, parent) != parent:
            raise ValueError(f"multiple address producers for round {rnd}, group {group}")
        vector_id = parent["dest"].split("_")[0][1:]
        lane_id = ssa["srcs"][0]["VReg"]["id"]
        lane = schedule["vector_group_lanes"][vector_id].index(lane_id)
        key = physical["cycle"], tuple(physical["slot"])
        if key in sites:
            raise ValueError(f"ambiguous physical VLOAD at {key}")
        sites[key] = rnd, group, lane
    expected = {(rnd, group, lane) for rnd in (7, 9) for group in range(32) for lane in range(8)}
    if set(sites.values()) != expected or len(sites) != len(expected):
        raise ValueError("incomplete R7 and R9 address census")
    if unit:
        for group, r7 in defs[7].items():
            final = defs[9][group]
            source = final["srcs"][1].get("VReg")
            if final["opcode"] != "-" or not source or r7["dest"] != f"v{source['id']}_{source['width'][0]}":
                raise ValueError(f"group {group} lost the exact R7-to-R9 subtraction")
    return sites


def verify_addresses(tape, schedule, *, unit):
    sites = address_sites(schedule, unit=unit)
    observations = []
    random_state = random.getstate()
    try:
        for abi in (problem, frozen_problem):
            for seed in SEEDS:
                random.seed(seed)
                forest = abi.Tree.generate(10)
                inp = abi.Input.generate(forest, 256, 16)
                entry = abi.build_mem_image(forest, inp)
                nodes = list(inp.indices)
                words = list(inp.values)
                prior = {}
                for rnd in range(inp.rounds):
                    prior[rnd] = nodes[:]
                    for i, node in enumerate(nodes):
                        words[i] = abi.myhash(words[i] ^ forest.values[node])
                        child = 2 * node + 1 + (words[i] & 1)
                        nodes[i] = child if child < len(forest.values) else 0
                machine = abi.Machine(entry, tape, abi.DebugInfo({}), n_cores=abi.N_CORES)
                machine.enable_pause = machine.enable_debug = False
                original_step = machine.step
                seen = Counter()

                def trace(bundle, core):
                    for slot in bundle.get("load", ()):
                        identity = sites.get((machine.cycle, tuple(map(str, slot))))
                        if identity is None:
                            continue
                        rnd, group, lane = identity
                        node = prior[rnd][8 * group + lane]
                        # Physical starts in the declared Tree+0, descending
                        # pitch-four record and the ordinary raw lane-seven window.
                        expected = entry[4] + (508 - 4 * (node - 127) if rnd == 7 else node - 7)
                        actual = core.scratch[slot[2]]
                        if actual != expected:
                            raise ValueError((abi.__name__, seed, machine.cycle, identity, actual, expected))
                        seen[rnd] += 1
                    return original_step(bundle, core)

                machine.step = trace
                machine.run()
                if seen != {7: 256, 9: 256} or machine.mem[entry[6] : entry[6] + 256] != words:
                    raise ValueError((abi.__name__, seed, seen))
                observations.append(dict(abi=abi.__name__, seed=seed, cycles=machine.cycle, addresses=dict(seen)))
    finally:
        random.setstate(random_state)
    return observations
