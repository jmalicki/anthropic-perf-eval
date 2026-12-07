"""Price implementation-specific live-in constants on the native dispatch ladder."""

from dataclasses import replace

from . import dispatch_rungs as rung
from .dispatch_promotion import access


def charge_setup(program):
    """Build private address and immediate operands from the common rung live-ins.

    The case address vectors are link-time literals. Store destinations are
    pointers into the private frame and are derived from the live record pointer.
    Dead constants left by earlier rewrites incur no setup.
    """
    ones = {rung.ONE, *range(rung.ONE_VEC, rung.ONE_VEC + rung.VLEN)}
    if program.constants.get(0) != 0 or any(program.constants.get(w) != 1 for w in ones):
        raise ValueError("paid setup requires the canonical resident zero and ones")
    common = {0, rung.P_WORD, *ones}
    resident = {w: program.constants[w] for w in common}
    operands = set()
    destinations = set()
    written = set()
    for bundle in program.code:
        for engine, slots in bundle.items():
            for slot in slots:
                reads, writes = access(engine, slot)
                operands.update(reads)
                written.update(writes)
                if engine == "store":
                    destinations.add(slot[1])
    if written.intersection(program.constants):
        raise ValueError("setup requires immutable source constant locations")
    needed = operands.intersection(program.constants).difference(common)
    ops = []
    for word in sorted(needed):
        if word not in needed:
            continue
        value = program.constants[word]
        if word in destinations:
            ops.append(("flow", ("add_imm", word, rung.P_WORD, value - resident[rung.P_WORD])))
            continue
        vector = range(word, word + rung.VLEN)
        if word % rung.VLEN == 0 and all(w in needed and w not in destinations for w in vector):
            values = [program.constants[w] for w in vector]
            if all(v == value for v in values):
                ops.extend([("load", ("const", word, value)), ("valu", ("vbroadcast", word, word))])
                needed.difference_update(vector)
                continue
            if values.count(0) > 1:
                ops.append(("valu", ("vbroadcast", word, 0)))
                ops.extend(("load", ("const", w, v)) for w, v in zip(vector, values, strict=True) if v)
                needed.difference_update(vector)
                continue
        ops.append(("load", ("const", word, value)))

    prologue = rung.list_schedule(ops)
    if not program.tables:
        code = prologue + program.code
        return replace(program, code=code, stages=[[i] for i in range(len(code))], constants=resident)
    first_family = next(i for i, stage in enumerate(program.stages) if len(stage) > 1)
    original = program.stages[:first_family]
    if original != [[i] for i in range(first_family)]:
        raise ValueError("expected a straight-line source prologue")
    new_prefix = prologue + program.code[:first_family]
    origin = program.stages[first_family][0]
    if len(new_prefix) > origin:
        raise ValueError("reserve additional physical case address space for setup")
    code = new_prefix + [{} for _ in range(origin - len(new_prefix))] + program.code[origin:]
    tables = {(pc + len(prologue) if pc < first_family else pc): targets for pc, targets in program.tables.items()}
    stages = [[pc] for pc in range(len(new_prefix))] + program.stages[first_family:]
    return replace(program, code=code, tables=tables, stages=stages, constants=resident)


def store_address_constants(program):
    """Resolve actual store addresses on every case path for the ABI frame check.

    A bundle reads the old values of its operands. Only facts common to all
    incoming cases survive a join. The full CFG verifier separately checks the
    resulting memory and live outputs.
    """
    known = dict(program.constants)
    addresses = {}
    for stage in program.stages:
        transitions = []
        for pc in stage:
            bundle = program.code[pc]
            updates = {}
            for slot in bundle.get("store", ()):
                reg = slot[1]
                if reg not in known or addresses.setdefault(reg, known[reg]) != known[reg]:
                    raise ValueError("no single proven address for a store operand")
            for engine, slots in bundle.items():
                for slot in slots:
                    _, writes = access(engine, slot)
                    updates.update(dict.fromkeys(writes))
                    if engine == "load" and slot[0] == "const":
                        updates[slot[1]] = slot[2]
                    if engine == "flow" and slot[0] == "add_imm" and slot[2] in known:
                        updates[slot[1]] = (known[slot[2]] + slot[3]) % 2**32
            transitions.append(updates)
        for word in set().union(*transitions):
            values = {update.get(word, known.get(word)) for update in transitions}
            if len(values) == 1 and None not in values:
                known[word] = values.pop()
            else:
                known.pop(word, None)
    return addresses
