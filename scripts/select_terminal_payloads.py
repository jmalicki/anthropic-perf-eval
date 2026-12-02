"""Select optional terminal scalar payloads using measured scratch pressure.

The objective estimates payload word-cycles in the supplied native calendar.
The compiler rebuilds all selected choices and independently schedules them.
No timing guarantee or exclusion for a different calendar is inferred.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path


@dataclass(frozen=True)
class Site:
    round: int
    group: int
    bias_issue: int
    saved_payload_word_cycles: int


def _reg(operand):
    return operand.get("VReg", {}).get("id")


def discover(scheduler):
    """Read carried leaf-load and bias identity from the source SSA."""
    options = scheduler["run_options"]
    if options.get("deep_pointer_mode") != "window-flow" or options.get("deep_pointer_scalar_payload"):
        return []
    depth = options["forest_height"]
    by_id = {op["id"]: op for op in scheduler["ssa_ops"]}
    users = defaultdict(list)
    packets = defaultdict(list)
    for op in by_id.values():
        for dep in op.get("dep_ids", ()):
            users[dep].append(op)
        info = op.get("source_info") or {}
        if op["opcode"] == "vload" and info.get("phase") == "tree_access" and info.get("tree_depth") == depth:
            packets[info["round"], info["group"]].append(op)

    regs = {r["id"]: r for r in scheduler["vregs"]}
    layout = scheduler["vector_group_lanes"]
    sites = []
    for (round_, group), loads in packets.items():
        if len(loads) != 8:
            continue
        dependencies = {tuple(load["dep_ids"]) for load in loads}
        if len(dependencies) != 1:
            continue
        [deps] = dependencies
        if len(deps) != 1:
            continue
        ptr = by_id[deps[0]]
        if ptr["opcode"] != "multiply_add":
            continue
        bias = [by_id[p] for p in ptr["dep_ids"] if by_id[p]["opcode"] == "vselect"]
        if len(bias) != 1 or (bias[0].get("source_info") or {}).get("round") != round_ - 1:
            continue

        storage = []
        for load in loads:
            rid = int(load["dest"][1:-2])  # native vector name `v<ID>_v`
            packet_lanes = layout.get(str(rid), ())
            dependents = users[load["id"]]
            reg = regs[rid]
            if (
                reg["size_words"] != 8
                or len(packet_lanes) != 8
                or len(dependents) != 1
                or dependents[0]["engine"] != "alu"
                or dependents[0]["opcode"] != "^"
                or packet_lanes[-1] not in {_reg(x) for x in dependents[0]["srcs"]}
            ):
                break
            storage.append(reg)
        if len(storage) != len(loads):
            continue
        # Full reservation for the assembled payload from first write to last
        # current scalar use. The future scheduler may place that use later.
        current = sum(r["size_words"] * (r["interval_end"] - r["interval_start"]) for r in storage)
        packed = 8 * (max(r["interval_end"] for r in storage) - min(r["interval_start"] for r in storage))
        sites.append(Site(round_, group, bias[0]["cycle"], current - packed))
    return sorted(sites, key=lambda s: (s.round, s.group))


def select(sites, deterministic_time=1.0):
    """Optimize shared-bias amortization. The all-window assignment is feasible."""
    eligible = [[site.round, site.group] for site in sites]
    result = {
        "sites": [],
        "eligible_sites": eligible,
        "pending_sites": eligible,
        "projected_saved_word_cycles": None,
        "baseline_fallback": True,
    }
    if not sites:
        return dict(result, status="NO_CANDIDATES", baseline_fallback=False, projected_saved_word_cycles=0)
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    selected = [model.NewBoolVar(f"scalar_{site.round}_{site.group}") for site in sites]
    horizon = 1 + max(site.bias_issue for site in sites)
    first_uses, last_uses = [], []
    for site, use in zip(sites, selected):
        first = model.NewIntVar(0, horizon, "first_if_selected")
        last = model.NewIntVar(0, horizon, "last_if_selected")
        model.Add(first == site.bias_issue).OnlyEnforceIf(use)
        model.Add(first == horizon).OnlyEnforceIf(use.Not())
        model.Add(last == site.bias_issue).OnlyEnforceIf(use)
        model.Add(last == 0).OnlyEnforceIf(use.Not())
        first_uses.append(first)
        last_uses.append(last)
    first = model.NewIntVar(0, horizon, "bias_first_user")
    last = model.NewIntVar(0, horizon, "bias_last_user")
    model.AddMinEquality(first, first_uses)
    model.AddMaxEquality(last, last_uses)
    life = model.NewIntVar(0, horizon, "shared_bias_live_cycles")
    model.AddMaxEquality(life, [0, last - first + 1])
    # The two selected constants reserve at most two vectors over this span
    # with their scalar definition charged the same lifetime conservatively.
    gain = sum(s.saved_payload_word_cycles * use for s, use in zip(sites, selected)) - 17 * life
    model.Maximize((len(sites) + 1) * gain - sum(selected))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    status = solver.Solve(model)
    result["status"] = solver.StatusName(status)
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        result.update(
            sites=[site for site, use in zip(eligible, selected) if solver.Value(use)],
            projected_saved_word_cycles=solver.Value(gain),
            baseline_fallback=False,
        )
    if status == cp_model.OPTIMAL:
        result["pending_sites"] = []
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scheduler", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.resolve() in (args.scheduler.resolve(), args.plan.resolve()):
        parser.error("output must be separate from inputs")
    source = json.loads(args.scheduler.read_text())
    plan = json.loads(args.plan.read_text())
    candidates = discover(source)
    result = select(candidates)
    plan["deep_pointer_scalar_payload"] = result["sites"]
    plan["build_options"]["deep_pointer_scalar_payload"] = result["sites"]
    args.out.write_text(json.dumps(plan, indent=2) + "\n")
    print(json.dumps({"candidates": len(candidates), **result}))


if __name__ == "__main__":
    main()
