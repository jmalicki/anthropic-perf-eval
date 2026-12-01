"""Round zero can consume raw values; later root visits use the deferred form."""

import argparse
import json

import pytest

from generate_ssa_kernel import validate_kernel
from kernel_build_args import add_emission_args, args_to_build_kwargs, build_kernel_with_args


@pytest.mark.parametrize("values_only", [False, True])
@pytest.mark.parametrize("mode", ["standard", "bits", "bits-flow", "mobius"])
@pytest.mark.parametrize("prefix", [0, 1, 2])
def test_raw_root_prefix_with_later_root_visit(tmp_path, mode, prefix, values_only):
    # At height three the fifth round revisits the root.
    path = tmp_path / "sched.json"
    program, _ = build_kernel_with_args(
        forest_height=3,
        batch_size=16,
        rounds=5,
        raw_root_groups=prefix,
        values_only=values_only,
        cached_select=mode,
        use_greedy=True,
        output_json=str(path),
        verbose=False,
    )
    assert validate_kernel(program, 3, 16, 5, 810, values_only=values_only)
    ops = json.loads(path.read_text())["ssa_ops"]
    entry_xors = [
        op
        for op in ops
        if (op.get("source_info") or {}).get("phase") == "load_data" and op["engine"] == "valu" and op["opcode"] == "^"
    ]
    assert len(entry_xors) == 2 - prefix


def test_plan_raw_root_groups_and_explicit_zero(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"access": ["bits"], "raw_root_groups": 1}))
    parser = argparse.ArgumentParser()
    add_emission_args(parser)
    for override, expected in [([], 1), (["--raw-root-groups", "0"], 0)]:
        args = parser.parse_args(["--emission-plan", str(plan), *override])
        kwargs = args_to_build_kwargs(args, batch_size=16, rounds=1)
        assert kwargs["raw_root_groups"] == expected
    with pytest.raises(ValueError, match="raw_root_groups"):
        args_to_build_kwargs(emission_plan=str(plan), batch_size=16, rounds=1, raw_root_groups=3)
