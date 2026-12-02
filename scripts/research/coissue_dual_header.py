"""Materialize a checked co-issued header dispatch for compatible linear arms.

The matcher refuses non-scalar aliasing, changed prefixes and occupied resources.
Inputs are two physical kernels with matching SSA scheduler outputs.
"""

import argparse
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import random

import problem
from upstream.tests import frozen_problem
from generate_ssa_kernel import save_kernel_to_json


def load_region():
    path = Path(__file__).resolve().parents[2] / "docs/research/adaptive-retiming/region_machine.py"
    spec = importlib.util.spec_from_file_location("region_machine", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_arm(region, directory, header):
    return region.load(directory / f"{header}.kernel.json", directory / f"{header}.ssa.json")


def find_version_words(program):
    flow = program[0].get("flow", [])
    four = [slot[1] for slot in flow if slot[0] == "add_imm" and slot[2:] == [0, 4]]
    six = [slot[1] for slot in program[0].get("load", []) if slot[0] == "const" and slot[2] == 6]
    if len(four) != 1 or len(six) != 1:
        raise ValueError("entry does not uniquely prepare header addresses 4 and 6")
    base = [slot[1] for slot in program[1].get("load", []) if slot[0] == "load" and slot[2] == four[0]]
    if len(base) != 1 or len({four[0], six[0], base[0]}) != 3:
        raise ValueError("entry does not uniquely load tree base")
    return [four[0], six[0], base[0]]


def relocate(kernel, machine, source, new):
    program = copy.deepcopy(kernel["instrs"])
    old = find_version_words(program)
    births = (0, 0, 1)
    deaths = [
        min(
            (t for t, e, slot in machine if t > birth and address in source[(t, e, slot)]["writes"]),
            default=len(program),
        )
        for address, birth in zip(old, births, strict=True)
    ]
    for t, bundle in enumerate(program):
        for engine, slots in bundle.items():
            for slot in slots:
                info = source[(t, engine, tuple(slot))]
                opcode = slot[0]
                for address, birth, death, replacement in zip(old, births, deaths, new, strict=True):
                    if not birth <= t <= death:
                        continue
                    # Same-bundle reads observe the prior value, not this definition.
                    if t > birth and address in info["reads"]:
                        positions = {
                            "alu": (2, 3),
                            "load": (2,) if opcode == "load" else (),
                            "flow": (2,) if opcode == "add_imm" else (),
                        }.get(engine, ())
                        hits = [i for i in positions if slot[i] == address]
                        if not hits:
                            raise ValueError(f"cannot relocate non-scalar read at cycle {t}")
                        for i in hits:
                            slot[i] = replacement
                    if t == birth and address in info["writes"]:
                        if engine not in ("alu", "load", "flow") or slot[1] != address:
                            raise ValueError("entry definition is not scalar")
                        slot[1] = replacement
    return program, {"old": old, "new": new, "first_redefinitions": deaths}


def compose_arms(arms, capacity):
    """Compose already decoded and independently checked linear arm records."""
    if set(arms) != {7, 8}:
        raise ValueError("need both header-specific arms")
    used = {
        word
        for _, _, source, _ in arms.values()
        for info in source.values()
        for word in (*info["reads"], *info["writes"])
    }
    free = [word for word in range(1536) if word not in used]
    if len(free) < 6:
        raise ValueError("six globally unused scratch words are needed")
    four, six, base, one, seven_value, condition = free[:6]
    seven, a = relocate(*arms[7][:3], [four, six, base])
    eight, b = relocate(*arms[8][:3], [four, six, base])
    if seven[:4] != eight[:4]:
        raise ValueError("renamed entry prefixes differ")
    prefix = copy.deepcopy(eight[:4])
    prefix[1].setdefault("alu", []).append(["<", one, four, six])
    prefix[2].setdefault("alu", []).extend([["|", seven_value, six, one], ["&", condition, base, six]])
    flow = prefix[3].pop("flow", None)
    if not flow or len(flow) != 1 or flow[0][0] != "add_imm" or flow[0][2:] != [base, 7]:
        raise ValueError("fourth bundle does not form tree base plus seven")
    prefix[3].setdefault("alu", []).append(["+", flow[0][1], base, seven_value])
    start_seven = len(eight)
    end = start_seven + len(seven) - 4
    prefix[3]["flow"] = [["cond_jump", condition, start_seven]]
    body_eight, body_seven = copy.deepcopy(eight[4:]), seven[4:]
    if "flow" in body_eight[-1]:
        raise ValueError("final eight-word bundle has no spare flow slot")
    body_eight[-1]["flow"] = [["jump", end]]
    program = prefix + body_eight + body_seven
    if any(len(ops) > capacity.get(engine, 0) for bundle in program for engine, ops in bundle.items()):
        raise ValueError("guard or rejoin exceeds issue capacity")
    return program, {"7": a, "8": b, "guard_words": free[:6]}, {7: seven, 8: eight}


def compose(directory):
    region = load_region()
    arms = {h: load_arm(region, directory, h) for h in (7, 8)}
    return compose_arms(arms, region.CAP)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("arms", type=Path, help="directory containing {7,8}.{kernel,ssa}.json")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    program, metadata, _ = compose(args.arms)
    path = args.out / "dual.kernel.json"
    save_kernel_to_json(program, str(path), 10, 256, 16, 123)
    samples = {}
    for h, model in ((7, frozen_problem), (8, problem)):
        samples[str(h)] = []
        for seed in (123, 9241):
            random.seed(seed)
            tree = model.Tree.generate(10)
            inputs = model.Input.generate(tree, 256, 16)
            memory = model.build_mem_image(tree, inputs)
            expected = list(model.reference_kernel2(memory.copy()))[-1]
            machine = model.Machine(memory, program, model.DebugInfo({}), n_cores=model.N_CORES)
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            indices, values = memory[5:7]
            if (
                machine.mem[values : values + 256] != expected[values : values + 256]
                or machine.mem[:indices] != expected[:indices]
                or machine.mem[values + 256 :] != expected[values + 256 :]
            ):
                raise ValueError(f"{h}-word header seed {seed} failed reference or frame")
            samples[str(h)].append({"seed": seed, "cycles": machine.cycle})
    result = {
        "scope": "sampled execution; not an all-input runtime or optimality proof",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "static_bundles": len(program),
        "samples_by_tree_base": samples,
        "relocation": metadata,
    }
    (args.out / "report.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
