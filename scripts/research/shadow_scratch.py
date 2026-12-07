"""Allocate one scratch layout for the original calendar and a minimum-price clock vector."""

from __future__ import annotations

import argparse
from bisect import bisect_left, insort
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from itertools import groupby
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from unicodedata import normalize

from problem import SCRATCH_SIZE, VLEN
from scripts.kernel_lift import CAP, scratch_edges, simulator_cycles
from scripts.research.physical_operand_sharing import instruction_sha
from scripts.research.retiming_price_certificate import (
    Certificate,
    Graph,
    issue_resources,
    minimum_price_clocks,
    verify,
)
from scripts.research.scratch_order_cut import straight_line_slot_effects
from scripts.research.scratch_version_layout import VIEW_LANES, ScratchLayout, _guard_span, allocate, verify_versions
from verification.memory_alias import MemLayout
from verification.packet_layout_frame import validate_straight_line_tape


def check_edges(edges, clocks):
    for (source, dest), lag in edges.items():
        if clocks[source] + lag > clocks[dest]:
            raise ValueError(f"alternate clock violates {source} -> {dest} (lag {lag})")


def _priced_graph(physical, edges, certificate):
    ops = physical.ops
    demand, capacities = issue_resources(((op.engine, op.slot) for op in ops), CAP, certificate.project_valu_shift)
    predecessors = [[] for _ in ops]
    for (source, dest), lag in edges.items():
        predecessors[dest].append((source, lag))
    return Graph(
        [op.cycle for op in ops], demand, predecessors, capacities, project_valu_shift=certificate.project_valu_shift
    )


def _logical_operands(ops, size, demanded_vstores=()):
    """Tag every scratch read with its reaching original issue and destination lane."""
    active = [(-1, 0)] * size
    reads = {}
    pending_views = set(demanded_vstores)
    for _, bundle in groupby(ops, key=lambda op: op.cycle):
        pending = {}
        for op in bundle:
            writes, operands = straight_line_slot_effects(op.engine, op.slot)
            inputs = [word for base, width in operands for word in range(base, base + width)]
            outputs = [word for base, width in writes for word in range(base, base + width)]
            if any(word < 0 or word >= size for word in inputs + outputs):
                raise ValueError("scratch address is outside the target")
            if op.index in demanded_vstores:
                if (
                    op.index not in pending_views
                    or op.engine != "store"
                    or op.slot[0] != "vstore"
                    or len(inputs) != 1 + VLEN
                ):
                    raise ValueError("expected a VSTORE address and eight source words")
                pending_views.remove(op.index)
                inputs = inputs[: 1 + VIEW_LANES]
            reads[op.index] = tuple(active[word] for word in inputs)
            for lane, word in enumerate(outputs):
                if word in pending:
                    raise ValueError("alternate clock creates simultaneous scratch writers")
                pending[word] = op.index, lane
        for word, value in pending.items():
            active[word] = value
    if pending_views:
        raise ValueError("store view absent from reaching-operand comparison")
    return reads


def _alternate_lifetimes(layout, ops, clocks, size):
    if len(clocks) != len(ops) or any(type(tick) is not int or tick < 0 for tick in clocks):
        raise ValueError("expected one nonnegative integer clock per issue")
    if len(layout.slots) != len(ops):
        raise ValueError("scratch layout and operation list differ")
    for op, (tick, engine, slot, _) in zip(ops, layout.slots, strict=True):
        if (op.cycle, op.engine, op.slot) != (tick, engine, slot):
            raise ValueError("scratch layout and operation order differ")
    active = list(range(size))
    cursor = size
    births, last = [0] * len(layout.words), [0] * len(layout.words)
    for _, bundle in groupby(zip(ops, clocks, strict=True), key=lambda pair: pair[0].cycle):
        pending = {}
        for op, tick in bundle:
            for word in op.reads:
                version = active[word]
                if 2 * tick < births[version]:
                    raise ValueError("alternate clock reads a version before its write")
                last[version] = max(last[version], 2 * tick)
            for word in op.writes:
                if layout.words[cursor] != word:
                    raise ValueError("scratch layout and writer order differ")
                births[cursor] = 2 * tick + 1
                last[cursor] = max(last[cursor], births[cursor])
                pending[word] = cursor
                cursor += 1
        for word, version in pending.items():
            active[word] = version
    if cursor != len(layout.words):
        raise ValueError("scratch layout and writer count differ")
    return births, last


