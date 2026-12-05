"""Replay named scratch word versions for the endpoint-biased D7 record readout."""

import argparse
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from scripts.inspect_schedule import slot_effects


def analyze(tape, ssa, private, details=False):
    events = {}
    by_tick = defaultdict(list)
    for t, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                key = t, engine, index
                writes, reads = slot_effects(engine, slot)
                events[key] = slot, writes, reads
                by_tick[t].append(key)
    # Include all LOAD pointers and all externally observable writes in the backward slice.
    live = set()
    needed = {}
    for t in reversed(range(len(tape))):
        killed, used = set(), set()
        for k in by_tick[t]:
            slot, writes, reads = events[k]
            lanes = set()
            for dest, width in writes:
                killed.update(range(dest, dest + width))
                lanes.update(i for i in range(width) if dest + i in live)
            consumed = []
            for base, sz in reads:
                if k[1] in ("load", "store") or slot[0] in ("//", "cdiv", "%"):
                    inds = range(sz)
                else:
                    inds = {0} if sz == 1 and lanes else lanes
                consumed.append([(i, base + i) for i in sorted(inds)])
                used.update(base + i for i in inds)
            needed[k] = consumed
        live = (live - killed) | used
    baseline = {}
    src = {}
    for t in range(len(tape)):
        writes = {}
        for k in by_tick[t]:
            src[k] = [[(i, a, baseline.get(a)) for i, a in reads] for reads in needed[k]]
            for d, n in events[k][1]:
                for lane in range(n):
                    if not (d + lane not in writes):
                        raise ValueError("verification failed: d + lane not in writes")
                    writes[d + lane] = k, lane
        baseline.update(writes)
    source = {r["id"]: r for r in ssa["ops"]}
    groups = defaultdict(list)
    for r in ssa["ssa_ops"]:
        if r["opcode"] == "vload" and r["source_info"]["round"] == 7 and r["source_info"]["phase"] == "tree_access":
            item = source[r["id"]]
            t = item["cycle"]
            sl = ["vload", item["writes"][0], item["reads"][0]]
            k = t, "load", tape[t]["load"].index(sl)
            groups[r["source_info"]["group"]].append(k)
    readers = defaultdict(list)
    for k, operands in src.items():
        for op, reads in enumerate(operands):
            for i, a, token in reads:
                if token:
                    readers[token[0]].append((k, op, i, a, token))
    shifts = {}
    placements = {}
    origin = {}
    redirections = {}
    banks = []
    for g, ks in sorted(groups.items()):
        if not (len(ks) == 8):
            raise ValueError("verification failed: len(ks) == 8")
        for parity in (0, 1):
            items = ks[parity::2]
            ds = [events[j][0][1] for j in items]
            if not (ds == [ds[0] + 2 * i for i in range(4)]):
                raise ValueError("verification failed: ds == [ds[0] + 2 * i for i in range(4)]")
            consumed = defaultdict(list)
            for item in items:
                for k, op, i, a, token in readers[item]:
                    consumed[k, op].append((i, a, token))
            end = max(k[0] for k, op in consumed)
            base = ds[0]
            if private is True or (isinstance(private, set) and g in private):
                bank = next((i for i, e in enumerate(banks) if e < items[0][0]), len(banks))
                if bank == len(banks):
                    banks.append(end)
                else:
                    banks[bank] = end
                base = 1406 + bank * 14
                if not (base + 7 < ssa["scratch_size"]):
                    raise ValueError("verification failed: base + 7 < ssa['scratch_size']")
            shift = base - ds[0]
            xors = {}
            for (k, op), uses in consumed.items():
                if any(tok[1] == 2 for _, a, tok in uses):
                    if not (len(uses) == 1 and events[k][0][0] == "^"):
                        raise ValueError("verification failed: len(uses) == 1 and events[k][0][0] == '^'")
                    _, a, (load, lane) = uses[0]
                    xors[load] = k
                    redirections[k, op] = shift - 3
                else:
                    if not (events[k][0][0] == "vselect"):
                        raise ValueError("verification failed: events[k][0][0] == 'vselect'")
                    if not (len(uses) == len(src[k][op])):
                        raise ValueError("verification failed: len(uses) == len(src[k][op])")
                    redirections[k, op] = shift
            if not (len(xors) == 4):
                raise ValueError("verification failed: len(xors) == 4")
            for j, rev in zip(items, reversed(items)):
                placements[j] = rev
                shifts[j] = shift
                origin[j] = g
                placements[xors[j]] = xors[rev]
                origin[xors[j]] = g
    target = defaultdict(list)
    for k in events:
        target[placements.get(k, k)[0]].append(k)
    if not (len(set(placements.values())) == len(placements)):
        raise ValueError("verification failed: len(set(placements.values())) == len(placements)")
    if not (set(placements) == set(placements.values())):
        raise ValueError("verification failed: set(placements) == set(placements.values())")
    for keys in target.values():
        keys.sort(key=lambda k: placements.get(k, k)[1:])
    scratch = {}
    bad = Counter()
    examples = {}
    responsible = Counter()
    patched = [defaultdict(list) for _ in tape]
    hooks = {}
    for t in range(len(tape)):
        writes = {}
        for k in target[t]:
            slot = list(events[k][0])
            if k in shifts:
                slot[1] += shifts[k] - 6
                hooks[t, slot[1]] = k
            for op in range(len(src[k])):
                if (k, op) in redirections:
                    slot[2 + op] += redirections[k, op]
            patched[t][k[1]].append(slot)
            for op, reads in enumerate(src[k]):
                for i, a, want in reads:
                    a += redirections.get((k, op), 0)
                    if scratch.get(a) != want:
                        key = "pointer" if k in shifts else "moved xor" if k in origin else "fixed " + k[1]
                        bad[key] += 1
                        got = scratch.get(a)
                        responsible[origin.get(got[0], -1) if got else -1] += 1
                        examples.setdefault(key, (t, k, a, want, scratch.get(a)))
            for d, n in events[k][1]:
                for lane in range(n):
                    a = d + lane
                    token = k, lane
                    if k in shifts:
                        a += shifts[k] - 6
                        token = k, {5: 2, 6: 0, 7: 1}.get(lane, 99)
                    if a in writes:
                        bad["concurrent write"] += 1
                        examples.setdefault("concurrent write", (t, a, k, writes[a]))
                    writes[a] = token
        scratch.update(writes)
    if not (
        all(
            {e: len(v) for e, v in old.items() if v} == {e: len(v) for e, v in new.items()}
            for old, new in zip(tape, patched)
        )
    ):
        raise ValueError(
            "verification failed: all(({e: len(v) for e, v in old.items() if v} == {e: len(v) for e, v in new.items()} for old, new in zip(tape, patched)))"
        )
    if details:
        if bad:
            raise ValueError(f"readout changes demanded scratch versions: {bad}")
        return [dict(bundle) for bundle in patched], hooks
    return {
        "groups": len(groups),
        "banks": len(banks),
        "bad": dict(bad),
        "responsible": dict(responsible),
        "examples": examples,
    }


