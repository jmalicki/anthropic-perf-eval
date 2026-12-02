"""Price bank substitutions in the public D5–D9 dependency cut."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import product
import argparse
import hashlib
import json
from pathlib import Path

from ortools.sat.python import cp_model

from scripts.inspect_schedule import slot_effects
from scripts.research.public_d5_d9_cone import PINS, closure, trace
from scripts.research.ssa_slot_cut import work
from upstream.tests import frozen_problem as f

ENCODING = f.HASH_STAGES[-1][1]
WIDTH = f.VLEN
CUT = range(5, 11)
FIXED_7 = {"alu": 1728, "valu": 274, "load": 869, "store": 1684, "flow": 337}
FIXED_8 = {"alu": 1738, "valu": 274, "load": 872, "store": 1685, "flow": 337}
PORTABLE = {"alu": 2044, "valu": 200, "load": 872, "store": 1685, "flow": 338}


class Donor:
    def __init__(self, path, score, seed):
        self.tape = json.loads(path.read_bytes())["instrs"]
        digest = hashlib.sha256(json.dumps(self.tape, separators=(",", ":")).encode()).hexdigest()
        if digest != PINS[score]:
            raise ValueError(f"wrong {score} tape")
        self.data = {}
        self.counts = trace(self.tape, score, seed, reload_trace=self.data, setup_loads=True)
        self.score = score
        self.seed = seed

    def __getattr__(self, name):
        try:
            return self.data[name]
        except KeyError as error:
            raise AttributeError(name) from error

    def root(self, rnd, item):
        return self.d10_starts[item] if rnd == 10 else self.heads[rnd, item]

    def op(self, token):
        return self.slots[token[:3]][1]

    def operand(self, token, index):
        return self.operands[token][index][1]

    def operand_with_value(self, token, value):
        hits = [src for _, src, arg in self.operands[token] if arg == value]
        if len(hits) != 1 or hits[0] is None:
            raise ValueError(f"ambiguous input {value} at {token}")
        return hits[0]

    def node_and_state(self, rnd, item):
        root = self.root(rnd, item)
        encoding = ENCODING if rnd < 9 else 0
        node = self.reference[rnd, item, "node_val"] ^ encoding
        state = self.reference[rnd, item, "val"] ^ encoding
        return self.operand_with_value(root, node), self.operand_with_value(root, state)

    def check_child(self, token, packet, fields):
        direct = tuple(operand[1] for operand in self.operands[token][1:])
        if self.op(token)[0] != "vselect" or direct != tuple((*packet, field) for field in fields):
            raise ValueError("child is not selected from the expected full packet")

    def packet(self, rnd, item):
        node, _ = self.node_and_state(rnd, item)
        address, supplier, opcode, lane, _, _ = self.load_address[node]
        if opcode != "vload" or lane != 2:
            raise ValueError(f"unexpected D{rnd} packet")
        return node[:3], supplier, address - lane


@dataclass(frozen=True)
class Lane:
    item: int
    packet: tuple
    child: tuple
    state5: tuple
    flag5: tuple
    flag6: tuple
    pointer: tuple
    anchor: tuple
    mix6: tuple
    address9: tuple
    address10: tuple


def bind_861(donor):
    """Recover the child and pointer suppliers, including the independent late carry."""
    by_group = []
    branches = defaultdict(list)
    for token, args in donor.operands.items():
        if len(args) == 2 and args[1][2] == 1 and donor.op(token)[0] == "&":
            branches[args[0][1]].append(token)
    for group in range(32):
        lanes = []
        for i in range(group * WIDTH, (group + 1) * WIDTH):
            packet, _, _ = donor.packet(5, i)
            packet7, pointer, start7 = donor.packet(7, i)
            child, state5 = donor.node_and_state(6, i)
            _, state6 = donor.node_and_state(7, i)
            (flag5,) = branches[state5]
            (flag6,) = branches[state6]
            anchor = (*packet, 4)
            child_store = donor.load_address[child][4]
            ptr_store = donor.load_address[pointer][4]
            if child_store is None or ptr_store is None:
                raise ValueError("bank reload did not read a stored version")
            lazy5, lazy6 = donor.values[flag5], donor.values[flag6]
            if donor.operand(child_store, 1) != (*packet, 1 - lazy5):
                raise ValueError("wrong D6 bank payload")
            expected_fields = (4, 6, 3, 5)
            parent = donor.reference[5, i, "idx"]
            for field, offset in enumerate(expected_fields, start=3):
                if donor.values[(*packet, field)] != 1022 - 4 * (4 * parent + offset):
                    raise ValueError("unexpected D5 four-pointer layout")
            if donor.values[anchor] + 8 * lazy5 + 4 * lazy6 != start7:
                raise ValueError("anchor digit fails the D7 packet address")
            if donor.values[(*packet, 1 - lazy5)] != donor.reference[6, i, "node_val"] ^ ENCODING:
                raise ValueError("D6 child polarity differs")
            child8, _ = donor.node_and_state(8, i)
            donor.check_child(child8, packet7, (1, 0))
            load9, _ = donor.node_and_state(9, i)
            address9 = donor.load_address[load9][1]
            address10 = donor.root(10, i)
            if (
                donor.op(address9)[0] != "-"
                or donor.operand(address9, 1) != pointer
                or donor.operand(address10, 0) != address9
                or donor.operands[address10][1][2] != 2
            ):
                raise ValueError("D7 carry does not reach D9 and D10 as expected")
            lanes.append(
                Lane(i, packet, child, state5, flag5, flag6, pointer, anchor, donor.root(6, i), address9, address10)
            )
        for field in ("child", "pointer", "mix6"):
            if len({getattr(lane, field)[:3] for lane in lanes}) != 1:
                raise ValueError(f"R6/R7 group ports do not share {field}")
        by_group.append(tuple(lanes))
    return by_group


def census(donor):
    clients = defaultdict(set)
    for rnd in CUT:
        for i in range(256):
            for token in closure(donor.parents, [donor.root(rnd, i)], donor.stops):
                if token[1] == "load":
                    clients[token[:3]].add(rnd)
    return {
        "/".join(map(str, span)): count
        for span, count in sorted(Counter(tuple(sorted(rounds)) for rounds in clients.values()).items())
    }


def audit_864(donor):
    """Check 864's same logical ports and the different R7 anchor supplier."""
    children, anchor_loads = set(), set()
    for i in range(256):
        packet, _, _ = donor.packet(5, i)
        packet7, pointer, start7 = donor.packet(7, i)
        child, _ = donor.node_and_state(6, i)
        donor.check_child(child, packet, (1, 0))
        child8, _ = donor.node_and_state(8, i)
        donor.check_child(child8, packet7, (1, 0))
        anchor = donor.operand(pointer, 2)
        writer = donor.load_address[anchor][4]
        if (
            donor.op(pointer)[0] != "multiply_add"
            or donor.operand(writer, 1) != (*packet, 3)
            or donor.values[pointer] != start7
        ):
            raise ValueError("D7 anchor did not come from the D5 field-3 transpose")
        load9, _ = donor.node_and_state(9, i)
        address9 = donor.load_address[load9][1]
        if donor.operand(address9, 1) != pointer or donor.operand(donor.root(10, i), 0) != address9:
            raise ValueError("864 carry differs")
        children.add(child[:3])
        anchor_loads.add(anchor[:3])
    return {"D6_selects": len(children), "D7_anchor_reloads": len(anchor_loads)}


