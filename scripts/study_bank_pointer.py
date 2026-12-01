"""Measure three-level packet-bank and deep-pointer coverage on the 935-cycle plan."""

import argparse
import hashlib
import json
import random
from dataclasses import asdict, dataclass
from pathlib import Path

from scripts.compose_packet_choices import write
from solver.emission_plan import expand_plan

SEED = Path("docs/studies/stage1-packet-935-plan.json")
BANK = "packet-grandchild-bank"
ENGINES = ("alu", "valu", "load", "store", "flow")


@dataclass(frozen=True)
class Trial:
    third_level_groups: int
    bank_limit: int = 0
    pointer_mode: str = "off"
    pointer_limit: int = 0
    pointer_start: int | None = None
    unsigned_cse: bool = False


def trial_options(options, trial):
    opts = options.copy()
    old_shape = options.get("packet_third_level_groups") if options.get("packet_levels") == 3 else 0
    if old_shape is None:
        old_shape = options["packet_groups"]
    opts.update(packet_levels=3 if trial.third_level_groups else 2,
                packet_third_level_groups=trial.third_level_groups or None)
    transforms = [rule for rule in (options.get("transform") or []) if rule != BANK]
    if trial.bank_limit:
        transforms.append(BANK)
    opts.update(transform=transforms or None, packet_grandchild_bank_limit=trial.bank_limit or None)
    prefix = None
    if trial.pointer_limit:
        prefix = [trial.pointer_limit if trial.pointer_start in (None, r) else 0
                  for r in range(16)]
    opts.update(deep_pointer_mode=trial.pointer_mode, deep_pointer_prefix=prefix)
    old_pointer = (options.get("deep_pointer_mode") or "off"), options.get("deep_pointer_prefix")
    changed_graph = (old_shape != trial.third_level_groups
                     or options.get("packet_levels", 2) != opts["packet_levels"]
                     or old_pointer != (trial.pointer_mode, prefix)
                     or transforms != list(options.get("transform") or ()))
    if changed_graph or trial.unsigned_cse:
        opts.update(pure_cse_classes=None, pure_cse_signature=None)
        if opts.get("address_forms"):
            opts["address_forms"] = None
    if changed_graph and "packet_address_reuse_prefix" in opts:
        opts["packet_address_reuse_prefix"] = None
        if "packet_address_flow_bias" in opts:
            opts["packet_address_flow_bias"] = False
    return opts


def plan_for(trial):
    plan = json.loads(SEED.read_text())
    opts = trial_options(plan["build_options"], trial)
    plan["build_options"] = opts
    for name, value in opts.items():
        if name in plan or name in ("packet_grandchild_bank_limit", "deep_pointer_mode", "deep_pointer_prefix"):
            plan[name] = value
    return plan


