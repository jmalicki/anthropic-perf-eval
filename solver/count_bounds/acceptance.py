"""Acceptance harness for the vertical slice (Stage 1 restrictions, Stage 2 selection, kernel).

A ``Producer`` supplies a choice instance and, optionally, a ``materialise`` callable that turns
the chosen encoding (and Stage 2's schedule) into a kernel. ``accept`` then checks, on that one
instance:

  O  the exhaustive oracle (``oracle.py``: every assignment, solved exactly, independent
     formulation) and the unrestricted Stage 2 agree on the optimum AND on the full set of optimal
     assignments (this validates Stage 2 itself against the oracle);
  A  for each way of getting U, EVERY assignment with a schedule of cost <= U (the oracle solves all of
     them, not only the optimal ones) satisfies the Stage 1 certificate (every proved endpoint and
     restriction), and U >= optimum. Ties are included;
  B  the Stage 2 selection with the certificate folded in is OPTIMAL, its value equals the oracle
     optimum, its schedule validates against the ORIGINAL instance, its assignment is in the
     oracle's optimal set, and the reduced model's set of optimal assignments equals the oracle's;
  C  when a materialiser is given, for each distinct Stage 2 selection: the kernel's scheduler JSON
     lowered every checkable choice site as selected (``replay.implements``; a kernel that ignores the
     selection fails), and the kernel replays (``replay.replay``: simulator on both header layouts and
     two seeds at the kernel's own problem size, values and, unless values_only, indices, plus
     ``verification.kernel_dataflow``).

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


class AcceptanceFailure(AssertionError):
    pass


@dataclasses.dataclass
class Producer:
    name: str
    instance: Callable[[], dict]
    # materialise(inst, encoding, schedule) -> (kernel_json_path, scheduler_json_path)
    materialise: Optional[Callable] = None
    # scheduler JSON (dict or path) the instance was cut from: C then requires the materialised build to
    # be the same emission (git_sha, run options, SSA opcode/dep_ids of each checked site)
    source: Optional[object] = None
    uppers: tuple = ("greedy", "exact")
    note: str = ""


def _key(enc):
    return tuple(sorted((str(k), v) for k, v in enc.items()))


def accept(producer: Producer, time_limit=60.0, det_time=60.0) -> dict:
    inst = producer.instance()
    report = dict(producer=producer.name, sha256=inst.get("_sha256"), checks=[])
    orc = oracle.exhaustive(inst, time_limit=time_limit, det_time=det_time)
    opt, opt_set = orc["optimum"], {_key(e) for e in orc["optimal"]}
    report.update(optimum=opt, n_assignments=orc["n_assignments"], n_optimal=len(opt_set))
    if opt is None:
        raise AcceptanceFailure(f"{producer.name}: oracle found no feasible assignment")

    # O: Stage 2 (unrestricted) against the oracle
    s2_opt, s2_vecs, _ = stage2.optimal_choice_set(inst, fold_singletons=True, time_limit=time_limit)
    if s2_opt != opt:
        raise AcceptanceFailure(f"O: Stage 2 optimum {s2_opt} != oracle optimum {opt}")
    if {_key(v) for v in s2_vecs} != opt_set:
        raise AcceptanceFailure(
            f"O: Stage 2 optimal set differs from the oracle's: "
            f"only Stage 2 {sorted({_key(v) for v in s2_vecs} - opt_set)[:3]}, "
            f"only oracle {sorted(opt_set - {_key(v) for v in s2_vecs})[:3]}"
        )
    report["checks"].append("O")

    selections = {}  # distinct Stage 2 selections over the U methods (C materialises each)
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
        # the theorem covers EVERY assignment that has a schedule of cost <= U, not only the optimal ones
        within = [
            dict(k) for k, v in orc["values"].items() if v is not None and not isinstance(v, str) and v <= cert["U"]
        ]
        for enc in within:
            bad = bounds.violations(cert, enc)
            if bad:
                raise AcceptanceFailure(
                    f"A {tag}: assignment {enc} (value {orc['values'][_key(enc)]} <= U) "
                    f"violates the certificate: {bad[:3]}"
                )
        report.setdefault("A_assignments_within_U", {})[upper] = len(within)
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
        red_opt, red_vecs, _ = stage2.optimal_choice_set(
            fi, fb, fold_singletons=True, check_inst=inst, time_limit=time_limit
        )
        if red_opt != opt or {_key(v) for v in red_vecs} != opt_set:
            raise AcceptanceFailure(
                f"B {tag}: reduced model's optimal set differs from the oracle's ({len(red_vecs)} vs {len(opt_set)})"
            )
        report["checks"].append(f"B[{upper}]")
        report[tag] = dict(U=cert["U"], restrictions=cert["restrictions"], selected=r["schedule"]["encoding"])
        selections[_key(r["schedule"]["encoding"])] = r["schedule"]

    # C
    if producer.materialise is not None:
        from . import replay

        if not selections:
            raise AcceptanceFailure("C: no Stage 2 selection to materialise")
        if producer.source is None:
            raise AcceptanceFailure(
                "C: a materialising producer must give `source` (the scheduler JSON the "
                "instance was cut from) so the emission can be checked, or state why "
                "not with source='none: <reason>'"
            )
        report["replay"] = []
        for sched in selections.values():
            kernel, ssa = producer.materialise(inst, sched["encoding"], sched)
            impl = replay.implements(
                ssa,
                sched["encoding"],
                source=None
                if isinstance(producer.source, str) and producer.source.startswith("none:")
                else producer.source,
            )  # the kernel IS the selection (H1, H7)
            report["replay"].append(dict(encoding=sched["encoding"], implements=impl, **replay.replay(kernel, ssa)))
        report["checks"].append("C")
    return report