def _gap(layout, clocks, reuse_gap):
    if type(reuse_gap) is not int or reuse_gap < 0:
        raise ValueError("reuse gap must be a nonnegative integer")
    return 2 * min(reuse_gap, max(len(layout.tape), max(clocks, default=-1) + 1))


def layout_for_clocks(layout, ops, clocks, size, *, reuse_gap=0):
    """Allocate the closed lifetime hull of each version across both calendars."""
    births, last = _alternate_lifetimes(layout, ops, clocks, size)
    components = {}
    max_gap = _gap(layout, clocks, reuse_gap)
    for version, offset in layout.offsets.items():
        root = layout.root(version)
        if root not in components:
            components[root] = replace(layout.components[root], spans={})
        lo = min(births[version], layout.born[version])
        hi = max(last[version], layout.last_read[version])
        span = (1 << (hi + 1)) - (1 << lo)
        spans = components[root].spans
        if spans.get(offset, 0) & span:
            raise ValueError("scratch component has overlapping version hulls")
        spans[offset] = spans.get(offset, 0) | span
    if max_gap:
        for component in components.values():
            component.spans = {offset: _guard_span(span, max_gap) for offset, span in component.spans.items()}
    return allocate(SimpleNamespace(components=components), size, repack_one=True)


def _ordered(before, after):
    """The shared word has the same version sequence in both calendars."""
    return before[1] < after[0] and before[3] < after[2]


def ordered_layout_for_clocks(layout, ops, clocks, size, *, reuse_gap=0):
    """Keep existing component placements except where their reuse order conflicts."""
    births, last = _alternate_lifetimes(layout, ops, clocks, size)
    gap = _gap(layout, clocks, reuse_gap)
    words = [[] for _ in range(size)]
    versions = defaultdict(list)
    assignment = {root: comp.origin for root, comp in layout.components.items()}
    for version, offset in layout.offsets.items():
        root = layout.root(version)
        span = (layout.born[version], layout.last_read[version] + gap, births[version], last[version] + gap)
        versions[root].append((offset, span))
        words[assignment[root] + offset].append((span, root))

    movable = set()
    conflict_count = 0
    for word in words:
        word.sort()
        for i, (span, root) in enumerate(word):
            for after, other in word[i + 1 :]:
                if _ordered(span, after):
                    continue
                if root == other:
                    raise ValueError("alternate clock conflicts within a contiguous scratch component")
                movable.update((root, other))
                conflict_count += 1

    occupied = [[span for span, root in word if root not in movable] for word in words]

    def clearance(root, base):
        space = 2 * max(len(layout.tape), max_clock + 1) + 1
        for offset, span in versions[root]:
            line = occupied[base + offset]
            i = bisect_left(line, span)
            if i:
                previous = line[i - 1]
                if not _ordered(previous, span):
                    return 0
                space = min(space, span[0] - previous[1], span[2] - previous[3])
            if i < len(line):
                following = line[i]
                if not _ordered(span, following):
                    return 0
                space = min(space, following[0] - span[1], following[2] - span[3])
        return space

    def priority(root):
        volume = sum(span[3] - span[2] + 1 for _, span in versions[root])
        return -layout.components[root].width, -volume, root

    max_clock = max(clocks, default=-1)
    for root in sorted(movable, key=priority):
        home = assignment[root]
        if not clearance(root, home):
            choices = (
                (abs(base - home), -space, base)
                for base in range(size - layout.components[root].width + 1)
                if (space := clearance(root, base))
            )
            choice = min(choices, default=None)
            if choice is None:
                raise ValueError(f"no ordered scratch placement for component at {home}")
            assignment[root] = choice[2]
        for offset, span in versions[root]:
            insort(occupied[assignment[root] + offset], span)

    return assignment, {
        "conflicting_reuses": conflict_count,
        "movable_components": len(movable),
        "moved_components": sum(base != layout.components[root].origin for root, base in assignment.items()),
    }


