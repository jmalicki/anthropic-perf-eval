"""Check one seeded two-group D5→D7 bank handoff against a literal fragment."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import random

from scripts.research.literal_fragment import FULL
from scripts.research.public_reference_reducer import (
    DonorTrace,
    Observation,
    Selection,
    reduce_trace,
    replay,
)
from scripts.research.trace_public_861_layer_mix import PIN
from solver.count_bounds.literal_fragment import Fragment, Statement, compile_literal, evaluate
from upstream.tests import frozen_problem as frozen

FORMAT = "public-861-owner-replay/v1"
SEED = 1
WIDTH = frozen.VLEN
LANES = 2 * WIDTH
TREE_WORDS = 255  # Logical nodes through D7, inclusive.
ENTRY_PC, EXIT_PC = 84, 153
BIAS = frozen.HASH_STAGES[-1][1]
# One handoff per group: D6 XOR, old bank load, cover store, successor load.
HANDOFFS = (
    ((92, "valu", 4), (91, "load", 1), (91, "store", 1), (116, "load", 1)),
    ((99, "valu", 4), (98, "load", 0), (99, "store", 1), (135, "load", 0)),
)
D7_XORS = (
    (119, 1),
    (118, 1),
    (120, 11),
    (119, 9),
    (125, 1),
    (120, 10),
    (126, 11),
    (124, 10),
    (137, 1),
    (137, 0),
    (138, 2),
    (139, 3),
    (139, 6),
    (140, 5),
    (140, 6),
    (153, 0),
)


def fixture():
    """Use the reducer's pinned seed stream and the reference D5 warm state."""
    rng = random.Random(SEED)
    tree = frozen.Tree(10, [rng.getrandbits(30) for _ in range(2047)])
    data = frozen.Input([0] * 256, [rng.getrandbits(30) for _ in range(256)], 16)
    memory = frozen.build_mem_image(tree, data)
    ref = {}
    final = list(frozen.reference_kernel2(memory.copy(), ref))[-1]
    logical = {
        "tree": tree.values[:TREE_WORDS],
        "d5_parent": [ref[5, lane, "idx"] for lane in range(LANES)],
        "d5_state": [ref[5, lane, "hashed_val"] for lane in range(LANES)],
    }
    return logical, memory, ref, final


def expected_mixes(logical):
    tree = logical["tree"]
    result = [[], []]
    for parent, state in zip(logical["d5_parent"], logical["d5_state"], strict=True):
        d6 = 2 * parent + 1 + (state & 1)
        mix6 = state ^ tree[d6]
        state = frozen.myhash(mix6)
        d7 = 2 * d6 + 1 + (state & 1)
        result[0].append(mix6)
        result[1].append(state ^ tree[d7])
    return result


def literal(logical):
    """Materialize both logical checkpoint vectors in canonical memory."""
    entry = {
        f"{field}/{lane}": value for field in ("d5_parent", "d5_state") for lane, value in enumerate(logical[field])
    }
    initial = logical["tree"] + [0] * (2 * LANES)
    statements = []

    def emit(name, opcode, *inputs, immediate=0):
        statements.append(Statement(opcode, (name,) if name else (), inputs, immediate))
        return name

    one = emit("one", "constant", immediate=1)
    operators = {"+": "add", "^": "xor", "<<": "shl", ">>": "shr"}

    for lane in range(LANES):
        parent, state = f"d5_parent/{lane}", f"d5_state/{lane}"
        for round_offset in range(2):
            name = f"{lane}/{round_offset}"
            bit = emit(name + "/branch", "and", state, one)
            twice = emit(name + "/double", "add", parent, parent)
            base = emit(name + "/left", "add", twice, one)
            parent = emit(name + "/child", "add", base, bit)
            node = emit(name + "/node", "load", parent)
            mix = emit(name + "/mix", "xor", state, node)
            output = emit(name + "/output", "constant", immediate=TREE_WORDS + round_offset * LANES + lane)
            emit(None, "store", output, mix)
            if round_offset == 1:
                continue
            state = mix
            for stage, (op1, c1, op2, op3, c3) in enumerate(frozen.HASH_STAGES):
                stage_name = f"{name}/hash/{stage}"
                a = emit(stage_name + "/c1", "constant", immediate=c1)
                b = emit(stage_name + "/c3", "constant", immediate=c3)
                lo = emit(stage_name + "/lo", operators[op1], state, a)
                hi = emit(stage_name + "/hi", operators[op3], state, b)
                state = emit(stage_name, operators[op2], lo, hi)

    fragment = Fragment(tuple(entry), (), tuple(statements))
    ports = {name: addr for addr, name in enumerate(entry)}
    code = compile_literal(fragment, ports, frozen.SCRATCH_SIZE, FULL)
    machine = frozen.Machine(initial, code, frozen.DebugInfo({}))
    for name, addr in ports.items():
        machine.cores[0].scratch[addr] = entry[name]
    machine.run()
    _, interpreted = evaluate(fragment, entry, initial)
    d6, d7 = expected_mixes(logical)
    expected = logical["tree"] + d6 + d7
    if machine.mem != expected or interpreted != expected:
        raise ValueError("literal memory differs from the logical frame")
    return machine.mem[TREE_WORDS:], machine.cycle


