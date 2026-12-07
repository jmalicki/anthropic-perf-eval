"""Replay a paid register-only alternative using two overlapping vector views."""

from copy import deepcopy
from types import SimpleNamespace

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.research.affine_select_repack import issue, layouts
from scripts.research.frozen_region import FrozenRegion
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms


def shift_views(record, recipes):
    stock = record["instrs"]
    code = deepcopy(stock)
    region = FrozenRegion(code, (), start=0, stop=len(code))
    band = max(region.writers.keys() | region.readers.keys()) + 1
    if region.writers.get(0) or band + 8 + 9 * len(recipes) > SCRATCH_SIZE:
        raise ValueError("missing genuinely unused carrier words or initial zero")
    for lane in range(0, 8, 2):
        code[0].setdefault("alu", []).append(["==", band + lane, 0, 0])
    removed = set()
    for index, recipe in enumerate(recipes):
        flow = recipe["flow"]
        source = tuple(recipe["broadcast"])
        tick, engine, slot = source
        op, dest, scalar = stock[tick][engine][slot]
        if source in removed or engine != "valu" or op != "vbroadcast":
            raise ValueError("invalid broadcast substitution")
        removed.add(source)
        original = code[flow]["flow"]
        if len(original) != 1 or original[0][0] != "add_imm":
            raise ValueError("a real scalar FLOW must be displaced")
        former = original[0][1]
        for t, e, j, p, donor in recipe["rebind"]:
            instruction = code[t][e][j]
            if instruction[p] != former:
                raise ValueError("incorrect source operand to rebind")
            instruction[p] = donor
        if recipe["rematerialize"] is not None:
            if recipe["rebind"]:
                raise ValueError("use either a shared scalar supplier or a paid rematerialization")
            clock, *slot = recipe["rematerialize"]
            if slot[1] != former:
                raise ValueError("scalar rematerialization has the wrong destination")
            code[clock].setdefault("alu", []).append(slot)
        elif not recipe["rebind"]:
            raise ValueError("displaced scalar has no recorded replacement")
        carrier = band + 8 + 9 * index
        for date, lane in zip(recipe["copy_dates"], range(1, 8, 2), strict=True):
            if date >= flow:
                raise ValueError("copy has not committed before VSELECT")
            code[date].setdefault("alu", []).append(["+", carrier + lane, scalar, 0])
        code[flow]["flow"] = [["vselect", dest, band, carrier + 1, carrier]]
    for tick, engine, slot in sorted(removed, reverse=True):
        del code[tick][engine][slot]
        if not code[tick][engine]:
            del code[tick][engine]
    return code


def prove_prefix(record, after):
    """Check every reaching suffix word and identical ordered prefix memory effects."""
    before = record["instrs"]
    end = max(t for t, (a, b) in enumerate(zip(before, after, strict=True)) if a != b) + 1
    region = FrozenRegion(before, (), start=0, stop=len(before))
    FrozenRegion(after, (), start=0, stop=len(after))
    boundary = {
        word
        for word, readers in region.readers.items()
        if any(
            ref[0] >= end and ((source := region.source(word, ref[0])) is None or source[0] < end) for ref in readers
        )
    }
    if any(len(slots) > SLOT_LIMITS[e] for b in after for e, slots in b.items()):
        raise ValueError("issue capacity exceeded")

    reports = []
    for layout in layouts(record):
        terms = AliasTerms()
        left, right = ([terms.const(0)] * SCRATCH_SIZE for _ in range(2))
        expected, observed = (_WrittenMemory(terms, layout.header()) for _ in range(2))
        for a, b in zip(before[:end], after[:end], strict=True):
            if a.get("load") != b.get("load") or a.get("store") != b.get("store"):
                raise ValueError("prefix memory instructions changed")
            for slot in a.get("load", ()):
                if slot[0] != "const" and (slot[0] == "load_offset" or left[slot[2]] != right[slot[2]]):
                    raise ValueError("prefix LOAD address changed")
            for op, address, source in a.get("store", ()):
                if left[address] != right[address] or any(
                    left[source + lane] != right[source + lane] for lane in range(8 if op == "vstore" else 1)
                ):
                    raise ValueError("prefix STORE address or data changed")
            for bundle, memory, scratch in ((a, expected, left), (b, observed, right)):
                issue(
                    terms,
                    memory,
                    scratch,
                    (SimpleNamespace(engine=e, slot=s) for e, slots in bundle.items() for s in slots),
                )
        if any(left[w] != right[w] for w in boundary):
            raise ValueError("prefix output to an unchanged suffix changed")
        reports.append({"abi": layout.forest_p, "first_identical_tick": end, "scratch_live_ins": len(boundary)})
    return reports
