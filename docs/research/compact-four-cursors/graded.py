import json, sys, random
from pathlib import Path
import problem
from upstream.tests import frozen_problem
from verification.kernel_dataflow import check, format_report
from collections import Counter


def test(p):
    code = json.load(open(p / "kernel.json"))
    s = json.load(open(p / "ssa.json"))
    d = check(code, s)
    assert d.ok, format_report(d)
    c = Counter(e for b in code["instrs"] for e, ss in b.items() for _ in ss)
    counts = Counter(((op.get("region") or {}).get("round"), op["opcode"]) for op in s["ssa_ops"] if op["cycle"] >= 0)
    samples = []
    for model in [problem, frozen_problem]:
        for seed in [123, 9241]:
            random.seed(seed)
            tree = model.Tree.generate(10)
            data = model.Input.generate(tree, 256, 16)
            mem = model.build_mem_image(tree, data)
            expected = list(model.reference_kernel2(mem.copy()))[-1]
            m = model.Machine(mem, code["instrs"], model.DebugInfo({}))
            m.enable_pause = m.enable_debug = False
            m.run()
            f, i, v = mem[4:7]
            wrong = [
                k for k in range(len(mem)) if m.mem[k] != expected[k] and not (f + 127 <= k < f + 511 or i <= k < v)
            ]
            assert not wrong, (model.__name__, seed, wrong[:8])
            samples.append([f, seed, m.cycle, sum(m.mem[k] != expected[k] for k in range(f + 127, f + 511))])
    out = dict(
        cycles=len(code["instrs"]),
        issued=c,
        arithmetic=c["alu"] + 8 * c["valu"],
        loads={r: counts[r, "vload"] for r in (6, 7, 8, 9)},
        samples=samples,
        peak=s["peak_live_words"],
    )
    print(out)
    (p / "graded.json").write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    test(Path(sys.argv[1]))
