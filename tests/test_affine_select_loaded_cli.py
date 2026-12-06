"""The loaded-field affine choice is separately opt-in."""

import argparse
import json

from kernel_build_args import add_kernel_build_args, args_to_build_kwargs


def test_affine_select_loaded_flag_and_default():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)
    assert args_to_build_kwargs(parser.parse_args([]), use_git_sha=False)["cpsat_tuning_json"] is None
    yes = args_to_build_kwargs(parser.parse_args(["--cpsat-affine-select-loaded"]), use_git_sha=False)
    no = args_to_build_kwargs(parser.parse_args(["--no-cpsat-affine-select-loaded"]), use_git_sha=False)
    assert json.loads(yes["cpsat_tuning_json"])["affine_select_loaded"] is True
    assert json.loads(no["cpsat_tuning_json"])["affine_select_loaded"] is False
