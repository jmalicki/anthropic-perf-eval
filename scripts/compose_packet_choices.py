"""Calibrate, propose and measure joint producer/consumer packet plans.

Each phase runs as a separate process so the two OR-Tools runtimes never mix.
"""

import argparse
import hashlib
import json
from pathlib import Path

from solver.emission_plan import expand_plan, plan_document

SEED = Path("docs/studies/stage1-cse-950-plan.json")
CONSUMERS = (4, 6, 15)
RULES = ("affine-packet-address", "pack-xor")
SHAPES = ("two-level", "three-level-4", "three-level-8")


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def build(out, shape, point, save=False):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts, save_kernel_to_json, validate_kernel
    from kernel_build_args import build_kernel_with_args

    seed = json.loads(SEED.read_text())
    access = expand_plan(seed, 16, 32, 10)
    opts = seed["build_options"].copy()
    if shape.startswith("three-level-"):
        opts.update(
            packet_levels=3,
            packet_third_level_groups=int(shape.rsplit("-", 1)[1]),
            pure_cse_classes=None,
            pure_cse_signature=None,
        )
    address, *packs = point
    opts["transform"] = list(opts["transform"])
    if address:
        opts["transform"].append(RULES[0])
        opts["affine_packet_limit"] = address
    if any(packs):
        opts["transform"].append(RULES[1])
        opts["pack_xor_prefix"] = [dict(zip(CONSUMERS, packs)).get(r, 0) for r in range(16)]
    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=access, verbose=False, output_json=str(out / "latest.ssa.json"), **opts
        )
    except scheduler_rs.ScratchBudgetExceeded as err:
        return {"shape": shape, "point": point, "refused": str(err)}
    if stats["budget_exceeded"]:
        return {"shape": shape, "point": point, "refused": "scratch budget exceeded"}
    if not validate_kernel(instrs, 10, 256, 16, 123, values_only=True):
        raise ValueError("simulator validation failed")
    accounted = scored_cycle_counts(instrs, stats, values_only=True)
    counts = {e: sum(len(b.get(e, ())) for b in instrs) for e in ("alu", "valu", "load", "store", "flow")}
    digest = hashlib.sha256(json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    row = {
        "shape": shape,
        "point": point,
        "cycles": accounted["cycles"],
        "scheduled_cycles": accounted["scheduled_cycles"],
        "cycle_format": accounted["cycle_format"],
        "peak": stats["peak_live"],
        "slots": counts,
        "applied": dict(stats["transform_sites"]),
        "digest": digest,
    }
    if save:
        save_kernel_to_json(instrs, out / "winner.kernel.json", 10, 256, 16, 123)
        (out / "latest.ssa.json").replace(out / "winner.ssa.json")
        plan = plan_document(access, 10, build_options=opts)
        for name in (
            "transform",
            "affine_packet_limit",
            "pack_xor_prefix",
            "pure_cse_classes",
            "pure_cse_signature",
            "packet_groups",
            "packet_levels",
            "packet_layout",
            "packet_third_level_groups",
            "raw_root_groups",
            "shallow_packet_groups",
        ):
            if name in opts:
                plan[name] = opts[name]
        write(out / "winner-plan.json", plan)
    return row


def calibrate(out):
    rows = []
    for shape in SHAPES:
        for point in ((0, 0, 0, 0), (1, 0, 0, 0), (32, 0, 0, 0), (0, 32, 0, 0), (0, 0, 32, 0), (0, 0, 0, 32)):
            row = build(out, shape, point)
            rows.append(row)
            print(shape, point, row.get("cycles", row.get("refused")), flush=True)
    write(out / "calibration.json", rows)


def propose(out):
    from ortools.sat.python import cp_model

    rows = json.loads((out / "calibration.json").read_text())
    # Calibrate legal site counts per parent. Estimate scalar-equivalent arithmetic
    # from the actual matched identities; only the address transform adds shared setup.
    # The once-per-shape setup cost is measured with a single affected site.
    cases = []
    for shape in SHAPES:
        base, first, full, *pack = [r for r in rows if r["shape"] == shape]
        if any("cycles" not in r for r in (base, first, full, *pack)):
            continue
        slots = base["slots"]
        start = 8 * slots["valu"] + slots["alu"]
        setup = 8 * first["slots"]["valu"] + first["slots"]["alu"] - start + 16
        load_setup = first["slots"]["load"] - slots["load"]
        caps = [full["applied"].get(RULES[0], 0), *(r["applied"].get(RULES[1], 0) for r in pack)]
        cases.append((shape, start, setup, load_setup, slots, caps))
    proposals = []

    def choose(forced=None, limit=None):
        m = cp_model.CpModel()
        shape_id = m.NewIntVar(0, len(cases) - 1, "shape")
        axes = [m.NewIntVar(0, 32, name) for name in ("address", "pack4", "pack6", "pack15")]
        addr, *pack = axes
        active = m.NewBoolVar("shared offsets")
        m.Add(addr >= 1).OnlyEnforceIf(active)
        m.Add(addr == 0).OnlyEnforceIf(active.Not())
        bound = m.NewIntVar(0, 2000, "pooled engine estimate")
        for idx, (_, start, setup, load_setup, slots, caps) in enumerate(cases):
            present = m.NewBoolVar(f"shape {idx}")
            m.Add(shape_id == idx).OnlyEnforceIf(present)
            m.Add(shape_id != idx).OnlyEnforceIf(present.Not())
            for x, cap in zip(axes, caps):
                domain = sorted({0, cap, *(n for n in (4, 8, 16, 24, 28) if n <= cap)})
                m.AddAllowedAssignments([x], [(n,) for n in domain]).OnlyEnforceIf(present)
            for capacity, demand in (
                (60, start - 16 * addr + setup * active - 8 * sum(pack)),
                (1, slots["flow"] + 3 * addr),
                (2, slots["load"] + load_setup * active),
                (2, slots["store"]),
            ):
                m.Add(capacity * bound >= demand).OnlyEnforceIf(present)
        if forced is not None:
            m.Add(shape_id == forced)
        if limit is not None:
            m.Add(addr <= limit)
        m.Add(addr > 0)
        m.Add(sum(pack) > 0)
        if proposals:
            m.AddForbiddenAssignments([shape_id, *axes], [(i, *v) for i, v, _ in proposals])
        # Prefer more matched sites among equivalent integral estimates.
        m.Minimize(1000000 * bound - 1000 * sum(axes) + 40 * shape_id + pack[-1])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        status = solver.Solve(m)
        if status == cp_model.INFEASIBLE:
            return
        if status != cp_model.OPTIMAL:
            raise RuntimeError(solver.StatusName(status))
        proposals.append((solver.Value(shape_id), [solver.Value(x) for x in axes], solver.Value(bound)))

    for i in range(len(cases)):
        choose(i)
        choose(i, 16)
    for _ in range(10):
        choose()
    write(
        out / "proposals.json",
        [{"shape": cases[i][0], "point": point, "estimate": cost} for i, point, cost in proposals],
    )


def measure(out):
    rows = json.loads((out / "calibration.json").read_text())
    for point in json.loads((out / "proposals.json").read_text()):
        row = build(out, point["shape"], point["point"])
        rows.append(point | row)
        print(row, flush=True)
        write(out / "trials.json", rows)
    winner = min((r for r in rows if "cycles" in r), key=lambda r: (r["cycles"], r["peak"]))
    replay = build(out, winner["shape"], winner["point"], save=True)
    if replay["digest"] != winner["digest"] or replay["cycles"] != winner["cycles"]:
        raise ValueError("winner replay differs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("calibrate", "propose", "measure"))
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    {"calibrate": calibrate, "propose": propose, "measure": measure}[args.phase](args.out)
