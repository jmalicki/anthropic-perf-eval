"""Check relocated stage data and reaching stores on both supported header layouts."""

from collections import Counter, defaultdict

import problem
from scripts.research.frame_provenance import bundle_effect, commit, constant
from study import initial_memory
from versions import VersionProgram

from consumer import WIDTH, p7_offset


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


def verify_stage(source, tape, proof):
    requests = defaultdict(set)
    stages = {}
    for pack in proof["stages"]:
        stages[tuple(pack["result"])] = pack
        for row in pack["rows"]:
            for ref, _ in row["old_payload_sources"]:
                requests[ref[0]].add(tuple(ref))
    d3d5 = {tuple(new): kind for _, new, kind in proof["retained"] if kind in ("d3", "d5")}
    versions = VersionProgram(tape, problem.SCRATCH_SIZE)
    checked = {}
    for header in (7, 8):
        original = snapshots(source, requests, header)
        scratch = [constant(0)] * problem.SCRATCH_SIZE
        memory = initial_memory(header)
        indices = header + 2047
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
                    if at + lane < header or at + lane >= indices + 256:
                        memory_roots.add((ref, lane))
            commit(effect, scratch, memory)
        live = observed_words(versions, forwarding, memory_roots)
        for ref, kind in d3d5.items():
            width = 3 if kind == "d3" else 4
            assert all(versions.instructions[ref].word(1, lane) not in live for lane in range(width, WIDTH))
        assert counts["supplied_fields"] == 152
        checked[header] = dict(counts)
    return checked
