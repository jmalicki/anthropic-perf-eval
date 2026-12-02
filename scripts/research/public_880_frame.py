"""Wrap the verified 880 donor in the stronger values-only frozen7 frame."""

import argparse
import json
import random
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.public_kernel_archive import MANIFEST, verify_program, write_new_or_equal
from scripts.research.frozen_frame_envelope import MASK, analyze, runs, scratch_liveness, words
from scripts.research.scratch_reuse_distance import trace
from solver.count_bounds.fragment_memory import FragmentMemory, WordRegion
from solver.count_bounds.memory_effects import Layout
from solver.count_bounds.replay import SEEDS, memory_matches
from upstream.tests import frozen_problem as machine

HEADER = (16, 2047, 256, 10, 7, 2054, 2310)
INDICES, VALUES = HEADER[5:]
IMAGE_SIZE = VALUES + 256
INITIAL_INDEX_READS = frozenset(range(2090, 2094))
SCRATCH_ZERO = 1437
SPILL_START = 2124
SPILLED = (0, 7, 14, 22, 30, *range(38, 158, 8))
RESIDENT = tuple(range(158, 254, 8))
TAIL = (254, 255)
TAIL_HOME = (1438, 1439)
BACKUPS = tuple(SPILL_START + 8 * i for i in range(len(SPILLED)))
SPILL_WORDS = frozenset(range(SPILL_START, SPILL_START + 8 * len(BACKUPS)))
INSERT_BEFORE = 42


class FrameError(ValueError):
    pass


class BackupHomeConflict(FrameError):
    pass


class ScratchClobber(FrameError):
    pass


def require(condition, message):
    if not condition:
        raise FrameError(message)


@dataclass
class FramedSchedule:
    donor: list[dict]
    added: list[dict]
    inserted: dict
    suffix: list[dict]


def load_donor(capture: Path) -> list[dict]:
    entry = json.loads(MANIFEST.read_bytes())["kernels"]["880"]
    return verify_program(json.loads(capture.read_bytes()), entry)


def abstract_entry() -> list[int | None]:
    """Use only the four entry-index assumptions the donor's proof requires."""
    entry = list(HEADER) + [None] * (IMAGE_SIZE - len(HEADER))
    for address in INITIAL_INDEX_READS:
        entry[address] = 0
    return entry


def prove_envelope(donor):
    events = analyze(donor, abstract_entry())
    readable = words(0, INDICES) | words(VALUES, 256)
    entry_index_reads, may_read, may_write, must_write = set(), set(), set(), set()
    last_touch = {}
    for tick, event in enumerate(events):
        reads = event.may_read
        entry_index_reads.update(reads - readable)
        readable.update(event.must_write)
        may_read.update(reads)
        may_write.update(event.may_write)
        must_write.update(event.must_write)
        last_touch.update(dict.fromkeys(reads | event.may_write, tick))
    protected = words(0, INDICES)
    require(entry_index_reads == INITIAL_INDEX_READS, "unexpected initial index reads")
    require(must_write & protected == may_write & protected == words(0, 256), "unexpected protected write envelope")
    require(not (may_read | may_write) & SPILL_WORDS, "donor can access the spill region")
    return events, last_touch, may_read, may_write


def entry_loads(donor, events):
    """Find existing vector loads that precede all possible source writes."""
    desired = set(SPILLED + RESIDENT + TAIL[:1])
    dirtied, sites = set(), {}
    for tick, (bundle, event) in enumerate(zip(donor, events, strict=True)):
        loads = iter(event.loads)
        for slot_no, slot in enumerate(bundle.get("load", ())):
            if slot[0] == "const":
                continue
            bases, width = next(loads)
            if width != 8 or len(bases) != 1:
                continue
            base = next(iter(bases))
            if base in desired and not words(base) & dirtied:
                sites.setdefault(base, (tick, "load", slot_no))
        dirtied.update(event.may_write)
        if sites.keys() == desired:
            return sites
    raise FrameError("donor lacks an original-value load for each backup")


