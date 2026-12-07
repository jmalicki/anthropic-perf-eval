"""Screen two deferred-bit raw-tree gathers on the exact pinned 881 tape."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path

from scripts.kernel_lift import CAP, scratch_edges
from scripts.research.joint_packet_bias import _kernel_ops, trace_inputs, writers
from scripts.research.retiming_memory_flow import ExtendedHeader, load_lanes_read
from verification.memory_alias import MemLayout, SymbolicKernel

PIN = "b7a87c948961d47829f6904c09d2f95417409a5ce4c93fc16314921af721996e"


@dataclass(frozen=True)
class Readout:
    loads: tuple[int, ...]
    mixes: tuple[int, ...]


@dataclass(frozen=True)
class Site:
    first: int
    minus: int
    final: int
    bias: int
    bit8: tuple[int, ...]
    bit9: tuple[int, ...]
    d9: Readout
    d10: Readout
    used_padding: bool


def native_sites(symbolic, ops, reads, users):
    signatures = {(op.tick, op.engine, tuple(op.slot)): i for i, op in enumerate(ops)}
    physical = {op.index: signatures[op.cycle, op.engine, tuple(op.slot)] for op in symbolic.ops}
    live = load_lanes_read(symbolic.ops)
    observations = {9: defaultdict(list), 10: defaultdict(list)}
    for op in symbolic.ops:
        if op.slot[0] != "vload":
            continue
        address = symbolic.vsets.get(op.mem_addr)
        for depth, by_writer in observations.items():
            first = symbolic.layout.forest_p + (1 << depth) - 1 - 7
            if address != frozenset(range(first, first + (1 << depth))):
                continue
            load_id = physical[op.index]
            ((writer, lane),) = reads[load_id][0]
            (mix,) = (
                j for j in users[load_id] if ops[j].slot[0] == "^" and any((load_id, 7) in refs for refs in reads[j])
            )
            by_writer[writer].append((lane, load_id, mix, live[op.index] != {7}))

    def collect(rows):
        if {row[0] for row in rows} != set(range(8)) or len(rows) != 8:
            raise ValueError("expected one native load and hash join per lane")
        ordered = sorted(rows)
        return Readout(tuple(row[1] for row in ordered), tuple(row[2] for row in ordered))

    sites = []
    for minus, rows9 in sorted(observations[9].items()):
        (final,) = users[minus] & observations[10].keys()
        rows10 = observations[10][final]
        if (
            ops[minus].slot[0] != "-"
            or ops[final].slot[0] != "multiply_add"
            or users[minus] != {final, *(row[1] for row in rows9)}
            or users[final] != {row[1] for row in rows10}
        ):
            raise ValueError("expected private D9 and D10 starts")
        (first,) = writers(reads[minus][0])
        (bias,) = writers(reads[final][2])
        bits8 = writers(reads[minus][1])
        bits9 = writers(reads[bias][0])
        if ops[first].slot[0] != "multiply_add" or ops[bias].slot[0] != "vselect" or not (bits8 and bits9):
            raise ValueError("unexpected native address producer")
        sites.append(
            Site(
                first,
                minus,
                final,
                bias,
                bits8,
                bits9,
                collect(rows9),
                collect(rows10),
                any(row[3] for row in rows9 + rows10),
            )
        )
    return sites


def discover(kernel):
    tape = kernel["instrs"]
    digest = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        raise ValueError("instruction digest differs from the pinned control")
    ops, reads = trace_inputs(tape)
    users = defaultdict(set)
    for i, operands in enumerate(reads):
        for j in writers(sum(operands, ())):
            users[j].add(i)
    frozen = MemLayout.from_metadata(kernel)
    layouts = [frozen, ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)]
    first, second = (native_sites(SymbolicKernel(tape, layout).run(), ops, reads, users) for layout in layouts)
    if first != second or len(first) != 32:
        raise ValueError("expected both headers to match the 32 native address sites")
    return ops, reads, users, first


def solve(ops, reads, users, sites, horizon, *, route, flow_radius, order, move_sites, budget):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    calendar = defaultdict(list)
    selected = []
    detached = set()
    replaced = {}
    kept_bias_edges = []
    ticks = [op.tick for op in ops]
    new_clocks = defaultdict(dict)

    def fixed(i, presence=None):
        name = f"original_{i}"
        if presence is None:
            interval = model.new_fixed_size_interval_var(ticks[i], 1, name)
        else:
            interval = model.new_optional_fixed_size_interval_var(ticks[i], 1, presence, name)
        calendar[ops[i].engine].append(interval)

    def issue(name, engine, low, high, after=()):
        if low > high:
            model.add(enable == 0)
            low = high
        clock = model.new_int_var(low, high, f"{name}_{site_id}")
        slot = model.new_optional_fixed_size_interval_var(clock, 1, enable, f"issue_{name}_{site_id}")
        calendar[engine].append(slot)
        for pred in after:
            model.add(clock >= pred + 1).only_enforce_if(enable)
        new_clocks[site_id][name] = clock
        return clock

    def deadline(i):
        return min((ticks[j] - 1 for j in users[i]), default=horizon - 1)

    def retain(i):
        detached.add(i)
        replaced[i] = ~enable
        fixed(i, ~enable)

    for site_id, site in enumerate(sites):
        if site.used_padding:
            continue
        enable = model.new_bool_var(f"site_{site_id}")
        selected.append((site_id, enable))
        model.add_hint(enable, False)
        bias_ready = max(ticks[i] for i in site.bit8) + 1
        last_fma = max(deadline(i) - 2 for i in site.d10.mixes)
        if route == "original-bias":
            bias = ticks[site.bias]
        else:
            retain(site.bias)
            bias = issue("bias", "flow", bias_ready, last_fma - 1 if move_sites else ticks[site.final] - 1)
        if move_sites:
            retain(site.minus)
            retain(site.final)
            address = issue(
                "address10", "valu", ticks[site.first] + 1, last_fma, [bias] if route != "original-bias" else []
            )
        else:
            address = ticks[site.final]
        if route == "original-bias":
            kept_bias_edges.append((site.bias, address, enable))

        for depth, readout in ((9, site.d9), (10, site.d10)):
            bits = site.bit8 if depth == 9 or route == "original-bias" else site.bit9
            bit_ready = max(ticks[i] for i in bits) + 1
            stride = 3 if depth == 10 and route == "original-bias" else 2
            loads = []
            for i, mix in zip(readout.loads, readout.mixes, strict=True):
                if move_sites:
                    retain(i)
                    retain(mix)
                    after = [address] if depth == 10 else []
                    loads.append(issue(f"load_{depth}_{i}", "load", ticks[site.first] + 1, deadline(mix) - 2, after))
                else:
                    loads.append(ticks[i])
            if route != "bank" and depth in order:
                for residue in range(stride):
                    for low, high in zip(loads[residue::stride], loads[residue + stride :: stride]):
                        model.add(low >= high + 1).only_enforce_if(enable)

            ends = [deadline(i) if move_sites else ticks[i] for i in readout.mixes]
            if route == "bank":
                last = min(ends)
                bank_bias = issue(f"bank_bias_{depth}", "flow", bit_ready, last - 8)
                stores = [
                    issue(f"bank_store_{depth}_{j}", "store", bit_ready + 1, last - 2, [bank_bias]) for j in range(12)
                ]
                reload = issue(f"bank_reload_{depth}", "load", bit_ready + 7, last - 1, [*stores, *loads])
                ports = [reload] * stride
            else:
                ports = [
                    issue(f"select_{depth}_{r}", "flow", bit_ready, min(ends[r::stride]) - 1, loads[r::stride])
                    for r in range(stride)
                ]
            for lane, mix in enumerate(readout.mixes):
                select = ports[lane % stride]
                if move_sites:
                    other = [ticks[j] + 1 for j in writers(sum(reads[mix], ())) if j not in readout.loads]
                    issue(f"mix_{depth}_{mix}", "alu", max(other, default=0), ends[lane], [select])
                else:
                    model.add(ticks[mix] >= select + 1).only_enforce_if(enable)

    moved_flow = {}
    for i, op in enumerate(ops):
        if i in detached or op.engine not in calendar:
            continue
        if flow_radius and op.engine == "flow":
            clock = model.new_int_var(
                max(0, ticks[i] - flow_radius), min(horizon - 1, ticks[i] + flow_radius), f"flow_{i}"
            )
            moved_flow[i] = clock
            model.add_hint(clock, ticks[i])
            calendar["flow"].append(model.new_fixed_size_interval_var(clock, 1, f"flow_issue_{i}"))
        else:
            fixed(i)
    if moved_flow:
        for (a, b), lag in scratch_edges(_kernel_ops(ops))[0].items():
            if a in moved_flow or b in moved_flow:
                keep = [replaced[i] for i in (a, b) if i in replaced]
                model.add(moved_flow.get(b, ticks[b]) >= moved_flow.get(a, ticks[a]) + lag).only_enforce_if(keep)
    for original_bias, address, enable in kept_bias_edges:
        model.add(address >= moved_flow.get(original_bias, ticks[original_bias]) + 1).only_enforce_if(enable)
    for engine, row in calendar.items():
        model.add_cumulative(row, [1] * len(row), CAP[engine])

    model.maximize(sum(enable for _, enable in selected))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    result = solver.solve(model)
    report = {
        "status": solver.status_name(result),
        "bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "deterministic_time": solver.response_proto.deterministic_time,
    }
    if result in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        report["selected"] = {
            i: {name: solver.value(clock) for name, clock in new_clocks[i].items()}
            for i, present in selected
            if solver.boolean_value(present)
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--route", choices=("pair", "original-bias", "bank"), default="pair")
    parser.add_argument("--flow-radius", type=int, default=0)
    parser.add_argument("--order", type=int, choices=(9, 10), action="append", default=[])
    parser.add_argument("--fixed-sites", action="store_true")
    parser.add_argument("--deterministic-time", type=float, default=2)
    args = parser.parse_args()
    if args.flow_radius < 0 or not 0 < args.deterministic_time < float("inf"):
        parser.error("expected nonnegative flow radius and a positive finite deterministic budget")
    raw = args.tape.read_bytes()
    kernel = json.loads(gzip.decompress(raw) if args.tape.suffix == ".gz" else raw)
    control = discover(kernel)
    print(
        json.dumps(
            solve(
                *control,
                len(kernel["instrs"]),
                route=args.route,
                flow_radius=args.flow_radius,
                order=args.order,
                move_sites=not args.fixed_sites,
                budget=args.deterministic_time,
            )
        )
    )


if __name__ == "__main__":
    main()
