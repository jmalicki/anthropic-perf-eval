"""Repeatable suites of paired CP-SAT feasibility probes."""

from __future__ import annotations

import gzip
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import snapshot
from .profile import compare_models

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    ModelSource = str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto


@dataclass(frozen=True)
class Probe:
    """A named projection, shared conditions, and stopping stage for both arms."""

    name: str
    project: str | Sequence[str]
    fix: Mapping[str, int] | None = None
    upper: Mapping[str, int] | None = None
    stage: str = "presolve"
    deterministic_budget: float | None = None


@dataclass
class SuiteResult:
    """JSON-compatible suite report and optional complete domains by probe name."""

    report: dict
    domains: dict | None = None

    def write_details(self, path: str | Path) -> None:
        """Write the report and full domains to a fresh JSON or .json.gz file."""
        if self.domains is None:
            raise ValueError("request retain_domains=True to write full details")
        path = Path(path)
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "xt", encoding="utf-8") as stream:
            json.dump({"report": self.report, "domains": self.domains}, stream, separators=(",", ":"))


def _probe_outcome(report: dict) -> tuple[str, str | None]:
    baseline, candidate = report["baseline"], report["candidate"]
    statuses = {baseline["status"], candidate["status"]}
    if statuses == {"INFEASIBLE"}:
        return "both_infeasible", None
    if "INFEASIBLE" in statuses:
        if statuses & {"FEASIBLE", "OPTIMAL"}:
            return "feasibility_disagreement", None
        return "inconclusive", "one_arm_proved_infeasible"
    if baseline["budget_reached"] or candidate["budget_reached"]:
        return "inconclusive", "deterministic_budget_reached"
    if "between_arms" not in report:
        return "inconclusive", "missing_paired_domains"
    return "comparable", None


def _domain_relation(removed: int, added: int) -> str:
    if removed and added:
        return "mixed"
    if removed:
        return "candidate_tighter"
    if added:
        return "candidate_wider"
    return "equal"


def _suite_summary(probes: list[dict]) -> dict:
    outcomes = Counter(probe["outcome"] for probe in probes)
    relations = Counter()
    projections = {}
    for probe in probes:
        if probe["outcome"] != "comparable":
            continue
        report = probe["report"]
        by_pattern = projections.setdefault(report["stage"], {})
        for pattern, comparison in report["between_arms"].items():
            totals = by_pattern.setdefault(
                pattern, {"comparable_probes": 0, "relations": Counter(), "removed_values": 0, "added_values": 0}
            )
            totals["comparable_probes"] += 1
            totals["relations"].update(comparison["relations"])
            totals["removed_values"] += comparison["removed_values"]
            totals["added_values"] += comparison["added_values"]
        relations[probe["domain_relation"]] += 1

    conclusion = "inconclusive"
    if outcomes["comparable"] == len(probes):
        conclusion = _domain_relation(
            relations["candidate_tighter"] + relations["mixed"],
            relations["candidate_wider"] + relations["mixed"],
        )
    return {
        "total_probes": len(probes),
        "probe_outcomes": dict(outcomes),
        "domain_relations": dict(relations),
        "domain_conclusion": conclusion,
        "projections_by_stage": projections,
    }


def _validate_budget(budget: float) -> None:
    if type(budget) in (int, float) and 0 < budget <= sys.float_info.max:
        return
    raise ValueError("deterministic_budget must be finite and positive")


def run_suite(
    baseline: ModelSource,
    candidate: ModelSource,
    *,
    name: str,
    probes: Sequence[Probe],
    deterministic_budget: float = 8,
    retain_domains: bool = False,
) -> SuiteResult:
    """Run an ordered suite against the same snapshots of both input models."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("provide a nonempty suite name")
    _validate_budget(deterministic_budget)
    probes = tuple(probes)
    if not probes or any(not isinstance(probe, Probe) for probe in probes):
        raise ValueError("provide one or more Probe instances")
    names = [probe.name for probe in probes]
    if any(not isinstance(name, str) or not name.strip() for name in names) or len(names) != len(set(names)):
        raise ValueError("provide a distinct nonempty name for every probe")
    for probe in probes:
        if probe.deterministic_budget is not None:
            _validate_budget(probe.deterministic_budget)

    baseline_data, candidate_data = snapshot(baseline), snapshot(candidate)
    measurements = []
    domains = {} if retain_domains else None
    for probe in probes:
        budget = deterministic_budget if probe.deterministic_budget is None else probe.deterministic_budget
        result = compare_models(
            baseline_data,
            candidate_data,
            project=probe.project,
            fix=probe.fix,
            upper=probe.upper,
            stage=probe.stage,
            deterministic_budget=budget,
            retain_domains=retain_domains,
        )
        outcome, reason = _probe_outcome(result.report)
        measurement = {"name": probe.name, "outcome": outcome, "report": result.report}
        if reason is not None:
            measurement["reason"] = reason
        if outcome == "comparable":
            comparisons = result.report["between_arms"].values()
            measurement["domain_relation"] = _domain_relation(
                sum(c["removed_values"] for c in comparisons),
                sum(c["added_values"] for c in comparisons),
            )
        measurements.append(measurement)
        if domains is not None:
            domains[probe.name] = result.domains

    report = {
        "schema_version": 1,
        "name": name,
        "default_deterministic_budget_per_arm": deterministic_budget,
        "probes": measurements,
        "summary": _suite_summary(measurements),
    }
    return SuiteResult(report, domains)
