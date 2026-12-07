"""Lower same-bundle sparse FMAs with a shared live-lane product."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from measure import Scratch, read_tape
from scripts.research.constant_issue_repair import instruction_digest, lift_source, verify_reference
from scripts.research.retiming_price_certificate import Certificate, Graph, verify
from scripts.research.stored_d9_reallocate import reallocate

HERE = Path(__file__).resolve().parent
RECORD = "98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c"


def rewrite(code):
    graph = Scratch(code)
    candidates = defaultdict(list)
    writes = defaultdict(set)
    for ref, words in graph.write.items():
        writes[ref[0]].update(words)
        if ref[1] != "valu" or graph.slots[ref][0] != "multiply_add":
            continue
        live = graph.live_vector_words(ref)
        if len(live) != 1:
            continue
        (dest,) = live
        _, base, left, right, addend = graph.slots[ref]
        lane = dest - base
        product = tuple(sorted((left + lane, right + lane)))
        candidates[ref[0], product].append((ref, dest, addend + lane))

    changes = {}
    for (tick, product), sites in candidates.items():
        if tick in changes or not 2 <= len(sites) <= 12:
            continue
        incoming = {*product, *(addend for _, _, addend in sites)}
        if incoming & writes[tick]:
            continue
        _, temp, _ = sites[0]
        removed = {ref[2] for ref, _, _ in sites}
        changes[tick] = (
            removed,
            [
                {"alu": [["*", temp, *product]]},
                {"alu": [["+", dest, temp, addend] for _, dest, addend in sites]},
            ],
        )
    result = []
    for tick, bundle in enumerate(code):
        if tick not in changes:
            result.append(bundle)
            continue
        removed, replacements = changes[tick]
        result.append(bundle | {"valu": [slot for i, slot in enumerate(bundle["valu"]) if i not in removed]})
        result.extend(replacements)
    return result, sum(len(removed) for removed, _ in changes.values())


def counts(code):
    result = Counter(engine for bundle in code for engine, slots in bundle.items() for _ in slots)
    return {"issues": dict(result), "lanes": result["alu"] + 8 * result["valu"], "cycles": len(code)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--price-only", action="store_true")
    args = parser.parse_args()
    parent = HERE.parent / "packed-pooled-880"
    code = read_tape(parent / "kernel.json.gz", RECORD)
    candidate, removed = rewrite(code)
    assert removed == 2
    original = {"instrs": code, "forest_height": 10, "batch_size": 256, "rounds": 16}
    source = original | {"instrs": candidate}
    verify_reference(source, original)
    price = Certificate.from_json(json.loads((parent / "target-879.json").read_text()))
    prices = {}
    for scope in ("scratch-dataflow", "renamed", "physical"):
        graph = Graph.from_tape(source, project_valu_shift=True, independent_lanes=True, dependency_scope=scope)
        prices[scope] = vars(verify(graph, price))
    print(
        json.dumps(
            {
                "serial_control": counts(candidate),
                "digest": instruction_digest(candidate),
                "source_memory_equal": True,
                "price": prices,
            }
        ),
        flush=True,
    )
    if args.price_only:
        return
    _, fixed = lift_source(source)
    retimed = reallocate(source, fixed, args.output, pooled=True, memory_source="two-header sparse-FMA lift")
    result = json.loads((args.output / "kernel.json").read_text())
    verify_reference(result, original)
    print(json.dumps({"retimed": retimed, "physical": counts(result["instrs"]), "source_memory_equal": True}))


if __name__ == "__main__":
    main()