def rebind_loads(
    donor,
    sites,
    *,
    spilled_homes=range(1200, 1320, 8),
    resident_homes=range(1440, 1536, 8),
    scratch_size=machine.SCRATCH_SIZE,
):
    """Rehome intact vector definitions, then compare every donor operand version."""
    issues, uses, _, mixed, operands = trace(donor)
    issue_ids = {(op.tick, op.engine, op.slot_number): i for i, op in enumerate(issues)}
    tape = deepcopy(donor)
    placements = (
        *zip(SPILLED[5:], spilled_homes, strict=True),
        *zip(RESIDENT, resident_homes, strict=True),
    )
    for base, home in placements:
        producer = issue_ids[sites[base]]
        op = issues[producer]
        require(producer not in mixed and op.width == 8, f"mixed source vector at word {base}")
        tape[op.tick][op.engine][op.slot_number][1] = home
        for consumer, operand, lane in uses[producer]:
            consumer_op = issues[consumer]
            field = (1 if consumer_op.engine == "store" else 2) + operand
            offset = consumer_op.slot[3] if consumer_op.slot[0] == "load_offset" else 0
            tape[consumer_op.tick][consumer_op.engine][consumer_op.slot_number][field] = home + lane - offset

    try:
        relocated_operands = trace(tape, scratch_size=scratch_size)[-1]
    except ValueError as error:
        raise BackupHomeConflict("relocated backups overlap the native scratch layout") from error
    if relocated_operands != operands:
        raise BackupHomeConflict("relocation changed a donor reaching definition")
    return tape


def scratch_home(writes, live, lo, hi, width, exclude=()):
    conflict = set.union(live[lo], *writes[lo : hi + 1]) | set(exclude)
    for start in range(512, SCRATCH_ZERO - width + 1):
        if not words(start, width) & conflict:
            return start
    raise FrameError(f"no contiguous {width}-word scratch home across bundles {lo}–{hi}")


def issue(bundle, engine, *slot):
    slots = bundle.setdefault(engine, [])
    require(len(slots) < machine.SLOT_LIMITS[engine], f"added {engine} capacity exceeded")
    slots.append(list(slot))


def initial_value_pointer(tape):
    candidates = [slot[1] for slot in tape[0].get("load", ()) if slot[0] == "const" and slot[2] == VALUES + 8]
    require(len(candidates) == 1, "missing unique initial pointer constant")
    return candidates[0]


