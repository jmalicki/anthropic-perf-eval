"""Build and execute guarded donor translation and independent native control."""

import argparse
from collections import Counter
from copy import deepcopy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import random

import problem
from scripts.public_kernel_archive import write_new_or_equal
from scripts.research import address_bias_lowering as lowerer
from scripts.research import public_880_frame as frame
from scripts.research.frozen_frame_envelope import analyze, scratch_liveness, words as span
from upstream.tests import frozen_problem as f

ROOT = Path(__file__).resolve().parents[2]
SHAPE = (10, 256, 16)
W = f.VLEN
assert W == problem.VLEN
assert f.SLOT_LIMITS == problem.SLOT_LIMITS


def input_image(model, seed, stress=False):
    height, batch, rounds = SHAPE
    rng = random.Random(seed)
    if stress:
        edges = [0, 1, (1 << 30) - 1, 1 << 31, (1 << 32) - 1]
        data = lambda i: edges[(seed + i) % len(edges)] if i % 3 == 0 else rng.getrandbits(32)
    else:
        data = lambda _: rng.randrange(1 << 30)
    tree = model.Tree(height, [data(i) for i in range((2 << height) - 1)])
    inp = model.Input([0] * batch, [data(i) for i in range(batch)], rounds)
    return model.build_mem_image(tree, inp)


def contract(model):
    image = input_image(model, 123)
    tree, indices, values = image[4:7]
    stop = values + image[2]
    if tree == 8:
        assert image[7] == stop
    assert indices - tree == image[1] and values - indices == image[2]
    return image[:tree], len(image), stop


@lru_cache(maxsize=1)
def layouts():
    h7, n7, end7 = contract(f)
    h8, n8, end8 = contract(problem)
    assert h7[4] == 7 and h8[4] == 8 and h7[:4] == h8[:4]
    assert [a + 1 for a in h7[4:7]] == h8[4:7]
    assert end7 == n7 and end8 == end7 + 1 and n8 > end8
    return (h7, n7), (h8, n8)


RESERVED_VECTOR = f.SCRATCH_SIZE - f.VLEN


