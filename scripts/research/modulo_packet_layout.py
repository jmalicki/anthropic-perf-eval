"""Pack mixed constant-port packets and a modulo-selected root into shared memory."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import product
import json
from pathlib import Path
from typing import Any

from problem import VLEN
from verification.memory_alias import MemLayout


SHALLOW_PORTS = (4, 0, 1)
DEEP_CHILDREN = (6, 7)


@dataclass(frozen=True)
class Geometry:
    height: int = 10
    batch: int = 256
    rounds: int = 16
    shallow_depth: int = 3
    deep_depth: int = 7
    deep_stride: int = 4

    def __post_init__(self):
        if min(self.batch, self.rounds, self.shallow_depth, self.deep_stride) < 1:
            raise ValueError("expected positive shape and stride")
        if not self.shallow_depth + 3 < self.deep_depth < self.height:
            raise ValueError("expected distinct shallow and deep records with children")

    def layouts(self):
        from scripts.research.core_guided_retiming import ExtendedHeader

        shape = self.height, self.batch, self.rounds
        return MemLayout(*shape), ExtendedHeader(*shape)

    @property
    def common_span(self):
        layouts = self.layouts()
        return max(layout.idx_p for layout in layouts), min(layout.size for layout in layouts)


@dataclass(frozen=True, order=True)
class Deep:
    modulus: int
    start: int
    root_zero: int
    root_nonzero: int

    def root_port(self, address):
        return self.root_nonzero if self.modulus and address % self.modulus else self.root_zero


@dataclass(frozen=True, order=True)
class Placement:
    deep: Deep
    pitch: int
    step: int
    center: int


@dataclass(frozen=True)
class Record:
    depth: int
    ordinal: int
    start: int
    ports: tuple[int, int, int]

    def slots(self):
        return tuple(self.start + port for port in self.ports)


def _starts_and_deep(shape, maximum_modulus):
    lo, hi = shape.common_span
    count = 1 << shape.deep_depth
    length = (count - 1) * shape.deep_stride
    first = max(0, lo - min(DEEP_CHILDREN))
    last = min(hi - 1 - max(DEEP_CHILDREN), hi - VLEN) - length
    ports = tuple(port for port in range(VLEN) if port not in DEEP_CHILDREN)
    for base in range(first, last + 1):
        starts = tuple(base + i * shape.deep_stride for i in range(count))
        for modulus in (0, *range(2, maximum_modulus + 1)):
            if modulus and len({bool(address % modulus) for address in starts}) != 2:
                continue
            for zero, nonzero in product(ports, repeat=2):
                if (zero != nonzero) != bool(modulus):
                    continue
                choice = Deep(modulus, base, zero, nonzero)
                cells = {address + port for address in starts for port in (choice.root_port(address), *DEEP_CHILDREN)}
                if len(cells) == count * 3 and min(cells) >= lo and max(cells) < hi:
                    yield choice, cells


def _shallow_placements(shape, unavailable):
    lo, hi = shape.common_span
    first = max(0, lo - min(SHALLOW_PORTS))
    last = min(hi - 1 - max(SHALLOW_PORTS), hi - VLEN)
    groups = 1 << shape.shallow_depth
    span = last - first
    legal_starts = {
        start for start in range(first, last + 1) if all(start + lane not in unavailable for lane in SHALLOW_PORTS)
    }
    # Noninterleaved groups occupy four steps plus the distance to the
    # final center. Since pitch exceeds four steps, this bounds the step.
    max_step = (span - (groups - 1)) // (4 * groups)
    for step in range(1, max_step + 1):
        relatives = range(-2 * step, 2 * step + 1, step)
        payload = {offset + port for offset in relatives for port in SHALLOW_PORTS}
        if len(payload) != 15:
            continue
        centers = sorted(start for start in legal_starts if all(start + offset in legal_starts for offset in relatives))
        valid_centers = set(centers)
        max_pitch = (span - 4 * step) // (groups - 1)
        for pitch in range(4 * step + 1, max_pitch + 1):
            for center in centers:
                row_centers = tuple(center + g * pitch for g in range(groups))
                if all(address in valid_centers for address in row_centers):
                    cells = {address + offset for address in row_centers for offset in payload}
                    if len(cells) == 15 * groups:
                        yield pitch, step, center


def discover(shape, maximum_modulus=8):
    """Exhaust the fixed-port, centered shallow family for the given modulus cap."""
    if maximum_modulus < 2:
        raise ValueError("maximum modulus must be at least two")
    solutions = [
        Placement(deep, pitch, step, center)
        for deep, unavailable in _starts_and_deep(shape, maximum_modulus)
        for pitch, step, center in _shallow_placements(shape, unavailable)
    ]
    return sorted(solutions, key=lambda p: (p.deep.modulus, p.pitch, p.step, p.center, p.deep))


def records(shape, placement):
    """Emit semantic roles in ordinary tree order with the signed D5 read equation."""
    for g in range(1 << shape.shallow_depth):
        center = placement.center + g * placement.pitch
        yield Record(shape.shallow_depth, g, center, SHALLOW_PORTS)
        for q in range(4):
            first_right, second_right = divmod(q, 2)
            # Mirrored branch bits are one for left. The signed form is
            # P3 + signed_step(first) * (second_mirrored - 2).
            offset = placement.step * (1 if not first_right else -1) * ((1 - second_right) - 2)
            yield Record(shape.shallow_depth + 2, 4 * g + q, center + offset, SHALLOW_PORTS)

    for ordinal in range(1 << shape.deep_depth):
        start = placement.deep.start + ordinal * shape.deep_stride
        ports = placement.deep.root_port(start), *DEEP_CHILDREN
        yield Record(shape.deep_depth, ordinal, start, ports)


def payload(record):
    root = (1 << record.depth) - 1 + record.ordinal
    return tuple(zip(record.slots(), (root, 2 * root + 1, 2 * root + 2), strict=True))


def verify(shape, placement):
    """Check exact node identities, machine stores, and complete width-eight reads."""
    import problem
    from upstream.tests import frozen_problem

    if placement.step < 1 or placement.pitch <= 4 * placement.step:
        raise ValueError("shallow groups must use positive steps and noninterleaved starts")
    rows = tuple(records(shape, placement))
    lo, hi = shape.common_span
    addresses, written_nodes = [], []
    for row in rows:
        if len(set(row.ports)) != 3 or any(port < 0 or port >= VLEN for port in row.ports):
            raise ValueError("payload roles must occupy distinct VLOAD lanes")
        for addr, node in payload(row):
            if not lo <= addr < hi:
                raise ValueError("payload escaped the shared input span")
            addresses.append(addr)
            written_nodes.append(node)
    if len(set(addresses)) != len(addresses):
        raise ValueError("payload cells collide")

    # Independent tree traversal supplies expected role values; the setup
    # mapping above does not determine the expected node for a role.
    levels = [[0]]
    for _ in range(shape.height):
        levels.append([child for parent in levels[-1] for child in (2 * parent + 1, 2 * parent + 2)])
    depths = (shape.shallow_depth, shape.shallow_depth + 2, shape.deep_depth)
    expected = {
        (depth, ordinal): (node, *levels[depth + 1][2 * ordinal : 2 * ordinal + 2])
        for depth in depths
        for ordinal, node in enumerate(levels[depth])
    }
    if set(expected) != {(row.depth, row.ordinal) for row in rows} or sorted(written_nodes) != sorted(
        node for fields in expected.values() for node in fields
    ):
        raise ValueError("record roles do not cover the requested tree levels exactly")

    replays = []
    models: tuple[Any, ...] = (frozen_problem, problem)
    input_spans = []
    for model in models:
        # Unique legal values identify the heap node that reached each lane.
        tree = model.Tree(shape.height, list(range(sum(map(len, levels)))))
        inputs = model.Input([0] * shape.batch, [0] * shape.batch, shape.rounds)
        memory = model.build_mem_image(tree, inputs)
        forest_p = memory[4]
        input_spans.append((memory[5], memory[6] + shape.batch))
        snapshot = memory.copy()
        if any(not input_spans[-1][0] <= addr < input_spans[-1][1] for addr in addresses):
            raise ValueError("payload is outside a simulator's index and values arrays")
        if any(row.start < 0 or row.start + VLEN > len(memory) for row in rows):
            raise ValueError("VLOAD window is outside a benchmark memory image")
        program, probes, selectors = [], {}, {}
        for row in rows:
            for address, node in payload(row):
                program.extend(
                    (
                        {"load": [("const", 0, forest_p + node), ("const", 1, address)]},
                        {"load": [("load", 2, 0)]},
                        {"store": [("store", 1, 2)]},
                    )
                )
        for row in rows:
            program.append({"load": [("const", 0, row.start)]})
            probes[len(program)] = row
            program.append({"load": [("vload", 8, 0)]})

        if modulus := placement.deep.modulus:
            program.extend(
                (
                    {"load": [("const", 0, placement.deep.start), ("const", 1, shape.deep_stride)]},
                    {"load": [("const", 2, modulus)]},
                    {"valu": [("vbroadcast", 24, 0), ("vbroadcast", 32, 1), ("vbroadcast", 40, 2)]},
                )
            )
            deep_rows = [row for row in rows if row.depth == shape.deep_depth]
            for base in range(0, len(deep_rows), VLEN):
                batch = deep_rows[base : base + VLEN]
                for lane in range(0, len(batch), 2):
                    program.append(
                        {"load": [("const", 16 + j, batch[j].ordinal) for j in range(lane, min(lane + 2, len(batch)))]}
                    )
                program.append({"valu": [("multiply_add", 48, 16, 32, 24)]})
                selectors[len(program)] = batch
                program.append({"valu": [("%", 56, 48, 40)]})

        seen, loads = set(), []
        selected = []

        class Probe(model.Machine):
            def store(self, core, *slot):
                address = core.scratch[slot[1]]
                if address in seen:
                    raise ValueError("diagnostic stored two payloads at one word")
                seen.add(address)
                return super().store(core, *slot)

            def step(self, instructions, core):
                super().step(instructions, core)
                if (row := probes.get(core.pc - 1)) is not None:
                    observed = tuple(core.scratch[8 + lane] for lane in row.ports)
                    if observed != expected[row.depth, row.ordinal]:
                        raise ValueError("physical VLOAD did not recover the expected tree roles")
                    loads.append(row.start)
                if (batch := selectors.get(core.pc - 1)) is not None:
                    for lane, record in enumerate(batch):
                        if core.scratch[48 + lane] != record.start:
                            raise ValueError("common literal and ordinal produced a different absolute pointer")
                        port = placement.deep.root_nonzero if core.scratch[56 + lane] else placement.deep.root_zero
                        if port != record.ports[0]:
                            raise ValueError("VALU remainder did not select the certified root port")
                        selected.append(record.start)

        engine = Probe(memory, program, model.DebugInfo({}))
        engine.run()
        if seen != set(addresses) or loads != [row.start for row in rows]:
            raise ValueError("diagnostic store or VLOAD coverage differs from the layout")
        if selectors and len(selected) != 1 << shape.deep_depth:
            raise ValueError("diagnostic modulo coverage does not match the deep records")
        if any(
            before != after for i, (before, after) in enumerate(zip(snapshot, engine.mem, strict=True)) if i not in seen
        ):
            raise ValueError("diagnostic unexpectedly changed an unleased word")
        replays.append(
            {
                "header_words": forest_p,
                "size": len(memory),
                "stores": len(seen),
                "vloads": len(loads),
                "root_remainders": len(selected),
                "pointer_fma_vectors": len(selectors),
            }
        )
    if (max(first for first, _ in input_spans), min(last for _, last in input_spans)) != (lo, hi):
        raise ValueError("computed shared payload span differs from the benchmark headers")

    return {
        "common_span": [lo, hi],
        "payload_words": len(addresses),
        "minimum_load_start": min(row.start for row in rows),
        "maximum_load_stop": max(row.start + VLEN for row in rows),
        "absolute_pointer_setup": (
            {
                "base": placement.deep.start,
                "stride": shape.deep_stride,
                "modulus": placement.deep.modulus,
                "scalar_literals": 3,
                "vector_broadcasts": 3,
                "per_vector_pointer_fma": 1,
                "per_vector_remainder": 1,
                "base_minus_index_pointer": [placement.deep.start - first for first, _ in input_spans],
                "root_port_changes_with_one_word_shift": sum(
                    placement.deep.root_port(row.start) != placement.deep.root_port(row.start + 1)
                    for row in rows
                    if row.depth == shape.deep_depth
                ),
            }
            if placement.deep.modulus
            else None
        ),
        "replays": replays,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--height", type=int, default=10)
    parser.add_argument("--batch", type=int, default=256)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--shallow-depth", type=int, default=3)
    parser.add_argument("--deep-depth", type=int, default=7)
    parser.add_argument("--deep-stride", type=int, default=4)
    parser.add_argument("--maximum-modulus", type=int, default=8)
    parser.add_argument("--compare-pitch", type=int, default=64)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        shape = Geometry(args.height, args.batch, args.rounds, args.shallow_depth, args.deep_depth, args.deep_stride)
        solutions = discover(shape, maximum_modulus=args.maximum_modulus)
        report = {
            "geometry": asdict(shape),
            "maximum_modulus": args.maximum_modulus,
            "solutions_by_pitch": dict(sorted(Counter(p.pitch for p in solutions).items())),
            "solutions_by_modulus": dict(sorted(Counter(p.deep.modulus for p in solutions).items())),
            "comparison": {
                "pitch": args.compare_pitch,
                "solutions": sum(p.pitch == args.compare_pitch for p in solutions),
                "constant_root_solutions": sum(p.deep.modulus == 0 for p in solutions),
            },
            "solutions": [asdict(p) for p in solutions],
        }
        if solutions:
            report["witness"] = asdict(solutions[0])
            report["checked"] = verify(shape, solutions[0])
        content = json.dumps(report, indent=2) + "\n"
        if args.out:
            with args.out.open("x") as file:
                file.write(content)
        print(content, end="")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
