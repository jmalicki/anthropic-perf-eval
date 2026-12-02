"""Trace control flow in a caller-supplied public kernel on the frozen Machine."""

import collections, hashlib, json, random, sys
from upstream.tests import frozen_problem as f

p = sys.argv[1]
data = json.load(open(p))
code = data["instrs"]


class Trace(f.Machine):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.path = []

    def step(self, bundle, core):
        pc = core.pc - 1
        fs = bundle.get("flow", [])
        before = {}
        for s in fs:
            if s[0] == "jump_indirect":
                before = {"target": core.scratch[s[1]], "selector_word": s[1]}
            elif s[0] == "jump":
                before = {"target": s[1]}
        self.path.append((pc, fs, before))
        return super().step(bundle, core)


baseline_counts = None
for seed in (0, 1, 2):
    random.seed(seed)
    tree = f.Tree.generate(10)
    inp = f.Input.generate(tree, 256, 16)
    mem = f.build_mem_image(tree, inp)
    m = Trace(mem, code, f.DebugInfo(scratch_map={}))
    m.enable_pause = False
    m.enable_debug = False
    m.run()
    vp = mem[6]
    ref = list(f.reference_kernel2(mem))[-1]
    assert m.mem[vp : vp + 256] == ref[vp : vp + 256]
    inds = [
        (i, pc, d["target"], d["selector_word"])
        for i, (pc, slots, d) in enumerate(m.path)
        if d and "selector_word" in d
    ]
    jumps = [(i, pc, d["target"]) for i, (pc, slots, d) in enumerate(m.path) if d and "selector_word" not in d]
    c = collections.Counter((e, s[0]) for pc, _, _ in m.path for e, ss in code[pc].items() if e != "debug" for s in ss)
    assert m.cycle == len(m.path) == 861 and all(code[pc] for pc, _, _ in m.path)
    assert len(inds) == 16 and len(jumps) == 1 and inds[0][1] == 772 and jumps[0][2] == 61848
    assert all(inds[j + 1][0] - inds[j][0] == 2 for j in range(15)) and jumps[0][0] == inds[0][0] + 32
    if baseline_counts is None:
        baseline_counts = c
    else:
        assert c == baseline_counts
    print(
        "seed",
        seed,
        "cycle",
        m.cycle,
        "dynamic_bundles",
        len(m.path),
        "nonempty",
        sum(bool(code[pc]) for pc, _, _ in m.path),
        "indirect",
        len(inds),
        "direct",
        len(jumps),
        "ops",
        dict(c),
    )
    print("indirect detail", inds[:24])
    print("direct detail", jumps[:12])
    print("tail pc", [v[0] for v in m.path[-25:]])
