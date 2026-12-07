"""Issue independent common-slab address definitions in startup holes."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import sparse_splats as sparse
from scripts.inspect_schedule import slot_effects
from scripts.research.constant_issue_repair import verify_reference

s = sparse.s
ZERO = 649
TARGETS = (8, 16, 32)
META = {"batch_size": s.BATCH, "forest_height": s.HEIGHT, "rounds": s.ROUNDS}


def before_first_write(offset, retained):
    """The original first writer supplies both the D5 field and D7 store."""
    ref = s.producers[offset]
    (word,) = s.g.write[ref]
    assert s.g.writers[word][0] == ref
    assert not any(reader in retained and reader[0] <= ref[0] for reader in s.g.edges[word, None])
    return word, ref


def relocate(*, independent):
    relays = 0 if independent else 3
    code, dates = sparse.compose(s.executable, relays, 60 - relays)
    # The initial-zero carrier remains unwritten across the early startup.
    assert not any(writer[0] <= 12 for writer in s.g.writers[ZERO])
    details = []
    source_ticks = set(dates.values())
    for offset, slot_tick in zip(TARGETS, (0, 1, 3), strict=True):
        dest, ref = before_first_write(offset, s.executable)
        assert not code[slot_tick].get("flow") and slot_tick < dates[ref[0]]
        if not independent:
            (relative,) = [
                op
                for bundle in code[dates[ref[0]] : dates[ref[0] + 1]]
                for op in bundle.get("flow", ())
                if op[:2] == ["add_imm", dest]
            ]
            required = s.g.source(relative[2], ref[0])
            assert required and required[0] >= 13
            continue
        code[dates[ref[0]]]["alu"].remove(s.g.slots[ref])
        code[slot_tick]["flow"] = [["add_imm", dest, ZERO, s.anchor + offset]]
        details.append({"offset": offset, "source": ref, "destination": dest, "engine": "flow", "tick": slot_tick})
    for offset, slot_tick in zip((504, 496, 488), (5, 6, 12), strict=True):
        dest, ref = before_first_write(offset, s.executable)
        assert len(code[slot_tick]["load"]) == 1 and slot_tick < dates[ref[0]]
        op = ["const", dest, s.anchor + offset]
        (old_tick,) = [t for t in range(dates[ref[0]], dates[ref[0] + 1]) if op in code[t].get("load", [])]
        code[old_tick]["load"].remove(op)
        code[slot_tick]["load"].append(op)
        details.append({"offset": offset, "source": ref, "destination": dest, "engine": "load", "tick": slot_tick})

    compact = []
    translated = {}
    for tick, bundle in enumerate(code):
        if tick in source_ticks or any(bundle.values()):
            translated[tick] = len(compact)
            compact.append({engine: ops for engine, ops in bundle.items() if ops})
    return compact, {source: translated[tick] for source, tick in dates.items()}, details


def frontload_setup(code, *, trade_stage_flow):
    """Use the already loaded round count and an independent scalar literal."""
    assert code[0]["load"][1] == ["vload", 515, 257]
    assert code[2]["load"][0] == ["const", 1, 4097]
    code[2]["load"].remove(["const", 1, 4097])
    if trade_stage_flow:
        # Keep both port totals: place the displaced constant stage address in
        # the LOAD slot vacated by 4097. All its readers remain much later.
        [op] = code[0]["flow"]
        assert op == ["add_imm", 1115, ZERO, s.anchor + 8]
        code[2]["load"].insert(0, ["const", 1115, s.anchor + 8])
    else:
        assert not code[0].get("flow")
    code[0]["flow"] = [["add_imm", 1, ZERO, 4097]]
    code[3]["valu"].remove(["<<", 97, 57, 281])
    code[1]["valu"].append(["vbroadcast", 97, 515])
    code[3]["valu"].remove(["vbroadcast", 49, 1])
    code[2]["valu"].append(["vbroadcast", 49, 1])


def proved_zero_one_results(code, header, prove):
    """Return arithmetic slots whose complete output is proved zero or one."""
    entries = []

    def record(tick, scratch, _memory):
        if tick == 0:
            return
        for engine in ("alu", "valu"):
            for i, op in enumerate(code[tick - 1].get(engine, ())):
                [(dest, width)], _ = slot_effects(engine, op)
                values = tuple(scratch[word].const for word in range(dest, dest + width))
                if all(value in (0, 1) for value in values):
                    entries.append((tick - 1, engine, i, values))

    prove(code, header, record)
    return entries


def summary(code):
    issues = Counter(engine for bundle in code for engine, ops in bundle.items() for _ in ops)
    return {
        "cycles": len(code),
        "issues": dict(issues),
        "arithmetic_lanes": issues["alu"] + 8 * issues["valu"],
        "sha256": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-directory", type=Path)
    args = parser.parse_args()
    reference, _ = sparse.compose(s.executable, 3, 57)
    report = {"control": summary(reference)}
    write = {"control": reference}
    for name, independent in (("early_literals", False), ("early_literals_and_flow", True)):
        code, dates, definitions = relocate(independent=independent)
        assert all(len(ops) <= s.problem.SLOT_LIMITS[engine] for bundle in code for engine, ops in bundle.items())
        verify_reference(dict(META, instrs=code), dict(META, instrs=reference))
        provenance = sparse.check(
            s.base, s.base.tape, code, dates, s.profiles, {h: s.anchor - s.layouts[h][1] for h in s.layouts}
        )
        report[name] = summary(code) | {
            "definitions": definitions,
            "provenance": provenance,
            "replay": s.samples(code, dates, False),
        }
        write[name] = code
    frontloaded, dates, _ = relocate(independent=True)
    frontload_setup(frontloaded, trade_stage_flow=True)
    verify_reference(dict(META, instrs=frontloaded), dict(META, instrs=reference))
    report["frontloaded_executable"] = summary(frontloaded) | {"replay": s.samples(frontloaded, dates, False)}
    write["frontloaded_executable"] = frontloaded

    translations = {h: s.anchor - s.layouts[h][1] for h in s.layouts}
    for name, relays in (("literal", 0), ("relative", 32)):
        code, dates = sparse.compose(s.oracle, relays, 0)
        report[f"granted_{name}_control"] = summary(code)
        frontload_setup(code, trade_stage_flow=False)
        full, full_dates = sparse.compose(s.executable, relays, 0)
        conditional = sparse.verify_conditional_memory(code, dates, full, full_dates, META)
        provenance = sparse.check(
            s.base,
            s.base.tape,
            code,
            dates,
            s.profiles,
            translations,
            prove_changed=sparse.proved_with_r7_outputs(dates, translations),
        )
        report[f"granted_{name}_frontloaded"] = summary(code) | {
            "conditional_memory_equality": conditional,
            "provenance": provenance,
            "replay": s.samples(code, dates, True),
        }
        if name == "relative":
            proof = sparse.proved_with_r7_outputs(dates, translations)
            by_header = [set(proved_zero_one_results(code, h, proof)) for h in s.layouts]
            candidates = sorted(set.intersection(*by_header))
            assert candidates == [(0, "valu", 0, (1,) * 8)]
            report[f"granted_{name}_frontloaded"]["proved_common_zero_one_results"] = candidates
        write[f"granted_{name}_frontloaded"] = code
    if args.output_directory:
        args.output_directory.mkdir()
        for name, code in write.items():
            (args.output_directory / f"{name}.json").write_text(json.dumps(code, separators=(",", ":")))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
