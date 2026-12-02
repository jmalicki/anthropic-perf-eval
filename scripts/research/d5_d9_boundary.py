"""Audit D5–D9 hash carriers and replay the native D10 scalar-load surface."""

from argparse import ArgumentParser
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import random

import problem
from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import C5, key, signatures
from scripts.research.d5_d9_slot_budget import fixed_cut, read, tag
from scripts.research.public_d5_d9_cone import PINS, TAIL
from scripts.research.ssa_slot_cut import IssuedGraph, work
from upstream.tests import frozen_problem

LEAF_START = 1023
TREE_WORDS = 2047
ITEMS = 256
UINT32 = (1 << 32) - 1


class HashEncoding(str, Enum):
    TRUE = "true"
    LAZY = "lazy"


def hash_encoding(signature):
    if signature == "tail lazy XOR":
        return HashEncoding.LAZY
    if signature in {"tail true from e^C5", "tail true from shift^C5", "tail restore lazy"}:
        return HashEncoding.TRUE
    raise ValueError("not a full hash output")


def tail_fma_obstruction(mask=C5):
    """Witness that retuning the last FMA cannot absorb C5 into the unchanged tail.

    T(e) = e ^ (e >> 16) is linear and self-inverse over the 32 bits.
    A replacement e' must therefore equal e ^ T(C5). Since e = 9*j + C4
    with invertible 9 modulo 2**32, replacing that FMA makes e' affine in e.
    """
    delta = mask ^ (mask >> 16)
    bias = delta
    coefficient = (1 ^ delta) - bias
    for bit in range(1, 32):
        word = 1 << bit
        affine = (coefficient * word + bias) & UINT32
        required = word ^ delta
        if affine != required:
            return {"constraint_words": (0, 1, word), "affine": affine, "required": required}
    return None


@dataclass(frozen=True)
class LeafAddress:
    """A D10 original-tree address with explicit ABI and item provenance."""

    header: int
    item: int
    raw: int

    def __post_init__(self):
        if self.header not in (7, 8) or not 0 <= self.item < ITEMS:
            raise ValueError("invalid D10 address provenance")
        if not LEAF_START <= self.raw - self.header < TREE_WORDS:
            raise ValueError("D10 address is outside the original tree leaf range")

    def for_port(self, header, item):
        if (self.header, self.item) != (header, item):
            raise ValueError("D10 ABI or item differs")
        return self.raw

    def for_window(self, header, item, lane, *, index_tail):
        if header not in (7, 8) or item != self.item or not 0 <= lane < problem.VLEN or not 0 <= index_tail <= ITEMS:
            raise ValueError("invalid D10 window port")
        if self.raw + lane != header + self.raw - self.header:
            raise ValueError("window lane does not select the same logical leaf")
        tree_end = header + TREE_WORDS
        if self.raw < header or self.raw + problem.VLEN > tree_end + index_tail:
            raise ValueError("D10 window exceeds the permitted tree/index footprint")
        return self.raw


def port_state_cost(native, donor):
    """Price C5 at the existing native XOR for each distinct true-state demand."""
    if native["header"] not in (7, 8):
        raise ValueError("unsupported layout")
    native_carriers = {(r["round"], r["item"]): r for r in native["tails"]}
    if len(native_carriers) != len(native["tails"]):
        raise ValueError("multiple native carriers for the same word")
    requested = {}
    for row in donor["boundary"]["tails"]:
        cell = row["round"], row["item"]
        if cell in requested:
            raise ValueError("multiple donor representations require a separate analysis")
        requested[cell] = hash_encoding(row["kind"])
    if requested.keys() != native_carriers.keys():
        raise ValueError("native and donor tail coverage differs")

    result = Counter()
    for cell, encoding in requested.items():
        carrier = native_carriers[cell]
        if encoding is HashEncoding.LAZY:
            if carrier["encoding"] != encoding:
                raise ValueError("native lazy carrier unavailable")
            continue
        if carrier["encoding"] == encoding:
            continue
        restores = carrier["restore"]
        if len(restores) != 1:
            raise ValueError("expected a single existing native C5 restoration per true port")
        charge = {"retained": "retained", "replaced": "added"}.get(restores[0]["owner"])
        if charge is None:
            raise ValueError("unknown native restoration owner")
        result[f"{charge}_lanes"] += 1
        result[f"{charge}_d{cell[0]}_lanes"] += 1
    return dict(result)


