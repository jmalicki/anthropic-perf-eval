"""Reduced reference ladder: one scoreboard of native-vs-reference rungs.

    uv run python -m scripts.reduced_ladder --list
    uv run python -m scripts.reduced_ladder [--rung NAME ...] [--family F] [--include-heavy]
    uv run python -m scripts.reduced_ladder --markdown          # table from the saved results
    uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md
    uv run python -m scripts.reduced_ladder --check-doc docs/research/reduced-ladder.md

A rung fixes one interface (a semantic function with its ports, or a reduced
whole-kernel shape), one machine (issue widths) and one contract. It names how
the native program and the reference program are produced, runs both, checks
both against the rung's reference semantics and reports cycles and issue
counts. Its verdict compares only executed, compacted programs on that same
interface:

    MATCH, BEAT by N, LOSE by N   compiler-built native vs reference cycles
    RESEARCH-SYNTH <cmp>          the native side is a research synthesizer, not the
                                  compiler (hand-modelled forms + a Python CP-SAT solve)
    HAND-WRITTEN <cmp>            the native side is a hand emitter, not the compiler
    CONTROL-ONLY <cmp>            the reference is a deliberately serial control,
                                  not a public kernel
    NOT PROVED (...)              a side's timing comes from a CP-SAT solve that
                                  did not return OPTIMAL (load-dependent)
                                  or has no recorded solver status
    REFUSED                       the native builder refused the shape (note shown)
    NO-REFERENCE                  no reference program on this interface (yet)
    NO-NATIVE                     no native program on this interface (yet)

Only an unqualified MATCH or BEAT means the compiler matches the reference.
Every executed program is built from its bundles (Program.from_bundles), which
checks each bundle against the rung's machine widths and derives cycles and
issue counts; the harness refuses an executed program not checked that way.

A cycle count is the length of one executed program on the sampled inputs, not
a bound. Bounds are reported separately, each with the graph or lowering family
it covers (a CP-SAT lower bound on the reference's fixed graph says nothing
about the interface).

Each rung runs in its own subprocess (the native extension and Python OR-Tools
must not share a process), and results are merged into
artifacts/reduced-ladder/results.json. Adding a rung: write a function
``run(ctx) -> Outcome`` and call ``register(Rung(...))``; see the skill
.cursor/skills/use-reduced-ladder/SKILL.md.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
import itertools
import json
import re
from pathlib import Path
import subprocess
import sys
import time
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ENGINES = ("alu", "valu", "load", "store", "flow")
FULL_CAPS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}
HALF_CAPS = {"alu": 6, "valu": 3, "load": 1, "store": 1, "flow": 1}
MACHINE_CAPS = {"full": FULL_CAPS, "half": HALF_CAPS}
# Who built the native side. Only "compiler" (generate_ssa_kernel / kernel_build_args) can close a
# rung; a research synthesizer (hand-modelled forms + a Python CP-SAT solve) or a hand emitter
# shows that a program exists, not that the compiler emits it.
NATIVE_KINDS = ("compiler", "research-synth", "hand-emitter", "none")
# First word of a comparison whose native is not the compiler's output (never a gate pass).
NATIVE_LABELS = {"research-synth": "RESEARCH-SYNTH", "hand-emitter": "HAND-WRITTEN", "none": "NO-COMPILER"}
# public-slice: a sampled slice of a public tape, rescheduled by a research tool (not the public program)
REFERENCE_KINDS = ("public-tape", "public-slice", "public-motif", "semantic-spec", "serial-control", "none")
DEFAULT_OUT = ROOT / "artifacts" / "reduced-ladder"
DEFAULT_OUT_CPSAT = ROOT / "artifacts" / "reduced-ladder-cpsat"  # natives scheduled by CP-SAT
PUBLIC = ROOT / "artifacts" / "public-kernels"


# ============================================================================
# Rung API (keep small and stable: other streams add rungs and cite rows)
# ============================================================================


@dataclass
class Program:
    """One executed side of a rung.

    Build an executed program with ``Program.from_bundles``: it checks the bundles against the
    rung's machine and derives cycles and issue counts. The harness refuses an executed program
    whose ``caps`` are not the rung's machine (see ``check_outcome``)."""

    cycles: int | None
    issues: dict[str, int]
    checked: str  # what was executed and compared, on which inputs
    cycles_kind: str = "executed"  # "executed" (a compact program) or "uncompacted-span"
    note: str = ""
    # Status of the CP-SAT solve that fixed this program's timing ("" = no solver: a
    # deterministic construction). Anything but OPTIMAL makes the verdict NOT PROVED.
    solver_status: str = ""
    caps: dict[str, int] | None = None  # issue widths every bundle was checked against

    # Native schedule readers pass through lb_scope only from version-1 schedule JSON.
    lb_scope: str | None = None
    lb_scope_version: int | None = None

    @classmethod
    def from_bundles(
        cls,
        bundles,
        ctx: "Context",
        checked: str,
        *,
        cycles: int | None = None,
        solver_status: str = "",
        lb_scope: str | None = None,
        note: str = "",
    ) -> "Program":
        """An executed program from its bundles, checked against the rung's machine.

        ``cycles`` defaults to the bundle count; pass the simulator's count for a program whose
        bundles are not all issue cycles (it may not exceed the bundle count)."""
        for t, bundle in enumerate(bundles):
            for engine, slots in bundle.items():
                if engine in ENGINES and len(slots) > ctx.caps[engine]:
                    raise CapacityError(f"bundle {t}: {len(slots)} {engine} slots > {ctx.caps[engine]} ({ctx.machine})")
        if cycles is None:
            cycles = len(bundles)
        elif cycles > len(bundles):
            raise ValueError(f"{cycles} executed cycles from {len(bundles)} bundles")
        return cls(
            cycles,
            issue_counts(bundles),
            checked,
            note=note,
            solver_status=solver_status,
            caps=dict(ctx.caps),
            lb_scope=lb_scope,
            lb_scope_version=1 if lb_scope is not None else None,
        )


class CapacityError(ValueError):
    """A bundle issues more slots than the rung's machine allows."""


@dataclass
class Bound:
    """A proved lower bound, always with the thing it bounds."""

    cycles: int
    applies_to: str  # e.g. "native lowering family", "reference fixed DAG", "interface"
    how: str


@dataclass
class Outcome:
    native: Program | None = None
    reference: Program | None = None
    bounds: list[Bound] = field(default_factory=list)
    note: str = ""
    reference_controls: dict[str, dict] = field(default_factory=dict)
    native_controls: dict[str, dict] = field(default_factory=dict)


@dataclass
class Rung:
    name: str
    family: str
    interface: str  # what function / shape both sides implement
    machine: str  # "full 12/6/2/2/1" or "half 6/3/1/1/1"
    contract: str  # memory / output contract both sides are checked against
    native_how: str
    reference_how: str
    reference_kind: str  # public-tape | public-motif | semantic-spec | serial-control | none
    native_kind: str  # compiler | research-synth | hand-emitter | none (NATIVE_KINDS)
    run: Callable[["Context"], Outcome] | None = None
    cost: str = "light"  # light (seconds) | medium (native builds / CP-SAT < 1 min) | heavy
    needs: str = ""  # for placeholders: what would fill the missing side
    doc: str = ""
    # Gate bookkeeping (WORKER_RULES: every LOSE / NO-NATIVE rung is a tracked defect).
    owner: str = "unassigned"  # set in the Rung(...) call or with annotate()
    fix: str = ""  # the optimisation known to close the defect, if any
    fix_state: str = "not started"  # not started | hand-written match | compiler emits it | landed
    reported: str = ""  # external rungs: the owner's reported verdict and where (not run here)
    # Whole-kernel rungs: the memory contract (solver/memory_contract, problem tree-hash) both
    # sides are checked under, as MemoryContract.name. None for fragment rungs, whose memory
    # permissions are the FragmentMemory interface in `contract` (docs/EXECUTION_CONTRACT.md).
    memory_contract: str | None = None

    @property
    def caps(self) -> dict[str, int]:
        return MACHINE_CAPS[self.machine.split()[0]]


FIX_STATES = ("not started", "hand-written match", "compiler emits it", "landed")
PASSING = ("MATCH", "BEAT")


@dataclass
class NativeCpsat:
    """Schedule compiler-built natives with CP-SAT instead of the greedy (WORKER_RULES, 2026-12-02:
    at small scale the judge is CP-SAT to a proved optimum on the compiler's op graph). Open model:
    no greedy ALAP cap, makespan-only objective (the solve stops once the makespan is proved)."""

    dtime: float  # deterministic-time budget per solve: the same command gives the same kernel
    workers: int = 4
    symmetry_rows: str = "checked"  # checked | none (declared rows are not justified by a proof)
    # Constraint groups to leave out (comma-separated; empty: the full model). capacity_valu and
    # capacity_load were left out until their fixes landed (#317, #297); both are in the model now.
    disable: str = ""
    time_limit: float = 3600.0  # wall-clock backstop only; a run that ends on it is reported

    def generator_flags(self) -> list[str]:
        return [
            "--cpsat-deterministic-time",
            str(self.dtime),
            "--cpsat-time-limit",
            str(self.time_limit),
            "--cpsat-workers",
            str(self.workers),
            "--cpsat-greedy-alap-slack",
            "none",
            "--cpsat-symmetry-rows",
            self.symmetry_rows,
            "--cpsat-objective",
            "makespan",
            "--disable-cpsat-constraints",
            self.disable,
        ]

    def build_overrides(self) -> dict:
        return {
            "use_greedy": False,
            "cpsat_deterministic_time": self.dtime,
            "cpsat_time_limit": self.time_limit,
            "cpsat_workers": self.workers,
            "cpsat_greedy_alap_slack": "none",
            "cpsat_symmetry_rows": self.symmetry_rows,
            "cpsat_objective": "makespan",
            "disable_cpsat_constraints": self.disable,
        }

    def describe(self) -> str:
        return (
            f"CP-SAT open model (no ALAP cap, makespan objective, symmetry rows {self.symmetry_rows}), "
            f"deterministic time {self.dtime}, {self.workers} workers"
            + (f", without {self.disable}" if self.disable else ", all constraint groups")
        )


def cpsat_log_summary(text: str) -> dict:
    """Model size and solve cost of the LAST CP-SAT solve in a generator log (the full-kernel
    solve; per-section repair solves come before it). Sizes are of the model as built (before
    presolve). OR-Tools logs wall time per incumbent, not deterministic time, so dtime is the
    solve's total and wall_to_best the wall time of the first incumbent at the final objective."""
    import re as _re

    from scripts.audit_ablation_runs import launch_proof_dtime

    ends = [m.start() for m in _re.finditer(r"CpSolverResponse summary:", text)]
    starts = [m.start() for m in _re.finditer(r"Initial optimization model", text)]
    if not ends or not starts:
        return {}
    end = ends[-1]
    start = max((p for p in starts if p < end), default=starts[-1])
    model, response = text[start:end], text[end : end + 3000]
    built = model.split("Presolved optimization model", 1)[0]  # the model as built, before presolve

    def first(pattern, source):
        found = _re.search(pattern, source, _re.M)
        return found.group(1).replace("'", "") if found else None

    def to_float(value):
        return float(value) if value is not None else None

    counts = {k: int(v.replace("'", "")) for k, v in _re.findall(r"^#(k\w+): ([\d']+)", built, _re.M)}
    objective = to_float(first(r"^objective: ([-\d.e+]+)", response))
    incumbents = _re.findall(r"^#(?:\d+|Done)\s+([\d.]+)s best:([-\d.e+]+)", model, _re.M)
    at_best = [float(t) for t, best in incumbents if objective is not None and float(best) == objective]
    search_time = to_float(first(r"^deterministic_time: ([\d.e+-]+)", response))
    return {
        "variables": int(first(r"^#Variables: ([\d']+)", built) or 0) or None,
        "constraints": sum(v for k, v in counts.items() if k != "kInterval") or None,
        "intervals": counts.get("kInterval"),
        "status": first(r"^status: (\w+)", response),
        "objective": objective,
        "best_bound": to_float(first(r"^best_bound: ([-\d.e+]+)", response)),
        "dtime": search_time + launch_proof_dtime(text) if search_time is not None else None,
        "wall": to_float(first(r"^walltime: ([\d.e+-]+)", response)),
        "wall_to_best": at_best[0] if at_best else None,
    }


def native_cpsat_result(
    ctx: "Context", schedule_cycles, lb_cycles, log: Path | None = None, *, lb_scope: str | None = None
) -> tuple[str, list["Bound"], str]:
    """(solver_status, bounds, cost note) of a native side: "" and nothing for the greedy; for
    CP-SAT, OPTIMAL only when the proved lower bound equals the schedule's makespan, and the model
    size and solve cost from the solver log."""
    if ctx.native_cpsat is None:
        return "", [], ""
    if schedule_cycles is None or lb_cycles is None:
        return "UNKNOWN (no CP-SAT bound recorded)", [], ""
    if lb_cycles == schedule_cycles:
        status = "OPTIMAL" if lb_scope is not None else "PROOF UNVERIFIED (no bound scope recorded)"
    else:
        status = f"FEASIBLE (makespan {schedule_cycles}, bound {lb_cycles})"
    cost = ""
    if log is not None and log.exists():
        c = cpsat_log_summary(log.read_text())
        if c:
            cost = (
                f"CP-SAT {c['status']}: {c['variables']} variables, {c['constraints']} constraints, "
                f"{c['intervals']} intervals; {c['dtime']} dtime total, {c['wall']}s wall, best incumbent at "
                f"{c['wall_to_best']}s wall; {ctx.native_cpsat.workers} workers"
            )
    applies_to = {
        "emission": "native op graph (this emission; CP-SAT model)",
        "greedy_alap_restricted": "native op graph with hint-relative deadlines",
        "declared_symmetry_restricted": "native op graph with unchecked declared ordering",
        "greedy_alap_and_declared_symmetry_restricted": "native op graph with hint-relative deadlines and unchecked declared ordering",
        "local_window": "native local scheduling window",
        "local_window_greedy_alap_restricted": "native local scheduling window with hint-relative deadlines",
        "local_window_declared_symmetry_restricted": "native local scheduling window with unchecked declared ordering",
        "local_window_greedy_alap_and_declared_symmetry_restricted": "native local scheduling window with hint-relative deadlines and unchecked declared ordering",
    }.get(lb_scope, "recorded native CP-SAT model (unspecified scope)")
    return status, [Bound(lb_cycles, applies_to, f"CP-SAT {status}")] if lb_scope is not None else [], cost


