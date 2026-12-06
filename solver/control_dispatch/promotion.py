"""Promote observable words of a private spill area across finite control joins."""


def promote_private_words(code, stages, *, private, bindings, constants, zero, scratch_access, capacities):
    """Replace reaching private stores with copies into fresh scratch result words.

    Stages list the exhaustive case PCs per executed step. Other scratch inputs
    live across this region must have been reserved by the caller. Only cells
    named in bindings are externally observed within the private footprint.
    At joins, an output still needs an earlier definition if any arm leaves it
    unwritten. Store order within one bundle follows the machine slot order.
    """
    targets = set(bindings.values())
    if not set(bindings) <= private or len(targets) != len(bindings) or not bindings:
        raise ValueError("expected distinct scratch outputs for named private words")
    if constants.get(zero) != 0 or targets.intersection(constants):
        raise ValueError("scratch outputs must be fresh and the copy source must be zero")
    pcs = [pc for stage in stages for pc in stage]
    if len(set(pcs)) != len(pcs) or not all(0 <= pc < len(code) for pc in pcs):
        raise ValueError("invalid execution stages")
    set_pcs = set(pcs)
    if any(b and i not in set_pcs for i, b in enumerate(code)):
        raise ValueError("nonempty code outside supplied stages")
    writes = set()
    for pc in pcs:
        for engine, slots in code[pc].items():
            for slot in slots:
                read, written = scratch_access(engine, slot)
                if targets.intersection(read) or targets.intersection(written):
                    raise ValueError("scratch output already used in source")
                writes.update(written)
    if zero in writes:
        raise ValueError("copy source is modified")
    stable = {reg: v for reg, v in constants.items() if reg not in writes}
    reaching = {}
    dropped = {}
    earlier = set()
    for stage in stages:
        new = set()
        for pc in stage:
            bundle = code[pc]
            for slot in bundle.get("load", ()):
                if slot[0] == "const" or not earlier:
                    continue
                if slot[0] not in ("vload", "load") or slot[2] not in stable:
                    raise ValueError("a later read may observe a removed private store")
                width = 8 if slot[0] == "vload" else 1
                if earlier.intersection(range(stable[slot[2]], stable[slot[2]] + width)):
                    raise ValueError("a later read observes a removed private store")
            versions = {}
            removed = set()
            for index, (op, addr, value) in enumerate(bundle.get("store", ())):
                if addr not in stable or op not in ("vstore", "store"):
                    raise ValueError("unproved store footprint")
                base = stable[addr]
                width = 8 if op == "vstore" else 1
                footprint = set(range(base, base + width))
                if not footprint.intersection(private):
                    continue
                if not footprint <= private:
                    raise ValueError("a store crosses the private region boundary")
                removed.add(index)
                new.update(footprint)
                for offset in range(width):
                    versions[base + offset] = value + offset
            reaching[pc], dropped[pc] = versions, removed
        earlier.update(new)

    result = list(code)
    live = set(bindings)
    for stage in reversed(stages):
        live_before = set()
        for pc in stage:
            versions = reaching[pc]
            live_before.update(live.difference(versions))
            if not dropped[pc]:
                continue
            bundle = {e: list(slots) for e, slots in code[pc].items()}
            bundle["store"] = [slot for i, slot in enumerate(bundle["store"]) if i not in dropped[pc]]
            for word in sorted(live.intersection(versions)):
                bundle.setdefault("alu", []).append(("+", bindings[word], versions[word], zero))
            if any(len(slots) > capacities[e] for e, slots in bundle.items()):
                raise ValueError("promoted definitions exceed the original case width")
            result[pc] = {e: slots for e, slots in bundle.items() if slots}
        live = live_before
    if live:
        raise ValueError("some paths need a private word's entry value")
    return result