def require_reaching_lane(writes, word, use_tick, source):
    word_writes = writes.get(word, {})
    ticks = sorted(word_writes)
    previous = bisect_left(ticks, use_tick) - 1
    if previous < 0 or word_writes[ticks[previous]] != source:
        raise ValueError("replacement VLOAD lane does not reach its consumer")


def describe(graph, cut, slot, word):
    tick, engine, issue = slot
    vid = graph.owner[slot]
    return {
        "tick": tick,
        "engine": engine,
        "issue": issue,
        "word": word,
        "slot": graph.slots[slot],
        "ssa": vid,
        "value": graph.model.ssa[vid].get("dest"),
        "owner": "retained" if slot in cut.retained else "replaced",
    }


@dataclass(frozen=True)
class TerminalGather:
    item: int
    load: tuple
    lane: int
    address_source: tuple
    consumer: tuple

    def scalar_slot(self, slot):
        opcode, dst, addr = slot
        if opcode != "vload" or not 0 <= self.lane < problem.VLEN:
            raise ValueError("expected a selected VLOAD lane")
        return ["load", dst + self.lane, addr]


def terminal_gathers(graph, cut):
    """Require exactly one living lane per D10 VLOAD and a D9 pointer used only by it."""
    taps = []
    users = defaultdict(list)
    for (source, consumer), words in graph.scratch.items():
        for word in words:
            users[source].append((consumer, word))
    for source, load in sorted(cut.exports):
        if tag(graph, load)[0] != 10 or graph.slots[load][0] != "vload":
            continue
        if tag(graph, source)[0] != 9 or graph.slots[source][0] != "multiply_add":
            raise ValueError("expected a D9 address FMA")
        (address,) = graph.scratch[source, load]
        address_users = {consumer for consumer, word in users[source] if word == address}
        if address_users != {load}:
            raise ValueError("D10 address is shared by another consumer")
        ((consumer, selected),) = users[load]
        if tag(graph, consumer)[0] != 10 or graph.slots[consumer][0] != "^":
            raise ValueError("unexpected D10 node payload consumer")
        group = graph.region(load)["group"]
        item = group * problem.VLEN + address - graph.slots[source][1]
        taps.append(TerminalGather(item, load, selected - graph.slots[load][1], source, consumer))
    if Counter(tap.item for tap in taps) != Counter(range(ITEMS)):
        raise ValueError("terminal gather lacks complete per-item coverage")
    return sorted(taps, key=lambda tap: tap.item)


