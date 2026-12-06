"""Discover and physically lower single-word VLOADs from a native SSA export."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from scripts.narrow_gather_origins import certify, memory_projection

from packed_placement import KERNEL_SHA, SSA_SHA, Physical, recorded_shape, replay, require
from solver.gather_origins import narrow_ssa
from verification.kernel_dataflow import subprogram_boundary
from verification.ssa_equivalence import check_temporal_equivalence


def lower(f, plan):
    output = deepcopy(f.tape)
    for op, lane in plan["selected"]:
        tick, engine, i = f.refs[op]
        code, dest, address = output[tick][engine][i]
        require(code == "vload" and f.demand[tick, dest] == 1 << lane, "physical consumers disagree with SSA")
        output[tick][engine][i] = ["load", dest + lane, address]
    for op, old, new in plan["literals"]:
        tick, engine, i = f.refs[op]
        slot = output[tick][engine][i]
        require(slot[0] in ("const", "add_imm") and slot[-1] == old, "source immediate differs")
        slot[-1] = new
    return output


def study(source, tape, budget, export):
    require(not any(subprogram_boundary(source)), "expected a closed program")
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("missing native shape")
    # Strip placement and source labels before solving; use them only to bind
    # the independently lowered product and describe where proposals occurred.
    program = [{k: v for k, v in op.items() if k not in ("cycle", "source_info", "region")} for op in source["ssa_ops"]]
    # This historical pair is byte-pinned by main. Its contract is the final
    # physical memory image, checked on the bound tape below. The scheduled
    # export predates the auxiliary observation inventory for generic SSA.
    logical = memory_projection(source)
    abstracts = certify(logical)
    safe = abstracts[0].keys() & abstracts[1].keys()
    f = Physical(source, tape)
    arms = {}
    solved = {}
    for mode in ("original", "all", "open"):
        result, plan = narrow_ssa(program, source["vector_group_lanes"], safe, mode, budget)
        require(result is not None and plan["status"] == "OPTIMAL", "unresolved origin choice")
        ops, lanes = result
        changed = lower(f, plan)
        serialized = json.dumps(changed, separators=(",", ":")).encode()
        digest = sha256(serialized).hexdigest()
        if digest not in solved:
            metadata = {op["id"]: op for op in logical["ssa_ops"]}
            rewritten = {
                **logical,
                "ssa_ops": [{**metadata[op["id"]], **op} for op in ops],
                "vector_group_lanes": lanes,
            }
            if export is not None and mode == "all":
                with (export / "all.ssa.json").open("x") as file:
                    json.dump(rewritten, file, separators=(",", ":"))
            if plan["selected"]:
                proofs = check_temporal_equivalence(logical, rewritten, samples=2)
                verdicts = [p.verdict for p in proofs]
                proved_words = [p.proved_words for p in proofs]
                require(verdicts == ["proved", "proved"], f"SSA final memory comparison: {proofs}")
            else:
                require(changed == tape, "original physical tape changed")
                verdicts = ["identity", "identity"]
                proved_words = []
            solved[digest] = {
                "physical": replay(tape, changed, shape),
                "ssa_equivalence": verdicts,
                "proved_words": proved_words,
            }
        if export is not None:
            with (export / f"{mode}.json").open("xb") as file:
                file.write(serialized)
        chosen = {op for op, _ in plan["selected"]}
        counts = Counter(op["source_info"]["round"] for op in source["ssa_ops"] if op["id"] in chosen)
        arms[mode] = {**plan, "rounds": dict(counts), "tape_sha256": digest, **solved[digest]}
    return {
        "source_sha256": SSA_SHA,
        "kernel_sha256": KERNEL_SHA,
        "deterministic_budget": budget,
        "certified_full_windows": list(map(len, abstracts)),
        "arms": arms,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--export", type=Path, help="new directory for the three full tapes")
    args = parser.parse_args()
    s, k = args.source.read_bytes(), args.kernel.read_bytes()
    require((sha256(s).hexdigest(), sha256(k).hexdigest()) == (SSA_SHA, KERNEL_SHA), "unmatched inputs")
    if args.export:
        args.export.mkdir()
    print(json.dumps(study(json.loads(s), json.loads(k)["instrs"], args.budget, args.export), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
