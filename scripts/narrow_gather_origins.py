"""Rewrite a closed SSA export with bounded, single-word vector reads and emit unplaced SSA."""

import argparse
import json
import os
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from solver.gather_origins import narrow_ssa
from solver.memory_contract.benchmark import perfect_tree_shape, require_matching_shape
from verification.kernel_dataflow import ssa_values, subprogram_boundary
from verification.ssa_equivalence import (
    Layout,
    NormTerms,
    _TemporalMemory,
    recorded_shape,
    well_formed,
)


def checked_shape(source):
    shape = recorded_shape(source)
    if shape is None:
        raise ValueError("SSA export must record program shape")
    rounds, batch, height = shape
    expected = perfect_tree_shape(height, batch, rounds)
    require_matching_shape(expected, source["run_options"], "scheduler run_options")
    require_matching_shape(expected, source, "scheduler")
    return shape


def safe_origins(source, layout):
    terms = NormTerms(
        layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True
    )
    memory = _TemporalMemory(terms)
    values = ssa_values(source, terms, memory)
    if terms.traps or set(values.undefined_vregs) - {0}:
        raise ValueError("unproved source memory execution")
    result = {}
    for op in source["ssa_ops"]:
        if op["opcode"] != "vload":
            continue
        [address] = values.values[op["srcs"][0]["VReg"]["id"]]
        lo, hi = terms.iv[address]
        if lo < 0 or hi + 8 > layout.mem_size:
            possible = memory.possible.get(address)
            if not possible:
                continue
            lo, hi = min(possible), max(possible)
        if 0 <= lo <= hi <= layout.mem_size - 8:
            result[op["id"]] = (lo, hi)
    return result


def memory_projection(source):
    """Discard allocation and numeric clocks; memory-order dependencies remain SSA edges."""
    if any(subprogram_boundary(source)):
        raise ValueError("expected a closed, memory-observed program")
    checked_shape(source)
    source = well_formed(source, "input")
    return {
        **{k: source[k] for k in ("memory_contract",) if k in source},
        "ssa_placement": "unplaced",
        "run_options": source.get("run_options", {}),
        "ssa_ops": [{**op, "cycle": None} for op in source["ssa_ops"]],
        "vector_group_lanes": source["vector_group_lanes"],
    }


def unplaced(source):
    projected = memory_projection(source)
    if not isinstance(source.get("auxiliary_uses"), list):
        raise ValueError("SSA export must include its complete auxiliary_uses array")  # noqa: TRY004
    return {**projected, "auxiliary_uses": source["auxiliary_uses"]}


def certify(source):
    shape = checked_shape(source)
    return [
        safe_origins(source, Layout.from_params(*shape, upstream=u))
        for u in (True, False)
    ]


def write_outputs(output, certificate, program, receipt):
    """Reserve both new files before writing; undo only our own files on error."""
    reservations = []
    try:
        with ExitStack() as stack:
            out = stack.enter_context(output.open("x"))
            stat = os.fstat(out.fileno())
            reservations.append((output, stat.st_dev, stat.st_ino))
            proof = None
            if certificate is not None:
                proof = stack.enter_context(certificate.open("x"))
                stat = os.fstat(proof.fileno())
                reservations.append((certificate, stat.st_dev, stat.st_ino))
            json.dump(program, out, separators=(",", ":"))
            if proof is not None:
                json.dump(receipt, proof, separators=(",", ":"))
    except BaseException:
        for path, dev, ino in reservations:
            try:
                stat = path.lstat()
                if (stat.st_dev, stat.st_ino) == (dev, ino):
                    path.unlink()
            except FileNotFoundError:
                pass
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument(
        "output", type=Path, help="new path for unplaced, rewritten SSA"
    )
    parser.add_argument(
        "--certificate",
        type=Path,
        help="new path for a native displacement certificate",
    )
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--mode", choices=("original", "all", "open"), default="open")
    args = parser.parse_args()
    if (
        args.certificate is not None
        and args.certificate.absolute() == args.output.absolute()
    ):
        raise ValueError("output and certificate must have different paths")
    source = unplaced(json.loads(args.source.read_bytes()))
    frozen, local = certify(source)
    result, receipt = narrow_ssa(
        source["ssa_ops"],
        source["vector_group_lanes"],
        frozen.keys() & local.keys(),
        args.mode,
        args.budget,
        certificate=args.certificate is not None,
        auxiliary_uses=source["auxiliary_uses"],
    )
    if result is None:
        raise SystemExit(receipt["status"])
    ops, lanes = result
    write_outputs(
        args.output,
        args.certificate,
        {**source, "ssa_ops": ops, "vector_group_lanes": lanes},
        receipt,
    )
    print(json.dumps({k: v for k, v in receipt.items() if k != "displacements"}))


if __name__ == "__main__":
    main()
