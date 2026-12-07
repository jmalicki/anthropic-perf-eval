"""Price uniform-predicate vector selection with real staging and scratch lifetimes."""

from bisect import bisect_left
from typing import NamedTuple

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN


class PackedSelect(NamedTuple):
    select_tick: int
    insert_select_after_tick: bool
    broadcast_tick: int
    insert_broadcast_before_tick: bool
    temporary: int
    predicate_vector: int


def first_span(busy, lowest=0):
    free = ((1 << SCRATCH_SIZE) - 1) ^ busy
    starts = free
    for n in range(1, VLEN):
        starts &= free >> n
    starts &= ~((1 << lowest) - 1)
    return (starts & -starts).bit_length() - 1 if starts else None


def occupied(masks, first, last, reserved):
    busy = sum(1 << w for w in set(reserved))
    for i in range(first, last + 1):
        busy |= masks[i]
    return busy


def price(site, e, donor, insert, tape, ops, readers, by_tick, writes, masks, bit_lo, bit_hi):
    load = ops[site.load]
    t = load.cycle
    # VSELECT redefines the entire original vector. It may pass its old date
    # only if every word version and every observed original read allows it.
    earliest = e + 1
    latest = len(tape) - 1
    for w in load.writes:
        j = bisect_left(writes[w], t)
        prior = writes[w][j - 1] if j else -1
        uses = by_tick.get((w, prior), ())
        earliest = max(earliest, prior + 1, uses[-1] if uses else 0)
        if j + 1 < len(writes[w]):
            latest = min(latest, writes[w][j + 1] - 1)
        users = readers.get((w, load.index), ())
        if users:
            latest = min(latest, ops[users[0]].cycle - 1)

    # A paid FLOW bundle just after t is always an additional option. Its inputs
    # must survive the original t writes. If a VALU bundle is inserted just before
    # the selected tick, it samples its inputs before that tick's original writes.
    reserve = set(load.writes) | {site.high, site.bit}
    if donor is not None:
        reserve.update(donor.reads + donor.writes)
    select_dates = [
        (s, False) for s in range(earliest, latest + 1) if len(tape[s].get("flow", ())) < SLOT_LIMITS["flow"]
    ]
    select_dates.append((t, True))
    best = None
    for s, add_select in select_dates:
        end = 2 * s + int(add_select)
        high_busy = occupied(masks, 2 * e if insert else 2 * e + 1, end, reserve)
        # Lane i reads temporary+i or temporary+stride+i. Unobserved
        # lanes may read any initialized scratch, but the full span must exist.
        temp = first_span(high_busy, -site.stride)
        if temp is None:
            continue
        # Earliest/later combinations can change scratch fragmentation.
        # Try every broadcast date, preferring existing VALU slots.
        for b in range(bit_lo, min(bit_hi, s) + 1):
            same_tick = b == s and not add_select
            add_broadcast = same_tick or len(tape[b].get("valu", ())) >= SLOT_LIMITS["valu"]
            pred_busy = occupied(
                masks, 2 * b if add_broadcast else 2 * b + 1, end, reserve | set(range(temp, temp + VLEN))
            )
            predicate = first_span(pred_busy)
            if predicate is None:
                continue
            cost = int(insert) + int(add_select) + int(add_broadcast)
            if best is None or cost < best[0]:
                best = cost, PackedSelect(s, add_select, b, add_broadcast, temp, predicate)
            if cost == int(insert):
                return best
    return best


def materialize(out, site, ops, early, insert_load, details):
    s, add_select, b, add_broadcast, temp, predicate = details
    load = ops[site.load]
    early_slot = ["vload", temp, site.high]
    broadcast = ["vbroadcast", predicate, site.bit]
    mux = ["vselect", load.writes[0], predicate, temp + site.stride, temp]
    before, after = {}, {}
    if insert_load:
        before.setdefault(early, []).append({"load": [early_slot]})
    else:
        out[early].setdefault("load", []).append(early_slot)
    if add_broadcast:
        before.setdefault(b, []).append({"valu": [broadcast]})
    else:
        out[b].setdefault("valu", []).append(broadcast)
    if add_select:
        after[s] = [{"flow": [mux]}]
    else:
        out[s].setdefault("flow", []).append(mux)
    return [row for i, bundle in enumerate(out) for row in before.get(i, []) + [bundle] + after.get(i, [])]