def release_frame_vector(tape, events, access_log, header):
    """Move the last frame backup to unused disposable index words."""
    tape = deepcopy(tape)
    instructions, usage, _ = lowerer.split_uses(tape, set())
    (saved,) = (op for op in instructions if op.engine == "load" and op.slot[:2] == ["vload", RESERVED_VECTOR])
    old_uses = {id(operand) for version in saved.writes for operand in usage[version]}
    consumers = [(op, operand) for op in instructions for operand in op.operands if id(operand) in old_uses]
    (restore,) = (op for op, operand in consumers if op.engine == "store" and operand.pos == 2)
    assert restore.slot[0] == "vstore"
    donor_loads = events[saved.tick].loads
    # Match the saved entry block to its exact original restore store.
    load_idx = next(i for i, s in enumerate(tape[saved.tick]["load"]) if s is saved.slot)
    offset = sum(s[0] != "const" for s in tape[saved.tick]["load"][:load_idx])
    (restore_base,), width = donor_loads[offset]
    store_idx = next(i for i, slot in enumerate(tape[restore.tick]["store"]) if slot is restore.slot)
    stores = [
        (bases, length) for tick, engine, bases, length in access_log if tick == restore.tick and engine == "store"
    ]
    assert width == f.VLEN and stores[store_idx] == ({restore_base}, width)
    restored = span(restore_base, width)
    assert all(not (restored & event.may_write) for event in events[: saved.tick])
    assert all(not (restored & (event.may_write | event.may_read)) for event in events[restore.tick + 1 :])

    memory_used = set().union(*(event.may_write | event.may_read for event in events))
    indices, values = header[5:7]
    spill_base = next(
        base for base in range(values - width, indices - 1, -width) if not span(base, width) & memory_used
    )
    # The early calendar has no spare store before the last ordinary use.
    # An inserted bundle precedes donor stores and only writes unused indices.
    last_donor_use = max(op.tick for op, _ in consumers if op is not restore)
    writes, live = scratch_liveness(tape)
    conflict = set.union(live[saved.tick], *writes[saved.tick : last_donor_use + 1], span(RESERVED_VECTOR), {0, 1437})
    early_home = next(base for base in range(RESERVED_VECTOR) if not span(base, width) & conflict)
    spill_reg = next(reg for reg in range(RESERVED_VECTOR) if reg not in conflict | span(early_home, width))
    saved.slot[1] = early_home
    for op, operand in consumers:
        if op is not restore:
            assert set(operand.defs) <= set(saved.writes)
            op.slot[operand.pos] += early_home - RESERVED_VECTOR
    tape[restore.tick]["store"].remove(restore.slot)
    if not tape[restore.tick]["store"]:
        del tape[restore.tick]["store"]
    # Coissue reload and address constants into the existing drain.
    late = next(
        t
        for t in range(restore.tick, len(tape) - 2)
        if not tape[t].get("load") and len(tape[t + 1].get("load", ())) < 2 and len(tape[-1].get("store", ())) < 2
    )
    writes, live = scratch_liveness(tape)
    conflict = set.union(live[late], *writes[late:], span(RESERVED_VECTOR), {0, 1437})
    landing = next(base for base in range(RESERVED_VECTOR) if not span(base, width) & conflict)
    free_regs = (reg for reg in range(RESERVED_VECTOR) if reg not in conflict | span(landing, width))
    spill_ptr, restore_ptr = next(free_regs), next(free_regs)
    tape[late]["load"] = [["const", spill_ptr, spill_base], ["const", restore_ptr, restore_base]]
    tape[late + 1].setdefault("load", []).append(["vload", landing, spill_ptr])
    tape[-1].setdefault("store", []).append(["vstore", restore_ptr, landing])
    prefix = [{"load": [["const", spill_reg, spill_base]]}, {"store": [["vstore", spill_reg, early_home]]}]
    return (
        tape[: last_donor_use + 1] + prefix + tape[last_donor_use + 1 :],
        {
            "backup_logical_base": restore_base,
            "spill_logical_base": spill_base,
            "original_restore_tick": restore.tick,
            "vector_of_ones": RESERVED_VECTOR,
        },
    )


def build_donor(archive):
    (h7, _), (h8, n8) = layouts()
    donor = frame.load_donor(archive)
    original, last, _, _ = frame.prove_envelope(donor)
    schedule = frame.construct(donor, original, last)
    frame.verify(donor, schedule)
    seven = frame.materialize(schedule)
    source_entry = frame.abstract_entry()
    frozen_accesses = []
    events = analyze(seven, source_entry, frozen_accesses)
    source, reserve = release_frame_vector(seven, events, frozen_accesses, h7)
    baseline_accesses = []
    events = analyze(source, source_entry, baseline_accesses)
    ones = reserve["vector_of_ones"]
    prefix, adapted, entry = lowerer.adapt_entry(source, events, ones)
    backup = entry["backup_scratch"]
    scratch = {lowerer.ONE: 1, entry["rounds_scratch"]: h8[0], backup + W - 1: None}
    scratch.update({backup + lane: value for lane, value in enumerate(h8[1:])})
    scratch.update(dict.fromkeys(span(ones), 1))
    eight_body, mapping, lowering = lowerer.lower(adapted, ones, source_entry, scratch)
    shifted_lanes = set(map(tuple, lowering.pop("lane_sites")))
    eight = prefix + eight_body
    physical = []
    model = [*h8, *([None] * (n8 - len(h8)))]
    for address in frame.INITIAL_INDEX_READS:
        model[address + 1] = 0
    physical_events = analyze(eight, model, physical)
    expected = [
        (0, "load", frozenset({0}), 1),
        (1, "load", frozenset({1}), 8),
    ]
    load_count = Counter()
    for tick, engine, bases, width in baseline_accesses:
        bias = 1
        if engine == "load":
            real_slots = [i for i, s in enumerate(source[tick]["load"]) if s[0] != "const"]
            index = real_slots[load_count[tick]]
            load_count[tick] += 1
            if tick == 0:
                assert (index, bases, width) == (0, {0}, 8)
                continue
            if (tick, index) in shifted_lanes:
                assert width == W
                bias = 0
        expected.append((mapping[tick] + len(prefix), engine, frozenset(a + bias for a in bases), width))
    assert len(expected) == len(physical), (len(expected), len(physical))
    for want, actual in zip(expected, physical, strict=True):
        assert want == actual, (want, actual)
    assert max(max(roots) + width for _, _, roots, width in physical) <= h8[7]
    allowed_writes = span(1, 256) | span(h8[5], h8[7] - h8[5])
    assert all(
        {a for root in bases for a in span(root, width)} <= allowed_writes
        for _, e, bases, width in physical
        if e == "store"
    )
    index_words = span(h8[5], h8[6] - h8[5])
    defined = set()
    initial_reads = set()
    for event in physical_events:
        initial_reads.update((event.may_read & index_words) - defined)
        defined.update(event.must_write)
    assert initial_reads == {word + 1 for word in frame.INITIAL_INDEX_READS}
    lowering["initial_index_reads"] = sorted(initial_reads)
    lowering.update(entry)
    lowering.update(reserve)
    lowering["checked_abstract_memory_sites"] = len(physical)
    return seven, eight, lowering


