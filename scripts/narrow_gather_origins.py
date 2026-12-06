"""Rewrite a closed SSA export with bounded, single-word vector reads and emit unplaced SSA."""

import argparse
import ctypes
import errno
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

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
    terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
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
    return [safe_origins(source, Layout.from_params(*shape, upstream=u)) for u in (True, False)]


def publish_directory(staged, destination):
    """Atomically publish a complete directory without replacing an existing entry."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renamex_np
        args = (os.fsencode(staged), os.fsencode(destination), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        args = (-100, os.fsencode(staged), -100, os.fsencode(destination), 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError(errno.ENOTSUP, "exclusive directory rename unavailable", destination)
    if rename(*args) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def write_outputs(output, bundle, program, receipt):
    """Publish one standalone program or one directory containing both artifacts."""
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / "result"
        if bundle:
            staged.mkdir()
            files = [(staged / "program.json", program), (staged / "certificate.json", receipt)]
        else:
            files = [(staged, program)]
        for path, data in files:
            with path.open("x") as stream:
                json.dump(data, stream, separators=(",", ":"))
        if bundle:
            publish_directory(staged, output)
        else:
            os.link(staged, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new file for rewritten SSA, or a new directory with --bundle")
    parser.add_argument(
        "--bundle",
        action="store_true",
        help="publish program.json and certificate.json together in a new output directory",
    )
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--mode", choices=("original", "all", "open"), default="open")
    args = parser.parse_args()
    source = unplaced(json.loads(args.source.read_bytes()))
    frozen, local = certify(source)
    result, receipt = narrow_ssa(
        source["ssa_ops"],
        source["vector_group_lanes"],
        frozen.keys() & local.keys(),
        args.mode,
        args.budget,
        certificate=args.bundle,
        auxiliary_uses=source["auxiliary_uses"],
    )
    if result is None:
        raise SystemExit(receipt["status"])
    ops, lanes = result
    write_outputs(
        args.output,
        args.bundle,
        {**source, "ssa_ops": ops, "vector_group_lanes": lanes},
        receipt,
    )
    print(json.dumps({k: v for k, v in receipt.items() if k != "displacements"}))


if __name__ == "__main__":
    main()