def readout_patch(tape, ssa):
    """List (tick, engine, slot index, original slot, replacement slot) on the native source."""
    parts = [ssa.get(k) for k in ("ops", "ssa_ops", "scratch_size")]
    for data, expected in (
        (tape, "cfb6c2e08b918c64122935d0be3497cf0120ec9c7c4595d99d5c83ffa3a8dac5"),
        (parts, "dc1e77abc82a8ed6d7535bce46a7c3ada55d28e363b458255232d23b6f0219dd"),
    ):
        if sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != expected:
            raise ValueError("readout patch requires the original graded tape and SSA")
    patched, _ = analyze(tape, ssa, {29, 30, 31}, details=True)
    changes = [
        (t, e, i, slot, patched[t][e][i])
        for t, bundle in enumerate(tape)
        for e, slots in bundle.items()
        for i, slot in enumerate(slots)
        if slot != patched[t][e][i]
    ]
    if Counter(e for _, e, _, _, _ in changes) != {"load": 256, "alu": 256, "flow": 6}:
        raise ValueError("incorrect readout substitution counts")
    return changes


def apply_readout(target, patch):
    """Apply the changes to an independent tape in place, rejecting overlapping edits."""
    for t, e, i, before, _ in patch:
        if target[t][e][i] != before:
            raise ValueError(f"overlapping edit at {t}/{e}/{i}")
    for t, e, i, _, after in patch:
        target[t][e][i] = list(after)


def read_source(directory):
    result = []
    for name, digest in [
        (
            "native.kernel.json",
            "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213",
        ),
        (
            "native.ssa.json",
            "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b",
        ),
    ]:
        data = (Path(directory) / name).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError(f"unexpected {name} digest")
        result.append(json.loads(data))
    return result[0]["instrs"], result[1]


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("directory", type=Path)
    args = a.parse_args()
    t, s = read_source(args.directory)
    for label, private in [
        ("fixed", False),
        ("all_private", True),
        ("late_private", {29, 30, 31}),
    ]:
        print(json.dumps({"placement": label, **analyze(t, s, private)}))
