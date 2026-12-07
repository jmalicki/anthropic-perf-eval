"""Exercise all 1024 on actual 889, reading each of its five native addresses."""

from collections import defaultdict
import json
from pathlib import Path
import random
import sys

import problem
from scripts.address_forms_producer import _G, _out
from scripts.research.deep_xor_domains import C5
from upstream.tests import frozen_problem

rows_path, kernel_path, source_path = map(Path, sys.argv[1:])
native = json.loads(source_path.read_bytes())
families = json.loads(rows_path.read_bytes())["families"]
raw = json.loads(kernel_path.read_bytes())
code = raw["instrs"]
ops = {o["id"]: o for o in native["ops"]}
g = _G(native)
captures = defaultdict(list)
for family in families:
    [group] = family["groups"]
    for d, ref in zip((3, 5, 8, 9, 10), family["outputs"], strict=True):
        for lane, v in enumerate(g.lanes[_out(g.ops[ref])]):
            [load] = [o for o in g.readers[v] if o["opcode"] == "vload"]
            o = ops[load["id"]]
            reg = int(o["slot"][2])
            native_op = [o["slot"][0], *map(int, o["slot"][1:])]
            assert native_op in code[o["cycle"]][o["engine"]]
            captures[o["cycle"]].append((group * 8 + lane, d, reg))

rng = random.Random(7331)
nodes = [rng.getrandbits(32) for _ in range(2047)]
values = {}
draws = 0
while len(values) < 1024 and draws < 40000:
    h = initial = rng.getrandbits(32)
    index = rank = 0
    for _ in range(10):
        h = problem.myhash(h ^ nodes[index])
        bit = (h ^ C5) & 1
        rank = 2 * rank + bit
        index = 2 * index + 2 - bit
    values.setdefault(rank, initial)
    draws += 1
assert len(values) == 1024

cases = {}
for abi, isa in ((7, frozen_problem), (8, problem)):
    variants = [set() for _ in range(5)]
    for block in range(4):
        queries = [values[p] for p in range(256 * block, 256 * (block + 1))]
        mem = isa.build_mem_image(isa.Tree(10, nodes), isa.Input([0] * 256, queries, 16))
        tree, index = mem[4], mem[5]
        params = {
            3: (index + 245, 3),
            5: (index + 217, 7),
            8: (tree + 503, 1),
            9: (tree + 1015, 1),
            10: (tree + 2039, 1),
        }
        depths = list(params)
        answer = list(isa.reference_kernel2(mem.copy()))[-1]

        class Trace(isa.Machine):
            def step(self, instr, core):
                for i, depth, reg in captures.get(self.cycle, []):
                    base, scale = params[depth]
                    prefix = (256 * block + i) >> (10 - depth)
                    variants[depths.index(depth)].add(prefix)
                    assert core.scratch[reg] == base - scale * prefix
                super().step(instr, core)

        m = Trace(mem.copy(), code, isa.DebugInfo({}))
        m.enable_debug = m.enable_pause = False
        m.run()
        assert m.mem[mem[6] : mem[6] + 256] == answer[mem[6] : mem[6] + 256]
        assert m.mem[: mem[5]] == mem[: mem[5]]
    cases[abi] = [len(x) for x in variants]
    assert cases[abi] == [8, 32, 256, 512, 1024]

print(json.dumps(dict(seed=7331, draws=draws, exact_source_cohorts=len(families), paths=cases), indent=2))
