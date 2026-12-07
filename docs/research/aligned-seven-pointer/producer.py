"""Share the seven-field D5 pointer table with the D7 staging address computations."""

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
import argparse
import gzip
from hashlib import sha256
import json
import sys

import problem
from upstream.tests import frozen_problem
from scripts.inspect_schedule import slot_effects
from scripts.research.frame_provenance import Word, constant, bundle_effect, commit
from scripts.research.scratch_version_layout import ScratchLayout, _first_fit, _place, _remove

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scatter-packet-consumers"))
from replay import run, prove, schedule, wire


def require(test, message):
    if not test:
        raise ValueError(message)


def analyze_setup(tape, header, *, ticks=None, wordwise=False):
    slab = header + 2047
    hdr = [16, 2047, 256, 10, header, slab, slab + 256, slab + 512][:header]
    memory = [constant(v) for v in hdr] + [Word(origin=i) for i in range(header, slab + 512)]
    memory[slab : slab + 256] = [constant(0)] * 256
    scratch = [constant(0)] * problem.SCRATCH_SIZE
    values = {}
    stores = {}
    for t, bundle in enumerate(tape):
        effects = bundle_effect(bundle, scratch, memory, tick=t)
        for e, slots in bundle.items():
            for i, op in enumerate(slots):
                ref = t, e, i
                if op[0] == "vstore":
                    ptr = scratch[op[1]].const
                    if ptr is not None and ptr - slab in range(0, 512, 8):
                        stores.setdefault(ptr - slab, ref)
                writes, _ = slot_effects(e, op)
                if wordwise and writes:
                    for lane in range(writes[0][1]):
                        values[ref, lane] = effects.scratch_writes[writes[0][0] + lane].const
                elif len(writes) == 1 and writes[0][1] == 1:
                    values[ref] = effects.scratch_writes[op[1]].const
        commit(effects, scratch, memory)
        if (ticks is None and len(stores) == 64) or t + 1 == ticks:
            return values, stores
    if ticks is not None:
        return values, stores
    raise ValueError("Incomplete staged D7 table")


def translate(tape):
    code = deepcopy(tape)
    _, left = analyze_setup(code, 7)
    _, right = analyze_setup(code, 8)
    require(left == right, "ABI-dependent staging operations")
    for t, e, i in left.values():
        op = code[t][e][i]
        require(op[2] > 0, "unavailable shifted payload")
        op[2] -= 1
    adjustments = []
    for t, bundle in enumerate(code):
        for i, op in enumerate(bundle.get("load", ())):
            if op[0] == "const" and op[-1] in ((-1537) % 2**32, (-1535) % 2**32):
                adjustments.append([t, i, op[-1]])
                op[-1] -= 1
    require(len(adjustments) == 2, "unexpected R9 constant consumers")
    # Both the published and paired-field supply have the same affine root.
    root = code[19]["flow"][0]
    require(root[0] == "add_imm" and root[-1] in (-5, 3), "unexpected D5 pointer prefix")
    root[-1] += 1
    return code


def layout_uses(layout):
    refs = []
    consumers = defaultdict(list)
    wide = set()
    active = {}
    pending = {}
    last = None
    ordinals = Counter()
    for k, (t, e, op, operands) in enumerate(layout.slots):
        if t != last:
            active.update(pending)
            pending = {}
            last = t
        refs.append((t, e, ordinals[t, e]))
        ordinals[t, e] += 1
        writes, reads = slot_effects(e, op)
        for j, (base, width) in enumerate(reads, len(writes)):
            if width == 1:
                consumers[operands[j][1]].append((k, j))
            else:
                wide.update(active.get(x) for x in range(base, base + width))
        for base, width in writes:
            for lane in range(width):
                pending[base + lane] = operands[0][1] + lane
    return refs, consumers, wide


def extend(layout, locations, occupied, value, until):
    root = layout.root(value)
    component = layout.components[root]
    offset = layout.offsets[value]
    base = locations[root]
    extra = (1 << (until + 1)) - (1 << (layout.last_read[value] + 1))
    if component.spans[offset] & extra:
        return False
    _remove(occupied, component, base)
    component.spans[offset] |= extra
    target = _first_fit(component, occupied) if occupied[base + offset] & extra else base
    if target is None:
        blockers = [
            r
            for r, d in layout.components.items()
            if r != root and d.spans.get(base + offset - locations[r], 0) & extra
        ]
        for r in blockers:
            _remove(occupied, layout.components[r], locations[r])
        _place(occupied, component, base)
        moves = {}
        for r in blockers:
            target_base = _first_fit(layout.components[r], occupied)
            if target_base is None:
                break
            moves[r] = target_base
            _place(occupied, layout.components[r], target_base)
        _remove(occupied, component, base)
        if len(moves) == len(blockers):
            locations.update(moves)
            target = base
        else:
            for r, newbase in moves.items():
                _remove(occupied, layout.components[r], newbase)
            for r in blockers:
                _place(occupied, layout.components[r], locations[r])
    if target is None:
        component.spans[offset] ^= extra
        _place(occupied, component, base)
        return False
    _place(occupied, component, target)
    locations[root] = target
    layout.last_read[value] = until
    return True


