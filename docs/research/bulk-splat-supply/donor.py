"""Count the actual alternating affine operands on each executed donor path."""

from collections import Counter
import json
from pathlib import Path
import random
import sys
from upstream.tests import frozen_problem as fp


class Audit(fp.Machine):
    def step(self, bundle, core):
        for op in bundle.get("valu", []):
            if op[0] != "multiply_add":
                continue
            _, _, _, factor, bias = op
            self.coefficients[(tuple(core.scratch[factor : factor + 8]), tuple(core.scratch[bias : bias + 8]))] += 1
        super().step(bundle, core)


def run(tape, seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inp = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inp)
    fp.reference_kernel(tree, inp)
    machine = Audit(mem, tape, fp.DebugInfo(scratch_map={}), n_cores=1)
    machine.coefficients = Counter()
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    assert machine.mem[mem[6] : mem[6] + 256] == inp.values
    return [dict(factor=list(a), bias=list(b), issues=n) for (a, b), n in machine.coefficients.items() if n >= 256]


if __name__ == "__main__":
    raw = json.loads(Path(sys.argv[1]).read_bytes())
    code = raw["instrs"] if isinstance(raw, dict) else raw
    print(json.dumps({s: run(code, s) for s in (123, 9241)}, indent=2))
