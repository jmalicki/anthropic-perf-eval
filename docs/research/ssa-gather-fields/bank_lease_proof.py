"""Check all-input noninterference for the folded direct-D5 two-bank overlay."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from fused_comparison import read_source, route
from scripts.research.frame_provenance import N, V, Word, bundle_effect, commit, constant
from verification.kernel_dataflow import Terms, _execute

STARTS = (39, 47)


def require(ok, why):
    if not ok:
        raise ValueError(why)


class ReplayTerms(Terms):
    def binop(self, op, a, b):
        if op == "+":
            if self.const_value(a) == 0:
                return b
            if self.const_value(b) == 0:
                return a
        return super().binop(op, a, b)


def trace(tape, header_words, terms, expected=None, *, starts=STARTS):
    """Return the ordinary memory trace and the checked bank certificate."""
    tree, slab = header_words, header_words + 2047
    values = slab + 256
    header = [16, 2047, 256, 10, tree, slab, values]
    if tree == 8:
        header.append(values + 256)
    memory = [constant(x) for x in header] + [
        constant(0) if slab <= p < values else Word(origin=p) for p in range(tree, values + 256)
    ]
    shadow = [constant(0)] * N
    expr = [terms.const(0)] * N
    bank_offsets = {start + k for start in starts for k in range(V)}
    initial_bank = {tree + k: terms.mem(terms.const(tree + k)) for k in bank_offsets}
    cells = dict(initial_bank)
    pending = [set(), set()]
    snapshots = set()
    native_raw_ticks = {}
    last_reload = {}
    final_value_writes = {}
    restores = {}
    access_counts = Counter()
    raw = []
    common = []
    for tick, bundle in enumerate(tape):
        factual = bundle_effect(bundle, shadow, memory, tick=tick)
        deposits = {}
        bank_writes = {}
        for engine, ops in bundle.items():
            for slot in ops:
                name = slot[0]
                if engine == "store" or (engine == "load" and name != "const"):
                    relative = slot[3] if name == "load_offset" else 0
                    pointer = (slot[1] if engine == "store" else slot[2]) + relative
                    width = V if name in ("vload", "vstore") else 1
                    addresses = shadow[pointer].values
                    footprint = {p + k for p in addresses for k in range(width)}
                    payload = tuple(expr[slot[2] + k] for k in range(width)) if engine == "store" else ()
                    signature = (engine, name, expr[pointer], addresses, payload)
                    ordinal = len(common)
                    normal = expected is None or (ordinal < len(expected) and signature == expected[ordinal])
                    overlap = footprint & initial_bank.keys()
                    if normal:
                        common.append(signature)
                        if engine == "store":
                            for word in footprint:
                                if values <= word < values + 256:
                                    final_value_writes[word] = tick
                        if overlap:
                            # Both original reads must be full raw vectors before
                            # either lease modifies the incoming source memory.
                            require(
                                not payload and len(addresses) == 1 and footprint == overlap and width == V,
                                (tick, "ordinary bank access is not a raw snapshot", slot),
                            )
                            pos = next(iter(addresses))
                            require(
                                all(
                                    cells[p] == initial_bank[p] and memory[p] == Word(origin=p)
                                    for p in sorted(footprint)
                                ),
                                (tick, "ordinary accessor saw an altered bank"),
                            )
                            raw.append((tick, tuple(slot), pos - tree))
                            native_raw_ticks[starts.index(pos - tree)] = tick
                        if engine == "load":
                            for lane in range(width):
                                d = slot[1] + relative + lane
                                proven = factual.scratch_writes[d]
                                if overlap:
                                    deposits[d] = initial_bank[pos + lane]
                                else:
                                    deposits[d] = (
                                        terms.const(proven.const)
                                        if proven.const is not None
                                        else terms.live_in(ordinal, lane)
                                    )
                        continue

                    if engine == "load" and name == "load" and addresses == {4} and not common:
                        deposits[slot[1]] = terms.const(tree)
                        access_counts["header_setup"] += 1
                        continue
                    require(
                        footprint == overlap and len(addresses) == 1,
                        (tick, "unmatched ordinary memory operation", engine, slot, sorted(addresses), ordinal),
                    )
                    start = next(iter(addresses))
                    bank = next((i for i, x in enumerate(starts) if tree + x <= start < tree + x + V), None)
                    require(bank is not None, (tick, "unexpected bank address", start))
                    home = tree + starts[bank]
                    if name == "store":
                        require(
                            native_raw_ticks.get(bank, len(tape)) < tick
                            and start not in pending[bank]
                            and bank not in restores,
                            (tick, "capture before the ordinary raw read or duplicate lane", slot),
                        )
                        pending[bank].add(start)
                        bank_writes[start] = payload[0]
                        access_counts["captures"] += 1
                    elif name == "vload":
                        require(start == home, (tick, "unaligned bank reload", slot))
                        if pending[bank]:
                            require(
                                pending[bank] == footprint and not (bank_writes.keys() & footprint),
                                (tick, "reload before complete commit"),
                            )
                            pending[bank].clear()
                            access_counts["reloads"] += 1
                            last_reload[bank] = tick
                        else:
                            require(
                                bank not in snapshots and all(cells[p] == initial_bank[p] for p in footprint),
                                (tick, "backup was taken after a bank write"),
                            )
                            snapshots.add(bank)
                            access_counts["snapshots"] += 1
                        deposits.update({slot[1] + k: cells[home + k] for k in range(V)})
                    else:
                        require(
                            name == "vstore"
                            and start == home
                            and bank not in restores
                            and not pending[bank]
                            and payload == tuple(initial_bank[home + k] for k in range(V)),
                            (tick, "bad restore", slot),
                        )
                        bank_writes.update({home + k: payload[k] for k in range(V)})
                        access_counts["restores"] += 1
                        restores[bank] = tick
                    continue

                dests, results, _ = _execute(terms, expr.__getitem__, engine, slot)
                deposits.update(zip(dests, results, strict=True))
        for address, value in deposits.items():
            expr[address] = value
        cells.update(bank_writes)
        commit(factual, shadow, memory)
    require(len(raw) == 2 and {x[2] for x in raw} == set(starts), ("wrong ordinary loan reads", raw))
    if expected is not None:
        require(len(common) == len(expected), ("missing ordinary memory operations", len(common), len(expected)))
        require(cells == initial_bank and all(memory[p] == Word(origin=p) for p in cells), "banks not restored")
        require(
            access_counts
            == {
                "header_setup": access_counts["header_setup"],
                "snapshots": len(snapshots),
                "captures": 256,
                "reloads": 32,
                "restores": 2,
            }
            and access_counts["header_setup"] <= 1,
            ("unexpected inserted operations", access_counts),
        )
    require(len(final_value_writes) == 256, "missing final Values write")
    return common, {
        "header": header_words,
        "same_memory_ops": len(common),
        "raw_native_loads": raw,
        "bank_operations": dict(access_counts),
        "last_bank_reloads": [last_reload[k] for k in sorted(last_reload)],
        "restore_ticks": [restores[k] for k in sorted(restores)],
        "first_protected_value_store": min(final_value_writes.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("producer", type=Path)
    args = parser.parse_args()
    original, ssa = read_source(args.archive)
    data = args.producer.read_bytes()
    producer = json.loads(data)
    baseline, _, _ = route(original, ssa, producer, fold_suffix=True)
    banked, _, peak = route(original, ssa, producer, fold_suffix=True, bank=True)
    results = []
    for header in (7, 8):
        terms = ReplayTerms()
        reference, baseline_result = trace(baseline, header, terms)
        _, result = trace(banked, header, terms, reference)
        result["baseline_raw_native_loads"] = baseline_result["raw_native_loads"]
        if result["restore_ticks"] == [len(banked) - 1] * 2 and set(banked[-1]) == {"store"}:
            cut = max(result["last_bank_reloads"]) + 1
            require(
                cut < result["first_protected_value_store"], "first Values output precedes the complete bank transfer"
            )
            early = [*banked[:cut], banked[-1], *banked[cut:-1]]
            _, restored = trace(early, header, terms, reference)
            require(
                max(restored["restore_ticks"]) < restored["first_protected_value_store"],
                "moved restore misses the first protected Values store",
            )
            result["checked_early_restore_tick"] = cut
        results.append(result)

    def digest(tape):
        return hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()

    print(
        json.dumps(
            dict(
                banks=STARTS,
                width=V,
                producer_sha256=hashlib.sha256(data).hexdigest(),
                baseline_sha256=digest(baseline),
                banked_sha256=digest(banked),
                baseline_cycles=len(baseline),
                banked_cycles=len(banked),
                peak=peak,
                layouts=results,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
