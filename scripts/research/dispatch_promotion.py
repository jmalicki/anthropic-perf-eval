"""Bind private child output words to dense scratch vectors before scheduling."""

from dataclasses import replace

from scripts.research import dispatch_rungs as rung
from solver.control_dispatch.promotion import promote_private_words


def access(engine, slot):
    if engine == "store":
        name, address, payload = slot
        if name not in ("store", "vstore"):
            raise ValueError("unsupported store")
        return [address, *range(payload, payload + (rung.VLEN if name == "vstore" else 1))], []
    return rung.access(engine, slot)


def promote_children(program, groups):
    occupied = set(rung.live_ins(groups)) | set(program.constants) | set(range(176, 576))
    ports = {g: dict(fields) for g, fields in program.ports.items()}
    for b in program.code:
        for e, slots in b.items():
            for slot in slots:
                reads, writes = access(e, slot)
                occupied.update(reads)
                occupied.update(writes)
    bindings = {}
    for fields in ports.values():
        for name in ("c1", "c2"):
            old = fields[name]
            if len(old) != rung.VLEN or any(type(v) is not tuple or v[0] != "m" for v in old):
                raise ValueError("expected one private memory port per output lane")
            for start in range(0, rung.SCRATCH - rung.VLEN + 1, rung.VLEN):
                plane = range(start, start + rung.VLEN)
                if occupied.isdisjoint(plane):
                    break
            else:
                raise ValueError("no contiguous scratch output")
            fields[name] = list(plane)
            occupied.update(plane)
            for (_, word), reg in zip(old, plane, strict=True):
                if word in bindings:
                    raise ValueError("output words alias")
                bindings[word] = reg
    code = promote_private_words(
        program.code,
        program.stages,
        private=program.workspace,
        bindings=bindings,
        constants=program.constants,
        zero=0,
        scratch_access=access,
        capacities=rung.CAPS,
    )
    return replace(program, name="native-chain-promoted", code=code, ports=ports, workspace=frozenset())
