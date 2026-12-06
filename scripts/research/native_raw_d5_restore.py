"""Audit retention of native raw setup loads for a protected tree-bank restore."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random

import problem as local
from scripts.inspect_schedule import Schedule, slot_effects
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.parent_field_liveness import Calendar
from upstream.tests import frozen_problem as frozen

TAPE_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
SEEDS = (123, 9241)
START, END = 71, 738
LAYOUTS = {"original": ((74, 186), (255, 367)), "pack_aligned": ((71, 183), (255, 367))}


def image(abi, kernel, seed):
    state = random.getstate()
    try:
        random.seed(seed)
        forest = abi.Tree.generate(kernel["forest_height"])
        inputs = abi.Input.generate(forest, kernel["batch_size"], kernel["rounds"])
        return abi.build_mem_image(forest, inputs)
    finally:
        random.setstate(state)


def loads(bundle, scratch):
    for slot in bundle.get("load", ()):
        match slot:
            case ["const", *_]:
                continue
            case ["load", _, base]:
                yield slot, range(scratch[base], scratch[base] + 1)
            case ["vload", _, base]:
                yield slot, range(scratch[base], scratch[base] + 8)
            case _:
                raise ValueError(f"unsupported load {slot}")


def trace(abi, kernel, seed):
    code = kernel["instrs"]
    mem = image(abi, kernel, seed)
    machine = abi.Machine(mem, code, abi.DebugInfo({}), n_cores=1)
    machine.enable_debug = machine.enable_pause = False
    core = machine.cores[0]
    tree = mem[4]
    setup, traffic, checkpoints = {}, set(), {}
    for tick, bundle in enumerate(code):
        for slot, addresses in loads(bundle, core.scratch):
            if tick < START and slot[0] == "vload":
                lo = addresses.start
                if tree <= lo and lo + 8 <= mem[5] and machine.mem[lo : lo + 8] == mem[lo : lo + 8]:
                    setup[tick, "load", tuple(slot)] = lo - tree
            if START <= tick <= END:
                traffic.update(address - tree for address in addresses)
        if START <= tick <= END:
            for opcode, addr, _ in bundle.get("store", ()):
                lo = core.scratch[addr] - tree
                traffic.update(range(lo, lo + (8 if opcode == "vstore" else 1)))
        machine.step(bundle, core)
        if tick in (START - 1, END):
            checkpoints[tick] = core.scratch[:]
    return setup, traffic, checkpoints


def phase_live(cal, kept, horizon):
    reads = [0] * (horizon + 1)
    writes = [0] * (horizon + 1)
    for (birth, _, _), (tokens, _) in cal.effects.items():
        for token in tokens:
            last = max((entry[0][0] for entry in cal.uses[token]), default=birth)
            if token in kept:
                last = max(last, END + 1)
            if last > birth:
                reads[birth + 1] += 1
                reads[last + 1] -= 1
            writes[birth] += 1
            writes[max(birth + 1, last)] -= 1
    # An initialized physical zero at one address is independent of any
    # other address. Count each no-definition live-in through its own last read.
    live_ins = {}
    for (tick, _, _), (_, inputs) in sorted(cal.effects.items()):
        for addr, tokens in inputs:
            for i, token in enumerate(tokens):
                if token == 0:
                    live_ins[addr + i] = tick
    for last in live_ins.values():
        reads[0] += 1
        reads[last + 1] -= 1
        writes[0] += 1
        writes[last] -= 1
    read_live = write_live = 0
    result = []
    for tick in range(horizon):
        read_live += reads[tick]
        write_live += writes[tick]
        result.append((read_live, write_live))
    return result


def coverage(setup, banks):
    words = {word for lo, hi in banks for word in range(lo, hi)}
    hits = Counter()
    selected = []
    for key, lo in sorted(setup.items(), key=lambda pair: pair[1]):
        projected = words.intersection(range(lo, lo + 8))
        if projected:
            hits.update(projected)
            selected.append((key, lo, sorted(projected)))
    if set(hits) != words or set(hits.values()) != {1}:
        raise ValueError("native VLOADs do not uniquely cover the lease")
    return words, selected


def run(tape_path, ssa_path, diagnostic=False):
    tape_bytes, ssa_bytes = tape_path.read_bytes(), ssa_path.read_bytes()
    if sha256(tape_bytes).hexdigest() != TAPE_SHA or sha256(ssa_bytes).hexdigest() != SSA_SHA:
        raise ValueError("the diagnostic requires the pinned native tape and SSA export")
    native, ssa = json.loads(tape_bytes), json.loads(ssa_bytes)
    code = native["instrs"]
    cal = Calendar(code)
    base_setup = None
    samples = {}
    for abi in (frozen, local):
        for seed in SEEDS:
            setup, traffic, checkpoints = trace(abi, native, seed)
            if base_setup is None:
                base_setup = setup
            if setup != base_setup:
                raise ValueError("raw setup layout differs across replay samples")
            samples[abi.__name__, seed] = (traffic, checkpoints)
    used = {
        i
        for bundle in code
        for engine, slots in bundle.items()
        for slot in slots
        for area in slot_effects(engine, slot)
        for lo, count in area
        for i in range(lo, lo + count)
    }
    highest = max(used)
    horizon = len(code) + 1
    base_live = phase_live(cal, {}, horizon)
    outputs = {}
    selected_aligned = None
    shape = Schedule(ssa)
    lowered = {
        (row["cycle"], row["engine"], tuple([row["slot"][0], *map(int, row["slot"][1:])])): i
        for i, row in enumerate(shape.lowered)
    }
    for name, banks in LAYOUTS.items():
        words, selected = coverage(base_setup, banks)
        if any(traffic & words for traffic, _ in samples.values()):
            raise ValueError("sampled native tape accesses leased words")
        move, rows = {}, []
        for pos, (key, lo, targets) in enumerate(selected):
            tokens, _ = cal.effects[key]
            raw = key[2]
            target = highest + 1 + 8 * pos
            move.update(zip(tokens, range(target, target + 8)))
            owner, role = shape.owner[lowered[key]]
            src = shape.ssa[owner]
            value = shape.values[src["dest"]]
            rows.append(
                {
                    "tree_start": lo,
                    "targets": targets,
                    "fringe": sorted(set(range(lo, lo + 8)) - set(targets)),
                    "cycle": key[0],
                    "physical_slot": raw,
                    "ssa_id": owner,
                    "role": role,
                    "destination": src["dest"],
                    "address_sources": src["srcs"],
                    "ssa_lane_aliases": value.lanes,
                    "exported_interval": [value.start, value.end],
                    "last_native_read_by_lane": [
                        max((read[0][0] for read in cal.uses[token]), default=None) for token in tokens
                    ],
                    "alternate_scratch_start": target,
                }
            )
        extended = phase_live(cal, move, horizon)
        output = {
            "banks": banks,
            "words": len(words),
            "packs": rows,
            "added_raw_words": len(move),
            "highest_fresh_word": max(move.values()),
            "baseline_phase_peaks": [max(row[i] for row in base_live) for i in range(2)],
            "retained_phase_peaks": [max(row[i] for row in extended) for i in range(2)],
            "retained_peak_ticks": [max(range(horizon), key=lambda t: extended[t][i]) for i in range(2)],
        }
        if max(move.values()) < local.SCRATCH_SIZE:
            edits, error = cal.rehome(move)
            output["retarget_error"] = error
            output["retarget_edits"] = len(edits) if edits is not None else None
            output["edited_engines"] = dict(Counter(engine for _, engine, _ in edits)) if edits is not None else None
            if name == "pack_aligned" and edits is not None:
                selected_aligned = rows, edits
        outputs[name] = output
    if selected_aligned is None:
        raise ValueError("the pack-aligned raw values cannot be retargeted")
    rows, edits = selected_aligned
    symbolic = [prove_origins(abi, native, outputs) for abi in (frozen, local)]
    result = {
        "tape_sha256": TAPE_SHA,
        "ssa_sha256": SSA_SHA,
        "physical_highest_scratch": highest,
        "hardware_scratch_words": local.SCRATCH_SIZE,
        "exported_peak": ssa["peak_live_words"],
        "exported_section_peak": ssa["section_check_peak"],
        "tree_samples": {abi.__name__: list(SEEDS) for abi in (frozen, local)},
        "layouts": outputs,
        "symbolic_provenance": symbolic,
        "base_pointer_candidates_after_738": [
            i
            for i in range(highest + 1)
            if all(
                snapshot[END][i] == (7 if abi == frozen.__name__ else 8) for (abi, _), (_, snapshot) in samples.items()
            )
        ],
    }

    tape_bytes = None
    if diagnostic:
        result["diagnostic"], tape_bytes = run_diagnostic(native, rows, edits)
    return result, tape_bytes


def symbolic_state(abi, kernel):
    mem = image(abi, kernel, SEEDS[0])
    tree, slab, values = mem[4:7]
    if any(mem[slab:values]):
        raise ValueError("symbolic provenance expects the benchmark's zero entry indices")
    scratch = [constant(0)] * abi.SCRATCH_SIZE
    memory = [
        constant(value) if index < tree or slab <= index < values else Word(origin=index)
        for index, value in enumerate(mem)
    ]
    return (tree, slab), scratch, memory


def prove_origins(abi, kernel, outputs):
    (tree, slab), scratch, memory = symbolic_state(abi, kernel)
    all_origins = {}
    for placement in outputs.values():
        for row in placement["packs"]:
            all_origins[row["cycle"], row["physical_slot"][1]] = row["tree_start"]
    banks = {name: [set(range(tree + lo, tree + hi)) for lo, hi in spans] for name, spans in LAYOUTS.items()}
    leased = set().union(*(bank for spans in banks.values() for bank in spans))
    first_read = {name: [None] * len(spans) for name, spans in banks.items()}
    observed = set()
    for tick, bundle in enumerate(kernel["instrs"]):
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        for _, dest, _ in (slot for slot in bundle.get("load", ()) if slot[0] == "vload"):
            if (tick, dest) in all_origins:
                origin = tree + all_origins[tick, dest]
                if [event.scratch_writes[dest + i] for i in range(8)] != [Word(origin=origin + i) for i in range(8)]:
                    raise ValueError(f"{abi.__name__}: raw origin proof failed at {tick=} {dest=}")
                observed.add((tick, dest))
        if START <= tick <= END and (event.reads | event.stores) & leased:
            raise ValueError(f"{abi.__name__}: lease has a possible native access at {tick}")
        if tick > END:
            for name, spans in banks.items():
                for pos, bank in enumerate(spans):
                    if first_read[name][pos] is None and event.reads & bank:
                        first_read[name][pos] = tick
        commit(event, scratch, memory)
        if tick in (START - 1, END) and (scratch[5].const, scratch[6].const) != (tree, slab):
            raise ValueError("the original header pointers are unavailable at a lease boundary")
        if tick > END and all(t is not None for ticks in first_read.values() for t in ticks):
            break
    if observed != set(all_origins):
        raise ValueError("not all selected setup packs were proved")
    return {
        "abi": abi.__name__,
        "tree_base": tree,
        "slab_base": slab,
        "unique_raw_packs": len(observed),
        "protected_ticks": [START, END],
        "first_possible_read_after_lease": first_read,
        "precondition": "benchmark header constants and initial zero indices",
    }


def prove_restore(abi, kernel, code, start, resume):
    (tree, _), scratch, memory = symbolic_state(abi, kernel)
    leased = {tree + rel for rel in record_fields()}
    recovered = set()
    stores = 0
    for tick, bundle in enumerate(code[:resume]):
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        if tick >= start:
            writes = event.memory_writes
            if event.definite != writes.keys() or recovered & writes.keys() or not writes.keys() <= leased:
                raise ValueError("ambiguous, repeated or out-of-bank restore word")
            if any(word != Word(origin=address) for address, word in writes.items()):
                raise ValueError(f"{abi.__name__}: restore is not the initially loaded raw word at {tick}")
            recovered.update(writes)
            stores += len(bundle.get("store", ()))
        commit(event, scratch, memory)
    if recovered != leased or stores != 28:
        raise ValueError("raw restore does not cover the lease in exactly 28 stores")
    return {"abi": abi.__name__, "original_words_proved": len(recovered), "vector_stores": stores}


def record_fields():
    fields = {}
    for row in range(32):
        start = 71 + 7 * (row & 15) + 184 * (row >> 4)
        for column in range(3):
            fields[start + column] = ("load", 24 + 3 * row + column)
        for q in range(4):
            fields[start + 3 + q] = ("pointer", 120 + 3 * (4 * row + 3 - q))
    return fields


def run_diagnostic(kernel, rows, edits):
    """Insert a D5 lease and raw restore into a copy of the captured native tape."""
    original = kernel["instrs"]
    captured = deepcopy(original)
    for (tick, engine, index), slot in edits.items():
        captured[tick][engine][index] = slot
    fields = record_fields()
    # Scratch 5 and 6 are proven header pointers by both symbolic runs.
    # These globally untouched words are above the 28 retained raw vectors.
    result = max(row["alternate_scratch_start"] for row in rows) + 8
    pointer = result + 8
    if pointer >= local.SCRATCH_SIZE:
        raise ValueError("staging scratch does not fit")
    placement = []
    for row in rows:
        lo = row["tree_start"]
        for lane in range(8):
            kind, offset = fields[lo + lane]
            if kind == "pointer":
                placement.append({"flow": [["add_imm", result + lane, 6, offset]]})
            else:
                placement.append({"flow": [["add_imm", pointer, 6, offset]]})
                placement.append({"load": [["load", result + lane, pointer]]})
        placement.append({"flow": [["add_imm", pointer, 5, lo]]})
        placement.append({"store": [["vstore", pointer, result]]})
    restore = [{"flow": [["add_imm", pointer, 5, rows[0]["tree_start"]]]}]
    for index, row in enumerate(rows):
        bundle = {"store": [["vstore", pointer, row["alternate_scratch_start"]]]}
        if index + 1 < len(rows):
            # VSTORE consumes the old pointer before this bundle writes the next pointer.
            bundle["flow"] = [["add_imm", pointer, 5, rows[index + 1]["tree_start"]]]
        restore.append(bundle)
    code = captured[:START] + placement + captured[START : END + 1] + restore + captured[END + 1 :]
    samples = []
    entry, exit_cut = START, END + 1
    placed = entry + len(placement)
    restore_start = exit_cut + len(placement)
    resumed = restore_start + len(restore)
    restores_proved = [prove_restore(abi, kernel, code, restore_start, resumed) for abi in (frozen, local)]
    live = phase_live(Calendar(code), {}, len(code) + 1)
    for abi in (frozen, local):
        for seed in SEEDS:
            memory = image(abi, kernel, seed)
            tree, slab, values = memory[4:7]
            baseline, plain = replay_memory(abi, original, memory, {entry, exit_cut})
            candidate, injected = replay_memory(abi, code, memory, {entry, placed, restore_start, resumed})
            if injected[entry] != plain[entry] or injected[resumed] != plain[exit_cut] or candidate != baseline:
                raise ValueError(f"{abi.__name__}/{seed}: full-memory entry, resume or end differs")
            for patched_tick, native_tick in ((placed, entry), (restore_start, exit_cut)):
                expected = plain[native_tick][:]
                for relative, (kind, offset) in fields.items():
                    expected[tree + relative] = plain[entry][slab + offset] if kind == "load" else slab + offset
                if injected[patched_tick] != expected:
                    raise ValueError(f"{abi.__name__}/{seed}: D5 record or frame differs at {patched_tick}")
            reference = list(abi.reference_kernel2(memory[:]))[-1]
            if candidate[values : values + kernel["batch_size"]] != reference[values : values + kernel["batch_size"]]:
                raise ValueError(f"{abi.__name__}/{seed}: reference Values differ")
            samples.append({"abi": abi.__name__, "seed": seed, "full_memory_matches": True})
    tape_bytes = json.dumps(kernel | {"instrs": code}, separators=(",", ":")).encode()
    return {
        "description": "fixed-tape diagnostic; original D5 consumers keep their existing locations",
        "base_ticks": len(original),
        "diagnostic_ticks": len(code),
        "placement_ticks": len(placement),
        "placement_slots": count_slots(placement),
        "restore_ticks": len(restore),
        "restore_slots": count_slots(restore),
        "highest_scratch": pointer,
        "phase_peaks": [max(row[i] for row in live) for i in range(2)],
        "symbolic_restore": restores_proved,
        "diagnostic_sha256": sha256(tape_bytes).hexdigest(),
        "samples": samples,
    }, tape_bytes


def replay_memory(abi, code, memory, cuts):
    machine = abi.Machine(memory[:], code, abi.DebugInfo({}), n_cores=1)
    machine.enable_debug = machine.enable_pause = False
    snapshots = {}
    core = machine.cores[0]
    for tick, bundle in enumerate(code):
        if tick in cuts:
            snapshots[tick] = machine.mem[:]
        machine.step(bundle, core)
    return machine.mem, snapshots


def count_slots(code):
    return dict(Counter(engine for bundle in code for engine, slots in bundle.items() for _ in slots))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tape", type=Path)
    ap.add_argument("ssa", type=Path)
    ap.add_argument("--output-dir", type=Path, required=True, help="new directory for the receipt and optional tape")
    ap.add_argument("--diagnostic", action="store_true")
    args = ap.parse_args()
    if args.output_dir.exists() or args.output_dir.is_symlink():
        ap.error("--output-dir must be new")
    result, tape_bytes = run(args.tape, args.ssa, args.diagnostic)
    args.output_dir.mkdir()
    if tape_bytes is not None:
        with (args.output_dir / "restore-tape.json").open("xb") as output:
            output.write(tape_bytes)
    with (args.output_dir / "receipt.json").open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