@dataclass
class Context:
    out: Path
    cases: int = 256
    machine: str = "full 12/6/2/2/1"  # the rung's machine; Program.from_bundles checks against it
    native_cpsat: NativeCpsat | None = None  # None: compiler natives use the greedy

    @property
    def caps(self) -> dict[str, int]:
        return MACHINE_CAPS[self.machine.split()[0]]


# Every rung family is whole-kernel (rungs must name a memory contract), fragment (its memory
# permissions are the FragmentMemory interface in `contract`) or external (owner's PR; may name
# one); a new family is added to one of these.
WHOLE_KERNEL_FAMILIES = frozenset({"cold-kernel", "batch-slice", "round-prefix"})
# nwa-child-select: nwa/* replay tape slices with memory immutable, nwa-loaded/* compare values in
# scratch with a Python oracle; neither has a memory output, so both are fragments.
FRAGMENT_FAMILIES = frozenset({"warm-fragment", "public-fragment", "fragment", "nwa-child-select", "setup-fragment"})
EXTERNAL_FAMILIES = frozenset({"external"})

RUNGS: dict[str, Rung] = {}


def register(rung: Rung) -> Rung:
    if rung.name in RUNGS:
        raise ValueError(f"duplicate rung {rung.name}")
    if rung.native_kind not in NATIVE_KINDS or rung.reference_kind not in REFERENCE_KINDS:
        raise ValueError(
            f"{rung.name}: unknown native_kind {rung.native_kind!r} or reference_kind {rung.reference_kind!r}"
        )
    if rung.machine.split()[0] not in MACHINE_CAPS:
        raise ValueError(f"{rung.name}: unknown machine {rung.machine!r}")
    if rung.family not in WHOLE_KERNEL_FAMILIES | FRAGMENT_FAMILIES | EXTERNAL_FAMILIES:
        raise ValueError(
            f"{rung.name}: family {rung.family!r} is in none of WHOLE_KERNEL_FAMILIES, FRAGMENT_FAMILIES, "
            "EXTERNAL_FAMILIES"
        )
    if rung.family in WHOLE_KERNEL_FAMILIES and rung.memory_contract is None:
        raise ValueError(f"{rung.name}: a whole-kernel rung names its memory contract")
    if rung.family in FRAGMENT_FAMILIES and rung.memory_contract is not None:
        raise ValueError(f"{rung.name}: a fragment rung's memory permissions are its FragmentMemory `contract`")
    if rung.memory_contract is not None:
        from solver.memory_contract import MemoryContract

        canonical = MemoryContract.parse(rung.memory_contract).name
        if canonical != rung.memory_contract:
            raise ValueError(f"{rung.name}: memory contract {rung.memory_contract!r} is spelled {canonical!r}")
    RUNGS[rung.name] = rung
    return rung


def issue_counts(bundles) -> dict[str, int]:
    counts = Counter()
    for bundle in bundles:
        for engine, slots in bundle.items():
            counts[engine] += len(slots)
    return {engine: counts[engine] for engine in ENGINES}


def _executed(program: dict | None) -> bool:
    return bool(program) and program.get("cycles") is not None and program.get("cycles_kind") == "executed"


def verdict(outcome: Outcome | dict | None, rung: Rung) -> str:
    """The rung's verdict from both programs and both kinds.

    Only a compiler-built native against a non-control reference, both with proved timing, gets a
    bare MATCH / BEAT / LOSE. Otherwise the first word says why it is not that (RESEARCH-SYNTH,
    HAND-WRITTEN, SLICE-ONLY, CONTROL-ONLY, NOT PROVED), so a gate that reads only the first word
    cannot take it as a pass. A saved program without a recorded solver status (results from before
    the field existed) is NOT PROVED: its timing may come from an unproved solve."""
    if isinstance(outcome, Outcome):
        outcome = asdict(outcome)
    native = outcome.get("native") if outcome else None
    reference = outcome.get("reference") if outcome else None
    if native is None or not _executed(native):
        return "NO-NATIVE"
    if reference is None or not _executed(reference):
        return "NO-REFERENCE"
    unproved = []
    for side, program in (("native", native), ("reference", reference)):
        if "solver_status" not in program:
            unproved.append(f"{side} solver status not recorded")
        elif side == "native" and rung.native_kind == "compiler" and program["solver_status"] == "OPTIMAL":
            if program.get("lb_scope_version") != 1 or not program.get("lb_scope"):
                unproved.append("native CP-SAT proof scope unverified")
            elif program["lb_scope"] != "emission":
                unproved.append(f"native CP-SAT optimum restricted to {program['lb_scope']}")
        elif program["solver_status"] not in ("", "OPTIMAL"):
            unproved.append(f"{side} CP-SAT {program['solver_status']}")
    if unproved:
        if (
            outcome is not None
            and rung.family == "batch-slice"
            and rung.reference_kind == "public-slice"
            and rung.native_kind == "compiler"
            and native.get("solver_status") is not None
            and reference.get("solver_status") is not None
        ):
            lower = max(
                (item["cycles"] for item in outcome.get("bounds", ()) if item["applies_to"] == REFERENCE_FIXED_SLICE),
                default=0,
            )
            # An executed native upper bound below a scoped reference lower bound
            # suffices even when neither search proved its incumbent optimal.
            if native["cycles"] < lower <= reference["cycles"]:
                return (
                    f"SLICE-ONLY BEAT by at least {lower - native['cycles']} "
                    f"(verified native calendar below fixed public slice bound {lower}; {'; '.join(unproved)})"
                )
        return f"NOT PROVED ({'; '.join(unproved)})"
    delta = native["cycles"] - reference["cycles"]
    text = "MATCH" if delta == 0 else (f"BEAT by {-delta}" if delta < 0 else f"LOSE by {delta}")
    qualifiers = []
    if rung.native_kind != "compiler":
        text = f"{NATIVE_LABELS[rung.native_kind]} {text}"
        qualifiers.append(f"native is {rung.native_kind}, not the compiler")
    if rung.reference_kind == "public-slice":
        text = f"SLICE-ONLY {text}"
        qualifiers.append("reference is a sampled, rescheduled slice of a public tape, not the public program")
    if rung.reference_kind == "serial-control":
        text = f"CONTROL-ONLY {text}"
        qualifiers.append("reference is a deliberately serial control, not a public kernel")
    return text + (f" ({'; '.join(qualifiers)})" if qualifiers else "")


def check_outcome(outcome: Outcome, rung: Rung) -> None:
    """Refuse an executed program not checked against the rung's machine (Program.from_bundles)."""
    for side, program in (("native", outcome.native), ("reference", outcome.reference)):
        if (
            program is not None
            and program.cycles is not None
            and program.cycles_kind == "executed"
            and program.caps != rung.caps
        ):
            raise CapacityError(
                f"{side} program was not checked against {rung.machine} "
                f"(caps {program.caps}); build it with Program.from_bundles"
            )
    if outcome.native is not None and rung.native_kind == "none":
        raise ValueError("a rung with a native program must say who built it (native_kind)")


def placeholder_outcome(rung: Rung) -> str:
    if rung.reference_kind == "none":
        return "NO-REFERENCE"
    return "NO-NATIVE"


def public_tape(n: int) -> Path:
    path = PUBLIC / f"{n}.kernel.json"
    if not path.exists():
        raise MissingInput(
            f"{path} absent: run "
            f"`uv run python -m scripts.public_kernel_archive fetch {n}` (see "
            "docs/research/public-kernels/README.md)"
        )
    return path


class MissingInput(RuntimeError):
    """A rung input (e.g. a public tape) is not in this checkout."""


class Refused(RuntimeError):
    """The native builder refused this shape (reported as REFUSED with the builder's note)."""


# ============================================================================
# Warm fragments (docs/research/blind-reduced-kernel.md, warm-reference-comparison.md)
# ============================================================================

WARM_INTERFACE = (
    "4 pointers P, 4 states S, 4 Boolean B (scratch) -> X=S^mem[P+2], C=mem[P+B]; "
    "memory read-only; 39-word compact scratch"
)


def _warm_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        donor_path = public_tape(880)
        from scripts.research import blind_reduced_kernel as blind
        from scripts.research.compare_warm_reference import check_case, programs
        from scripts.research.literal_fragment import FULL, HALF, sample

        caps = FULL if profile == "full" else HALF
        fragment, ports, code = programs(donor_path, caps, profile)  # raises unless both solves are OPTIMAL
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            check_case(fragment, ports, code, entry, memory, seed)
        checked = (
            f"scratch outputs vs oracle and literal reference, FragmentMemory frame and read "
            f"footprint, {ctx.cases} sampled entry states x 2 memory images"
        )
        result, _ = blind.schedule(blind.warm_packet(), caps, 10, workers=1)
        return Outcome(
            native=Program.from_bundles(
                code["optimized"],
                ctx,
                checked,
                solver_status="OPTIMAL",
                note="blind_reduced_kernel optimized lowering, compact 39-word layout",
            ),
            reference=Program.from_bundles(
                code["donor"],
                ctx,
                checked,
                solver_status="OPTIMAL",
                note="880 group-0 even-lane donor ops, CP-SAT retimed (optimal for its DAG)",
            ),
            bounds=[
                Bound(
                    result["lower"], "native lowering family (blind_reduced_kernel forms)", f"CP-SAT {result['status']}"
                )
            ],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"warm-packet/{_profile}",
            family="warm-fragment",
            interface=WARM_INTERFACE,
            machine=_caps,
            contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
            native_how="scripts/research/blind_reduced_kernel.py (hand-modelled forms, CP-SAT)",
            reference_how="880 donor fragment (reduced_880_even.json) retimed by CP-SAT, compacted to 39 words",
            reference_kind="public-tape",
            native_kind="research-synth",
            run=_warm_packet(_profile),
            cost="light",
            doc="docs/research/warm-reference-comparison.md",
        )
    )


def _spec_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        donor_path = public_tape(880)
        from scripts.research.compare_warm_reference import check_case, donor_program
        from scripts.research.literal_fragment import FULL, HALF, replay_case, sample, warm_memory, warm_word
        from scripts.research.spec_packet_choice import compile_choices

        caps = FULL if profile == "full" else HALF
        fragment, ports, size = warm_word()
        result, program = compile_choices(
            fragment,
            ports,
            warm_memory(ports),
            size,
            caps,
            boolean_inputs=frozenset(f"b{lane}" for lane in range(4)),
            allow_packet=True,
        )
        if program is None:
            raise RuntimeError(f"spec packet inference failed: {result}")
        donor = donor_program(donor_path, caps)  # raises unless its retiming is OPTIMAL
        for seed in range(ctx.cases):
            entry, memory = sample("warm-word", fragment.inputs, seed)
            replay_case(fragment, program, ports, size, entry, memory, benchmark="warm-word", seed=seed)
            check_case(fragment, ports, {"donor": donor}, entry, memory, seed)
        checked = f"replay vs literal scalar reference and oracle, {ctx.cases} sampled entry states"
        return Outcome(
            native=Program.from_bundles(
                program,
                ctx,
                checked,
                solver_status=result["status"],
                note="packet reads inferred from the scalar Fragment + FragmentMemory spec",
            ),
            reference=Program.from_bundles(
                donor, ctx, checked, solver_status="OPTIMAL", note="880 donor fragment, retimed"
            ),
            bounds=[Bound(result["lower"], "native lowering family (inferred choices)", f"CP-SAT {result['status']}")],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"spec-packet/{_profile}",
            family="warm-fragment",
            interface=WARM_INTERFACE,
            machine=_caps,
            contract="FragmentMemory: memory immutable, scratch outputs at fixed ports",
            native_how="scripts/research/spec_packet_choice.py (choices inferred from a scalar spec)",
            reference_how="880 donor fragment retimed (as warm-packet)",
            reference_kind="public-tape",
            native_kind="research-synth",
            run=_spec_packet(_profile),
            doc="docs/research/spec-packet-choice.md",
        )
    )


def _group_packet(profile: str):
    def run(ctx: Context) -> Outcome:
        tape = public_tape(880)
        from scripts.research.reduced_exact import BASE, HALF, bundles, check, extract, solve
        from scripts.public_kernel_archive import verify_program

        caps = BASE if profile == "full" else HALF
        data = json.loads(tape.read_text())
        spec = json.loads((ROOT / "scripts/research/reduced_880_group.json").read_text())
        verify_program(data, {"program_sha256": spec["program_sha256"]})
        ops, edges = extract(data["instrs"], spec)
        solved = solve(ops, edges, caps, 10)
        seeds = min(ctx.cases, 128)
        check(ops, spec, solved, caps, seeds)
        program = bundles(ops, solved["times"])
        from scripts.research.group_packet_native import build as native_build

        native = native_build(profile, cases=ctx.cases, layout="donor")
        return Outcome(
            native=Program.from_bundles(
                native["bundles"],
                ctx,
                f"replay vs the literal scalar spec and the FragmentMemory frame (reads inside the "
                f"declared words, no writes), {native['cases']} sampled entry states incl. aliasing",
                solver_status=native["status"],
                note=f"spec-inferred packets on the donor's port words (scripts/research/group_packet_native.py), {native['packets']} "
                f"packets; literal lowering {native['literal_cycles']} cycles",
            ),
            reference=Program.from_bundles(
                program,
                ctx,
                f"donor-vs-retimed scratch and memory equality + 880-full-packet oracle, {seeds} seeds",
                solver_status=solved["status"],
                note="880 group-0 ops (8 packet loads, 8 root XORs, 2 vselects), retimed",
            ),
            bounds=[
                Bound(solved["lower_bound"], "reference fixed DAG", f"CP-SAT {solved['status']}"),
                Bound(native["lower"], "native lowering family (inferred choices)", f"CP-SAT {native['status']}"),
            ],
        )

    return run


for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
    register(
        Rung(
            name=f"880-group-packet/{_profile}",
            family="warm-fragment",
            interface="8 pointers, 8 states, 8 Booleans -> X=S^mem[P+2] (8 lanes), C=mem[P+B] (8 lanes); memory read-only",
            machine=_caps,
            contract=(
                "memory immutable; both sides use the donor's scratch words for every port (pointers 570-577, "
                "states 750-757, Booleans 16-23, X 894-901, C 914/916/918/920 and 929/931/933/935). The native is "
                "replayed against the scalar spec on 5 pointer patterns (disjoint, equal, overlapping, random, "
                "memory edges); the reference against the donor on 2 (reduced_exact.check)"
            ),
            native_how="scripts/research/group_packet_native.py: the 8-lane scalar spec lowered by spec_packet_choice",
            reference_how="scripts/research/reduced_exact.py on reduced_880_group.json",
            reference_kind="public-tape",
            native_kind="research-synth",
            run=_group_packet(_profile),
            doc="docs/research/reduced-exact-packet.md",
        )
    )