def simulator_check(instrs):
    import problem
    from upstream.tests import frozen_problem

    cycles = set()
    for model in (problem, frozen_problem):
        for seed in (123, 9241):
            random.seed(seed)
            forest = model.Tree.generate(10)
            inputs = model.Input.generate(forest, 256, 16)
            mem = model.build_mem_image(forest, inputs)
            machine = model.Machine(mem, instrs, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
            machine.enable_pause = False
            machine.enable_debug = False
            machine.run()
            expected = list(model.reference_kernel2(mem))[-1]
            indices, values = expected[5:7]
            if machine.mem[:indices] != expected[:indices] or machine.mem[values:] != expected[values:]:
                raise ValueError(f"{model.__name__}, seed {seed}: visible memory differs")
            cycles.add(machine.cycle)
    if len(cycles) != 1:
        raise ValueError(f"simulators differ in cycle counts: {sorted(cycles)}")
    return cycles.pop()


def measure(out, plan, save=None, *, report_pointer_start_prefix=False):
    import scheduler_rs
    from generate_ssa_kernel import check_executed_cycles, cycle_counts, save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.emission_structure import choice_floor, emission_counts

    access = expand_plan(plan, 16, 32, 10)
    options = plan["build_options"]
    ssa_path = out / "latest.ssa.json"
    try:
        instrs, stats = build_kernel_with_args(emission_plan=access, verbose=False,
                                               output_json=str(ssa_path), **options)
    except scheduler_rs.ScratchBudgetExceeded as err:
        return {"refused": str(err)}
    if stats["budget_exceeded"]:
        return {"refused": "scratch budget exceeded"}
    try:
        cycles = simulator_check(instrs)
    except (AssertionError, IndexError, ValueError) as err:
        return {"invalid": repr(err), "applied": dict(stats["transform_sites"])}

    counts = emission_counts(json.loads(ssa_path.read_text()))
    floor = choice_floor(counts)
    slots = {engine: sum(len(bundle.get(engine, ())) for bundle in instrs) for engine in ENGINES}
    digest = hashlib.sha256(json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    accounted = cycle_counts(instrs, stats["cycles"], pause_bundles=stats.get("pause_bundles", 2), pause_ops=stats.get("pause_ops"))
    check_executed_cycles(cycles, instrs, "the local and upstream simulators")
    # Cycle format 2 (scripts/cycle_metric.py): "cycles" is the executed simulator count; rows
    # saved before the format held the schedule length under "schedule".
    row = dict(cycles=cycles, scheduled_cycles=accounted["scheduled_cycles"], cycle_format=accounted["cycle_format"], peak=stats["peak_live"], slots=slots,
               arithmetic_equivalents=slots["valu"] + slots["alu"] / 8,
               capacity_floor=floor["cycles"], floor_binding=floor["binding"],
               applied=dict(stats["transform_sites"]), digest=digest)
    if (options.get("deep_pointer_mode") or "off") != "off":
        for key in ("available", "selected"):
            counts = stats[f"deep_pointer_{key}"]
            row[f"pointer_{key}"] = {str(r): count for r, count in enumerate(counts) if count}
    if report_pointer_start_prefix:
        row["pointer_start_prefix"] = stats["deep_pointer_start_prefix"]
    if save:
        save_kernel_to_json(instrs, out / f"{save}.kernel.json", 10, 256, 16, 123)
        ssa_path.replace(out / f"{save}.ssa.json")
        write(out / f"{save}-plan.json", plan)
    return row


def trial_rank(row):
    return row["cycles"], row["peak"]


def run(out, phase, modes):
    rows_path = out / "trials.json"
    rows = json.loads(rows_path.read_text()) if rows_path.exists() else []
    measured = {Trial(*(row[name] for name in Trial.__dataclass_fields__)): row for row in rows}

    def record(trial, save=None):
        row = measured.get(trial)
        if row is None or save:
            replay = asdict(trial) | measure(out, plan_for(trial), save)
            if row is not None and replay != row:
                raise ValueError(f"replay differs for {trial}")
            row = replay
            measured[trial] = row
            write(rows_path, list(measured.values()))
            print(row, flush=True)
        return row

    shapes = (0, 4, 8) if phase == "flow" else (0, 4, 8, 16, 32)
    for groups in shapes:
        record(Trial(groups), save="incumbent" if groups == 0 else None)
        if phase == "control":
            continue
        if groups == 0:
            record(Trial(0, unsigned_cse=True))
        if phase == "flow":
            if groups == 0:
                record(Trial(0, pointer_mode="window-flow", pointer_limit=16, pointer_start=9, unsigned_cse=True))
            pointer = []
            for limit in (8, 16, 24, 32):
                trial = Trial(groups, pointer_mode="window-flow", pointer_limit=limit,
                              pointer_start=8, unsigned_cse=groups == 0)
                row = record(trial)
                if "cycles" in row and row.get("pointer_selected"):
                    pointer.append((limit, row))
            if groups and pointer:
                fastest = min(pointer, key=lambda item: trial_rank(item[1]))[0]
                for bank_limit in (1, groups - 1, groups):
                    record(Trial(groups, bank_limit))
                    for limit in sorted({16, fastest}):
                        record(Trial(groups, bank_limit, "window-flow", limit, 8))
            if groups == 4:
                record(Trial(groups, pointer_mode="window-flow", pointer_limit=16, pointer_start=9))
                record(Trial(groups, groups, "window-flow", 16, 9))
            continue
        bank = []
        if groups:
            for limit in sorted({1, groups // 2, groups - 1, groups, 64}):
                bank.append((limit, record(Trial(groups, bank_limit=limit))))
        pointer = []
        for mode in modes:
            for limit in (1, 8, 16, 32):
                trial = Trial(groups, pointer_mode=mode, pointer_limit=limit, unsigned_cse=groups == 0)
                pointer.append((trial, record(trial)))
            available = pointer[-1][1].get("pointer_available", {})
            if len(available) > 1:
                for start, count in available.items():
                    trial = Trial(groups, pointer_mode=mode, pointer_limit=count, pointer_start=int(start),
                                  unsigned_cse=groups == 0)
                    pointer.append((trial, record(trial)))
        if phase == "joint" and groups:
            # Keep the best measured partial point, the most extensive valid point,
            # and any first available point needed to expose setup in the pair.
            bank_active = [(n, row) for n, row in bank
                           if row.get("applied", {}).get(BANK) and "cycles" in row]
            if bank_active:
                full = max(bank_active, key=lambda item: item[1]["applied"][BANK])[0]
                fastest = min(bank_active, key=lambda item: trial_rank(item[1]))[0]
                bank_samples = {bank_active[0][0], full, fastest}
                for mode in modes:
                    active = [(trial, row) for trial, row in pointer
                              if trial.pointer_mode == mode and "cycles" in row
                              and row.get("pointer_selected")]
                    if active:
                        full = max(active, key=lambda item: sum(item[1]["pointer_selected"].values()))[0]
                        fastest = min(active, key=lambda item: trial_rank(item[1]))[0]
                        pointer_samples = list(dict.fromkeys((active[0][0], full, fastest)))
                        for bank_limit in sorted(bank_samples):
                            for trial in pointer_samples:
                                record(Trial(groups, bank_limit, mode, trial.pointer_limit, trial.pointer_start))
    valid = [trial for trial, row in measured.items() if "cycles" in row]
    incumbent = Trial(0)
    winner = min(valid, key=lambda trial: (measured[trial]["cycles"], trial != incumbent, measured[trial]["peak"]))
    record(winner, save="winner")
    if phase == "control":
        return
    by_family = {"best-bank": [], "best-pointer": [], "best-joint": []}
    for trial in valid:
        row = measured[trial]
        bank_applied = row["applied"].get(BANK)
        pointer_applied = row.get("pointer_selected")
        if bank_applied and pointer_applied:
            by_family["best-joint"].append(trial)
        elif bank_applied and trial.pointer_limit == 0:
            by_family["best-bank"].append(trial)
        elif pointer_applied and trial.bank_limit == 0:
            by_family["best-pointer"].append(trial)
    for label, candidates in by_family.items():
        if candidates:
            best = min(candidates, key=lambda trial: trial_rank(measured[trial]))
            record(best, save=label)
            record(Trial(best.third_level_groups, unsigned_cse=best.unsigned_cse), save=f"{label}-control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("control", "single", "joint", "flow", "replay"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--pointer-mode", action="append", default=[])
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    if bool(args.plan) != (args.phase == "replay"):
        parser.error("--plan is required for replay and used only for replay")
    args.out.mkdir(exist_ok=True, parents=True)
    if args.phase == "replay":
        row = measure(args.out, json.loads(args.plan.read_text()), save="replay")
        print(row)
        if "cycles" not in row:
            raise SystemExit(1)
    else:
        run(args.out, args.phase, args.pointer_mode or ["window"])
