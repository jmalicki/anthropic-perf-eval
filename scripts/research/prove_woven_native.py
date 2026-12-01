"""Apply woven affine coefficients to both banked native arms, then prove the dispatch."""
import argparse
import json
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.inspect_schedule import slot_effects
from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.coissue_dual_header import compose_arms
from scripts.study_bank_pointer import simulator_check
from solver.count_bounds.affine_constant_views import materialize
from verification.kernel_dataflow import _check, _WrittenMemory
from verification.memory_alias import AliasTerms


def decoded_linear(kernel):
    slots = {}
    for tick, bundle in enumerate(kernel["instrs"]):
        for engine, row in bundle.items():
            if engine not in ("alu", "valu", "load", "store", "flow") or len(row) > SLOT_LIMITS[engine]:
                raise ValueError("unknown engine or excessive issue count")
            if engine == "flow" and any(slot[0] not in ("select", "vselect", "add_imm") for slot in row):
                raise ValueError("expected a linear arm")
            for slot in row:
                key = tick, engine, tuple(slot)
                if key in slots:
                    raise ValueError("duplicate physical slot")
                writes, reads = slot_effects(engine, slot)
                slots[key] = {
                    "reads": {word for addr, width in reads for word in range(addr, addr + width)},
                    "writes": {word for addr, width in writes for word in range(addr, addr + width)},
                }
    return kernel, tuple(slots), slots, {}


def proof(code, source, header):
    terms = AliasTerms()
    index = header + 2047
    values = index + 256
    memory = (16, 2047, 256, 10, header, index, values) + ((values + 256,) if header == 8 else ())
    report = _check(code, source, terms, _WrittenMemory(terms, memory), _WrittenMemory(terms, memory))
    if not report.ok or report.unproven_bool_conds:
        raise ValueError(f"failed header-{header} machine-to-SSA proof")
    return report


def run(directory, recipes=None):
    parsed = {}
    for header in (7, 8):
        kernel, source = tuple(json.loads((directory / f"{header}.{s}.json").read_text())
                               for s in ("kernel", "ssa"))
        recipe = json.loads((recipes / f"header-{header}.json").read_text()) if recipes else None
        striped, _ = materialize(kernel, source, recipe=recipe)
        woven, _ = scalar_witness(striped, *discover(striped))
        parsed[header] = woven, source
    arms = {header: decoded_linear(kernel) for header, (kernel, _) in parsed.items()}
    program, placement, _ = compose_arms(arms, SLOT_LIMITS)
    start7 = len(parsed[8][0]["instrs"])
    source_bound = []
    for header in (7, 8):
        # The emitted classifier tests B&6 before any divergent operation.
        # Select the exact linear path of that layout and discharge its stores.
        code = program[:4] + (program[start7:] if header == 7 else program[4:start7])
        code[3] = {engine: row for engine, row in code[3].items() if engine != "flow"}
        if header == 8:
            code[-1] = {engine: row for engine, row in code[-1].items() if engine != "flow"}
        proof(code, parsed[header][1], header)
        source_bound.append(header)
    result = dict(parsed[7][0], instrs=program)
    return result, {"machine_to_arm_ssa_proved": source_bound, "placement": placement,
                    "replay": simulator_check(program)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--recipes", type=Path)
    args = parser.parse_args()
    result, evidence = run(args.directory, args.recipes)
    print(json.dumps(evidence, indent=2))
    args.out.write_text(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