def construct(
    donor,
    events,
    last_touch,
    *,
    spilled_homes=range(1200, 1320, 8),
    resident_homes=range(1440, 1536, 8),
    tail_homes=TAIL_HOME,
    pointer_base=1320,
    zero_word=SCRATCH_ZERO,
    scratch_size=machine.SCRATCH_SIZE,
):
    sites = entry_loads(donor, events)
    tape = rebind_loads(
        donor,
        sites,
        spilled_homes=spilled_homes,
        resident_homes=resident_homes,
        scratch_size=scratch_size,
    )
    added = [{} for _ in tape]
    inserted = {}
    placed = {base: tape[tick][engine][slot][1] for base, (tick, engine, slot) in sites.items()}

    # Build spill pointers from the fixed header values loaded by the donor.
    ptr = pointer_base
    step, offset, d2, d4, d8 = range(ptr + 20, ptr + 25)
    header = placed[0]
    issue(added[1], "alu", "-", step, initial_value_pointer(tape), header + 6)  # 2318 - 2310
    issue(added[1], "alu", "*", offset, header + 3, header + 4)  # 10 * 7
    issue(added[1], "alu", "+", d2, header, zero_word)
    issue(added[1], "alu", "+", d4, header, header)
    issue(added[2], "alu", "+", ptr, header + 5, offset)  # 2054 + 70
    issue(added[2], "alu", "+", d8, d4, d4)
    for j, source, stride in ((1, 0, step), (2, 0, d2), (4, 0, d4)):
        issue(added[3], "alu", "+", ptr + j, ptr + source, stride)
    for j, source, stride in ((3, 1, d2), (5, 1, d4), (6, 2, d4), (8, 0, d8)):
        issue(added[4], "alu", "+", ptr + j, ptr + source, stride)
    issue(added[5], "alu", "+", ptr + 7, ptr + 3, d4)
    issue(added[6], "alu", "+", ptr + 9, ptr + 1, d8)
    for j, tick in zip(range(10, 20), [7] * 2 + [12] * 8, strict=True):
        issue(added[tick], "alu", "+", ptr + j, ptr + j - 8, d8)

    spill_ticks = (3, 6, 11, 13, 14, None, None, 62, 63, 63, 64, 64, 65, 65, 74, 74, 79, 79, 80, 80)
    for i, (base, tick) in enumerate(zip(SPILLED, spill_ticks, strict=True)):
        issue(inserted if tick is None else added[tick], "store", "vstore", ptr + i, placed[base])
    for lane, home in enumerate(tail_homes):
        issue(inserted, "alu", "+", home, placed[TAIL[0]] + lane, zero_word)

    writes, live = scratch_liveness(tape)
    resident = [(base, placed[base], 8) for base in RESIDENT]
    resident += [(word, home, 1) for word, home in zip(TAIL, tail_homes, strict=True)]
    first_restore = 1 + max(last_touch[word] for base, _, width in resident for word in words(base, width))
    flow_ticks = [k for k in range(first_restore, 789) if not tape[k].get("flow")][: len(resident)]
    require(len(flow_ticks) == len(resident), "insufficient pointer slots for resident restores")
    middle = scratch_home(writes, live, flow_ticks[0], 785, len(resident))
    for i, ((base, source, width), tick) in enumerate(zip(resident, flow_ticks, strict=True)):
        issue(added[tick], "flow", "add_imm", middle + i, zero_word, base)
        target = next(
            k for k in range(tick + 1, 786) if len(tape[k].get("store", ())) + len(added[k].get("store", ())) < 2
        )
        issue(added[target], "store", "vstore" if width == 8 else "store", middle + i, source)

    # Generate regular spill-load pointers and the shifted restore addresses.
    # The first two restores are exceptional because the entry loads overlap.
    bank = scratch_home(writes, live, 789, 879, 112)
    offsets, offsets1, offsets2, spill0, spill1, spill2, spill_bias, stride, restore0, restore1, restore2, shift = (
        range(bank, bank + 96, 8)
    )
    spill_scalar, stride_scalar, shift_scalar, restore7 = range(bank + 96, bank + 100)
    ready = [k for k in range(789, 858) if not tape[k].get("flow")]
    for i, tick in enumerate(ready[:8]):
        issue(added[tick], "flow", "add_imm", offsets + i, zero_word, 8 * i)
    for tick, addr, value in zip(
        ready[8:], (spill_scalar, stride_scalar, shift_scalar, restore7), (SPILL_START, 64, -2, 7), strict=True
    ):
        issue(added[tick], "flow", "add_imm", addr, zero_word, value)
    issue(added[858], "valu", "vbroadcast", spill_bias, spill_scalar)
    issue(added[858], "valu", "vbroadcast", stride, stride_scalar)
    issue(added[859], "valu", "vbroadcast", shift, shift_scalar)
    pointer_adds = (
        (859, spill0, offsets, spill_bias),
        (859, offsets1, offsets, stride),
        (860, spill1, offsets1, spill_bias),
        (864, offsets2, offsets1, stride),
        (866, spill2, offsets2, spill_bias),
        (867, restore0, offsets, shift),
        (868, restore1, offsets1, shift),
        (870, restore2, offsets2, shift),
    )
    for tick, dest, a, b in pointer_adds:
        issue(added[tick], "valu", "+", dest, a, b)

    free_loads = [k for k in range(861, len(tape)) if not tape[k].get("load")]
    data = scratch_home(writes, live, 861, 879, len(SPILLED) * 8, words(bank, 112))
    loads = []
    for i in range(len(SPILLED)):
        tick = free_loads[i // 2]
        spill_ptr = (spill0, spill1, spill2)[i // 8] + i % 8
        issue(added[tick], "load", "vload", data + 8 * i, spill_ptr)
        loads.append(tick)

    suffix = []
    pending = set(range(len(SPILLED)))
    deadlines = [max(last_touch[a] for a in words(base)) for base in SPILLED]
    for tick in range(861, len(tape) + len(SPILLED)):
        bundle = added[tick] if tick < len(tape) else {}
        native = len(tape[tick].get("store", ())) if tick < len(tape) else 0
        for i in sorted(pending):
            if native + len(bundle.get("store", ())) == 2:
                break
            pointer_ready = 789 if i < 2 else (867, 868, 870)[i // 8]
            if tick <= max(loads[i], deadlines[i], pointer_ready):
                continue
            addr = (offsets, restore7)[i] if i < 2 else (restore0, restore1, restore2)[i // 8] + i % 8
            issue(bundle, "store", "vstore", addr, data + 8 * i)
            pending.remove(i)
        if tick >= len(tape):
            suffix.append(bundle)
        if not pending:
            break
    require(not pending, "restore scheduler left spill blocks pending")
    return FramedSchedule(tape, added, inserted, suffix)


@dataclass(frozen=True)
class SavedWord:
    address: int


def verify(
    donor,
    schedule,
    *,
    spilled_homes=range(1200, 1320, 8),
    resident_homes=range(1440, 1536, 8),
    scratch_size=machine.SCRATCH_SIZE,
):
    """Recompute the donor proof and check the wrapper by entry-word provenance."""
    events, last_touch, _, _ = prove_envelope(donor)
    sites = entry_loads(donor, events)
    tape = schedule.donor
    expected_tape = rebind_loads(
        donor,
        sites,
        spilled_homes=spilled_homes,
        resident_homes=resident_homes,
        scratch_size=scratch_size,
    )
    require(tape == expected_tape, "unexpected change to donor instructions")
    require(
        analyze(tape, abstract_entry(), scratch_size=scratch_size) == events,
        "relocation changed the donor address envelope",
    )
    require(len(schedule.added) == len(tape), "missing donor bundles")
    writes, live = scratch_liveness(tape)
    snapshots = {}
    for base, (tick, engine, slot_no) in sites.items():
        dest = tape[tick][engine][slot_no][1]
        snapshots.setdefault(tick, []).append((base, dest))
    initial_pointer = initial_value_pointer(tape)

    # None is a donor scratch value not tracked by the wrapper. A SavedWord
    # denotes the exact contents of an original memory location.
    scratch: list[int | SavedWord | None] = [0] * scratch_size
    spill: dict[int, SavedWord] = {}
    covered = set()
    expected_spill = dict(zip(BACKUPS, SPILLED, strict=True))
    movable_spill_homes = {
        base: tape[tick][engine][slot][1] for base in SPILLED[5:] for tick, engine, slot in (sites[base],)
    }
    # A dead native version can still overwrite a frame snapshot before its spill.
    spill_versions = {
        (home + lane, SavedWord(base + lane)) for base, home in movable_spill_homes.items() for lane in range(8)
    }
    overwritten_spills = set()

    def numeric(value):
        if isinstance(value, SavedWord) and value.address < len(HEADER):
            return HEADER[value.address]
        require(isinstance(value, int), "unknown value used as a pointer or integer")
        return value

    for tick, native, bundle in calendar(schedule):
        scratch_writes, spills = {}, {}
        conflict = live[tick + 1] | writes[tick] if native else live[min(tick, len(tape))]
        for engine, slots in bundle.items():
            native_slots = len(tape[tick].get(engine, ())) if native else 0
            require(
                len(slots) + native_slots <= machine.SLOT_LIMITS[engine],
                f"{engine} issue capacity exceeded at donor boundary {tick}",
            )
            for op, *args in slots:
                destinations, sources = slot_effects(engine, [op, *args])
                for base, width in destinations + sources:
                    require(0 <= base <= scratch_size - width, "wrapper scratch out of bounds")
                for base, width in destinations:
                    if words(base, width) & (conflict | scratch_writes.keys()):
                        raise ScratchClobber(f"scratch clobber at donor boundary {tick}")

                if (engine, op) in {("alu", "+"), ("alu", "-"), ("alu", "*"), ("valu", "+")}:
                    width = 8 if engine == "valu" else 1
                    for lane in range(width):
                        left = scratch[args[1] + lane]
                        right = numeric(scratch[args[2] + lane])
                        if op == "+" and right == 0:
                            require(left is not None, "copy of unknown scratch value")
                            value = left
                        elif op == "+":
                            value = (numeric(left) + right) & MASK
                        elif op == "-":
                            value = (numeric(left) - right) & MASK
                        else:
                            value = (numeric(left) * right) & MASK
                        scratch_writes[args[0] + lane] = value
                elif engine == "flow" and op == "add_imm":
                    scratch_writes[args[0]] = (numeric(scratch[args[1]]) + args[2]) & MASK
                elif engine == "valu" and op == "vbroadcast":
                    scratch_writes.update(dict.fromkeys(words(args[0]), scratch[args[1]]))
                elif engine == "load" and op == "vload":
                    base = numeric(scratch[args[1]])
                    require(words(base) <= spill.keys(), f"read before spill commit at word {base}")
                    for lane in range(8):
                        scratch_writes[args[0] + lane] = spill[base + lane]
                elif engine == "store" and op in {"store", "vstore"}:
                    base = numeric(scratch[args[0]])
                    width = 8 if op == "vstore" else 1
                    payload = scratch[args[1] : args[1] + width]
                    if base in expected_spill:
                        source = expected_spill[base]
                        expected = [SavedWord(source + i) for i in range(width)]
                        if (
                            width == 8
                            and args[1] == movable_spill_homes.get(source)
                            and payload != expected
                            and any((args[1] + lane, word) in overwritten_spills for lane, word in enumerate(expected))
                        ):
                            raise ScratchClobber(f"scratch clobber of spill at donor boundary {tick}")
                        require(width == 8 and payload == expected, f"spill stores the wrong entry words at {base}")
                        require(not words(base) & (spill.keys() | spills.keys()), f"duplicate spill at {base}")
                        spills.update(zip(range(base, base + width), payload, strict=True))
                    else:
                        cells = words(base, width)
                        require(cells <= words(0, 256), f"restore outside protected run at {base}")
                        require(all(tick > last_touch[word] for word in cells), f"early restore at {base}")
                        require(
                            payload == [SavedWord(base + i) for i in range(width)],
                            f"restore has wrong entry words at {base}",
                        )
                        covered.update(cells)
                else:
                    raise FrameError(f"unsupported wrapper instruction {engine}.{op}")
        if native:
            for address in writes[tick]:
                value = scratch[address]
                if (address, value) in spill_versions:
                    overwritten_spills.add((address, value))
                scratch[address] = None
            if tick == 0:
                scratch[initial_pointer] = VALUES + 8
            for base, dest in snapshots.get(tick, ()):
                for lane in range(8):
                    scratch[dest + lane] = SavedWord(base + lane)
        for address, value in scratch_writes.items():
            scratch[address] = value
        spill.update(spills)

    require(spill.keys() == SPILL_WORDS, "spill coverage is incomplete")
    missing = words(0, 256) - covered
    require(not missing, f"uncovered restore words {runs(missing)}")


def calendar(schedule):
    for tick, bundle in enumerate(schedule.added):
        if tick == INSERT_BEFORE:
            yield tick, False, schedule.inserted
        yield tick, True, bundle
    for tick, bundle in enumerate(schedule.suffix, start=len(schedule.donor)):
        yield tick, False, bundle


def materialize(schedule):
    tape = []
    for tick, native, added in calendar(schedule):
        bundle = deepcopy(schedule.donor[tick]) if native else {}
        for engine, slots in added.items():
            bundle.setdefault(engine, []).extend(deepcopy(slots))
        tape.append(bundle)
    return tape


class AccessMachine(machine.Machine):
    def __init__(self, image, tape):
        super().__init__(image, tape, machine.DebugInfo(scratch_map={}), n_cores=machine.N_CORES)
        self.enable_pause = self.enable_debug = False
        self.accesses = []

    def step(self, bundle, core):
        reads, writes = set(), set()
        for engine, accesses in (("load", reads), ("store", writes)):
            for op, *args in bundle.get(engine, ()):
                if op == "const":
                    continue
                _, scratch_reads = slot_effects(engine, [op, *args])
                address = core.scratch[scratch_reads[0][0]]
                width = 8 if op in {"vload", "vstore"} else 1
                require(0 <= address <= len(self.mem) - width, "concrete memory access out of bounds")
                accesses.update(words(address, width))
        self.accesses.append((reads, writes))
        super().step(bundle, core)


def benchmark_entry(seed):
    rng = random.Random(seed)
    tree = machine.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
    inputs = machine.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
    return machine.build_mem_image(tree, inputs)


def replay(tape, seeds):
    layout = Layout("frozen7", IMAGE_SIZE, {}, ((0, IMAGE_SIZE),))
    frame = FragmentMemory(
        reads={
            "header_tree": WordRegion(0, INDICES),
            "values": WordRegion(VALUES, 256),
            "known_zero_indices": WordRegion(min(INITIAL_INDEX_READS), len(INITIAL_INDEX_READS)),
        },
        writes={"values": WordRegion(VALUES, 256)},
        borrowed=(WordRegion(0, 256),),
        disposable=(WordRegion(INDICES, 256),),
    )
    samples = []
    for seed in seeds:
        entry = benchmark_entry(seed)
        require(len(entry) == IMAGE_SIZE and tuple(entry[: len(HEADER)]) == HEADER, "unexpected frozen7 memory layout")
        require(not any(entry[INDICES:VALUES]), "benchmark reference requires all-zero initial indices")
        expected = list(machine.reference_kernel2(entry.copy(), {}))[-1]
        for perturb in (False, True):
            image = entry.copy()
            if perturb:
                for word in words(INDICES, 256) - INITIAL_INDEX_READS:
                    image[word] = ((word + seed + 1) * 0x9E3779B9) & MASK
            require(
                all(image[word] == 0 for word in INITIAL_INDEX_READS),
                "candidate requires the four entry indices to be zero",
            )
            resolved = frame.resolve(layout, image)
            simulator = AccessMachine(image, tape)
            simulator.run()
            require(simulator.cycle == len(tape), "concrete runtime differs from the schedule")
            resolved.check_accesses(simulator.accesses)
            resolved.check(image, simulator.mem, {"values": expected[VALUES:]})
            require(
                memory_matches(simulator.mem, expected, INDICES, VALUES, True), "native values-only memory mismatch"
            )
            samples.append(simulator.cycle)
    return samples


def counts(bundles):
    return dict(Counter(engine for bundle in bundles for engine, slots in bundle.items() for _ in slots))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="path to the pinned 880 kernel JSON")
    parser.add_argument("--emit", type=Path, help="write a local executable under ignored artifacts/")
    parser.add_argument("--seeds", type=int, default=64, help="number of seeds in addition to the replay pair")
    args = parser.parse_args()
    if args.seeds < 0:
        parser.error("--seeds requires a nonnegative integer")
    donor = load_donor(args.archive)
    events, last_touch, reads, writes = prove_envelope(donor)
    schedule = construct(donor, events, last_touch)
    _, live = scratch_liveness(donor)
    cut = runs(words(0, machine.SCRATCH_SIZE) - live[433])
    verify(donor, schedule)
    tape = materialize(schedule)
    samples = replay(tape, (*SEEDS, *range(args.seeds)))
    if args.emit is not None:
        kernel = {"forest_height": 10, "batch_size": 256, "rounds": 16, "values_only": True, "instrs": tape}
        write_new_or_equal(args.emit, json.dumps(kernel, separators=(",", ":")).encode())
    print(
        json.dumps(
            {
                "donor_cycles": len(donor),
                "cycles": len(tape),
                "within_body": 1,
                "suffix": len(schedule.suffix),
                "extra": counts([schedule.inserted, *schedule.added, *schedule.suffix]),
                "coissued": counts(schedule.added),
                "validated_samples": len(samples),
                "sample_cycles": sorted(set(samples)),
                "donor_read_envelope": runs(reads),
                "donor_write_envelope": runs(writes),
                "spill_region": runs(SPILL_WORDS),
                "scratch_cut": {
                    "donor_bundle": 433,
                    "free_words": sum(hi - lo for lo, hi in cut),
                    "free_vector_spans": sum((hi - lo) // machine.VLEN for lo, hi in cut),
                },
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
