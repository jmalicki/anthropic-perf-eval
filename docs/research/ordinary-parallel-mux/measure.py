"""Generate and verify the parallel mux choices on the ordinary native reserve plan."""

import argparse
from collections import Counter
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path

PLAN = Path("docs/studies/stage1-graded-883-plan.json")
ORDINARY = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
ARMS = {"baseline": None, "forced": "parallel-mux-fma", "offered": "parallel-mux-delta"}
SEEDS = (123, 9241)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def build(arm, directory, export_model):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    from solver.emission_plan import expand_plan

    directory = directory.resolve()
    directory.mkdir(exist_ok=True)
    plan = json.loads(PLAN.read_bytes())
    height, groups, rounds = (plan[key] for key in ("forest_height", "groups", "rounds"))
    batch = 8 * groups
    opts = plan["build_options"] | dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    if ARMS[arm] is not None:
        opts["transform"] = [*opts["transform"], ARMS[arm]]
    if export_model:
        opts.update(
            use_greedy=False,
            cpsat_workers=1,
            cpsat_random_seed=0,
            cpsat_deterministic_time=2,
            force_zero_gap=True,
            cpsat_split_shift_hint=True,
            cpsat_greedy_bounds="policy-only",
            cpsat_greedy_alap_slack="none",
            cpsat_makespan_rows="floor",
            cpsat_compact_precedence=False,
        )
        os.environ.update(
            CPSAT_EXPORT_ONLY="1",
            CPSAT_EXPORT_MODEL=str(directory / "model.pb"),
            SCHEDULER_EXPORT_ON_ERROR_PATH=str(directory / "error.ssa.json"),
        )
    kwargs = args_to_build_kwargs(
        emission_plan=expand_plan(plan, rounds, groups, height),
        output_json=str(directory / "ssa.json"),
        use_git_sha=False,
        **opts,
    )
    supported = inspect.signature(build_tick_tock_kernel_ssa).parameters
    unsupported = {k for k, v in kwargs.items() if k not in supported and v not in (None, False, [], {})}
    require(not unsupported, f"unsupported source options: {sorted(unsupported)}")
    try:
        tape, stats = build_tick_tock_kernel_ssa(
            **({k: v for k, v in kwargs.items() if k in supported} | {"verbose": True})
        )
    except RuntimeError as error:
        if not export_model or "CP-SAT export-only: model written without solving" not in str(error):
            raise
    else:
        require(not export_model, "native compiler did not stop after export")
        save_kernel_to_json(tape, directory / "kernel.json", height, batch, rounds, 123, memory_contract="graded")
        (directory / "stats.json").write_text(json.dumps(stats, indent=2, sort_keys=True, default=str) + "\n")


def counts(source):
    return Counter(
        ((op.get("source_info") or {}).get("round"), op["opcode"])
        for op in source["ssa_ops"]
        if op["opcode"] in ("vselect", "demanded_packet_select", "select_choice")
    )


def certified_displacements(source):
    """Check the two inner branch differences in canonical ordered SSA on both ABIs."""
    import numpy as np

    from verification.kernel_dataflow import normalize_ssa_placement, ssa_values
    from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, recorded_shape

    source = normalize_ssa_placement(source)
    defs = {int(op["dest"][1:].split("_")[0]): op for op in source["ssa_ops"] if op["dest"]}
    shape = recorded_shape(source)
    require(shape is not None, "archive has no input shape")

    def triplet(op):
        if op.get("engine") != "flow" or op.get("opcode") != "vselect":
            return None
        srcs = op["srcs"]
        if len(srcs) != 3 or not all("VReg" in arg for arg in srcs):
            return None
        return tuple(arg["VReg"]["id"] for arg in srcs)

    common = []
    for op in source["ssa_ops"]:
        if args := triplet(op):
            a, b = [triplet(defs.get(reg, {})) for reg in args[1:]]
            if a and b and a[0] == b[0]:
                common.append(((op.get("source_info") or {})["round"], args[0], a, b))
    reports = []
    for upstream in (False, True):
        layout = Layout.from_params(*shape, upstream=upstream)
        terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
        words = ssa_values(source, terms, _TemporalMemory(terms)).values
        require(not terms.traps, "canonical ordered memory source failed")
        rows = Counter()
        for round_no, pred, left, right in common:
            require(all(terms.is_bool(w) for w in words[pred]), "outer predicate must be Boolean")
            differences = {
                terms.const_value(terms.binop("-", a, b))
                for l, r in zip(left[1:], right[1:], strict=True)
                for a, b in zip(words[l], words[r], strict=True)
            }
            require(len(differences) == 1 and None not in differences, "input-dependent or unequal displacement")
            (word,) = differences
            delta = word if word < 2**31 else word - 2**32
            rows[round_no, delta] += 1
        require(rows == {(3, -12): 30, (5, -6): 8, (14, -12): 32}, "unexpected displacement census")
        reports.append(
            {
                "header_words": layout.forest_p,
                "round_displacement_count": [(*row, n) for row, n in sorted(rows.items())],
            }
        )
    return reports


