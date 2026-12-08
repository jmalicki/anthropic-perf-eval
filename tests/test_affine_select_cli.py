"""The affine-select choice is opt-in and reaches the native scheduler."""

import argparse
import json

from kernel_build_args import add_kernel_build_args, args_to_build_kwargs


def test_affine_select_flag_and_default():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert args_to_build_kwargs(parser.parse_args([]), use_git_sha=False)["cpsat_tuning_json"] is None
    enabled = args_to_build_kwargs(parser.parse_args(["--cpsat-affine-select"]), use_git_sha=False)
    disabled = args_to_build_kwargs(parser.parse_args(["--no-cpsat-affine-select"]), use_git_sha=False)
    assert json.loads(enabled["cpsat_tuning_json"])["affine_select"] is True
    assert json.loads(disabled["cpsat_tuning_json"])["affine_select"] is False
