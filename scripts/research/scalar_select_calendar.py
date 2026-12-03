"""Trade exclusive ALU arm copies for scalar FLOW selects on a fixed calendar."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, KOp, simulator_cycles
from scripts.research.affine_select_repack import read_json, verify_same_memory
from scripts.research.constant_issue_repair import checked_layouts
from scripts.research.frozen_region import straight_line_slot_effects as logical_slot_effects
from scripts.research.one_port_packages import OnePort, Package
from scripts.research.scratch_order_cut import straight_line_slot_effects
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from verification.memory_alias import AliasTerms


def words(ranges):
    return [word for base, width in ranges for word in range(base, base + width)]


def charged(bundle):
    return any(engine != "debug" for engine in bundle)


def flow_busy(code):
    """Block occupied FLOW ticks and rows that do not advance the simulator."""
    return {tick for tick, bundle in enumerate(code) if bundle.get("flow") or not charged(bundle)}


def operations(code):
    ops = []
    for tick, bundle in enumerate(code):
        for engine, slots in bundle.items():
            if engine not in CAP or len(slots) > CAP[engine]:
                raise ValueError(f"invalid issue width at tick {tick}")
            for slot in slots:
                writes, reads = straight_line_slot_effects(engine, slot)
                ops.append(KOp(len(ops), tick, engine, slot, words(reads), words(writes)))
    return ops


@dataclass(frozen=True)
class Offer:
    copies: tuple[int, ...]
    versions: Package
    pinned_scratch: Package


def analyze(code):
    """Match both arms by reaching definitions, with lane-wise source and sink windows."""
    ops = operations(code)
    latest = {}
    users = defaultdict(set)
    reads = []
    previous = {}
    next_write = {}
    pending = {}
    last_tick = -1
    for op in ops:
        if op.cycle != last_tick:
            latest.update(pending)
            pending.clear()
            last_tick = op.cycle
        definitions = tuple((latest.get(word, -1), word) for word in op.reads)
        reads.append(definitions)
        for version in definitions:
            users[version].add(op.index)
        for word in op.writes:
            if word in pending:
                raise ValueError(f"simultaneous scratch writers at tick {op.cycle}")
            writer = latest.get(word, -1)
            previous[op.index, word] = writer
            next_write[writer, word] = op.cycle
            pending[word] = op.index

    def tick(i):
        return -1 if i < 0 else ops[i].cycle

    offers = {}
    horizon = len(code)
    for op in ops:
        if op.engine != "flow" or op.slot[0] != "vselect":
            continue
        i = op.index
        copies = []
        for writer, word in reads[i][VLEN:]:
            if writer < 0:
                break
            copy = ops[writer]
            if copy.engine != "alu" or copy.slot[0] != "+" or reads[writer][1][0] != -1 or users[writer, word] != {i}:
                break
            copies.append(writer)
        if len(set(copies)) != 2 * VLEN:
            continue
        versions, pinned = [], []
        for lane, output in enumerate(op.writes):
            source = (reads[i][lane], reads[copies[lane]][0], reads[copies[VLEN + lane]][0])
            release = max(tick(writer) + 1 for writer, _ in source)
            deadline = min((tick(reader) - 1 for reader in users[i, output]), default=horizon - 1)
            old = previous[i, output]
            # A new issue may share a tick with the last old-value reader or
            # with the overwrite of an input. Scratch reads precede writes.
            old_last_read = max((tick(reader) for reader in users[old, output]), default=-1)
            pinned_release = max(release, tick(old) + 1, old_last_read)
            pinned_deadline = min(
                deadline,
                next_write.get((i, output), horizon) - 1,
                *(next_write.get(version, horizon - 1) for version in source),
            )
            versions.append((release, deadline))
            pinned.append((pinned_release, pinned_deadline))
        offers[i] = Offer(tuple(copies), Package(tuple(versions), op.cycle), Package(tuple(pinned), op.cycle))
    return ops, reads, offers


class IdentityTerms(AliasTerms):
    """Canonicalize the identity copies removed by this rewrite."""

    def binop(self, op, a, b):
        if op == "+":
            if self.const_value(a) == 0:
                return b
            if self.const_value(b) == 0:
                return a
        return super().binop(op, a, b)


def materialize(tape, ops, reads, offers, chosen, calendar):
    """Verify reaching producers after rebuilding the arms and reallocating scratch."""
    if not chosen:
        return tape, 0
    checked_layouts(tape)
    code = tape["instrs"]
    required = {(i, lane) for i in chosen for lane in range(VLEN)}
    if len(calendar) != len(required) or {(i, lane) for i, lane, _ in calendar} != required:
        raise ValueError("calendar must issue each selected lane once")
    if any(not 0 <= tick < len(code) for _, _, tick in calendar):
        raise ValueError("calendar must fit the original issue horizon")
    if any(not charged(code[tick]) for _, _, tick in calendar):
        raise ValueError("calendar must use only charged source rows")
    original_layout = ScratchLayout(code, SCRATCH_SIZE)
    separated_bases = {}
    extent = SCRATCH_SIZE
    for root, component in original_layout.components.items():
        # Give each contiguous operand component its own logical address range.
        separated_bases[root] = extent
        extent += component.width
    separated = original_layout.lower(separated_bases)
    slots = [slot for bundle in separated for engine_slots in bundle.values() for slot in engine_slots]

    def versions(refs):
        return tuple((writer, word - ops[writer].writes[0]) if writer >= 0 else (-1, 0) for writer, word in refs)

    expected = [versions(refs) for refs in reads]
    drop = set(chosen)
    for i in chosen:
        drop.update(offers[i].copies)
    rows = [[] for _ in code]
    for op in ops:
        if op.index not in drop:
            rows[op.cycle].append((op.index, 0, op.engine, slots[op.index], expected[op.index]))
    for i, lane, tick in calendar:
        a, b = offers[i].copies[lane], offers[i].copies[VLEN + lane]
        vector = slots[i]
        slot = ["select", vector[1] + lane, vector[2] + lane, slots[a][2], slots[b][2]]
        rows[tick].append((i, lane, "flow", slot, (expected[i][lane], expected[a][0], expected[b][0])))

    logical = []
    latest = {}
    for tick, row in enumerate(rows):
        bundle = defaultdict(list, {engine: [] for engine in code[tick]})
        pending = {}
        for i, first_lane, engine, slot, wanted in row:
            # Logical addresses temporarily exceed the physical scratch limit.
            writes, operands = logical_slot_effects(engine, slot)
            actual = tuple(latest.get(word, (-1, 0)) for word in words(operands))
            if actual != wanted:
                raise ValueError(f"rewritten tick {tick} changes a reaching scratch value of operation {i}")
            for lane, word in enumerate(words(writes), start=first_lane):
                if word in pending:
                    raise ValueError(f"rewritten tick {tick} has simultaneous scratch writers")
                pending[word] = (i, lane)
            bundle[engine].append(slot)
            if len(bundle[engine]) > CAP[engine]:
                raise ValueError(f"rewritten tick {tick} exceeds {engine} capacity")
        latest.update(pending)
        logical.append(dict(bundle))
    layout = ScratchLayout(logical, extent)
    physical = layout.lower(allocate(layout, SCRATCH_SIZE, repack_one=True))
    checked = verify_versions(logical, physical, extent, SCRATCH_SIZE)
    result_ops = operations(physical)
    verify_same_memory(tape, result_ops, [op.cycle for op in result_ops], ops, terms_type=IdentityTerms)
    return tape | {"instrs": physical}, checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--deterministic-time", type=float, default=4.0, help="budget per formulation and scratch mode")
    parser.add_argument("--formulation", choices=("hall", "time-indexed", "both"), default="hall")
    parser.add_argument("--scratch", choices=("versions", "pinned", "both"), default="versions")
    parser.add_argument("--out", type=Path, help="materialize the Hall solution, keeping the input tape on rejection")
    args = parser.parse_args()
    if args.out and (args.formulation == "time-indexed" or args.scratch == "pinned"):
        parser.error("--out requires solving Hall with version windows")
    if args.out and args.out.exists():
        parser.error(f"output already exists: {args.out}")
    tape = read_json(args.source)
    code = tape["instrs"]
    ops, reads, offers = analyze(code)
    busy = flow_busy(code)
    formulations = ("time-indexed", "hall") if args.formulation == "both" else (args.formulation,)
    modes = ("pinned", "versions") if args.scratch == "both" else (args.scratch,)
    report = {
        "cycles": simulator_cycles(code),
        "scheduled_ticks": len(code),
        "offers": len(offers),
        "deterministic_budget_per_solve": args.deterministic_time,
        "results": [],
    }
    output = tape
    for mode in modes:
        packages = {i: offer.pinned_scratch if mode == "pinned" else offer.versions for i, offer in offers.items()}
        model = OnePort(len(code), busy, packages)
        for formulation in formulations:
            result = model.solve(args.deterministic_time, formulation=formulation)
            summary = asdict(result) | {
                "scratch": mode,
                "formulation": formulation,
                "viable": sum(p.viable for p in packages.values()),
                "selected": None if result.chosen is None else len(result.chosen),
            }
            report["results"].append(summary)
            if args.out and mode == "versions" and formulation == "hall":
                try:
                    output, checked = materialize(tape, ops, reads, offers, result.chosen, result.calendar)
                except ValueError as exc:
                    report["materialization"] = {"status": "kept_source", "reason": str(exc)}
                else:
                    report["materialization"] = {
                        "status": "applied" if result.chosen else "kept_source",
                        "checked_scratch_reads": checked,
                        "cycles": simulator_cycles(output["instrs"]),
                        "alu_removed": sum(len(offers[i].copies) for i in result.chosen or ()),
                        "added_flow": len(result.calendar) - len(result.chosen or ()),
                    }
    if args.out:
        with args.out.open("x") as stream:
            stream.write(json.dumps(output, separators=(",", ":")) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
