"""Assemble two selected vectors from scalar packet fields through a disposable bank."""

from problem import VLEN


def address_bank(addresses, region_base, one, offset):
    """Set up two result banks and one shared private-sink vector."""
    yield {"flow": [["add_imm", addresses, region_base, offset]]}
    for word in range(addresses + 1, addresses + 3 * VLEN):
        yield {"alu": [["+", word, word - 1, one]]}


def route_two_fields(fields, predicate, addresses, selected, outputs):
    """Lower lane-wise selection with a jointly owned 24-word memory lease.

    Each field is a list of eight (false, true) scratch source pairs. The
    address setup must supply two disjoint eight-word result banks and eight
    lane-specific sinks. The banks are committed before the result reloads.
    """
    if len(fields) != 2 or len(outputs) != 2 or any(len(rows) != VLEN for rows in fields):
        raise ValueError("require two complete eight-lane field selections")
    for lane in range(VLEN):
        bundle = {
            "store": [["store", addresses + field * VLEN + lane, rows[lane][0]] for field, rows in enumerate(fields)],
        }
        if lane < len(fields):
            bundle["flow"] = [
                ["vselect", selected + lane * VLEN, predicate, addresses + lane * VLEN, addresses + 2 * VLEN],
            ]
        yield bundle
    for lane in range(VLEN):
        # The rotated second lane keeps the two false stores disjoint even when
        # both use their private sinks in the same issue bundle.
        other = (lane + 1) % VLEN
        yield {
            "store": [
                ["store", selected + lane, fields[0][lane][1]],
                ["store", selected + VLEN + other, fields[1][other][1]],
            ],
        }
    yield {"load": [["vload", dest, addresses + field * VLEN] for field, dest in enumerate(outputs)]}
