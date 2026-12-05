"""Measure scalar-store broadcast lowering on the physical interleaved page."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from compact import schedule
from frame import prove
from problem import SLOT_LIMITS, VLEN
from replay import wire
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_reuse_distance import trace
from verification.scratch_lane_demand import load_demand

SOURCE = "90e4f435e8d74d5f51360a2e0e0227317daf93acd5a12ab4eb931c5e258841ce"
BANK = 31
SITES = (137, 139)


def sources(code):
    issues, _, _, _, operands = trace(code)
    operands = iter(operands)
    counts, definitions = Counter(), set()
    for issue in issues:
        uses = [next(operands) for _ in slot_effects(issue.engine, issue.slot)[1]]
        if issue.engine == "valu" and issue.slot[0] == "vbroadcast":
            ((writer, _),) = uses[0]
            definitions.update(uses[0])
            emitter = issues[writer] if writer >= 0 else None
            op = f"{emitter.engine}.{emitter.slot[0]}" if emitter else "initial_zero"
            counts[op] += 1
    return {"operations": dict(sorted(counts.items())), "distinct_scalar_definitions": len(definitions)}


def bank_addresses(code, header):
    options = {}
    start = header + BANK

    def collect(tick, _, scratch):
        if tick in SITES:
            options[tick] = [
                {r for r, word in enumerate(scratch) if word.const == start + lane}
                for lane in range(VLEN)
            ]

    prove(code, header, before_bundle=collect)
    return options


def check_observers(code, header):
    """Prove every original demanded input ignores temporary dirty bank words."""
    masks = load_demand(code)
    bank = set(range(header + BANK, header + BANK + VLEN))
    dirty = set()
    padding_reads = 0
    accesses, definite_writes = [], []

    def inspect(tick, bundle, scratch):
        nonlocal padding_reads
        if tick in SITES:
            dirty.update(bank)
        if not dirty:
            return
        for opcode, dst, src, *offset in bundle.get("load", ()):
            if opcode == "const":
                continue
            lane_offset = offset[0] if offset else 0
            addresses = scratch[src + lane_offset].values
            if addresses is None:
                raise ValueError(f"Unproved address at {tick}")
            mask = masks[tick, dst + lane_offset]
            for lane in range(VLEN if opcode == "vload" else 1):
                if any(address + lane in dirty for address in addresses):
                    if mask & (1 << lane):
                        raise ValueError(f"Original demanded load sees changed bank at {tick}")
                    padding_reads += 1
        # Writes commit after all bundle reads. Every original store address and
        # value is a scratch-liveness root, including potentially aliasing stores.
        for opcode, address_reg, _ in bundle.get("store", ()):
            address = scratch[address_reg].const
            if address is not None:
                dirty.difference_update(range(address, address + (VLEN if opcode == "vstore" else 1)))

    prove(code, header, accesses, definite_writes=definite_writes, before_bundle=inspect)
    if dirty:
        raise ValueError("Original stores did not cover every changed word")
    restores = [tick for tick, w in enumerate(definite_writes) if bank <= w and tick > max(SITES)]
    if not restores:
        raise ValueError("Missing definite whole-bank frame restore")
    return {"header": header, "projected_padding_reads": padding_reads, "covering_frame_restore": restores}


def build(code):
    options = [bank_addresses(code, header) for header in (7, 8)]
    checked = [check_observers(code, header) for header in (7, 8)]
    dest = {}
    source = {}
    pointers = {}
    for tick in SITES:
        bundle = code[tick]
        if set(bundle) != {"valu"} or len(bundle["valu"]) != 1 or bundle["valu"][0][0] != "vbroadcast":
            raise ValueError(f"Unexpected broadcast bundle at {tick}")
        _, dest[tick], source[tick] = bundle["valu"][0]
        pointers[tick] = [min(a & b) for a, b in zip(*(o[tick] for o in options), strict=True)]
    transformed = []
    for tick, bundle in enumerate(code):
        if tick not in SITES:
            transformed.append(bundle)
            continue
        stores = [["store", addr, source[tick]] for addr in pointers[tick]]
        capacity = SLOT_LIMITS["store"]
        transformed.extend({"store": stores[i:i + capacity]} for i in range(0, len(stores), capacity))
        transformed.append({"load": [["vload", dest[tick], pointers[tick][0]]]})
    return transformed, {
        "transformed_ticks": SITES,
        "source_registers": source,
        "existing_address_registers": pointers,
        "observer_proofs": checked,
    }


def scratch_extent(code):
    return max(
        base + width
        for bundle in code
        for engine, slots in bundle.items()
        for slot in slots
        for ranges in slot_effects(engine, slot)
        for base, width in ranges
    )


def main():
    from aligned import summarize

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("joint_tape", type=Path, help="gzip tape from interleaved.py --write-joint")
    args = parser.parse_args()
    code = json.loads(gzip.decompress(args.joint_tape.read_bytes()))
    if sha256(wire(code)).hexdigest() != SOURCE:
        raise ValueError("Unexpected physical joint tape")
    result, evidence = build(code)
    evidence["broadcast_source_census"] = sources(code)
    evidence["scratch_extent"] = [scratch_extent(tape) for tape in (code, result)]
    print(json.dumps(evidence, sort_keys=True), flush=True)
    for stage, tape in (("raw", result), ("strict", schedule(result))):
        print(json.dumps(summarize("store-reload-2", stage, tape, None)), flush=True)


if __name__ == "__main__":
    main()