def dispatch(seven, eight):
    """Emit a header-field conditional jump and isolate each linear arm."""
    assert len(seven) and len(eight)
    legal = ("add_imm", "select", "vselect")
    assert all(slot[0] in legal for bundle in seven + eight for slot in bundle.get("flow", ()))
    seven = [{e: ss for e, ss in b.items() if e != "debug"} for b in seven]
    eight = [{e: ss for e, ss in b.items() if e != "debug"} for b in eight]
    used_on_entry = scratch_liveness(seven)[1][0] | scratch_liveness(eight)[1][0] | {0}
    scratch = range(f.SCRATCH_SIZE)
    guard_base = next(base for base in scratch if base + W <= len(scratch) and not span(base, W) & used_on_entry)
    seven_word = next(word for word in scratch if word not in used_on_entry and word not in span(guard_base, W))
    (h7, _), _ = layouts()
    tree_field = 4
    tree = guard_base + tree_field
    guard = [
        {"load": [["vload", guard_base, 0], ["const", seven_word, h7[tree_field]]]},
        {"alu": [["==", tree, tree, seven_word]]},
        {"flow": [["cond_jump", tree, 0]]},
    ]
    if "flow" not in eight[-1]:
        eight[-1] = dict(eight[-1], flow=[["halt"]])
    else:
        eight.append({"flow": [["halt"]]})
    start_seven = len(guard) + len(eight)
    guard[-1]["flow"][0][2] = start_seven
    return guard + eight + seven, {
        7: list(range(len(guard))) + list(range(start_seven, start_seven + len(seven))),
        8: list(range(start_seven)),
    }


