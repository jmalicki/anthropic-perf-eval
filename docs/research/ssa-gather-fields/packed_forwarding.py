"""Bind finite-table reads to the immutable SSA producers of their staged VSTORE payloads."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from grant_frontier import minimum_grants
from packed_lookup import discover
from packed_placement import (
    KERNEL_SHA,
    SSA_SHA,
    WIDTH,
    Layout,
    Physical,
    install,
    plans,
    recorded_shape,
    replay,
    require,
    scratch_requests,
)
from scripts.inspect_schedule import slot_effects
from problem import SCRATCH_SIZE, SLOT_LIMITS
from solver.retained_payloads import Payload, allocate, span


def footprint(p):
    point = 4 * p.cut - 1
    for name, width, last in scratch_requests(p.root_users, p.child_users, p.select):
        mask = span(point, point if last is None else 4 * last)
        for word in range(p.bases[name], p.bases[name] + width):
            yield word, mask
    for base in p.keys:
        for word in range(base, base + WIDTH):
            yield word, 1 << point


def cohort(physical, records):
    # Hold source versions and every already-issued region's leases fixed.
    # The order only chooses a reproducible placement; no packing optimum
    # is inferred from this first-fit step.
    reserved = [0] * len(physical.blocked(set()))
    first = []
    for r in records:
        candidate = next(plans(physical, r, Counter()), None)
        if candidate is not None:
            first.append(candidate)
    placements = []
    for p in sorted(first, key=lambda p: p.cut):
        for candidate in plans(physical, p.candidate, Counter(), reserved=reserved):
            if any(reserved[w] & mask for w, mask in footprint(candidate)):
                continue
            placements.append(candidate)
            for w, mask in footprint(candidate):
                reserved[w] |= mask
            break
    return placements, reserved


def stage_versions(physical, offer):
    """Recover the reaching scalar definitions of each vector along the shared memory proof."""
    writers = offer.candidate["all_table_word_writers"]
    require(len(writers) > 0 and len(writers) % WIDTH == 0, "incomplete staged payload")
    banks = []
    for offset in range(0, len(writers), WIDTH):
        chunk = writers[offset : offset + WIDTH]
        require(len(chunk[0]) == 1 and all(cell == chunk[0] for cell in chunk), "ambiguous store provenance")
        store = physical.refs[chunk[0][0]]
        op, pointer, base = physical.slot(store)
        require(
            store[1] == "store" and op == "vstore" and pointer not in range(base, base + WIDTH),
            "expected an independent vector store payload",
        )
        defs = []
        for word in range(base, base + WIDTH):
            writer = physical.reaches(word, store[0])
            require(writer is not None and physical.effects[writer][0] == {word}, "expected a scalar definition")
            require(writer[1] == "alu" and physical.slot(writer)[1] == word, "unsupported definition")
            require(physical.users[word, writer] == [store], "payload has another physical consumer")
            defs.append(writer)
        banks.append((store, tuple(defs)))
    require(len({store for store, _ in banks}) == len(banks), "overlapping stored ranges")
    return tuple(banks)


def rebind(physical, banks, bases):
    edits = {}
    words = []
    for (store, defs), base in zip(banks, bases, strict=True):
        name, pointer, _ = physical.slot(store)
        edits[store] = (name, pointer, base)
        for lane, writer in enumerate(defs):
            require(writer not in edits, "one producer supplies two incompatible scratch locations")
            op, _, lhs, rhs = physical.slot(writer)
            edits[writer] = op, base + lane, lhs, rhs
            words.append(base + lane)
    return words, edits


def certify_rebinding(physical, edits, banks, words, cuts):
    """Replay version identities on the original straight-line calendar.

    Equal source operands for each corresponding issue, including every
    VSTORE pointer and payload, preserve memory by induction from the same
    input. All writes in a bundle take effect after every read.
    """
    old = list(range(SCRATCH_SIZE))
    new = old.copy()
    stored = {}
    sources = {ref: i for i, (ref, _) in enumerate(banks)}
    checked = 0
    for tick, bundle in enumerate(physical.tape):
        if tick in cuts:
            expected = [value for i in range(len(banks)) for value in stored[i]]
            require([new[w] for w in words] == expected, "retained word differs from its stored SSA version")
        original_writes, new_writes = {}, {}
        for engine, slots in bundle.items():
            for j, before in enumerate(slots):
                ref = tick, engine, j
                after = edits.get(ref, before)
                require(before[0] == after[0], "rebind changed an opcode")
                if list(before) != list(after):
                    require(
                        (engine == "alu" and tuple(before[2:]) == tuple(after[2:]))
                        or (ref in sources and before[1] == after[1]),
                        "unexpected non-address edit",
                    )
                od, orig = slot_effects(engine, before)
                nd, changed = slot_effects(engine, after)

                def flatten(ranges):
                    return [w for base, width in ranges for w in range(base, base + width)]

                ro, rn = flatten(orig), flatten(changed)
                require([old[w] for w in ro] == [new[w] for w in rn], "changed reaching operand")
                checked += len(ro)
                if ref in sources:
                    stored[sources[ref]] = [old[w] for w in range(before[2], before[2] + WIDTH)]
                for lane, (a, b) in enumerate(zip(flatten(od), flatten(nd), strict=True)):
                    require(b not in new_writes, "overlapping renamed destinations")
                    original_writes[a] = new_writes[b] = (ref, lane)
        for w, value in original_writes.items():
            old[w] = value
        for w, value in new_writes.items():
            new[w] = value
    return {"checked_source_word_reads": checked, "checked_dispatch_input_words": len(cuts) * len(words)}


def live_slice(physical, free, inputs):
    """Follow reaching scratch definitions of all original stores and ABI reads.

    Unobserved instructions may disappear, including unused loads. Grants
    break only the specified producer edges. Surviving source issues keep
    their instruction and full-width operand contracts.
    """
    pending = list(inputs) + [ref for ref in physical.effects if ref[1] == "store"]
    live = set()
    while pending:
        ref = pending.pop()
        if ref is None or ref in free or ref in live:
            continue
        live.add(ref)
        for word in physical.effects[ref][1]:
            pending.append(physical.reaches(word, ref[0]))
    return live


def lookup_ports(physical, records):
    """Recover the actual inputs and outputs of the free shallow lookup relaxation."""
    cover = set()
    root_mix = set()
    ports = set()
    inputs = set()
    for r in records:
        closure = physical.address_cover(r["address_def"], set(r["key_defs"]))
        cover.update(physical.refs[op] for op in closure)
        ports.update(physical.refs[op] for op in r["source_vloads"])
        for _, versions in physical.key_versions(r["key_defs"], closure):
            inputs.update(versions)
        for port, op in zip(r["consumer_ports"], r["source_vloads"], strict=True):
            mix = physical.refs[port["root_xor"]]
            packet = physical.refs[op]
            slot = physical.slot(mix)
            node = physical.slot(packet)[1] + 2
            require(
                slot[0] == "^" and (slot[2] == node) != (slot[3] == node) and physical.reaches(node, mix[0]) == packet,
                "unbound root input",
            )
            state = slot[3] if slot[2] == node else slot[2]
            inputs.add(physical.reaches(state, mix[0]))
            select = physical.refs[port["child_select"]]
            pred_word = physical.slot(select)[2] + port["selector_lane"]
            inputs.add(physical.reaches(pred_word, select[0]))
            ports.add(select)
        root_mix.update(physical.refs[port["root_xor"]] for port in r["consumer_ports"])
    require(None not in inputs, "uninitialized boundary port")
    return cover, root_mix, ports, inputs


def arithmetic_envelope(physical, records, source, budget):
    """Relax every discovered lookup, sharing the union of possible retirements.

    Give each lookup its address arithmetic for free, even when another
    consumer still needs it. The remaining fixed issue count is then a
    lower bound for the stated family, allowing ideal ALU/VALU rebalancing.
    """
    cover, root_mix, ports, inputs = lookup_ports(physical, records)
    capacity = WIDTH * SLOT_LIMITS["valu"] + SLOT_LIMITS["alu"]
    original = sum(WIDTH if engine == "valu" else 1 for _, engine, _ in physical.effects if engine in ("alu", "valu"))

    def arithmetic(refs):
        return sum(WIDTH if engine == "valu" else 1 for _, engine, _ in refs if engine in ("alu", "valu"))

    rows = {}
    for name, free in (("address_only", cover), ("address_and_root_mix", cover | root_mix)):
        counts = Counter(ref[1] for ref in free)
        remaining = original - arithmetic(free)
        rows[name] = {
            "optimistically_retired": dict(sorted(counts.items())),
            "remaining_lanes": remaining,
            "pooled_floor": (remaining + capacity - 1) // capacity,
            "excess_at_860": remaining - 860 * capacity,
        }
    require(None not in inputs, "uninitialized boundary port")
    sliced = {}
    for label, grants, roots in (
        ("ordinary", set(), set()),
        ("free_lookup_and_selected_child", ports, inputs),
        ("also_free_root_mix", ports | root_mix, inputs),
    ):
        live = live_slice(physical, grants, roots)
        units = arithmetic(live)
        sliced[label] = {
            "counts": dict(sorted(Counter(ref[1] for ref in live).items())),
            "remaining_lanes": units,
            "pooled_floor": (units + capacity - 1) // capacity,
            "excess_at_860": units - 860 * capacity,
            "live_address_cover": dict(sorted(Counter(ref[1] for ref in live & cover).items())),
        }
    return {
        "eligible_groups": len(records),
        "original_lanes": original,
        "cases": rows,
        "live_slices": sliced,
        "boundary_producers": len(inputs),
        "additional_free_address_groups": [
            minimum_grants(physical, source, ports | root_mix, inputs, r, capacity * 860, budget) for r in (5, 7, 9)
        ],
    }


def run(source, tape, budget, export=None):
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("missing native program shape")
    physical = Physical(source, tape)
    records = [discover(source, Layout.from_params(*shape, upstream=flag))["records"] for flag in (False, True)]
    require(records[0] == records[1], "memory layouts disagree on store versions")
    sites, reserved = cohort(physical, records[0])
    require(sites, "no eligible placed sites")
    banks = stage_versions(physical, sites[0])
    require(all(stage_versions(physical, p) == banks for p in sites), "lookup sites do not share a stored tuple")
    payloads = [Payload(min(4 * r[0] + 1 for r in defs), len(defs)) for _, defs in banks]
    busy = [a | b for a, b in zip(physical.blocked(set()), reserved, strict=True)]
    # The existing lowering adds five counted setup bundles for offset zero,
    # six for a nonzero offset. A retained tuple only needs the copy zero.
    reads = [(4 * p.cut - 1, 4 + int(p.candidate["table_base_indices_relative"] != 0)) for p in sites]
    arms: dict[str, dict[str, Any]] = {}
    for mode in ("reload", "retain", "open"):
        result = allocate(payloads, reads, busy, mode=mode, budget=budget)
        require(result["status"] == "OPTIMAL", f"{mode} allocation not solved")
        words, edits = rebind(physical, banks, result["bases"]) if result["bases"] else (None, {})
        if words:
            end = max(point for (point, _), keep in zip(reads, result["keep"], strict=True) if keep)
            require(len(set(words)) == len(words), "overlapping payload leases")
            for p, base in zip(payloads, result["bases"], strict=True):
                require(
                    all(not b & span(p.start, end) for b in busy[base : base + p.width]), "lease hits a live version"
                )
        choices = [(p, words if keep else None) for p, keep in zip(sites, result["keep"], strict=True)]
        changed = install(physical, choices, producer_edits=edits)
        rows = replay(tape, changed, shape)
        arms[mode] = {
            "storage_solve": result,
            "binding_check": certify_rebinding(
                physical,
                edits,
                banks,
                words or [],
                {p.cut for p, keep in zip(sites, result["keep"], strict=True) if keep},
            ),
            "replay": rows,
            "static_bundles": len(changed),
            "tape_sha256": sha256(json.dumps(changed, separators=(",", ":")).encode()).hexdigest(),
        }
    # Hold the single-site consumer placement identical to the earlier
    # regional scheduling comparison, changing only the retained payload.
    matched = max(
        (next(plans(physical, p.candidate, Counter())) for p in sites), key=lambda p: (len(p.removed), -p.cut)
    )
    words, edits = rebind(physical, banks, arms["retain"]["storage_solve"]["bases"])
    for word, mask in footprint(matched):
        if word in words:
            raise ValueError("single-site placement conflicts with a retained word")
    certify_rebinding(physical, edits, banks, words, {matched.cut})
    control = {}
    if export is not None:
        export.mkdir()
    for label, choices in (("renamed-original", []), ("retained-trial", [(matched, words)])):
        output = install(physical, choices, producer_edits=edits)
        serialized = json.dumps(output, separators=(",", ":")).encode()
        control[label] = {"sha256": sha256(serialized).hexdigest(), "replay": replay(tape, output, shape)}
        if export is not None:
            with (export / f"{label}.json").open("xb") as f:
                f.write(serialized)
    return {
        "source_sha256": SSA_SHA,
        "kernel_sha256": KERNEL_SHA,
        "budget": budget,
        "single_site_control": control,
        "arithmetic_envelope": arithmetic_envelope(physical, records[0], source, budget),
        "sites": [{"cut": p.cut, "annotation": p.candidate["annotation"]} for p in sites],
        "payloads": [{"store": store, "definitions": defs} for store, defs in banks],
        "arms": arms,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--export-matched", type=Path, help="write both single-site tapes in a new directory")
    args = parser.parse_args()
    s, k = args.source.read_bytes(), args.kernel.read_bytes()
    require(sha256(s).hexdigest() == SSA_SHA and sha256(k).hexdigest() == KERNEL_SHA, "unmatched study source")
    print(
        json.dumps(
            run(json.loads(s), json.loads(k)["instrs"], args.budget, args.export_matched), indent=2, sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
