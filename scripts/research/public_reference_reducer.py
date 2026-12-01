"""Extract and replay a word-version slice of an external public kernel tape."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.research.trace_public_861_layer_mix import PIN
from upstream.tests import frozen_problem as frozen


TRANSFERS = frozenset({"jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt"})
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


CHILD = Selection(0, (5, 6), 84, 92, (
    Observation("hash-input", "scratch", 85, 8),
    Observation("following-owner", "store", 91, 1),
), reference_mix="hash-input")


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
                    operations.append(Operation(site, instruction, {r: self.versions.get(r) for r in reads}, writes))
                pending.update(dict.fromkeys(writes, site))
        super().step(bundle, core)
        self.versions.update(pending)
        if self.entry is not None:
            self.steps.append(Step(pc, core.pc, operations))
            if pc == self.end_pc:
                self.exit = {"scratch": core.scratch.copy(), "memory": self.mem.copy()}
        self.step_index += 1


def observed_words(trace, observation):
    if observation.space == "store":
        # For a store selector, address/width are the donor PC and zero-based store slot.
        matches = [
            op.writes for step in trace.steps if step.pc == observation.address
            for op in step.operations
            if op.site.engine == "store" and op.site.slot == observation.width
        ]
        if len(matches) != 1:
            raise ValueError(f"{observation.name}: expected one store, found {len(matches)}")
        return matches[0]
    return expand(observation.space, [(observation.address, observation.width)])


def binding(word, writer):
    space, address = word
    return {"space": space, "address": address, "writer": asdict(writer) if writer else None}


def value(state, word):
    space, address = word
    if not 0 <= address < len(state[space]):
        raise ValueError(f"Out-of-bounds {space} word {address}")
    return state[space][address]


def reduce_trace(trace, selection):
    if trace.exit is None:
        raise ValueError("Donor did not execute both requested boundaries in order.")
    outputs = {o.name: observed_words(trace, o) for o in selection.observations}
    operations = {op.site: op for step in trace.steps for op in step.operations}
    needed = [trace.versions.get(word) for words in outputs.values() for word in words]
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
    control = None
    for step in trace.steps:
        bundle = {}
        scheduled = []
        next_control = control
        for op in step.operations:
            site = op.site
            if site not in retained:
                continue
            if op.instruction[0] in TRANSFERS:
                next_control = site
            if control is not None:
                edges.append({"from": control.id, "to": site.id, "kind": "control", "latency": 1})
            for word, producer in op.reads.items():
                if producer in retained:
                    edges.append({"from": producer.id, "to": site.id, "kind": "RAW",
                                  "latency": 1, "space": word[0], "address": word[1]})
                else:
                    live_in[word] = producer
            ops.append({
                "id": site.id, "origin": asdict(site), "instruction": op.instruction,
                "resource": site.engine, "duration": 1,
                "reads": [binding(w, p) for w, p in op.reads.items()],
                "writes": [binding(w, site) for w in op.writes],
            })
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
    return {
        "kernel": {"instrs": code, "schedule": schedule},
        "dag": {"ops": ops, "edges": edges, "resources": dict(frozen.SLOT_LIMITS), "boundary": boundary},
    }


def replay(case):
    """Run the projected kernel with the exported boundary and trace guards."""
    kernel, dag = case["kernel"], case["dag"]
    boundary = dag["boundary"]
    machine = frozen.Machine([0] * boundary["memory_words"], kernel["instrs"], frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    core = machine.cores[0]
    state = {"scratch": core.scratch, "memory": machine.mem}
    for word in boundary["live_in"]:
        value(state, (word["space"], word["address"]))  # Check the index before assigning.
        state[word["space"]][word["address"]] = word["value"]
    ops = {op["id"]: op for op in dag["ops"]}
    for bundle, step in zip(kernel["instrs"], kernel["schedule"], strict=True):
        slots = ((e, i) for e, instructions in bundle.items() for i in instructions)
        for (engine, instruction), op_id in zip(slots, step["ops"], strict=True):
            op = ops[op_id]
            reads, writes = accesses(engine, instruction, core.scratch)
            for actual, expected in ((reads, op["reads"]), (writes, op["writes"])):
                actual_memory = tuple(w for w in actual if w[0] == "memory")
                expected_memory = tuple((w["space"], w["address"]) for w in expected if w["space"] == "memory")
                if actual_memory != expected_memory:
                    raise ValueError(f"Memory footprint guard failed at {op_id}")
        core.pc = step["pc"] + 1
        machine.step(bundle, core)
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
    if trace.cycle != 861 or trace.mem[values:values + batch] != expected[values:values + batch]:
        raise ValueError(f"Seed {seed}: full donor differs from the frozen reference")
    case = reduce_trace(trace, selection)
    observed = replay(case)
    if selection.reference_mix is not None:
        lo = selection.group * frozen.VLEN
        depth = selection.depths[1]
        want = [ref[depth, i, "val"] ^ ref[depth, i, "node_val"] for i in range(lo, lo + frozen.VLEN)]
        if observed[selection.reference_mix] != want:
            raise ValueError(f"Seed {seed}: selected XOR does not match group {selection.group}, depth {depth}")
    return {"seed": seed, **case}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    reduce = commands.add_parser("reduce", help="validate the donor and emit replay cases")
    reduce.add_argument("tape", type=Path)
    reduce.add_argument("--seeds", type=int, nargs="+", default=list(range(8)))
    reduce.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("replay", help="run the reduced cases without the donor tape")
    run.add_argument("artifact", type=Path)
    args = parser.parse_args()
    if args.command == "replay":
        cases = json.loads(args.artifact.read_text())["cases"]
        print(json.dumps([{"seed": case["seed"], "outputs": replay(case)} for case in cases]))
        return

    tape = json.loads(args.tape.read_text())
    digest = hashlib.sha256(json.dumps(tape["instrs"], separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        parser.error(f"Expected the pinned public 861 instruction digest {PIN}; got {digest}")
    cases = [reduce_seed(tape, CHILD, seed) for seed in sorted(set(args.seeds))]
    artifact = {
        "format": "public-reference-reducer/v1",
        "instruction_sha256": digest,
        "evidence": "seed-replayed",
        "selection": asdict(CHILD),
        "cases": cases,
    }
    args.output.write_text(json.dumps(artifact, indent=2) + "\n")
    print(f"{len(cases)} donor and reduced runs matched; wrote {args.output}")


if __name__ == "__main__":
    main()