def _bank_handoff(ctx: Context) -> Outcome:
    from scripts.research import blind_reduced_kernel as blind

    result = blind.run("bank-handoff", "full", 10, ctx.cases, workers=1, emit_program=True)
    if "program" not in result:
        raise RuntimeError(f"bank-handoff did not place: {result}")
    return Outcome(
        native=Program.from_bundles(
            result["program"]["bundles"],
            ctx,
            f"routed XOR and cover store vs semantic oracle, {ctx.cases} cases",
            solver_status=result["status"],
        ),
        bounds=[Bound(result["lower"], "native lowering family", f"CP-SAT {result['status']}")],
    )


register(
    Rung(
        name="bank-handoff/full",
        family="warm-fragment",
        interface="X = H ^ (H&1 ? R : L) over 8 lanes; optional cover store of Q at B-1+(H0&1)",
        machine="full 12/6/2/2/1",
        contract="FragmentMemory with one writable cover window",
        native_how="scripts/research/blind_reduced_kernel.py --benchmark bank-handoff",
        reference_how="none: the 861 cut has different live-ins and frame (no donor timing)",
        reference_kind="none",
        native_kind="research-synth",
        run=_bank_handoff,
        needs="reference: a public D5->D6 fragment re-cut to this interface",
        doc="docs/research/blind-reduced-kernel.md",
    )
)


# ============================================================================
# NW-A: one group's child-select consumer (docs/research/child-select-consumer.md)
# ============================================================================

GRADED_895 = ROOT / "artifacts" / "address-contracts" / "graded.kernel.json"
GRADED_895_SHA256 = "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23"
NWA_INTERFACE = (
    "one group, round r: live-ins P (record address), S (round r-1 state), T (round r-1 hash "
    "output), B (branch bit) per lane -> X=S^root(P), Y=T^child(P,B) (round r hash input); "
    "record layout and placement are the lowering's own; T released at cycle 8, B at 9"
)
NWA_SITES = {"r4-g0": (4, 0), "r6-g0": (6, 0), "r15-g1": (15, 1)}


def graded_895() -> Path:
    import hashlib

    if not GRADED_895.exists():
        raise MissingInput(
            f"{GRADED_895} absent: run `uv run python -m scripts.verify_address_execution_contracts "
            "--out artifacts/address-contracts` (needs the native extension) or copy the graded 895 "
            "kernel there"
        )
    if hashlib.sha256(GRADED_895.read_bytes()).hexdigest() != GRADED_895_SHA256:
        raise MissingInput(f"{GRADED_895} is not the graded 895 kernel (sha256 {GRADED_895_SHA256[:12]}...)")
    return GRADED_895