def dispatch_native(seven, native):
    """Coissue the entry predicate in the portable native startup."""
    native = deepcopy([{e: ss for e, ss in b.items() if e != "debug"} for b in native])
    instructions, uses, _ = lowerer.split_uses(native, set())
    frame_entry = scratch_liveness(seven)[1][0]
    writes, live = scratch_liveness(native)
    first, second, third = native[:3]

    # Existing scalar loads read ABI fields 4 and 6. Replace them with copies
    # from the header vector issued in their preceding bundle.
    (addr4,) = (slot[1] for slot in first["flow"] if slot[0] == "add_imm" and slot[2:] == [0, 4])
    (six,) = (slot for slot in first["load"] if slot[0] == "const" and slot[2] == 6)
    addr6 = six[1]
    tree_load, values_load = second["load"]
    assert tree_load[0] == values_load[0] == "load"
    assert (tree_load[2], values_load[2]) == (addr4, addr6)
    tree, values = tree_load[1], values_load[1]

    # Delay the first hash broadcast until the native-only path. Its literal
    # remains live in a temporary that the unexecuted donor does not need.
    (const,) = (op for op in instructions if op.tick == 0 and op.engine == "load" and op.slot is not six)
    (broadcast,) = (
        op
        for op in instructions
        if op.tick == 1 and op.engine == "valu" and op.slot[0] == "vbroadcast" and op.slot[2] == const.slot[1]
    )
    assert uses[const.writes[0]] == list(broadcast.operands)
    bv_users = {id(operand) for version in broadcast.writes for operand in uses[version]}
    assert min(op.tick for op in instructions for operand in op.operands if id(operand) in bv_users) > 3
    assert not {word for _, word in broadcast.writes} & set.union(*writes[2:4])
    short_conflict = frame_entry | set.union(*writes[:4], *live[:5])
    scratch = range(f.SCRATCH_SIZE)
    home = next(word for word in scratch if word not in short_conflict)
    const.slot[1] = home
    second["valu"].remove(broadcast.slot)
    if not second["valu"]:
        del second["valu"]
    broadcast.slot[2] = home
    lowerer.new_slot(native[3], "valu", broadcast.slot)
    short_conflict |= {home}
    header = next(base for base in scratch if base + W <= len(scratch) and not span(base, W) & short_conflict)
    free = (word for word in scratch if word not in short_conflict | span(header, W))
    condition, imm = next(free), next(free)

    (bank_base,) = third["flow"]
    assert bank_base[0] == "add_imm" and bank_base[2] == tree
    first["load"][first["load"].index(six)] = ["vload", header, 0]
    second["load"] = [six, ["const", imm, bank_base[3]]]
    for op in (["+", tree, header + 4, 0], ["+", values, header + 6, 0], ["&", condition, header + 4, addr4]):
        lowerer.new_slot(second, "alu", op)
    lowerer.new_slot(third, "alu", ["+", bank_base[1], tree, imm])
    assert all((layout[4] & 4 != 0) == (layout[4] == 7) for layout, _ in layouts())
    assert all(
        not lowerer.footprint(e, slot)[1] & frame_entry
        for bundle in native[:3]
        for e, slots in bundle.items()
        for slot in slots
    )
    assert native[-1].get("flow") is None
    third["flow"] = [["cond_jump", condition, len(native)]]
    native[-1]["flow"] = [["halt"]]
    return native + seven, {
        7: list(range(3)) + list(range(len(native), len(native) + len(seven))),
        8: list(range(len(native))),
    }


def trace_machine(model):
    class Trace(model.Machine):
        def __init__(self, image, tape):
            super().__init__(image, tape, model.DebugInfo({}), n_cores=model.N_CORES)
            self.enable_pause = self.enable_debug = False
            self.path = []
            self.reads, self.writes = set(), set()

        def step(self, bundle, core):
            self.path.append(core.pc - 1)
            for slot in bundle.get("load", ()):
                if slot[0] == "const":
                    continue
                op, _, address, *args = slot
                base = core.scratch[address + (args[0] if op == "load_offset" else 0)]
                self.check_range(base, W if op == "vload" else 1, self.reads)
            for op, address, _ in bundle.get("store", ()):
                self.check_range(core.scratch[address], W if op == "vstore" else 1, self.writes)
            super().step(bundle, core)

        def check_range(self, base, width, out):
            assert 0 <= base <= len(self.mem) - width, (self.cycle, base, width)
            out.update(span(base, width))

    return Trace


