"""Split a packed stage window and order its overlapping physical writes."""

from itertools import product

from consumer import WIDTH


def split_plans(packs, affected, limit):
    for base, _, rows in packs:
        if base not in affected or len(rows) != 2:
            continue
        others = {address: pack for address, _, pack in packs if address != base}
        alternatives = []
        for shifts in product((0, WIDTH // 2), repeat=2):
            offsets = [address - shift for (_, address), shift in zip(rows, shifts, strict=True)]
            if len(set(offsets)) != 2 or any(at in others or not 0 <= at <= limit - WIDTH for at in offsets):
                continue
            places = others | {at: [row] for at, row in zip(offsets, rows, strict=True)}
            demanded = {
                at: {address + lane for bits, address in pack for lane in range(3 if len(bits) == 3 else 4)}
                for at, pack in places.items()
            }
            prior = {
                at: {b for b in places if b != at and words.intersection(range(b, b + WIDTH))}
                for at, words in demanded.items()
            }
            alternatives.append((sum(map(len, prior.values())), offsets, places, prior))
        for _, _, places, prior in sorted(alternatives):
            yield places, prior


def assign_ordered(windows, occupied, prior):
    """Earliest-deadline placement with explicit preceding-store relationships."""
    done = {}
    for tick in range(min(a for a, _ in windows.values()), max(b for _, b in windows.values()) + 1):
        due = sorted((b, k) for k, (a, b) in windows.items() if k not in done and a <= tick and prior[k] <= done.keys())
        if due and due[0][0] < tick:
            return None
        for _, k in due[: 2 - occupied[tick]]:
            done[k] = tick
    return done if done.keys() == windows.keys() else None