def _nwa(site: str, native_side: str, donor: int, profile: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import child_select_fragment as cs

        rnd, group = NWA_SITES[site]
        caps = cs.FULL if profile == "full" else cs.HALF
        cases = min(ctx.cases, 64)
        sides = []
        for which in (native_side, donor):
            if which == "today":
                frag = cs.tape_fragment(graded_895(), rnd, group)
            elif which == "rewrite":
                frag = cs.rewrite_fragment()
            else:
                frag = cs.tape_fragment(public_tape(int(which)), rnd, group)
            solved, code = cs.measure(frag, caps, late=8)
            checked = (
                cs.check_rewrite(frag, solved["times"], cases)
                if which == "rewrite"
                else cs.check_tape(frag, solved["times"], cases)
            )
            sides.append((frag, solved, code, checked))
        (nf, ns, nc, nchk), (rf, rs, rc, rchk) = sides
        note = {
            "today": "graded 895 slice: pack-XOR (both arms XORed, one vselect)",
            "rewrite": "hand lowering of the overlap form on child-first records; no compiler emission yet",
        }
        return Outcome(
            native=Program.from_bundles(
                nc, ctx, nchk, cycles=ns["upper_bound"], solver_status=ns["status"], note=note[native_side]
            ),
            reference=Program.from_bundles(
                rc,
                ctx,
                rchk,
                cycles=rs["upper_bound"],
                solver_status=rs["status"],
                note=f"{donor} slice, retimed (CP-SAT optimal for its fixed placement)",
            ),
            bounds=[
                Bound(ns["lower_bound"], "native program's fixed DAG and placement", f"CP-SAT {ns['status']}"),
                Bound(rs["lower_bound"], "reference fixed DAG and placement", f"CP-SAT {rs['status']}"),
            ],
        )

    return run


for _site in NWA_SITES:
    for _native, _donor in (("today", 880), ("rewrite", 880), ("today", 864)):
        for _profile, _caps in (("full", "full 12/6/2/2/1"), ("half", "half 6/3/1/1/1")):
            register(
                Rung(
                    name=f"nwa/{_site}/{_native}-vs-{_donor}/{_profile}",
                    family="nwa-child-select",
                    native_kind="research-synth" if _native == "today" else "hand-emitter",
                    interface=NWA_INTERFACE,
                    machine=_caps,
                    contract="memory immutable; tape slices replayed against the full run's per-op writes",
                    native_how=(
                        "graded 895 tape slice (scripts/research/child_select_fragment.py)"
                        if _native == "today"
                        else "child_select_fragment.rewrite_program (hand lowering, child-first records)"
                    ),
                    reference_how=f"{_donor} tape slice, same harness",
                    reference_kind="public-tape",
                    run=_nwa(_site, _native, _donor, _profile),
                    cost="light",
                    doc="docs/research/child-select-consumer.md",
                )
            )


LOADED_INTERFACE = (
    "steady state, blocks of 8 groups: per group h1=H(Z), h2=H(h1), R3 record address, root XOR, "
    "h3, bit, child select + XOR, h4 [two sites: + R5 address, root XOR, h5, bit, R6 child, h6]; "
    "cycles = executed cycles per extra block (32 vs 24 groups)"
)
LOADED_SITES = {"1site": 1, "2site": 2}
# flow background per group making native's FLOW share match the graded 895's (846 / 895)
LOADED_BACKGROUND = {"1site": ((0, 0), (2, 0)), "2site": ((0, 0), (3, 0), (3, 12))}
# (flow, store) background per group. Store 12 stands for the kernel's STORE demand around R6
# (the R7 grandchild bank's 1,024 scalar stores land there): without it the rung flattered the
# memory route (77 vs 78), which lost 932/933/988 against 895 at 16 rounds.
LOADED_PAIRS = {
    "1site": (("native-today", "880-form"), ("rewrite-overlap", "880-form"), ("native-today", "864-form")),
    "2site": (
        ("native-today", "864-form"),
        ("rewrite-overlap", "864-form"),
        ("rewrite-route6", "864-form"),
        ("native-route6", "864-form"),
        ("864-route6", "864-form"),
    ),
}


def _nwa_loaded(sites: int, background: tuple, native: str, reference: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import child_select_loaded as cl

        flow, store = background
        # only the as-built rows (store background) model the compiler's shared bank; the others
        # are the design target with a bank per routed group
        sides = [
            cl.marginal(name, sites, flow, store_background=store, shared_bank=bool(store))
            for name in (native, reference)
        ]
        progs = []
        for name, side in zip((native, reference), sides):
            if "code" not in side:  # a shared-bank bound that the packing does not execute
                progs.append(None)
                continue
            per = side["per_block"]
            prog = Program.from_bundles(
                side["code"],
                ctx,
                side["checked"],
                cycles=side["marginal"],
                note=f"{name}: cycles = II per 8-group block {side['ii']} (floor {side['ii_floor']}, "
                f"attained); issue counts = slots issued per 8-group block (32-group minus 24-group "
                f"program, both capacity-checked); lanes per block {per['lanes']}",
            )
            # same unit as the cycles: slots issued per 8-group block, exactly the difference between
            # the 32- and 24-group programs (one modulo packing, so every block issues the same)
            big, small = issue_counts(side["code"]), issue_counts(side["code_small"])
            prog.issues = {e: big[e] - small[e] for e in ENGINES}
            progs.append(prog)
        return Outcome(
            native=progs[0],
            reference=progs[1],
            bounds=[
                Bound(
                    sides[0]["ii_floor"], "native program's per-block demand (capacity floor, attained)", "arithmetic"
                ),
                Bound(sides[1]["ii_floor"], "reference per-block demand (capacity floor, attained)", "arithmetic"),
            ],
        )

    return run


for _site, _n in LOADED_SITES.items():
    for _bg in LOADED_BACKGROUND[_site]:
        _tag = f"bg{_bg[0]}" + (f"s{_bg[1]}" if _bg[1] else "")
        for _native, _ref in LOADED_PAIRS[_site]:
            register(
                Rung(
                    name=f"nwa-loaded/{_site}/{_tag}/{_native}-vs-{_ref}",
                    family="nwa-child-select",
                    native_kind="hand-emitter",
                    interface=LOADED_INTERFACE
                    + (
                        f"; per group {_bg[0]} extra vselects and {_bg[1]} extra stores stand for the rest of the kernel's "
                        "FLOW and STORE; routed groups share one bank (AS BUILT: the compiler's route lowering)"
                        if _bg[1]
                        else (
                            f"; per group {_bg[0]} extra vselects stand for the rest of the kernel's FLOW"
                            if _bg[0]
                            else ""
                        )
                        + "; STORE otherwise free, a bank per routed group (DESIGN TARGET for the route, not the build)"
                    ),
                    machine="full 12/6/2/2/1",
                    contract="values in scratch vs Python oracle; scratch enlarged (placement not binding)",
                    native_how=f"scripts/research/child_select_loaded.py {_native}",
                    reference_how=f"{_ref}: the public consumer and address forms re-emitted at this shape",
                    reference_kind="public-motif",
                    run=_nwa_loaded(_n, _bg, _native, _ref),
                    cost="light",
                    doc="docs/research/child-select-consumer.md",
                )
            )


# ============================================================================
# Public reference-only fragments (no native yet)
# ============================================================================


def _kiet865_group0(ctx: Context) -> Outcome:
    from scripts.research.kiet865_child_window import verify_child_window

    instrs = json.loads(public_tape(865).read_bytes())["instrs"]
    rows = [verify_child_window(instrs, seed) for seed in (1, 123, 9241)]
    issues = rows[0]["issues"]
    issues = {engine: issues.get(engine, 0) for engine in ENGINES}
    span = rows[0]["occupied_original_ticks"]
    return Outcome(
        reference=Program(
            span,
            issues,
            "retained slots replayed warm vs independent frozen traversal, seeds 1/123/9241",
            cycles_kind="uncompacted-span",
            note=f"{span} occupied ticks of PCs {rows[0]['first_pc']}-{rows[0]['last_pc']}; not compacted",
        )
    )


register(
    Rung(
        name="kiet865-d5d6-group0",
        family="public-fragment",
        interface="865 group 0 D5/D6 child window: packet VLOADs + VSELECTs -> hash-input mixes (no stores)",
        machine="full 12/6/2/2/1",
        contract="read-only; mixes vs frozen reference traversal",
        native_how="MISSING (W5)",
        reference_how="scripts/research/kiet865_child_window.py on the 865 tape",
        reference_kind="public-tape",
        native_kind="none",
        run=_kiet865_group0,
        cost="light",
        needs="native: a 4-word-record D5/D6 lowering for the same live-ins; reference: a compacted (retimed) window",
        doc="docs/research/kiet865-deep-cut.md",
    )
)


def _p861_slice(preset: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.public_reference_reducer import PRESETS, reduce_seed, replay

        tape = json.loads(public_tape(861).read_text())
        seeds = range(min(ctx.cases, 8))
        cases = [reduce_seed(tape, PRESETS[preset], seed) for seed in seeds]
        for case in cases:
            replay(case)
        instrs = cases[0]["kernel"]["instrs"]
        return Outcome(
            reference=Program(
                len(instrs),
                issue_counts(instrs),
                f"reduced replay vs donor trace and reference mix, seeds 0..{len(cases) - 1}",
                cycles_kind="uncompacted-span",
                note="retained physical bundles of the 861 tape, not compacted",
            )
        )

    return run


for _preset in ("d5-d6-group0", "d5-d6-group1-tail"):
    register(
        Rung(
            name=f"861-{_preset}",
            family="public-fragment",
            interface=f"861 physical cut {_preset}: exported scratch/memory live-ins -> hash-input mix",
            machine="full 12/6/2/2/1",
            contract="donor-derived boundary (physical ABI of the 861)",
            native_how="MISSING (W5)",
            reference_how="scripts/research/public_reference_reducer.py reduce/replay",
            reference_kind="public-tape",
            native_kind="none",
            run=_p861_slice(_preset),
            needs="native: lowering on the same exported boundary; reference: a compacted retiming",
            doc="docs/research/public-861-reference-reducer.md",
        )
    )


# ============================================================================
# Cold reduced whole kernels, native only so far (docs/research/reduced-full-kernels.md)
# ============================================================================

COLD_SHAPES = ((4, 32, 5), (6, 32, 7), (6, 64, 7), (8, 32, 9), (8, 64, 9), (8, 128, 9))


def _cold_native(height: int, batch: int, rounds: int, mode: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_full_kernels import run as build

        out = ctx.out / "reduced-full"
        out.mkdir(parents=True, exist_ok=True)
        solver = ctx.native_cpsat
        row = build(out, height, batch, rounds, mode, scheduler_args=solver.generator_flags() if solver else None)
        if row["status"] != "ok":
            raise Refused(f"native builder refused: {row.get('last_error')}")
        tape = json.loads((out / row["kernel"]).read_text())
        status, bounds, cost = native_cpsat_result(
            ctx,
            row.get("schedule_cycles"),
            row.get("lb_cycles"),
            out / Path(row["kernel"]).name.replace(".kernel.json", ".log"),
            lb_scope=row.get("lb_scope"),
        )
        return Outcome(
            native=Program.from_bundles(
                tape["instrs"],
                ctx,
                "PROVED (dataflow replay) + PASSED (values only); both layouts, seeds 123/9241, frame outside index",
                cycles=row["cycles"],
                solver_status=status,
                lb_scope=row.get("lb_scope") if solver else None,
                note=f"{solver.describe() if solver else 'greedy'}; allocated scratch {row['allocated_scratch_words']}"
                + (f"; {cost}" if cost else ""),
            ),
            bounds=bounds,
        )

    return run


for _h, _b, _r in COLD_SHAPES:
    for _mode in ("base", "packet"):
        register(
            Rung(
                name=f"cold/h{_h}-b{_b}-r{_r}/native-{_mode}",
                family="cold-kernel",
                interface=f"cold root-start kernel h{_h}/b{_b}/r{_r}: raw tree, zero indices, values -> final values",
                machine="full 12/6/2/2/1",
                contract="graded values-only (both header layouts, frame outside index)",
                memory_contract="frame-preserving,extra_room=preserved",
                native_how=f"generate_ssa_kernel.py --use-greedy, reduced_full_kernels mode {_mode}",
                reference_how="none: public builders assert h10/b256/r16 (880, 865) or are fixed tapes (861, 864)",
                reference_kind="none",
                native_kind="compiler",
                run=_cold_native(_h, _b, _r, _mode),
                cost="medium",
                needs="reference: a public-style (880/864 motif) cold emitter at this shape",
                doc="docs/research/reduced-full-kernels.md",
            )
        )


def _packet_machine(height: int, batch: int, profile: str, overlap: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_packet_machine import HALF, STANDARD, run as build

        caps = STANDARD if profile == "standard" else HALF
        row, code = build(height, batch, overlap, caps, (1, 7, 123, 9241))
        return Outcome(
            native=Program.from_bundles(
                code,
                ctx,
                "whole memory vs reference_kernel2, local and frozen layouts, seeds 1/7/123/9241",
                cycles=row["cycles"],
                note=f"form {row['form']}; readout-only bounds in the doc cover the readout region, not the kernel",
            )
        )

    return run


for _h, _b in ((4, 8), (6, 16)):
    for _profile in ("standard", "half"):
        for _overlap in (False, True):
            _form = "half-select" if _overlap else "packed"
            register(
                Rung(
                    name=f"packet-machine/h{_h}-b{_b}-{_profile}-{_form}",
                    family="cold-kernel",
                    interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}, full memory image (values and indices)",
                    machine="full 12/6/2/2/1" if _profile == "standard" else "half 6/3/1/1/1",
                    contract="whole final memory equals reference_kernel2",
                    memory_contract="frame-preserving,indices=must-equal,extra_room=preserved",
                    native_how="scripts/research/reduced_packet_machine.py (hand emitter)",
                    reference_how="none",
                    reference_kind="none",
                    native_kind="hand-emitter",
                    run=_packet_machine(_h, _b, _profile, _overlap),
                    needs="reference: public-style emitter at this shape",
                    doc="docs/studies/reduced-packet-machines.md",
                )
            )


def call_isolated(target: str, *args, log: Path | None = None):
    """Call ``module:function(*args)`` in a fresh interpreter and return its JSON result.

    For a rung whose two sides need libraries that must not share a process (the native
    extension and Python OR-Tools). ``log``: keep the child's stdout and stderr there."""
    module, function = target.split(":")
    code = (
        "import json, sys, importlib; f = getattr(importlib.import_module(sys.argv[1]), sys.argv[2]); "
        "print(json.dumps(f(*json.loads(sys.argv[3]))))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, module, function, json.dumps(args)], cwd=ROOT, capture_output=True, text=True
    )
    if log is not None:
        log.write_text(proc.stdout + proc.stderr)
    if proc.returncode:
        raise RuntimeError(f"{target} failed: {proc.stderr.strip().splitlines()[-1:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _public_bank(height: int, batch: int, banked: bool):
    def run(ctx: Context) -> Outcome:
        from scripts.research.reduced_public_bank import build
        from solver.count_bounds.replay import simulate_samples

        seeds = (123, 9241, 2392, 1)
        checked = "values, indices and frame vs reference, both layouts, seeds 123/9241/2392/1"
        solver = ctx.native_cpsat
        schedule_json = str(ctx.out / f"public-bank-h{height}-b{batch}{'-cpsat' if solver else ''}.ssa.json")
        native = call_isolated(
            "scripts.research.reduced_public_bank:native_control",
            height,
            batch,
            solver.build_overrides() if solver else None,
            schedule_json,
            log=Path(schedule_json).with_suffix(".log") if solver else None,
        )
        native_sim = simulate_samples(native, seeds=seeds)
        status, bounds, cost = native_cpsat_result(
            ctx,
            native.get("schedule_cycles"),
            native.get("lb_cycles"),
            Path(schedule_json).with_suffix(".log"),
            lb_scope=native.get("lb_scope"),
        )
        matched, _, _ = build(height, batch, banked=banked)
        matched_sim = simulate_samples(matched, seeds=seeds)
        return Outcome(
            native=Program.from_bundles(
                native["instrs"],
                ctx,
                checked,
                cycles=native_sim["cycles"],
                solver_status=status,
                lb_scope=native.get("lb_scope") if solver else None,
                note=f"native {solver.describe() if solver else 'greedy'}, per-yield-wrapped contract"
                + (f"; {cost}" if cost else ""),
            ),
            reference=Program.from_bundles(
                matched["instrs"],
                ctx,
                checked,
                cycles=matched_sim["cycles"],
                note="861 child-slice semantics re-implemented, deliberately serial",
            ),
            bounds=bounds,
        )

    return run


for _h, _b in ((6, 8), (7, 16)):
    for _banked in (False, True):
        register(
            Rung(
                name=f"public-bank/h{_h}-b{_b}/{'bank' if _banked else 'scratch'}",
                family="cold-kernel",
                interface=f"cold kernel h{_h}/b{_b}/r{_h + 1}: values, indices and frame",
                machine="full 12/6/2/2/1",
                contract=(
                    "full output (values + indices), frame preserved; final memory only: both sides run with "
                    "pauses disabled (simulate_samples, enable_pause=False), so per-yield states are not observed"
                ),
                memory_contract="frame-preserving,indices=must-equal,extra_room=preserved",
                native_how="kernel_build_args.build_kernel_with_args greedy (per-yield-wrapped)",
                reference_how=(
                    "reduced_public_bank.build: 861 child-slice semantics re-implemented, deliberately "
                    "serial (not the 861 tape)"
                ),
                reference_kind="serial-control",
                native_kind="compiler",
                run=_public_bank(_h, _b, _banked),
                cost="medium",
                doc="docs/research/reduced-public-bank.md",
            )
        )


# ============================================================================
# Public batch slices: a public reference at a reduced batch (h10/r16)
# ============================================================================


def capacity_floor(issues: dict[str, int]) -> int:
    return max(-(-issues[e] // FULL_CAPS[e]) for e in ENGINES)


NATIVE_895 = ROOT / "artifacts" / "native" / "895.kernel.json"
NATIVE_895_SHA = "fcf048e95be1388dd480b20cf782ee005daf2994a584b3fb8c7c51243e74fc45"


def native_895_tape() -> dict:
    how = (
        "build the graded 895 with `uv run python -m scripts.research.graded_root_prefixes "
        "--rounds 16 --out <dir>` (a 16-round build) and copy <dir>/r16-incumbent.kernel.json there"
    )
    if not NATIVE_895.exists():
        raise MissingInput(f"{NATIVE_895} absent: {how}")
    tape = json.loads(NATIVE_895.read_text())
    if tape_sha(tape) != NATIVE_895_SHA:
        raise MissingInput(f"{NATIVE_895} is not the pinned 895 (sha256 {tape_sha(tape)[:12]}): {how}")
    return tape


def tape_sha(tape: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(tape["instrs"], separators=(",", ":")).encode()).hexdigest()


SLICE_SOURCES = ("scripts/research/public_batch_slice.py", "scripts/kernel_lift.py", "scripts/reschedule_kernel.py")
SLICE_CHECK_SEEDS = tuple(range(10_000, 10_128))
SLICE_MEMORY = "alias"
SLICE_REFERENCE_DTIME = 10.0
SLICE_REFERENCE_WORKERS = 1
SLICE_FIXED_SOURCE = "scripts/research/fixed_instruction_control.py"
REFERENCE_FIXED_SLICE = "reference fixed slice graph (kept instructions and addresses)"


def slice_cache_key(tape: dict, groups: int) -> str:
    """Fingerprint the fixed slice's graph, replay and deterministic solver settings."""
    import hashlib
    from importlib.metadata import version

    digest = hashlib.sha256()
    inputs = (
        tape_sha(tape),
        [tape.get(k) for k in ("forest_height", "batch_size", "rounds")],
        groups,
        SLICE_MEMORY,
        SLICE_CHECK_SEEDS,
        SLICE_REFERENCE_DTIME,
        SLICE_REFERENCE_WORKERS,
        version("ortools"),
        version("z3-solver"),
    )
    digest.update(json.dumps(inputs).encode() + b"\0")
    for source in (
        *SLICE_SOURCES,
        SLICE_FIXED_SOURCE,
        "scripts/research/solver_budget.py",
        "verification/memory_alias.py",
        "upstream/tests/frozen_problem.py",
    ):
        digest.update((ROOT / source).read_bytes() + b"\0")
    return digest.hexdigest()[:24]


def cached_slice(tape_path: Path, groups: int, out: Path) -> dict:
    """Isolate the solver and replay every cached program before using its timing."""
    from tempfile import NamedTemporaryFile

    from scripts.research.fixed_instruction_control import check_identity
    from scripts.research.public_batch_slice import check

    tape = json.loads(tape_path.read_text())
    path = out / "slices" / f"{slice_cache_key(tape, groups)}.g{groups}.json"
    if path.exists():
        row = json.loads(path.read_text())
        thinned = row["thinned_bundles"]
        programs = {
            "thinned": thinned,
            "rescheduled": row["rescheduled_bundles"],
        }
        if "bundles" in row["cpsat"]:
            programs["cpsat"] = row["cpsat"]["bundles"]
        for kind, bundles in programs.items():
            check_identity(thinned, bundles)
            cycles = check(tape, bundles, groups, SLICE_CHECK_SEEDS)
            if cycles != row[kind]["cycles"]:
                raise RuntimeError(f"cached {kind} slice ran {cycles} cycles, cache says {row[kind]['cycles']}: {path}")
        return row
    row = call_isolated(
        "scripts.research.public_batch_slice:measure_path",
        str(tape_path.resolve()),
        groups,
        SLICE_CHECK_SEEDS,
        SLICE_MEMORY,
        SLICE_REFERENCE_DTIME,
        SLICE_REFERENCE_WORKERS,
    )
    if not row["cpsat"]["hit_wall_clock"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(row, tmp)
        tmp_path.replace(path)
    return row


def _slice_program(row: dict, what: str, batch: int, ctx: Context) -> Program:
    checked = (
        f"values of items 0..{batch - 1} vs frozen reference on the full b256 image, "
        f"{row['check_seeds'][2]} inputs; slice closure sampled ({row['traced_inputs']} traced inputs, "
        "stable for 16)"
    )
    from scripts.research.public_batch_slice import best_schedule

    kind = best_schedule(row)
    solved = row["cpsat"]
    status = f"{solved['status']} (incomplete, wall-clock backstop)" if solved["hit_wall_clock"] else solved["status"]
    bundles = solved["bundles"] if kind == "cpsat" else row[f"{kind}_bundles"]
    return Program.from_bundles(
        bundles,
        ctx,
        checked,
        cycles=row[kind]["cycles"],
        solver_status=status,
        note=f"{what} slice ({row['kept_slots']} slots), {kind} program (thinned {row['thinned']['cycles']}, "
        f"greedy {row['rescheduled']['cycles']}, fixed CP-SAT {status}, "
        f"incumbent {solved.get('cycles', 'none')}, bound {solved['bound']:g}, stop {solved['stop']}, "
        f"used {solved['deterministic_time']:.5g} of {solved['budget']:g} deterministic units, "
        f"{solved['workers']} worker(s))",
    )


def _slice_bounds(row: dict, side: str) -> list[Bound]:
    graph_scope = REFERENCE_FIXED_SLICE if side == "reference" else f"{side} fixed slice graph"
    bounds = [
        Bound(capacity_floor(row["rescheduled"]["issues"]), graph_scope, "capacity floor"),
        Bound(row["graph_critical_path"], graph_scope, "longest latency path"),
    ]
    solved = row["cpsat"]
    if witness := solved.get("capacity_floor"):
        bounds.append(
            Bound(
                witness["bound"],
                graph_scope,
                f"{witness['engine']} capacity with {witness['side']} >= {witness['threshold']}",
            )
        )
    if solved["bound"] > 0:
        bounds.append(Bound(int(solved["bound"]), graph_scope, f"CP-SAT {solved['status']} lower bound"))
    return bounds


def native_stage1_row(batch: int, out: str, budget: int = 4) -> dict:
    """Refine and replay a graded, values-only h10/r16 plan at this batch."""
    from tempfile import TemporaryDirectory

    from solver.count_bounds.replay import simulate_samples

    default_shape = {"forest_height": 10, "batch_size": 256, "rounds": 16}
    expected_shape = default_shape | {"batch_size": batch}

    def replay(directory):
        kernel, plan = directory / "kernel.json", directory / "plan.json"
        data = json.loads(kernel.read_bytes())
        actual = {key: data.get(key) for key in expected_shape}
        if actual != expected_shape or data.get("values_only") is not True:
            raise ValueError(
                f"Stage 1 cache {kernel} does not contain the requested values-only h10/b{batch}/r16 kernel"
            )
        planned = json.loads(plan.read_bytes())["build_options"]
        plan_shape = default_shape | {key: planned[key] for key in expected_shape if key in planned}
        if plan_shape != expected_shape:
            raise ValueError(f"Stage 1 cache {plan} does not contain the requested h10/b{batch}/r16 plan")
        if planned.get("execution_contract") != "graded" or planned.get("values_only") is not True:
            raise ValueError(f"Stage 1 cache {plan} does not describe a graded values-only plan")
        cycles = simulate_samples(data, seeds=(123, 9241))["cycles"]
        return {"cycles": cycles, "instrs": data["instrs"], "budget": budget}

    revision = git_revision()
    cacheable = bool(revision) and not revision.endswith("+dirty")
    base = Path(out).resolve() / "stage1"
    target = base / revision / f"b{batch}-budget{budget}" / "verified"
    if cacheable and target.is_dir():
        return replay(target)

    parent = target.parent if cacheable else base
    parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".refine-", dir=parent) as tmp:
        pending = Path(tmp) / "output"
        pending.mkdir()
        kernel, plan = pending / "kernel.json", pending / "plan.json"
        command = [
            sys.executable,
            "-m",
            "scripts.emission_structure",
            "refine",
            "--batch-size",
            str(batch),
            "--budget",
            str(budget),
            "--execution-contract",
            "graded",
            "--out",
            str(plan),
            "--save-kernel",
            str(kernel),
            "--trace",
            str(pending / "trace.json"),
        ]
        run = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
        (pending / "run.log").write_text(run.stdout + run.stderr)
        if run.returncode or not (kernel.is_file() and plan.is_file()):
            raise RuntimeError(f"Stage 1 refine failed at b{batch}: {(run.stderr or run.stdout).strip()[-300:]}")

        result = replay(pending)
        if cacheable:
            # Only complete, replayed pairs reach the shared cache, and one
            # successful generation never replaces another.
            try:
                pending.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
                return replay(target)
        return result


def _batch_slice(public: int, batch: int, native_kind: str):
    groups = batch // 8

    def run(ctx: Context) -> Outcome:
        if native_kind == "stage1" and ctx.native_cpsat is not None:
            raise Refused("the Stage 1 refine rung currently schedules the picked plan with the greedy")
        ref_row = cached_slice(public_tape(public), groups, ctx.out)
        reference = _slice_program(ref_row, f"{public} tape", batch, ctx)
        bounds = _slice_bounds(ref_row, "reference")
        if native_kind == "895":
            tape = native_895_tape()
            nat_row = cached_slice(NATIVE_895, groups, ctx.out)
            native = _slice_program(nat_row, f"native 895 tape (sha256 {tape_sha(tape)[:12]})", batch, ctx)
            bounds += _slice_bounds(nat_row, "native")
        elif native_kind == "stage1":
            row = call_isolated("scripts.reduced_ladder:native_stage1_row", batch, str(ctx.out))
            native = Program.from_bundles(
                row["instrs"],
                ctx,
                "PROVED by the winning-plan build; PASSED (values only) on both layouts, seeds 123/9241",
                cycles=row["cycles"],
                note=f"emission_structure refine --batch-size {batch} --budget {row['budget']} (graded, greedy)",
            )
            bounds.append(Bound(capacity_floor(native.issues), "native op multiset", "capacity floor"))
        else:
            solver = ctx.native_cpsat
            row = call_isolated(
                "scripts.reduced_ladder:native_cold_row",
                10,
                batch,
                16,
                "packet",
                str(ctx.out / "reduced-full"),
                solver.generator_flags() if solver else None,
            )
            status, solved, cost = native_cpsat_result(
                ctx,
                row.get("schedule_cycles"),
                row.get("lb_cycles"),
                Path(row["log"]) if row.get("log") else None,
                lb_scope=row.get("lb_scope"),
            )
            native = Program.from_bundles(
                row["instrs"],
                ctx,
                "PROVED + PASSED (values only), both layouts, seeds 123/9241",
                cycles=row["cycles"],
                solver_status=status,
                lb_scope=row.get("lb_scope") if solver else None,
                note="generic native flags (reduced_full_kernels packet mode), "
                + (solver.describe() if solver else "greedy")
                + (f"; {cost}" if cost else ""),
            )
            bounds.append(Bound(capacity_floor(row["slots"]), "native op multiset", "capacity floor"))
            bounds += solved
        return Outcome(native=native, reference=reference, bounds=bounds)

    return run


def native_cold_row(
    height: int, batch: int, rounds: int, mode: str, out: str, scheduler_args: list[str] | None = None
) -> dict:
    """Build one native cold kernel (reduced_full_kernels.run) and return its row."""
    from scripts.research.reduced_full_kernels import run as build

    Path(out).mkdir(parents=True, exist_ok=True)
    row = build(Path(out), height, batch, rounds, mode, scheduler_args=scheduler_args)
    if row["status"] != "ok":
        raise RuntimeError(f"native refused: {row.get('last_error')}")
    kernel = Path(out) / row["kernel"]
    instrs = json.loads(kernel.read_text())["instrs"]
    return {
        "cycles": row["cycles"],
        "slots": {e: row["slots"][e] for e in ENGINES},
        "instrs": instrs,
        "kernel": str(kernel),
        "schedule_cycles": row.get("schedule_cycles"),
        "lb_cycles": row.get("lb_cycles"),
        "lb_scope": row.get("lb_scope"),
        "log": str(Path(out) / row["kernel"].replace(".kernel.json", ".log")),
    }


for _native in ("895", "generic", "stage1"):
    for _public in (880, 864, 865):
        for _batch in (8, 32, 64, 128):
            if _native == "generic" and _batch == 8:
                continue  # the generic packet mode needs 32 index words
            if _native == "stage1" and _batch != 32:
                continue  # Stage 1 compares its first reduced-batch study at b32
            register(
                Rung(
                    name=f"slice/h10-b{_batch}-r16/{_native}-vs-{_public}",
                    family="batch-slice",
                    interface=(
                        f"cold h10/r16 kernel on {_batch} items: tree + values[0:{_batch}] (zero indices) -> "
                        f"final values[0:{_batch}]"
                    ),
                    machine="full 12/6/2/2/1",
                    contract=(
                        "values only. "
                        + (
                            "Both sides: slices of full b256 tapes on their fixed frozen addresses (items >= {b} ignored)"
                            if _native == "895"
                            else "Native: its own batch-{b} graded layout. Reference: the public tape's fixed b256 frozen "
                            "addresses (items >= {b} ignored)"
                        )
                    ).format(b=_batch),
                    # the public tapes overwrite header and tree and hard-code the 7-word image
                    memory_contract="graded,layouts=frozen7",
                    native_how={
                        "895": "the graded 895 tape (artifacts/native/895.kernel.json), sliced and rescheduled exactly "
                        "as the reference",
                        "generic": f"generate_ssa_kernel.py greedy, reduced_full_kernels packet mode at h10/b{_batch}/r16",
                        "stage1": f"emission_structure refine --batch-size {_batch} --budget 4 (graded, greedy)",
                    }[_native],
                    reference_how=(
                        f"scripts/research/public_batch_slice.py: word-level slice of the {_public} tape for "
                        f"groups 0..{_batch // 8 - 1}, retimed over kernel_lift's fixed graph with greedy and CP-SAT"
                    ),
                    reference_kind="public-slice",
                    # The 895 side is the compiler's b256 tape sliced and rescheduled by a research tool, not
                    # what the compiler emits at this batch (stricter reading of #232 review item 2).
                    native_kind="research-synth" if _native == "895" else "compiler",
                    run=_batch_slice(_public, _batch, _native),
                    cost="medium",
                    doc="docs/research/reduced-ladder.md",
                )
            )


# ============================================================================
# Setup fragments: constant vectors and address arms (docs/research/broadcast-constant-setup.md)
# ============================================================================

SETUP_895 = ROOT / "artifacts" / "nwb"


def _setup(fragment: str, native_low: str, ref_low: str, mode: str):
    def run(ctx: Context) -> Outcome:
        from scripts.research import setup_fragment as sf

        kernel, ssa = SETUP_895 / "895.kernel.json", SETUP_895 / "895.ssa.json"
        if not kernel.exists() or not ssa.exists():
            raise MissingInput(
                f"{kernel} / {ssa} absent: copy the graded 895 kernel and scheduler JSON "
                "(docs/research/broadcast-constant-setup.md, Reproduce)"
            )
        res = sf.run_fragment(fragment, kernel, ssa, cpsat=(mode == "alone"))
        lows = {lw["lowering"]: lw for lw in res["lowerings"]}

        def prog(name):
            lw = lows[name]
            m = lw[mode]
            late = f", {len(m['late'])} live-outs later than the 895's first use" if m.get("late") else ""
            met = " (met)" if m["cycles"] == m["lower_bound"] else ""
            return Program.from_bundles(
                m["bundles"],
                ctx,
                m["checked"],
                cycles=m["cycles"],
                note=f"{lw['lanes']} arithmetic lanes; {lw['note']}; bound {m['lower_bound']}{met}{late}",
            )

        bounds = [
            Bound(
                lows[n][mode]["lower_bound"],
                f"{n} op list (fixed ops, any schedule)",
                "max(critical path, engine ops / width, lanes / 60"
                + (", CP-SAT 1 worker 10 s bound)" if mode == "alone" else ")"),
            )
            for n in (native_low, ref_low)
        ]
        return Outcome(
            native=prog(native_low),
            reference=prog(ref_low),
            bounds=bounds,
            note=f"window {res['window']} cycles; mode {mode}",
        )

    return run


# ============================================================================
# Round-prefix rungs: k-round kernels vs public prefix slices with the state stored back
# ============================================================================

PREFIX_SOURCES = SLICE_SOURCES + (
    "scripts/research/prefix_slice.py",
    "scripts/research/solver_budget.py",
    "verification/memory_alias.py",
    "upstream/tests/frozen_problem.py",
)
PREFIX_REFERENCE_DTIME = 10.0  # CP-SAT budget for the reference slice's own graph (floor 10: dtime accounting)
PREFIX_REFERENCE_WORKERS = 4
PREFIX_REFERENCE_SEED = 0
PREFIX_FIXED_SOURCES = (
    "scripts/research/prefix_fixed_reference.py",
    "scripts/research/fixed_instruction_control.py",
)
PREFIX_NATIVE_FIXED_SOURCES = (
    PREFIX_SOURCES
    + PREFIX_FIXED_SOURCES
    + (
        "scripts/research/prefix_fixed_native.py",
        "scripts/research/core_guided_retiming.py",
        "scripts/research/scratch_order_cut.py",
        "solver/count_bounds/replay.py",
        "problem.py",
        "uv.lock",
    )
)


def cached_fixed_native(kernel: Path, out: Path) -> dict:
    """Reuse the control across donors only when the exact native tape and solver match."""
    import hashlib
    from tempfile import NamedTemporaryFile

    from scripts.research.prefix_fixed_native import verify_cached

    tape = json.loads(kernel.read_text())
    budget = (PREFIX_REFERENCE_DTIME, PREFIX_REFERENCE_WORKERS, PREFIX_REFERENCE_SEED)
    dimensions = tuple(tape[key] for key in ("forest_height", "batch_size", "rounds")) + (
        tape.get("values_only", True),
    )
    source_hash = tape_sha(tape)
    digest = hashlib.sha256(json.dumps((source_hash, dimensions, budget)).encode())
    for source in PREFIX_NATIVE_FIXED_SOURCES:
        digest.update((ROOT / source).read_bytes() + b"\0")
    path = out / "prefix-fixed-native" / f"{digest.hexdigest()[:24]}.json"
    cached = path.exists()
    if cached:
        controls = json.loads(path.read_text())
    else:
        controls = call_isolated("scripts.research.prefix_fixed_native:measure_path", str(kernel.resolve()), *budget)
    if controls["source_sha256"] != source_hash:
        raise RuntimeError("native prefix control was measured on a different tape")
    if cached:
        verify_cached(tape, controls)
    elif not controls["fixed_cpsat"]["hit_wall_clock"]:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
            json.dump(controls, tmp)
        Path(tmp.name).replace(path)
    return {
        kind: {k: v for k, v in controls[kind].items() if k != "bundles"}
        | {"source_sha256": source_hash, "layouts": controls["layouts"]}
        for kind in ("greedy", "fixed_cpsat")
    }


def cached_prefix_slice(public: int, groups: int, rounds: int, out: Path) -> dict:
    """Read or solve one prefix reference shared across compiler variants.

    Keep the fixed-instruction arm in its own cache so an existing optional-shift or renamed run
    can supply the original slice without solving those arms again. Replay cached tapes on a hit.
    """
    import hashlib

    from scripts.research.prefix_fixed_reference import verify
    from scripts.research.prefix_slice import check

    tape_path = public_tape(public)
    tape = json.loads(tape_path.read_text())
    key = (
        tape_sha(tape),
        tape["forest_height"],
        tape["batch_size"],
        tape["rounds"],
        groups,
        rounds,
        PREFIX_REFERENCE_DTIME,
        PREFIX_REFERENCE_WORKERS,
        PREFIX_REFERENCE_SEED,
    )
    digest = hashlib.sha256(json.dumps(key).encode())
    for source in PREFIX_SOURCES:
        digest.update((ROOT / source).read_bytes() + b"\0")
    path = out / "prefix-slices" / f"{digest.hexdigest()[:24]}.g{groups}.r{rounds}.json"
    if path.exists():
        row = json.loads(path.read_text())
        programs = [("original", row["original"]), ("rescheduled", row["rescheduled"])]
        programs += [("cpsat", row["cpsat"])] if (row.get("cpsat") or {}).get("bundles") else []
        for kind, entry in programs:
            bundles = entry["bundles"] if kind == "cpsat" else row[f"{kind}_bundles"]
            cycles = check(tape, bundles, groups, rounds, tuple(range(20_000, 20_064)))
            if cycles != entry["cycles"]:
                raise RuntimeError(f"cached {kind} prefix slice ran {cycles} cycles, cache says {entry['cycles']}")
    else:
        row = call_isolated(
            "scripts.research.prefix_slice:measure_path",
            str(tape_path),
            groups,
            rounds,
            PREFIX_REFERENCE_DTIME,
            PREFIX_REFERENCE_WORKERS,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row) + "\n")

    digest.update(json.dumps(row["original_bundles"]).encode())
    for source in PREFIX_FIXED_SOURCES:
        digest.update((ROOT / source).read_bytes() + b"\0")
    fixed_path = out / "prefix-fixed-slices" / f"{digest.hexdigest()[:24]}.g{groups}.r{rounds}.json"
    if fixed_path.exists():
        fixed = json.loads(fixed_path.read_text())
        if "bundles" in fixed and verify(tape, row["original_bundles"], fixed, groups, rounds) != fixed["cycles"]:
            raise RuntimeError("cached fixed-instruction prefix slice has inconsistent cycle counts")
    else:
        fixed = call_isolated(
            "scripts.research.prefix_fixed_reference:measure_path",
            str(tape_path),
            str(path),
            groups,
            rounds,
            PREFIX_REFERENCE_DTIME,
            PREFIX_REFERENCE_WORKERS,
            PREFIX_REFERENCE_SEED,
        )
        fixed_path.parent.mkdir(parents=True, exist_ok=True)
        fixed_path.write_text(json.dumps(fixed) + "\n")
    return row | {"fixed_cpsat": fixed}


def prefix_native_row(groups: int, rounds: int, variant: str, out: str, solver_options: dict) -> dict:
    """One scripts/research/prefix_native.py build (CP-SAT), for call_isolated."""
    from scripts.research.prefix_native import build

    Path(out).mkdir(parents=True, exist_ok=True)
    row = build(groups, rounds, variant, Path(out), NativeCpsat(**solver_options))
    kernel = Path(out) / f"h10-b{8 * groups}-r{rounds}-{variant}.kernel.json"
    row["instrs"] = json.loads(kernel.read_text())["instrs"]
    row["kernel"] = str(kernel)
    return row


def _round_prefix(public: int, batch: int, rounds: int, variant: str):
    groups = batch // VLEN_WORDS

    def run(ctx: Context) -> Outcome:
        row = cached_prefix_slice(public, groups, rounds, ctx.out)
        # The reference is the best of its programs: original order, greedy reschedule and the CP-SAT
        # schedule of the slice graph (OPTIMAL there means optimal for the tape's own scratch allocation).
        solved_ref = row.get("cpsat") or {}
        programs = {"original": row["original_bundles"], "rescheduled": row["rescheduled_bundles"]}
        cycles = {"original": row["original"]["cycles"], "rescheduled": row["rescheduled"]["cycles"]}
        if solved_ref.get("bundles"):
            programs["cpsat"], cycles["cpsat"] = solved_ref["bundles"], solved_ref["cycles"]
        fixed_ref = row["fixed_cpsat"]
        if "bundles" in fixed_ref:
            programs["fixed_cpsat"], cycles["fixed_cpsat"] = fixed_ref["bundles"], fixed_ref["cycles"]
        kind = min(cycles, key=lambda k: (cycles[k], k != "original"))
        chosen_solve = {"cpsat": solved_ref, "fixed_cpsat": fixed_ref}.get(kind, {})
        reference = Program.from_bundles(
            programs[kind],
            ctx,
            f"values[0:{batch}] after {rounds} rounds vs the frozen reference on the full b256 image, "
            f"{row['check_seeds'][2]} inputs; slice closure sampled ({row['traced_inputs']} traced inputs)",
            cycles=cycles[kind],
            solver_status=chosen_solve.get("status", ""),
            note=f"{public} slice ({row['kept_slots']} slots) + stores, {kind} program (original order "
            f"{cycles['original']}, greedy reschedule {cycles['rescheduled']}"
            + (
                f", CP-SAT {solved_ref['status']} {solved_ref.get('cycles')} (bound {solved_ref['bound']:.0f}, "
                f"{solved_ref['deterministic_time']:.2f} dtime of {solved_ref['budget']}, {solved_ref['workers']} workers)"
                if solved_ref
                else ""
            )
            + f", fixed-instruction CP-SAT {fixed_ref['status']} {fixed_ref.get('cycles')} "
            f"(bound {fixed_ref['bound']:.0f}, {fixed_ref['deterministic_time']:.2f} dtime of {fixed_ref['budget']}, "
            f"{fixed_ref['workers']} workers); restore constant {row['restore_constant']:#x}",
        )
        bounds = [Bound(row["graph_critical_path"], "reference slice graph (kept addresses)", "longest latency path")]
        renamed = row.get("renamed") or {}
        if renamed.get("status") == "OPTIMAL":
            bounds.append(
                Bound(
                    int(renamed["bound"]),
                    "reference slice ops renamed (value edges only: any scratch/memory allocation)",
                    "CP-SAT OPTIMAL",
                )
            )
        elif renamed.get("critical_path"):
            bounds.append(
                Bound(
                    renamed["critical_path"], "reference slice ops renamed (value edges only)", "longest latency path"
                )
            )
        if solved_ref.get("status") == "OPTIMAL":
            bounds.append(Bound(int(solved_ref["bound"]), "reference slice graph (kept addresses)", "CP-SAT OPTIMAL"))
        if fixed_ref["status"] == "OPTIMAL":
            bounds.append(
                Bound(int(fixed_ref["bound"]), "reference slice exact instructions and addresses", "CP-SAT OPTIMAL")
            )
        solver = ctx.native_cpsat
        if variant == "base":
            native_row = call_isolated(
                "scripts.reduced_ladder:native_cold_row",
                10,
                batch,
                rounds,
                "base",
                str(ctx.out / "reduced-full"),
                solver.generator_flags() if solver else None,
            )
            log = Path(native_row["log"]) if native_row.get("log") else None
            how = "reduced_full_kernels base emission"
        else:
            if solver is None:
                raise RuntimeError("prefix native variants are built with CP-SAT only (--native-cpsat)")
            log = ctx.out / "prefix-native" / f"h10-b{batch}-r{rounds}-{variant}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            native_row = call_isolated(
                "scripts.reduced_ladder:prefix_native_row",
                groups,
                rounds,
                variant,
                str(ctx.out / "prefix-native"),
                asdict(solver),
                log=log,
            )
            if not native_row.get("proved"):
                raise RuntimeError("native kernel not PROVED by the dataflow replay")
            how = f"scripts/research/prefix_native.py {variant}"
        status, solved, cost = native_cpsat_result(
            ctx,
            native_row.get("schedule_cycles"),
            native_row.get("lb_cycles"),
            log,
            lb_scope=native_row.get("lb_scope"),
        )
        native = Program.from_bundles(
            native_row["instrs"],
            ctx,
            "PROVED + PASSED (values only), both layouts",
            cycles=native_row["cycles"],
            solver_status=status,
            lb_scope=native_row.get("lb_scope") if solver else None,
            note=f"{how}, " + (solver.describe() if solver else "greedy") + (f"; {cost}" if cost else ""),
        )
        return Outcome(
            native=native,
            reference=reference,
            bounds=bounds + solved,
            reference_controls={"fixed_cpsat": {k: v for k, v in fixed_ref.items() if k != "bundles"}},
            native_controls=cached_fixed_native(Path(native_row["kernel"]), ctx.out),
        )

    return run


_SETUP_MODES = {
    "alone": "cycles until every live-out is ready, fragment alone",
    "lane-bound": "fragment + 60 x window pool lanes (a window with no idle lane)",
    "lane+load-bound": "fragment + 60 x window pool lanes + 2 x window LOAD ops",
}
for _frag, _ref, _kind, _modes in (
    ("addr-arms", "880-staged/w1", "public-motif", ("lane-bound", "lane+load-bound")),
    ("all-broadcasts", "864-header-derived", "public-motif", ("alone", "lane+load-bound")),
    ("cached-pairs", "pair-high-bcast", "semantic-spec", ("lane-bound",)),
):
    for _mode in _modes:
        register(
            Rung(
                name=f"setup/{_frag}/{_mode}",
                family="setup-fragment",
                interface=f"live-outs: {_frag} vectors of the 895 (scratch); live-ins: frozen memory image, scratch zero",
                machine="full 12/6/2/2/1",
                contract=(
                    "FragmentMemory: memory immutable except one writable staging window, the last 8 words "
                    "of the index array (legal only under values-only output); live-outs equal the 895's "
                    "own broadcast values (replay); seeds 123, 9241"
                    if _frag == "addr-arms"
                    else "FragmentMemory: memory immutable, scratch live-outs equal the 895's own broadcast "
                    "values (replay); seeds 123, 9241"
                ),
                native_how="895 SSA cone of the live-outs, op for op, 895 const/add_imm encodings; list-scheduled",
                reference_how=f"{_ref} lowering (scripts/research/setup_fragment.py); list-scheduled",
                reference_kind=_kind,
                native_kind="research-synth",
                run=_setup(_frag, "native", _ref, _mode),
                cost="medium" if _mode == "alone" else "light",
                doc="docs/research/broadcast-constant-setup.md",
            )
        )


PAIR_BUILD_FLAGS = [
    "--rounds",
    "4",
    "--batch-size",
    "64",
    "--use-greedy",
    "--cached-select",
    "bits-flow",
    "--tree-reduce-max-depth",
    "2",
    "--merge-hash-stages",
    "--index-form",
    "mirrored",
    "--select-bit-source",
    "path",
    "--transform",
    "coalesce-loads",
    "--cached-pair-high",
    "broadcast",
    "--validate",
    "-q",
]


def _setup_pairs_build(ctx: Context) -> Outcome:
    """Native side emitted by the compiler (a reduced build), not read from the 895's graph."""
    from scripts.research import setup_fragment as sf

    kernel, ssa = SETUP_895 / "895.kernel.json", SETUP_895 / "895.ssa.json"
    if not kernel.exists() or not ssa.exists():
        raise MissingInput(f"{kernel} / {ssa} absent (docs/research/broadcast-constant-setup.md, Reproduce)")
    import importlib.util

    if importlib.util.find_spec("scheduler_rs") is None:
        raise MissingInput("scheduler_rs is not installed (./scripts/build_scheduler_rs.sh --release)")
    from kernel_build_args import EMISSION_DEFAULTS

    if "cached_pair_high" not in EMISSION_DEFAULTS:
        raise MissingInput("needs --cached-pair-high (PR #257)")
    ctx.out.mkdir(parents=True, exist_ok=True)
    b_ssa, b_kernel = ctx.out / "pairs_build.ssa.json", ctx.out / "pairs_build.kernel.json"
    log = subprocess.run(
        [
            sys.executable,
            str(ROOT / "generate_ssa_kernel.py"),
            *PAIR_BUILD_FLAGS,
            "--output-json",
            str(b_ssa),
            "--save-kernel",
            str(b_kernel),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if log.returncode or "PROVED" not in log.stdout or "PASSED" not in log.stdout:
        raise RuntimeError(f"reduced pair build failed or not PROVED/PASSED:\n{log.stdout[-2000:]}{log.stderr[-2000:]}")
    res = sf.run_fragment("cached-pairs", kernel, ssa, cpsat=False, build=(b_ssa, b_kernel))
    lows = {lw["lowering"]: lw for lw in res["lowerings"]}

    def prog(name):
        lw = lows[name]
        m = lw["lane-bound"]
        return Program.from_bundles(
            m["bundles"],
            ctx,
            m["checked"],
            cycles=m["cycles"],
            note=f"{lw['lanes']} arithmetic lanes; {lw['note']}; bound {m['lower_bound']}",
        )

    return Outcome(
        native=prog("native-build"),
        reference=prog("pair-high-bcast"),
        bounds=[
            Bound(
                lows[n]["lane-bound"]["lower_bound"],
                f"{n} op list (fixed ops, any schedule)",
                "max(critical path, engine ops / width, lanes / 60)",
            )
            for n in ("native-build", "pair-high-bcast")
        ],
        note=f"window {res['window']}; build: generate_ssa_kernel.py {' '.join(PAIR_BUILD_FLAGS)}",
    )


register(
    Rung(
        name="setup/cached-pairs-build/lane-bound",
        family="setup-fragment",
        interface="live-outs: base and high vectors of the 3 depth-1/2 leaf pairs (scratch); live-ins: frozen memory image",
        machine="full 12/6/2/2/1",
        contract="FragmentMemory: memory immutable, scratch live-outs equal the 895's pair values (replay, both seeds)",
        native_how="pair-arm cone of a reduced compiler build (r4/b64 bits-flow, coalesce-loads), PROVED and PASSED",
        reference_how="pair-high-bcast hand lowering of the 895's arms",
        reference_kind="semantic-spec",
        native_kind="research-synth",
        run=_setup_pairs_build,
        cost="medium",
        doc="docs/research/broadcast-constant-setup.md",
    )
)


VLEN_WORDS = 8
PREFIX_VARIANTS = {
    "base": "reduced_full_kernels base emission",
    "base-transforms": (
        "base emission + --transform coalesce-loads, pure-cse, vector-constants, header-read, pointer-increments "
        "(the 891 recipe's shape-free load/constant transforms), --memory-contract graded"
    ),
    "recipe891": "the 891 recipe truncated to these rounds and groups (scripts/research/prefix_native.py)",
}
for _public, _batch, _rounds, _variant in itertools.product((880, 864, 865), (8, 32), (3, 4), PREFIX_VARIANTS):
    register(
        Rung(
            name=f"prefix/h10-b{_batch}-r{_rounds}/vs-{_public}" + ("" if _variant == "base" else f"/{_variant}"),
            family="round-prefix",
            # The public slice overwrites header words, so the rung compares under graded.
            memory_contract="graded",
            interface=(
                f"cold h10 kernel, {_rounds} rounds on {_batch} items: tree + values[0:{_batch}] (zero indices) "
                f"-> values[0:{_batch}] after {_rounds} rounds"
            ),
            machine="full 12/6/2/2/1",
            contract=(
                "values only. Native: its own batch-{b} graded layout, input frame preserved. Reference: the "
                "public tape's fixed b256 frozen addresses (items >= {b} ignored); the public slice "
                "OVERWRITES input memory (header words), which the native contract does not allow"
            ).format(b=_batch),
            native_how=f"generate_ssa_kernel.py --rounds {_rounds}, {PREFIX_VARIANTS[_variant]}",
            reference_how=(
                f"scripts/research/prefix_slice.py: the {_public} tape cut to rounds 0..{_rounds - 1}, groups "
                f"0..{_batch // 8 - 1}, state stored back to values (restore constant XORed in), the shorter "
                "of original order, a greedy reschedule and a CP-SAT schedule of the slice graph "
                '("slice+stores")'
            ),
            reference_kind="public-slice",
            native_kind="compiler",
            run=_round_prefix(_public, _batch, _rounds, _variant),
            cost="medium",
            owner="W1",
            doc="docs/research/reduced-ladder.md",
        )
    )


# ============================================================================
# Placeholders: interfaces with no runnable side yet (fill them, keep the names)
# ============================================================================

PLACEHOLDERS = (
    (
        "startup/first-bundles",
        "fragment",
        "cold entry: frozen header + raw memory -> the constants, broadcasts and pointers round 0 needs",
        "first 6 cycles idle: 24.375 eq (895) vs 7.875 eq (880), R/frontier-capacity.md",
        "a FragmentMemory spec of the round-0 live-ins, the 880 first bundles retimed as reference (W2)",
    ),
    (
        "drain/final-stores",
        "fragment",
        "last hash output of each group in scratch -> 32 value VSTOREs",
        "last 6 cycles idle: 18 eq (895) vs 14.5 eq (880)",
        "a tail cut of the 880 and 895 tapes with the same live-ins (W2)",
    ),
    (
        "shallow/d0-d2",
        "fragment",
        "cached D0-D2 selects for one group: state, path bits, cached nodes -> mixed state",
        "no isolated measurement",
        "880 R0-R2 group-0 cut via reduced_exact + a native lowering (W4)",
    ),
    (
        "deep/d5-d9-readout",
        "fragment",
        "D5-D9 record readout for one group (4-word stride records, d5 anchor carry, d8 from d7 packet)",
        "portable cone 5,314 lanes vs 861 3,130 (R/d5-d9-slot-budget.md)",
        "compacted 861/864/865 group cut (reducer + retime) and a native record lowering (W5)",
    ),
    (
        "d10/scalar-payload",
        "fragment",
        "D9 state + index -> D10 node payload landed for the hash",
        "endpoint replay 0 marginal issues (R/d5-d9-boundary.md)",
        "864/865 D10 cut and native terminal form (W6)",
    ),
    (
        "hash/boundary-c5-tail",
        "fragment",
        "hash input -> stored/forwarded hash output across a round boundary (C5 tail)",
        "+256 XOR lanes vs 861/864 (R/public-hash-traces.md)",
        "864 sole-reader raw-hash fold cut vs native hash tail (W3)",
    ),
)

for _name, _family, _iface, _why, _needs in PLACEHOLDERS:
    register(
        Rung(
            name=_name,
            family=_family,
            interface=_iface,
            machine="full 12/6/2/2/1",
            contract="FragmentMemory (to be fixed by whoever fills the rung)",
            native_how="MISSING",
            reference_how="MISSING",
            reference_kind="none",
            native_kind="none",
            run=None,
            needs=f"{_needs}. Motivation: {_why}",
        )
    )


# ============================================================================
# Rungs owned by other streams (run in their PRs until they register here)
# ============================================================================

EXTERNAL = (
    # name, owner, where, known fix, state
    (
        "startup/4",
        "W2",
        "PR #241 / #252 (scripts/research/endpoint_rungs.py)",
        "R30 header read, R35 pointer increments",
        "not started",
    ),
    ("startup/8", "W2", "PR #241 / #252", "R30 header read, R35 pointer increments", "not started"),
    ("drain/8", "W3", "PR #254 + tail reallocation", "R28 hash-tail fold, tail scratch reallocation", "not started"),
    ("hash-tail/fragment", "W3", "PR #253", "R28 hash-tail fold", "not started"),
)

for _name, _owner, _where, _fix, _state in EXTERNAL:
    register(
        Rung(
            name=_name,
            family="external",
            interface=f"see {_where}",
            machine="full 12/6/2/2/1",
            contract="see the owner's PR",
            native_how="owner's PR",
            reference_how="owner's PR",
            reference_kind="none",
            native_kind="none",
            run=None,
            owner=_owner,
            fix=_fix,
            fix_state=_state,
            reported=f"run in {_where}; verdict not imported",
            needs=f"register the runnable rung here ({_where})",
        )
    )


def annotate(prefix: str, **fields) -> None:
    if fields.get("native_kind", "none") not in NATIVE_KINDS:
        raise ValueError(f"unknown native_kind {fields['native_kind']!r}")
    for name, rung in RUNGS.items():
        if name.startswith(prefix):
            for key, value in fields.items():
                setattr(rung, key, value)


annotate(
    "warm-packet/",
    fix_state="hand-written match",
    fix="emit the packet lowering from the compiler (spec-packet inference is the route)",
)
SPEC_FIX = "move spec packet inference (spec_packet_choice) into the compiler's emission choices"
annotate("spec-packet/", fix_state="hand-written match", fix=SPEC_FIX)  # spec_packet_choice: research-synth (#232)
annotate("880-group-packet/", fix_state="hand-written match", fix=SPEC_FIX)
for _prefix in (
    "warm-packet/",
    "spec-packet/",
    "880-group-packet/",
    "bank-handoff/",
    "cold/",
    "packet-machine/",
    "public-bank/",
    "slice/",
):
    annotate(_prefix, owner="W1")
annotate("kiet865-", owner="W5", fix="4-word record D5/D6 lowering")
annotate("861-", owner="W5", fix="native lowering on the exported 861 boundary")
annotate("startup/first-bundles", owner="W2")
annotate("drain/final-stores", owner="W2")
annotate("shallow/d0-d2", owner="W4")
annotate("deep/d5-d9-readout", owner="W5")
annotate("d10/scalar-payload", owner="W6")
annotate("hash/boundary-c5-tail", owner="W3")
annotate("nwa", owner="W8")
annotate(
    "nwa/",
    fix="overlap child select (child-first layout, demanded packet select) emitted by the compiler as a Stage 1 site choice (#287)",
)
annotate("nwa-loaded/", fix="R29 bilinear address, R31 signed offset, R33")
annotate("setup/", owner="NW-B", fix="per-constant vector-constant choice in CP-SAT (#290, #293)")
for _name, _rung in RUNGS.items():
    if "/generic-vs-" in _name:
        _rung.fix = "Stage 1 refine at the reduced batch (the generic flags are not the compiler's best plan)"
    elif "/895-vs-" in _name:
        _rung.fix = (
            "provisional: both slices inherit b256 scratch addresses (about 90 cycles of their longest "
            "path); re-allocate before acting on the verdict"
        )
    if _rung.run is None and _rung.family != "external":
        _rung.native_kind = "none"


# ============================================================================
# Driver
# ============================================================================


def run_child(name: str, ctx: Context) -> dict:
    if sys.flags.optimize:
        # The wrapped checks (reduced_exact.check, the reducers' replays) use `assert`.
        raise SystemExit("refusing to run a rung under PYTHONOPTIMIZE / -O: its checks use assert")
    rung = RUNGS[name]
    if rung.run is None:
        raise SystemExit(f"{name} is a placeholder: nothing to run")
    ctx = Context(out=ctx.out, cases=ctx.cases, machine=rung.machine, native_cpsat=ctx.native_cpsat)
    started = time.monotonic()
    try:
        outcome = rung.run(ctx)
        check_outcome(outcome, rung)
        status = "ok"
        error = ""
    except MissingInput as exc:
        outcome, status, error = Outcome(), "missing-input", str(exc)
    except Refused as exc:
        outcome, status, error = Outcome(), "refused", str(exc)
    except Exception as exc:  # noqa: BLE001 - recorded, never presented as a result
        outcome, status, error = Outcome(), "error", f"{type(exc).__name__}: {exc}"
    return {
        "rung": name,
        "status": status,
        "error": error,
        "seconds": round(time.monotonic() - started, 1),
        "verdict": verdict(outcome, rung) if status == "ok" else status.upper(),
        "outcome": asdict(outcome),
        "cases": ctx.cases,
        "native_kind": rung.native_kind,
        "reference_kind": rung.reference_kind,
    }


def native_cpsat_args(solver: NativeCpsat) -> list[str]:
    return [
        "--native-cpsat",
        str(solver.dtime),
        "--native-cpsat-workers",
        str(solver.workers),
        "--native-cpsat-symmetry-rows",
        solver.symmetry_rows,
        "--native-cpsat-disable",
        solver.disable,
    ]


def run_isolated(name: str, ctx: Context) -> dict:
    result_path = ctx.out / "rungs" / (name.replace("/", "__") + ".json")
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.unlink(missing_ok=True)  # never read a previous run's result as this one's
    cmd = [
        sys.executable,
        "-m",
        "scripts.reduced_ladder",
        "--child",
        name,
        "--out",
        str(ctx.out),
        "--cases",
        str(ctx.cases),
        "--child-result",
        str(result_path),
        *(native_cpsat_args(ctx.native_cpsat) if ctx.native_cpsat else []),
    ]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.returncode or not result_path.exists():
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        return {
            "rung": name,
            "status": "error",
            "verdict": "ERROR",
            "outcome": asdict(Outcome()),
            "error": f"child exit {proc.returncode}: {' | '.join(tail)}",
            "cases": ctx.cases,
        }
    return json.loads(result_path.read_text())


def load_results(out: Path) -> dict:
    path = out / "results.json"
    return json.loads(path.read_text()) if path.exists() else {"rungs": {}}


def git_revision() -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    return proc.stdout.strip() + ("+dirty" if dirty else "")


def _fmt_issues(program: dict | None) -> str:
    if not program:
        return "—"
    return "/".join(str(program["issues"].get(e, 0)) for e in ENGINES)


def _fmt_cycles(program: dict | None) -> str:
    if not program or program.get("cycles") is None:
        return "—"
    if program.get("cycles_kind") != "executed":
        return f"({program['cycles']} span)"
    return str(program["cycles"])


def table_rungs() -> list[str]:
    """Rungs in the results table: every registered rung except external ones (run in their owners' PRs)."""
    return [n for n, r in RUNGS.items() if r.family != "external"]


def entry_verdict(name: str, entry: dict) -> str:
    """The verdict of a saved entry, recomputed from the current registry (kinds may have been
    corrected since the run); errors, refusals and missing inputs keep their status and note."""
    if entry["status"] != "ok":
        return entry["verdict"] + (f": {entry['error'][:120]}" if entry.get("error") else "")
    return verdict(entry["outcome"], RUNGS[name])


def _fmt_measured(entry: dict | None) -> str:
    if entry is None:
        return "—"
    return f"`{entry.get('revision', '?')}` ({entry.get('cases', '?')} cases)"


def not_run_text(rung: Rung) -> str:
    needs = " (needs a scheduler_rs build)" if rung.native_kind == "compiler" else ""
    return f"not run at this revision{needs}"


def _native_solver_bound(bound: dict) -> bool:
    # Persisted native_cpsat_result labels, including those written before scope versioning.
    return bound["how"].startswith("CP-SAT ") and bound["applies_to"].startswith(
        ("native op graph", "native local scheduling window", "recorded native CP-SAT model")
    )


def _verified_bound(native: dict | None, bound: dict) -> bool:
    return not _native_solver_bound(bound) or bool(
        native and native.get("lb_scope_version") == 1 and native.get("lb_scope")
    )


def native_minus_bound(native: dict | None, bounds: list[dict]) -> str:
    """Native cycles minus the strongest bound that covers the native side (its own lowering
    family or op graph, or the interface). Never a bound on the reference's graph."""
    if not native or native.get("cycles") is None or native.get("cycles_kind") != "executed":
        return "—"
    own = [
        b["cycles"]
        for b in bounds
        if b["applies_to"].startswith(("native", "interface"))
        and _verified_bound(native, b)
        and (not _native_solver_bound(b) or native.get("lb_scope") == "emission")
    ]
    return str(native["cycles"] - max(own)) if own else "—"


def rung_status(name: str, results: dict) -> str:
    """The rung's verdict, always recomputed from the saved outcome and the registry (kinds, solver
    status); a saved entry without its outcome is never trusted."""
    rung = RUNGS[name]
    if rung.run is None:
        return placeholder_outcome(rung)
    entry = results["rungs"].get(name)
    if entry is None:
        return "NOT RUN"
    if "outcome" not in entry or "status" not in entry:
        return "INVALID (saved entry has no outcome)"
    return entry_verdict(name, entry)


def deficiencies(results: dict) -> list[tuple]:
    """Open defects, most severe first: every LOSE (by size, qualifiers kept in the status), NO-NATIVE,
    then the unresolved (not run, errors, NOT PROVED, CONTROL-ONLY / SLICE-ONLY comparisons, external
    rungs), then hand-written matches and beats (the compiler does not emit them yet). Only a bare
    MATCH / BEAT and NO-REFERENCE are left out."""
    rows = []
    for name, rung in RUNGS.items():
        status = rung_status(name, results)
        lose = re.search(r"\bLOSE by (\d+)", status)
        if rung.family == "external":
            rows.append((2, 0, name, rung, rung.reported))
        elif lose:
            rows.append((0, -int(lose.group(1)), name, rung, status))
        elif status == "NO-NATIVE":
            rows.append((1, 0, name, rung, status))
        elif status == "NOT RUN":
            rows.append((2, 0, name, rung, "unknown (not run at this revision)"))
        elif status.split()[0] in NATIVE_LABELS.values() and status.split()[1] in PASSING:
            rows.append((3, 0, name, rung, status))
        elif status.split()[0] not in PASSING and status != "NO-REFERENCE":
            rows.append((2, 0, name, rung, status))
    return sorted(rows, key=lambda r: (r[0], r[1], r[2]))


def deficiency_table(results: dict) -> str:
    lines = ["| Rung | Owner | Status | Known fix | Fix state |", "|---|---|---|---|---|"]
    for _, _, name, rung, status in deficiencies(results):
        lines.append(f"| `{name}` | {rung.owner} | {status} | {rung.fix or '—'} | {rung.fix_state} |")
    return "\n".join(lines)


def markdown_table(results: dict, names=None) -> str:
    rows = [
        "| Rung | Owner | Machine | Native kind | Native cycles | Reference cycles | Verdict | Native − bound | "
        "Bounds | Native ALU/VALU/LOAD/STORE/FLOW | Reference ALU/VALU/LOAD/STORE/FLOW | Ref kind | Measured at |",
        "|---|---|---|---|---:|---:|---|---:|---|---|---|---|---|",
    ]
    for name in names or table_rungs():
        rung = RUNGS[name]
        entry = results["rungs"].get(name)
        if rung.run is None:
            verdict_text, native, reference, bounds, entry = "PLACEHOLDER", None, None, [], None
        elif entry is None:
            # no verdict and no number: nothing from an earlier revision is shown under this one
            verdict_text, native, reference, bounds = not_run_text(rung), None, None, []
        else:
            outcome = entry["outcome"]
            native, reference, bounds = outcome["native"], outcome["reference"], outcome["bounds"]
            verdict_text = entry_verdict(name, entry)
        bound_text = (
            "; ".join(f"≥{b['cycles']} ({b['applies_to']}; {b['how']})" for b in bounds if _verified_bound(native, b))
            or "—"
        )
        gap = native_minus_bound(native, bounds)
        rows.append(
            f"| `{name}` | {rung.owner} | {rung.machine.split()[0]} | {rung.native_kind} | "
            f"{_fmt_cycles(native)} | {_fmt_cycles(reference)} | {verdict_text} | {gap} | {bound_text} | "
            f"{_fmt_issues(native)} | {_fmt_issues(reference)} | {rung.reference_kind} | "
            f"{_fmt_measured(entry)} |"
        )
    return "\n".join(rows)


FAMILY_NOTES = {
    "batch-slice": (
        "The public builders assert h10/b256/r16, so no public kernel can be captured at a reduced shape. "
        "These rungs keep the full-size emissions and reduce the batch: `scripts/research/public_batch_slice.py` "
        "executes a tape, records for every written word the words it was computed from (lane-exact; scalar "
        "operands and addresses feed every lane, memory by concrete address), and keeps every slot that owns a "
        "word in the backward closure of the final values of items 0..8G-1, unioned over random inputs until 16 "
        "in a row add nothing. Vector ops shared with other groups stay whole; their other lanes compute "
        "garbage that nothing reads. The kept slots are rescheduled by `reschedule_kernel.greedy` over "
        "`kernel_lift.lift`'s graph of the kept program (exact scratch edges at the kept addresses, memory edges "
        "where Z3 finds addresses can be equal, Assumption A). Fixed-instruction CP-SAT schedules the same graph "
        "with one worker and a budget of 10 deterministic units. Every incumbent retains the engine, opcode and "
        "physical operands of every kept slot. All calendars are checked on 128 fresh inputs. Each side uses the "
        "shortest checked calendar across thinned original order, greedy and CP-SAT. A solve without OPTIMAL "
        "keeps its unproved status even when the best replayed calendar is the original or greedy one. A verified "
        "compiler calendar below a lower bound for the fixed public graph establishes a slice-only timing win "
        "even when the reference optimum remains open. First runs "
        "can take several minutes. Slices are cached under artifacts/reduced-ladder/slices/ with their solver "
        "settings and each stored calendar is replayed on every hit. The slice closure is sampled. "
        "`895-vs-*` rungs slice the graded 895 "
        "tape with the same slicer and rescheduler (like for like: both are b256 emissions on fixed frozen "
        "addresses); `generic-vs-*` rungs compile natively at the reduced batch with generic flags (not the "
        "895 configuration). The `stage1-vs-*` rungs pick an emission plan at batch 32 using Stage 1 refine, "
        "then schedule it with the greedy. **Regime caveat:** at b8-b128 the slices sit near the longest path of their own "
        "graph and far above their capacity floor, i.e. they are latency-bound, while the b256 kernels are "
        "throughput-bound. A batch-slice verdict therefore compares per-group dependence depth plus setup, not "
        "the work-lane gap that separates 895 from 880 at full size."
    ),
    "round-prefix": (
        "Reproduce the full-model CP-SAT comparison with "
        "`uv run python -m scripts.reduced_ladder --family round-prefix --native-cpsat 10`. "
        "The native and reference solves each have a budget of 10 deterministic time units and use four workers. "
        "The native builds use the makespan objective, checked symmetry rows and every capacity constraint group. "
        "The [fixed-instruction control](round-prefix-fixed-instruction.md) retimes each donor's exact slice "
        "alongside the optional VALU-to-ALU shift solve and the renamed relaxation."
    ),
    "public-fragment": (
        "Retained slices of public tapes replayed in their original bundles. Their spans are not compacted "
        "programs and are never compared."
    ),
}


def rung_catalogue() -> str:
    lines = []
    for family in dict.fromkeys(r.family for r in RUNGS.values()):
        lines.append(f"### {family}\n")
        if family in FAMILY_NOTES:
            lines.append(FAMILY_NOTES[family] + "\n")
        for rung in (r for r in RUNGS.values() if r.family == family):
            lines.append(
                f"- **`{rung.name}`** ({rung.cost}). Interface: {rung.interface}. Contract: "
                f"{rung.contract}."
                + (f" Memory contract: `{rung.memory_contract}`." if rung.memory_contract else "")
                + f" Native ({rung.native_kind}): {rung.native_how}. "
                f"Reference ({rung.reference_kind}): {rung.reference_how}."
                + (f" Needs: {rung.needs}." if rung.needs else "")
                + (f" Doc: `{rung.doc}`." if rung.doc else "")
            )
        lines.append("")
    return "\n".join(lines)


DOC_HEAD = """# Reduced reference ladder

Generated by `uv run python -m scripts.reduced_ladder --write-doc docs/research/reduced-ladder.md` from
`artifacts/reduced-ladder/results.json`; edit the harness (`scripts/reduced_ladder.py`), not this table.
`--check-doc` checks this file against the registry (CI: `tests/test_reduced_ladder.py`).
Skill: `.cursor/skills/use-reduced-ladder/SKILL.md`.

Each row is one rung: a fixed interface, machine and contract on which a native program and a reference program
are both executed and checked. **Cycles are executed lengths on the sampled inputs, never bounds.** Every executed
program is checked bundle by bundle against the rung's machine widths. A bound is listed only with what it covers
and the solver status that produced it (a bound on the reference's fixed graph is not a bound on the interface).
"(N span)" marks a reference that is a retained slice of a public tape replayed in its original bundles, not
a compacted program: it cannot be compared, so such rows stay NO-NATIVE / NO-REFERENCE whatever the span.
Issue counts are ALU/VALU/LOAD/STORE/FLOW slots issued. Each row was measured at its own revision ("Measured at").

**Verdicts.** A rung is closed only when the compiler matches the reference, so only a bare `MATCH` or
`BEAT by N` (compiler-built native, public or semantic reference, proved timing on both sides) is a pass.
`RESEARCH-SYNTH ...`: the native side is a research synthesizer (`research-synth`: hand-modelled forms and a Python
CP-SAT solve), not the compiler; `HAND-WRITTEN ...`: a hand emitter (`hand-emitter`). Either shows that such a program
exists, not that the compiler emits it.
`CONTROL-ONLY ...`: the reference is a deliberately serial re-implementation (`serial-control`), so the result is
not a native-vs-public measurement. `SLICE-ONLY ...`: the reference is a sampled slice of a public tape, run in the
shortest checked calendar (`public-slice`). Batch slices can report a scoped win when a replayed compiler
calendar is below the fixed public graph's lower bound. `NOT PROVED (...)`: an incomplete solve or missing
solver status leaves the comparison unresolved. `REFUSED`: the native builder refused
the shape. Native kinds: `compiler`, `research-synth`, `hand-emitter`, `none`. Reference kinds: `public-tape` (ops
taken from a public kernel), `public-slice`, `public-motif` (a public mechanism re-emitted at this shape), `semantic-spec`
(reference semantics only), `serial-control`, `none`.
"""


def doc_text(results: dict) -> str:
    revisions = sorted({entry.get("revision", "?") for entry in results["rungs"].values()})
    runnable = [n for n, r in RUNGS.items() if r.run is not None]
    run = [n for n in runnable if n in results["rungs"]]
    external = sum(r.family == "external" for r in RUNGS.values())
    placeholders = len(RUNGS) - len(runnable) - external
    measured = (
        f"**{len(run)} of {len(runnable)} runnable rungs were run for this table; {len(runnable) - len(run)} "
        f"were not run and carry no verdict or number** ({placeholders} further rungs are placeholders; "
        f"{external} external rungs run in their owners' PRs and are listed only under Open deficiencies). "
        + (
            f"Revisions in this table: {', '.join(f'`{r}`' for r in revisions)}."
            if revisions
            else "No rung has been run."
        )
    )
    return (
        DOC_HEAD + f"\n{measured}\n\n## Open deficiencies\n\n"
        "Every LOSE and NO-NATIVE rung is a compiler defect to close (WORKER_RULES, 2026-12-01), most severe "
        "first; hand-written matches stay open until the compiler emits the form at that shape. Rungs not run at "
        "this revision are listed as unknown (a short list is not a clean bill). NO-REFERENCE "
        "rungs are not defects of the compiler and are listed only in the results.\n\n"
        + deficiency_table(results)
        + "\n\n## Results\n\n"
        + markdown_table(results)
        + "\n\n## Rungs\n\n"
        + rung_catalogue()
    ).rstrip() + "\n"


def write_doc(path: Path, results: dict) -> None:
    path.write_text(doc_text(results))


def check_doc(text: str) -> list[str]:
    """Differences between a results doc and the registry: the catalogue section must equal
    rung_catalogue() and the results table must list exactly the registered (non-external) rungs, in order."""
    problems = []
    if "\n## Rungs\n\n" not in text or "\n## Results\n\n" not in text:
        return ["missing '## Results' or '## Rungs' section"]
    catalogue = text.split("\n## Rungs\n\n", 1)[1].rstrip()
    if catalogue != rung_catalogue().rstrip():
        problems.append("the '## Rungs' catalogue differs from rung_catalogue(); regenerate with --write-doc")
    table = text.split("\n## Results\n\n", 1)[1].split("\n## ", 1)[0]
    listed = [line.split("`")[1] for line in table.splitlines() if line.startswith("| `")]
    if listed != table_rungs():
        missing, extra = set(table_rungs()) - set(listed), set(listed) - set(table_rungs())
        problems.append(
            f"results table rungs differ from the registry (missing {sorted(missing)}, "
            f"unregistered {sorted(extra)}, or out of order)"
        )
    return problems


def select(args) -> list[str]:
    if args.rung:
        unknown = [n for n in args.rung if n not in RUNGS]
        if unknown:
            raise SystemExit(f"unknown rung(s): {unknown}; see --list")
        placeholders = [n for n in args.rung if RUNGS[n].run is None]
        if placeholders:
            raise SystemExit(f"placeholder rung(s) have nothing to run: {placeholders}")
        return args.rung
    names = list(RUNGS)
    if args.family:
        names = [n for n in names if RUNGS[n].family in args.family]
    if args.prefix:
        names = [n for n in names if any(n.startswith(p) for p in args.prefix)]
    allowed = {"light", "medium"} | ({"heavy"} if args.include_heavy else set())
    return [n for n in names if RUNGS[n].run is not None and RUNGS[n].cost in allowed]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rung", action="append", help="run this rung (repeatable); default: all runnable")
    parser.add_argument("--prefix", action="append", help="run rungs whose name starts with this (repeatable)")
    parser.add_argument("--family", action="append", help="run rungs of this family (repeatable)")
    parser.add_argument("--include-heavy", action="store_true", help="also run heavy rungs (coordinator OK first)")
    parser.add_argument("--cases", type=int, default=256, help="sampled cases for fragment rungs (default 256)")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help=f"results directory (default {DEFAULT_OUT}; with --native-cpsat {DEFAULT_OUT_CPSAT})",
    )
    parser.add_argument(
        "--native-cpsat",
        type=float,
        metavar="DTIME",
        default=None,
        help="schedule compiler-built natives with CP-SAT (open model) at this deterministic-time "
        "budget instead of the greedy; results go to their own directory",
    )
    parser.add_argument("--native-cpsat-workers", type=int, default=4)
    parser.add_argument("--native-cpsat-symmetry-rows", choices=("checked", "none"), default="checked")
    parser.add_argument(
        "--native-cpsat-disable",
        default=NativeCpsat.disable,
        help="CP-SAT constraint groups to leave out (default: none)",
    )
    parser.add_argument("--list", action="store_true", help="list rungs and exit")
    parser.add_argument("--markdown", action="store_true", help="print the table from saved results; run nothing")
    parser.add_argument("--write-doc", type=Path, help="write the results doc from saved results; run nothing")
    parser.add_argument("--check-doc", type=Path, help="check a results doc against the registry; run nothing")
    parser.add_argument(
        "--gate",
        action="store_true",
        help="exit 1 unless every selected rung (--rung/--prefix/--family) is MATCH or BEAT in "
        "the saved results; with --fresh, run the runnable ones first",
    )
    parser.add_argument("--fresh", action="store_true", help="with --gate: run the selected rungs before gating")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--child-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.cases < 1:
        parser.error("--cases must be positive")
    if args.rung and (args.family or args.prefix):
        parser.error("--rung names rungs exactly; it cannot be combined with --family or --prefix")
    native_cpsat = None
    if args.native_cpsat is not None:
        native_cpsat = NativeCpsat(
            args.native_cpsat, args.native_cpsat_workers, args.native_cpsat_symmetry_rows, args.native_cpsat_disable
        )
    out = (args.out or (DEFAULT_OUT_CPSAT if native_cpsat else DEFAULT_OUT)).resolve()

    if args.child:
        result = run_child(args.child, Context(out=out, cases=args.cases, native_cpsat=native_cpsat))
        args.child_result.write_text(json.dumps(result, indent=2) + "\n")
        return 0
    if args.list:
        for name, rung in RUNGS.items():
            state = "placeholder" if rung.run is None else rung.cost
            print(f"{name:48} {rung.family:16} {state:11} native={rung.native_kind:14} ref={rung.reference_kind}")
        return 0
    if args.check_doc:
        problems = check_doc(args.check_doc.read_text())
        for problem in problems:
            print(f"{args.check_doc}: {problem}")
        return 1 if problems else 0
    results = load_results(out)
    if args.gate:
        if not (args.rung or args.prefix or args.family):
            parser.error("--gate needs the rungs it gates on (--rung, --prefix or --family)")
        gated = gate_select(args)
        if args.fresh:
            runnable = [n for n in gated if RUNGS[n].run is not None]
            run_rungs(runnable, out, args.cases, results, native_cpsat)
        return gate(gated, results)
    if args.markdown or args.write_doc:
        if args.write_doc:
            write_doc(args.write_doc, results)
        else:
            print(markdown_table(results))
        return 0

    names = select(args)
    run_rungs(names, out, args.cases, results, native_cpsat)
    print()
    print(markdown_table(results, names))
    return 0


def gate_select(args) -> list[str]:
    if args.rung:
        unknown = [n for n in args.rung if n not in RUNGS]
        if unknown:
            raise SystemExit(f"unknown rung(s): {unknown}; see --list")
        return list(args.rung)
    names = list(RUNGS)
    if args.family:
        names = [n for n in names if RUNGS[n].family in args.family]
    if args.prefix:
        names = [n for n in names if any(n.startswith(p) for p in args.prefix)]
    if not names:
        raise SystemExit("--gate selected no rung")
    return names


def gate(names: list[str], results: dict, revision: str | None = None) -> int:
    """Exit status 1 unless every named rung has a saved outcome measured at this exact, clean
    revision and its recomputed verdict is a bare MATCH or BEAT."""
    revision = revision or git_revision()
    failed = 0
    for name in names:
        status = rung_status(name, results)
        entry = results["rungs"].get(name)
        if revision.endswith("+dirty"):
            status = f"STALE (uncommitted changes: commit, then --gate --fresh); {status}"
        elif entry is not None and entry.get("revision") != revision:
            status = f"STALE (measured at {entry.get('revision', '?')}, HEAD is {revision}); {status}"
        ok = status.split()[0] in PASSING
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:48} {status}  owner={RUNGS[name].owner}")
    print(f"gate: {len(names) - failed}/{len(names)} rungs MATCH or BEAT at {revision}")
    return 1 if failed else 0


def run_rungs(names: list[str], out: Path, cases: int, results: dict, native_cpsat: NativeCpsat | None = None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ctx = Context(out=out, cases=cases, native_cpsat=native_cpsat)
    revision = git_revision()
    for name in names:
        entry = run_isolated(name, ctx)
        # Each entry carries its own revision, cases and time: results.json is merged per rung,
        # so rows of one table can come from different runs.
        entry.update(
            revision=revision,
            cases=cases,
            timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            native_scheduler=native_cpsat.describe() if native_cpsat else "greedy",
        )
        results["rungs"][name] = entry
        results.pop("meta", None)  # a table-wide revision would mislabel rows from earlier runs
        (out / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
        native, reference = entry["outcome"]["native"], entry["outcome"]["reference"]
        print(
            f"{name:48} {entry['verdict']:14} native={_fmt_cycles(native):>8} "
            f"reference={_fmt_cycles(reference):>10} ({entry.get('seconds', '?')}s)"
            + (f"  {entry['error']}" if entry.get("error") else ""),
            flush=True,
        )


if __name__ == "__main__":
    sys.exit(main())
