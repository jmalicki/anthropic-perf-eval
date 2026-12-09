"""Compile the smallest complete native record and its ordinary fallback."""

import argparse
import json
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from problem import VLEN
from solver.count_bounds.record_layouts import verify_shape
from solver.joint_packet_portfolio import place, record_chain_sites, with_metadata
from verification.kernel_dataflow import check


def compile_pair(out, *, height, batch, rounds):
    shape = {"forest_height": height, "batch_size": batch, "rounds": rounds, "values_only": True}
    options = args_to_build_kwargs(
        **shape,
        use_greedy=True,
        index_form="mirrored",
        select_bit_source="path",
        merge_hash_stages=True,
        cached_select="bits-flow",
        execution_contract="graded",
        memory_contract="frame-preserving",
        greedy_priority="wavefront",
        greedy_barriers="none",
    )
    original = out / "original"
    original.mkdir(parents=True, exist_ok=False)
    _, canonical, _ = place(options, original, emit_only=True)
    _, transitions, boundaries = record_chain_sites(canonical)
    if not boundaries:
        raise ValueError("ordinary SSA has no matching parent and child")
    depth = min(boundaries)
    fields = [2, 0, 1]
    read_end = (1 << depth) * len(fields) + VLEN - len(fields)
    if read_end > 2 * batch:
        raise ValueError("complete vector read exceeds both input arrays")
    record = dict(depth=depth, offset=0, fields=fields, lease_values=read_end > batch)
    selects = [[r, group, 2] for r, d in sorted(transitions) if d == depth + 1 for group in range(batch // VLEN)]
    alternative = with_metadata(options, packet_records=[record], packet_strided_selects=selects)
    alternative["packet_records"] = json.dumps([record])
    stored = out / "stored"
    stored.mkdir(exist_ok=False)
    for folder, build in [(original, options), (stored, alternative)]:
        tape, source, _ = place(build, folder)
        tape.update(shape, seed=123)
        if folder == stored:
            verify_shape(source, [record])
        result = check(tape, source)
        if not result.ok:
            raise ValueError(result)
        (folder / "kernel.json").write_text(json.dumps(tape) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--height", type=int, default=4)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    compile_pair(args.out, height=args.height, batch=args.batch, rounds=args.rounds)


if __name__ == "__main__":
    main()
