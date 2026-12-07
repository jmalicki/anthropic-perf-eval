"""Check relocated stage data and reaching stores on both supported header layouts."""

from collections import Counter, defaultdict

import problem
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import bundle_effect, commit, constant
from scripts.research.product_record_layout import Layout, measure
from study import initial_memory
from versions import VersionProgram

from consumer import WIDTH, old_row, p7_offset, payload_sources
from pure_replay import MUTABLE_TREE_WORDS


TAGGED_SOURCE_SHA256 = "52d69679aa1f8a8880f5a3314e2653810ba214aa5b16ecfc29ad46617d9cd732"
TAGGED_AUDIT_SHA256 = "58c1393ff35b96c0cd379e363dee607685972a6faee5998bd791cde5cf655870"


def checked_source_audit(source, audit):
    # The audited roles and the stock tape are part of the producer's fixed study input.
    # Hash parsed JSON to allow whitespace changes while preserving physical slot order.
    if instruction_digest(source) != TAGGED_SOURCE_SHA256:
        raise ValueError("tagged source tape differs from the pinned provenance")
    audit_sha256 = instruction_digest(audit)
    if audit_sha256 != TAGGED_AUDIT_SHA256:
        raise ValueError("tagged source audit differs from the pinned provenance")
    return audit[1], audit_sha256


def snapshots(source, requested, header):
    scratch = [constant(0)] * problem.SCRATCH_SIZE
    memory = initial_memory(header)
    captured = {}
    for tick, bundle in enumerate(source):
        for ref in requested.get(tick, ()):
            _, _, lane = ref
            op, _, src = bundle["store"][lane]
            assert op in ("store", "vstore")
            captured[ref] = scratch[src : src + (WIDTH if op == "vstore" else 1)]
        if len(captured) == sum(map(len, requested.values())):
            return captured
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    raise ValueError("missing original stage payload")


def observed_words(versions, forwarding, memory_roots):
    """Track live scratch words through RAM and back to their reaching stores."""
    live = set()
    for ref, op in reversed(versions.instructions.items()):
        reads = [arg.words for arg in op.operands if not arg.write]
        if op.engine == "store":
            address, payload = reads
            live.update(address)
            live.update(word for lane, word in enumerate(payload) if (ref, lane) in memory_roots)
        elif ref in forwarding:
            (address,) = reads
            live.update(address)
            for lane, sources in enumerate(forwarding[ref]):
                if op.word(1, lane) in live:
                    memory_roots.update(sources)
        elif reads:
            (out,) = [arg.words for arg in op.operands if arg.write]
            needed = tuple(word in live for word in out)
            if op.slot[0] in ("//", "cdiv", "%", "<<", ">>"):
                needed = (True,) * len(out)
            for arg in reads:
                if len(arg) == 1:
                    if any(needed):
                        live.update(arg)
                else:
                    live.update(word for word, need in zip(arg, needed, strict=True) if need)
    return live


def slot_ref(ref, engine, tape, opcode):
    if (
        not isinstance(ref, (list, tuple))
        or len(ref) != 3
        or type(ref[0]) is not int
        or ref[1] != engine
        or type(ref[2]) is not int
        or not 0 <= ref[0] < len(tape)
    ):
        raise ValueError(f"invalid {engine} reference in stage provenance")
    slots = tape[ref[0]].get(engine, ())
    if not 0 <= ref[2] < len(slots) or slots[ref[2]][0] != opcode:
        raise ValueError(f"stage provenance must name a physical {opcode}")
    return tuple(ref)


def checked_manifest(source, tape, proof, links):
    """Rebuild the expected record and audited reader set independently of the manifest."""
    layout = Layout(**proof["layout"])
    measure(layout, 3, 4)
    parents, children = layout.rows()
    records = parents | children
    saved, removed = payload_sources(source, records, 7)
    if payload_sources(source, records, 8) != (saved, removed):
        raise ValueError("source payload versions differ between ABIs")
    packs = proof.get("stages")
    if not isinstance(packs, list) or not packs or proof.get("stage_ready") != len(packs):
        raise ValueError("stage provenance is missing or incomplete")

    requests = defaultdict(set)
    stages = {}
    seen = set()
    for pack in packs:
        ref = slot_ref(pack["result"], "store", tape, "vstore")
        if ref in stages or not pack["rows"]:
            raise ValueError("stage manifest repeats a store or gives it no rows")
        stages[ref] = pack
        for row in pack["rows"]:
            bits = tuple(row["bits"])
            if bits in seen or bits not in records or row["relative_word"] != records[bits]:
                raise ValueError("stage manifest changes or repeats a layout row")
            seen.add(bits)
            declared = [(tuple(old), lane) for old, lane in row["old_payload_sources"]]
            expected = [saved[old_row(bits) + lane] for lane in range(3)]
            if declared != expected:
                raise ValueError("stage manifest changes an original reaching payload word")
            for old, _ in expected:
                requests[old[0]].add(old)
    if seen != records.keys():
        raise ValueError("stage manifest omits layout rows")

    audited = {slot_ref(old, "load", source, "vload"): role for _, old, role in links if role in ("d3", "d5")}
    if Counter(audited.values()) != {"d3": 64 * WIDTH, "d5": 32 * WIDTH}:
        raise ValueError("source audit does not cover all D3/D5 readers")
    d3d5 = {}
    mapped = set()
    for old, new, role in proof["retained"]:
        old = tuple(old)
        if old not in audited and role not in ("d3", "d5"):
            continue
        ref = slot_ref(new, "load", tape, "vload")
        if audited.get(old) != role or old in mapped or ref in d3d5:
            raise ValueError("stage manifest changes an audited D3/D5 reader")
        mapped.add(old)
        d3d5[ref] = role
    if mapped != audited.keys():
        raise ValueError("stage manifest omits audited readers")
    return requests, stages, d3d5


