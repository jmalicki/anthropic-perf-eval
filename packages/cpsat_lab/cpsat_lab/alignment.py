"""Align exported variable names using a caller-supplied semantic correspondence."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from ._model import snapshot
from .profile import Comparison, compare_models

if TYPE_CHECKING:
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model


def _align(data: bytes, names: Mapping[str, str], patterns: Sequence[re.Pattern[str]], arm: str) -> bytes:
    from ortools.sat import cp_model_pb2

    exported_to_semantic = {exported: semantic for semantic, exported in names.items()}
    if len(exported_to_semantic) != len(names):
        raise ValueError(f"{arm} name map must select each export name at most once")

    proto = cp_model_pb2.CpModelProto.FromString(data)
    seen = set()
    for variable in proto.variables:
        exported = variable.name
        if exported in exported_to_semantic:
            if exported in seen:
                raise ValueError(f"{arm} export name is ambiguous: {exported!r}")
            seen.add(exported)
            variable.name = exported_to_semantic[exported]
        elif exported in names:
            raise ValueError(f"{arm} semantic name collides with an unmapped variable: {exported!r}")
        elif any(pattern.fullmatch(exported) for pattern in patterns):
            raise ValueError(f"{arm} projection selects an unmapped variable: {exported!r}")

    if missing := exported_to_semantic.keys() - seen:
        raise ValueError(f"{arm} export names are missing: {sorted(missing)!r}")
    return proto.SerializeToString(deterministic=True)


def compare_aligned_models(
    baseline: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    candidate: str | Path | bytes | cp_model.CpModel | cp_model_pb2.CpModelProto,
    *,
    baseline_names: Mapping[str, str],
    candidate_names: Mapping[str, str],
    project: str | Sequence[str],
    fix: Mapping[str, int] | None = None,
    upper: Mapping[str, int] | None = None,
    stage: str = "presolve",
    deterministic_budget: float = 8,
    retain_domains: bool = False,
) -> Comparison:
    """Compare models whose corresponding decisions have different exported names.

    Each name map pairs a semantic name with an exact variable name in its arm.
    The maps must declare the same nonempty set of semantic names. Projection
    patterns and probe conditions use semantic names. The caller establishes
    that paired variables encode the same decision and use the same value scale.
    """
    if not isinstance(baseline_names, Mapping) or not isinstance(candidate_names, Mapping):
        raise TypeError("name maps must be mappings from semantic to export names")
    baseline_names, candidate_names = dict(baseline_names), dict(candidate_names)
    if not baseline_names or baseline_names.keys() != candidate_names.keys():
        raise ValueError("both maps must declare the same nonempty set of semantic names")
    for names in (baseline_names, candidate_names):
        for semantic, exported in names.items():
            if not isinstance(semantic, str) or not semantic or not isinstance(exported, str) or not exported:
                raise ValueError("semantic and export names must be nonempty strings")
    for conditions in (fix or {}, upper or {}):
        for name in conditions:
            if name not in baseline_names:
                raise ValueError(f"probe variable has no semantic mapping: {name!r}")

    patterns = [project] if isinstance(project, str) else list(project)
    compiled = [re.compile(pattern) for pattern in patterns]
    baseline_data, candidate_data = snapshot(baseline), snapshot(candidate)
    result = compare_models(
        _align(baseline_data, baseline_names, compiled, "baseline"),
        _align(candidate_data, candidate_names, compiled, "candidate"),
        project=patterns,
        fix=fix,
        upper=upper,
        stage=stage,
        deterministic_budget=deterministic_budget,
        retain_domains=retain_domains,
    )
    result.report["alignment"] = {
        "baseline": {"source_sha256": hashlib.sha256(baseline_data).hexdigest(), "names": baseline_names},
        "candidate": {"source_sha256": hashlib.sha256(candidate_data).hexdigest(), "names": candidate_names},
    }
    return result
