"""Probe split-provider admission on the pinned full ordinary input."""

import argparse
from collections import Counter, deque
from hashlib import sha256
import json
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa

from split_control import OVERWRITE, signed_recipe
from scripts.address_forms_producer import _G, _out, _vid


def address_lineage(source):
    graph = _G(source)
    roots = {}
    for row in source["ssa_ops"]:
        site = row.get("source_info") or {}
        rnd = site.get("round")
        if row["opcode"] != "vload" or rnd not in (3, 5, 8, 9, 10):
            continue
        assert len(row["dep_ids"]) == 1
        owner = row["dep_ids"][0]
        group = site["group"]
        key = rnd, group
        assert roots.setdefault(key, owner) == owner

    def address_path(start, end):
        pending = deque([(start,)])
        visited = {start}
        while pending:
            path = pending.popleft()
            if path[-1] == end:
                return path
            for pred in graph.ops[path[-1]]["dep_ids"]:
                if pred not in visited:
                    pending.append((*path, pred))
                    visited.add(pred)
        raise ValueError("no reaching prior packet address")

    def scale_on(path):
        scale = 1
        for operation, parent in zip(path, path[1:]):
            op = graph.ops[operation]
            sources = [_vid(src) for src in op["srcs"]]
            position = sources.index(_out(graph.ops[parent]))
            if op["opcode"] == "multiply_add" and position < 2:
                multiple = graph.const(sources[1 - position])
                assert multiple is not None
                scale *= multiple
            elif op["opcode"] == "-" and position == 1:
                scale *= -1
            else:
                assert op["opcode"] in ("+", "-", "multiply_add")
        return scale % (1 << 32)

    report = {}
    for first, second in ((3, 5), (5, 8), (8, 9), (9, 10)):
        paths = Counter()
        coeffs = Counter()
        for group in range(32):
            path = address_path(roots[second, group], roots[first, group])
            paths[tuple(graph.ops[op]["opcode"] for op in path[:-1])] += 1
            coeffs[scale_on(path)] += 1
        report[f"r{first}_to_r{second}"] = {
            "paths_from_consumer": {" then ".join(path): count for path, count in paths.items()},
            "affine_coefficient_mod_2_32_fixed_other_operands": coeffs,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="pinned 929 scheduler JSON with original native run options")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    source = json.loads(args.source.read_bytes())
    assert source["physical_postpass"]["result_instruction_sha256"] == (
        "b4009ae5726b7e1060a4020b08978bbd8963be09b5521d0ee04fbb8564406f54"
    )
    args.out.mkdir(parents=True, exist_ok=True)
    original = source["run_options"] | dict(use_git_sha=False, use_greedy=True)
    split = signed_recipe()["signed"]
    split[0]["signed_product"]["tree_offset"] = 8
    split[1]["bilinear"]["source_signed_product"]["tree_offset"] = 8
    forced = {"packet_records": split}
    separate = forced | {"packet_groups": 0, "shallow_packet_groups": []}
    probes = [
        ("protected_baseline", "frame-preserving", {}),
        ("overwrite_baseline", OVERWRITE, {}),
        ("protected_forced", "frame-preserving", forced),
        ("overwrite_forced", OVERWRITE, forced),
        ("overwrite_no_old_family", OVERWRITE, separate),
        (
            "overwrite_without_deep_routes",
            OVERWRITE,
            separate
            | {
                "deep_pointer_mode": "off",
                "packet_address_reuse_prefix": None,
                "packet_address_flow_bias": False,
            },
        ),
    ]
    results = {"baseline_address_lineage": address_lineage(source)}
    for label, contract, overrides in probes:
        options = original | {"memory_contract": contract} | overrides
        kwargs = args_to_build_kwargs(**options, output_json=str(args.out / f"{label}.ssa.json"))
        try:
            tape, stats = build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
        except (RuntimeError, ValueError) as error:
            results[label] = {"first_refusal": str(error)}
            continue
        digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        results[label] = {
            "pre_retime_sha256": digest,
            "matches_pinned_929_native_parent": digest == source["physical_postpass"]["parent_instruction_sha256"],
            "budget_exceeded": stats["budget_exceeded"],
            "bundle_positions": len(tape),
            "issues": Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots),
        }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
