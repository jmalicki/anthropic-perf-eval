"""CLI: ``bounds`` (certificate), ``solve`` (reduced exact Stage 2), ``compare`` (unrestricted vs
reduced: optimum, the set of optimal encoding vectors, model sizes)."""

from __future__ import annotations

import argparse
import gzip
import json
import sys

from . import fold, offline
from .upper import greedy_schedule, upper_bound
from .instance import load


def reduced(inst, cert):
    fi, fb, rep = fold.fold(inst, cert["restrictions"])
    if fi is None:
        raise RuntimeError(f"proved restrictions leave no solution at U={cert['U']}: {rep['facts'][-1:]}")
    return fi, fb, rep


def compare(inst, cert, time_limit=30.0):
    """Optimum and optimal encoding vectors of the unrestricted and the reduced model."""
    from . import stage2

    fi, fb, rep = reduced(inst, cert)
    # single-alternative sites are constants on both sides: folding them restricts nothing
    opt_u, vecs_u, sizes_u = stage2.optimal_choice_set(inst, fold_singletons=True, time_limit=time_limit)
    opt_r, vecs_r, sizes_r = stage2.optimal_choice_set(
        fi, fb, fold_singletons=True, check_inst=inst, time_limit=time_limit
    )
    key = lambda v: tuple(sorted(v.items()))  # noqa: E731
    return dict(
        optimum=[opt_u, opt_r],
        optimal_vectors=[len(vecs_u), len(vecs_r)],
        same_set={key(v) for v in vecs_u} == {key(v) for v in vecs_r},
        sizes=dict(unrestricted=sizes_u, reduced=sizes_r),
        fold=rep,
        vectors_unrestricted=vecs_u,
        vectors_reduced=vecs_r,
    )


