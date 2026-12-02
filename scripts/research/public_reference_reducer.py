"""Extract and replay a word-version slice of an external public kernel tape."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.research.public_861_child_slice import DEFAULT, EVEN, OVERRIDE
from scripts.research.trace_public_861_layer_mix import PIN
from upstream.tests import frozen_problem as frozen


TRANSFERS = frozenset({"jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt"})
FORMAT = "public-reference-reducer/v1"
Word = tuple[str, int]
Bundle = dict[str, list[list]]


@dataclass(frozen=True)
class Site:
    step: int
    pc: int
    engine: str
    slot: int

    @property
    def id(self):
        return f"{self.step}:{self.engine}:{self.slot}"


@dataclass
class Operation:
    site: Site
    instruction: list
    reads: dict[Word, Site | None]
    writes: tuple[Word, ...]
    read_values: dict[Word, int]


@dataclass
class Step:
    pc: int
    next_pc: int
    operations: list[Operation]


@dataclass(frozen=True)
class Observation:
    name: str
    space: str
    address: int
    width: int


@dataclass(frozen=True)
class Selection:
    group: int
    depths: tuple[int, int]
    start_pc: int
    end_pc: int
    observations: tuple[Observation, ...]
    reference_mix: str | None = None
    preserve_stores: tuple[tuple[int, int], ...] = ()


CHILD = Selection(
    0,
    (5, 6),
    84,
    92,
    (
        Observation("hash-input", "scratch", 85, 8),
        Observation("following-owner", "store", 91, 1),
    ),
    reference_mix="hash-input",
    preserve_stores=tuple(sorted((*EVEN, *DEFAULT, *OVERRIDE))),
)
NEXT_CHILD = Selection(1, (5, 6), 97, 99, (Observation("hash-input", "scratch", 162, 8),), reference_mix="hash-input")
PRESETS = {"d5-d6-group0": CHILD, "d5-d6-group1-tail": NEXT_CHILD}


def expand(space, ranges):
    return tuple((space, address + i) for address, width in ranges for i in range(width))


def accesses(engine, instruction, scratch):
    """Return reads and writes resolved against the entering bundle state."""
    writes, reads = slot_effects(engine, instruction)
    op = instruction[0]
    if op in {"jump_indirect", "cond_jump", "cond_jump_rel", "trace_write"}:
        reads = [(instruction[1], 1)]
    if op == "coreid":
        writes = [(instruction[1], 1)]
    scratch_reads = expand("scratch", reads)
    scratch_writes = expand("scratch", writes)
    if engine == "load" and op != "const":
        address_word = instruction[2] + (instruction[3] if op == "load_offset" else 0)
        size = frozen.VLEN if op == "vload" else 1
        return scratch_reads + expand("memory", [(scratch[address_word], size)]), scratch_writes
    if engine == "store":
        address = scratch[instruction[1]]
        size = frozen.VLEN if op == "vstore" else 1
        return scratch_reads, expand("memory", [(address, size)])
    return scratch_reads, scratch_writes


class DonorTrace(frozen.Machine):
    def __init__(self, memory, code, start_pc, end_pc):
        super().__init__(memory, code, frozen.DebugInfo({}))
        self.enable_pause = self.enable_debug = False
        self.start_pc, self.end_pc = start_pc, end_pc
        self.step_index = 0
        self.versions: dict[Word, Site] = {}
        self.steps: list[Step] = []
        self.entry = None
        self.exit = None

    def step(self, bundle, core):
        if self.exit is not None:
            return super().step(bundle, core)
        pc = core.pc - 1
        if pc == self.start_pc and self.entry is None:
            self.entry = {"scratch": core.scratch.copy(), "memory": self.mem.copy()}
        pending = {}
        operations = []
        for engine, slots in bundle.items():
            if engine == "debug":
                continue
            for slot, instruction in enumerate(slots):
                site = Site(self.step_index, pc, engine, slot)
                reads, writes = accesses(engine, instruction, core.scratch)
                if self.entry is not None:
                    operations.append(
                        Operation(
                            site,
                            instruction,
                            {w: self.versions.get(w) for w in reads},
                            writes,
                            {w: (core.scratch if w[0] == "scratch" else self.mem)[w[1]] for w in reads},
                        )
                    )
                pending.update(dict.fromkeys(writes, site))
        super().step(bundle, core)
        self.versions.update(pending)
        if self.entry is not None:
            self.steps.append(Step(pc, core.pc, operations))
            if pc == self.end_pc:
                self.exit = {"scratch": core.scratch.copy(), "memory": self.mem.copy()}
        self.step_index += 1


def store_at(trace, pc, slot):
    matches = [
        op
        for step in trace.steps
        if step.pc == pc
        for op in step.operations
        if op.site.engine == "store" and op.site.slot == slot
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one store at PC {pc} slot {slot}, found {len(matches)}")
    return matches[0]


def observed_words(trace, observation):
    if observation.space == "store":
        # For a store selector, address/width are the donor PC and zero-based store slot.
        return store_at(trace, observation.address, observation.width).writes
    return expand(observation.space, [(observation.address, observation.width)])


def binding(word, writer):
    space, address = word
    return {"space": space, "address": address, "writer": asdict(writer) if writer else None}


def value(state, word):
    space, address = word
    if not 0 <= address < len(state[space]):
        raise ValueError(f"Out-of-bounds {space} word {address}")
    return state[space][address]


def edge(source, target, kind, latency, word=None):
    item = {"from": source.id, "to": target.id, "kind": kind, "latency": latency}
    if word is not None:
        item.update(space=word[0], address=word[1])
    return item


def ordered_hazards(bundles):
    """Physical storage reuse between retained ops, with pre-bundle reads."""
    last_write = {}
    readers = defaultdict(list)
    edges, issue_constraints = [], []
    for bundle in bundles:
        bundle_reads, bundle_writes = defaultdict(list), defaultdict(list)
        for op in bundle:
            for word in op.reads:
                bundle_reads[word].append(op.site)
            for word in op.writes:
                bundle_writes[word].append(op.site)

        for word, writers in bundle_writes.items():
            first = writers[0]
            if word in last_write:
                edges.append(edge(last_write[word], first, "WAW", 1, word))
            for reader in readers.pop(word, ()):
                edges.append(edge(reader, first, "WAR", 0, word))
            for reader in bundle_reads.pop(word, ()):
                if reader != first:
                    issue_constraints.append(edge(reader, first, "WAR", 0, word))
            for before, after in zip(writers, writers[1:]):
                issue_constraints.append(
                    {
                        **edge(before, after, "WAW", 0, word),
                        "ordered_if_coissued": True,
                    }
                )
            last_write[word] = writers[-1]
        for word, sites in bundle_reads.items():
            readers[word].extend(sites)
    return edges, issue_constraints


def reduce_trace(trace, selection, *, roots=()):
    if trace.exit is None:
        raise ValueError("Donor did not execute both requested boundaries in order.")
    outputs = {o.name: observed_words(trace, o) for o in selection.observations}
    operations = {op.site: op for step in trace.steps for op in step.operations}
    stores = [store_at(trace, *locator) for locator in selection.preserve_stores]
    if stores:
        outputs["store-frame"] = sorted({word for op in stores for word in op.writes})
    needed = [trace.versions.get(word) for words in outputs.values() for word in words]
    needed.extend(op.site for op in stores)
    needed.extend(roots)
    needed.extend(op.site for op in operations.values() if op.instruction[0] in TRANSFERS)
    retained = set()
    while needed:
        site = needed.pop()
        if site not in operations or site in retained:
            continue
        retained.add(site)
        needed.extend(operations[site].reads.values())

    live_in = {}
    live_out = []
    ops, edges, schedule, code = [], [], [], []
    retained_bundles = []
    control = None
    for step in trace.steps:
        bundle = {}
        scheduled = []
        next_control = control
        included = [op for op in step.operations if op.site in retained]
        retained_bundles.append(included)
        for op in included:
            site = op.site
            if op.instruction[0] in TRANSFERS:
                next_control = site
            if control is not None:
                edges.append(edge(control, site, "control", 1))
            for word, producer in op.reads.items():
                if producer in retained:
                    edges.append(edge(producer, site, "RAW", 1, word))
                else:
                    live_in[word] = producer
            ops.append(
                {
                    "id": site.id,
                    "origin": asdict(site),
                    "instruction": op.instruction,
                    "resource": site.engine,
                    "duration": 1,
                    "reads": [binding(w, p) for w, p in op.reads.items()],
                    "writes": [binding(w, site) for w in op.writes],
                }
            )
            bundle.setdefault(site.engine, []).append(op.instruction)
            scheduled.append(site.id)
        control = next_control
        schedule.append({"pc": step.pc, "next_pc": step.next_pc, "ops": scheduled})
        code.append(bundle)
    for name, words in outputs.items():
        ports = []
        for word in words:
            producer = trace.versions.get(word)
            if producer not in retained:
                live_in[word] = producer
            ports.append({**binding(word, producer), "value": value(trace.exit, word)})
        live_out.append({"name": name, "words": ports})
    boundary = {
        "live_in": [{**binding(w, p), "value": value(trace.entry, w)} for w, p in sorted(live_in.items())],
        "live_out": live_out,
        "memory_words": len(trace.mem),
        "scratch_words": frozen.SCRATCH_SIZE,
    }
    hazards, issue_constraints = ordered_hazards(retained_bundles)
    case = {
        "kernel": {"instrs": code, "schedule": schedule},
        "dag": {
            "ops": ops,
            "edges": edges + hazards,
            "issue_constraints": issue_constraints,
            "resources": {k: v for k, v in frozen.SLOT_LIMITS.items() if k != "debug"},
            "boundary": boundary,
        },
    }
    expected_reads = {op.site.id: op.read_values for bundle in retained_bundles for op in bundle}
    return case, replay(case, expected_reads=expected_reads)


def replay(case, *, expected_reads=None, check_commit=None):
    """Run the projected kernel with the exported boundary and trace guards."""
    kernel, dag = case["kernel"], case["dag"]
    boundary = dag["boundary"]
    machine = frozen.Machine(
        [0] * boundary["memory_words"], kernel["instrs"], frozen.DebugInfo({}), scratch_size=boundary["scratch_words"]
    )
    machine.enable_pause = machine.enable_debug = False
    core = machine.cores[0]
    state = {"scratch": core.scratch, "memory": machine.mem}
    for word in boundary["live_in"]:
        value(state, (word["space"], word["address"]))  # Check the index before assigning.
        state[word["space"]][word["address"]] = word["value"]
    ops = {op["id"]: op for op in dag["ops"]}
    core.pc = kernel["schedule"][0]["pc"]
    for bundle, step in zip(kernel["instrs"], kernel["schedule"], strict=True):
        if core.pc != step["pc"] or core.state != frozen.CoreState.RUNNING:
            raise ValueError(f"Invalid reduced path at PC {step['pc']}")
        slots = ((e, i) for e, instructions in bundle.items() for i in instructions)
        for (engine, instruction), op_id in zip(slots, step["ops"], strict=True):
            op = ops[op_id]
            reads, writes = accesses(engine, instruction, core.scratch)
            if expected_reads is not None:
                actual_reads = {word: value(state, word) for word in reads}
                if actual_reads != expected_reads[op_id]:
                    raise ValueError(f"Reduced operand mismatch at {op_id}")
            for actual, expected in ((reads, op["reads"]), (writes, op["writes"])):
                actual_memory = tuple(w for w in actual if w[0] == "memory")
                expected_memory = tuple((w["space"], w["address"]) for w in expected if w["space"] == "memory")
                if actual_memory != expected_memory:
                    raise ValueError(f"Memory footprint guard failed at {op_id}")
        core.pc += 1
        machine.step(bundle, core)
        if check_commit is not None:
            check_commit(step["pc"], state)
        if core.pc != step["next_pc"]:
            raise ValueError(f"Control guard failed at PC {step['pc']}")
    observed = {}
    for output in boundary["live_out"]:
        observed[output["name"]] = [value(state, (w["space"], w["address"])) for w in output["words"]]
        if observed[output["name"]] != [w["value"] for w in output["words"]]:
            raise ValueError(f"Reduced live-out mismatch: {output['name']}")
    return observed


def reduce_seed(tape, selection, seed):
    rng = random.Random(seed)
    height, batch, rounds = (tape[key] for key in ("forest_height", "batch_size", "rounds"))
    tree = frozen.Tree(height, [rng.getrandbits(30) for _ in range(2 ** (height + 1) - 1)])
    data = frozen.Input([0] * batch, [rng.getrandbits(30) for _ in range(batch)], rounds)
    memory = frozen.build_mem_image(tree, data)
    ref = {}
    expected = list(frozen.reference_kernel2(memory.copy(), ref))[-1]
    trace = DonorTrace(memory, tape["instrs"], selection.start_pc, selection.end_pc)
    trace.run()
    values = memory[6]
    if trace.cycle != 861 or trace.mem[values : values + batch] != expected[values : values + batch]:
        raise ValueError(f"Seed {seed}: full donor differs from the frozen reference")
    case, observed = reduce_trace(trace, selection)
    if selection.reference_mix is not None:
        lo = selection.group * frozen.VLEN
        depth = selection.depths[1]
        want = [ref[depth, i, "val"] ^ ref[depth, i, "node_val"] for i in range(lo, lo + frozen.VLEN)]
        if observed[selection.reference_mix] != want:
            raise ValueError(f"Seed {seed}: selected XOR does not match group {selection.group}, depth {depth}")
    return {"seed": seed, "evidence": "one-frozen-donor-and-reduced-replay", **case}


def parse_observation(text):
    try:
        name, space, first, second = text.split(":")
        first, second = int(first), int(second)
        if not name or name == "store-frame" or space not in {"scratch", "memory", "store"}:
            raise ValueError
        if first < 0 or second < (0 if space == "store" else 1):
            raise ValueError
        return Observation(name, space, first, second)
    except ValueError:
        raise argparse.ArgumentTypeError("Expected NAME:SPACE:ADDRESS:WIDTH or NAME:store:PC:SLOT") from None


def parse_locator(text):
    try:
        pc, slot = map(int, text.split(":"))
        if pc < 0 or slot < 0:
            raise ValueError
        return pc, slot
    except ValueError:
        raise argparse.ArgumentTypeError("Expected PC:SLOT") from None


def get_selection(parser, args, tape):
    fields = (args.group, args.depths, args.pcs, args.observe)
    custom = any(field is not None for field in fields) or args.reference_mix or args.preserve_store
    if args.preset is not None and custom:
        parser.error("Choose a preset or provide a custom selection")
    if not custom:
        return PRESETS[args.preset or "d5-d6-group0"]
    if not all(field is not None for field in fields):
        parser.error("A custom selection requires --group, --depths, --pcs and --observe")
    if not 0 <= args.group < tape["batch_size"] // frozen.VLEN:
        parser.error("Group must index a full lane group")
    if not 0 <= args.depths[0] <= args.depths[1] < tape["rounds"]:
        parser.error("Depths must be ordered benchmark round indices")
    if not all(0 <= pc < len(tape["instrs"]) for pc in args.pcs):
        parser.error("Boundary PCs must index the donor tape")
    names = [o.name for o in args.observe]
    if len(names) != len(set(names)) or (args.reference_mix is not None and args.reference_mix not in names):
        parser.error("Observation names must be unique and --reference-mix must name an observation")
    return Selection(
        args.group,
        tuple(args.depths),
        *args.pcs,
        tuple(args.observe),
        args.reference_mix,
        tuple(sorted(set(args.preserve_store or ()))),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reduce = commands.add_parser("reduce", help="validate the donor and emit replay cases")
    reduce.add_argument("tape", type=Path)
    reduce.add_argument("--seeds", type=int, nargs="+", default=list(range(8)))
    reduce.add_argument("--output", type=Path, required=True)
    reduce.add_argument("--preset", choices=PRESETS)
    reduce.add_argument("--group", type=int)
    reduce.add_argument("--depths", type=int, nargs=2, metavar=("FROM", "TO"))
    reduce.add_argument("--pcs", type=int, nargs=2, metavar=("ENTRY", "EXIT"))
    reduce.add_argument("--observe", action="append", type=parse_observation, metavar="NAME:SPACE:ADDRESS:WIDTH")
    reduce.add_argument("--reference-mix", metavar="NAME")
    reduce.add_argument("--preserve-store", action="append", type=parse_locator, metavar="PC:SLOT")
    run = commands.add_parser("replay", help="run the reduced cases without the donor tape")
    run.add_argument("artifact", type=Path)
    args = parser.parse_args()
    if args.command == "replay":
        artifact = json.loads(args.artifact.read_text())
        if artifact["format"] != FORMAT:
            parser.error(f"Expected artifact format {FORMAT}")
        cases = artifact["cases"]
        print(json.dumps([{"seed": case["seed"], "outputs": replay(case)} for case in cases]))
        return

    tape = json.loads(args.tape.read_text())
    digest = hashlib.sha256(json.dumps(tape["instrs"], separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        parser.error(f"Expected the pinned public 861 instruction digest {PIN}; got {digest}")
    donor = {key: tape[key] for key in ("forest_height", "batch_size", "rounds")}
    if tuple(donor.values()) != (10, 256, 16):
        parser.error("Expected a height-10 forest with a 256-lane batch and 16 rounds")
    selection = get_selection(parser, args, tape)
    cases = [reduce_seed(tape, selection, seed) for seed in sorted(set(args.seeds))]
    artifact = {
        "format": FORMAT,
        "instruction_sha256": digest,
        "donor": donor,
        "evidence": "seed-replayed",
        "selection": asdict(selection),
        "cases": cases,
    }
    args.output.write_text(json.dumps(artifact, indent=2) + "\n")
    print(f"{len(cases)} donor and reduced runs matched; wrote {args.output}")


if __name__ == "__main__":
    main()
