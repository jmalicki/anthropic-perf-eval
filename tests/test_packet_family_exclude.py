"""`packet_family_exclude`: any set of groups can leave the packet family (deep/shallow tables,
third level, address-reuse and deep-pointer carries), not only a suffix by count. This is the
per-group form a Stage 1 literal needs (W5, docs/research/record-anchor-trials.md)."""

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kernel_build_args import build_kernel_with_args, emission_options  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAN = os.path.join(ROOT, "docs/studies/stage1-graded-address-895-plan.json")


def test_validates_the_group_list():
    get = lambda opts: lambda k, d=None: opts.get(k, d)
    assert emission_options(get({"packet_family_exclude": [3, 1]}))["packet_family_exclude"] == [1, 3]
    for bad in ([32], [-1], [1, 1], "0"):
        with pytest.raises(ValueError, match="packet_family_exclude"):
            emission_options(get({"packet_family_exclude": bad}))


@pytest.mark.ci_only  # a 16-round build of the 895 plan
def test_excluded_groups_lose_only_their_own_family_sites():
    plan = json.load(open(PLAN))
    opts = dict(plan["build_options"])
    opts.pop("address_forms", None)
    from solver.emission_plan import expand_plan

    rows = expand_plan(plan, 16, 32, 10)
    users = [0, 1, 2, 3]
    with tempfile.TemporaryDirectory() as tmp:
        _, base = build_kernel_with_args(
            output_json=os.path.join(tmp, "a.json"),
            emission_plan=rows,
            forest_height=10,
            batch_size=256,
            verbose=False,
            **opts,
        )
        _, ex = build_kernel_with_args(
            output_json=os.path.join(tmp, "b.json"),
            emission_plan=rows,
            forest_height=10,
            batch_size=256,
            verbose=False,
            **dict(opts, packet_family_exclude=users),
        )
    b, e = dict(base["transform_sites"]), dict(ex["transform_sites"])
    # The four excluded groups have no family packet sites; the other 28 keep theirs.
    assert e["affine-packet-address"] == b["affine-packet-address"] - 4
    assert e["packet-grandchild-bank"] == b["packet-grandchild-bank"] - 4


def test_rejects_scratch_groups_outside_the_family():
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa
    from tests.test_packet_records import _options

    options = _options(3, 136) | {"shallow_packet_groups": [8], "packet_family_exclude": [1]}
    # Research-only binding parameter (no CLI option).
    kwargs = args_to_build_kwargs(**options) | {"_shallow_scratch_groups": [1]}
    with pytest.raises(ValueError, match="packet_family_exclude"):
        build_tick_tock_kernel_ssa(**kwargs)