def replay(tape, header, expected_path, seeds, native=False):
    model = f if header == 7 else problem
    cls = trace_machine(model)
    runs = []
    for seed, stress in seeds:
        for perturb in (False, True):
            image = input_image(model, seed, stress)
            assert image[4] == header
            indices, values = image[5:7]
            end = values + image[2]
            expected = list(model.reference_kernel2(image.copy(), {}))[-1]
            if perturb:
                rng = random.Random(seed + 1_000_003)
                # Keep the four early-read index words at the benchmark's entry values.
                for word in (
                    span(indices, values - indices)
                    - {indices + word - frame.INDICES for word in frame.INITIAL_INDEX_READS}
                ) | span(end, len(image) - end):
                    image[word] = rng.getrandbits(32) | 1
            initial = tuple(image)
            machine = cls(image, tape)
            machine.run()
            assert tuple(image) == initial
            assert machine.path == expected_path, (header, seed, perturb, machine.path[:10])
            assert machine.cycle == len(expected_path), (header, seed, perturb, machine.cycle)
            assert machine.mem[values:end] == expected[values:end], (header, seed, stress, perturb, "value")
            assert tuple(machine.mem[:indices]) == initial[:indices], (header, seed, stress, perturb, "header/tree")
            assert tuple(machine.mem[end:]) == initial[end:], (header, seed, stress, perturb, "extra RAM")
            allowed = span(indices, end - indices)
            if not native:
                allowed |= span(header - 7, 256)
            assert machine.writes <= allowed and machine.reads <= span(0, end), (header, seed, perturb)
            runs.append((seed, stress, perturb, machine.cycle))
    return runs


def emit(out, name, instrs):
    path = out / (name + ".kernel.json")
    height, batch, rounds = SHAPE
    data = (
        json.dumps(
            {
                "forest_height": height,
                "batch_size": batch,
                "rounds": rounds,
                "values_only": True,
                "instrs": instrs,
            },
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    write_new_or_equal(path, data)
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="local pinned public 880 capture")
    parser.add_argument("--out", type=Path, required=True, help="output directory under ignored artifacts/")
    parser.add_argument("--seeds", type=int, default=64)
    parser.add_argument("--native", type=Path, help="rebuilt graded native control")
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to((ROOT / "artifacts").resolve()):
        parser.error("--out must be under this checkout’s ignored artifacts directory")
    if args.seeds < 0:
        parser.error("--seeds must be nonnegative")
    if not __debug__:
        parser.error("address and replay checks require Python assertions")
    out.mkdir(parents=True, exist_ok=True)
    seven, eight, lowering = build_donor(args.archive)
    dual, paths = dispatch(seven, eight)
    cases = [(seed, False) for seed in (123, 9241, *range(args.seeds))]
    cases += [(seed, True) for seed in range(min(args.seeds, 8))]
    candidates = [
        ("donor-dual", dual, paths, set()),
        ("donor-frozen-control", seven, {7: list(range(len(seven)))}, set()),
        ("donor-local-control", eight, {8: list(range(len(eight)))}, set()),
    ]
    if args.native:
        native_bytes = args.native.read_bytes()
        digest = hashlib.sha256(native_bytes).hexdigest()
        if digest != "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23":
            parser.error("--native must be the rebuilt 895-cycle graded control")
        native = json.loads(native_bytes)["instrs"]
        fallback, routes = dispatch_native(seven, native)
        candidates.extend(
            (
                ("native-portable-control", native, {h: list(range(len(native))) for h in (7, 8)}, {7, 8}),
                ("donor-native-fallback", fallback, routes, {8}),
            )
        )
    report = {"lowering": lowering}
    for name, tape, routes, native_headers in candidates:
        record = {"bundles": len(tape), "layouts": {}}
        for header, path in routes.items():
            runs = replay(tape, header, path, cases, native=header in native_headers)
            record["layouts"][header] = {"samples": len(runs), "cycles": sorted({r[-1] for r in runs})}
        record["program_sha256"] = emit(out, name, tape)
        report[name] = record
        print(name, record, flush=True)
    write_new_or_equal(out / "results.json", (json.dumps(report, indent=2) + "\n").encode())
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
