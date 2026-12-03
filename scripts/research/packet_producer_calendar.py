"""Screen packet constructor layouts and issue calendars on a physical control tape."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
import hashlib
from itertools import groupby, permutations, product
import json
from pathlib import Path

from scripts.kernel_lift import CAP, VLEN
from scripts.research.retiming_memory_flow import (
    ChildParentTable,
    ExtendedHeader,
    load_lanes_read,
    prove_packet_table,
)
from scripts.research.retiming_price_certificate import issue_resources
from verification.memory_alias import KOp, MemLayout, SymbolicKernel


@dataclass(frozen=True)
class Tile:
    child_base: int
    parents: tuple[int, ...]
    starts: tuple[int, ...]
    ports: tuple[tuple[int, int, int], ...]


def dense_tiles(width: int = VLEN):
    """Enumerate dense tiles and allow unused VLOAD lanes to cross either edge."""
    if width < 2 or width % 2:
        raise ValueError("an even vector width is required")
    rows = width // 2
    cells = set(range(3 * rows))
    for child_base in range(rows + 1):
        children = set(range(child_base, child_base + width))
        for parents in permutations(sorted(cells - children)):
            windows = []
            for row, parent in enumerate(parents):
                left = child_base + 2 * row
                minimum = max(left + 1, parent) - width + 1
                windows.append(range(minimum, min(left, parent) + 1))
            for starts in product(*windows):
                ports = tuple(
                    (child_base + 2 * row - start, child_base + 2 * row + 1 - start, parent - start)
                    for row, (parent, start) in enumerate(zip(parents, starts, strict=True))
                )
                yield Tile(child_base, parents, starts, ports)


def port_counts(tile: Tile):
    return tuple(len(set(fields)) for fields in zip(*tile.ports, strict=True))


def choose_tile():
    choices = list(dense_tiles())
    child_fixed = [tile for tile in choices if port_counts(tile)[:2] == (1, 1)]
    tile = min(child_fixed, key=lambda tile: (port_counts(tile)[2], max(0, -min(tile.starts))))
    return tile, {
        "dense_layouts": len(choices),
        "fixed_roles": sum(port_counts(tile) == (1, 1, 1) for tile in choices),
        "minimum_parent_ports_with_fixed_children": port_counts(tile)[2],
        "tile": {
            "child_base": tile.child_base,
            "parents": tile.parents,
            "starts": tile.starts,
            "ports": tile.ports,
        },
    }


@dataclass
class Constructor:
    ops: list[KOp]
    stores: dict[int, int]
    folds: dict[int, int]
    sources: dict[int, int]
    scalar_constant: int
    vector_constant: int
    definitions: list[dict[int, int]]

    def ready(self, op: int, word: int) -> int:
        return self.ops[self.definitions[op][word]].cycle + 1


def reaching_definitions(ops: list[KOp]) -> list[dict[int, int]]:
    reads = []
    last = {}
    for _, group in groupby(ops, key=lambda op: op.cycle):
        updates = {}
        for op in group:
            reads.append({word: last[word] for word in op.reads if word in last})
            updates.update(dict.fromkeys(op.writes, op.index))
        last.update(updates)
    return reads


def identify(tape: list[dict], layout: MemLayout, table: ChildParentTable, first_load: int) -> Constructor:
    sym = SymbolicKernel(tape, layout).run()
    definitions = reaching_definitions(sym.ops)
    proved = prove_packet_table(sym, {first_load}, load_lanes_read(sym.ops), table)
    table_begin = layout.idx_p + table.first_index_offset
    table_end = table_begin + 3 * table.records
    stores = {}
    folds = {}
    sources = {}
    constants = set()
    for store in sym.ops:
        if store.mem != "store":
            continue
        address = sym.terms.const_value(store.mem_addr)
        if address is None or not table_begin <= address < table_end:
            continue
        if store.slot[0] != "vstore":
            raise ValueError("expected a vector store in the original constructor")
        offset = address - table_begin
        stores[store.index] = offset
        for lane, word in enumerate(store.reads[1:]):
            cell = offset + lane
            fold = sym.ops[definitions[store.index][word]]
            if fold.engine != "alu" or fold.slot[0] != "^":
                raise ValueError("expected a scalar XOR in the original constructor")
            raw = [reg for reg in fold.reads if sym.ops[definitions[fold.index][reg]].slot[0] == "vload"]
            if len(raw) != 1:
                raise ValueError("expected exactly one source tree VLOAD")
            raw_reg = raw[0]
            load = sym.ops[definitions[fold.index][raw_reg]]
            base = sym.terms.const_value(load.mem_addr) - layout.forest_p
            row, role = divmod(cell, 3)
            required = table.source_words(table.first_index_offset + 3 * row)[role]
            if required != base + raw_reg - load.slot[1] or sources.get(base, load.index) != load.index:
                raise ValueError("unexpected tree word or split source block")
            constants.update(definitions[fold.index][reg] for reg in fold.reads if reg != raw_reg)
            sources[base] = load.index
            folds[cell] = fold.index

    if len(stores) != proved["table_stores"] or len(folds) != 3 * table.records or len(constants) != 1:
        raise ValueError("expected one complete constructor using a shared XOR constant")
    scalar_constant = constants.pop()
    vectors = [
        op.index
        for op in sym.ops
        if op.slot[0] == "vbroadcast" and list(definitions[op.index].values()) == [scalar_constant]
    ]
    if not vectors:
        raise ValueError("no native broadcast of the fold constant")
    return Constructor(sym.ops, stores, folds, sources, scalar_constant, vectors[0], definitions)


@dataclass(frozen=True)
class Issue:
    engine: str
    ready: int
    predecessors: tuple[int, ...]
    presence: object
    hint: int | None


def make_calendar(source, table, tile, deadline, deterministic_time, layout_mode, projected, move_loads):
    from ortools.sat.python import cp_model

    if table.records % len(tile.parents) or (table.first_parent + 1) % VLEN:
        raise ValueError("tree blocks must align with the four-row producer tiles")
    model = cp_model.CpModel()
    jobs: list[Issue] = []
    removal = set(source.stores) | set(source.folds.values())
    if move_loads:
        removal.update(source.sources.values())
    prefix = [op for op in source.ops if op.cycle < deadline and op.index not in removal]
    fixed_demands, capacity = issue_resources([(op.engine, op.slot) for op in prefix], CAP, projected)
    fixed = Counter()
    for op, demand in zip(prefix, fixed_demands, strict=True):
        for resource, count in demand.items():
            fixed[op.cycle, resource] += count

    def add(engine, ready, predecessors=(), presence=None, hint=None):
        index = len(jobs)
        jobs.append(Issue(engine, ready, tuple(predecessors), presence, hint))
        return index

    loads = {}
    for base, site in sorted(source.sources.items()):
        op = source.ops[site]
        if move_loads:
            loads[base] = add("load", source.ready(site, op.slot[2]), hint=op.cycle)
        else:
            loads[base] = op.cycle

    def fold(engine, word, presence=None, hint=None):
        base = table.first_parent + (word - table.first_parent) // VLEN * VLEN
        load = loads[base]
        constant = source.scalar_constant if engine == "alu" else source.vector_constant
        ready = source.ops[constant].cycle + 1
        if move_loads:
            return add(engine, ready, (load,), presence, hint)
        return add(engine, max(ready, load + 1), presence=presence, hint=hint)

    words = {}
    encodings = []
    for row in range(table.records):
        parent = table.first_parent + row
        if layout_mode == "native":
            for role, word in enumerate((2 * parent + 1, 2 * parent + 2, parent)):
                cell = 3 * row + role
                words[cell] = [fold("alu", word, hint=source.ops[source.folds[cell]].cycle)]
            continue
        tile_index, local = divmod(row, len(tile.parents))
        tile_base = tile_index * 3 * len(tile.parents)
        parent_cell = tile_base + tile.parents[local]
        words[parent_cell] = [fold("alu", parent)]
        if local == 0:
            vectorized = None
            if layout_mode == "mixed":
                vectorized = model.new_bool_var(f"vectorize_{row}")
                encodings.append(vectorized)
                model.add_hint(vectorized, False)
            child = 2 * parent + 1
            vector = fold("valu", child, vectorized)
            for lane in range(VLEN):
                cell = tile_base + tile.child_base + lane
                words[cell] = [vector]
                if vectorized is not None:
                    words[cell].append(fold("alu", child + lane, ~vectorized))

    stores = {}
    for site, base in sorted(source.stores.items()):
        op = source.ops[site]
        producers = sorted({index for cell in range(base, base + VLEN) for index in words[cell]})
        stores[base] = add("store", source.ready(site, op.slot[1]), producers, hint=op.cycle)

    clocks = []
    intervals = defaultdict(list)
    demands = defaultdict(list)
    costs = []
    for i, job in enumerate(jobs):
        clock = model.new_int_var(job.ready, deadline - 1, f"issue_{i}")
        clocks.append(clock)
        if job.hint is not None:
            model.add_hint(clock, job.hint)
        for pred in job.predecessors:
            active = [p for p in (job.presence, jobs[pred].presence) if p is not None]
            model.add(clock >= clocks[pred] + 1).only_enforce_if(active)
        if job.presence is None:
            interval = model.new_fixed_size_interval_var(clock, 1, f"at_{i}")
        else:
            interval = model.new_optional_fixed_size_interval_var(clock, 1, job.presence, f"at_{i}")
        need = {job.engine: 1}
        if projected and job.engine == "alu":
            need["arithmetic lanes"] = 1
        elif projected and job.engine == "valu":
            need = {"arithmetic lanes": VLEN}
        costs.append(need)
        for engine, d in need.items():
            intervals[engine].append(interval)
            demands[engine].append(d)

    for (tick, engine), count in sorted(fixed.items()):
        intervals[engine].append(model.new_fixed_size_interval_var(tick, 1, f"pinned_{engine}_{tick}"))
        demands[engine].append(count)
    for engine, slots in intervals.items():
        model.add_cumulative(slots, demands[engine], capacity[engine])

    latest = model.new_int_var(0, deadline - 1, "complete")
    model.add_max_equality(latest, [clocks[i] for i in stores.values()])
    model.add_hint(latest, max(source.ops[i].cycle for i in source.stores))
    if encodings:
        screen = resource_screen(source, table, deadline)
        limit = "projected_synchronous_octets_before_read" if projected else "fixed_physical_valu_slots"
        model.add(sum(encodings) <= screen[limit])
        model.maximize(sum(encodings))
    else:
        model.minimize(latest)
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = deterministic_time
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    report = {
        "layout": layout_mode,
        "move_immutable_loads": move_loads,
        "project_synchronous_shift": projected,
        "status": solver.status_name(status),
        "consumed_deterministic_time": solver.response_proto.deterministic_time,
        "branches": solver.num_branches,
        "objective": "maximum vector tiles" if encodings else "minimum last store",
        "bound": solver.best_objective_bound,
    }
    if status == cp_model.OPTIMAL or status == cp_model.FEASIBLE:
        chosen = {i for i, job in enumerate(jobs) if job.presence is None or solver.boolean_value(job.presence)}
        clock_values = [solver.value(clock) for clock in clocks]
        for i in sorted(chosen):
            job, clock = jobs[i], clock_values[i]
            if not job.ready <= clock < deadline or any(
                clock <= clock_values[pred] for pred in job.predecessors if pred in chosen
            ):
                raise ValueError("invalid issue clocks")
            for engine, d in costs[i].items():
                fixed[clock, engine] += d
        if any(count > capacity[engine] for (_, engine), count in fixed.items()):
            raise ValueError("invalid issue calendar")
        report.update(
            last_store=solver.value(latest),
            selected_vector_tiles=sum(i in chosen and jobs[i].engine == "valu" for i in range(len(jobs))),
            stores={cell: clock_values[i] for cell, i in stores.items()},
        )
    return report


def resource_screen(source, table, deadline):
    removed = set(source.stores) | set(source.folds.values()) | set(source.sources.values())
    pinned = [op for op in source.ops if op.cycle < deadline and op.index not in removed]
    strict = deadline * CAP["valu"] - sum(op.engine == "valu" for op in pinned)
    demand, capacity = issue_resources([(op.engine, op.slot) for op in pinned], CAP, True)
    occupied = Counter()
    for op, need in zip(pinned, demand, strict=True):
        occupied[op.cycle] += need.get("arithmetic lanes", 0)
    first_child = 2 * table.first_parent + 1
    first_fold = max(
        source.ops[source.vector_constant].cycle + 1,
        min(
            source.ready(site, source.ops[site].slot[2]) for base, site in source.sources.items() if base >= first_child
        )
        + 1,
    )
    # Every fold is followed by at least one store before the first packet read.
    possible = sum((capacity["arithmetic lanes"] - occupied[tick]) // VLEN for tick in range(first_fold, deadline - 1))
    return {
        "fixed_physical_valu_slots": strict,
        "earliest_child_fold_bound": first_fold,
        "projected_synchronous_octets_before_read": possible,
        "required_octets": 2 * table.records // VLEN,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("manifest", type=Path, help="instruction digest, packet table and inspected gather IDs")
    parser.add_argument("--deterministic-time", type=float, default=2.0, help="CP-SAT budget per arm")
    args = parser.parse_args()
    try:
        if not 0 < args.deterministic_time < float("inf"):
            raise ValueError("expected a positive finite deterministic-time budget")
        raw = args.tape.read_bytes()
        kernel = json.loads(gzip.decompress(raw) if args.tape.suffix == ".gz" else raw)
        manifest = json.loads(args.manifest.read_bytes())
        tape = kernel["instrs"]
        digest = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        if digest != manifest["instruction_sha256"]:
            raise ValueError("instruction digest does not match the selected packet")
        first_load = min(manifest["loads"])
        table = ChildParentTable(**manifest["child_parent_table"])
        remaining = first_load
        for first_tick, bundle in enumerate(tape):
            remaining -= sum(map(len, bundle.values()))
            if remaining < 0:
                break
        else:
            raise ValueError("first gather operation is out of range")
        original = MemLayout.from_metadata(kernel)
        layouts = [original, ExtendedHeader(original.forest_height, original.batch_size, original.rounds)]
        constructors = [identify(tape[: first_tick + 1], layout, table, first_load) for layout in layouts]
        left, right = constructors
        attrs = ("stores", "folds", "sources", "scalar_constant", "vector_constant", "definitions")
        if any(getattr(left, key) != getattr(right, key) for key in attrs):
            raise ValueError("headers identify different constructor jobs")
        source = constructors[0]
        tile, geometry = choose_tile()
        end_of_footprint = 3 * table.records - 3 * len(tile.parents) + max(tile.starts) + VLEN
        if table.first_index_offset + min(tile.starts) < 0 or (
            table.first_index_offset + end_of_footprint > layouts[0].size - layouts[0].idx_p
        ):
            raise ValueError("selected tile exceeds the available indices/values backing")
        reports = []
        for mode, projected, move_loads in (
            ("native", False, False),
            ("tiled", False, True),
            ("tiled", True, True),
            ("mixed", False, True),
            ("mixed", True, True),
        ):
            reports.append(
                make_calendar(source, table, tile, first_tick, args.deterministic_time, mode, projected, move_loads)
            )
        arithmetic = sum(len(b.get("alu", ())) + VLEN * len(b.get("valu", ())) for b in tape)
        print(
            json.dumps(
                {
                    "instruction_sha256": digest,
                    "first_gather": first_tick,
                    "tree_loads": len(source.sources),
                    "aligned_stores": len(source.stores),
                    "arithmetic_lanes": arithmetic,
                    "arithmetic_lanes_after_deleting_all_payload_folds": arithmetic - len(source.folds),
                    "geometry": geometry,
                    "resources": resource_screen(source, table, first_tick),
                    "calendar": reports,
                },
                indent=2,
            )
        )
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
