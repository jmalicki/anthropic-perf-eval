"""Rebuild the logical packet program from the pinned native SSA and kernel."""

import argparse
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from exchange import check
from full import build
from scripts.research import native_d3_tree_compact as native
from scripts.research import native_d5_seven_fields as producer
from scripts.research.native_d5_five_fields import layout

PARAMS = (-131, 7, 210, 140, 14, 56)
REGION = replace(layout(PARAMS), fields=7, banks=(359, 367, 375))


class TemporalRegion:
    PARAMS = PARAMS
    LAYOUT = layout = REGION
    bank = (359, 383)
    pointer_home = 1696
    tables = tuple(
        (p, p + 8)
        for p in sorted(
            {
                7 + 8 * ((row + i - 7) // 8)
                for w, rows in ((3, REGION.d3), (7, REGION.d5))
                for row in rows
                for i in range(w)
            }
        )
    )

    def exchange(self, original, owners):
        code = deepcopy(original)
        calendar = native.Calendar(original)
        (token,) = calendar.effects[52, "alu", ("+", 537, 850, 824)][0]
        edits, why = calendar.rehome({token: 1301})
        if why:
            raise ValueError(why)
        owners = owners.copy()
        for (t, e, i), slot in edits.items():
            owners[t, e, tuple(slot)] = owners.pop((t, e, tuple(code[t][e][i])))
            code[t][e][i] = slot
        early = 69, "load", ("vload", 425, 827)
        late = 74, "load", ("vload", 537, 821)
        moved, bad = check(code, late, early)
        if bad:
            raise ValueError("source operand changed")
        for old, new_t in ((early, 74), (late, 69)):
            owners[new_t, old[1], old[2]] = owners.pop(old)
        return moved, owners

    def later_pass(self, windows, epochs, demand):
        early = {x - 143 for r in self.layout.d3 for x in range(r, r + 3) if 143 <= x < 151}
        if early != {6, 7} or windows["tree", 143] != (61, 41):
            raise ValueError("unexpected mixed pack")
        if any(t <= epochs[70] for i in set(range(8)) - early for t in demand["tree", 143 + i]):
            raise ValueError("late field missed")
        self.early_lanes = early
        windows["tree", 143] = windows["tree", 143][0], epochs[70]

    def early_pass(self, body, injections, physical, solution):
        epochs, tape = producer.assemble_epochs(body, injections)
        late = solution["tree", 143]
        (slot,) = [s for kind, off, t, s in physical["store_inserts"] if (kind, off, t) == ("tree", 143, late)]
        early = epochs[37]
        if len(tape[early].get("store", ())) >= 2:
            raise ValueError("early store capacity")
        ref = native.Calendar(tape, 2048).effects[late, "store", tuple(slot)][1]
        # The assembled schedule shares its original-tick bundles with body.
        tape[early].setdefault("store", []).append(slot)
        actual = native.Calendar(tape, 2048).effects[early, "store", tuple(slot)][1]
        if actual[0] != ref[0] or any(actual[1][1][i] != ref[1][1][i] for i in self.early_lanes):
            raise ValueError("early demanded fields or address changed")

    def build(self, archive):
        original = native.read_pinned(archive / "native.kernel.json", native.KERNEL_SHA)["instrs"]
        _, ssa, body, extra, report = producer.build(archive, aligned=True, temporal=self)
        return original, ssa, body, extra, report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    args = cli.parse_args()
    n, code = build(
        args.archive,
        aligned=True,
        slim=TemporalRegion(),
        uniform_sink=True,
        interleaved=True,
        d9_groups=range(32),
        logical_only=True,
    )
    digest = sha256(json.dumps([n, code], separators=(",", ":")).encode()).hexdigest()
    if digest != "596db0bda422ece01f24a57fb5c2928cf9948ad5d4d64090ce145deb30531cf7":
        raise ValueError(f"unexpected logical reconstruction {digest}")
    print(digest)


if __name__ == "__main__":
    main()
