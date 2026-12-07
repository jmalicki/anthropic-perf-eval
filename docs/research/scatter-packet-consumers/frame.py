"""Check protected memory on all abstract paths through a straight-line packet tape."""

from scripts.research.frame_provenance import Word, bundle_effect, commit, constant, N


def prove(
    code, header_size, accesses=None, *, definite_writes=None, before_bundle=None, before_effect=None, scratch_words=N
):
    tree = header_size
    slab = tree + 2047
    hdr = [16, 2047, 256, 10, tree, slab, slab + 256, slab + 512][:header_size]
    scratch = [constant(0)] * scratch_words
    original = [constant(v) for v in hdr] + [Word(origin=i) for i in range(tree, slab + 512)]
    memory = list(original)
    memory[slab : slab + 256] = [constant(0)] * 256
    refine = {}
    for t, b in enumerate(code):
        if before_bundle is not None:
            before_bundle(t, b, scratch)
        # Preserve the common input of a shifted affine record address and its gap.
        slots = b.get("valu", [])
        if (
            set(b) == {"valu"}
            and t + 1 < len(code)
            and len(slots) == 2
            and slots[0][0] == ">>"
            and slots[1][0] == "multiply_add"
        ):
            sh, ma = slots
            tail = code[t + 1].get("valu", [])
            if (
                len(tail) == 1
                and tail[0][0] == "multiply_add"
                and sh[2] == ma[2]
                and tail[0][2] == sh[1]
                and tail[0][4] == ma[1]
            ):
                last = tail[0]
                for i in range(8):
                    constants = [scratch[x + i].const for x in [sh[3], ma[3], ma[4], last[3]]]
                    inputs = scratch[ma[2] + i].values
                    if inputs is None or None in constants:
                        continue
                    k, c, a, g = constants
                    # The multiplicand g must survive the first simultaneous writes.
                    if any(j <= last[3] + i < j + 8 for j in (sh[1], ma[1])):
                        continue
                    refine[t + 1, last[1] + i] = Word(
                        frozenset((v * c + a + (v >> k) * g) & 0xFFFFFFFF for v in inputs)
                    )

        if before_effect is not None:
            before_effect(t, b, scratch, memory)
        ev = bundle_effect(b, scratch, memory, tick=t)
        for idx in ev.scratch_writes:
            if (t, idx) in refine:
                ev.scratch_writes[idx] = refine[t, idx]
        if definite_writes is not None:
            definite_writes.append(ev.definite)
        if accesses is not None:
            accesses.append((ev.reads, ev.stores))
        commit(ev, scratch, memory)
    if memory[:slab] != original[:slab]:
        raise ValueError(f"protected memory changed at {next(i for i in range(slab) if memory[i] != original[i])}")
    return {"header": tree, "protected_words": slab, "statically_checked_bundles": len(code)}
