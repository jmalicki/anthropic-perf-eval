"""Recreate endpoint addresses with certified header-relative equality on both ABIs."""

from collections import defaultdict
from copy import deepcopy
from frame import prove


def restores(code, n, header):
    positions = {}

    def inspect(t, b, scratch, mem):
        for i, sl in enumerate(b.get("store", ())):
            if sl[0] != "vstore":
                continue
            addr = scratch[sl[1]].const
            if addr is None or not 7 <= addr - header <= 503:
                continue
            if all(w.origin == addr + j and w.mask == 0 for j, w in enumerate(scratch[sl[2] : sl[2] + 8])):
                if mem[4].const != header:
                    raise ValueError("Tree base differs from header word four at a restoration")
                positions[t, i] = addr - header

    prove(code, header, before_effect=inspect, scratch_words=n)
    return positions


def shorten(code, n, count=None):
    a = restores(code, n, 7)
    if a != restores(code, n, 8):
        raise ValueError("different source addresses")
    table = defaultdict(list)
    for (t, i), off in sorted(a.items(), key=lambda x: x[1])[:count]:
        table[t].append((i, off))
    dest = n + 1
    out = []
    first = min(table, default=None)
    for t, b in enumerate(code):
        b = deepcopy(b)
        if t == first:
            out.extend([{"load": [["const", n, 4]]}, {"load": [["load", n, n]]}])
        for i, offset in table.get(t, ()):
            out.append({"flow": [["add_imm", dest, n, offset]]})
            b["store"][i][1] = dest
            dest += 1
        out.append(b)
    return dest, out


def preserve_equal(code, n):
    """Remove raw restore lanes whose target still contains the original word."""

    def masks(header):
        result = {}

        def inspect(t, b, scratch, mem):
            for i, sl in enumerate(b.get("store", ())):
                if sl[0] != "vstore":
                    continue
                addr = scratch[sl[1]].const
                if addr is None or not 7 <= addr - header <= 503:
                    continue
                data = scratch[sl[2] : sl[2] + 8]
                if not all(w.origin == addr + j and w.mask == 0 for j, w in enumerate(data)):
                    continue
                changed = {j for j in range(8) if mem[addr + j] != data[j]}
                for k, other in enumerate(b["store"]):
                    if k == i:
                        continue
                    bases = scratch[other[1]].values
                    if bases is None:
                        raise ValueError("unknown simultaneous store")
                    width = 8 if other[0] == "vstore" else 1
                    changed.update(j for j in range(8) if any(base <= addr + j < base + width for base in bases))
                result[t, i] = tuple(sorted(changed))

        prove(code, header, before_effect=inspect, scratch_words=n)
        return result

    mask = masks(7)
    if mask != masks(8):
        raise ValueError("ABI mismatch")
    out = deepcopy(code)
    changed = []
    for (t, i), lanes in sorted(mask.items(), reverse=True):
        if lanes == ():
            out[t]["store"].pop(i)
            changed.append((t, i, 0))
        elif lanes == (0,):
            out[t]["store"][i][0] = "store"
            changed.append((t, i, 1))
    return out, changed
