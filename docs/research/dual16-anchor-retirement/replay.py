"""Replay a real deletion or inject a source-recorded R7 oracle at its exact dates."""

from collections import defaultdict
from closure import graph, tape
import random
import problem
from upstream.tests import frozen_problem


def concrete(abi, seed, rewrite=None, cuts=()):
    rng = random.Random(seed)
    tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
    inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
    im = abi.build_mem_image(tree, inp)
    addrs = {}
    values = {}
    bytick = defaultdict(list)
    for ref in cuts:
        bytick[ref[0]].append(ref)

    class Trace(abi.Machine):
        def step(self, instr, core):
            t = self.cycle
            for e in ("load", "store"):
                for j, op in enumerate(instr.get(e, ())):
                    if op[0] == "const":
                        continue
                    assert op[0] in ("vload", "load", "store", "vstore")
                    addrs[t, e, j] = {core.scratch[op[1 if e == "store" else 2]]}
            super().step(instr, core)
            for ref in bytick[t]:
                values[ref] = tuple(core.scratch[w] for w in graph.write[ref])

    orig = Trace(im, tape, abi.DebugInfo({}))
    orig.run()
    if rewrite is not None:

        class Inject(abi.Machine):
            def step(self, instr, core):
                t = self.cycle
                super().step(instr, core)
                for ref in bytick[t]:
                    for i, w in enumerate(graph.write[ref]):
                        core.scratch[w] = values[ref][i]

        out = Inject(im, rewrite, abi.DebugInfo({}))
        out.run()
        assert orig.mem == out.mem and orig.cycle == out.cycle == 889
        expected = list(im)
        for _ in abi.reference_kernel2(expected):
            pass
        assert out.mem[: im[5]] == im[: im[5]] and out.mem[im[6] :] == expected[im[6] :]
    return addrs


def filtered(keep):
    return [
        {e: [op for j, op in enumerate(ops) if (t, e, j) in keep] for e, ops in b.items()} for t, b in enumerate(tape)
    ]
