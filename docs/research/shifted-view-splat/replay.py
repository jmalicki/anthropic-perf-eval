"""Replay shifted-view FLOW splats on two pinned 883 instruction streams."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import problem
from scripts.inspect_schedule import slot_effects
from scripts.research.affine_select_repack import read_json, verify_same_memory
from scripts.research.constant_splat_calendar import operations, replacement_window, source_slots
from scripts.research.parent_field_liveness import read_positions
from scripts.research.pinned_native_hash_rebinding import Versions
from upstream.tests import frozen_problem
from verification.memory_alias import AliasTerms

BASE = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
CURRENT = "5c09684d7d2f5b400a3518946e75f515368226a09d1243e9d156dff4b0d49b02"
ARCHIVED_880 = "98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c"
PUBLIC = "c7b31c595738d19b3e0e8ba1b91f7d226afcecd667f617615c807ab2c5401ea3"
MASK_VALUES = (4097, 2127912214, 3345072700, 3925396509)
SEEDS = (123, 9241)


@dataclass(frozen=True)
class Site:
    original: int
    destination: int
    select: int
    copies: tuple[int, ...]
    immediate: tuple[int, str, int, int] | int


RECIPES = {
    BASE: (
        Site(3, 81, 5, (3, 3, 3, 3), 1),
        Site(4, 113, 6, (4, 4, 4, 4), (1, "-", 1, 4)),
        Site(5, 153, 7, (5, 5, 5, 5), (2, "+", 1, 33)),
        Site(6, 129, 8, (6, 6, 6, 6), 746),
        Site(7, 233, 9, (8, 8, 8, 8), 121),
        Site(9, 241, 10, (8, 8, 8, 8), (4, "*", 57, 89)),
        Site(5, 161, 11, (7, 8, 8, 8), (2, "+", 33, 33)),
    ),
    CURRENT: (
        Site(3, 73, 4, (3, 3, 3, 3), 1),
        Site(3, 81, 6, (3, 3, 3, 3), (1, "-", 1, 4)),
        Site(6, 177, 7, (6, 6, 6, 6), 817),
        Site(6, 129, 8, (6, 6, 6, 6), (2, "+", 1, 33)),
        Site(7, 225, 10, (9, 9, 9, 9), (4, "*", 57, 89)),
        Site(11, 257, 11, (9, 9, 9, 9), 851),
        Site(5, 153, 12, (7, 8, 9, 9), (2, "+", 33, 33)),
    ),
}


class CopyTerms(AliasTerms):
    """Normalize the exact u32 identity used by the scalar carrier copies."""

    def binop(self, op, a, b):
        if op == "+":
            if self.const_value(a) == 0:
                return b
            if self.const_value(b) == 0:
                return a
        return super().binop(op, a, b)


def digest(instructions):
    return sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest()


def load_tape(path):
    raw = read_json(path)
    if isinstance(raw, list):
        return {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": raw}
    return raw


def counts(instructions):
    return Counter(engine for bundle in instructions for engine, slots in bundle.items() for _ in slots)


def scratch_bank(versions, size):
    used = set(versions.ticks) | {address for address, _ in versions.readers}
    for base in range(1, problem.SCRATCH_SIZE - size + 1):
        if all(address not in used for address in range(base, base + size)):
            return base
    raise ValueError("no untouched contiguous scratch bank")


def redirect_scalar(edits, versions, old, new):
    address = old[2][1]
    for reader in versions.readers[address, old]:
        _, engine, slot = reader
        _, reads = slot_effects(engine, slot)
        positions = read_positions(engine, slot)
        if any((base != address or width != 1) for base, width in reads if base <= address < base + width):
            raise ValueError("an existing reader sees a wider operand")
        if len(positions) != len(reads):
            raise ValueError("unsupported scalar operand layout")
        updated = edits.setdefault(reader, list(slot))
        for pos, (base, _) in zip(positions, reads, strict=True):
            if base == address:
                if slot[pos] != address:
                    raise ValueError("unsupported scalar alias")
                updated[pos] = new


def checked_sites(versions, entries, horizon):
    for site in entries:
        (broadcast,) = (
            slot
            for slot in versions.slots
            if slot[:2] == (site.original, "valu") and slot[2][:2] == ("vbroadcast", site.destination)
        )
        (immediate,) = (slot for slot in versions.slots if slot[:2] == (site.select, "flow"))
        if immediate[2][0] != "add_imm" or immediate[2][2] != 0:
            raise ValueError("FLOW displacement must be a zero-based constant")
        low, high = replacement_window((broadcast,), {broadcast}, versions, horizon)
        if not low <= site.select <= high:
            raise ValueError("replacement would clobber a reaching broadcast version")
        scalar, source = versions.inputs[broadcast][0]
        history = versions.writes[scalar]
        for tick in site.copies:
            reaching = next((write for write in reversed(history) if write[0] < tick), None)
            if reaching != source or tick >= site.select:
                raise ValueError("copy does not see the original broadcast's scalar source")
        if isinstance(site.immediate, tuple):
            tick = site.immediate[0]
            low, high = replacement_window((immediate,), {immediate}, versions, horizon)
            if not low <= tick <= high:
                raise ValueError("immediate replacement clobbers a reaching scalar")
        yield site, broadcast, immediate, scalar, source


def manufacture(tape):
    source = tape["instrs"]
    parent = digest(source)
    entries = RECIPES[parent]
    versions = Versions(source)
    if versions.ticks.get(0):
        raise ValueError("requires an immutable scratch zero")
    base = scratch_bank(versions, 14 + 9 * len(entries))
    edits, inserted, removed, mask_ops = {}, [], set(), {}
    for i, value in enumerate(MASK_VALUES):
        (old,) = (
            slot
            for slot in versions.slots
            if slot[0] <= 2 and slot[2][0] in {"const", "add_imm"} and slot[2][-1] == value
        )
        address = base + 2 * i
        updated = list(old[2])
        updated[1] = address
        edits[old] = updated
        mask_ops[old] = address
        redirect_scalar(edits, versions, old, address)

    site_rows = []
    for index, (site, broadcast, immediate, scalar, writer) in enumerate(checked_sites(versions, entries, len(source))):
        removed.update((broadcast, immediate))
        if isinstance(site.immediate, int):
            readers = versions.readers[immediate[2][1], immediate]
            earliest, latest = min(reader[0] for reader in readers), max(reader[0] for reader in readers)
            donor = next((write for write in reversed(versions.writes[site.immediate]) if write[0] < earliest), None)
            if donor is None or any(earliest <= write[0] < latest for write in versions.writes[site.immediate]):
                raise ValueError("shared immediate donor does not cover all original readers")
            redirect_scalar(edits, versions, immediate, site.immediate)
            displacement = {"shared_word": site.immediate, "writer": donor}
        else:
            tick, opcode, left, right = site.immediate
            inserted.append((tick, "alu", [opcode, immediate[2][1], left, right]))
            displacement = {"scalar_encoding": inserted[-1]}
        source_word = mask_ops.get(writer, scalar)
        carrier = base + 14 + 9 * index
        copies = site.copies
        words = [carrier + offset for offset in (1, 3, 5, 7)]
        if source_word == base + 6:
            # The final mask word is the already-paid first carrier word.
            carrier = source_word - 1
            words = [source_word + offset for offset in (2, 4, 6)]
            copies = copies[1:]
        inserted.extend((tick, "alu", ["+", word, source_word, 0]) for tick, word in zip(copies, words, strict=True))
        inserted.append((site.select, "flow", ["vselect", site.destination, base, carrier + 1, carrier]))
        site_rows.append(
            {
                "broadcast": broadcast,
                "replaced_immediate": immediate,
                "copy_ticks": copies,
                "carrier": carrier,
                "displacement": displacement,
            }
        )

    output = [{} for _ in source]
    for slot in source_slots(tape):
        if slot in removed:
            continue
        tick, engine, raw = slot
        output[tick].setdefault(engine, []).append(edits.get(slot, list(raw)))
    for tick, engine, op in inserted:
        output[tick].setdefault(engine, []).append(op)
    Versions(output)  # Reconstruct physical effects and reject duplicate writes or slot overflow.
    if any(not bundle for bundle in output):
        raise ValueError("changed charged bundle count")
    reference = operations(source_slots(tape))
    altered = operations(source_slots({"instrs": output}))
    verify_same_memory(tape, altered, [op.cycle for op in altered], reference, terms_type=CopyTerms)
    before, after = counts(source), counts(output)
    return tape | {"instrs": output}, {
        "original": parent,
        "output": digest(output),
        "cycles": len(output),
        "mask_base": base,
        "migrated_mask_writes": [[slot, address] for slot, address in mask_ops.items()],
        "sites": site_rows,
        "before_issues": before,
        "after_issues": after,
        "lanes_saved": 8 * (before["valu"] - after["valu"]) + before["alu"] - after["alu"],
    }


def run_machine(layout, tape, initial, value=None):
    machine = layout.Machine(initial.copy(), tape, layout.DebugInfo(scratch_map={}), n_cores=1)
    machine.enable_pause = machine.enable_debug = False
    if value is not None:
        machine.cores[0].scratch[8] = value
    machine.run()
    return machine


def native_replay(original, candidate, *, cycles=883, seeds=SEEDS):
    for layout in (frozen_problem, problem):
        for seed in seeds:
            random.seed(seed)
            tree = layout.Tree.generate(10)
            inputs = layout.Input.generate(tree, 256, 16)
            initial = layout.build_mem_image(tree, inputs)
            start = initial[6]
            expected = list(layout.reference_kernel2(initial.copy(), {}))[-1]
            before = run_machine(layout, original, initial)
            after = run_machine(layout, candidate, initial)
            if before.mem != after.mem or before.cycle != cycles or after.cycle != cycles:
                raise ValueError("native full replay differs")
            if after.mem[start : start + 256] != expected[start : start + 256]:
                raise ValueError("reference Values differ")
            if after.mem[: initial[5]] != initial[: initial[5]] or after.mem[start + 256 :] != initial[start + 256 :]:
                raise ValueError("native protected frame differs")


def cold_fixture():
    # The observable memory is independent of all other scratch words and the input scalar has arbitrary width.
    original = [{"valu": [["vbroadcast", 32, 8]]}, {"store": [["vstore", 0, 32]]}]
    setup = [["==", a, 0, 0] for a in (16, 18, 20, 22)] + [["+", a, 8, 0] for a in (10, 12, 14)]
    candidate = [{"alu": setup}, {"flow": [["vselect", 32, 16, 8, 7]]}, {"store": [["vstore", 0, 32]]}]
    random_words = random.Random(1729)
    inputs = [0, 1, 2**32 - 1, *[random_words.getrandbits(32) for _ in range(32)]]
    for layout in (frozen_problem, problem):
        for value in inputs:
            before = run_machine(layout, original, [0] * 16, value)
            after = run_machine(layout, candidate, [0] * 16, value)
            if before.mem != after.mem or before.mem[:8] != [value] * 8:
                raise ValueError("cold splat fixture differs")
            if (before.cycle, after.cycle) != (2, 3):
                raise ValueError("cold splat fixture timing differs")
    return {
        "inputs_per_layout": len(inputs),
        "original_cycles": 2,
        "shifted_cycles": 3,
        "original_issues": counts(original),
        "shifted_issues": counts(candidate),
    }


class ReferenceTrace(frozen_problem.Machine):
    """Recover the chosen scratch writers for the actual public VSELECTs."""

    def __init__(self, memory, code):
        super().__init__(memory, code, frozen_problem.DebugInfo(scratch_map={}), n_cores=1)
        self.enable_pause = self.enable_debug = False
        self.writers = [None] * frozen_problem.SCRATCH_SIZE
        self.splats = []
        self.literal_mask = None

    def step(self, instr, core):
        pc = core.pc - 1
        for slot in instr.get("flow", ()):
            if slot[0] != "vselect":
                continue
            _, _, condition, left, right = slot
            mask = tuple(bool(word) for word in core.scratch[condition : condition + 8])
            if abs(left - right) != 1 or mask not in ((True, False) * 4, (False, True) * 4):
                continue
            words = sorted({(left if test else right) + lane for lane, test in enumerate(mask)})
            if len(words) != 4 or len({core.scratch[word] for word in words}) != 1:
                continue
            writes = [self.writers[word] for word in words]
            if len(set(writes)) == 1 and writes[0][2][0] == "vload":
                mode = "loaded carrier"
            else:
                root = next(
                    (
                        word
                        for word in words
                        if all(
                            self.writers[other][1:] == ("alu", ("+", other, word, 0))
                            for other in words
                            if other != word
                        )
                    ),
                    None,
                )
                if root is None or core.scratch[0] != 0:
                    raise ValueError("unclassified observed VSELECT splat")
                mode = "three scalar copies"
            mask_writers = self.writers[condition : condition + 8]
            if self.literal_mask is None:
                self.literal_mask = mask_writers
            if mask_writers != self.literal_mask:
                raise ValueError("reference mask version changed")
            self.splats.append([pc, mode, condition])
        for engine, bundle in instr.items():
            for slot in bundle:
                writes, _ = slot_effects(engine, slot)
                for address, width in writes:
                    self.writers[address : address + width] = [(pc, engine, tuple(slot))] * width
        return super().step(instr, core)


def reference_replay(tape):
    code = tape["instrs"]
    if digest(code) != PUBLIC:
        raise ValueError("unknown reference capture")
    reports = []
    for seed in SEEDS:
        random.seed(seed)
        tree = frozen_problem.Tree.generate(10)
        inputs = frozen_problem.Input.generate(tree, 256, 16)
        memory = frozen_problem.build_mem_image(tree, inputs)
        start = memory[6]
        expected = list(frozen_problem.reference_kernel2(memory.copy(), {}))[-1]
        machine = ReferenceTrace(memory.copy(), code)
        machine.run()
        if machine.cycle != 865 or machine.mem[start : start + 256] != expected[start : start + 256]:
            raise ValueError("reference replay differs")
        counts = Counter(mode for _, mode, _ in machine.splats)
        if counts != {"three scalar copies": 9, "loaded carrier": 6}:
            raise ValueError("reference splat inventory differs")
        reports.append(
            {
                "seed": seed,
                "cycles": machine.cycle,
                "splats": machine.splats,
                "mask_writes": machine.literal_mask,
                "counts": counts,
            }
        )
    return {"digest": PUBLIC, "replays": reports}


def fixed_calendar_screen(tape):
    """Check free copy and select slots with the archive's reaching versions fixed."""
    code = tape["instrs"]
    if digest(code) != ARCHIVED_880:
        raise ValueError("unknown archived 880 capture")
    versions = Versions(code)
    flows = [tick for tick, bundle in enumerate(code) if not bundle.get("flow")]
    alus = [tick for tick, bundle in enumerate(code) if len(bundle.get("alu", ())) < problem.SLOT_LIMITS["alu"]]
    broadcasts = [slot for slot in sorted(versions.slots) if slot[1] == "valu" and slot[2][0] == "vbroadcast"]
    rows = []
    for original in broadcasts:
        earliest, latest = replacement_window((original,), {original}, versions, len(code))
        scalar, writer = versions.inputs[original][0]
        ready = 0 if writer is None else writer[0] + 1
        expires = next((write[0] for write in versions.writes[scalar] if write[0] >= original[0]), len(code))
        rows.append(
            {
                "broadcast": original,
                "select_window": [earliest, latest],
                "scalar_read_window": [ready, expires],
                "vacant_alu_ticks": [tick for tick in alus if ready <= tick <= min(latest - 1, expires)],
                "vacant_flow_ticks": [tick for tick in flows if earliest <= tick <= latest],
            }
        )
    return {"digest": ARCHIVED_880, "first_vacant_flow_tick": flows[0], "broadcasts": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="+")
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--screen-880", type=Path)
    parser.add_argument("--out", type=Path)
    opts = parser.parse_args()
    report = {"cold_fixture": cold_fixture(), "native": {}}
    if opts.screen_880:
        report["archived_880"] = fixed_calendar_screen(load_tape(opts.screen_880))
    if opts.reference:
        report["reference"] = reference_replay(load_tape(opts.reference))
    for path in opts.source:
        tape = load_tape(path)
        candidate, receipt = manufacture(tape)
        native_replay(tape["instrs"], candidate["instrs"])
        report["native"][receipt["original"]] = receipt
        if opts.out:
            with (opts.out / f"{receipt['original'][:8]}.shifted.json").open("x") as handle:
                json.dump(candidate, handle)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
