"""Greedy-only resolution of alternative groups (`--greedy-alt-policy`,
scheduler_rs/src/kernel_builder/pipeline/passes/resolve_alt_groups.rs).

The stage-1 883 plan is a greedy build (about 7 s per arm), so these pins run in the shallow tier:

- `first` offers the groups and keeps implementation 0: the kernel must be the recorded native
  883 byte for byte (the offer/resolve round trip changes nothing).
- `floor` offers 124 Boolean-select FMA groups and takes none (each FMA adds vector lanes, and
  arithmetic lanes bind this emission's capacity floor): the same 883 kernel.
- `last` (ablation) takes all 124: the build is PROVED (kernel_dataflow, machine code equals the
  resolved SSA program) and PASSED (validation) at 900 cycles. It is the end-to-end check of the
  resolution path, which `first` and this `floor` never take.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import scheduler_rs
from kernel_build_args import check_encoding_option_combinations

ROOT = Path(__file__).resolve().parents[1]
PLAN_883 = ROOT / "docs/studies/stage1-graded-883-plan.json"
KERNEL_883 = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"


def digest(path):
    instrs = json.loads(path.read_text())["instrs"]
    return hashlib.sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def test_policy_needs_the_greedy():
    options = {"greedy_alt_policy": "first"}
    with pytest.raises(ValueError, match="greedy-only"):
        check_encoding_option_combinations(lambda key, default=None: options.get(key, default))
    options["use_greedy"] = True
    check_encoding_option_combinations(lambda key, default=None: options.get(key, default))


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"greedy_alt_policy": "priced"}, "must be 'off', 'first', 'floor' or 'last'"),
        ({"greedy_alt_policy": "first", "use_cpsat": True}, "greedy-only"),
    ],
)
def test_binding_rejects_unknown_policies_and_cpsat(kwargs, message):
    with pytest.raises(ValueError, match=message):
        scheduler_rs.build_tick_tock_kernel_ssa(3, 15, 16, 1, verbose=False, **kwargs)


@pytest.fixture(scope="module")
def plan_builds(tmp_path_factory):
    """The 883 plan's control arm and one variant arm per policy (scripts/research/greedy_neighbourhood)."""
    out = tmp_path_factory.mktemp("greedy-alt")
    rows = {}
    for policy in ("first", "floor", "last"):
        report = out / f"{policy}.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "scripts.research.greedy_neighbourhood",
                "--plan",
                str(PLAN_883),
                "--only",
                "plan/justify10",
                "--variant-set",
                f'greedy_alt_policy="{policy}"',
                "--out",
                str(out / policy),
                "--json",
                str(report),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=1200,
        )
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
        arms = json.loads(report.read_text())["arms"]
        rows[policy] = {
            arm: arms[arm]["plan/justify10"] | {"digest": digest(out / policy / f"{arm}.plan.justify10.kernel.json")}
            for arm in ("control", "variant")
        }
    return rows


def sites(row):
    return {key: value for key, value in row["transform_sites"].items() if key.startswith("greedy-alt")}


def test_first_reproduces_the_native_883(plan_builds):
    control, variant = plan_builds["first"]["control"], plan_builds["first"]["variant"]
    assert control["digest"] == KERNEL_883
    assert variant["digest"] == KERNEL_883
    assert sites(variant) == {"greedy-alt-offers": 124, "greedy-alt-taken": 0}
    assert sites(control) == {}


def test_floor_takes_no_group_on_the_883_plan(plan_builds):
    variant = plan_builds["floor"]["variant"]
    assert sites(variant) == {"greedy-alt-offers": 124, "greedy-alt-taken": 0}
    assert variant["digest"] == KERNEL_883


def test_last_resolves_every_group_and_still_proves(plan_builds):
    variant = plan_builds["last"]["variant"]
    assert sites(variant) == {"greedy-alt-offers": 124, "greedy-alt-taken": 124}
    assert variant["proved"] and variant["passed"]
    assert variant["cycles"] == 900
