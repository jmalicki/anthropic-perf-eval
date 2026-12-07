"""Compare exact producers and compact the full paid D5/R7 bias and hash families."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from shifted import prove_prefix, shift_views
from scripts import lane_role_attribution
from scripts.research.frozen_region import FrozenRegion
from solver.count_bounds.affine_constant_views import fixed_slots, materialize
from verification.packet_layout_frame import compare
from upstream.tests.frozen_problem import HASH_STAGES

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bulk-splat-supply"))
from forward import plans
from screens import key, traces
from verify import digest, replays

STOCK = "3eb827b9d63eb2e6715f4abc558e180165ef35f64651fabd9d68c7ab4a82bb98"
SOURCE_SSA = "e494d327fd01caf7bd3d3ab74fb10f48de49c331e6ea961f6ef68d9b32e77a57"
DONOR = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
PURE_LOCAL = frozenset({"const", "add_imm", "+", "-", "*", "^", "&", "|", "vbroadcast", "vselect", "select"})


def forward_biases(code):
    """Retire equal consumers and only their newly unused total source operations."""
    result, report = plans(code)
    original = FrozenRegion(code, (), start=0, stop=len(code))
    removed = set(map(tuple, [*report["eligible"], *report["relocated"]]))
    pending = {original.source(code[tick][engine][slot][2], tick) for tick, engine, slot in report["eligible"]}
    dead = set()
    while pending:
        ref = min(pending, key=lambda ref: ref or (-1,))
        pending.remove(ref)
        if ref is None or ref in dead or ref in removed:
            continue
        tick, engine, slot = ref
        source = code[tick][engine][slot]
        if source[0] not in PURE_LOCAL:
            continue
        index = slot - sum(t == tick and e == engine and j < slot for t, e, j in dead | removed)
        if index >= len(result[tick].get(engine, ())) or source != result[tick][engine][index]:
            continue
        # Recompute the reaching readers after each deletion, including the provider
        # reads added by the bulk rebind itself.
        graph = FrozenRegion(result, (), start=0, stop=len(result))
        current = tick, engine, index
        writes, reads = graph.effects[current]
        if any(graph.versions.get((word, current)) for word in writes):
            continue
        pending.update(original.source(word, tick) for word in reads)
        dead.add(ref)
        del result[tick][engine][index]
        if not result[tick][engine]:
            del result[tick][engine]
    return result, dict(report, dead_scalar_definitions=sorted(dead))


def stock_vocabulary(code, ssa):
    located = fixed_slots(ssa, code)
    ops_by_id = {op["id"]: op for op in ssa["ssa_ops"]}
    refs = {located(op["id"]): op for op in ssa["ops"] if op["engine"] == "valu" and op["slot"][0] == "vbroadcast"}
    limit = max(ref[0] for ref in refs)
    states = [traces(code, limit, header) for header in (7, 8)]
    region = FrozenRegion(code, (), start=0, stop=len(code))
    result = []
    ssa_phases = defaultdict(set)
    for reader in ops_by_id.values():
        source = reader.get("source_info") or {}
        for provider in reader.get("dep_ids", ()):
            ssa_phases[provider].add(source.get("phase"))
    for ref, op in sorted(refs.items()):
        tick, engine, slot = ref
        _, dest, source = code[tick][engine][slot]
        sites = {reader for line in range(dest, dest + 8) for reader in region.versions.get((line, ref), ())}
        info = ops_by_id[op["id"]]["source_info"]
        tags = [key(words[tick][source]) for words in states]
        if all(tag[0] == "m" for tag in tags):
            role = "tree_word"
        elif "hash" in ssa_phases[op["id"]] or tags == [("k", HASH_STAGES[-1][1])] * 2:
            role = "hash_literal"
        else:
            role = "address"
        result.append(
            {
                "ref": ref,
                "ssa_id": op["id"],
                "phase": info,
                "tags_frozen7_local8": tags,
                "physical_consumers": len(sites),
                "physical_engines": dict(sorted(Counter(r[1] for r in sites).items())),
                "first_use": min(r[0] for r in sites),
                "role_from_source": role,
            }
        )
    return result


def public_vocabulary(code):
    original_step = lane_role_attribution.TraceMachine.step
    sites = defaultdict(list)

    def step(self, bundle, core):
        for slot, instruction in enumerate(bundle.get("valu", ())):
            if instruction[0] == "vbroadcast":
                sites[core.pc - 1, slot].append([self.cycle, core.scratch[instruction[2]]])
        original_step(self, bundle, core)

    results = []
    try:
        lane_role_attribution.TraceMachine.step = step
        for seed in (123, 9241):
            sites.clear()
            machine, _, _ = lane_role_attribution.run(code, seed)
            results.append(
                {
                    "seed": seed,
                    "cycles": machine.cycle,
                    "broadcasts": [[ref, uses.copy()] for ref, uses in sorted(sites.items())],
                }
            )
    finally:
        lane_role_attribution.TraceMachine.step = original_step
    return results


def proof(before, after):
    proved = []
    for h in (7, 8):
        i = h + 2047
        header = [16, 2047, 256, 10, h, i, i + 256, i + 512][:h]
        stat = compare(before, after, initial_scratch_zero=True, header=header)
        if stat != "PROVED":
            raise ValueError(f"ordered memory differs: {stat}")
        proved.append(h)
    return {"symbolic_headers": proved, "replays": replays(before, after)}


def stats(code):
    counts = Counter(e for b in code for e, ops in b.items() for _ in ops)
    return {
        "cycles": len(code),
        "broadcasts": sum(op[0] == "vbroadcast" for b in code for op in b.get("valu", ())),
        "arithmetic": counts["alu"] + 8 * counts["valu"],
        "issued": dict(sorted(counts.items())),
        "sha256": digest(code),
    }


def study(record, ssa, public, recipe, shift_recipe):
    stock = record["instrs"]
    if digest(stock) != STOCK:
        raise ValueError("expected the paid compact 885")
    biased, plan = forward_biases(stock)
    result = {
        "stock": stats(stock),
        "stock_sites": stock_vocabulary(stock, ssa),
        "public": public_vocabulary(public["instrs"]),
        "shared_biases": {"counts": stats(biased), "plan": plan, **proof(stock, biased)},
    }
    if recipe is None:
        return result, biased
    packed, evidence = materialize(record, ssa, recipe=recipe, verify_ssa=True)
    striped = packed["instrs"]
    # The native-to-SSA verifier checks the XOR-joined striped hash semantics;
    # the independent ordered-memory check handles the following pure rebinding.
    evidence.pop("recipe")
    combined, plan = forward_biases(striped)
    result["affine"] = {"counts": stats(striped), "evidence": evidence, "replays": replays(stock, striped)}
    result["combined"] = {"counts": stats(combined), "plan": plan, **proof(striped, combined)}
    if shift_recipe is None:
        return result, combined
    baseline = {**record, "instrs": combined}
    after = shift_views(baseline, shift_recipe)
    result["shifted"] = {
        "counts": stats(after),
        "prefix_proof": prove_prefix(baseline, after),
        "replays": replays(stock, after),
    }
    return result, after


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("donor", type=Path)
    parser.add_argument("--recipe", type=Path)
    parser.add_argument("--shift-recipe", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--kernel-out", type=Path)
    args = parser.parse_args()
    raw_ssa = args.ssa.read_bytes()
    if sha256(raw_ssa).hexdigest() != SOURCE_SSA:
        raise ValueError("SSA does not identify the paid compact 885")
    record, ssa, donor = json.loads(args.kernel.read_bytes()), json.loads(raw_ssa), json.loads(args.donor.read_bytes())
    if digest(donor["instrs"]) != DONOR:
        raise ValueError("unexpected frozen public 861 tape")
    recipe = json.loads(args.recipe.read_bytes()) if args.recipe else None
    shift_recipe = json.loads(args.shift_recipe.read_bytes()) if args.shift_recipe else None
    if shift_recipe is not None and recipe is None:
        parser.error("--shift-recipe requires --recipe")
    result, code = study(record, ssa, donor, recipe, shift_recipe)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    if args.kernel_out:
        args.kernel_out.write_text(json.dumps({**record, "instrs": code}) + "\n")


if __name__ == "__main__":
    main()
