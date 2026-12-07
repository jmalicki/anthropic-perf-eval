"""Select and replay a guarded CFG packet-visit alternative on a real placed tape."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import problem
from upstream.tests import frozen_problem as frozen
from solver.control_dispatch.native_visit import select_and_lower


def replay(control, candidate, receipt):
    if not receipt["selected"]:
        return {"executions": 0}
    edges = Counter()
    results = {}
    count = 0
    outside_contract = {}
    for model in (frozen, problem):

        class Measured(model.Machine):
            def __init__(self, *args):
                super().__init__(*args)
                self.issued = Counter()
                self.target = None
                self.child = None

            def step(self, bundle, core):
                for e, ss in bundle.items():
                    self.issued[e] += len(ss)
                for op in bundle.get("flow", []):
                    if op[0] == "jump_indirect":
                        self.target = core.scratch[op[1]]
                    if op[0] == "cond_jump" and core.pc - 1 != receipt["guard"]:
                        self.child = bool(core.scratch[op[1]])
                super().step(bundle, core)

        for seed in [123, 9241, *range(64), -1, -3]:
            random.seed(seed)
            tree = model.Tree.generate(10)
            inp = model.Input.generate(tree, 256, 16)
            mem = model.build_mem_image(tree, inp)
            if seed == -1:
                start = mem[4]
                mem[start:start] = [0] * 3
                for i in (4, 5, 6):
                    mem[i] += 3
            if seed == -3:
                # Keep the tree and indices fixed, but add one word before values.
                mem[mem[6] : mem[6]] = [0]
                mem[6] += 1
            a = Measured(mem, control, model.DebugInfo({}))
            b = Measured(mem, candidate, model.DebugInfo({}))
            a.run()
            b.run()
            expected = list(model.reference_kernel2(mem.copy()))[-1]
            correct_values = b.mem[mem[6] : mem[6] + 256] == expected[mem[6] : mem[6] + 256]
            if a.mem != b.mem or a.cycle != b.cycle or (seed != -3 and not correct_values):
                raise AssertionError(
                    (model.__name__, seed, "memory or cycle mismatch", a.mem == b.mem, correct_values, a.cycle, b.cycle)
                )
            if seed == -3:
                outside_contract[model.__name__] = {
                    "matches_original_memory": a.mem == b.mem,
                    "original_values_match_reference": correct_values,
                }
            fallback = seed < 0
            if b.issued["load"] != a.issued["load"] - (0 if fallback else 1) or (b.target is None) != fallback:
                raise AssertionError((model.__name__, seed, "wrong path or LOAD count"))
            edges[str((b.target, b.child))] += 1
            count += 1
            results["fallback" if fallback else "specialized"] = {
                "cycles": b.cycle,
                "baseline": dict(a.issued),
                "lowered": dict(b.issued),
            }
    return {
        "executions": count,
        "outside_native_adjacency": outside_contract,
        "reached_case_edges": dict(edges),
        "issue": results,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("ssa", type=Path)
    p.add_argument("kernel", type=Path)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--load-price", type=int, default=0)
    p.add_argument("--deterministic-budget", type=float, default=1.0)
    args = p.parse_args()
    ssa = json.loads(args.ssa.read_text())
    image = json.loads(args.kernel.read_text())
    out, receipt = select_and_lower(
        ssa, image["instrs"], load_price=args.load_price, deterministic_budget=args.deterministic_budget
    )
    result = receipt | replay(image["instrs"], out, receipt)
    args.output.mkdir(exist_ok=True, parents=True)
    (args.output / "kernel.json").write_text(json.dumps(image | {"instrs": out}) + "\n")
    (args.output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
