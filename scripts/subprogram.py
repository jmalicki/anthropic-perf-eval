"""Cut a sub-program out of the compiler's SSA program and schedule it with the production CP-SAT
model (solver/subprogram.py, scheduler_rs kernel_builder/subprogram.rs).

    # The chain cone (depth-5..9 tree access of groups [0, G), back to the hash outputs)
    uv run python -m scripts.subprogram cone SCHED.json --groups 1 --out cut.json

    # Superset check: pin a control run's complete schedule in the (feature) model
    uv run python -m scripts.subprogram reference CONTROL_CUT_SCHED.json --cut cut.json --out fixed_cut.json

    # Schedule it: same options as the build that wrote SCHED.json
    uv run python -m scripts.subprogram schedule --options OPTS.json [--plan PLAN.json] \\
        --cut cut.json --out-json cut_sched.json --save-kernel cut_kernel.json \\
        --cpsat-deterministic-time 10 [--workers 8]

`schedule` prints the schedule length, the solver's bound (`lb_cycles`; equal to the length only
when the solve proved it for this model), the cut's live-ins / live-outs and the dataflow replay
verdict (verification/kernel_dataflow.py: the lowered cut equals its SSA program for all inputs,
live-ins as unknown words). Op ids in a cut are those of SCHED.json's `ssa_ops`: the program must be
built with the same options (and extension) for them to match.
"""

from __future__ import annotations

import argparse
import json
import sys

# The chain cone stops at these phases (their values are live-ins), as the hand fragment does.
CONE_STOP_PHASES = {"hash", "load_data", "init", None}
CONE_LIVE_IN_OPCODES = {"const_choice", "vbroadcast", "const"}


def chain_cone(sched: dict, groups: int, rounds: range = range(5, 10)) -> list[int]:
    """Op ids of the tree-access cone of groups [0, groups) over `rounds`: its XOR heads and stores,
    closed backwards over dep_ids, stopping at hash / load / init ops, rounds before the first,
    constants and broadcasts (live-ins, as in the hand fragment)."""
    ops = {o["id"]: o for o in sched["ssa_ops"]}

    def info(o):
        si = o.get("source_info") or {}
        return si.get("round"), si.get("phase"), si.get("group")

    heads = [
        o["id"]
        for o in ops.values()
        if info(o)[0] in rounds
        and info(o)[1] == "tree_access"
        and info(o)[2] in range(groups)
        and (o["opcode"] == "^" and o["engine"] in ("alu", "valu") or o["engine"] == "store")
    ]
    seen: set[int] = set()
    stack = list(heads)
    while stack:
        i = stack.pop()
        if i in seen or i not in ops:
            continue
        o = ops[i]
        rnd, phase, _ = info(o)
        if phase in CONE_STOP_PHASES or rnd is None or rnd < rounds.start or o["opcode"] in CONE_LIVE_IN_OPCODES:
            continue
        seen.add(i)
        stack.extend(o.get("dep_ids") or [])
    return sorted(seen)


def cmd_cone(args) -> int:
    sched = json.load(open(args.sched))
    cut = {"ops": chain_cone(sched, args.groups, range(args.first_round, args.last_round + 1))}
    text = json.dumps(cut)
    if args.out:
        open(args.out, "w").write(text)
    else:
        print(text)
    print(f"{len(cut['ops'])} ops", file=sys.stderr)
    return 0


DERIVE_NAMES = {"+": "add", "-": "sub", "*": "mul", "<<": "shl"}


def fixed_reference(sched: dict, cut_ops: list[int]) -> dict:
    """The complete schedule a scheduler JSON records for the ops of `cut_ops`, as a cut's `fixed`
    reference: cycles, shifted lanes, select and const encodings; cut ops the run did not keep
    (dead) are listed as dead. Raises if an ALU-derived constant matches no single alternative."""
    ssa = {o["id"]: o for o in sched["ssa_ops"]}
    wanted = set(cut_ops)
    fixed = {
        "cycles": {},
        "shifted_alu_cycles": {},
        "select_fma": [],
        "const_add_imm": [],
        "const_alu_derive": {},
        "dead": [],
    }
    for i in sorted(wanted):
        o = ssa.get(i)
        if o is None or o["cycle"] is None or o["cycle"] < 0:
            fixed["dead"].append(i)
        else:
            fixed["cycles"][str(i)] = o["cycle"]
    for i, lanes in (sched.get("shifted_alu_cycles") or {}).items():
        if int(i) in wanted:
            fixed["shifted_alu_cycles"][str(i)] = lanes
    for op in sched.get("ops", ()):
        sel, const = op.get("from_select_choice"), op.get("from_const_choice")
        if sel in wanted and op["opcode"] == "multiply_add" and sel not in fixed["select_fma"]:
            fixed["select_fma"].append(sel)
        if const in wanted:
            if op["engine"] == "flow":
                fixed["const_add_imm"].append(const)
            elif op["engine"] == "alu":
                name = DERIVE_NAMES.get(op["opcode"])
                alts = [
                    e
                    for e in ssa[const].get("const_encodings") or ()
                    if e.get("enc") == "alu" and e.get("opcode") == name
                ]
                if len({tuple(e["producers"]) for e in alts}) != 1:
                    raise ValueError(f"const op {const}: {len(alts)} ALU alternatives match {op['opcode']}")
                left, right = alts[0]["producers"]
                fixed["const_alu_derive"][str(const)] = {"left": left, "right": right, "opcode": op["opcode"]}
    return fixed


