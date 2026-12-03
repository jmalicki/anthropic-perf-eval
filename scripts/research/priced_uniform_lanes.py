"""Choose eight independently timed scalar ALU recipes for a uniform vector under issue prices."""

from argparse import ArgumentParser
from collections import Counter
import json
from math import isfinite
from pathlib import Path

from ortools.sat.python import cp_model

from problem import VLEN
from scripts.kernel_lift import CAP
from scripts.research.affine_select_repack import MASK, read_json
from scripts.research.constant_splat_calendar import operations, paired_constants, scalar_op, source_slots
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.priced_port_materialization import checked_layouts, rate, verified_rewrite, write_window
from scripts.research.retiming_price_certificate import Certificate, issue_resources
from verification.packet_layout_frame import validate_straight_line_tape


def scalar_recipe(target, values, destination):
    words = {}
    for word, value in enumerate(values):
        if value is not None and not destination <= word < destination + VLEN:
            words.setdefault(value, word)
    recipe = scalar_op(target, words)
    if recipe:
        return recipe
    for left, x in words.items():
        for right, y in words.items():
            if right < 32:
                if left >> right == target:
                    return ">>", x, y
                if (left << right) & MASK == target:
                    return "<<", x, y
    return None


def jobs(tape, cert):
    checked_layouts(tape)
    code = tape["instrs"]
    validate_straight_line_tape(code)
    history = paired_constants(tape)
    slots = source_slots(tape)
    versions = Versions(code)
    demands, capacities = issue_resources([(e, s) for _, e, s in slots], CAP, cert.project_valu_shift)
    if any(p.resource not in capacities for p in cert.prices):
        raise ValueError("price references a resource outside the selected projection")
    available = [CAP["alu"] - len(b.get("alu", ())) if b else 0 for b in code]
    cost = [
        rate(cert.prices, t, "alu") + (rate(cert.prices, t, "arithmetic lanes") if cert.project_valu_shift else 0)
        for t in range(len(code))
    ]
    clocks = sorted(range(len(code)), key=lambda t: (cost[t], t))
    for idx, site in enumerate(slots):
        original, engine, s = site
        if engine != "valu":
            continue
        dest = s[1]
        target = history[original + 1][dest]
        if target is None or any(v != target for v in history[original + 1][dest : dest + VLEN]):
            continue
        price = sum(n * rate(cert.prices, original, r) for r, n in demands[idx].items())
        windows = [write_window(versions, dest + j, site, len(code)) for j in range(VLEN)]
        if not any(
            available[t] and VLEN * cost[t] < price and any(lo <= t <= hi for lo, hi in windows) for t in clocks
        ):
            continue
        # Within a mask/price class at most VLEN slots can be consumed. Earlier
        # representatives dominate later ones for the secondary issue-time score.
        covered = Counter()
        offers = []
        for tick in clocks:
            mask = tuple(j for j, (lo, hi) in enumerate(windows) if lo <= tick <= hi)
            key = cost[tick], mask
            if not mask or not available[tick] or covered[key] >= len(mask):
                continue
            recipe = scalar_recipe(target, history[tick], dest)
            if recipe:
                offers.append((tick, cost[tick], available[tick], mask, recipe))
                covered[key] += available[tick]
        if offers:
            yield site, price, offers


def choose(tape, cert, budget):
    if not isfinite(budget) or budget <= 0:
        raise ValueError("expected a positive deterministic budget")
    model = cp_model.CpModel()
    packages = list(jobs(tape, cert))
    active = []
    assignments = []
    profit = []
    timing = []
    for i, (_, price, offers) in enumerate(packages):
        use = model.new_bool_var(f"package_{i}")
        active.append(use)
        lanes = [[] for _ in range(VLEN)]
        profit.append(price * use)
        for tick, cost, available, mask, recipe in offers:
            picks = []
            for j in mask:
                pick = model.new_bool_var(f"p{i}_t{tick}_l{j}")
                picks.append(pick)
                lanes[j].append(pick)
                profit.append(-cost * pick)
                timing.append((tick + 1) * (VLEN - j) * pick)
                assignments.append((i, j, tick, recipe, pick))
            model.add(sum(picks) <= available)
        for choices in lanes:
            model.add(sum(choices) == use)
    model.add(sum(active) <= 1)
    unit = len(tape["instrs"]) * VLEN * (VLEN + 1) // 2 + 1
    model.maximize(unit * sum(profit) - sum(timing))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    report = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "candidate_packages": len(packages),
    }
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return tape, report
    chosen = next((i for i, v in enumerate(active) if solver.value(v)), None)
    if chosen is None:
        return tape, report
    tick, _, slot = packages[chosen][0]
    bundles = [{engine: [list(slot) for slot in slots] for engine, slots in row.items()} for row in tape["instrs"]]
    bundles[tick]["valu"].remove(list(slot))
    if not bundles[tick]["valu"] and len(bundles[tick]) > 1:
        del bundles[tick]["valu"]
    by_lane = sorted((j, t, recipe) for i, j, t, recipe, pick in assignments if i == chosen and solver.value(pick))
    for j, t, recipe in by_lane:
        bundles[t].setdefault("alu", []).append([recipe[0], slot[1] + j, *recipe[1:]])
    result = verified_rewrite(tape, bundles, operations(source_slots(tape)))
    report.update(original=packages[chosen][0], lanes=by_lane, saved_price=int(solver.value(sum(profit))))
    return result, report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("prices", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--deterministic-time", type=float, default=2.0)
    args = parser.parse_args()
    tape = read_json(args.kernel)
    result, report = choose(tape, Certificate.from_json(read_json(args.prices)), args.deterministic_time)
    with args.out.open("x") as out:
        json.dump(result, out, separators=(",", ":"))
    print(json.dumps(report | {"parent": instruction_sha(tape), "result": instruction_sha(result)}, indent=2))


if __name__ == "__main__":
    main()