def _verify_layout(source, alternate, clocks, size):
    if len(source.ops) != len(alternate.ops):
        raise ValueError("scratch allocation changed the number of issues")
    check_edges(source.memory, clocks)
    check_edges(alternate.edges, clocks)
    time_order = sorted(
        (replace(op, cycle=clocks[op.index]) for op in alternate.ops), key=lambda op: (op.cycle, op.index)
    )
    expected = _logical_operands(source.ops, size)
    actual = _logical_operands(time_order, size)
    for issue, refs in expected.items():
        if refs != actual.get(issue):
            raise ValueError(f"alternate clock changed a reaching scratch version at issue {issue}")


def _source_graph(kernel):
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape

    if "relaxed_scratch" in kernel:
        raise ValueError("expected a machine-legal source tape")
    frozen = MemLayout.from_metadata(kernel, require_complete=True)
    if "n_nodes" in kernel and (type(kernel["n_nodes"]) is not int or kernel["n_nodes"] != frozen.n_nodes):
        raise ValueError("n_nodes must agree with forest_height")
    layouts = [frozen, ExtendedHeader(frozen.forest_height, frozen.batch_size, frozen.rounds)]
    code = kernel["instrs"]
    validate_straight_line_tape(code)
    return layouts, lift_tape(code, layouts)


def _place_and_verify(code, source, layouts, recolored, clocks):
    from scripts.research.core_guided_retiming import lift_tape

    checked = verify_versions(code, recolored, SCRATCH_SIZE, SCRATCH_SIZE)
    physical = lift_tape(recolored, layouts)
    _verify_layout(source, physical, clocks, SCRATCH_SIZE)
    return recolored, physical, checked


def place_clock_vector(kernel, clocks, *, reuse_gap=0):
    """Recolor only conflicting original placements for an explicitly supplied clock vector."""
    layouts, source = _source_graph(kernel)
    code = kernel["instrs"]
    scratch = ScratchLayout(code, SCRATCH_SIZE)
    assignment, stats = ordered_layout_for_clocks(scratch, source.ops, clocks, SCRATCH_SIZE, reuse_gap=reuse_gap)
    recolored, physical, checked = _place_and_verify(code, source, layouts, scratch.lower(assignment), clocks)
    output = kernel | {"instrs": recolored}
    report = dict(
        parent_instruction_sha256=instruction_sha(kernel),
        result_instruction_sha256=instruction_sha(output),
        source_word_reads=checked,
        memory_edges=len(source.memory),
        recolored_memory_edges=len(physical.memory),
        source_cycles=simulator_cycles(code),
        source_bundle_count=len(code),
        alternate_horizon=max(clocks, default=-1) + 1,
        reuse_gap=reuse_gap,
        **stats,
    )
    if "physical_postpass" in output:
        report["parent_physical_postpass"] = output.pop("physical_postpass")
    return output, report


