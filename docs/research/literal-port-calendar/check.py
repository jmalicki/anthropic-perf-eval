"""Independent vector affine controls and full physical frame checks."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random
import os
from tempfile import TemporaryDirectory

import problem
from upstream.tests import frozen_problem
from route import entry, match_first, route, write_tape


def check_entry_and_output():
    prefix = [
        {"load": [["const", 1, 5]]},
        {"flow": [["add_imm", 0, 0, 1]]},
        {"store": [["store", 2, 1]], "flow": [["add_imm", 6, 0, -1]]},
    ]
    for back in (["jump", 0], ["cond_jump", 0, 2], ["cond_jump_rel", 0, -4], ["jump_indirect", 0]):
        try:
            route(prefix + [{"flow": [["cond_jump", 6, 5]]}, {"flow": [back]}], fixed=True)
        except ValueError as exc:
            assert "re-enter" in str(exc)
        else:
            raise AssertionError("accepted a second, unproved entry state")
    assert entry(prefix + [{"flow": [["jump", 3]]}]) == prefix
    assert entry(prefix + [{"flow": [["halt"]]}, {"flow": [["jump", 0]]}]) == prefix
    with TemporaryDirectory() as directory:
        path = Path(directory) / "source.gz"
        write_tape(path, prefix)
        contents = path.read_bytes()
        symlink, hardlink = path.with_suffix(".sym"), path.with_suffix(".hard")
        symlink.symlink_to(path)
        os.link(path, hardlink)
        for alias in (path, symlink, hardlink):
            try:
                write_tape(alias, [])
            except FileExistsError:
                pass
            else:
                raise AssertionError("overwrote existing tape")
        assert path.read_bytes() == contents


def reduced():
    check_entry_and_output()
    # y = 5*x + 13. Both coefficients must reach the first vector broadcasts.
    affine = [
        {"load": [["const", 1, 5], ["const", 2, 13]]},
        {"load": [["vload", 32, 0]], "valu": [["vbroadcast", 8, 1], ["vbroadcast", 16, 2]]},
        {"valu": [["multiply_add", 40, 32, 8, 16]]},
        {"store": [["vstore", 0, 40]]},
    ]
    receipts = {}
    for arm, expected in (("original", 2), ("forced", None), ("open", 1)):
        tape, result = route(affine, arm, extended=True)
        if expected is None:
            assert tape is None and result["status"] == "INFEASIBLE"
        else:
            assert result["status"] == "OPTIMAL" and result["routes"].get("load", 0) == expected
            words = [0, 1, 2**31, 2**32 - 1, 77, 23, 101, 29]
            vm = frozen_problem.Machine(words, tape, frozen_problem.DebugInfo({}), n_cores=1)
            vm.run()
            assert vm.cycle == 4 and vm.mem == [(5 * x + 13) % 2**32 for x in words]
        receipts[arm] = result["status"], result.get("routes")

    # Either literal could be obtained by negating the other. The real
    # definitions require a seed, even when the matching admits zero LOADs.
    fixed = {"flow": [["select", 4, 0, 0, 0]]}
    cycle = [fixed | {"load": [["const", 1, 1], ["const", 2, 2**32 - 1]]}, fixed, fixed, {"alu": [["+", 5, 1, 2]]}]
    out, (targeted, result) = match_first(cycle)
    assert targeted["compulsory_loads"]["minimum"] == 0 and targeted["status"] == "INFEASIBLE"
    assert out is not None and result["status"] == "OPTIMAL" and result["routes"]["load"] == 1
    # The old add_imm reads r1 at t1. Replacing the instruction removes that
    # read, permitting r1 to be materialized at t1 and r3 independently at t2.
    joint = [
        fixed | {"load": [["const", 1, 5]], "alu": [["+", d, 0, 0] for d in range(20, 32)]},
        {"flow": [["add_imm", 3, 1, 8]]},
        {},
        {"alu": [["+", 6, 1, 3]]},
    ]
    out, result = route(joint, "forced", jointly_route_immediates=True)
    assert out is not None and result["status"] == "OPTIMAL" and result["routes"] == {"flow": 2}
    return {
        "affine": receipts,
        "cyclic_donors": {"matching_bound": 0, "proven_minimum": 1},
        "removed_source_read": result["routes"],
    }


def check_program(program):
    digest = sha256(json.dumps(program, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    receipts = []
    for mod in (frozen_problem, problem):

        class Observed(mod.Machine):
            def step(self, instr, core):
                self.issues.update({eng: len(slots) for eng, slots in instr.items()})
                super().step(instr, core)

        for seed in (42, 917):
            random.seed(seed)
            tree = mod.Tree.generate(10)
            inputs = mod.Input.generate(tree, 256, 16)
            memory = mod.build_mem_image(tree, inputs)
            vm = Observed(memory, program, mod.DebugInfo({}), n_cores=1)
            vm.issues = Counter()
            vm.run()
            expected = list(mod.reference_kernel2(memory.copy()))[-1]
            indices, values = memory[5:7]
            if vm.mem[:indices] != expected[:indices] or vm.mem[values:] != expected[values:]:
                raise ValueError("reference Values or protected frame mismatch")
            receipts.append(dict(header=memory[4], seed=seed, cycles=vm.cycle, engines=dict(vm.issues)))
    return {"sha256": digest, "replay": receipts}


def benchmark_pair(guarded, ordinary):
    study = {}
    for label, path in (("guarded", guarded), ("ordinary", ordinary)):
        tape = json.loads(gzip.decompress(path.read_bytes()))
        original_digest = sha256(json.dumps(tape, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        controls = {}
        for fixed in (True, False):
            for arm in ("original", "forced", "open"):
                out, row = route(tape, arm, fixed, True, True)
                key = f"{'fixed' if fixed else 'retimed'}_{arm}"
                if arm == "open" and not fixed and out is not None:
                    row["physical"] = check_program(out)
                controls[key] = row
        matching = []
        for budget in (0.06, 2):
            for formulation, cut, target, prune in (
                ("open", False, False, False),
                ("hall_row", True, False, False),
                ("at_bound", False, True, False),
                ("at_bound_supported", False, True, True),
            ):
                _, row = route(
                    tape,
                    "open",
                    False,
                    True,
                    True,
                    budget,
                    measure=True,
                    hall_cut=cut,
                    at_bound=target,
                    filter_supports=prune,
                )
                matching.append(
                    {
                        "budget": budget,
                        "formulation": formulation,
                        "status": row["status"],
                        "solver_bound_on_loads": row["solver_bound_on_loads"],
                        "incumbent_loads": row.get("routes", {}).get("load", 0) if "routes" in row else None,
                        "deterministic_time": row["deterministic_time"],
                        "encoded_routes": row["routes_after_filter"],
                    }
                )
        _, fallback = match_first(tape, jointly_route_immediates=True, extended=True)
        study[label] = {
            "source_sha256": original_digest,
            "controls": controls,
            "strength": matching,
            "matching_first": [(r["status"], r.get("routes"), r["deterministic_time"]) for r in fallback],
        }
    return {"reduced": reduced(), "full": study}


if __name__ == "__main__":
    if not __debug__:
        raise ValueError("checks require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", nargs="?", type=Path)
    parser.add_argument(
        "--paired", type=Path, metavar="ORDINARY", help="compare guarded positional input and ordinary tape"
    )
    args = parser.parse_args()
    if args.paired and not args.benchmark:
        parser.error("--paired requires the guarded input")
    if args.paired:
        result = benchmark_pair(args.benchmark, args.paired)
    elif args.benchmark:
        result = check_program(json.loads(gzip.decompress(args.benchmark.read_bytes())))
    else:
        result = reduced()
    print(json.dumps(result, indent=2, sort_keys=True))
