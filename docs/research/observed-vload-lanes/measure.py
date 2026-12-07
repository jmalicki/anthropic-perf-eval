"""Build and replay the ordinary 883 with both memory-ordering policies."""

import argparse
import gzip
import json
import os
import random
import subprocess
from collections import Counter
from hashlib import sha256
from pathlib import Path

import problem as local
from upstream.tests import frozen_problem as frozen

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def emit(plan, out, enabled):
    options = dict(plan["build_options"])
    options["address_forms"] = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    if enabled:
        options["transform"] = [*options["transform"], "observed-vload-lanes"]
    out.mkdir()
    fifo = out / "export.fifo"
    os.mkfifo(fifo)
    archive = out / "ssa.json.gz"
    with archive.open("wb") as handle:
        reader = subprocess.Popen(
            ["/bin/sh", "-c", 'exec gzip -1 < "$1"', "observed-loads", str(fifo)],
            stdout=handle,
        )
        try:
            tape, stats = build_kernel_with_args(
                emission_plan=expand_plan(plan, 16, 32, 10),
                output_json=str(fifo),
                verbose=False,
                **options,
            )
        except BaseException:
            reader.terminate()
            raise
        finally:
            reader.wait()
            fifo.unlink()
    assert reader.returncode == 0
    return json.loads(gzip.decompress(archive.read_bytes())), tape, stats


def replay(tape, model, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    case = model.Input.generate(tree, 256, 16)
    initial = model.build_mem_image(tree, case)
    expected = list(model.reference_kernel2(initial.copy(), {}))[-1]
    bank = initial[6] + 248
    touches = []

    class Watch(model.Machine):
        def step(self, instr, core):
            for engine in ("load", "store"):
                for cmd, *args in instr.get(engine, ()):
                    if cmd == "const":
                        continue
                    if cmd in ("store", "vstore"):
                        addr = core.scratch[args[0]]
                    elif cmd == "load_offset":
                        addr = core.scratch[args[1] + args[2]]
                    else:
                        addr = core.scratch[args[1]]
                    width = 8 if cmd in ("vstore", "vload") else 1
                    if addr < bank + 8 and addr + width > bank:
                        touches.append((core.pc - 1, engine, addr - bank, width, (cmd, *args)))
            return super().step(instr, core)

    machine = Watch(initial.copy(), tape, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
    machine.enable_pause = False
    machine.enable_debug = False
    machine.run()
    assert machine.mem[: initial[5]] == initial[: initial[5]]
    start = initial[6]
    assert machine.mem[start : start + 256] == expected[start : start + 256]
    return {"seed": seed, "abi": initial[4], "cycles": machine.cycle, "touches": touches}


def edges(data):
    return {(d["kind"], d["source"], op["id"]) for op in data["ssa_ops"] for d in op.get("mem_deps", [])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-graded-883-plan.json"))
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    args.out.mkdir()
    original, old_tape, _ = emit(plan, args.out / "original", False)
    refined, new_tape, stats = emit(plan, args.out / "refined", True)
    before = edges(original)
    after = edges(refined)
    assert after < before
    ops = {op["id"]: op for op in original["ssa_ops"]}
    removed = Counter(
        f"{kind} r{(ops[src].get('source_info') or {}).get('round')} -> "
        f"{(ops[dst].get('source_info') or {}).get('phase')}"
        for kind, src, dst in before - after
    )
    receipts = {}
    bank_store_id = None
    for name, tape in (("original", old_tape), ("refined", new_tape)):
        cases = [replay(tape, model, seed) for model in (frozen, local) for seed in (123, 9241)]
        if name == "original":
            last = [row for row in cases[0]["touches"] if row[1] == "store"]
            assert len(last) == 1
            cycle, _, offset, width, slot = last[0]
            assert (offset, width) == (0, 8)
            (bank_store_id,) = [
                op["id"]
                for op in original["ops"]
                if op["cycle"] == cycle
                and op["engine"] == "store"
                and (op["slot"][0], *map(int, op["slot"][1:])) == slot
            ]
        receipts[name] = {
            "sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
            "issues": dict(Counter(e for row in tape for e, slots in row.items() for _ in slots)),
            "replays": cases,
        }
    assert bank_store_id is not None
    old_d7 = {
        src
        for kind, src, dst in before
        if kind == "war" and dst == bank_store_id and (ops[src].get("source_info") or {}).get("round") == 7
    }
    new_d7 = {
        src
        for kind, src, dst in after
        if kind == "war" and dst == bank_store_id and (ops[src].get("source_info") or {}).get("round") == 7
    }
    assert old_d7 and not new_d7
    result = {
        "removed_memory_candidates": dict(stats["transform_sites"])["observed-vload-lanes"],
        "removed_retained_edges": dict(sorted(removed.items())),
        "last_bank_native_store_d7_edges": [len(old_d7), len(new_d7)],
        "arms": receipts,
    }
    summary = json.dumps(result, indent=2) + "\n"
    (args.out / "receipt.json").write_text(summary)
    print(summary, end="")


if __name__ == "__main__":
    main()
