"""The forced and open affine displacement controls reach the native builder."""

import argparse
import json

from kernel_build_args import add_kernel_build_args, args_to_build_kwargs


def test_affine_displacement_flags():
    parser = argparse.ArgumentParser()
    add_kernel_build_args(parser)

    def options(*flags):
        return args_to_build_kwargs(parser.parse_args(flags), use_git_sha=False)

    assert options()["cpsat_tuning_json"] is None
    assert options("--transform", "affine-displacement")["transform"] == ["affine-displacement"]
    enabled = options("--cpsat-affine-displacement-choice", "--no-valu-shift")
    assert json.loads(enabled["cpsat_tuning_json"])["affine_displacement_choice"] is True
    assert enabled["enable_valu_shift"] is False
    disabled = options("--no-cpsat-affine-displacement-choice")
    assert json.loads(disabled["cpsat_tuning_json"])["affine_displacement_choice"] is False
