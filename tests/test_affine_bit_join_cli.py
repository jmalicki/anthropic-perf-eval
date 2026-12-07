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
