"""The opt-in affine join flag reaches the native scheduler configuration."""

import argparse
import json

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


def test_pooled_issue_flow_weight_is_optional_and_nonnegative():
    import pytest
    import scheduler_rs

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert json.loads(scheduler_rs.resolve_cpsat_tuning(None))["pooled_issue_flow_weight"] is None
    assert args_to_build_kwargs(parser.parse_args([]), use_git_sha=False)["cpsat_tuning_json"] is None
    for weight in [0, 3]:
        args = parser.parse_args(["--cpsat-makespan-rows", "floor", "--cpsat-pooled-issue-flow-weight", str(weight)])
        config = args_to_build_kwargs(args, use_git_sha=False)
        assert json.loads(config["cpsat_tuning_json"]) == {"makespan_rows": "floor", "pooled_issue_flow_weight": weight}
    with pytest.raises(SystemExit):
        parser.parse_args(["--cpsat-pooled-issue-flow-weight", "-1"])
    with pytest.raises(ValueError, match="pooled_issue_flow_weight must be nonnegative"):
        scheduler_rs.resolve_cpsat_tuning('{"pooled_issue_flow_weight":-1}')


def test_pooled_issue_window_uses_the_configured_flow_weight():
    import scheduler_rs

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert json.loads(scheduler_rs.resolve_cpsat_tuning(None))["pooled_issue_window"] is None
    for weight in (0, 3):
        args = parser.parse_args(["--cpsat-pooled-issue-flow-weight", str(weight), "--cpsat-pooled-issue-window", "8"])
        config = args_to_build_kwargs(args, use_git_sha=False)
        assert json.loads(config["cpsat_tuning_json"]) == {"pooled_issue_flow_weight": weight, "pooled_issue_window": 8}
        effective = json.loads(config["run_options_json"])["cpsat_tuning"]
        assert effective["pooled_issue_window"] == 8
        assert effective["pooled_issue_flow_weight"] == weight


def test_pooled_issue_window_requires_positive_width_and_explicit_weight():
    import pytest
    import scheduler_rs

    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    for width in (0, -1):
        with pytest.raises(SystemExit):
            parser.parse_args(["--cpsat-pooled-issue-window", str(width)])
        with pytest.raises(ValueError, match="pooled_issue_window must be positive"):
            scheduler_rs.resolve_cpsat_tuning(json.dumps({"pooled_issue_window": width, "pooled_issue_flow_weight": 0}))
    for weight in ([], ["--cpsat-pooled-issue-flow-weight", "off"]):
        args = parser.parse_args(["--cpsat-pooled-issue-window", "1", *weight])
        with pytest.raises(ValueError, match="pooled_issue_window requires pooled_issue_flow_weight"):
            args_to_build_kwargs(args, use_git_sha=False)
