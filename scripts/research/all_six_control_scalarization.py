"""Place a common scalarized hash subset on the woven controls with extra issue time."""

import argparse
from pathlib import Path
import json

from problem import SLOT_LIMITS
from scripts.research.all_six_engine_options import digest, read
from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.prove_woven_native import proof
from scripts.research.shallow_scratch_packets import replay
from scripts.research.ssa_slot_cut import work


def path_for_header(tape, pc_map):
    path = []
    for tick in range(len(pc_map)):
        bundle = {}
        for engine, slots in tape[pc_map[str(tick)]].items():
            data = [list(row) for row in slots if row[0] not in ("cond_jump", "jump")]
            if data:
                bundle[engine] = data
        if not bundle:
            raise ValueError("layout control occupies a whole original issue bundle")
        path.append(bundle)
    return path


def lane_window(versions, original, alu, horizon):
    _, dest, *sources = alu
    tick = original[0]
    begin, end = 0, horizon - 1
    inputs = dict(versions.inputs[original])
    for source in sources:
        parent = inputs[source]
        if parent is not None:
            begin = max(begin, parent[0] + 1)
        writers, index = versions.neighbors(source, tick)
        later = next((node for node in writers[index:] if node != original), None)
        if later is not None:
            end = min(end, later[0])
    writers, index = versions.neighbors(dest, tick)
    if writers[index] != original:
        raise ValueError("vector issue does not own its scalar destination")
    previous = writers[index - 1] if index else None
    if previous is not None:
        begin = max(begin, previous[0] + 1)
    begin = max(begin, *(reader[0] for reader in versions.readers[dest, previous] if reader != original), 0)
    end = min(end, *(reader[0] - 1 for reader in versions.readers[dest, original]), horizon - 1)
    if index + 1 < len(writers):
        end = min(end, writers[index + 1][0] - 1)
    return range(begin, end + 1)


def fits_fixed(path, versions, option):
    """A capacitated matching is exact for the eight independent lane windows."""
    tick, engine, _ = option["site"]
    original = (tick, engine, tuple(option["valu"]))
    open_slots = [
        [
            (issue, ordinal)
            for issue in lane_window(versions, original, lane, len(path))
            for ordinal in range(SLOT_LIMITS["alu"] - len(path[issue].get("alu", ())))
        ]
        for lane in option["alu"]
    ]
    owned = {}

    def augment(lane, seen):
        for slot in open_slots[lane]:
            if slot in seen:
                continue
            seen.add(slot)
            if slot not in owned or augment(owned[slot], seen):
                owned[slot] = lane
                return True
        return False

    return all(augment(lane, set()) for lane in range(len(open_slots)))


def gap_side(versions, tick, option):
    """Find an adjacent gap needing neither a new scratch location nor a copy."""
    original = (tick, "valu", tuple(option["valu"]))
    before = after = True
    for _, dest, *inputs in option["alu"]:
        writers, index = versions.neighbors(dest, tick)
        previous = writers[index - 1] if index else None
        if any(reader[0] == tick and reader != original for reader in versions.readers[dest, previous]):
            before = False
        for source in inputs:
            writers, index = versions.neighbors(source, tick)
            if index < len(writers) and writers[index][0] == tick and writers[index] != original:
                after = False
    if before:
        return "before"
    return "after" if after else None


def timed_controls(paths, variants, common, count):
    versions = {header: Versions(path) for header, path in paths.items()}
    fixed = {
        header: [owner for owner, option in variants[header].items() if fits_fixed(path, versions[header], option)]
        for header, path in paths.items()
    }
    indices = {header: list(range(len(path))) for header, path in paths.items()}
    selected = []
    for owner in common:
        options = {header: variants[header][str(owner)] for header in paths}
        ticks = {header: indices[header][option["site"][0]] for header, option in options.items()}
        sides = {header: gap_side(versions[header], ticks[header], option) for header, option in options.items()}
        if None in sides.values():
            continue
        for header, option in options.items():
            tick = ticks[header]
            bundle = paths[header][tick]
            bundle["valu"].remove(option["valu"])
            if not bundle["valu"]:
                del bundle["valu"]
            if not bundle:
                raise ValueError("scalarized issue occupied a full old bundle")
            new_tick = tick + int(sides[header] == "after")
            paths[header].insert(new_tick, {"alu": option["alu"]})
            indices[header] = [issue + int(issue >= new_tick) for issue in indices[header]]
            versions[header] = Versions(paths[header])
        selected.append(owner)
        if len(selected) == count:
            return selected, fixed
    raise ValueError(f"only {len(selected)} common shifts fit with one extra bundle per shift")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--options", type=Path, required=True)
    parser.add_argument("--ownership", type=Path, required=True)
    parser.add_argument("--woven", type=Path, required=True)
    parser.add_argument("--arms", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    options, ownership, tape = read(args.options), read(args.ownership), read(args.woven)["instrs"]
    if digest(tape) != options["source_sha256"] or digest(tape) != ownership["woven_sha256"]:
        raise ValueError("timing inputs describe different woven tapes")
    traces = ownership["trials"][str(ownership["seeds"][0])]
    paths = {h: path_for_header(tape, traces[str(h)]["native_pc_by_tick"]) for h in (7, 8)}
    variants = {h: options["arms"][str(h)]["alternatives"] for h in paths}
    joint = options["both_layouts"]
    selected, fixed = timed_controls(paths, variants, joint["common_sites"], joint["minimum"]["count"])
    args.out.mkdir(parents=True, exist_ok=True)
    receipt = {}
    for header, path in paths.items():
        proof(path, read(args.arms / f"{header}.ssa.json"), header)
        checks = replay(path, header, [], 16)
        baseline = read(args.arms / f"{header}.kernel.json")
        output = args.out / f"control-{header}.kernel.json"
        output.write_text(json.dumps(baseline | {"instrs": path}) + "\n")
        receipt[header] = {
            "cycles": len(path),
            "replay": checks,
            "machine_to_ssa_proved": True,
            "individually_feasible_fixed_sites": fixed[header],
            "rebound_owners": selected,
            "work": work(
                (tick, engine, index)
                for tick, bundle in enumerate(path)
                for engine, slots in bundle.items()
                for index in range(len(slots))
            ),
        }
    (args.out / "control-replay.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
