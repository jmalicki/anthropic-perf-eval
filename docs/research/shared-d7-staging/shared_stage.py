"""Relocate the audited D7 staging slab to one address shared by both headers."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dual16-anchor-retirement"))
import closure as base
from measure import report
from replay import problem, frozen_problem
from scripts.inspect_schedule import slot_effects
from verify_suppliers import check

g = base.graph
HEIGHT, BATCH, ROUNDS = 10, 256, 16
NODES = (1 << (HEIGHT + 1)) - 1
WIDTH = problem.VLEN
TAIL = 2 * BATCH - WIDTH
layouts = {}
for model in (frozen_problem, problem):
    image = model.build_mem_image(model.Tree(HEIGHT, [0] * NODES), model.Input([0] * BATCH, [0] * BATCH, ROUNDS))
    layouts[image[4]] = (model, image[5], image[6], image[6] + image[2])
anchor = min(row[1] for row in layouts.values())
profiles = [(h, base.sym(h)) for h in layouts]
assert len(layouts) == 2 and all(v[3] - v[1] == 2 * BATCH for v in layouts.values())

stage_sets = []
for header, profile in profiles:
    expected = layouts[header][1]
    stage = {}
    for ref, vals in profile.items():
        if ref[1] == "store" and g.slots[ref][0] == "vstore" and len(vals) == 1:
            offset = next(iter(vals)) - expected
            if offset in range(0, 2 * BATCH, WIDTH):
                stage.setdefault(offset, ref)
    assert len(stage) == 2 * BATCH // WIDTH
    stage_sets.append(stage)
assert stage_sets[0] == stage_sets[1]
stages = stage_sets[0]
producers = {offset: g.source(g.slots[ref][1], ref[0]) for offset, ref in stages.items()}
assert len(set(producers.values())) == 2 * BATCH // WIDTH
assert all(addrs[producers[0]] == {5} for _, addrs in profiles)
assert g.slots[producers[0]][0] == "load" and all(g.slots[r][0] == "+" for o, r in producers.items() if o)

# Check the dead first word and the one following the seven relocated stores.
demand = base.load_demand(base.tape)
for _, addresses in profiles:
    for (load, lane), sources in base.versions(addresses)[0].items():
        if sources & {(stages[0], 0), (stages[8], 0)}:
            assert not (demand[load[0], g.write[load][0]] & (1 << lane))

old_dynamic = producers[TAIL]
external = {
    r
    for r in g.uses[old_dynamic]
    if (r[1] == "load" or (r[1] == "store" and r != stages[TAIL] and g.slots[r][1] == g.write[old_dynamic][0]))
}
assert len(external) == 2 and {r[1] for r in external} == {"load", "store"}
idx_producers = set(producers.values())
for offset, root in producers.items():
    for use in g.uses[root] - idx_producers - set(stages.values()) - external:
        slot = g.slots[use]
        (word,) = g.write[root]
        if use[1] == "store":
            assert slot[0] == "vstore" and slot[2] <= word < slot[2] + 8 and slot[1] != word
        else:
            assert slot[0] == "vselect" and not g.edges[slot[1] + word - slot[4], use]

# The four uniform leaves of the existing R9 bias tree raise their values by
# the layout-dependent difference between the original and common bases.
outer = {user for ref in base.replaced for user in g.uses[ref] if user[1] == "valu" and g.slots[user][0] == "+"}
assert len(outer) == 32
inner = set()
for ref in outer:
    _, _, a, b = g.slots[ref]
    other = next(reg for reg in (a, b) if g.version(ref, reg) not in base.replaced)
    leaf = g.version(ref, other)
    assert g.slots[leaf][0] == "vselect"
    inner.update(g.version(leaf, reg) for reg in g.slots[leaf][3:])
assert len(inner) == 64
broadcasts = {g.version(ref, reg) for ref in inner for reg in g.slots[ref][3:]}
assert len(broadcasts) == 4
literals = []
for ref in sorted(broadcasts):
    assert g.uses[ref] <= inner and g.slots[ref][0] == "vbroadcast"
    src = g.source(g.slots[ref][-1], ref[0])
    assert g.uses[src] == {ref} and g.slots[src][0] == "const"
    literals.append(src)

(spare,) = [
    word
    for word in range(1536)
    if not g.writers[word] and all(ref[0] <= producers[0][0] for ref in g.edges[word, None])
]
first = stages[0]
first_slot = g.slots[first]
# Use an otherwise dead scratch word for the first shifted write. The temporary
# is written in a dedicated immediately preceding bundle.
occupied = {
    w
    for ref in g.slots
    if ref[0] == first[0]
    for ranges in slot_effects(ref[1], g.slots[ref])
    for w in (q + i for q, n in ranges for i in range(n))
}
edge = next(
    w
    for w in range(1536)
    if w not in occupied and w != spare and not any(r[0] >= first[0] for r in g.edges[w, g.source(w, first[0])])
)

_, executable, oracle = report(profiles)


def build(keep, relay_count=0, alu_count=0):
    patches = {}
    remove = idx_producers - {producers[0]}
    remove.update(literals)
    before = defaultdict(list)
    after = defaultdict(list)
    stage_ops = defaultdict(list)
    offsets = {ref: offset for offset, ref in producers.items()}
    relays = {}
    for offset, ref in sorted(producers.items(), key=lambda item: item[1]):
        if not offset:
            continue
        for reg in g.slots[ref][2:]:
            pred = g.source(reg, ref[0])
            if pred in offsets and not any(writer[0] == ref[0] for writer in g.writers[reg]):
                relays[offset] = ["add_imm", g.write[ref][0], reg, offset - offsets[pred]]
                break
    if not 0 <= relay_count <= len(relays):
        raise ValueError(f"expected at most {len(relays)} relative relays")
    chosen = set(list(relays)[:relay_count])
    scalar_adds = {
        offset: g.slots[ref]
        for offset, ref in sorted(producers.items())
        if offset and offset not in chosen and any(g.source(reg, ref[0]) in offsets for reg in g.slots[ref][2:])
    }
    assert len(scalar_adds) >= alu_count
    use_alu = set(list(scalar_adds)[:alu_count])
    producer = g.write[producers[0]][0]
    # The original dynamic header load seeds four rebased R9 leaves and the
    # shared initial/final Values address. Preserve all five FLOW charges.
    for ref in literals:
        _, dst, word = g.slots[ref]
        delta = ((word - anchor + (1 << 31)) % (1 << 32)) - (1 << 31)
        after[producers[0][0]].append({"flow": [["add_imm", dst, producer, delta]]})
    after[producers[0][0]].append({"flow": [["add_imm", spare, producer, TAIL]]})
    after[producers[0][0]].append({"load": [["const", producer, anchor]]})
    for offset, ref in producers.items():
        if offset in chosen:
            stage_ops[ref[0]].append(("flow", relays[offset]))
        elif offset in use_alu:
            patches[ref] = scalar_adds[offset]
            remove.remove(ref)
        elif offset:
            stage_ops[ref[0]].append(("load", ["const", g.write[ref][0], anchor + offset]))
    for ref in external:
        new = list(g.slots[ref])
        new[-1 if ref[1] == "load" else 1] = spare
        patches[ref] = new
    before[first[0]].append({"load": [["const", edge, anchor + 1]]})
    patches[first] = ["vstore", edge, first_slot[2] + 1]
    result = []
    old_to_new = {}
    for t, src in enumerate(base.tape):
        result.extend(before[t])
        old_to_new[t] = len(result)
        bundle = {
            eng: [
                patches.get(ref, op) for i, op in enumerate(ops) if (ref := (t, eng, i)) in keep and ref not in remove
            ]
            for eng, ops in src.items()
        }
        spill = []
        for eng, op in stage_ops[t]:
            if len(bundle.get(eng, ())) < problem.SLOT_LIMITS[eng]:
                bundle.setdefault(eng, []).append(op)
            else:
                dest = next((b for b in spill if len(b.get(eng, ())) < problem.SLOT_LIMITS[eng]), None)
                if dest is None:
                    dest = {}
                    spill.append(dest)
                dest.setdefault(eng, []).append(op)
        result.append(bundle)
        result.extend(after[t])
        result.extend(spill)
    assert all(len(ops) <= problem.SLOT_LIMITS[e] for bundle in result for e, ops in bundle.items())
    return result, old_to_new


def samples(code, dates, use_oracle):
    rows = []
    old = base.tape
    for header, (model, oldI, values, end) in layouts.items():
        for seed in (1, 67, 123, 9241):
            r = random.Random(seed)
            tree = model.Tree(HEIGHT, [r.randrange(1 << 30) for _ in range(NODES)])
            inp = model.Input([0] * BATCH, [r.randrange(1 << 30) for _ in range(BATCH)], ROUNDS)
            memory = model.build_mem_image(tree, inp)
            ref = list(model.reference_kernel2(memory[:]))[-1]
            extra = len(memory)
            injected = {}
            by_tick = {site[0]: site for site in base.replaced}
            if use_oracle:

                class Source(model.Machine):
                    def step(self, b, core):
                        t = self.pc_count if hasattr(self, "pc_count") else 0
                        self.pc_count = t + 1
                        super().step(b, core)
                        if t in by_tick:
                            site = by_tick[t]
                            injected[dates[t]] = [
                                (i, (core.scratch[i] + anchor - oldI) & 0xFFFFFFFF) for i in g.write[site]
                            ]

                s = Source(memory[:], old, model.DebugInfo({}))
                s.enable_pause = s.enable_debug = False
                s.run()

            class Check(model.Machine):
                def step(self, b, core):
                    t = self.pc_count if hasattr(self, "pc_count") else 0
                    self.pc_count = t + 1
                    super().step(b, core)
                    for i, v in injected.get(t, ()):
                        core.scratch[i] = v

            out = Check(memory[:], code, model.DebugInfo({}))
            out.enable_pause = out.enable_debug = False
            out.run()
            result = {
                "header": header,
                "seed": seed,
                "cycles": out.cycle,
                "values": sum(a != b for a, b in zip(out.mem[values:end], ref[values:end])),
                "frame": sum(a != b for a, b in zip(out.mem[:oldI], memory[:oldI]))
                + sum(a != b for a, b in zip(out.mem[end:], memory[end:])),
            }
            if result["values"] or result["frame"]:
                raise AssertionError(result)
            rows.append(result)
    return rows


def fixed_literal_slots(keep):
    """Maximum matching for the 63 plain literals with other issue dates held."""
    retained = keep - (idx_producers - {producers[0]}) - set(literals)
    occupied = Counter(ref[0] for ref in retained if ref[1] == "load")
    available = {}
    latest = 0
    for offset, ref in producers.items():
        if not offset:
            continue
        (dest,) = g.write[ref]
        preceding = g.source(dest, ref[0])
        prior_end = max((use[0] for use in g.edges[dest, preceding] if use in retained), default=0)
        lower = max(prior_end, preceding[0] + 1 if preceding else 0)
        upper = min(use[0] for use in g.edges[dest, ref] if use in retained and use not in external) - 1
        latest = max(latest, upper)
        available[offset] = [
            (date, slot)
            for date in range(lower, upper + 1)
            if not any(writer[0] == date and writer in retained for writer in g.writers[dest])
            for slot in range(problem.SLOT_LIMITS["load"] - occupied[date])
        ]
    assigned = {}

    def augment(offset, seen):
        for slot in available[offset]:
            if slot in seen:
                continue
            seen.add(slot)
            if slot not in assigned or augment(assigned[slot], seen):
                assigned[slot] = offset
                return True
        return False

    for offset in available:
        augment(offset, set())
    return {"placed": len(assigned), "required": len(available), "latest": latest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-executable", type=Path)
    parser.add_argument("--write-balanced", type=Path)
    args = parser.parse_args()
    for name, keep in (("executable", executable), ("oracle", oracle)):
        print(json.dumps({"arm": name, "literal_matching": fixed_literal_slots(keep)}), flush=True)
        forms = [(0, 0), (32, 0)]
        if name == "executable":
            forms.append((4, 56))
        for relays, scalar_adds in forms:
            tape, dates = build(keep, relays, scalar_adds)
            counts = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
            results = samples(tape, dates, name == "oracle")
            provenance = (
                check(base, base.tape, tape, dates, profiles, {h: anchor - layouts[h][1] for h in layouts})
                if name == "executable"
                else None
            )
            tape_bytes = json.dumps(tape, separators=(",", ":")).encode()
            print(
                json.dumps(
                    {
                        "arm": name,
                        "stage_producers": {"flow": relays, "alu": scalar_adds, "load": 63 - relays - scalar_adds},
                        "issues": dict(counts),
                        "lanes": counts["alu"] + WIDTH * counts["valu"],
                        "tape_sha256": sha256(tape_bytes).hexdigest(),
                        "replay": results,
                        "provenance": provenance,
                    }
                ),
                flush=True,
            )
            output = args.write_executable if relays == 0 else args.write_balanced if scalar_adds else None
            if name == "executable" and output:
                with output.open("xb") as out:
                    out.write(tape_bytes)


if __name__ == "__main__":
    main()
