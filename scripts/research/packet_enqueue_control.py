"""Compare native enqueue policies on the same packet emitters and full reserve plan."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median_high
from tempfile import TemporaryDirectory
import gzip
import hashlib
import json

from scripts.memory_contract_report import report as memory_frame_report
from scripts.research.greedy_neighbourhood import ROOT, build_one
from scripts.research.terminal_two_hop_packets import configuration


def fixtures(height):
    for rounds in (8, 9):
        for layout in ("linear", "two-hop"):
            plan, options = configuration(height, rounds, layout)
            yield f"r{rounds}-{layout}", plan, options, rounds, None
    plan = json.loads((ROOT / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    yield "r16-reserve", plan, plan["build_options"], 16, plan["incumbent"]["address_encoding"]


def policies():
    fixed = dict(const_choice="load", select_choice="vselect", valu_shift="valu")
    fifo = dict(
        greedy_priority="fifo", greedy_load_priority="key", greedy_flow_priority="key", greedy_alu_priority="key"
    )
    return {
        "wavefront": {},
        "unbounded": {"greedy_groups_in_flight": 0},
        "stagger-3": {"greedy_stagger_cycles": 3},
        "tail-load": {"greedy_load_priority": "tail"},
        "fifo": fifo,
        "wavefront-fixed": fixed,
        "fifo-fixed": fifo | fixed,
        "const-load": {"const_choice": "load"},
        "native-valu": {"valu_shift": "valu"},
        "synchronous": {"greedy_split_shift": False},
        "when-full": {"greedy_shift_policy": "when-full"},
        "synchronous-when-full": {"greedy_split_shift": False, "greedy_shift_policy": "when-full"},
        "fifo-synchronous": fifo | {"greedy_split_shift": False},
        "fifo-when-full": fifo | {"greedy_shift_policy": "when-full"},
        "fifo-synchronous-when-full": fifo | {"greedy_split_shift": False, "greedy_shift_policy": "when-full"},
    }


def digest(payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def measure(plan, options, rounds, encoding, destination):
    with TemporaryDirectory() as tmp:
        row = build_one(plan, options, rounds, Path(tmp), destination.name, encoding)
        code = row.pop("instrs", None)
        row.pop("options", None)
        row.pop("build_s", None)
        if code is None:
            return row, {}
        kernel = Path(row["kernel"])
        scheduler = Path(row["scheduler_json"])
        evidence = json.loads(scheduler.read_bytes())
        row["frames_preserved"] = memory_frame_report(kernel, spec="frame-preserving", layouts="all")["ok"]
        row["operation_forms"] = dict(
            Counter(f"{engine}.{slot[0]}" for bundle in code for engine, slots in bundle.items() for slot in slots)
        )
        row["ssa_without_cycles_sha256"] = digest(
            [{key: value for key, value in op.items() if key != "cycle"} for op in evidence["ssa_ops"]]
        )
        addresses = evidence["vreg_to_addr"]
        row["assignment_sha256"] = digest(addresses)
        group_finishes: dict[int, dict[int, int]] = defaultdict(dict)
        for op in evidence["ssa_ops"]:
            src = op["source_info"]
            if src["round"] is None or src["group"] is None or op["cycle"] < 0:
                continue
            finish = group_finishes[src["round"]]
            group = src["group"]
            finish[group] = max(finish.get(group, 0), op["cycle"])
        row["round_finish_upper_medians"] = {
            round_number: median_high(finish.values()) for round_number, finish in group_finishes.items()
        }
        row["shifted_vectors"] = evidence["valu_shifted"]
        row["fragmented_vectors"] = sum(
            len(set(lanes)) > 1 for lanes in evidence.get("shifted_alu_cycles", {}).values()
        )
        saved_kernel = destination.with_suffix(".kernel.json")
        saved_kernel.write_bytes(kernel.read_bytes())
        row["kernel"] = str(saved_kernel)
        row["kernel_sha256"] = hashlib.sha256(saved_kernel.read_bytes()).hexdigest()
        saved_scheduler = destination.with_suffix(".ssa.json.gz")
        saved_scheduler.write_bytes(gzip.compress(scheduler.read_bytes(), mtime=0))
        row["scheduler_json"] = str(saved_scheduler)
        return row, addresses


def physical_summary(path):
    """Report fixed-assignment critical paths and list schedules without a solver."""
    from dataclasses import replace

    from scripts.kernel_lift import CAP, asap, check_schedule, value_dependency_graph
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
    from scripts.reschedule_kernel import greedy
    from verification.memory_alias import MemLayout

    tape = json.loads(path.read_bytes())
    layout = MemLayout.from_metadata(tape, require_complete=True)
    if "n_nodes" in tape and (type(tape["n_nodes"]) is not int or tape["n_nodes"] != layout.n_nodes):
        raise ValueError("n_nodes must agree with forest_height")
    graph = lift_tape(tape["instrs"], [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    engine_order = graph.edges.copy()
    for engine, capacity in CAP.items():
        issued = [i for i, op in enumerate(graph.ops) if op.engine == engine]
        for earlier, later in zip(issued, issued[1:]):
            engine_order.setdefault((earlier, later), 0)
        for earlier, later in zip(issued, issued[capacity:]):
            engine_order[earlier, later] = max(engine_order.get((earlier, later), 0), 1)
    calendars = {
        "same_engine_order": asap(replace(graph, edges=engine_order)),
        "source_priority": greedy(graph, "original"),
        "tail_priority": greedy(graph, "height"),
    }
    for name, starts in calendars.items():
        if errors := check_schedule(graph, starts):
            raise ValueError(f"{name} calendar violates the lifted tape: {errors[0]}")
    values = value_dependency_graph(graph)
    return {
        "kernel": str(path),
        "source": max(op.cycle for op in graph.ops) + 1,
        "physical_floor": max(asap(graph)) + 1,
        "value_edges_floor": max(asap(values)) + 1,
        "physical_edges": len(graph.edges),
        "value_edges": len(values.edges),
        "memory_edges": len(graph.memory),
        **{name: max(starts) + 1 for name, starts in calendars.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--out", type=Path)
    action.add_argument("--physical", nargs="+", type=Path, help="existing tapes for fixed-assignment analysis")
    parser.add_argument("--height", type=int, choices=(8, 10), default=8)
    parser.add_argument("--fixture", choices=("r8-linear", "r8-two-hop", "r9-linear", "r9-two-hop", "r16-reserve"))
    modes = policies()
    parser.add_argument("--policy", nargs="+", choices=modes)
    args = parser.parse_args()
    if args.physical:
        for path in args.physical:
            print(json.dumps(physical_summary(path)), flush=True)
        return 0
    args.out.mkdir(parents=True)
    selected = args.policy or modes
    verified = True
    built = False
    for fixture, plan, options, rounds, encoding in fixtures(args.height):
        if args.fixture and fixture != args.fixture:
            continue
        controls = {}
        for policy, override in modes.items():
            if policy not in selected:
                continue
            path = args.out / f"{fixture}-{policy}"
            row, addresses = measure(plan, options | override, rounds, encoding, path)
            fixed = policy.endswith("fixed")
            if not addresses:
                print(json.dumps({"fixture": fixture, "policy": policy, "built": False, **row}), flush=True)
                continue
            built = True
            if policy in ("wavefront", "wavefront-fixed"):
                controls[fixed] = addresses
            elif previous := controls.get(fixed):
                row["different_scratch_addresses"] = sum(
                    previous.get(key) != addresses.get(key) for key in previous.keys() | addresses.keys()
                )
            verified &= bool(
                row.get("passed") and row.get("proved") and row.get("frames_preserved") and not row.get("invalid")
            )
            print(json.dumps({"fixture": fixture, "policy": policy, "built": True, **row}), flush=True)
    return 0 if built and verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
