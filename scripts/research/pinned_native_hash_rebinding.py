"""Try witnessed vector bindings on a fixed native control calendar."""

import argparse
from bisect import bisect_left
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.research.prove_woven_native import proof
from scripts.research.shallow_scratch_credit import audit, load_cut, woven_touched
from scripts.research.shallow_scratch_packets import replay


class Versions:
    """Trace committed scratch versions and all reads of each version."""

    def __init__(self, tape):
        self.slots = set()
        self.writes = defaultdict(list)
        self.readers = defaultdict(list)
        self.inputs = {}
        reaching = {}
        for tick, bundle in enumerate(tape):
            pending = {}
            for engine, row in bundle.items():
                if len(row) > SLOT_LIMITS[engine]:
                    raise ValueError("issue limit exceeded")
                for raw in row:
                    slot = tick, engine, tuple(raw)
                    if slot in self.slots:
                        raise ValueError("ambiguous physical slot")
                    self.slots.add(slot)
                    writes, reads = slot_effects(engine, raw)
                    words = tuple(word for first, size in reads for word in range(first, first + size))
                    self.inputs[slot] = [(word, reaching.get(word)) for word in words]
                    for word, writer in self.inputs[slot]:
                        self.readers[word, writer].append(slot)
                    for first, size in writes:
                        for word in range(first, first + size):
                            if not 0 <= word < SCRATCH_SIZE or word in pending:
                                raise ValueError("ambiguous or invalid write")
                            pending[word] = slot
                            self.writes[word].append(slot)
            reaching.update(pending)
        self.ticks = {word: [s[0] for s in slots] for word, slots in self.writes.items()}

    def neighbors(self, word, tick):
        slots = self.writes[word]
        ticks = self.ticks.get(word, ())
        position = bisect_left(ticks, tick)
        return slots, position

    def window(self, old, horizon):
        """Keep source versions and every outside reader of the destination versions."""
        if not old <= self.slots:
            raise ValueError("a selected scalar instruction is unavailable")
        first, last = 0, horizon - 1
        for lane in old:
            for word, writer in self.inputs[lane]:
                if writer in old:
                    return None
                if writer is not None:
                    first = max(first, writer[0] + 1)
                slots, position = self.neighbors(word, lane[0])
                next_writer = next((candidate for candidate in slots[position:] if candidate not in old), None)
                if next_writer is not None:
                    last = min(last, next_writer[0])

            dest = lane[2][1]
            slots, position = self.neighbors(dest, lane[0])
            if not slots or slots[position] != lane:
                raise ValueError("scalar witness does not own its output word")
            previous = slots[position - 1] if position else None
            if previous is not None:
                first = max(first, previous[0] + 1)
            first = max(first, *(reader[0] for reader in self.readers[dest, previous] if reader not in old), 0)
            last = min(last, *(reader[0] - 1 for reader in self.readers[dest, lane] if reader not in old), horizon - 1)
            if position + 1 < len(slots):
                last = min(last, slots[position + 1][0] - 1)
        return range(first, last + 1)


def restore_load_literals(tape, slots):
    """Restore literal LOAD encodings in new startup slots when the fixed prefix is full."""
    result = deepcopy(tape)
    versions = Versions(result)
    scalar_loads = []
    destinations = set()
    for slot in slots:
        tick, engine, instruction = slot
        opcode, dest, source, literal = instruction
        if (
            engine != "flow"
            or opcode != "add_imm"
            or versions.inputs[slot] != [(source, None)]
            or 0 not in versions.window({slot}, len(tape))
            or dest in destinations
        ):
            raise ValueError("literal cannot be restored before the pinned tape")
        destinations.add(dest)
        scalar_loads.append(["const", dest, literal])
        result[tick]["flow"].remove(list(instruction))
        if not result[tick]["flow"]:
            del result[tick]["flow"]
    width = SLOT_LIMITS["load"]
    prefix = [{"load": scalar_loads[i : i + width]} for i in range(0, len(scalar_loads), width)]
    return prefix + result