def verify_stage(source, tape, proof, links):
    if not __debug__:
        raise ValueError("stage verification requires Python assertions")
    requests, stages, d3d5 = checked_manifest(source, tape, proof, links)
    versions = VersionProgram(tape, problem.SCRATCH_SIZE)
    checked = {}
    for header in (7, 8):
        original = snapshots(source, requests, header)
        scratch = [constant(0)] * problem.SCRATCH_SIZE
        initial = initial_memory(header)
        memory = initial.copy()
        indices = header + 2047
        protected_tree = header + MUTABLE_TREE_WORDS
        stage_footprint = {indices + pack["relative_word"] + lane for pack in stages.values() for lane in range(WIDTH)}
        rows = {}
        written = {}
        forwarding = {}
        memory_roots = set()
        counts = Counter()
        for ref, pack in stages.items():
            for row in pack["rows"]:
                bits = tuple(row["bits"])
                at = indices + row["relative_word"]
                values = tuple(original[tuple(old)][lane] for old, lane in row["old_payload_sources"])
                assert all(value.origin is not None or value.const is not None for value in values)
                if len(bits) == 5:
                    values += (constant(header + p7_offset(bits, 0)),)
                assert at not in rows
                rows[at] = ref, values
        for tick, bundle in enumerate(tape):
            for issue, slot in enumerate(bundle.get("load", ())):
                ref = tick, "load", issue
                if slot[0] == "const":
                    continue
                assert slot[0] in ("load", "vload")
                possible = scratch[slot[2]].values
                assert possible
                read_width = WIDTH if slot[0] == "vload" else 1
                forwarding[ref] = tuple(
                    {written[at + lane] for at in possible if at + lane in written} for lane in range(read_width)
                )
                if ref not in d3d5:
                    assert all(stage_footprint.isdisjoint(range(at, at + read_width)) for at in possible)
                    continue
                assert read_width == WIDTH
                width = 3 if d3d5[ref] == "d3" else 4
                for at in possible:
                    owner, values = rows[at]
                    assert len(values) == width
                    assert tuple(memory[at : at + width]) == values
                    assert all(written[at + lane][0] == owner for lane in range(width))
                    counts["field_reads"] += width
            for issue, slot in enumerate(bundle.get("store", ())):
                ref = tick, "store", issue
                if ref not in stages:
                    continue
                op, pointer, src = slot
                start = indices + stages[ref]["relative_word"]
                assert op == "vstore" and scratch[pointer].const == start
                assert indices <= start <= indices + 256 - WIDTH
                for row in stages[ref]["rows"]:
                    at = indices + row["relative_word"]
                    _, values = rows[at]
                    lane = at - start
                    assert 0 <= lane <= WIDTH - len(values)
                    assert tuple(scratch[src + lane : src + lane + len(values)]) == values
                    counts["supplied_fields"] += len(values)
            effect = bundle_effect(bundle, scratch, memory, tick=tick)
            for issue, (op, pointer, _) in enumerate(bundle.get("store", ())):
                width = WIDTH if op == "vstore" else 1
                at = scratch[pointer].const
                assert at is not None
                ref = tick, "store", issue
                for lane in range(width):
                    written[at + lane] = ref, lane
                    word = at + lane
                    if word < header or protected_tree <= word < indices or word >= indices + 256:
                        memory_roots.add((ref, lane))
            commit(effect, scratch, memory)
        live = observed_words(versions, forwarding, memory_roots)
        for ref, kind in d3d5.items():
            width = 3 if kind == "d3" else 4
            if any(versions.instructions[ref].word(1, lane) in live for lane in range(width, WIDTH)):
                raise ValueError(f"stage padding reaches a physical observer from {ref} on ABI {header}")
        if memory[:header] != initial[:header] or memory[protected_tree:indices] != initial[protected_tree:indices]:
            raise ValueError(f"stage tape changes the protected memory frame on ABI {header}")
        assert counts["supplied_fields"] == 152
        checked[header] = dict(counts)
    return checked