def allocate_shadow(kernel, certificate, *, reuse_gap=0, compare=()):
    """Return a source-calendar tape and checked clock and price receipts."""
    layouts, source = _source_graph(kernel)
    code = kernel["instrs"]
    scratch = ScratchLayout(code, SCRATCH_SIZE)
    scratch_precedence, raw = scratch_edges(source.ops)
    edges = {edge: scratch_precedence[edge] for edge in raw}
    for edge, lag in source.memory.items():
        edges[edge] = max(edges.get(edge, 0), lag)
    result, clocks = minimum_price_clocks(_priced_graph(source, edges, certificate), certificate)
    if clocks is None:
        raise ValueError("priced relaxation has no precedence-feasible clock vector")
    check_edges(edges, clocks)

    assignment = layout_for_clocks(scratch, source.ops, clocks, SCRATCH_SIZE, reuse_gap=reuse_gap)
    recolored, physical, checked = _place_and_verify(code, source, layouts, scratch.lower(assignment), clocks)
    controls = [
        dict(
            certificate=asdict(control),
            source=asdict(verify(_priced_graph(source, source.edges, control), control)),
            recolored=asdict(verify(_priced_graph(physical, physical.edges, control), control)),
        )
        for control in compare
    ]
    occupancies = Counter((tick, op.engine) for op, tick in zip(source.ops, clocks, strict=True))
    exceeded = sum(max(0, count - CAP[engine]) for (_, engine), count in occupancies.items())
    output = kernel | {"instrs": recolored}
    report = dict(
        parent_instruction_sha256=instruction_sha(kernel),
        result_instruction_sha256=instruction_sha(output),
        clock=clocks,
        changed_clock=sum(op.cycle != tick for op, tick in zip(source.ops, clocks, strict=True)),
        priced_relaxation=asdict(result),
        source_word_reads=checked,
        memory_edges=len(source.memory),
        recolored_memory_edges=len(physical.memory),
        source_cycles=simulator_cycles(code),
        source_bundle_count=len(code),
        reuse_gap=reuse_gap,
        original_engine_overflow=exceeded,
        certificate=asdict(certificate),
        comparisons=controls,
    )
    if "physical_postpass" in output:
        report["parent_physical_postpass"] = output.pop("physical_postpass")
    return output, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("certificate", type=Path, nargs="?")
    parser.add_argument("--clocks", type=Path, help="JSON array of alternate issue ticks in source bundle order")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--reuse-gap", type=int, default=0)
    parser.add_argument("--radius", type=int)
    parser.add_argument("--compare", type=Path, action="append", default=[])
    args = parser.parse_args()
    if (args.certificate is None) == (args.clocks is None):
        parser.error("supply either a certificate or --clocks")
    if args.clocks and (args.radius is not None or args.compare):
        parser.error("--radius and --compare require a price certificate")
    inputs = (args.source, args.certificate or args.clocks, *args.compare)
    outputs = (args.report, args.out)
    output_keys = {normalize("NFC", str(path.resolve())).casefold() for path in outputs}
    input_keys = {normalize("NFC", str(path.resolve())).casefold() for path in inputs}
    if len(output_keys) != 2 or output_keys & input_keys:
        parser.error("outputs must be distinct from each other and all inputs")
    if any(path.exists() or path.is_symlink() for path in outputs):
        parser.error("refusing to overwrite an existing output")
    try:
        source_bytes = args.source.read_bytes()
        source = json.loads(source_bytes)
        if args.clocks:
            clocks_bytes = args.clocks.read_bytes()
            kernel, report = place_clock_vector(source, json.loads(clocks_bytes), reuse_gap=args.reuse_gap)
            report["clocks_sha256"] = sha256(clocks_bytes).hexdigest()
        else:
            original = Certificate.from_json(json.loads(args.certificate.read_bytes()))
            certificate = original if args.radius is None else replace(original, earlier=args.radius, later=args.radius)
            compare = [Certificate.from_json(json.loads(path.read_bytes())) for path in args.compare]
            kernel, report = allocate_shadow(source, certificate, reuse_gap=args.reuse_gap, compare=compare)
        report["input_sha256"] = sha256(source_bytes).hexdigest()
        for path, data in ((args.out, kernel), (args.report, report)):
            with path.open("x") as handle:
                json.dump(data, handle, separators=(",", ":"))
                handle.write("\n")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