def native_menu(directory, expected):
    from ortools.sat import cp_model_pb2

    source = json.loads((directory / "error.ssa.json").read_bytes())
    selectors = [
        (ix, op["id"], round_no)
        for ix, op in enumerate(source["ssa_ops"])
        if op["opcode"] == "select_choice" and (round_no := (op.get("source_info") or {}).get("round")) in expected
    ]
    require(Counter(r for _, _, r in selectors) == expected, "native menu differs from the measured eligible sites")
    raw = (directory / "model.pb").read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(raw)
    domains = {var.name: list(var.domain) for var in model.variables}
    require(all(domains[f"select_choice_{ix}"] == [0, 1] for ix, _, _ in selectors), "expected free R5 Booleans")
    return {
        "model_sha256": sha256(raw).hexdigest(),
        "variables": len(model.variables),
        "constraints": len(model.constraints),
        "free_selects_by_round": {r: [op_id for _, op_id, rr in selectors if rr == r] for r in expected},
    }


def inspect_controls(directory, expected):
    from scripts.memory_contract_report import report
    from solver.count_bounds.replay import simulate_samples
    from verification.kernel_dataflow import check, format_report
    from verification.ssa_equivalence import check_temporal_equivalence

    arms = {}
    baseline = None
    for name in ARMS:
        folder = directory / name
        raw = (folder / "ssa.json").read_bytes()
        source = json.loads(raw)
        kernel = json.loads((folder / "kernel.json").read_bytes())
        tape = kernel["instrs"]
        digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        ports = Counter(e for bundle in tape for e, slots in bundle.items() for _ in slots)
        physical = simulate_samples(kernel, seeds=SEEDS)
        require(physical["cycles"] == len(tape), "incorrect counted cycle length")
        dataflow = check(kernel, source)
        require(dataflow.ok, format_report(dataflow))
        frame = report(folder / "kernel.json", layouts="all")
        require(frame["ok"], str(frame["violations"]))

        by_operation = counts(source)
        shallow = {r: by_operation[r, "demanded_packet_select"] for r in (4, 6, 8, 15)}
        require(shallow == {4: 64, 6: 64, 8: 64, 15: 64}, "shallow parity coverage differs")
        require(by_operation[8, "vselect"] == by_operation[8, "select_choice"] == 0, "unexpected R8 mux")
        equivalence = []
        if name == "baseline":
            require(digest == ORDINARY, "ordinary greedy control differs from the pinned tape")
            baseline = source
        else:
            results = check_temporal_equivalence(baseline, source, samples=2, timeout_ms=100)
            require(all(row.ok for row in results), f"{name}: full-frame proof did not complete")
            equivalence = [
                {"header_words": row.layout.forest_p, "proved_words": row.proved_words, "z3_queries": row.stats.queries}
                for row in results
            ]
        mux_ids = {
            op["id"]
            for op in source["ssa_ops"]
            if op["opcode"] == "select_choice" and (op.get("source_info") or {}).get("round") in (3, 5, 14)
        }
        chosen = Counter(op["opcode"] for op in source["ops"] if op.get("from_select_choice") in mux_ids)
        arms[name] = {
            "ssa_sha256": sha256(raw).hexdigest(),
            "instructions_sha256": digest,
            "cycles": physical["cycles"],
            "ports": ports,
            "arithmetic_lanes": ports["alu"] + 8 * ports["valu"],
            "peak_scratch_words": source["peak_live_words"],
            "demanded_parity_selects": shallow,
            "source_vselects": {r: by_operation[r, "vselect"] for r in (3, 5, 14)},
            "select_choices": {r: by_operation[r, "select_choice"] for r in (3, 5, 14)},
            "lowered_new_select_choices": chosen,
            "temporal": equivalence,
            "physical_samples": physical["samples"],
        }
    return {
        "arms": arms,
        "ordinary_displacements": certified_displacements(baseline),
        "native_offered_menu": native_menu(directory / "offered-export", expected),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    produce = modes.add_parser("build")
    produce.add_argument("arm", choices=ARMS)
    produce.add_argument("output", type=Path)
    produce.add_argument("--export-model", action="store_true")
    check = modes.add_parser("check")
    check.add_argument("directory", type=Path)
    check.add_argument("--original-matcher", action="store_true")
    args = parser.parse_args()
    if args.mode == "build":
        build(args.arm, args.output, args.export_model)
    else:
        print(
            json.dumps(
                inspect_controls(args.directory, {5: 8} if args.original_matcher else {3: 30, 5: 8, 14: 32}),
                indent=2,
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
