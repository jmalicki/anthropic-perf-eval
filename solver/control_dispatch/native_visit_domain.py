"""Finite word domain for the placed straight-line instructions before a region."""

from itertools import product

MASK = (1 << 32) - 1


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_domains(tape, header, indices, visit, addr, store_cycles):
    scratch: list[frozenset[int] | None] = [frozenset([0])] * 1536
    memory = {i: frozenset([v]) for i, v in enumerate(header)}

    def f(x):
        return frozenset((x & MASK,))

    def combine(op, a, b, same=False):
        if same and op in ("==", "-", "^", "<"):
            return f(op == "==")
        if op in ("==", "<") and (a is None or b is None):
            return frozenset((0, 1))
        if op == "&" and (a == f(1) or b == f(1)) and (a is None or b is None):
            return frozenset((0, 1))
        if a is None or b is None:
            return None
        funcs = {
            "+": lambda x, y: x + y,
            "-": lambda x, y: x - y,
            "^": lambda x, y: x ^ y,
            "|": lambda x, y: x | y,
            "&": lambda x, y: x & y,
            "*": lambda x, y: x * y,
            "<<": lambda x, y: x << y if y < 32 else 0,
            ">>": lambda x, y: x >> y if y < 32 else 0,
            "==": lambda x, y: int(x == y),
            "<": lambda x, y: int(x < y),
        }
        result = frozenset(funcs[op](x, y) & MASK for x, y in product(a, b))
        return result if len(result) <= 32 else None

    def addrs(x):
        return scratch[x]

    def load(x, offset):
        if x is None:
            return None
        vals = [memory.get(a + offset) for a in x]
        if any(v is None for v in vals):
            return None
        return frozenset(word for values in vals if values is not None for word in values)

    initialized = set()
    actual_writes = 0
    target = None
    for t, bundle in enumerate(tape[: visit + 1]):
        dw = {}
        mw = {}
        for e, ops in bundle.items():
            for s in ops:
                op, *args = s
                if e == "alu":
                    d, x, y = args
                    dw[d] = combine(op, scratch[x], scratch[y], x == y)
                elif e == "valu":
                    d, x, *rest = args
                    for i in range(8):
                        if op == "vbroadcast":
                            dw[d + i] = scratch[x]
                        elif op == "multiply_add":
                            dw[d + i] = combine(
                                "+", combine("*", scratch[x + i], scratch[rest[0] + i]), scratch[rest[1] + i]
                            )
                        else:
                            dw[d + i] = combine(op, scratch[x + i], scratch[rest[0] + i], x == rest[0])
                elif e == "flow":
                    d, x, *rest = args
                    if op == "add_imm":
                        dw[d] = combine("+", scratch[x], f(rest[0]))
                    else:
                        require(op in ("vselect", "select"), 'unsupported region: op in ("vselect", "select")')
                        for i in range(8 if op == "vselect" else 1):
                            on, off = scratch[rest[0] + i], scratch[rest[1] + i]
                            v = scratch[x + i]
                            dw[d + i] = (
                                on
                                if v is not None and 0 not in v
                                else off
                                if v == f(0)
                                else None
                                if on is None or off is None
                                else on | off
                            )
                elif e == "load":
                    d, x, *rest = args
                    if op == "const":
                        dw[d] = f(x)
                    elif op == "load_offset":
                        i = rest[0]
                        dw[d + i] = load(addrs(x + i), 0)
                    else:
                        if t == visit and op == "vload" and x == addr:
                            target = addrs(x)
                            require(
                                target == frozenset(indices + 3 * q for q in range(8)), f"unsupported region: {target}"
                            )
                        for i in range(8 if op == "vload" else 1):
                            dw[d + i] = load(addrs(x), i)
                elif e == "store":
                    x, y = args
                    locations = addrs(x)
                    require(
                        locations is not None and len(locations) == 1,
                        "unsupported region: locations is not None and len(locations) == 1",
                    )
                    base = next(iter(locations))
                    width = 8 if op == "vstore" else 1
                    touched = set(range(base, base + width)) & set(range(indices, indices + 24))
                    if touched:
                        require(
                            (t, base - indices) in store_cycles
                            and width == 8
                            and len(touched) == 8
                            and not initialized & touched,
                            "unsupported region: (t, base - indices) in store_cycles and width == 8 and len(touched) == 8 and not initialized & touched",
                        )
                        initialized |= touched
                        actual_writes += 1
                    for i in range(width):
                        mw[base + i] = scratch[y + i]
                else:
                    raise ValueError(e)
        for k, v in dw.items():
            scratch[k] = v
        memory.update(mw)
    require(
        initialized == set(range(indices, indices + 24)) and actual_writes == 3,
        "unsupported region: initialized == set(range(indices, indices + 24)) and actual_writes == 3",
    )
    if target is None:
        raise ValueError("missing expected indirect packet load")
    return sorted(target)
