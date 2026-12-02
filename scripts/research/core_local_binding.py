"""Jointly retime issue and switch arithmetic encodings near a shift-core boundary."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import product
import json
import math
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.kernel_lift import CAP, VLEN, Graph, condense, scratch_edges
from scripts.research.core_guided_retiming import ExtendedHeader, check_frame, lift_tape
from scripts.research.scratch_order_cut import decode, tape_key
from scripts.static_bounds import SHIFTABLE_OPCODES
from verification.memory_alias import KOp, MemLayout

DIRECT_LANE_SKEW = 3


@dataclass(frozen=True)
class Packing:
    atoms: tuple[int, ...]
    slot: tuple
    source: str


@dataclass
class BindingGraph:
    graph: Graph
    packings: list[Packing]


def expand(graph: Graph, local: set[int], site_slots: Iterable, direct: bool) -> BindingGraph:
    """Expose ALU lanes of local VALUs and legal packed spellings of scalar lanes."""
    atoms = []
    unchanged = {}
    locations = {}
    sites_seen = set()
    packings = []
    row_index = Counter()

    def add(tick, engine, slot, reads, writes):
        index = len(atoms)
        atoms.append(KOp(index, tick, engine, tuple(slot), reads, writes))
        return index

    for op in graph.ops:
        row = op.cycle, op.engine
        locations[(*row, row_index[row])] = op.index
        row_index[row] += 1
        if op.cycle in local and op.engine == "valu" and op.slot[0] in SHIFTABLE_OPCODES:
            opcode, *addresses = op.slot
            lanes = []
            for lane in range(VLEN):
                dest, left, right = (addr + lane for addr in addresses)
                lanes.append(add(op.cycle, "alu", (opcode, dest, left, right), [left, right], [dest]))
            packings.append(Packing(tuple(lanes), tuple(op.slot), "incumbent"))
        else:
            unchanged[op.index] = add(op.cycle, op.engine, op.slot, op.reads, op.writes)

    def register(indices, source):
        ids = tuple(sorted(indices, key=lambda i: atoms[i].slot[1]))
        if len(ids) != VLEN or len(set(ids)) != VLEN or ids in sites_seen:
            return
        opcode, *base = atoms[ids[0]].slot
        if opcode not in SHIFTABLE_OPCODES:
            return
        for lane, index in enumerate(ids):
            op = atoms[index]
            if op.engine != "alu" or op.slot != (opcode, *(word + lane for word in base)):
                return
        sites_seen.add(ids)
        packings.append(Packing(ids, atoms[ids[0]].slot, source))

    for rows in site_slots:
        if any(engine != "alu" for _, engine, _ in rows):
            raise ValueError("a witnessed packing must supply source ALU slots")
        if all(tick in local for tick, _, _ in rows):
            register((unchanged[locations[tuple(row)]] for row in rows), "witnessed")

    if direct:
        by_spell = defaultdict(list)
        for i in unchanged.values():
            op = atoms[i]
            if op.engine == "alu" and op.cycle in local:
                by_spell[op.slot].append(i)
        for slot, owners in by_spell.items():
            opcode, *base = slot
            for i in owners:
                other_lanes = []
                for lane in range(1, VLEN):
                    candidates = by_spell.get((opcode, *(word + lane for word in base)), ())
                    nearby = [j for j in candidates if abs(atoms[j].cycle - atoms[i].cycle) <= DIRECT_LANE_SKEW]
                    if not nearby:
                        break
                    other_lanes.append(nearby)
                if len(other_lanes) == VLEN - 1:
                    for rest in product(*other_lanes):
                        register((i, *rest), "direct")

    # Each expanded lane keeps its real reads and write. Retain the source
    # memory graph since these arithmetic alternatives have no memory effects.
    edges, raw = scratch_edges(atoms)
    for (src, dest), lag in graph.memory.items():
        key = unchanged[src], unchanged[dest]
        edges[key] = max(edges.get(key, 0), lag)
    return BindingGraph(Graph(atoms, edges, len(graph.memory), raw, {}), packings)


def core_windows(report, source_ticks, side, radius, other_radius):
    core = next(row["support"] for row in report["rounds"] if row["mode"] == "cut_core")
    ticks = {
        name: Counter(item["source_tick"] for item in core if item["side"] == name) for name in ("earlier", "later")
    }

    def window(name, width):
        tick = ticks[name].most_common(1)[0][0]
        return tick, (max(0, tick - width), min(source_ticks, tick + width + 1))

    center, main = window(side, radius)
    windows = [main]
    if other_radius:
        windows.append(window("earlier" if side == "later" else "later", other_radius)[1])
    return center, sorted(windows)


def schedule(
    binding: BindingGraph,
    local: set[int],
    center: int,
    source_ticks: int,
    horizon: int,
    slack: int,
    seconds: float,
    *,
    require_rebind=False,
    keep_counts=False,
    explain=False,
):
    graph = binding.graph
    groups = condense(graph)
    ticks = [graph.ops[members[0]].cycle for members in groups.members]
    phase = [t - int(horizon < source_ticks and t >= center) for t in ticks]
    lo = [max(0, base - slack) if t in local else base for t, base in zip(ticks, phase, strict=True)]
    hi = [min(horizon - 1, base + slack) if t in local else base for t, base in zip(ticks, phase, strict=True)]
    for i in groups.order:
        for pred, lag in groups.preds[i]:
            lo[i] = max(lo[i], lo[pred] + lag)
    for i in reversed(groups.order):
        for succ, lag in groups.succs[i]:
            hi[i] = min(hi[i], hi[succ] - lag)
    if empty := [i for i, (a, b) in enumerate(zip(lo, hi, strict=True)) if a > b]:
        return None, {"status": "INFEASIBLE", "empty_domain_source_ticks": sorted({ticks[i] for i in empty})}

    model = cp_model.CpModel()
    clocks = []
    for i, (a, b) in enumerate(zip(lo, hi, strict=True)):
        clock = a
        if a != b:
            clock = model.new_int_var(a, b, "")
            model.add_hint(clock, min(b, max(a, phase[i])))
        clocks.append(clock)
    for i, predecessors in enumerate(groups.preds):
        for pred, lag in predecessors:
            if hi[pred] + lag > lo[i]:
                model.add(clocks[pred] + lag <= clocks[i])

    options = defaultdict(list)
    rows = defaultdict(list)
    fixed = Counter()
    emitted = []
    packed = []
    new_packed = []
    original_lanes = {i for p in binding.packings if p.source == "incumbent" for i in p.atoms}
    viable = Counter()

    def select(tick, engine, slot, ids, hint, packing=None):
        lit = model.new_bool_var("")
        model.add_hint(lit, hint)
        rows[engine, tick].append(lit)
        emitted.append((tick, engine, min(ids), slot, lit, packing))
        for i in ids:
            options[i].append(lit)
            clock = clocks[groups.group[i]]
            model.add(clock == tick).only_enforce_if(lit)
        return lit

    for packing in binding.packings:
        members = [groups.group[i] for i in packing.atoms]
        first, last = max(lo[i] for i in members), min(hi[i] for i in members)
        if first > last:
            continue
        viable[packing.source] += 1
        for tick in range(first, last + 1):
            incumbent = packing.source == "incumbent"
            hint = incumbent and all(phase[i] == tick for i in members)
            bit = select(tick, "valu", packing.slot, packing.atoms, hint, packing)
            packed.append(bit)
            if not incumbent:
                new_packed.append(bit)

    for op in graph.ops:
        i, group = op.index, groups.group[op.index]
        first, last = lo[group], hi[group]
        if first == last and not options[i]:
            fixed[op.engine, first] += 1
            emitted.append((first, op.engine, i, op.slot, None, None))
            continue
        for tick in range(first, last + 1):
            select(tick, op.engine, op.slot, (i,), tick == phase[group] and i not in original_lanes)
        model.add_exactly_one(options[i])

    if require_rebind:
        model.add_bool_or(new_packed)
    if keep_counts:
        model.add(sum(packed) == sum(p.source == "incumbent" for p in binding.packings))

    guards = {}
    for (engine, tick), bits in rows.items():
        remaining = CAP[engine] - fixed[engine, tick]
        if len(bits) > remaining:
            capacity = model.add(sum(bits) <= remaining)
            if explain:
                if engine not in guards:
                    guards[engine] = model.new_bool_var(engine)
                    model.add_assumption(guards[engine])
                capacity.only_enforce_if(guards[engine])
    if any(count > CAP[engine] for (engine, _), count in fixed.items()):
        return None, {"status": "INFEASIBLE", "fixed_overflow": True}

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = 1 if explain else 8
    status = solver.solve(model)
    report = {
        "status": solver.status_name(status),
        "seconds": solver.wall_time,
        "variables": len(model.proto.variables),
        "constraints": len(model.proto.constraints),
        "viable_packings": dict(viable),
        "movable_groups": sum(a != b for a, b in zip(lo, hi)),
    }
    if status == cp_model.MODEL_INVALID:
        raise RuntimeError(solver.solution_info())
    if status == cp_model.INFEASIBLE and explain:
        core = set(solver.sufficient_assumptions_for_infeasibility())
        support = [engine for engine, lit in guards.items() if lit.index in core]
        report["capacity_core"] = support

        def replay(engines):
            replay_model = model.clone()
            replay_model.clear_assumptions()
            for engine, lit in guards.items():
                gate = replay_model.get_bool_var_from_proto_index(lit.index)
                replay_model.add(gate == (engine in engines))
            replay_solver = cp_model.CpSolver()
            replay_solver.parameters.max_time_in_seconds = seconds
            replay_solver.parameters.num_workers = 8
            return replay_solver.status_name(replay_solver.solve(replay_model))

        report["capacity_core_only"] = replay(set(support))
        report["capacity_core_deletions"] = {engine: replay(set(support) - {engine}) for engine in support}
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return None, report

    issue = [clocks[i] if isinstance(clocks[i], int) else solver.value(clocks[i]) for i in groups.group]
    if any(issue[dest] < issue[src] + lag for (src, dest), lag in graph.edges.items()):
        raise RuntimeError("schedule violates source instruction dependencies")
    code = [{} for _ in range(horizon)]
    chosen = []
    for tick, engine, _, slot, lit, packing in sorted(emitted, key=lambda element: element[:3]):
        if lit is None or solver.boolean_value(lit):
            code[tick].setdefault(engine, []).append(list(slot))
            if packing is not None:
                chosen.append((tick, packing))
    report["new_packings"] = [
        {"tick": t, "slot": p.slot, "source": p.source, "original_ticks": [graph.ops[i].cycle for i in p.atoms]}
        for t, p in chosen
        if p.source != "incumbent"
    ]
    kept = {packing for _, packing in chosen}
    lowerings = [
        {"slot": p.slot, "source_tick": graph.ops[p.atoms[0]].cycle, "scalar_ticks": [issue[i] for i in p.atoms]}
        for p in binding.packings
        if p.source == "incumbent" and p not in kept
    ]
    report["lowered_packs"] = len(lowerings)
    report["lowerings"] = lowerings
    decode(code, split_binary=False)
    return code, report


def counters(code):
    ops = decode(code, split_binary=False)
    issues = Counter(op.engine for op in ops)
    return dict(issues) | {
        "arith_lanes": issues["alu"] + VLEN * issues["valu"],
        "scratch_words": 1 + max(w for op in ops for w in (*op.reads, *op.writes)),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("--cut-report", type=Path, required=True)
    p.add_argument("--site-report", type=Path)
    p.add_argument("--header", type=int, choices=(7, 8), required=True)
    p.add_argument("--horizon", type=int, required=True)
    p.add_argument("--side", choices=("earlier", "later"), default="later")
    p.add_argument("--radius", type=int, default=16)
    p.add_argument("--other-radius", type=int, default=0)
    p.add_argument("--slack", type=int, default=8)
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--direct", action="store_true")
    p.add_argument("--explain", action="store_true")
    p.add_argument("--require-rebind", action="store_true")
    p.add_argument("--keep-counts", action="store_true")
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--out", type=Path)
    args = p.parse_args()

    kernel = json.loads(args.kernel.read_bytes())
    code = kernel["instrs"]
    digest = tape_key(code)
    cut = json.loads(args.cut_report.read_bytes())
    if digest != cut["tape_sha256"] or cut["header_words"] != [args.header]:
        raise ValueError("cut report must refer to this tape and header")
    if (
        not len(code) - 1 <= args.horizon <= len(code)
        or min(args.radius, args.other_radius, args.slack) < 0
        or args.seconds <= 0
        or not math.isfinite(args.seconds)
    ):
        p.error("expected nonnegative windows, a positive solve limit and the source horizon or one fewer")
    if "relaxed_scratch" in kernel:
        raise ValueError("expected physical scratch addresses")
    center, windows = core_windows(cut, len(code), args.side, args.radius, args.other_radius)
    local = {tick for a, b in windows for tick in range(a, b)}
    sites = []
    if args.site_report:
        data = json.loads(args.site_report.read_bytes())
        if "headers" in data:
            record = data["headers"][str(args.header)]
            if record["tape_sha256"] != digest:
                raise ValueError("witnessed sites must refer to this tape")
            sites = [site["control_slots"] for site in record["sites"]]
        else:
            if data["header"] != args.header:
                raise ValueError("witnessed sites must refer to the selected header")
            sites = [site["control_slots"] for row in data["audit"].values() for site in row["matched_vector_sites"]]
    meta = MemLayout.from_metadata(kernel)
    layout = meta if args.header == 7 else ExtendedHeader(meta.forest_height, meta.batch_size, meta.rounds)
    binding = expand(lift_tape(code, [layout]), local, sites, args.direct)
    candidate, result = schedule(
        binding,
        local,
        center,
        len(code),
        args.horizon,
        args.slack,
        args.seconds,
        require_rebind=args.require_rebind,
        keep_counts=args.keep_counts,
        explain=args.explain,
    )
    report = {
        "tape_sha256": digest,
        "header": args.header,
        "horizon": args.horizon,
        "phase_tick": center,
        "source_windows": windows,
        "shift_slack": args.slack,
        "source_counts": counters(code),
        "packings": dict(Counter(pack.source for pack in binding.packings)),
        **result,
    }
    if candidate is not None:
        report["candidate_sha256"] = tape_key(candidate)
        report["frame_replay"] = check_frame(candidate, layout, [123, 9241])
        report["candidate_counts"] = counters(candidate)
        if args.out:
            args.out.write_text(json.dumps(kernel | {"instrs": candidate}, separators=(",", ":")) + "\n")
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return int(candidate is None)


if __name__ == "__main__":
    raise SystemExit(main())
