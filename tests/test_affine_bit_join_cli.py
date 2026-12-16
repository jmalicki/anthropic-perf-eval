"""The opt-in affine join flag reaches the native scheduler configuration."""

import argparse
import json

import pytest

from kernel_build_args import add_kernel_build_args, args_to_build_kwargs


def test_affine_bit_join_flag_and_default():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    default = args_to_build_kwargs(parser.parse_args([]), use_git_sha=False)
    assert default["cpsat_tuning_json"] is None
    forced = args_to_build_kwargs(parser.parse_args(["--transform", "affine-bit-join"]), use_git_sha=False)
    assert forced["transform"] == ["affine-bit-join"]
    enabled = args_to_build_kwargs(parser.parse_args(["--cpsat-affine-bit-join"]), use_git_sha=False)
    assert json.loads(enabled["cpsat_tuning_json"])["affine_bit_join"] is True
    disabled = args_to_build_kwargs(parser.parse_args(["--no-cpsat-affine-bit-join"]), use_git_sha=False)
    assert json.loads(disabled["cpsat_tuning_json"])["affine_bit_join"] is False


def test_late_first_bias_flag_is_independent():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    enabled = args_to_build_kwargs(parser.parse_args(["--cpsat-packet-full-bias-choices"]), use_git_sha=False)
    assert json.loads(enabled["cpsat_tuning_json"]) == {"packet_full_bias_choices": True}


@pytest.mark.parametrize(
    "argv, overrides",
    [
        ([], {}),
        (["--cpsat-pooled-issue-flow-weight", "3"], {"pooled_issue_flow_weight": 3}),
        (["--cpsat-pooled-issue-window", "8"], {"pooled_issue_window": 8}),
        (
            ["--cpsat-pooled-issue-flow-weight", "3", "--cpsat-pooled-issue-window", "8"],
            {"pooled_issue_flow_weight": 3, "pooled_issue_window": 8},
        ),
    ],
)
def test_pooled_issue_defaults_and_overrides(argv, overrides):
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    config = args_to_build_kwargs(parser.parse_args(argv), use_git_sha=False)
    assert json.loads(config["cpsat_tuning_json"] or "{}") == overrides
    effective = json.loads(config["run_options_json"])["cpsat_tuning"]
    assert effective["pooled_issue_window"] == overrides.get("pooled_issue_window", 1)
    assert effective["pooled_issue_flow_weight"] == overrides.get("pooled_issue_flow_weight", 4)


@pytest.mark.parametrize("key", ["pooled_issue_flow_weight", "pooled_issue_window"])
def test_pooled_issue_tuning_requires_positive_values(key):
    import scheduler_rs

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    for value in ("0", "-1", "none", "off"):
        with pytest.raises(SystemExit):
            parser.parse_args(["--cpsat-" + key.replace("_", "-"), value])
    for value in (0, -1, None):
        with pytest.raises(ValueError):
            scheduler_rs.resolve_cpsat_tuning(json.dumps({key: value}))
