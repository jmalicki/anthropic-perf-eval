"""Materialize physical arithmetic results in available LOAD/FLOW slots under integer prices."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP
from scripts.research.affine_select_repack import (
    MASK,
    affine_terms,
    issue,
    layouts,
    phased_slots,
    read_json,
)
from scripts.research.constant_splat_calendar import operations, paired_constants, scalar_op, source_slots
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.retiming_price_certificate import Certificate, Price, issue_resources
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def rate(prices, tick, engine):
    return sum(p.weight for p in prices if p.resource == engine and p.start <= tick < p.stop)


def intersect_key(left, right):
    # A shared add_imm may translate both intercepts by the same word offset.
    return left[1], right[1], (left[0] - right[0]) & MASK


def write_window(versions, word, owner, horizon):
    tick = owner[0]
    history, offset = versions.neighbors(word, tick)
    previous = history[offset - 1] if offset else None
    lower = max([previous[0] + 1 if previous else 0, *(reader[0] for reader in versions.readers[word, previous])])
    upper = min(
        [
            history[offset + 1][0] - 1 if offset + 1 < len(history) else horizon - 1,
            *(reader[0] - 1 for reader in versions.readers[word, owner]),
        ]
    )
    return lower, upper


def symbolic_rows(tape, ops, free_flow):
    """Return per-layout result expressions and scratch at free FLOW slots."""
    times = [op.cycle for op in ops]
    pairs = []
    for layout in checked_layouts(tape):
        terms = AliasTerms()
        form = affine_terms(terms)
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        results = {}
        available = {}
        calendar = dict(phased_slots(ops, times))
        for tick in range(len(tape["instrs"])):
            row = calendar.get(tick, ())
            if tick in free_flow:
                available[tick] = [form(term) for term in scratch]
            issue(terms, memory, scratch, row)
            for op in row:
                if op.engine in ("alu", "valu"):
                    results[op.index] = [form(scratch[w]) for w in op.writes]
        pairs.append((results, available))
    return pairs


@dataclass(frozen=True)
class Offer:
    tick: int
    engine: str
    slot: tuple


def collect(tape):
    validate_straight_line_tape(tape["instrs"])
    slots = source_slots(tape)
    ops = operations(slots)
    versions = Versions(tape["instrs"])
    free = {e: [i for i, b in enumerate(tape["instrs"]) if b and len(b.get(e, ())) < CAP[e]] for e in ("flow", "load")}
    (left, ls), (right, rs) = symbolic_rows(tape, ops, free["flow"])
    banks = {}
    for tick in ls:
        by_form = defaultdict(list)
        for word, (a, b) in enumerate(zip(ls[tick], rs[tick], strict=True)):
            by_form[intersect_key(a, b)].append((word, a[0]))
        banks[tick] = by_form
    packages = {}
    for op in ops:
        if op.index not in left:
            continue
        owner = slots[op.index]
        lanes = []
        for w, a, b in zip(op.writes, left[op.index], right[op.index], strict=True):
            low, high = write_window(versions, w, owner, len(tape["instrs"]))
            offers = []
            if not a[1] and not b[1] and a[0] == b[0]:
                offers.extend(Offer(t, "load", ("const", w, a[0])) for t in free["load"] if low <= t <= high)
            key = intersect_key(a, b)
            for t, by_form in banks.items():
                if not low <= t <= high:
                    continue
                for base, intercept in by_form.get(key, ()):
                    history, i = versions.neighbors(base, t)
                    if i and history[i - 1] == owner:
                        continue
                    offers.append(Offer(t, "flow", ("add_imm", w, base, (a[0] - intercept) & MASK)))
                    break
            if not offers:
                break
            lanes.append(offers)
        if len(lanes) == len(op.writes):
            packages[op.index] = lanes
    return ops, slots, versions, packages


def checked_layouts(tape):
    pair = layouts(tape, require_complete=True)
    if "n_nodes" in tape and (type(tape["n_nodes"]) is not int or tape["n_nodes"] != pair[0].n_nodes):
        raise ValueError("n_nodes disagrees with forest_height")
    return pair


def memory_trace(ops, terms, layout):
    memory = _WrittenMemory(terms, layout.header())
    scratch = [terms.const(0)] * SCRATCH_SIZE
    loads = []
    for tick, row in phased_slots(ops, [op.cycle for op in ops]):
        for op in row:
            if op.engine == "load" and op.slot[0] != "const":
                base = scratch[op.reads[0]]
                width = VLEN if op.slot[0] == "vload" else 1
                loads.append((tick, width, base))
        issue(terms, memory, scratch, row)
    return loads, {address: memory.load(terms.const(address)) for address in memory.written}


def verified_rewrite(source, bundles, original):
    validate_straight_line_tape(bundles)
    result = source | {"instrs": bundles}
    actual = operations(source_slots(result))
    for layout in checked_layouts(source):
        terms = AliasTerms()
        if memory_trace(original, terms, layout) != memory_trace(actual, terms, layout):
            raise ValueError("memory read addresses, final values or write footprint differ")
    if "physical_postpass" in result and instruction_sha(source) != instruction_sha(result):
        result.pop("physical_postpass")
    return result


def select(tape, prices, budget, *, project_valu_shift=True):
    if not math.isfinite(budget) or budget <= 0:
        raise ValueError("expected positive deterministic budget")
    ops, slots, versions, packages = collect(tape)
    demands, capacities = issue_resources([(op.engine, op.slot) for op in ops], CAP, project_valu_shift)
    if any(price.resource not in capacities for price in prices):
        raise ValueError("price references a resource outside this issue projection")
    index = {site: i for i, site in enumerate(slots)}
    model = cp_model.CpModel()
    use = {}
    writes = {}
    choices = []
    demand = defaultdict(list)
    value = []
    # Each saved lane needs one newly occupied issue. This bound gives strict
    # lexicographic priority to the price improvement over total saved lanes.
    scale = 1 + sum(CAP[e] - len(b.get(e, ())) for b in tape["instrs"] for e in ("load", "flow"))
    for i, lanes in packages.items():
        op = ops[i]
        use[i] = model.new_bool_var(f"replace_{i}")
        removed_price = sum(count * rate(prices, op.cycle, resource) for resource, count in demands[i].items())
        value.append((scale * removed_price + len(lanes)) * use[i])
        for w, offers in zip(op.writes, lanes, strict=True):
            times = []
            for n, offer in enumerate(offers):
                pick = model.new_bool_var(f"offer_{i}_{w}_{n}")
                times.append((pick, offer.tick))
                choices.append((pick, offer))
                demand[offer.tick, offer.engine].append(pick)
                value.append(-scale * rate(prices, offer.tick, offer.engine) * pick)
            model.add(sum(p for p, _ in times) == use[i])
            writes[i, w] = op.cycle * (1 - use[i]) + sum(p * t for p, t in times)

    def write_time(site, w):
        return writes.get((index[site], w), site[0])

    # Preserve every write order even when both adjacent writers are replaced.
    for w, history in versions.writes.items():
        for a, b in zip(history, history[1:]):
            if index[a] in use or index[b] in use:
                model.add(write_time(a, w) < write_time(b, w))
    # Protect the reaching version of each newly introduced scratch read.
    for pick, offer in choices:
        if offer.engine != "flow":
            continue
        w = offer.slot[2]
        history, j = versions.neighbors(w, offer.tick)
        if j and index[history[j - 1]] in use:
            model.add(write_time(history[j - 1], w) < offer.tick).only_enforce_if(pick)
        if j < len(history) and index[history[j]] in use:
            model.add(write_time(history[j], w) >= offer.tick).only_enforce_if(pick)
    for (tick, e), jobs in demand.items():
        model.add(sum(jobs) <= CAP[e] - len(tape["instrs"][tick].get(e, ())))
    model.maximize(sum(value))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise ValueError(
            f"no incumbent at {solver.response_proto.deterministic_time} deterministic units: {solver.status_name(status)}"
        )
    removed = {i for i, chosen in use.items() if solver.value(chosen)}
    bundles = [{} for _ in tape["instrs"]]
    for op in ops:
        if op.index not in removed:
            bundles[op.cycle].setdefault(op.engine, []).append(op.slot)
    added = [offer for p, offer in choices if solver.value(p)]
    for offer in added:
        bundles[offer.tick].setdefault(offer.engine, []).append(list(offer.slot))
    for i, b in enumerate(bundles):
        if not b and tape["instrs"][i]:
            b["alu"] = []
    output = verified_rewrite(tape, bundles, ops)
    report = {
        "candidate_packages": len(packages),
        "removed_issues": len(removed),
        "saved_arithmetic_lanes": sum(len(ops[i].writes) for i in removed),
        "added_issues": dict(Counter(a.engine for a in added)),
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "objective": solver.objective_value,
        "objective_bound": solver.best_objective_bound,
    }
    return output, report


def early_uniform(tape, prices):
    """Price one scalar synthesis followed by a broadcast into its original bank."""
    checked_layouts(tape)
    cutoff = min((p.start for p in prices if p.resource == "arithmetic lanes" and p.weight), default=0)
    rows = source_slots(tape)
    ops = operations(rows)
    constants = paired_constants(tape)
    versions = Versions(tape["instrs"])
    candidates = []
    for old in rows:
        tick, e, slot = old
        if e != "valu" or not rate(prices, tick, "arithmetic lanes"):
            continue
        target = slot[1]
        values = constants[tick + 1][target : target + VLEN]
        if values[0] is None or len(set(values)) != 1:
            continue
        for start in range(min(cutoff - 1, tick - 1)):
            finish = start + 1
            if (
                not tape["instrs"][start]
                or not tape["instrs"][finish]
                or len(tape["instrs"][start].get("alu", ())) >= CAP["alu"]
                or len(tape["instrs"][finish].get("valu", ())) >= CAP["valu"]
            ):
                continue
            if any(
                versions.writes[w][0] != old or any(r[0] > start for r in versions.readers[w, None])
                for w in range(target, target + VLEN)
            ):
                continue
            bank = {}
            for a, v in enumerate(constants[start]):
                if v is not None:
                    bank.setdefault(v, a)
            expr = scalar_op(values[0], bank)
            if expr is not None:
                candidates.append((-rate(prices, tick, "arithmetic lanes"), old, start, expr))
    for _, old, start, expr in sorted(candidates):
        tick, e, slot = old
        target = slot[1]
        bundles = [{en: [list(s) for s in ss] for en, ss in b.items()} for b in tape["instrs"]]
        bundles[tick][e].remove(list(slot))
        bundles[start].setdefault("alu", []).append([expr[0], target, *expr[1:]])
        bundles[start + 1].setdefault("valu", []).append(["vbroadcast", target, target])
        output = verified_rewrite(tape, bundles, ops)
        return output, {"original": old, "scalar_tick": start, "broadcast_tick": start + 1}
    return tape, None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument("prices", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--deterministic-time", type=float, default=2.0)
    ap.add_argument("--early-uniform", action="store_true")
    args = ap.parse_args()
    tape = read_json(args.kernel)
    raw = read_json(args.prices)
    cert = Certificate(
        raw["horizon"],
        raw["earlier"],
        raw["later"],
        tuple(Price(**p) for p in raw["prices"]),
        raw.get("project_valu_shift", False),
    )
    result, report = select(tape, cert.prices, args.deterministic_time, project_valu_shift=cert.project_valu_shift)
    if args.early_uniform:
        result, report["early_uniform"] = early_uniform(result, cert.prices)
    report["parent_instruction_sha256"] = instruction_sha(tape)
    report["result_instruction_sha256"] = instruction_sha(result)
    if report["result_instruction_sha256"] != report["parent_instruction_sha256"] and "physical_postpass" in tape:
        report["parent_physical_postpass"] = tape["physical_postpass"]
    with args.out.open("x") as f:
        json.dump(result, f, separators=(",", ":"))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
