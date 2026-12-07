"""Exercise fork/join lags on models emitted through the normal compiler path."""

from collections import defaultdict
import os
from pathlib import Path
import subprocess
import sys

import pytest
from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]


def export(tmp_path, full, enabled):
    path = tmp_path / f"model-{full}-{enabled}.pb"
    code = r"""
import json, sys
from pathlib import Path
from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan
full, enabled = (arg == "1" for arg in sys.argv[1:])
if full:
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    forms = {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])}
    forms["r3.g0"] = "b"
    options = plan["build_options"] | dict(rounds=16, batch_size=256, forest_height=10,
        use_greedy=False, enable_eliminate_vbroadcast=False, cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only", cpsat_greedy_alap_slack="none", cpsat_symmetry_rows="none",
        cpsat_makespan_rows="none", cpsat_objective="makespan", address_forms=forms,
        emission_plan=expand_plan(plan, 16, 32, 10))
else:
    options = dict(rounds=3, batch_size=16, use_greedy=False)
options.update(cpsat_fork_join_lags=enabled, cpsat_compact_precedence=False, cpsat_workers=1)
try:
    build_kernel_with_args(verbose=False, **options)
except Exception as exc:
    if "CP-SAT export-only: model written without solving" not in str(exc):
        raise
else:
    raise RuntimeError("export-only did not stop before solving")
"""
    env = dict(os.environ, CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(path))
    env.pop("CPSAT_EXPORT_MODEL_DIR", None)
    result = subprocess.run(
        [sys.executable, "-c", code, str(int(full)), str(int(enabled))],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    return cp_model_pb2.CpModelProto.FromString(path.read_bytes())


def verify_rows(original, candidate, expect_rows):
    before, after = cp_model_pb2.CpModelProto(), cp_model_pb2.CpModelProto()
    before.CopyFrom(original)
    after.CopyFrom(candidate)
    before.ClearField("constraints")
    after.ClearField("constraints")
    assert before == after
    assert list(candidate.constraints[: len(original.constraints)]) == list(original.constraints)
    extra = candidate.constraints[len(original.constraints) :]
    assert bool(extra) == expect_rows
    edges = defaultdict(set)
    for row in original.constraints:
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        linear = row.linear
        if len(linear.vars) != 2 or len(linear.domain) != 2:
            continue
        if list(linear.coeffs) == [1, -1]:
            plus, minus = linear.vars
        elif list(linear.coeffs) == [-1, 1]:
            minus, plus = linear.vars
        else:
            continue
        if min(plus, minus) < 0 or plus == minus:
            continue
        if linear.domain[0] >= 1:
            edges[minus].add(plus)
        if linear.domain[1] <= -1:
            edges[plus].add(minus)
    resources = []
    for row in original.constraints:
        if row.enforcement_literal or not row.HasField("cumulative"):
            continue
        c = row.cumulative
        if c.capacity.vars or c.capacity.coeffs or c.capacity.offset <= 0:
            continue
        if len(c.intervals) != len(c.demands) or any(d.vars or d.coeffs or d.offset < 0 for d in c.demands):
            continue
        jobs = set()
        for idx, demand in zip(c.intervals, c.demands, strict=True):
            interval = original.constraints[idx]
            if interval.enforcement_literal or not interval.HasField("interval") or demand.vars or demand.offset != 1:
                continue
            iv = interval.interval
            if iv.size.vars or iv.size.offset != 1 or len(iv.start.vars) != 1:
                continue
            if list(iv.start.coeffs) != [1] or iv.start.offset != 0:
                continue
            if list(iv.end.vars) != list(iv.start.vars) or list(iv.end.coeffs) != [1] or iv.end.offset != 1:
                continue
            jobs.add(iv.start.vars[0])
        resources.append((c.capacity.offset, jobs))
    for row in extra:
        assert row.name.startswith("mandatory_fork_join_") and not row.enforcement_literal
        assert row.HasField("linear") and list(row.linear.coeffs) == [1, -1]
        join, producer = row.linear.vars
        lag, upper = row.linear.domain
        assert upper == 2**63 - 1
        assert any(
            2
            + (
                len({job for job in jobs if job in edges[producer] and any(join in edges[x] for x in edges[job])})
                + cap
                - 1
            )
            // cap
            >= lag
            for cap, jobs in resources
        ), row.name


def test_absent_motif_export(tmp_path):
    verify_rows(export(tmp_path, False, False), export(tmp_path, False, True), False)


@pytest.mark.deep
def test_full_native_motif_export(tmp_path):
    verify_rows(export(tmp_path, True, False), export(tmp_path, True, True), True)
