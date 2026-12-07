"""Compose the five sparse setup splats with shared D7 staging and its R7 cut."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import shared_stage as s
from scripts.research.affine_select_repack import issue, phased_slots
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, verify_reference
from scripts.research.frame_provenance import Word
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verify_suppliers import check


def compose(keep, relay_count, alu_count):
    code, dates = s.build(keep, relay_count, alu_count)
    for tick, dest in ((40, 233), (40, 241), (45, 321), (45, 257), (46, 447)):
        [original] = [op for op in s.base.tape[tick]["valu"] if op[:2] == ["vbroadcast", dest]]
        code[dates[tick]]["valu"].remove(original)
    for tick, new in (
        (41, ["select", 689, 792, 324, 259]),
        (46, ["select", 462, 792, 258, 257]),
    ):
        [original] = [op for op in s.base.tape[tick]["flow"] if op[0] == "vselect" and op[1] <= new[1] < op[1] + 8]
        flow = code[dates[tick]]["flow"]
        flow[flow.index(original)] = new

    cut = dates[46] + 1
    code.insert(cut, {"flow": [["select", 458, 788, 258, 257]], "alu": [["|", 454, 425, 425]]})
    dates = {t: d + (d >= cut) for t, d in dates.items()}
    assert all(len(ops) <= s.problem.SLOT_LIMITS[e] for b in code for e, ops in b.items())
    return code, dates


def proved_with_r7_outputs(dates, translations):
    """Enumerate each exact source output's possible addresses at the cut."""
    root_dates = {root[0] + 1: root for root in s.base.replaced}

    def prove(code, header, observe):
        translated = {}
        shift = translations[header]

        def record(t, scratch, memory):
            if t in root_dates:
                root = root_dates[t]
                values = {}
                for word in s.g.write[root]:
                    original = scratch[word].values
                    assert original
                    values[word] = Word(frozenset(a + shift for a in original))
                translated[dates[root[0]] + 1] = values

        s.base.prove(s.base.tape, header, observe=record)
        assert len(translated) == len(root_dates) == 32

        def inject(t, scratch, memory):
            for word, value in translated.get(t, {}).items():
                scratch[word] = value
            observe(t, scratch, memory)

        return s.base.prove(code, header, observe=inject)

    return prove


def verify_conditional_memory(code, dates, reference, reference_dates, meta):
    root_writes = {ref[0]: s.g.write[ref] for ref in s.base.replaced}

    def bundles(tape):
        ops = checked_ops(dict(meta, instrs=tape))
        return dict(phased_slots(ops, [op.cycle for op in ops]))

    source_bundles, target_bundles = bundles(reference), bundles(code)
    reference_roots = {reference_dates[t]: t for t in root_writes}
    rows = []
    for layout in checked_layouts(meta):
        terms = AliasTerms()
        source_memory = _WrittenMemory(terms, layout.header())
        source_scratch = [terms.const(0)] * s.problem.SCRATCH_SIZE
        injected = {}
        for tick, slots in source_bundles.items():
            issue(terms, source_memory, source_scratch, slots)
            if tick in reference_roots:
                root = reference_roots[tick]
                injected[dates[root]] = {word: source_scratch[word] for word in root_writes[root]}
        assert len(injected) == 32

        target_memory = _WrittenMemory(terms, layout.header())
        target_scratch = [terms.const(0)] * s.problem.SCRATCH_SIZE
        for tick in range(len(code)):
            issue(terms, target_memory, target_scratch, target_bundles.get(tick, ()))
            for word, value in injected.get(tick, {}).items():
                target_scratch[word] = value
        addresses = source_memory.written | target_memory.written
        differences = [
            addr for addr in addresses if source_memory.load(terms.const(addr)) != target_memory.load(terms.const(addr))
        ]
        assert not differences, (layout.forest_p, differences[:8])
        rows.append({"header": layout.forest_p, "written_union_words": len(addresses), "r7_vectors": len(injected)})
    return rows


def run(out=None):
    translations = {h: s.anchor - s.layouts[h][1] for h in s.layouts}
    meta = {"batch_size": s.BATCH, "forest_height": s.HEIGHT, "rounds": s.ROUNDS}
    for name, keep, relays, adds, external in (
        ("literal", s.executable, 0, 0, False),
        ("relative", s.executable, 32, 0, False),
        ("balanced", s.executable, 3, 57, False),
        ("free_r7_literal", s.oracle, 0, 0, True),
        ("free_r7_relative", s.oracle, 32, 0, True),
    ):
        code, dates = compose(keep, relays, adds)
        counts = Counter(engine for b in code for engine, ops in b.items() for _ in ops)
        replays = s.samples(code, dates, external)
        reference, reference_dates = s.build(s.executable, relays, adds)
        conditional = None
        if external:
            proof = proved_with_r7_outputs(dates, translations)
            conditional = verify_conditional_memory(code, dates, reference, reference_dates, meta)
        else:
            proof = None
            verify_reference(dict(meta, instrs=code), dict(meta, instrs=reference))
        provenance = check(s.base, s.base.tape, code, dates, s.profiles, translations, prove_changed=proof)
        packed = json.dumps(code, separators=(",", ":")).encode()
        print(
            json.dumps(
                {
                    "arm": name,
                    "issues": dict(counts),
                    "lanes": counts["alu"] + s.WIDTH * counts["valu"],
                    "tape_sha256": sha256(packed).hexdigest(),
                    "symbolic_memory_equality_to_matched_shared_staging": not external,
                    "conditional_memory_equality": conditional,
                    "replay": replays,
                    "provenance": provenance,
                }
            ),
            flush=True,
        )
        if out and name == "balanced":
            with out.open("xb") as dest:
                dest.write(packed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-balanced", type=Path)
    run(parser.parse_args().write_balanced)
