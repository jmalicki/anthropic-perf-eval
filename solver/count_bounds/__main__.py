"""CLI: ``bounds`` (certificate), ``solve`` (reduced exact Stage 2), ``compare`` (unrestricted vs
reduced: optimum, the set of optimal encoding vectors, model sizes)."""
from __future__ import annotations

import argparse
import json
import sys

from . import bounds, fold, stage2
from .instance import load


def reduced(inst, cert):
    fi, fb, rep = fold.fold(inst, cert["restrictions"])
    if fi is None:
        raise RuntimeError(f"proved restrictions leave no solution at U={cert['U']}: {rep['facts'][-1:]}")
    return fi, fb, rep


def compare(inst, cert, time_limit=30.0):
    """Optimum and optimal encoding vectors of the unrestricted and the reduced model."""
    fi, fb, rep = reduced(inst, cert)
    opt_u, vecs_u, sizes_u = stage2.optimal_choice_set(inst, time_limit=time_limit)
    opt_r, vecs_r, sizes_r = stage2.optimal_choice_set(fi, fb, fold_singletons=True, check_inst=inst,
                                                       time_limit=time_limit)
    key = lambda v: tuple(sorted(v.items()))  # noqa: E731
    return dict(optimum=[opt_u, opt_r], optimal_vectors=[len(vecs_u), len(vecs_r)],
                same_set={key(v) for v in vecs_u} == {key(v) for v in vecs_r},
                sizes=dict(unrestricted=sizes_u, reduced=sizes_r), fold=rep,
                vectors_unrestricted=vecs_u, vectors_reduced=vecs_r)


SIZE_KEYS = ("variables", "constraints", "encoding_literals", "optional_intervals")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m solver.count_bounds", description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["bounds", "solve", "compare"])
    ap.add_argument("instance")
    ap.add_argument("--upper", choices=["greedy", "exact", "greedy-then-exact"], default="greedy-then-exact",
                    help="how U is obtained (always a validated feasible schedule)")
    ap.add_argument("--time-limit", type=float, default=10.0, help="per CP-SAT solve, seconds")
    ap.add_argument("--det-time", type=float, default=None, help="per CP-SAT solve, deterministic time")
    ap.add_argument("--out", help="write the result JSON here")
    a = ap.parse_args(argv)
    inst = load(a.instance)
    cert = bounds.derive(inst, a.upper, a.time_limit, a.det_time)
    if a.cmd == "bounds":
        result = cert
        print(f"{inst.get('name')} sha256 {inst['_sha256'][:12]}  U={cert['U']} ({cert['U_source']})")
        for name, r in cert["endpoints"].items():
            print(f"  {name:28s} [{r['min']['proved']}, {r['max']['proved']}]  eligible {r['eligible']}"
                  f"  ({r['min']['status']}/{r['max']['status']})")
        print("restrictions:", json.dumps(cert["restrictions"]))
    elif a.cmd == "solve":
        fi, fb, rep = reduced(inst, cert)
        r = stage2.solve(fi, fb, fold_singletons=True, check_inst=inst, time_limit=a.time_limit, det_time=a.det_time)
        result = dict(certificate=cert, fold=rep, solve={k: r.get(k) for k in ("status", "value", "sizes", "validation")},
                      schedule=r.get("schedule"))
        print(f"{inst.get('name')} reduced Stage 2: {r['status']} value {r.get('value')} "
              f"valid {r.get('validation', {}).get('ok')} sizes {[r['sizes'][k] for k in SIZE_KEYS]}")
    else:
        result = dict(certificate=cert, compare=compare(inst, cert, a.time_limit))
        c = result["compare"]
        print(f"{inst.get('name')} U={cert['U']}: optimum {c['optimum']}, optimal vectors {c['optimal_vectors']}, "
              f"same set {c['same_set']}")
        for side in ("unrestricted", "reduced"):
            print(f"  {side:12s} " + " ".join(f"{k}={c['sizes'][side][k]}" for k in SIZE_KEYS))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(result, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