def replay(graph, cut, kernel, header, seed, donor=None):
    """Replay the original and an edited D10 endpoint for this input."""
    model = {7: frozen_problem, 8: problem}[header]
    rng = random.getstate()
    try:
        random.seed(seed)
        tree = model.Tree.generate(10)
        inputs = model.Input.generate(tree, ITEMS, 16)
    finally:
        random.setstate(rng)
    memory = model.build_mem_image(tree, inputs)
    reference = {}
    final = list(model.reference_kernel2(memory.copy(), reference))[-1]
    expected, _ = signatures(tree, inputs)
    instrs = kernel["instrs"]
    terminal = terminal_gathers(graph, cut)
    addresses = {}
    if donor is not None:
        if donor["seed"] != seed:
            raise ValueError("use a matching donor run for direct replay")
        for row in donor["boundary"]["d10"]:
            (raw,) = [u["operands"][0] for u in row["address_users"] if u["slot"][0] == "load"]
            if row["item"] in addresses:
                raise ValueError("duplicate donor leaf address")
            addresses[row["item"]] = LeafAddress(7, row["item"], raw)
        if addresses.keys() != set(range(ITEMS)):
            raise ValueError("incomplete donor leaf-address coverage")

    by_tick, reads = defaultdict(list), defaultdict(list)
    writes = defaultdict(dict)
    for tap in terminal:
        by_tick[tap.load[0]].append(tap)
    for (producer, consumer), words in graph.scratch.items():
        for word in words:
            reads[consumer].append((word, producer))
    observed_tail, observed_restore = {}, defaultdict(dict)
    candidate = defaultdict(list)
    for slot, instr in graph.slots.items():
        rnd, kind = tag(graph, slot)
        if (
            rnd is not None
            and 4 <= rnd <= 10
            and (kind == "hash" or rnd >= 8)
            and slot[1] in {"alu", "valu"}
            and instr[0] == "^"
        ):
            candidate[slot[0]].append(slot)
        for base, width in slot_effects(slot[1], instr)[0]:
            for word in range(base, base + width):
                writes[word][slot[0]] = slot

    def checked_run(program, selected, external):
        machine = model.Machine(memory, program, model.DebugInfo({}), n_cores=1)
        machine.enable_pause = machine.enable_debug = False
        step = machine.step
        tick = 0

        def observe(bundle, core):
            nonlocal tick
            if not external:
                for slot in candidate[tick]:
                    rnd, kind = tag(graph, slot)
                    group = graph.region(slot)["group"]
                    instr = graph.slots[slot]
                    ((dst, width),) = slot_effects(slot[1], instr)[0]
                    for lane in range(width):
                        word = dst + lane
                        a, b = (core.scratch[x + lane] for x in instr[2:])
                        if kind == "hash" and 4 <= rnd <= 9:
                            possible = [
                                (r, item, label)
                                for label, r, item in expected.get(key("^", a, b), ())
                                if label in TAIL and r == rnd and item // problem.VLEN == group
                            ]
                            if possible:
                                cell_rnd, item, label = possible.pop()
                                if possible or (cell_rnd, item) in observed_tail:
                                    raise ValueError("ambiguous native hash tail")
                                observed_tail[cell_rnd, item] = (slot, word, hash_encoding(label))
                        else:
                            for operand, parent in reads[slot]:
                                if operand in (instr[2] + lane, instr[3] + lane):
                                    observed_restore[parent, operand][slot, word] = (a, b)
            injected = {}
            for tap in by_tick[tick]:
                _, _, addr = graph.slots[tap.load]
                want = LeafAddress(header, tap.item, header + reference[10, tap.item, "idx"])
                supplied = addresses.get(tap.item, want)
                if supplied.raw - supplied.header != want.raw - want.header:
                    raise ValueError("donor physical node address disagrees with native reference")
                if core.scratch[addr] + tap.lane != want.raw:
                    raise ValueError("original pinned D10 readout differs from reference")
                if external:
                    if addr in injected:
                        raise ValueError("two D10 loads share the same injected scratch word")
                    injected[addr] = core.scratch[addr]
                    core.scratch[addr] = (
                        supplied.for_window(header, tap.item, 1, index_tail=6)
                        if donor_window
                        else supplied.for_port(header, tap.item)
                    )
            for tap in consumers[tick]:
                want = reference[10, tap.item, "node_val"]
                if core.scratch[selected(tap)] != want:
                    raise ValueError("D10 XOR receives the wrong tree payload")
            step(bundle, core)
            for addr, value in injected.items():
                if tick not in writes[addr]:
                    core.scratch[addr] = value
            tick += 1

        machine.step = observe
        machine.run()
        indices, values = memory[5:7]
        if (
            machine.mem[:indices] != memory[:indices]
            or machine.mem[values:] != final[values:]
            or machine.cycle != len(instrs)
        ):
            raise ValueError("native final values, frame or cycle count differs")
        return machine.cycle

    consumers = defaultdict(list)
    for tap in terminal:
        consumers[tap.consumer[0]].append(tap)

    def original_payload(tap):
        return graph.slots[tap.load][1] + tap.lane

    donor_window = donor is not None and header == 8
    checked_run(instrs, original_payload, False)
    edited_tape = [{engine: list(slots) for engine, slots in bundle.items()} for bundle in instrs]

    def edited_payload(tap):
        return graph.slots[tap.load][1] + 1 if donor_window else original_payload(tap)

    for tap in terminal:
        tick, engine, issue = tap.load
        if not donor_window:
            edited_tape[tick][engine][issue] = tap.scalar_slot(graph.slots[tap.load])
            continue
        use_tick, use_engine, use_issue = tap.consumer
        selected = edited_payload(tap)
        require_reaching_lane(writes, selected, use_tick, tap.load)
        consumer = graph.slots[tap.consumer]
        if use_engine != "alu" or consumer[2:].count(original_payload(tap)) != 1:
            raise ValueError("expected a unique scalar node-XOR operand")
        edited_tape[use_tick][use_engine][use_issue] = [
            *consumer[:2],
            *(selected if op == original_payload(tap) else op for op in consumer[2:]),
        ]
    cycles = checked_run(edited_tape, edited_payload, True)
    if observed_tail.keys() != {(rnd, item) for rnd in range(4, 10) for item in range(ITEMS)}:
        raise ValueError("incomplete native D4–D9 tail coverage")
    scratch_users = defaultdict(list)
    for (producer, consumer), words in graph.scratch.items():
        for word in words:
            scratch_users[producer, word].append(consumer)

    def constant_source(consumer, address):
        (producer,) = [parent for operand, parent in reads[consumer] if operand == address]
        operation = graph.slots[producer]
        if producer not in cut.retained:
            raise ValueError("C5 operand is exclusive to the replacement")
        here = describe(graph, cut, producer, address)
        if operation[0] == "vbroadcast":
            return [here, *constant_source(producer, operation[2])]
        if operation[0] != "const" or operation[2] != C5:
            raise ValueError("restoration is not fed by the retained C5 constant")
        return [here]

    def native_tail(cell, occurrence):
        slot, word, encoding = occurrence
        restore = []
        if encoding is HashEncoding.LAZY:
            rnd, item = cell
            next_cell = rnd + 1, item
            want = (
                reference[(*next_cell, "val")]
                if header == 7
                else reference[(*next_cell, "val_after_xor")] ^ reference[(*next_cell, "node_val")]
            )
            for (consumer, dest), operands in observed_restore[slot, word].items():
                if C5 in operands and operands[0] ^ operands[1] == want:
                    _, _, *sources = graph.slots[consumer]
                    offset = dest - graph.slots[consumer][1]
                    (constant,) = [source + offset for source in sources if source + offset != word]
                    restore.append(
                        {
                            **describe(graph, cut, consumer, dest),
                            "constant_source": constant_source(consumer, constant),
                            "users": [
                                describe(graph, cut, user, dest) for user in sorted(scratch_users[consumer, dest])
                            ],
                        }
                    )
        return {
            "round": cell[0],
            "item": cell[1],
            "encoding": encoding,
            "producer": describe(graph, cut, slot, word),
            "users": [describe(graph, cut, user, word) for user in sorted(scratch_users[slot, word])],
            "restore": restore,
        }

    tails = {cell: native_tail(cell, occurrence) for cell, occurrence in sorted(observed_tail.items())}
    early_d9 = sum(
        any(row["tick"] < tap.address_source[0] for row in tails[9, tap.item]["restore"]) for tap in terminal
    )
    return {
        "header": header,
        "seed": seed,
        "cycles_with_injected_addresses": cycles,
        "input_addresses": "frozen donor" if addresses else "native selected readout",
        "tails": list(tails.values()),
        "d9_restored_lanes_before_old_address_fma": early_d9,
        "retained_work": work(cut.retained),
        "replaced_work": work(cut.replacement),
        "load_edit": {
            "format": "vload:1" if donor_window else "load:0",
            "changed_loads": 0 if donor_window else len(terminal),
            "rewired_node_xors": len(terminal) if donor_window else 0,
            "new_load_issues": 0,
            "new_constant_issues": 0,
            "new_scratch_words": 0,
            "new_consumer_issues": 0,
            "dead_payload_writes_removed": 0 if donor_window else (problem.VLEN - 1) * len(terminal),
            "maximum_index_tail_words": 6 if donor_window else 0,
            "original_selected_lanes": Counter(tap.lane for tap in terminal),
        },
        "d10": [
            {
                "item": tap.item,
                "lane": tap.lane,
                "address": describe(graph, cut, tap.address_source, graph.slots[tap.load][2]),
                "load": describe(graph, cut, tap.load, graph.slots[tap.load][1] + tap.lane),
                "consumer": describe(graph, cut, tap.consumer, graph.slots[tap.load][1] + tap.lane),
            }
            for tap in terminal
        ],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("header", type=int, choices=(7, 8))
    parser.add_argument("--donor", type=Path, required=True)
    args = parser.parse_args()
    kernel, tape_sha = read(Path(f"{args.capture}.kernel.json"))
    source, ssa_sha = read(Path(f"{args.capture}.ssa.json"))
    graph = IssuedGraph(kernel, source)
    cut = fixed_cut(graph)
    if cut.unused:
        raise ValueError("native cut leaves unowned issued slots")
    donor = json.loads(args.donor.read_bytes())
    if donor["instruction_sha256"] not in PINS.values():
        raise ValueError("unknown donor archive")
    runs = []
    for record in donor["runs"]:
        native = replay(graph, cut, kernel, args.header, record["seed"], record)
        native["interface_c5"] = port_state_cost(native, record)
        runs.append(native)
    print(
        json.dumps(
            {
                "tape_sha256": tape_sha,
                "ssa_sha256": ssa_sha,
                "tail_fma_obstruction": tail_fma_obstruction(),
                "donor_sha256": donor["instruction_sha256"],
                "runs": runs,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
