"""Audit eager six-word terminal sibling packets on the five-field native carrier."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path

from five_fields import ARMS, build, five
from frame import prove
from compact import schedule
from replay import wire
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_version_layout import ScratchLayout

PIN = "7a6c238e2e1a54de30ae29bcaad7166a1e55de4c43e325844e010daef5271fc0"


def source(args):
    if args.tape:
        raw = gzip.decompress(args.tape.read_bytes())
    else:
        groups, dual = ARMS["dual16"]
        code, _ = build(
            args.archive,
            aligned=True,
            slim=five,
            stream_anchor=True,
            interleaved=True,
            d9_groups=range(32),
            two_anchor_groups=groups,
            dual_reload=dual,
        )
        raw = wire(schedule(code))
    if sha256(raw).hexdigest() != PIN:
        raise ValueError("five-field source digest")
    return json.loads(raw)


def load_classes(code, h):
    groups = {}
    other = set()

    def inspect(t, b, scratch):
        for i, sl in enumerate(b.get("load", ())):
            if sl[0] == "const":
                continue
            if sl[0] not in ("load", "vload"):
                raise ValueError("unsupported native read")
            addresses = scratch[sl[2]].values
            if not addresses:
                raise ValueError("unproved read address")
            lo, hi = min(addresses) - h, max(addresses) - h
            if sl[0] == "vload" and 504 <= lo <= hi <= 1015:
                groups[t, i] = "parent"
            elif sl[0] == "vload" and 1016 <= lo <= hi <= 2039:
                groups[t, i] = "leaf"
            else:
                for a in addresses:
                    other.update(w for w in range(a - h, a - h + (8 if sl[0] == "vload" else 1)) if 511 <= w <= 2046)

    events = []
    prove(code, h, events, before_bundle=inspect)
    if any(511 <= a - h <= 2046 for _, writes in events for a in writes):
        raise ValueError("original STORE touches the proposed eager table")
    return groups, other


def boundary(code, groups):
    layout = ScratchLayout(code, 1536)
    cut = min(t for (t, _), stage in groups.items() if stage == "parent")
    active = list(range(1536))
    at_cut = None
    uses = defaultdict(list)
    definitions = {}
    for tick, ops in groupby(layout.slots, key=lambda x: x[0]):
        if tick == cut:
            at_cut = tuple(active)
        pending = []
        for _, engine, sl, operands in ops:
            w, r = slot_effects(engine, sl)
            for a, n in r:
                for v in active[a : a + n]:
                    uses[v].append((tick, engine, sl[0], id(sl)))
            for (a, n), (_, v, _) in zip(w, operands):
                pending.append((a, n, v))
                for k in range(n):
                    definitions[v + k] = sl
        for a, n, v in pending:
            active[a : a + n] = range(v, v + n)
    leaves = {id(code[t]["load"][i]) for (t, i), role in groups.items() if role == "leaf"}
    terminal = {}
    for v, reads in uses.items():
        if any(i in leaves for _, _, _, i in reads):
            op = definitions[v]
            terminal[id(op)] = op[0]
    if Counter(terminal.values()) != {"multiply_add": 32}:
        raise ValueError("terminal source producers")
    keep_loads = {id(sl) for t, b in enumerate(code) for i, sl in enumerate(b.get("load", ())) if (t, i) not in groups}

    def kept(e, op, i):
        return (
            e == "store" or i in keep_loads or op in ("^", "<<", ">>") or (op == "multiply_add" and i not in terminal)
        )

    owned = sum(any(t >= cut and kept(e, op, i) for t, e, op, i in uses[v]) for v in at_cut)
    if any(v < 1536 and any(t >= cut and kept(e, op, i) for t, e, op, i in uses[v]) for v in at_cut):
        raise ValueError("uninitialized versions counted at the boundary")
    return cut, owned


def permutation():
    # Each output lists the two original adjacent words that it consumes.
    return [old for g in range(256) for old in (256 + 2 * g, 257 + 2 * g, g)]


def whole_blocks():
    # Optimize over the relaxed census of child blocks with zero, one or two parent neighbors.
    # The 64 parent blocks contribute at most 128 adjacent sides. An uncovered byte
    # at the far end of a singly adjacent child block cannot reach the parent.
    bounds = [8 * zero + one for zero in range(129) for one in range(129 - zero) if one + 2 * (128 - zero - one) <= 128]
    missing = []
    for p in range(512):
        block, lane = divmod(p, 8)
        parent = 24 * block + 8 + lane
        for bit in (0, 1):
            raw = 2 * lane + bit
            child = 24 * block + raw + (8 if raw >= 8 else 0)
            if abs(parent - child) >= 8:
                missing.append((p, bit))
    if len(missing) != min(bounds):
        raise ValueError("whole-block bound and construction disagree")
    return {"unreachable_child_words": len(missing), "affected_parents_in_construction": len({p for p, _ in missing})}


def audit(code):
    groups, other = load_classes(code, 7)
    if (groups, other) != load_classes(code, 8) or Counter(groups.values()) != {"parent": 256, "leaf": 256}:
        raise ValueError("unequal header-relative source")
    cut, owned = boundary(code, groups)
    pairs = permutation()
    if sorted(pairs) != list(range(768)) or any(old == new for new, old in enumerate(pairs)):
        raise ValueError("permutation")
    for j in range(512):
        record = 2 * (j // 2) * 3
        start = 511 + record
        if start + 7 >= 2047 + 512:
            raise ValueError("record overrun")
        for b in range(2):
            terms = [(4 + j % 2, 511 + j), (2 * (j % 2) + b, 1023 + 2 * j + b)]
            for port, want in terms:
                word = record + port
                actual = 511 + 2 * pairs[word // 2] + word % 2
                if want != actual:
                    raise ValueError("source heap word mismatch")
    words = len(pairs) * 2
    scratch = 1536 - owned
    setup = (words - len(other) + 7) // 8
    restore = (words - scratch - 8 - len(other) + 7) // 8
    loads = sum(len(b.get("load", ())) for b in code)
    return {
        "source": PIN,
        "intact_blocks": whole_blocks(),
        # With m moved leaves at least g parents have an unmoved child. All g
        # parents need a vacated home near the original leaf interval.
        "arbitrary_one_copy_move_floor": min(m + (512 - m // 2) for m in range(1025) if 512 - m // 2 <= m + 14),
        "cut": cut,
        "owned": owned,
        "scratch_for_backups": scratch,
        "native_loads": loads,
        "roles": dict(Counter(groups.values())),
        "other_deep_word_offsets": sorted(other),
        "changed_words": words,
        "native_stores": sum(len(b.get("store", ())) for b in code),
        "whole_program_store_min": sum(len(b.get("store", ())) for b in code) + 2 * ((words + 7) // 8),
        "setup_min": setup,
        "restore_min": restore,
        "whole_program_load_min": loads - len(groups) + 256 + setup + restore,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    src = cli.add_mutually_exclusive_group(required=True)
    src.add_argument("--archive", type=Path)
    src.add_argument("--tape", type=Path)
    print(json.dumps(audit(source(cli.parse_args())), sort_keys=True))
