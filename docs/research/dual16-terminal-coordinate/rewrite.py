"""Lower guarded terminal coordinates from the pooled dual16 physical source."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import takewhile
from pathlib import Path
import gzip
import json
import os

import problem
from compare import lift, ordinal_place
from scripts import lane_role_attribution as attribution
from scripts.inspect_schedule import slot_effects
import scripts.research
import verification

if guard_checkout := os.environ.get("GUARD_CHECKOUT"):
    support = Path(guard_checkout)
    scripts.research.__path__.append(str(support / "scripts" / "research"))
    verification.__path__.append(str(support / "verification"))

from scripts.research import guarded_terminal_coordinate as guarded
from scripts.research.scratch_repack import _versions
from source_frame import prove
from verification.scratch_lane_demand import load_demand

EXPECTED = "e3051ea5a935a437424aaebf38814e38a689d361c9530e1486bb598c28f4ccc6"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def rewrite(program, header):
    """Match exact R9/R10 scratch versions and retarget their live payload reads."""
    machine, layout, values = attribution.run(program, 123)
    roles, _ = attribution.classify(machine, layout, values)
    graph = machine.g
    users = defaultdict(list)
    for consumer, inputs in enumerate(graph.preds):
        for source, edge in inputs:
            users[source].append((consumer, edge))
    roots = [node for node, role in roles.items() if role[:2] == ("index/address", 10)]
    check(len(roots) == 256, "missing terminal address lanes")
    demand = load_demand(program)
    program = deepcopy(program)
    sites, intervals = _versions(program, problem.SCRATCH_SIZE)
    writer = {
        token: (t, e, i)
        for t, group in enumerate(sites)
        for (e, i), record in group.items()
        if e != "store"
        for token in record.operands[0][1]
    }

    def key(node):
        return graph.info[node][:3]

    def site(coord):
        tick, engine, index = coord
        return sites[tick][engine, index]

    def slot(coord):
        tick, engine, index = coord
        return program[tick][engine][index]

    def written(node):
        return site(key(node)).operands[0][1][graph.info[node][3]]

    def bind(coord, field, tokens):
        pos = site(coord).fields.index(field)
        first = site(coord).operands[pos][0]
        check(len(tokens) == len(site(coord).operands[pos][1]), "changed operand width")
        site(coord).operands[pos] = first, tuple(tokens)

    def bind_scalar(consumer, previous, replacement):
        coord = key(consumer)
        fields = [
            field
            for field, (_, tokens) in zip(site(coord).fields[1:], site(coord).operands[1:], strict=True)
            if tokens == (written(previous),)
        ]
        check(len(fields) == 1, "ambiguous scalar payload reader")
        bind(coord, fields[0], [written(replacement)])

    def load_lane(address, lane):
        loads = [node for node, edge in users[address] if edge == attribution.ADDR]
        (value,) = [n for n in loads if graph.info[n][3] == lane]
        return value

    def live_source(address):
        source = load_lane(address, 7)
        tick, _, _ = key(source)
        op = slot(key(source))
        check(op[0] == "vload" and demand[tick, op[1]] == 128, "gather has another demanded lane")
        return source

    parent_lane = 6
    leaf_lane = 1 - header + 2 * parent_lane
    carries = {graph.preds[node][0][0] for node in roots}
    check(len(carries) == 256, "terminal address lanes do not have unique R9 carries")
    consumers = defaultdict(set)
    literals = set()
    for carry in sorted(carries):
        coord = key(carry)
        check(slot(coord)[0] == "+", "R9 carry is not a palette addition")
        pointer, palette = (node for node, _ in graph.preds[carry])
        check(roles.get(pointer, ())[:2] == ("index/address", 7), "R9 carry lacks native R7 pointer")
        check(slot(key(palette))[0] == "vselect", "missing R9 low palette select")
        consumers[key(palette)].add(coord)
        for high, _ in graph.preds[palette][1:]:
            check(slot(key(high))[0] == "vselect", "missing R9 high palette select")
            consumers[key(high)].add(key(palette))
            for broadcast, _ in graph.preds[high][1:]:
                check(slot(key(broadcast))[0] == "vbroadcast", "R9 palette leaf is not a broadcast")
                (literal_token,) = site(key(broadcast)).operands[1][1]
                literal = writer[literal_token]
                check(slot(literal)[0] == "const", "R9 palette leaf lacks an exclusive scalar literal")
                consumers[literal].add(key(broadcast))
                consumers[key(broadcast)].add(key(high))
                literals.add(literal)
        for node, edge in users[carry]:
            check(edge == attribution.ADDR or node in roots, "R9 carry escapes its two gathers")
        old = live_source(carry)
        ((consumer, _),) = users[old]
        check(roles.get(consumer, ())[:2] == ("node xor", 9), "R9 payload consumer changed")
        bind_scalar(consumer, old, load_lane(carry, parent_lane))

    written_by = {token: coord for coord in consumers for token in site(coord).operands[0][1]}
    for tick, group in enumerate(sites):
        for (engine, index), record in group.items():
            for _, tokens in record.operands[0 if engine == "store" else 1 :]:
                for token in tokens:
                    if token in written_by:
                        check(
                            (tick, engine, index) in consumers[written_by[token]], "palette literal or select escapes"
                        )
    check(len(literals) == 4, "expected four distinct palette leaves")
    leaf_literals = sorted(slot(c)[2] for c in literals)
    check(leaf_literals == [v & 0xFFFFFFFF for v in (-1539, -1538, -1537, -1536)], "unexpected R9 bias palette")
    for literal in literals:
        slot(literal)[2] = (slot(literal)[2] + 7 - parent_lane) & 0xFFFFFFFF

    restore = defaultdict(dict)
    parity_sources = defaultdict(dict)
    constants = defaultdict(list)
    dead = set()
    possible_setup = set()
    for addr in roots:
        coord = key(addr)
        check(slot(coord)[0] == "multiply_add", "missing R10 address FMA")
        carry, coefficient, bias = (parent for parent, _ in graph.preds[addr])
        check(carry in carries and slot(key(bias))[0] == "vselect", "wrong R10 address inputs")
        parity, *arms = (parent for parent, _ in graph.preds[bias])
        check(slot(key(parity))[0] == "&" and {user for user, _ in users[bias]} == {addr}, "terminal select escapes")
        constants[coord[0]].append((coord, 3, graph.info[addr][3], 2, False))
        constants[key(parity)[0]].append((key(parity), 3, graph.info[parity][3], 1, False))
        for field, value in ((3, 8 - header), (4, 9 - header)):
            constants[key(bias)[0]].append((key(bias), field, graph.info[bias][3], value, False))
        for consumer, _ in users[parity]:
            check(consumer == bias or not users[consumer], "lazy R9 parity has another live user")
        dead.add(key(bias))
        for arm in arms:
            possible_setup.add(key(arm))
            if slot(key(arm))[0] == "-":
                arm = graph.preds[arm][0][0]
                possible_setup.add(key(arm))
            check(slot(key(arm))[0] == "vbroadcast", "terminal bias arm mismatch")
            scalar = graph.preds[arm][0][0]
            check(slot(key(scalar))[0] == "-", "terminal scalar bias mismatch")
            possible_setup.update((key(scalar), key(graph.preds[scalar][0][0])))

        old = live_source(addr)
        ((mix, _),) = users[old]
        (restored,) = [parent for parent, _ in graph.preds[mix] if parent != old]
        check(slot(key(restored))[0] == "^", "R10 mix lacks true R9 restoration")
        lazy = graph.preds[parity][0][0]
        restored_sources = [parent for parent, _ in graph.preds[restored]]
        check(restored_sources.count(lazy) == 1, "R9 true state does not derive from lazy state")
        mask_field = 3 - restored_sources.index(lazy)
        constants[key(restored)[0]].append((key(restored), mask_field, graph.info[restored][3], 1, True))
        restore[key(parity)][graph.info[parity][3]] = written(restored)
        parity_sources[coord][graph.info[addr][3]] = written(parity)
        if leaf_lane == 0:
            location = key(old)
            payload = written(old)
            old_start = slot(location)[1]
            check(intervals[payload][0] == old_start + 7, "unexpected terminal payload address")
            slot(location)[0] = "load"
            slot(location)[1] = old_start + 7
            site(location).operands[0] = old_start + 7, (payload,)
        else:
            bind_scalar(mix, old, load_lane(addr, leaf_lane))
    check(len(dead) == 32, "terminal select count changed")
    for coord, tokens in restore.items():
        bind(coord, 2, [tokens[i] for i in range(len(tokens))])
    for coord, tokens in parity_sources.items():
        bind(coord, 4, [tokens[i] for i in range(8)])

    readers = defaultdict(set)
    for t, group in enumerate(sites):
        for (e, i), record in group.items():
            for _, tokens in record.operands[0 if e == "store" else 1 :]:
                for token in tokens:
                    readers[token].add((t, e, i))
    for coord in sorted(possible_setup, reverse=True):
        if all(readers[token] <= dead for token in site(coord).operands[0][1]):
            dead.add(coord)
    killed = {token for coord in dead for token in site(coord).operands[0][1]}
    # The scalar leaf load stops issuing the other seven results.
    still_written = {
        token
        for t, group in enumerate(sites)
        for (e, i), record in group.items()
        if e != "store" and (t, e, i) not in dead
        for token in record.operands[0][1]
    }
    for token, uses in readers.items():
        check(
            uses <= dead or (token <= 0 or token in still_written) and token not in killed,
            "rewritten graph reads a removed definition",
        )
    for t, e, i in dead:
        del sites[t][e, i]

    def observe(t, scratch, _memory):
        for (_, engine, index), field, lane, expected, low_bit in constants[t]:
            slot_before = machine.program[t][engine][index]
            found = scratch[slot_before[field] + lane].const
            if low_bit and found is not None:
                found &= 1
            check(found == expected, f"unproved R10 source constant at {(t, engine, index, field, lane)}")

    prove(machine.program, header, observe=observe)
    return (program, sites, intervals), {
        "retuned_constants": leaf_literals,
        "deleted": dict(Counter(e for _, e, _ in dead)),
        "checked_source_constants": sum(map(len, constants.values())),
    }


def virtualize(program, sites, intervals):
    """Derive vector lane offsets from reaching values, independent of old colors."""
    parent, offset, size = {}, {}, {}

    def locate(token):
        if token not in parent:
            parent[token], offset[token], size[token] = token, 0, 1
        if parent[token] != token:
            root, displacement = locate(parent[token])
            parent[token], offset[token] = root, offset[token] + displacement
        return parent[token], offset[token]

    for group in sites:
        for record in group.values():
            for _, tokens in record.operands:
                first = tokens[0]
                for lane, token in enumerate(tokens):
                    left, a = locate(first)
                    right, b = locate(token)
                    if left == right:
                        check(b == a + lane, "conflicting scratch lane constraints")
                    elif size[left] >= size[right]:
                        parent[right], offset[right] = left, a + lane - b
                        size[left] += size[right]
                    else:
                        parent[left], offset[left] = right, b - a - lane
                        size[right] += size[left]
    components = defaultdict(list)
    for token in parent:
        root, displacement = locate(token)
        components[root].append((displacement, token))
    base = 0
    for component in components.values():
        first = min(displacement for displacement, _ in component)
        for displacement, token in component:
            intervals[token][0] = base + displacement - first
        base += max(displacement for displacement, _ in component) - first + 1
    for t, group in enumerate(sites):
        for (e, i), record in group.items():
            for pos, (field, (address, tokens)) in enumerate(zip(record.fields, record.operands, strict=True)):
                virtual = intervals[tokens[0]][0]
                program[t][e][i][field] += virtual - address
                record.operands[pos] = virtual, tokens
    return program, sites, intervals


def compose(bodies):
    """Coissue dispatch in the common prefix, using only verified live constants."""
    seven, eight = bodies[7], bodies[8]
    common = sum(1 for _ in takewhile(lambda p: p[0] == p[1], zip(seven, eight, strict=True)))
    occupied = {
        word
        for code in bodies.values()
        for bundle in code
        for engine, slots in bundle.items()
        for slot in slots
        for kind in slot_effects(engine, slot)
        for base, width in kind
        for word in range(base, base + width)
    }
    unused = set(range(problem.SCRATCH_SIZE)) - occupied
    check(unused and 0 < common < len(seven), "no free guard register or common prefix")
    predicate = max(unused)
    branches = [t for t in range(common) if not seven[t].get("flow")]
    check(branches, "common prefix has no branch port")
    branch = max(branches)
    available = {}
    for h, code in bodies.items():
        snapshots = {}

        def observe(t, scratch, _memory):
            if t < branch and len(code[t].get("alu", ())) < problem.SLOT_LIMITS["alu"]:
                snapshots[t] = (
                    {i for i, v in enumerate(scratch) if v.const == h},
                    {i for i, v in enumerate(scratch) if v.const == 1},
                )

        prove(code, h, observe=observe)
        available[h] = snapshots
    operands = None
    for t in sorted(available[7].keys() & available[8].keys()):
        header7, one7 = available[7][t]
        header8, one8 = available[8][t]
        if header7 & header8 and one7 & one8:
            operands = t, min(header7 & header8), min(one7 & one8)
            break
    check(operands is not None, "guard constants are unavailable in the common prefix")
    t, tree, one = operands
    prefix = deepcopy(seven[: branch + 1])
    prefix[t].setdefault("alu", []).append(["&", predicate, tree, one])
    eight_tail = deepcopy(eight[branch + 1 :])
    seven_tail = seven[branch + 1 :]
    first_seven = len(prefix) + len(eight_tail)
    prefix[branch]["flow"] = [["cond_jump", predicate, first_seven]]
    check(not eight_tail[-1].get("flow"), "last ABI8 bundle has no rejoin port")
    eight_tail[-1]["flow"] = [["jump", first_seven + len(seven_tail)]]
    return (
        prefix + eight_tail + seven_tail,
        {7: prefix + seven_tail, 8: prefix + eight_tail},
        {
            "shared_prefix": len(prefix),
            "and_bundle": t,
            "predicate_register": predicate,
        },
    )


def pooled(code, out, header=None):
    tape = {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": code}
    graph, audit, receipt_hash = lift(tape)
    result = ordinal_place(tape, graph, out, replay_header=header)
    body = json.loads((out / "kernel.json").read_bytes())["instrs"]
    return body, result | {
        "memory_rows": len(graph.memory),
        "memory_audit": audit,
        "memory_receipt_sha256": receipt_hash,
        "body_sha256": guarded.digest(body),
        "issues": guarded.issues(body),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    source = guarded.read_gzip(args.tape)
    check(guarded.digest(source) == EXPECTED, "unexpected pooled dual16 input")
    metadata = {"forest_height": 10, "batch_size": 256, "rounds": 16}
    graph, _, _ = lift(metadata | {"instrs": source})
    slots = Counter()
    coordinates = []
    for op in graph.ops:
        at = op.cycle, op.engine
        coordinates.append((*at, slots[at]))
        slots[at] += 1
    memory = [(coordinates[a], coordinates[b], lag) for (a, b), lag in graph.memory.items()]
    args.out.mkdir()
    arms = {}
    notes = {}
    for h in (7, 8):
        rewritten, edits = rewrite(source, h)
        print(h, edits, flush=True)
        virtual = virtualize(*rewritten)
        scratch_program, records, _ = virtual
        names = {
            (t, e, i): (t, e, tuple(scratch_program[t][e][i]))
            for t, group in enumerate(records)
            for e, i in group
            if e in ("load", "store")
        }
        check(len(set(names.values())) == len(names), "ambiguous memory slot identity after virtual placement")
        virtual_memory = [(*names[left], *names[right], lag) for left, right, lag in memory]
        body, allocation = guarded.place(*virtual, virtual_memory)
        frame = prove(body, h)
        guarded.replay(body, h, guarded.issues(body))
        arms[h], placement = pooled(body, args.out / f"abi-{h}", h)
        notes[h] = {"edits": edits, "initial_frame": frame, "initial_allocation": allocation, "pooled": placement}
        print(h, placement, flush=True)
    control, baseline = pooled(source, args.out / "control")
    guarded_program, paths, dispatch = compose(arms)
    for h in (7, 8):
        counts = guarded.issues(paths[h])
        notes[h]["guarded"] = {
            "issues": counts,
            "replay": guarded.replay(guarded_program, h, counts),
        }
        baseline.setdefault("replay", {})[h] = guarded.replay(control, h, baseline["issues"])
    receipt = {
        "source_sha256": EXPECTED,
        "matched_control": baseline,
        "arms": notes,
        "dispatch": dispatch,
        "guarded_sha256": guarded.digest(guarded_program),
        "guarded_static_bundles": len(guarded_program),
    }
    (args.out / "guarded.json.gz").write_bytes(
        gzip.compress(json.dumps(guarded_program, separators=(",", ":")).encode(), mtime=0)
    )
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("The physical audit requires assertions")
    main()
