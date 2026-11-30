"""Acceptance harness for the vertical slice (Stage 1 restrictions, Stage 2 selection, kernel).

A ``Producer`` supplies a choice instance and, optionally, a ``materialise`` callable that turns
the chosen encoding (and Stage 2's schedule) into a kernel. ``accept`` then checks, on that one
instance:

  O  the exhaustive oracle (``oracle.py``: every assignment, solved exactly, independent
     formulation) and the unrestricted Stage 2 agree on the optimum AND on the full set of optimal
     assignments (this validates Stage 2 itself against the oracle);
  A  for each way of getting U, every optimal assignment satisfies the Stage 1 certificate
     (every proved endpoint and restriction), and U >= optimum. Ties are included: the oracle's set is
     the full set of optima;
  B  the Stage 2 selection with the certificate folded in is OPTIMAL, its value equals the oracle
     optimum, its schedule validates against the ORIGINAL instance, its assignment is in the
     oracle's optimal set, and the reduced model's set of optimal assignments equals the oracle's;
  C  when a materialiser is given, the kernel replays correctly (``replay.replay``: simulator on both
     header layouts and two seeds, plus ``verification.kernel_dataflow``).

Independence limits. The oracle shares with Stage 2 (a) the instance format and its reading
(``validate.required``), (b) the ``validate`` checker, and (c) the scratch rule: values are rectangles
in (time, address) under ``NoOverlap2D`` with lifetime ``[write, max(last read, write + 1))``. A bug in
(a)-(c) would be common to both and invisible here. What differs is the rest: time-indexed slots and
precedences, no encoding literals or optional intervals. Also, this Python instance model is not the
Rust CP-SAT model: when a forced Rust run disagrees with the oracle, report it with the model
features that differ (see ``docs/research/acceptance_harness.md``), not as a pass or fail of either.

Failures raise ``AcceptanceFailure`` naming the check and the offending assignment. Statuses other
than OPTIMAL/INFEASIBLE raise from the underlying solvers: nothing is concluded from a timeout.
"""
from __future__ import annotations

import dataclasses
from typing import Callable, Optional

from . import bounds, fold, oracle, stage2
from .instance import site_id


class AcceptanceFailure(AssertionError):
    pass


@dataclasses.dataclass
class Producer:
    name: str
    instance: Callable[[], dict]
    # materialise(inst, encoding, schedule) -> (kernel_json_path, scheduler_json_path)
    materialise: Optional[Callable] = None
    uppers: tuple = ("greedy", "exact")
    note: str = ""


def _key(enc):
    return tuple(sorted((str(k), v) for k, v in enc.items()))


def accept(producer: Producer, time_limit=60.0) -> dict:
    inst = producer.instance()
    report = dict(producer=producer.name, sha256=inst.get("_sha256"), checks=[])
    orc = oracle.exhaustive(inst, time_limit=time_limit)
    opt, opt_set = orc["optimum"], {_key(e) for e in orc["optimal"]}
    report.update(optimum=opt, n_assignments=orc["n_assignments"], n_optimal=len(opt_set))
    if opt is None:
        raise AcceptanceFailure(f"{producer.name}: oracle found no feasible assignment")

    # O: Stage 2 (unrestricted) against the oracle
    s2_opt, s2_vecs, _ = stage2.optimal_choice_set(inst, fold_singletons=True, time_limit=time_limit)
    if s2_opt != opt:
        raise AcceptanceFailure(f"O: Stage 2 optimum {s2_opt} != oracle optimum {opt}")
    if {_key(v) for v in s2_vecs} != opt_set:
        raise AcceptanceFailure(f"O: Stage 2 optimal set differs from the oracle's: "
                                f"only Stage 2 {sorted({_key(v) for v in s2_vecs} - opt_set)[:3]}, "
                                f"only oracle {sorted(opt_set - {_key(v) for v in s2_vecs})[:3]}")
    report["checks"].append("O")

    for upper in producer.uppers:
        cert = bounds.derive(inst, upper, time_limit=time_limit)
        tag = f"U[{upper}]"
        if cert["U"] is None:
            report[tag] = "no validated U: nothing restricted (fail open)"
            if cert["restrictions"]:
                raise AcceptanceFailure(f"A {tag}: restrictions without a U")
            continue
        if cert["U"] < opt:
            raise AcceptanceFailure(f"A {tag}: U={cert['U']} below the optimum {opt}: the 'feasible' schedule is not")
        for enc in orc["optimal"]:
            bad = bounds.violations(cert, enc)
            if bad:
                raise AcceptanceFailure(f"A {tag}: optimal assignment {enc} violates the certificate: {bad[:3]}")
        report["checks"].append(f"A[{upper}]")
        # B
        fi, fb, rep = fold.fold(inst, cert["restrictions"])
        if fi is None:
            raise AcceptanceFailure(f"B {tag}: folding left no solution although optima exist: {rep['facts'][-1:]}")
        r = stage2.solve(fi, fb, fold_singletons=True, check_inst=inst, time_limit=time_limit)
        if r["status"] != "OPTIMAL" or r["value"] != opt:
            raise AcceptanceFailure(f"B {tag}: reduced Stage 2 {r['status']} value {r.get('value')} != optimum {opt}")
        if not r["validation"]["ok"]:
            raise AcceptanceFailure(f"B {tag}: schedule invalid on the original instance: {r['validation']['errors']}")
        if _key(r["schedule"]["encoding"]) not in opt_set:
            raise AcceptanceFailure(f"B {tag}: selected assignment {r['schedule']['encoding']} is not optimal")
        red_opt, red_vecs, _ = stage2.optimal_choice_set(fi, fb, fold_singletons=True, check_inst=inst,
                                                         time_limit=time_limit)
        if red_opt != opt or {_key(v) for v in red_vecs} != opt_set:
            raise AcceptanceFailure(f"B {tag}: reduced model's optimal set differs from the oracle's "
                                    f"({len(red_vecs)} vs {len(opt_set)})")
        report["checks"].append(f"B[{upper}]")
        report[tag] = dict(U=cert["U"], restrictions=cert["restrictions"], selected=r["schedule"]["encoding"])
        selected = (r["schedule"], inst)

    # C
    if producer.materialise is not None:
        from . import replay
        if not producer.uppers or "selected" not in locals():
            raise AcceptanceFailure("C: no Stage 2 selection to materialise")
        sched, inst_ = selected
        kernel, ssa = producer.materialise(inst_, sched["encoding"], sched)
        report["replay"] = replay.replay(kernel, ssa)
        report["checks"].append("C")
    return report