def static_words(donor, first, last, value):
    """Geometry-only writes at this value whose versions survive the whole interval."""
    versions = defaultdict(list)
    for token, value_at_write in donor.values.items():
        versions[donor.words[token]].append((token, value_at_write))
    for word, entries in sorted(versions.items()):
        prior = [int_value for token, int_value in entries if token[0] <= first]
        producers = [token for token, _ in entries if token[0] <= first]
        if not any(first < token[0] <= last for token, _ in entries) and prior:
            if prior[-1] == value and donor.geometry_only[producers[-1]]:
                yield word


def scratch_outside(donor, first, last):
    blocked = {word for token, word in donor.words.items() if token[1] != "store" and first <= token[0] <= last}
    blocked.update(
        word
        for token, args in donor.operands.items()
        if token[0] >= first
        for word, producer, _ in args
        if producer is None or producer[0] <= last
    )
    return set(range(f.SCRATCH_SIZE)) - blocked


def free_vector(free):
    return next(word for word in sorted(free) if set(range(word, word + WIDTH)) <= free)


def emit_lane_variants(lanes, donor):
    """Emit warm alternatives with distinct scratch, then exercise real group ports."""
    scratch = [0] * f.SCRATCH_SIZE
    # This fixture is independent of the donor's allocated scratch. All inputs
    # are reaching donor versions. Output values are compared in item order.
    for i, lane in enumerate(lanes):
        for field in range(7):
            scratch[8 * field + i] = donor.values[(*lane.packet, field)]
        for base, token in ((56, lane.flag5), (64, lane.flag6), (72, lane.state5)):
            scratch[base + i] = donor.values[token]
    for base, constant in ((80, 0), (88, 4), (96, 8)):
        scratch[base : base + WIDTH] = [constant] * WIDTH

    # The real packet inputs start as AoS so the copy operations have their
    # original role, even on fixtures where only the output identity matters.
    for i in range(WIDTH):
        for field in range(7):
            scratch[300 + i * WIDTH + field] = scratch[8 * field + i]

    def arithmetic(op, dest, left, right):
        return {"alu": [(op, dest + i, left + i, right + i) for i in range(WIDTH)]}

    def select(dest, pred, on_true, on_false):
        return {"flow": [("vselect", dest, pred, on_true, on_false)]}

    def copies(fields, dest):
        rows = [
            ("^", dest + j * WIDTH + i, 300 + i * WIDTH + field, 80 + i)
            for j, field in enumerate(fields)
            for i in range(WIDTH)
        ]
        return [
            {"alu": rows[start : start + f.SLOT_LIMITS["alu"]]} for start in range(0, len(rows), f.SLOT_LIMITS["alu"])
        ]

    def child_scalar():
        return [{"flow": [("select", 224 + i, 56 + i, 300 + i * WIDTH, 301 + i * WIDTH)]} for i in range(WIDTH)]

    variants = {
        "child_pack": copies((0, 1), 104) + [select(224, 56, 104, 112)],
        "child_scalar": child_scalar(),
        "child_alu": [
            arithmetic("-", 104, 80, 56),
            {"alu": [("^", 112 + i, 300 + i * WIDTH, 301 + i * WIDTH) for i in range(WIDTH)]},
            arithmetic("&", 112, 112, 104),
            {"alu": [("^", 224 + i, 301 + i * WIDTH, 112 + i) for i in range(WIDTH)]},
        ],
        "anchor_vector": copies((4,), 136)
        + [
            {"valu": [("multiply_add", 136, 56, 96, 136)]},
            {"valu": [("multiply_add", 240, 64, 88, 136)]},
        ],
        "anchor_scalar": [
            arithmetic("*", 136, 56, 96),
            {"alu": [("+", 136 + i, 136 + i, 304 + i * WIDTH) for i in range(WIDTH)]},
            arithmetic("*", 144, 64, 88),
            arithmetic("+", 240, 136, 144),
        ],
        "pointer_scalar": [
            sta
            for i in range(WIDTH)
            for sta in (
                {"flow": [("select", 160 + i, 64 + i, 306 + i * WIDTH, 304 + i * WIDTH)]},
                {"flow": [("select", 168 + i, 64 + i, 305 + i * WIDTH, 303 + i * WIDTH)]},
                {"flow": [("select", 240 + i, 56 + i, 168 + i, 160 + i)]},
            )
        ],
    }
    return scratch, variants


