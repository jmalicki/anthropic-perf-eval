"""Price and replay D5 half-anchors with optional values-bank transfer."""

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.research.tree_packet_lease import (
    carry_witness,
    cover_original_words,
    geometry_witness,
    options,
    records,
    system_work,
)
from scripts.study_bank_pointer import simulator_check
from solver.count_bounds.providers import Port, Problem, Provider, Setup, Work, validate_cover
from solver.count_bounds.record_layouts import choose, unplaced_schedule
from verification.kernel_dataflow import check

BANK_OFFSET = 200
DIRECT = Work(alu=16, valu=1, flow=1)
ROUTED = Work(valu=1, flow=1, load=1, store=12)


def recipe(groups=(), *, half=True, four=False):
    result = records(40, 1040, four_pointers=four, tree_first=True, forward_d7=True)
    if half:
        result[1].update(
            fields=[2, 3, 4], lookbehind=False, anchor={"field": 0, "target_depth": 7, "half_anchors": True}
        )
        if groups:
            result[1]["anchor_banks"] = [{"offset": BANK_OFFSET, "users": list(groups)}]
    return result


def witness(graph, users):
    """Check producer and ordered memory edges on each placed D7 pointer."""
    row_groups = {int(key): lanes for key, lanes in graph["vector_group_lanes"].items()}
    owner = {lane: vector for vector, lanes in row_groups.items() for lane in lanes}
    restore_edges = {
        edge["source"]
        for op in graph["ssa_ops"]
        if op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "store_data"
        for edge in op.get("mem_deps", ())
        if edge["kind"] == "waw"
    }
    by_group = {g: [] for g in range(32)}
    for op in graph["ssa_ops"]:
        source = op.get("source_info") or {}
        if source.get("round") in (5, 7) and source.get("group") in by_group:
            by_group[source["group"]].append(op)

    def in_round(ops, round):
        return [op for op in ops if op["source_info"]["round"] == round]

    def dest(op):
        return int(op["dest"].split("_")[0][1:])

    def src(op, index):
        return op["srcs"][index].get("VReg", {}).get("id")

    sites, transpose_count = [], 0
    for group, ops in by_group.items():
        d5, d7 = in_round(ops, 5), in_round(ops, 7)
        d5_loads = {dest(op): op for op in d5 if op["opcode"] == "vload"}
        half_lanes = {lane for vector in d5_loads for lane in row_groups[vector][:2]}
        copies = [op for op in d5 if op["opcode"] == "+" and src(op, 0) in half_lanes]
        if len(copies) != (0 if group in users else 16):
            raise ValueError(f"unexpected D5 pointer transpose count for group {group}")
        transpose_count += len(copies)
        stores = [op for op in d7 if op["opcode"] in ("store", "vstore")]
        if group not in users:
            if stores:
                raise ValueError(f"unselected D5 bank at group {group}")
            continue
        ids = {op["id"] for op in stores}
        counts = Counter(op["opcode"] for op in stores)
        if counts != {"vstore": 4, "store": 8} or not ids <= restore_edges:
            raise ValueError(f"D5 bank at group {group} lacks its complete restored stores")
        for op in stores:
            vector = src(op, 1) if op["opcode"] == "vstore" else owner.get(src(op, 1))
            if vector not in d5_loads or d5_loads[vector]["id"] not in op["dep_ids"]:
                raise ValueError(f"D5 bank store has no original packet operand at group {group}")
        reloads = [
            op
            for op in d7
            if op["opcode"] == "vload"
            and ids <= {edge["source"] for edge in op.get("mem_deps", ()) if edge["kind"] == "raw"}
        ]
        # False odd destinations beyond the eight read lanes may be disjoint
        # in the false arm. Every odd store can also target the read window.
        (reload,) = reloads
        (pointer,) = [op for op in d7 if op["opcode"] == "multiply_add" and src(op, 2) == dest(reload)]
        users_of_pointer = [op for op in d7 if op["opcode"] == "vload" and owner.get(src(op, 0)) == dest(pointer)]
        if len(users_of_pointer) != 8 or any(pointer["id"] not in op["dep_ids"] for op in users_of_pointer):
            raise ValueError(f"D5 bank does not feed one D7 packet per lane at group {group}")
        sites.append(
            {
                "group": group,
                "d7_pointer_op": pointer["id"],
                "reload_op": reload["id"],
                "stores": len(stores),
                "first_store_cycle": min(op["cycle"] for op in stores),
                "reload_cycle": reload["cycle"],
            }
        )
    return {"pointer_transpose_lanes": transpose_count, "sites": sites}


def arithmetic(counts):
    return counts["alu"] + 8 * counts["valu"]


