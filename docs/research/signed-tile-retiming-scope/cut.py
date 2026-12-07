"""Close a native mixed-region address and gather cut with verified live-ins."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
from collections import defaultdict

from solver.subprogram import schedule_ssa_subprogram
from verification.kernel_dataflow import check
from upstream.tests import frozen_problem
import problem
from split_cpsat import options, records, SHAPE, OVERWRITE

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("source", type=Path)
parser.add_argument("out", type=Path)
args = parser.parse_args()
source, out = args.source, args.out
out.mkdir(exist_ok=True)
program = json.loads((source / "ssa.json").read_bytes())
full = json.loads((source / "kernel.json").read_bytes())
source_receipt = json.loads((source / "receipt.json").read_bytes())
digest = sha256(json.dumps(full, separators=(",", ":")).encode()).hexdigest()
assert source_receipt["digest"] == digest and source_receipt["shape"] == SHAPE
ops = {o["id"]: o for o in program["ssa_ops"]}


def owners(round_):
    return [
        o
        for o in ops.values()
        if o["opcode"] == "vload"
        and (o.get("source_info") or {}).get("round") == round_
        and (o.get("source_info") or {}).get("group") == 0
    ]


parent, child = owners(3), owners(5)
assert len(parent) == len(child) == 8
(p_addr,) = set(o["dep_ids"][0] for o in parent)
(c_addr,) = set(o["dep_ids"][0] for o in child)
assert p_addr in ops[c_addr]["dep_ids"]
(prefix,) = [dep for dep in ops[p_addr]["dep_ids"] if ops[dep]["opcode"] == "multiply_add"]
cut_ids = [prefix, p_addr, c_addr] + [o["id"] for o in parent + child]
desired = [o["dest"] for o in parent + child]
opts = options(records(True), OVERWRITE, SHAPE["rounds"]) | dict(
    forest_height=SHAPE["height"],
    batch_size=SHAPE["batch"],
    use_greedy=False,
    cpsat_workers=1,
    cpsat_interleave=False,
    cpsat_random_seed=0,
    cpsat_objective="makespan",
    cpsat_deterministic_time=1,
    cpsat_time_limit=60,
    cpsat_greedy_alap_slack="none",
    force_zero_gap=True,
)
opts.pop("use_git_sha", None)

tape, stats = schedule_ssa_subprogram({"ops": cut_ids, "live_outs": desired}, output_json=str(out / "ssa.json"), **opts)
cut = json.loads((out / "ssa.json").read_bytes())
report = check(tape, cut)
assert report.ok, report.findings[:3]
live_ins = stats["subprogram_live_ins"]
layout = {f"v{v['id']}_{v['width'][0]}": (v["address"], v["size_words"]) for v in program["vregs"]}


def name(operand):
    v = operand.get("VReg")
    return f"v{v['id']}_{v['width'][0]}" if v else None


reads = defaultdict(set)
for op in (ops[x] for x in cut_ids):
    for src in map(name, op["srcs"]):
        if src in live_ins:
            reads[op["cycle"]].add(src)
writes = defaultdict(set)
for op in parent + child:
    writes[op["cycle"]].add(op["dest"])


def get(scratch, v):
    start, width = layout[v]
    return list(scratch[start : start + width])


samples = []
for isa in (frozen_problem, problem):
    for seed in (123, 9241):
        rng = random.Random(seed)
        tree = isa.Tree(6, [rng.getrandbits(32) for _ in range(127)])
        entry = isa.build_mem_image(tree, isa.Input([0] * 88, [rng.getrandbits(32) for _ in range(88)], 7))
        values = {}
        expected = {}

        class Trace(isa.Machine):
            def step(self, instr, core):
                for v in reads[self.cycle]:
                    data = get(core.scratch, v)
                    assert values.setdefault(v, data) == data
                result = super().step(instr, core)
                for v in writes[self.cycle]:
                    expected[v] = get(core.scratch, v)
                return result

        all_ops = Trace(entry, full, isa.DebugInfo({}))
        all_ops.enable_debug = all_ops.enable_pause = False
        all_ops.run()
        assert set(values) == set(live_ins), (set(values), set(live_ins))
        assert set(expected) == set(desired)
        addresses = []

        class Projected(isa.Machine):
            def load(self, core, *slot):
                if slot[0] == "vload":
                    addresses.append(core.scratch[slot[2]])
                return super().load(core, *slot)

        projected = Projected(all_ops.mem.copy(), tape, isa.DebugInfo({}))
        projected.enable_debug = projected.enable_pause = False
        for v, port in live_ins.items():
            addr = port["addr"] if isinstance(port, dict) else port
            projected.cores[0].scratch[addr : addr + len(values[v])] = values[v]
        projected.run()
        for v in desired:
            addr = stats["subprogram_live_outs"][v]
            assert projected.cores[0].scratch[addr : addr + len(expected[v])] == expected[v], v
        assert projected.mem == all_ops.mem
        assert len(addresses) == 16
        tree_reads = sum(entry[4] <= addr < entry[5] for addr in addresses)
        assert 0 < tree_reads < 16
        assert all(entry[4] <= addr < entry[6] for addr in addresses)
        samples.append(
            {
                "abi": isa.__name__,
                "seed": seed,
                "charged": projected.cycle,
                "observed_vectors": len(desired),
                "tree_reads": tree_reads,
                "index_reads": 16 - tree_reads,
            }
        )
receipt = {
    "source_sha256": digest,
    "native_ops": cut_ids,
    "samples": samples,
    "stats": {
        name: stats[name]
        for name in ("lb_cycles", "lb_scope", "cpsat_status", "cpsat_stop", "cpsat_deterministic_time", "peak_live")
    },
}
(out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