SIZE_KEYS = ("variables", "constraints", "encoding_literals", "optional_intervals")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m solver.count_bounds", description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["bounds", "solve", "compare", "physical-region", "plan-parity"])
    ap.add_argument("instance", help="instance JSON, or with --window a scheduler output JSON")
    ap.add_argument(
        "--window",
        help="T0:T1: cut the instance from the scheduler output JSON's source cycles "
        "[T0, T1) (from-ssa); U defaults to the window's source placement",
    )
    ap.add_argument(
        "--const-forms",
        default="load,add_imm",
        help="with --window: ConstChoice encodings offered, comma separated; add `alu` for the "
        "emitter's ALU derivations (const_forms.py)",
    )
    ap.add_argument(
        "--address-forms",
        action="store_true",
        help="discover address-form alternatives alongside the window’s other choices",
    )
    ap.add_argument("--write-instance", help="with --window: save the cut instance here")
    ap.add_argument(
        "--upper",
        choices=["greedy", "exact", "greedy-then-exact", "source"],
        default=None,
        help="how U is obtained (always a validated feasible schedule)",
    )
    ap.add_argument("--time-limit", type=float, default=10.0, help="per CP-SAT solve, seconds")
    ap.add_argument("--det-time", type=float, default=5.0, help="per CP-SAT solve, deterministic time")
    ap.add_argument("--out", help="write the result JSON here")
    ap.add_argument("--offline", action="store_true", help="use checked static row proofs instead of endpoint solves")
    ap.add_argument("--proof-in", help="verify and reuse an offline certificate from bounds")
    ap.add_argument("--setup-source", help="compatible source instance for constructive upper-witness reuse")
    ap.add_argument("--setup-schedule", help="validated schedule of that compatible source instance")
    ap.add_argument(
        "--parity-site",
        action="append",
        default=[],
        metavar="ROUND:GROUP",
        help="with plan-parity: request an admitted structural site instead of count selection",
    )
    a = ap.parse_args(argv)
    if a.cmd == "plan-parity":
        from .parity_forward import make_plan

        try:
            requested = {tuple(map(int, site.split(":"))) for site in a.parity_site} or None
            with open(a.instance) as f:
                plan = make_plan(json.load(f), requested=requested, deterministic_time=a.det_time)
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        output = json.dumps(plan, indent=2)
        if a.out:
            from pathlib import Path

            Path(a.out).write_text(output + "\n")
        else:
            print(output)
        return 0
    if a.parity_site:
        ap.error("--parity-site requires plan-parity")
    if a.cmd == "physical-region":
        from .physical_region import solve

        if (
            a.window
            or a.proof_in
            or a.upper
            or a.address_forms
            or a.write_instance
            or a.setup_source
            or a.setup_schedule
        ):
            ap.error("physical-region reads a witnessed physical region and its embedded source placement")
        opener = gzip.open if a.instance.endswith(".gz") else open
        with opener(a.instance, "rt") as f:
            region = json.load(f)
        try:
            result, plan = solve(region, limit=a.det_time)
        except ValueError as exc:
            print(f"physical region refused: {exc}", file=sys.stderr)
            return 2
        if a.out:
            with open(a.out, "w") as f:
                json.dump({"report": result, "schedule": plan}, f, indent=1)
        print(f"physical region {result['status']}, consumer={result.get('consumer')}, model={result['sizes']}")
        return 0 if plan is not None else 2
    if bool(a.setup_source) != bool(a.setup_schedule):
        ap.error("--setup-source and --setup-schedule must be supplied together")
    if a.setup_source and a.upper is not None:
        ap.error("--setup-source selects the upper witness; omit --upper")
    setup_source = None
    if a.setup_source:
        with open(a.setup_schedule) as f:
            source_schedule = json.load(f)
        setup_source = (load(a.setup_source), source_schedule.get("schedule", source_schedule))
    if a.proof_in:
        a.offline = True
    if not a.offline:
        from . import bounds

    if a.offline and a.upper not in (None, "greedy", "source"):
        ap.error("offline proof uses the source placement or greedy witness")
    if a.address_forms and not a.window:
        ap.error("--address-forms requires --window and a baseline scheduler JSON")
    source = None
    if a.window:
        from . import from_ssa

        t0, t1 = (int(x) for x in a.window.split(":"))
        try:
            inst, source, rep = from_ssa.cut_file(
                a.instance,
                t0,
                t1,
                a.write_instance,
                forms=tuple(a.const_forms.split(",")),
                address_forms=a.address_forms,
            )
        except from_ssa.CutRefused as exc:
            print(f"cut refused, nothing derived or imposed: {exc}")
            if a.out:
                with open(a.out, "w") as f:
                    json.dump({"refused": str(exc), "window": [t0, t1], "restrictions": {}}, f, indent=1)
            return 2
        print(
            f"cut {a.instance} [{t0}, {t1}): {rep['ops']} ops, choice sites {rep['choice_sites']}, "
            f"source placement {rep['source_makespan']} cycles (validated)"
        )
    else:
        if a.upper == "source":
            ap.error("--upper source needs --window")
        inst = load(a.instance)
    if setup_source is not None:
        try:
            if a.offline:
                witness = upper_bound(inst, setup_source=setup_source)["schedule"]
            else:
                cert = bounds.derive(inst, time_limit=a.time_limit, det_time=a.det_time, setup_source=setup_source)
        except ValueError as exc:
            print(f"setup witness refused: {exc}", file=sys.stderr)
            return 2
    elif a.offline:
        witness = source if source is not None and a.upper != "greedy" else greedy_schedule(inst)
    else:
        if source is not None and a.upper in (None, "source"):
            cert = bounds.derive(
                inst,
                time_limit=a.time_limit,
                det_time=a.det_time,
                schedule=source,
                schedule_source="source window placement",
            )
        else:
            method = a.upper or "greedy-then-exact"
            cert = bounds.derive(inst, method, a.time_limit, a.det_time)
    if not a.offline and source is not None and cert["U"] is not None and source["makespan"] <= cert["U"]:
        bounds.check_contains(cert, source["encoding"])
    if a.offline:
        try:
            if a.proof_in:
                with open(a.proof_in) as f:
                    proof = json.load(f)
            else:
                proof = offline.derive(inst, witness)
            checked = offline.assess(inst, witness, proof)
        except ValueError as exc:
            print(f"offline proof refused: {exc}", file=sys.stderr)
            return 2
        cert = {
            "U": checked["upper"],
            "restrictions": checked["restrictions"],
            "lower_bound": checked["lower_bound"],
            "proof": proof,
        }
    if a.cmd == "bounds" and a.offline:
        result = proof
        print(f"{inst.get('name')} checked offline proof, U={cert['U']}, lower bound={cert['lower_bound']}")
        print("restrictions:", json.dumps(cert["restrictions"]))
    elif a.cmd == "bounds":
        result = cert
        print(f"{inst.get('name')} sha256 {inst['_sha256'][:12]}  U={cert['U']} ({cert['U_source']})")
        for name, r in cert["endpoints"].items():
            print(
                f"  {name:28s} [{r['min']['proved']}, {r['max']['proved']}]  eligible {r['eligible']}"
                f"  ({r['min']['status']}/{r['max']['status']})"
            )
        print("restrictions:", json.dumps(cert["restrictions"]))
    elif a.cmd == "solve":
        from . import stage2

        fi, fb, rep = reduced(inst, cert)
        r = stage2.solve(
            fi,
            fb,
            upper=cert["U"] if a.offline else None,
            fold_singletons=True,
            check_inst=inst,
            time_limit=a.time_limit,
            det_time=a.det_time,
        )
        result = dict(
            certificate=cert,
            fold=rep,
            solve={k: r.get(k) for k in ("status", "value", "sizes", "validation")},
            schedule=r.get("schedule"),
        )
        if a.address_forms and r.get("validation", {}).get("ok"):
            from scripts.address_forms_producer import materialise

            encoding = r["schedule"]["encoding"]
            addresses = {s["id"]: encoding[s["id"]] for s in inst["sites"] if s["cohort_key"] == "three_bit_address"}
            with open(a.instance) as f:
                result["address_build_options"] = materialise(addresses, json.load(f))
        print(
            f"{inst.get('name')} reduced Stage 2: {r['status']} value {r.get('value')} "
            f"valid {r.get('validation', {}).get('ok')} sizes {[r['sizes'][k] for k in SIZE_KEYS]}"
        )
    else:
        result = dict(certificate=cert, compare=compare(inst, cert, a.time_limit))
        c = result["compare"]
        print(
            f"{inst.get('name')} U={cert['U']}: optimum {c['optimum']}, optimal vectors {c['optimal_vectors']}, "
            f"same set {c['same_set']}"
        )
        for side in ("unrestricted", "reduced"):
            print(f"  {side:12s} " + " ".join(f"{k}={c['sizes'][side][k]}" for k in SIZE_KEYS))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