def cmd_reference(args) -> int:
    sched = json.load(open(args.sched))
    cut = json.load(open(args.cut))
    cut["fixed"] = fixed_reference(sched, cut["ops"])
    text = json.dumps(cut)
    if args.out:
        open(args.out, "w").write(text)
    else:
        print(text)
    return 0


def cmd_schedule(args) -> int:
    from solver.subprogram import schedule_ssa_subprogram
    from verification.kernel_dataflow import check, format_report

    options = json.load(open(args.options)) if args.options else {}
    if args.plan:
        from solver.emission_plan import expand_plan

        plan = json.load(open(args.plan))
        options["emission_plan"] = expand_plan(
            plan, options.get("rounds", 16), options.get("batch_size", 256) // 8, options.get("forest_height", 10)
        )
    cut = json.load(open(args.cut))
    if args.scratch_budget is not None:
        cut["scratch_budget"] = args.scratch_budget
    tuning = (
        json.loads(options.get("cpsat_tuning_json") or "{}")
        if isinstance(options.get("cpsat_tuning_json"), str)
        else {}
    )
    if args.workers is not None:
        tuning["workers"] = args.workers
    if tuning:
        options["cpsat_tuning_json"] = json.dumps(tuning)
    options["cpsat_deterministic_time"] = args.cpsat_deterministic_time
    options.setdefault("cpsat_time_limit", args.cpsat_time_limit)
    instrs, stats = schedule_ssa_subprogram(cut, output_json=args.out_json, verbose=args.verbose, **options)
    if args.save_kernel:
        json.dump({"instrs": instrs}, open(args.save_kernel, "w"))
    lb = stats.get("lb_cycles")
    proved = lb is not None and lb == stats["cycles"]
    stop = stats.get("cpsat_stop")
    incomplete = stop in ("wall-clock backstop", "early stop")
    status = "OPTIMAL (bound = length, this model)" if proved else "FEASIBLE"
    if incomplete:
        status = f"INCOMPLETE ({stop})"
    summary = {
        "cycles": stats["cycles"],
        "lb_cycles": lb,
        "lb_scope": stats.get("lb_scope"),
        "status": status,
        "ops": len(cut["ops"]),
        "live_ins": len(stats.get("subprogram_live_ins", {})),
        "live_outs": len(stats.get("subprogram_live_outs", {})),
        "peak_live": stats.get("peak_live"),
        "cpsat_status": stats.get("cpsat_status"),
        "cpsat_stop": stats.get("cpsat_stop"),
        "dtime": stats.get("cpsat_deterministic_time"),
        "wall": stats.get("cpsat_wall_secs"),
        "vars": stats.get("cpsat_variables"),
        "constraints": stats.get("cpsat_constraints"),
        "valu_shifted": stats.get("valu_shifted"),
    }
    if args.out_json:
        context = json.load(open(args.context)) if args.context else None
        report = check(instrs, json.load(open(args.out_json)), context=context)
        summary["dataflow"] = "PROVED" if report.ok else "FAILED"
        if not report.ok:
            print(format_report(report), file=sys.stderr)
    print(json.dumps(summary))
    if summary.get("dataflow", "PROVED") != "PROVED":
        return 1
    return 2 if incomplete else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cone", help="write the chain cone of a scheduler JSON as a cut")
    c.add_argument("sched")
    c.add_argument("--groups", type=int, required=True)
    c.add_argument("--first-round", type=int, default=5)
    c.add_argument("--last-round", type=int, default=9)
    c.add_argument("--out")
    c.set_defaults(func=cmd_cone)
    r = sub.add_parser("reference", help="add a control run's complete schedule to a cut as its `fixed` reference")
    r.add_argument("sched", help="scheduler JSON of the control run (same op ids)")
    r.add_argument("--cut", required=True)
    r.add_argument("--out")
    r.set_defaults(func=cmd_reference)
    s = sub.add_parser("schedule", help="schedule a cut with the production CP-SAT model")
    s.add_argument("--options", help="build options JSON (build_kernel_with_args overrides)")
    s.add_argument("--plan", help="emission plan JSON (expanded with the options' shape)")
    s.add_argument("--cut", required=True)
    s.add_argument("--out-json")
    s.add_argument("--save-kernel")
    s.add_argument("--context", help="the whole program's scheduler JSON: live-ins replay as its definitions")
    s.add_argument("--scratch-budget", type=int)
    s.add_argument("--workers", type=int)
    s.add_argument("--cpsat-deterministic-time", type=float, default=10.0)
    s.add_argument("--cpsat-time-limit", type=float, default=600.0, help="wall-clock backstop")
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(func=cmd_schedule)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