def vector_slot(scalars):
    """Read all lane addresses directly. A scattered view would need an adapter."""
    ordered = sorted((slot for _, _, slot in scalars), key=lambda slot: slot[1])
    if len(ordered) != VLEN or len({row[0] for row in ordered}) != 1:
        return None
    opcode, *base = ordered[0]
    for lane, (_, *words) in enumerate(ordered):
        if words != [word + lane for word in base]:
            return None
    return opcode, *base


def rebind(tape, graph, sites, count, *, insert_gaps=False):
    linear = deepcopy(tape)
    result = [bundle for row in linear for bundle in ({}, row)] if insert_gaps else linear
    matches = []
    for site in sites:
        scalars = {
            (2 * tick + 1 if insert_gaps else tick, engine, tuple(graph.slots[tick, engine, offset]))
            for tick, engine, offset in site["control_slots"]
        }
        vector = vector_slot(scalars)
        matches.append((site["owner"], scalars, vector))

    moved = []
    rejected = {}
    versions = Versions(result)
    for owner, scalar, vector in matches:
        if len(moved) == count:
            break
        if vector is None:
            rejected[owner] = "scattered_operands"
            continue
        window = versions.window(scalar, len(result))
        available = [t for t in window or () if len(result[t].get("valu", ())) < SLOT_LIMITS["valu"]]
        if not available:
            rejected[owner] = "no_free_vector_issue_in_version_window"
            continue
        target = min(
            available,
            key=lambda tick: (
                insert_gaps and tick % 2 == 0 and not result[tick],
                max(abs(tick - r[0]) for r in scalar),
                tick,
            ),
        )
        for tick, _, slot in scalar:
            result[tick]["alu"].remove(list(slot))
            if not result[tick]["alu"]:
                del result[tick]["alu"]
        result[target].setdefault("valu", []).append(list(vector))
        moved.append(
            {
                "owner": owner,
                "scalar_slots": sorted(scalar),
                "valu_slot": (target, vector),
                "version_window": [window.start, window.stop - 1],
            }
        )
        versions = Versions(result)
    if insert_gaps:
        issue = {}
        compact = []
        for old_tick, bundle in enumerate(result):
            if bundle:
                issue[old_tick] = len(compact)
                compact.append(bundle)
        for row in moved:
            tick, vector = row["valu_slot"]
            row["final_valu_slot"] = (issue[tick], vector)
        result = compact
    return result, moved, rejected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--control", type=Path, required=True, help="895 arm capture prefix")
    parser.add_argument("--candidate", type=Path, required=True, help="matched mixed capture prefix")
    parser.add_argument("--groups", type=int, nargs="+", required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--insert-gaps", action="store_true")
    parser.add_argument("--header", type=int, required=True, choices=(7, 8))
    args = parser.parse_args()
    control = load_cut(args.control)
    old, _ = control
    woven_edits = woven_touched(old, Path(f"docs/studies/native-woven-recipes/header-{args.header}.json"))
    matched = audit(control, args.candidate, args.groups, woven_edits)["matched_vector_sites"]
    patched, moved, rejected = rebind(old.model.instrs, old, matched, args.count, insert_gaps=args.insert_gaps)
    proof(patched, old.model.sched, args.header)
    replays = replay(patched, args.header, [], 16)
    kernel = json.loads(Path(f"{args.control}.kernel.json").read_bytes())
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "rebound.kernel.json").write_text(json.dumps(kernel | {"instrs": patched}) + "\n")
    receipt = {
        "target": args.count,
        "available_sites": len(matched),
        "rebound_sites": moved,
        "refused_sites": rejected,
        "bundles": len(patched),
        "replay": replays,
    }
    (args.out / "rebound.report.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"target": args.count, "rebound": len(moved), "bundles": len(patched)}))


if __name__ == "__main__":
    main()
