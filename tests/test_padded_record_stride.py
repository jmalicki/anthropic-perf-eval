"""Stage 1 of the chained deep layout (docs/research/chain-layout-plan.md): a packet
record table padded to a 4-word stride, the D3 table of the 864 layout
[c_r, c_l, self, pad]. Placement only, so no new proof: the readers index records by
`stride()`, and the R4/R15 strided selects read each lane's own vload."""

import pytest

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import build_tick_tock_kernel_ssa
from tests.test_packet_records import _options, _replay

DEPTH, BATCH = 3, 136


def _records(stride=4, **d3):
    shallow = {"depth": 3, "offset": 0, "fields": [2, 0, 1]} | d3
    if stride is not None:
        shallow["stride"] = stride
    deep = {"depth": 5, "offset": 8 * (stride or 3), "fields": [2, 0, 1], "lookup": "mirrored"}
    return [shallow, deep]


@pytest.mark.parametrize("strided", [False, True])
def test_padded_shallow_records_replay(strided):
    groups = BATCH // 8
    options = _options(DEPTH, BATCH) | {"packet_records": _records()}
    if strided:
        options |= {
            "greedy_barriers": "none",
            "greedy_stagger_cycles": 9,
            "greedy_groups_in_flight": 8,
            "pressure_inflation_threshold": 0.95,
        }
        options["packet_strided_selects"] = [[4, g, 2] for g in range(groups)]
    instructions, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**options) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay(instructions, options)


def test_padding_matches_natural_width_program():
    """A stride equal to the natural width emits the same program as no stride."""
    natural = _options(DEPTH, BATCH) | {"packet_records": _records(stride=None)}
    explicit = _options(DEPTH, BATCH) | {"packet_records": _records(stride=3)}
    a, _ = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**natural) | {"verbose": False}))
    b, _ = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**explicit) | {"verbose": False}))
    assert a == b


@pytest.mark.parametrize("stride", [2, 9])
def test_rejects_stride_outside_record_and_vector(stride):
    options = _options(DEPTH, BATCH) | {"packet_records": _records(stride=stride)}
    with pytest.raises(ValueError, match="stride must be between"):
        build_tick_tock_kernel_ssa(**args_to_build_kwargs(**options))
