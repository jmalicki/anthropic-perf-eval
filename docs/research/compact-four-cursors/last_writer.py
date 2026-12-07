"""Count physical stores observed by the two bank readouts on replay."""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem


def trace(tape, graph, roles, isa, seed):
    addresses = {v["id"]: v["address"] for v in graph["vregs"]}
    for parent, members in graph["vector_group_lanes"].items():
        if int(parent) in addresses:
            for i, member in enumerate(members):
                addresses.setdefault(member, addresses[int(parent)] + i)
    issues = {}
    for op in graph["ssa_ops"]:
        stage = (op.get("region") or {}).get("round")
        if stage in (6, 7) and op["engine"] == "store":
            cycle = op["cycle"]
            ptr = addresses[op["srcs"][0]["VReg"]["id"]]
            (key,) = [
                (cycle, k, slot[0]) for k, slot in enumerate(tape[cycle]["store"]) if slot[:2] == [op["opcode"], ptr]
            ]
            assert key not in issues
            issues[key] = stage
    assert len(issues) == 288
    carries = set()
    reads = {}
    for op in graph["ssa_ops"]:
        if op["id"] in roles:
            key = (op["cycle"], addresses[int(op["dest"][1:-2])])
            assert key not in reads
            reads[key] = roles[op["id"]]
    writers = {}
    hits = {"child": Counter(), "pointer": Counter()}
    phases = {"child": [], "pointer": []}

    class Observer(isa.Machine):
        def step(self, instr, core):
            for slot in instr.get("load", []):
                role = reads.get((self.cycle, slot[1]))
                if role and slot[0] == "vload":
                    start = core.scratch[slot[2]]
                    phases[role].append(self.cycle)
                    for i in range(8):
                        hits[role][writers[start + i]] += 1
            for k, (opcode, ptr, src) in enumerate(instr.get("store", [])):
                start = core.scratch[ptr]
                key = self.cycle, k, opcode
                if key in issues and any(
                    core.scratch[src + i] in starts for i in range(8 if opcode == "vstore" else 1)
                ):
                    carries.add(key)
                for i in range(8 if opcode == "vstore" else 1):
                    writers[start + i] = self.cycle, k, opcode
            super().step(instr, core)

    random.seed(seed)
    tree = isa.Tree.generate(10)
    mem = isa.build_mem_image(tree, isa.Input.generate(tree, 256, 16))
    starts = set(range(mem[4] + 127, mem[4] + 511, 3))
    sim = Observer(mem, tape, isa.DebugInfo({}))
    sim.enable_pause = sim.enable_debug = False
    sim.run()
    assert all(sum(role.values()) == 64 for role in hits.values())
    return {
        "seed": seed,
        "header": mem[4],
        "issued_pointer_payload": dict(Counter(issues[k] for k in carries)),
        "pointer_bearing_child_winners": len(carries & hits["child"].keys()),
        "pointer_bearing_pointer_winners": len(carries & hits["pointer"].keys()),
        "both": len(hits["child"].keys() & hits["pointer"].keys()),
        "writers": {r: dict(Counter(k[2] for k in counts)) for r, counts in hits.items()},
        "words": {
            r: dict(sum((Counter({k[2]: n}) for k, n in counts.items()), Counter())) for r, counts in hits.items()
        },
        "reload_ticks": {r: sorted(ticks) for r, ticks in phases.items()},
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("ssa", type=Path)
    args = p.parse_args()
    with (gzip.open if args.ssa.suffix == ".gz" else open)(args.ssa, "rb") as f:
        graph = json.load(f)
    tape = json.loads(args.kernel.read_bytes())["instrs"]
    receipt = json.loads(Path(__file__).with_name("bank-trace.json").read_bytes())
    roles = {v["reload"]: "pointer" for v in receipt["reloads"]}
    roles.update(
        {
            op["id"]: "child"
            for op in graph["ssa_ops"]
            if (op.get("region") or {}).get("round") == 6 and op["opcode"] == "vload"
        }
    )
    assert len(roles) == 16
    print(
        json.dumps(
            [trace(tape, graph, roles, isa, seed) for isa in [problem, frozen_problem] for seed in [123, 9241]],
            indent=2,
        )
    )