def check_group_variants(lanes, donor):
    scratch, variants = emit_lane_variants(lanes, donor)
    counts = {}
    for name, code in variants.items():
        # Child paths include the original next prehash operation. Pointer paths
        # compare the exact R7 addresses required by the retained consumers.
        child = name.startswith("child_")
        if child:
            code = [*code, {"valu": [("^", 224, 224, 72)]}]
        machine = f.Machine(donor.memory, code, f.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        machine.cores[0].scratch[:] = scratch
        machine.run()
        read = machine.cores[0].scratch
        base = 224 if child else 240
        actual = read[base : base + WIDTH]
        expected = [donor.values[lane.mix6 if child else lane.pointer] for lane in lanes]
        if actual != expected:
            raise ValueError(f"{name} emits a different child mix or address port")
        counts[name] = dict(
            Counter(
                {engine: sum(len(b.get(engine, ())) for b in code) for engine in f.SLOT_LIMITS if engine != "debug"}
            )
        )
    return counts


def physical_child_splice(donor, lanes, kind):
    """Probe the native calendar, then replay the same ports with extra bundles."""
    if kind not in ("child_pack", "child_scalar"):
        raise ValueError(kind)
    child_issue = lanes[0].child[:3]
    mix_issue = lanes[0].mix6[:3]
    ticks = sorted({lane.packet[0] for lane in lanes})
    first, last = ticks[0], mix_issue[0]
    packet_ready = {lane.item: lane.packet[0] + 1 for lane in lanes}
    flag_ready = max(lane.flag5[0] for lane in lanes) + 1
    model = cp_model.CpModel()
    removed = {child_issue}
    if kind == "child_pack":
        removed.add(mix_issue)
    # The fixed calendar is allowed to choose all new issue times freely, even
    # before considering scratch versions. Failure here is an issue-only bound.
    requests = []
    if kind == "child_pack":
        for lane in lanes:
            requests.extend(("alu", packet_ready[lane.item], child_issue[0]) for _ in range(2))
        requests.append(("flow", flag_ready, child_issue[0]))
        requests.extend(("alu", mix_issue[0], mix_issue[0]) for _ in lanes)
    else:
        requests.extend(("flow", lane.flag5[0] + 1, child_issue[0]) for lane in lanes)
    by_slot = defaultdict(list)
    for engine, release, deadline in requests:
        choices = []
        for tick in range(release, deadline + 1):
            choice = model.new_bool_var(f"{engine}_{len(by_slot[engine, tick])}@{tick}")
            by_slot[engine, tick].append(choice)
            choices.append(choice)
        model.add_exactly_one(choices)
    reserved = Counter((tick, engine) for tick, engine, i in donor.slots if (tick, engine, i) not in removed)
    for (engine, tick), options in by_slot.items():
        model.add(sum(options) <= f.SLOT_LIMITS[engine] - reserved[tick, engine])
    solver = cp_model.CpSolver()
    status = solver.status_name(solver.solve(model))

    pending = defaultdict(list)
    replacements = {}
    if kind == "child_pack":
        # Read the unmodified producer versions. Pack to the existing predicate
        # permutation so no predicate copies are needed. The result aliases arm 0.
        free = scratch_outside(donor, first, last)
        arm0 = free_vector(free)
        arm1 = free_vector(free - set(range(arm0, arm0 + WIDTH)))
        flags = [donor.words[lane.flag5] for lane in lanes]
        pred = min(flags)
        if set(flags) != set(range(pred, pred + WIDTH)):
            raise ValueError("predicate does not admit a full-width view")
        one = next(static_words(donor, first, last, 1))
        pack = defaultdict(list)
        for lane in lanes:
            offset = donor.words[lane.flag5] - pred
            pack[lane.packet[0]].extend(
                [
                    ("*", arm0 + offset, donor.words[(*lane.packet, 0)], one),
                    ("*", arm1 + offset, donor.words[(*lane.packet, 1)], one),
                ]
            )
        for tick, copies in pack.items():
            pending[tick, "after"].append({"alu": copies})
        pending[flag_ready - 1, "after"].append({"flow": [("vselect", arm0, pred, arm0, arm1)]})
        pending[last, "after"].append(
            {
                "alu": [
                    ("^", donor.words[lane.mix6], donor.words[lane.state5], arm0 + donor.words[lane.flag5] - pred)
                    for lane in lanes
                ]
            }
        )
        scratch_words = WIDTH * 2
    else:
        temp = free_vector(scratch_outside(donor, first, last))
        for lane in lanes:
            pending[flag_ready - 1, "after"].append(
                {
                    "flow": [
                        (
                            "select",
                            temp + lane.child[-1],
                            donor.words[lane.flag5],
                            donor.words[(*lane.packet, 0)],
                            donor.words[(*lane.packet, 1)],
                        )
                    ]
                }
            )
        original = list(donor.op(lanes[0].mix6))
        bank = donor.words[lanes[0].child] - lanes[0].child[-1]
        (index,) = [i for i in (2, 3) if original[i] == bank]
        original[index] = temp
        replacements[mix_issue] = original
        scratch_words = WIDTH
    witness = replay_splice(donor, pending, removed, replacements)
    return {"menu": kind, "frozen_calendar": status, "additional_scratch": scratch_words, **witness}


def replay_splice(donor, inserts, removed, replacements=None):
    """Keep original PC and all outside reads. Extra bundles have normal capacities."""
    baseline = f.Machine(donor.memory, donor.tape, f.DebugInfo({}))
    baseline.enable_pause = baseline.enable_debug = False
    replacements = replacements or {}

    class Machine(f.Machine):
        tick = 0
        checked_words = 0
        checked_memory_words = 0

        def step(self, bundle, core):
            old = baseline.cores[0]
            if old.pc != core.pc - 1:
                raise ValueError("outside control flow changed")
            old.pc += 1
            tick = self.tick
            run_insert = super().step
            for extra in inserts.get((tick, "before"), ()):
                run_insert(extra, core)
            kept = defaultdict(list)
            for engine, slots in bundle.items():
                for idx, slot in enumerate(slots):
                    location = tick, engine, idx
                    if location in removed:
                        continue
                    _, original_reads = slot_effects(engine, slot)
                    slot = replacements.get(location, slot)
                    kept[engine].append(slot)
                    _, reads = slot_effects(engine, slot)
                    if slot[0] in {"jump_indirect", "cond_jump", "cond_jump_rel"}:
                        reads = [*reads, (slot[1], 1)]
                        original_reads = reads
                    for (original_word, original_width), (word, width) in zip(original_reads, reads, strict=True):
                        if (
                            original_width != width
                            or old.scratch[original_word : original_word + width] != core.scratch[word : word + width]
                        ):
                            raise ValueError(f"outside scratch operand changed at {location}: {word}")
                        self.checked_words += width
                    if engine == "load" and slot[0] != "const":
                        start = old.scratch[slot[2] + (slot[3] if slot[0] == "load_offset" else 0)]
                        width = WIDTH if slot[0] == "vload" else 1
                        if self.mem[start : start + width] != baseline.mem[start : start + width]:
                            raise ValueError(f"outside loaded memory changed at {location}: {start}")
                        self.checked_memory_words += width
            baseline.step(bundle, old)
            run_insert(kept, core)
            for extra in inserts.get((tick, "after"), ()):
                run_insert(extra, core)
            self.tick += 1

    machine = Machine(donor.memory, donor.tape, f.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    if machine.mem != baseline.mem or machine.cycle != donor.score:
        raise ValueError("splice changed final memory or the original PC path")
    return {
        "extra_bundles": sum(map(len, inserts.values())),
        "checked_outside_scratch_word_reads": machine.checked_words,
        "checked_outside_memory_word_reads": machine.checked_memory_words,
        "final_memory_words": len(machine.mem),
    }


def flag_permutation(donor, lanes, field):
    words = [donor.words[getattr(lane, field)] for lane in lanes]
    base = min(words)
    offsets = tuple(word - base for word in words)
    return offsets if set(offsets) == set(range(WIDTH)) else None


def check_strided_group(lanes, donor):
    """Replay relocated width-eight packets, the split child selects and anchor carry."""
    scratch = [0] * f.SCRATCH_SIZE
    memory = []
    item_order = sorted(range(WIDTH), key=lambda i: lanes[i].packet)
    rail = {i: (order % 2, 2 * (order // 2)) for order, i in enumerate(item_order)}
    ptr_base, flags5, flags6, prev4, child_bit, root5 = 32, 40, 48, 56, 64, 80
    anchor, child, out6, out7, four, eight = 100, 112, 128, 152, 184, 192
    scratch[four : four + WIDTH] = [4] * WIDTH
    scratch[eight : eight + WIDTH] = [8] * WIDTH
    mix5, carry9, carry10, digit10 = 200, 208, 216, 224
    state5 = 232
    lane_offsets = flag_permutation(donor, lanes, "flag5")
    if lane_offsets is None or lane_offsets != flag_permutation(donor, lanes, "flag6"):
        raise ValueError("strided witness requires the shared flag permutation")
    for i, lane in enumerate(lanes):
        packet_field_values = [donor.values[(*lane.packet, j)] for j in range(WIDTH)]
        memory.extend(packet_field_values)
        scratch[ptr_base + i] = i * WIDTH
        scratch[flags5 + lane_offsets[i]] = donor.values[lane.flag5]
        scratch[flags6 + lane_offsets[i]] = donor.values[lane.flag6]
        scratch[state5 + i] = donor.values[lane.state5]
        _, d4_state = donor.node_and_state(5, lane.item)
        scratch[prev4 + i] = donor.values[d4_state]
        scratch[carry9 + i] = donor.values[donor.operand(lane.address9, 0)]
        scratch[digit10 + i] = donor.values[donor.operand(lane.address10, 2)]
    rails = (300, 320)
    code = []
    for first in range(0, WIDTH, 2):
        pair = item_order[first : first + 2]
        load = {"load": [("vload", rails[rail[i][0]] + rail[i][1], ptr_base + i) for i in pair]}
        if first:
            code[-1].update(load)
        else:
            code.append(load)
        consume = []
        for i in pair:
            group, offset = rail[i]
            base = rails[group] + offset
            consume += [
                ("^", root5 + i, prev4 + i, base + 2),
                ("^", anchor + lane_offsets[i], base + 4, 0),
                ("^", child_bit + 8 * group + offset, flags5 + lane_offsets[i], 0),
            ]
        code.append({"alu": consume})
    for group in (0, 1):
        base = rails[group]
        code.append({"flow": [("vselect", child + 8 * group, child_bit + 8 * group, base, base + 1)]})
    code.append(
        {
            "alu": [("^", out6 + i, state5 + i, child + 8 * rail[i][0] + rail[i][1]) for i in range(WIDTH)],
            "valu": [("multiply_add", anchor, flags5, eight, anchor)],
        }
    )
    code.append({"valu": [("multiply_add", out7, flags6, four, anchor)]})
    code.append({"alu": [("-", mix5 + i, carry9 + i, out7 + lane_offsets[i]) for i in range(WIDTH)]})
    code.append({"valu": [("multiply_add", carry10, mix5, 264, digit10)]})
    scratch[264 : 264 + WIDTH] = [2] * WIDTH

    machine = f.Machine(memory, code, f.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.cores[0].scratch[:] = scratch
    machine.run()
    results = machine.cores[0].scratch
    expected = {
        root5: [donor.root(5, lane.item) for lane in lanes],
        out6: [lane.mix6 for lane in lanes],
        mix5: [lane.address9 for lane in lanes],
        carry10: [lane.address10 for lane in lanes],
    }
    for base, ports in expected.items():
        if results[base : base + WIDTH] != [donor.values[port] for port in ports]:
            raise ValueError(f"strided packets fail group {lanes[0].item // WIDTH} port at {base}")
    if any(results[out7 + off] != donor.values[lane.pointer] for off, lane in zip(lane_offsets, lanes, strict=True)):
        raise ValueError("strided packets fail permuted R7 addresses")
    return {
        "reproduced_ports": (len(expected) + 1) * WIDTH,
        "cycles": machine.cycle,
        "full_width_packet_reads": WIDTH,
        "full_width_child_selects": 2,
        "anchor_copies": WIDTH,
        "child_flag_copies": WIDTH,
        "address_VALU": 2,
    }


def variant_demands(lanes, child, pointer):
    """Dependencies newly required when removing each physical reload."""
    replacements = {}
    for lane in lanes:
        if child != "bank":
            replacements[lane.child] = [lane.flag5, (*lane.packet, 0), (*lane.packet, 1)]
        if pointer != "bank":
            fields = [lane.anchor] if pointer.startswith("anchor") else [(*lane.packet, field) for field in range(3, 7)]
            replacements[lane.pointer] = [lane.flag5, lane.flag6, *fields]
    return replacements


CHILD_PRICE = {
    "bank": {},
    "child_pack": {"alu": 24, "valu": -1, "flow": 1},
    "child_scalar": {"flow": 8},
    "child_alu": {"alu": 32},
}
POINTER_PRICE = {
    "bank": {},
    "anchor_vector": {"alu": 16, "valu": 2},
    "anchor_rebind": {"alu": 8, "valu": 2},
    "anchor_scalar": {"alu": 32},
    "pointer_scalar": {"flow": 24},
}


def add_counts(*inputs):
    return {key: sum(obj.get(key, 0) for obj in inputs) for key in ("alu", "valu", "load", "store", "flow")}


def pooled(counts):
    return counts["alu"] + WIDTH * counts["valu"]


@dataclass
class Cover:
    group: int
    child: str
    pointer: str
    warm: frozenset
    literal: frozenset
    changes: dict

    @property
    def name(self):
        return f"{self.child}/{self.pointer}"


def cover_options(donor, groups):
    options = []
    issued_versions = defaultdict(set)
    readers = defaultdict(set)
    for token, operands in donor.operands.items():
        for _, producer, _ in operands:
            readers[producer].add(token)
    for token in donor.values:
        issued_versions[token[:3]].add(token)
    for group, lanes in enumerate(groups):
        roots = [donor.root(rnd, lane.item) for rnd in CUT for lane in lanes]
        align5 = flag_permutation(donor, lanes, "flag5")
        align6 = flag_permutation(donor, lanes, "flag6")
        permitted_pointer = {lane.address9 for lane in lanes}
        for lane in lanes:
            node, _ = donor.node_and_state(7, lane.item)
            permitted_pointer.update(issued_versions[node[:3]])
        extras = set().union(*(readers[lane.pointer] for lane in lanes)) - permitted_pointer
        pairs = list(product(CHILD_PRICE, POINTER_PRICE))
        pairs += [("strided_child", "anchor_vector"), ("strided_child", "anchor_rebind")]
        for child, pointer in pairs:
            if child == "child_pack" and align5 is None:
                continue
            if pointer == "anchor_rebind" and (align5 is None or align5 != align6 or extras):
                continue
            if pointer == "anchor_vector" and (align5 is None or align5 != align6):
                continue
            changes = add_counts(CHILD_PRICE.get(child, {}), POINTER_PRICE[pointer])
            removed = set()
            if child in {"child_pack", "strided_child"}:
                removed.add(lanes[0].mix6[:3])
            if child == "strided_child":
                changes = add_counts(changes, {"alu": 16, "valu": -1, "flow": 2})
            if pointer == "anchor_rebind" and align5 != tuple(range(WIDTH)):
                # A permuted carried pointer has no stride-one R9 operand.
                # Keep R9's arithmetic and rebind entirely vector issues as
                # eight scalar operations with the original R9 output ports.
                valu = {lane.address9[:3] for lane in lanes if lane.address9[1] == "valu"}
                if any(issued_versions[pos] - {lane.address9 for lane in lanes} for pos in valu):
                    continue
                changes = add_counts(changes, {"alu": WIDTH * len(valu), "valu": -len(valu)})
            replacements = variant_demands(lanes, child, pointer)
            parents = donor.parents | replacements

            def positions(stops):
                return frozenset(
                    token[:3]
                    for token in closure(parents, roots, stops)
                    if token not in replacements and token[:3] not in removed
                )

            warm, literal = positions(donor.stops), positions(donor.setup_stops)
            # The old mix is removed via slot deletion and counted here in its
            # different new binding. Do not also subtract it in the delta.
            if removed:
                changes["valu"] += 1
            options.append(Cover(group, child, pointer, warm, literal, changes))
    return options


def setup_overlaps(donor, header):
    if header != 7:
        return set()
    matched = {(8, 1), (16, 0), (34, 0)}
    return {pos for pos, (pc, _) in donor.slots.items() if pos[1] == "load" and (pc, pos[2]) in matched}


def choose_groups(model, keys):
    choices = {key: model.new_bool_var(f"{key[0]}:{key[1]}") for key in sorted(keys)}
    by_group = defaultdict(list)
    for (group, _), choice in choices.items():
        by_group[group].append(choice)
    for group in by_group.values():
        model.add_exactly_one(group)
    return choices


def add_issue_budget(model, donor, covers, choices, budget, *, header, setup, load_savings=0, fixed_binding=False):
    """Charge the path-specific union of the slots reached by selected suppliers."""
    group_sizes = Counter(cover.group for cover in covers)
    overlap = setup_overlaps(donor, header)
    base = {position for cover in covers if cover.name == "bank/bank" for position in cover.warm}
    by_signature = defaultdict(list)
    for i, cover in enumerate(covers):
        slots = cover.warm if setup == "warm" else cover.literal
        for position in slots - overlap:
            if setup == "repacked" and position[1] == "load" and position not in base:
                continue
            by_signature[position].append(i)

    counts = defaultdict(list)
    always = Counter()
    signature_counts = defaultdict(Counter)
    for pos, options in by_signature.items():
        per_group = Counter(covers[i].group for i in options)
        if any(count == group_sizes[group] for group, count in per_group.items()):
            always[pos[1]] += 1
        else:
            signature_counts[tuple(options)][pos[1]] += 1
    for i, (signature, engines) in enumerate(signature_counts.items()):
        used = model.new_bool_var(f"shared_issued_{i}")
        model.add_max_equality(used, [choices[j] for j in signature])
        for engine, number in engines.items():
            counts[engine].append(used * number)
    for choice, cover in zip(choices, covers, strict=True):
        for engine, number in cover.changes.items():
            if number:
                counts[engine].append(choice * number)
    # The existing D10 address FMA reads a vector of twos. Two dependent
    # adds form 4 and 8 once. A scalar-only address menu can form the same
    # constants with two ALU instructions; vector constants also serve scalars.
    active = model.new_bool_var("anchor_constants")
    broadcast = model.new_bool_var("anchor_vector_constants")
    for enabled, candidates in (
        (active, [choice for choice, cover in zip(choices, covers, strict=True) if cover.pointer.startswith("anchor")]),
        (
            broadcast,
            [
                choice
                for choice, cover in zip(choices, covers, strict=True)
                if cover.pointer in {"anchor_vector", "anchor_rebind"}
            ],
        ),
    ):
        if candidates:
            model.add_max_equality(enabled, candidates)
        else:
            model.add(enabled == 0)
    counts["alu"].append(2 * (active - broadcast))
    counts["valu"].append(2 * broadcast)
    setup_allowance = {"warm": 0, "literal": 66 - len(overlap), "repacked": 55 if header == 7 else 58}[setup]
    if setup == "repacked":
        always["load"] += setup_allowance
    expressions = {engine: always[engine] + sum(counts[engine]) for engine in budget}
    max_load = min(budget["load"], 832 - load_savings + setup_allowance)
    model.add(expressions["load"] <= max_load)
    engines = ("alu", "valu", "store", "flow") if fixed_binding else ("store", "flow")
    for engine in engines:
        model.add(expressions[engine] <= budget[engine])

    return expressions, max_load


def solve_frontier(donor, covers, budget, *, header, setup, load_savings=0, seconds=10, fixed_binding=False):
    """Minimize full-width pooled arithmetic for one observed path."""
    model = cp_model.CpModel()
    by_cover = choose_groups(model, {(cover.group, cover.name) for cover in covers})
    choices = [by_cover[cover.group, cover.name] for cover in covers]
    expressions, max_load = add_issue_budget(
        model,
        donor,
        covers,
        choices,
        budget,
        header=header,
        setup=setup,
        load_savings=load_savings,
        fixed_binding=fixed_binding,
    )
    model.minimize(pooled(expressions))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "setup": setup,
        "header": header,
        "max_load": max_load,
        "pooled_budget": pooled(budget),
        "binding_constrained": fixed_binding,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        used = {engine: solver.value(expression) for engine, expression in expressions.items()}
        result.update(
            counts=used,
            pooled=pooled(used),
            pooled_room=pooled(budget) - pooled(used),
            lower_bound=round(solver.best_objective_bound),
            fixed_binding_fits=all(used[engine] <= budget[engine] for engine in budget),
            choices=dict(
                Counter(cover.name for choice, cover in zip(choices, covers, strict=True) if solver.value(choice))
            ),
            chosen_by_group={
                cover.group: cover.name for choice, cover in zip(choices, covers, strict=True) if solver.value(choice)
            },
        )
    return result


def solve_joint(studies, budget, *, header, setup, seconds):
    """Keep group selections fixed across the observed donor paths."""
    keys = [{(cover.group, cover.name) for cover in covers} for _, covers in studies]
    model = cp_model.CpModel()
    by_cover = choose_groups(model, set.intersection(*keys))
    zero = model.new_constant(0)
    all_counts = {}
    for donor, covers in studies:
        all_counts[donor.seed], _ = add_issue_budget(
            model,
            donor,
            covers,
            [by_cover.get((cover.group, cover.name), zero) for cover in covers],
            budget,
            header=header,
            setup=setup,
        )
    worst = model.new_int_var(0, 860 * 60, "worst_pooled")
    model.add_max_equality(worst, [pooled(expressions) for expressions in all_counts.values()])
    model.minimize(worst)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    row = {"status": solver.status_name(status), "pooled_budget": pooled(budget)}
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        row.update(
            worst_pooled=solver.value(worst),
            lower_bound=round(solver.best_objective_bound),
            chosen_by_group={group: name for (group, name), choice in by_cover.items() if solver.value(choice)},
            counts_by_seed={
                seed: {engine: solver.value(expression) for engine, expression in counts.items()}
                for seed, counts in all_counts.items()
            },
        )
    return row


def physical_anchor_splice(donor, lanes):
    """Replace the real R7 reload, keep the original ports for R7 through D10."""
    stage5 = max(lane.flag5[0] for lane in lanes)
    stage6 = max(lane.flag6[0] for lane in lanes)
    handoff = lanes[0].pointer[:3]
    first = min(lane.packet[0] for lane in lanes)
    free = sorted(scratch_outside(donor, first, handoff[0]))
    if len(free) < 2 * WIDTH + 1:
        raise ValueError("no scratch lease for scalar address carry")
    part5, part6 = free[:WIDTH], free[WIDTH : 2 * WIDTH]
    eight = free[2 * WIDTH]
    four = next(static_words(donor, stage5, stage6, 4))
    pending = defaultdict(list)
    pending[stage5, "after"] += [
        {"alu": [("+", eight, four, four)]},
        {"alu": [("*", t, donor.words[lane.flag5], eight) for t, lane in zip(part5, lanes, strict=True)]},
        {"alu": [("+", t, t, donor.words[lane.anchor]) for t, lane in zip(part5, lanes, strict=True)]},
    ]
    pending[stage6, "after"].append(
        {"alu": [("*", t, donor.words[lane.flag6], four) for t, lane in zip(part6, lanes, strict=True)]}
    )
    pending[handoff[0], "after"].append(
        {"alu": [("+", donor.words[lane.pointer], a, b) for a, b, lane in zip(part5, part6, lanes, strict=True)]}
    )
    return {"menu": "anchor_scalar", "additional_scratch": 2 * WIDTH + 1, **replay_splice(donor, pending, {handoff})}


def direct_stride_spills(persistent):
    """Minimum early scalar saves for 4 distinct packets on one width-eight rail.

    Give each live child distinct nonadjacent lanes and relax cross-rail
    interference, root deadlines, predicate compatibility, and store joins.
    """
    model = cp_model.CpModel()
    offsets = [model.new_int_var(0, WIDTH - 1, f"offset_{i}") for i in range(4)]
    spills = []
    placements = [
        (a, b, *(int(b <= a + field < b + WIDTH) for field in persistent))
        for a in range(WIDTH)
        for b in range(WIDTH)
        if abs(a - b) >= 2 and not any(b <= a + field < b + WIDTH for field in (0, 1))
    ]
    for i, earlier in enumerate(offsets):
        for j, later in enumerate(offsets[i + 1 :], start=i + 1):
            fields = [model.new_bool_var(f"cover_{i}_{j}_{field}") for field in persistent]
            model.add_allowed_assignments([earlier, later, *fields], placements)
            spills.extend((i, field, clobber) for field, clobber in zip(persistent, fields, strict=True))
    copies = []
    for i in range(4):
        for field in persistent:
            clobbers = [bit for packet, col, bit in spills if (packet, col) == (i, field)]
            if clobbers:
                copy = model.new_bool_var(f"spill_{i}_{field}")
                model.add_max_equality(copy, clobbers)
                copies.append(copy)
    model.minimize(sum(copies))
    solver = cp_model.CpSolver()
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError("no split packet rail arrangement")
    return {
        "four_packet_min_copies": solver.value(sum(copies)),
        "load_order_offsets": [solver.value(off) for off in offsets],
    }


def group_report(donor, lanes):
    return {
        "items": [lane.item for lane in lanes],
        "D5_packet_issues": [list(lane.packet) for lane in lanes],
        "D5_packet_bases": [donor.words[(*lane.packet, 0)] for lane in lanes],
        "D6_child_reload": list(lanes[0].child[:3]),
        "D6_child_stores": [donor.load_address[lane.child][4] for lane in lanes],
        "D6_mix": list(lanes[0].mix6[:3]),
        "D7_pointer_reload": list(lanes[0].pointer[:3]),
        "D7_pointer_stores": [donor.load_address[lane.pointer][4] for lane in lanes],
        "D5_flag_permutation": flag_permutation(donor, lanes, "flag5"),
        "D6_flag_permutation": flag_permutation(donor, lanes, "flag6"),
        "D9_addresses": [list(lane.address9) for lane in lanes],
        "D10_addresses": [list(lane.address10) for lane in lanes],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("donor_861", type=Path)
    parser.add_argument("donor_864", type=Path)
    parser.add_argument("--seeds", nargs="+", type=int, default=[1, 123, 9241])
    parser.add_argument("--seconds", type=float, default=8)
    parser.add_argument("--warm-savings", nargs="+", type=int, default=[18, 26, 29])
    args = parser.parse_args()
    studies = []
    result = {
        "single_rail_min_copies": {
            "four_pointer": direct_stride_spills((3, 4, 5, 6)),
            "single_anchor": direct_stride_spills((4,)),
        },
        "paths": [],
    }
    for seed in args.seeds:
        original = Donor(args.donor_861, 861, seed)
        compare = Donor(args.donor_864, 864, seed)
        groups = bind_861(original)
        group = groups[0]
        validated = {
            "isolated_counts": check_group_variants(group, original),
            "strided": check_strided_group(group, original),
            "whole_tape": [physical_child_splice(original, group, kind) for kind in ("child_pack", "child_scalar")],
        }
        validated["whole_tape"].append(physical_anchor_splice(original, group))
        covers = cover_options(original, groups)
        base = [cover for cover in covers if cover.name == "bank/bank"]
        if len(base) != len(groups):
            raise ValueError("missing bank control")
        for mode, name in (("warm", "warm_with_d10_starts"), ("literal", "charged_with_setup_candidate")):
            slots = set.union(*(set(getattr(cover, mode)) for cover in base))
            issued = work(slots)
            if any(issued[engine] != original.counts[name][engine] for engine in FIXED_7):
                raise ValueError(f"bank control differs from the published {mode} cone")
        path = {
            "seed": seed,
            "load_clients_861": census(original),
            "load_clients_864": census(compare),
            "supplier_864": audit_864(compare),
            "group": group_report(original, group),
            "constructions": validated,
            "frontier": [],
        }
        budgets = ((FIXED_7, 7), (FIXED_8, 8), (PORTABLE, 0))
        for savings in args.warm_savings:
            row = solve_frontier(
                original, covers, FIXED_7, header=7, setup="warm", load_savings=savings, seconds=args.seconds
            )
            path["frontier"].append(row | {"requested_savings": savings})
        for budget, header in budgets:
            for setup in ("repacked", "literal"):
                path["frontier"].append(
                    solve_frontier(original, covers, budget, header=header, setup=setup, seconds=args.seconds)
                )
            path["frontier"].append(
                solve_frontier(
                    original, covers, budget, header=header, setup="repacked", seconds=args.seconds, fixed_binding=True
                )
            )
        studies.append((original, covers))
        result["paths"].append(path)
    joint = solve_joint(studies, FIXED_7, header=7, setup="repacked", seconds=max(20, args.seconds))
    if "chosen_by_group" in joint:
        strided_groups = [
            group for group, choice in joint["chosen_by_group"].items() if choice.startswith("strided_child/")
        ]
        joint["strided_ports_checked"] = {}
        for original, _ in studies:
            groups = bind_861(original)
            joint["strided_ports_checked"][original.seed] = sum(
                check_strided_group(groups[group], original)["reproduced_ports"] for group in strided_groups
            )
    result["joint_repacked_7"] = joint
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