def verify_reads(old, new, removed, constants):
    old_defs = {}
    new_defs = {}
    checked = changed = 0
    for t, (before, after) in enumerate(zip(old, new, strict=True)):
        old_writes = {}
        new_writes = {}
        for e, slots in before.items():
            ordinal = 0
            for i, op in enumerate(slots):
                ref = t, e, i
                writes, reads = slot_effects(e, op)
                for base, width in writes:
                    for lane in range(width):
                        old_writes[base + lane] = ref, lane
                if ref in removed:
                    continue
                other = after[e][ordinal]
                ordinal += 1
                require(op[0] == other[0], "changed instruction")
                new_out, new_in = slot_effects(e, other)
                if op[0] in ("add_imm", "const", "load_offset"):
                    require(op[-1] == other[-1], "changed immediate")
                for (base, width), (new_base, new_width) in zip(reads, new_in, strict=True):
                    require(width == new_width, "changed reader width")
                    for lane in range(width):
                        expected = old_defs.get(base + lane)
                        actual = new_defs.get(new_base + lane)
                        if expected != actual:
                            require(
                                expected is not None and actual is not None,
                                "changed an initial scratch source",
                            )
                            require(
                                expected[0] in removed and constants[expected] == constants[actual],
                                "changed a reaching value",
                            )
                            changed += 1
                        checked += 1
                for base, width in new_out:
                    for lane in range(width):
                        require(base + lane not in new_writes, "overlapping write")
                        new_writes[base + lane] = ref, lane
            require(ordinal == len(after[e]), "unexpected survivor count")
        old_defs.update(old_writes)
        new_defs.update(new_writes)
    return dict(checked_word_reads=checked, rerouted_equal_reads=changed)


def share(code):
    left, _ = analyze_setup(code, 7)
    right, _ = analyze_setup(code, 8)
    constants = {ref: (a, right[ref]) for ref, a in left.items() if a is not None and right.get(ref) == a + 1}
    layout = ScratchLayout(code, problem.SCRATCH_SIZE)
    refs, consumers, wide = layout_uses(layout)
    providers = {}
    candidates = {}
    for k, (t, e, _, operands) in enumerate(layout.slots):
        pair = constants.get(refs[k])
        if not pair:
            continue
        value = operands[0][1]
        if 19 <= t <= 35 and 2049 <= pair[0] <= 2558:
            providers[pair] = value
        elif t > 35 and e in ("alu", "flow") and value not in wide and pair in providers:
            candidates[k] = providers[pair]
    require(len(providers) == 128, "unexpected number of D5 address values")
    assigned = {r: c.origin for r, c in layout.components.items()}
    occupied = [0] * problem.SCRATCH_SIZE
    for r, c in layout.components.items():
        _place(occupied, c, assigned[r])
    dropped = set()
    for k, v in reversed(candidates.items()):
        old = layout.slots[k][3][0][1]
        uses = [(a, j) for a, j in consumers[old] if a not in dropped]
        until = max([layout.last_read[v]] + [2 * refs[a][0] for a, _ in uses])
        if not extend(layout, assigned, occupied, v, until):
            continue
        dropped.add(k)
        for a, j in uses:
            field, _, adjust = layout.slots[a][3][j]
            layout.slots[a][3][j] = field, v, adjust
    layout.slots = [x for k, x in enumerate(layout.slots) if k not in dropped]
    out = layout.lower(assigned)
    removed = {refs[k] for k in dropped}
    report = verify_reads(code, out, removed, {(ref, 0): value for ref, value in constants.items()})
    return out, dict(
        **report,
        providers=len(providers),
        candidates=len(candidates),
        removed=[dict(slot=ref, values=constants[ref]) for ref in sorted(removed)],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="serialized paired-field consumer derived from the same source")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    source_data = gzip.decompress((HERE.parent / "scatter-packet-consumers/tape.json.gz").read_bytes())
    require(
        sha256(source_data).hexdigest() == "5d448e93f7f17d718306ad38642379f8426ec5a4e604f9843feb0c66ee7d0b88",
        "unexpected source",
    )
    if args.input:
        source_data = args.input.read_bytes()
        if source_data.startswith(b"\x1f\x8b"):
            source_data = gzip.decompress(source_data)
    source = json.loads(source_data)
    _, original_sharing = share(source)
    translated = translate(source)
    out, receipt = share(translated)
    receipt["unaligned_control"] = {k: original_sharing[k] for k in ("candidates", "removed")}
    receipt["input_sha256"] = sha256(wire(json.loads(source_data))).hexdigest()
    if args.output:
        with args.output.open("xb") as stream:
            stream.write(gzip.compress(wire(out), mtime=0))
    for label, code in (("translated", translated), ("shared", out), ("compacted", schedule(out))):
        receipt[label] = dict(
            digest=sha256(wire(code)).hexdigest(),
            cycles=len(code),
            issues={e: sum(len(b.get(e, ())) for b in code) for e in problem.SLOT_LIMITS},
            frame=[prove(code, h) for h in (7, 8)],
            replay=[run(abi, code, seed) for abi in (problem, frozen_problem) for seed in (1, 67, 123, 9241)],
        )
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