def measure(out, name, build, physical, users=None):
    ssa = out / f"{name}.ssa.json"
    tape, stats = build_kernel_with_args(
        output_json=str(ssa), use_git_sha=False, verbose=False, **(build | {"packet_records": physical})
    )
    graph = json.loads(ssa.read_bytes())
    kernel_path = out / f"{name}.kernel.json"
    save_kernel_to_json(tape, str(kernel_path), 10, 256, 16, 123)
    kernel = json.loads(kernel_path.read_bytes())
    proof = check(kernel, graph)
    strict = subprocess.run(
        ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    (out / f"{name}.strict.log").write_text(strict.stdout + strict.stderr)
    counts = Counter(op["engine"] for op in graph["ops"])
    row = simulator_check(tape) | {
        "peak": stats["peak_live"],
        "slots": dict(counts),
        "pooled_arithmetic": arithmetic(counts),
        "geometry": geometry_witness(physical),
        "records": physical,
        "d9_carries": carry_witness(graph),
        "d8_readouts": sum(op["opcode"] == "demanded_packet_select" for op in graph["ssa_ops"]),
        "strict": strict.returncode == 0,
        "dataflow": proof.ok,
        "dataflow_findings": [f.message for f in proof.findings[:4]],
    }
    if users is not None:
        row["pointer_transfer"] = witness(graph, users)
        row["covering_replay_words"] = cover_original_words(tape, 1927, 120)
    if not row["strict"] or not row["dataflow"]:
        raise ValueError(f"{name} failed replay: {row['dataflow_findings']}")
    return row


def stage1(build, out, offered):
    with TemporaryDirectory(dir=out, prefix="unplaced-") as tmp:
        path = Path(tmp) / "graph.json"

        def work(groups):
            physical = recipe(groups)
            return asdict(system_work(unplaced_schedule(build, physical, path)))

        plain = work([])
        probe = work([offered[0]])
        collective = work(offered)
    direct, routed = asdict(DIRECT), asdict(ROUTED)
    delta = {key: routed[key] - direct[key] for key in plain}
    setup = {key: probe[key] - plain[key] - delta[key] for key in plain}
    if min(setup.values()) < 0 or any(
        collective[key] != plain[key] + len(offered) * delta[key] + setup[key] for key in plain
    ):
        raise ValueError(
            f"native emission does not factor into per-site and shared work: {plain}, {probe}, {collective}"
        )
    bank_ready = Port("restored-values-bank", "nineteen-words-and-final-overwrite")
    inputs, outputs, providers, baseline = [], [], [], []
    for group in range(32):
        incoming = Port(f"half-anchors-and-two-bits:{group}", "eight-D5-rows-and-branch-bits")
        values = Port(f"D7-pointer:{group}", "eight-physical-record-starts")
        frame = Port(f"transfer-effect:{group}", "restored-output-frame")
        inputs.append(incoming)
        outputs.extend((values, frame))
        incumbent = Provider(f"direct:{group}", (incoming,), (values, frame), DIRECT)
        providers.append(incumbent)
        baseline.append(incumbent.id)
        if group in offered:
            providers.append(
                Provider(f"bank:{group}", (incoming, bank_ready), (values, frame), ROUTED, ("bank-setup",))
            )
    inputs.append(bank_ready)
    model = Problem(
        tuple(inputs),
        tuple(outputs),
        tuple(providers),
        tuple(baseline),
        setups=(Setup("bank-setup", Work(**setup)),),
        background=Work(**{key: plain[key] - 32 * direct[key] for key in plain}),
    )
    result = choose(model)
    selected = max(result["covers"], key=lambda cover: sum(id.startswith("bank:") for id in cover), default=())
    if selected:
        validate_cover(model, selected)
    return result | {
        "shared_setup": setup,
        "direct_per_site": direct,
        "routed_per_site": routed,
        "selected_groups": sorted(int(id.split(":")[1]) for id in selected if id.startswith("bank:")),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--collective", action="store_true")
    parser.add_argument("--groups-in-flight", type=int, default=32)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    depth9 = [32 if round == 9 else 0 for round in range(16)]
    build = options() | {
        "deep_pointer_mode": "window-flow",
        "deep_pointer_prefix": depth9,
        "packet_address_reuse_prefix": depth9,
        "greedy_groups_in_flight": args.groups_in_flight,
        "packet_strided_selects": [[8, group, 2] for group in range(32)],
    }
    report = {"variants": {}}
    path = out / "summary.json"
    cases = [
        ("single-anchor", recipe(half=False), None),
        ("direct-half", recipe(), ()),
        ("bank-one", recipe([0]), (0,)),
    ]
    if args.collective:
        groups = list(range(32))
        cases.append(("bank-all", recipe(groups), groups))
    for name, physical, users in cases:
        row = measure(out, name, build, physical, users)
        report["variants"][name] = row
        path.write_text(json.dumps(report, indent=2) + "\n")
        print(name, row["cycles"], row["peak"], row["slots"], flush=True)
    report["stage1"] = stage1(build, out, list(range(32)) if args.collective else [0])
    path.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