def parents(op, output):
    """Follow one written lane through the tested donor's data/address operands."""
    name, *args = op.instruction
    lane = op.writes.index(output)
    if name == "vload":
        pointer = ("scratch", args[1])
        return pointer, ("memory", op.read_values[pointer] + lane)
    if name == "vstore":
        return ("scratch", args[0]), ("scratch", args[1] + lane)
    if name in ("select", "vselect"):
        cond = ("scratch", args[1] + lane)
        selected = args[2] if op.read_values[cond] else args[3]
        return cond, ("scratch", selected + lane)
    if op.site.engine == "valu" and name != "vbroadcast":
        return tuple(("scratch", addr + lane) for addr in args[1:])
    return op.reads


def ancestry(by_site, op, output):
    seen = set()
    queue = [(op.site, output)]
    while queue:
        site, word = queue.pop()
        if (site, word) in seen or site not in by_site:
            continue
        seen.add((site, word))
        writer = by_site[site]
        queue.extend((writer.reads[parent], parent) for parent in parents(writer, word))
    return {site for site, _ in seen}


def prepare(tape):
    code = tape["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    if digest != PIN or (tape["forest_height"], tape["batch_size"], tape["rounds"]) != (10, 256, 16):
        raise ValueError("expected the pinned public 861 archive")
    logical, memory, ref, final = fixture()
    trace = DonorTrace(memory, code, ENTRY_PC, EXIT_PC)
    trace.run()
    values = memory[6]
    if trace.cycle != 861 or trace.mem[values : values + 256] != final[values : values + 256]:
        raise ValueError("full donor replay differs from the frozen grader")

    by_site = {op.site: op for step in trace.steps for op in step.operations}
    ops = {(site.pc, site.engine, site.slot): op for site, op in by_site.items()}
    roots, mixes, handoffs, observations = [], [], [], []
    for group, (d6_site, old_site, cover_site, successor_site) in enumerate(HANDOFFS):
        d6, old, cover, successor = (ops[site] for site in (d6_site, old_site, cover_site, successor_site))
        roots.extend(op.site for op in (d6, old, cover, successor))
        address = cover.writes[0][1]
        # In this case both cover windows are coextensive with the respective old
        # and successor reads. Only one cover word survives intervening writers.
        old_words = [word for word in old.reads if word[0] == "memory"]
        new_words = [word for word in successor.reads if word[0] == "memory"]
        survivors = [word[1] for word in new_words if successor.reads[word] == cover.site]
        expected_address = memory[5] + 11 + group * 2 * WIDTH
        if (
            address != expected_address
            or tuple(old_words) != cover.writes
            or tuple(new_words) != cover.writes
            or survivors != [address]
        ):
            raise ValueError(f"group {group} cover does not supply the expected word")
        observations.append(Observation(f"physical-bank-{group}-exit", "memory", address, WIDTH))
        handoffs.append(
            {
                "group": group,
                "old": list(old_site),
                "cover": list(cover_site),
                "successor": list(successor_site),
                "address": address,
                "survivors": survivors,
                "cover_payload": [cover.read_values["scratch", cover.instruction[2] + lane] for lane in range(WIDTH)],
                "old_payload": [old.read_values[word] for word in old_words],
                "successor_payload": [successor.read_values[word] for word in new_words],
                "old_scratch": old.instruction[1],
                "successor_scratch": successor.instruction[1],
            }
        )
        for offset in range(WIDTH):
            lane = group * WIDTH + offset
            pc, slot = D7_XORS[lane]
            d7 = ops[pc, "alu", slot]
            roots.append(d7.site)
            for depth, op, vector_lane in ((6, d6, offset), (7, d7, 0)):
                name, dst, left, right = op.instruction
                entering = {
                    word: op.read_values[word]
                    for word in (("scratch", left + vector_lane), ("scratch", right + vector_lane))
                }
                node = ref[depth, lane, "node_val"] ^ BIAS
                state = ref[depth, lane, "val"] ^ BIAS
                if name != "^" or sorted(entering.values()) != sorted((node, state)) or node == state:
                    raise ValueError(f"donor operand mismatch at D{depth} item {lane}")
                node_word = next(word for word in entering if entering[word] == node)
                node_ancestors = ancestry(by_site, by_site[op.reads[node_word]], node_word)
                expected_source = old if depth == 6 else successor
                if expected_source.site not in node_ancestors:
                    raise ValueError(f"D{depth} item {lane} does not consume its group reload")
                if depth == 7 and (cover.site in node_ancestors) != (offset == 0):
                    raise ValueError(f"unexpected cover ancestry for D7 item {lane}")
                if depth == 7:
                    state_word = next(word for word in entering if entering[word] == state)
                    state_ancestors = ancestry(by_site, by_site[op.reads[state_word]], state_word)
                    if d6.site not in state_ancestors:
                        raise ValueError(f"D7 item {lane} state does not consume D6")
                mixes.append({"depth": depth, "lane": lane, "pc": op.site.pc, "scratch": dst + vector_lane})

    selection = Selection(0, (5, 7), ENTRY_PC, EXIT_PC, tuple(observations))
    reduced, _ = reduce_trace(trace, selection, roots=roots)
    return {
        "format": FORMAT,
        "seed": SEED,
        "instruction_sha256": digest,
        "logical": logical,
        "mixes": mixes,
        "handoffs": handoffs,
        "reduced": reduced,
    }


def check_cover_versions(reduced, handoffs):
    """Rebuild pre-bundle bank versions from the replay-guarded footprints."""
    ops = {op["id"]: op for op in reduced["dag"]["ops"]}
    by_reload = {tuple(row["successor"]): row for row in handoffs}
    latest = {}
    for step in reduced["kernel"]["schedule"]:
        pending = {}
        for op_id in step["ops"]:
            op = ops[op_id]
            origin = op["origin"]
            site = origin["pc"], origin["engine"], origin["slot"]
            if site in by_reload:
                row = by_reload.pop(site)
                from_cover = [
                    word["address"]
                    for word in op["reads"]
                    if word["space"] == "memory" and latest.get(word["address"]) == tuple(row["cover"])
                ]
                if from_cover != row["survivors"]:
                    raise ValueError(f"PC {site[0]} reload cover versions differ")
            pending.update({word["address"]: site for word in op["writes"] if word["space"] == "memory"})
        latest.update(pending)
    if by_reload:
        raise ValueError("one or more successor loads are missing from the reduced case")


def run_artifact(artifact):
    if (artifact["format"], artifact["seed"], artifact["instruction_sha256"]) != (FORMAT, SEED, PIN):
        raise ValueError("unexpected owner-replay artifact identity")
    logical, reduced = artifact["logical"], artifact["reduced"]
    outputs, literal_cycles = literal(logical)
    checks = defaultdict(list)
    remaining = set(range(2 * LANES))
    for item in artifact["mixes"]:
        offset = (item["depth"] - 6) * LANES + item["lane"]
        remaining.remove(offset)
        checks[item["pc"]].append(("scratch", item["scratch"], [outputs[offset]]))
    if remaining:
        raise ValueError("missing donor mix checkpoints")
    for handoff in artifact["handoffs"]:
        checks[handoff["old"][0]].append(("scratch", handoff["old_scratch"], handoff["old_payload"]))
        checks[handoff["cover"][0]].append(("memory", handoff["address"], handoff["cover_payload"]))
        checks[handoff["successor"][0]].append(("scratch", handoff["successor_scratch"], handoff["successor_payload"]))

    def check_commit(pc, state):
        for space, address, expected in checks.pop(pc, ()):
            if state[space][address : address + len(expected)] != expected:
                raise ValueError(f"PC {pc} {space}[{address}] checkpoint mismatch")

    physical = replay(reduced, check_commit=check_commit)
    check_cover_versions(reduced, artifact["handoffs"])
    if checks:
        raise ValueError("one or more checkpoints did not execute")
    live_in = reduced["dag"]["boundary"]["live_in"]
    return {
        "matched_logical_mix_words": len(outputs),
        "literal_cycles": literal_cycles,
        "donor_pc_range": [ENTRY_PC, EXIT_PC],
        "donor_retained_slots": len(reduced["dag"]["ops"]),
        "donor_warm_live_ins": {
            space: sum(word["space"] == space for word in live_in) for space in ("scratch", "memory")
        },
        "donor_physical_bank_exit_words": sum(map(len, physical.values())),
        "handoffs": [
            {key: row[key] for key in ("group", "old", "cover", "successor", "survivors")}
            for row in artifact["handoffs"]
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prepare", help="reduce the pinned donor and save a local artifact")
    build.add_argument("tape", type=Path)
    build.add_argument("output", type=Path)
    run = commands.add_parser("replay", help="verify the local artifact without the source tape")
    run.add_argument("artifact", type=Path)
    commands.add_parser("literal", help="run the literal baseline without the donor tape or artifact")
    args = parser.parse_args()
    if args.command == "literal":
        logical, *_ = fixture()
        words, cycles = literal(logical)
        print(json.dumps({"literal_cycles": cycles, "matched_logical_mix_words": len(words)}))
        return
    if args.command == "prepare":
        artifact = prepare(json.loads(args.tape.read_text()))
        result = run_artifact(artifact)
        args.output.write_text(json.dumps(artifact, separators=(",", ":")) + "\n")
    else:
        result = run_artifact(json.loads(args.artifact.read_text()))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
