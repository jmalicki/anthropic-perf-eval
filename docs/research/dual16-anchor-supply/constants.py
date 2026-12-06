"""Record resident scalar addresses under an abstract execution of one header."""

from collections import defaultdict
from scripts.research.frame_provenance import Word, constant, bundle_effect, commit


def profile(tape, header):
    slab = header + 2047
    hdr = [16, 2047, 256, 10, header, slab, slab + 256, slab + 512][:header]
    mem = [constant(v) for v in hdr] + [Word(origin=i) for i in range(header, slab + 512)]
    mem[slab : slab + 256] = [constant(0)] * 256
    scratch = [constant(0)] * 1536
    states = []
    for tick, row in enumerate(tape):
        keep = defaultdict(list)
        for i, v in enumerate(scratch):
            n = v.const
            if n is not None and (-8 <= n - header < 410):
                keep[n - header].append(i)
        states.append(keep)
        ev = bundle_effect(row, scratch, mem, tick=tick)
        commit(ev, scratch, mem)
    return states
