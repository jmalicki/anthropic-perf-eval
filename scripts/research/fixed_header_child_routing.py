"""Build matched packed/child-first header arms and select verified disjoint physical regions."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem


@dataclass
class Patch:
    group: tuple
    left: int
    right: int
    bundles: list

    @property
    def extra(self):
        return len(self.bundles) - (self.right - self.left + 1)


def solve_subset(options, budget):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    chosen = [model.NewBoolVar(f"region{i}") for i in range(len(options))]
    for i, a in enumerate(options):
        for j, b in enumerate(options[:i]):
            if a.left <= b.right and b.left <= a.right:
                model.Add(chosen[i] + chosen[j] <= 1)
    model.Add(sum(x * p.extra for x, p in zip(chosen, options)) <= budget)
    model.Maximize(sum(chosen))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    if solver.Solve(model) != cp_model.OPTIMAL:
        raise ValueError("unresolved physical coverage")
    return [p for x, p in zip(chosen, options) if solver.Value(x)]


def checked_patches(cal, graph):
    from solver.count_bounds.child_arm_layouts import discover
    from solver.count_bounds.packet_half_select import Unresolved, materialize, region, schedule_parents
    from solver.count_bounds.packet_readout import readout_calendar

    result = []
    for site in discover(graph):
        try:
            matched = region(cal, site)
            pt = schedule_parents(cal, matched, allow_insert=True)
            readout = readout_calendar(cal, matched, pt)
            code = materialize(cal, matched, pt, readout)
        except Unresolved:
            continue
        left = min(key[0] for key in matched.gathers)
        right = max(key[0] for lane in range(8) for key, _, _ in cal.uses[matched.selector, lane])
        tail = len(cal.tape) - 1 - right
        if code[:left] != cal.tape[:left] or code[len(code) - tail :] != cal.tape[right + 1 :]:
            raise ValueError("splice escapes local interval")
        result.append(Patch((site.round, site.group), left, right, code[left : len(code) - tail]))
    return result


def measured(tape, header):
    model = frozen_problem if header == 7 else problem
    samples = []
    for seed in (1, 7, 123, 9241):
        random.seed(seed)
        tree = model.Tree.generate(10)
        inputs = model.Input.generate(tree, 256, 16)
        image = model.build_mem_image(tree, inputs)
        machine = model.Machine(image.copy(), tape, model.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        expected = list(model.reference_kernel2(image.copy()))[-1]
        if machine.mem[: image[5]] != expected[: image[5]] or machine.mem[image[6] :] != expected[image[6] :]:
            raise ValueError("ABI frame or values differ")
        samples.append(machine.cycle)
    return samples


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("build", "refine"))
    p.add_argument("out", type=Path)
    p.add_argument("--budgets", nargs="+", type=int, default=(0, 2, 4))
    args = p.parse_args()
    report = {}
    for header in (7, 8):
        for form in ("packed", "child-first"):
            folder = args.out / f"{header}-{form}"
            folder.mkdir(parents=True, exist_ok=True)
            if args.mode == "build":
                from scripts.research.dual_header_deep import build

                path = Path("docs/studies/stage1-portable-address-902-plan.json")
                plan = json.loads(path.read_text())
                plan["build_options"]["packet_layout"] = form
                tape, stats, _ = build(folder, plan, header)
                report[f"{header}-{form}"] = {
                    "samples": measured(tape, header),
                    "peak": stats["peak_live"],
                    "transforms": dict(stats["transform_sites"]),
                }
            elif form == "child-first":
                from solver.count_bounds.packet_half_select import Calendar
                from verification.packet_layout_frame import compare

                source = json.loads((folder / f"{header}.kernel.json").read_text())
                graph = json.loads((folder / f"{header}.ssa.json").read_text())
                tape = source["instrs"]
                choices = checked_patches(Calendar(graph, tape), graph)
                for budget in args.budgets:
                    selected = solve_subset(choices, budget)
                    code = list(tape)
                    for patch in sorted(selected, key=lambda r: -r.left):
                        code[patch.left : patch.right + 1] = patch.bundles
                    if compare(tape, code) != "PROVED":
                        raise ValueError("combined full-memory proof unresolved")
                    report[f"{header}-{budget}"] = {
                        "samples": measured(code, header),
                        "groups": [p.group for p in selected],
                    }
                    (folder / f"combined-{budget}.kernel.json").write_text(
                        json.dumps(source | {"instrs": code})
                    )
    (args.out / f"{args.mode}.json").write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
