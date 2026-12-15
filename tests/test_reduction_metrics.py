"""Declared decision domains of scheduler exports, measured without a solve."""

import json
import math

import pytest
from ortools.sat import cp_model_pb2

from scripts.research.reduction_metrics import measure


def test_choice_families_exclude_derived_clocks_and_presence():
    proto = cp_model_pb2.CpModelProto()
    for name in (
        "shift_31",
        "select_choice_42",
        "const_choice_19",
        "const_choice_enc_7_0",
        "const_choice_enc_7_1",
        "eliminate_vb_2",
        "alt_0_3",
        "vc_alt_4",
        "vc_read_5_1_2",
        "vc_splat_5",
        "vc_splat_load_5_0",
        "vc_splat_flow_5_0",
        "cse_sub_active_0",
        "alt_present_92",
        "shift_chosen_cycle_31",
        "fma_cycle_42",
        "select_fma_extra_42_73",
    ):
        proto.variables.add(name=name, domain=[0, 1])
    proto.variables.add(name="const_choice_enc_7_2", domain=[0, 0])
    proto.variables.add(name="select_choice_56", domain=[1, 1])
    result = measure(proto)
    assert result["free_by_family"] == {
        "shift": 1,
        "select": 1,
        "const": 3,
        "eliminate_vb": 1,
        "alt": 1,
        "vector_const": 1,
        "vector_operand": 1,
        "splat": 1,
        "splat_lane": 2,
    }
    assert result["free_choices"] == result["choice_bits"] == 12
    assert result["free_booleans"] == 17
    assert result == json.loads(json.dumps(result))


def test_clock_cardinalities_include_holes_and_fixed_domains():
    proto = cp_model_pb2.CpModelProto()
    proto.variables.add(name="c1", domain=[1, 2, 10, 12])
    proto.variables.add(name="c2", domain=[7, 7])
    proto.variables.add(name="alu_c1_0", domain=[1, 4])
    proto.variables.add(name="alu_c2_0", domain=[0, 1])
    proto.variables.add(name="shift_1", domain=[0, 1])
    proto.variables.add(name="shift_2", domain=[0, 0])
    proto.variables.add(name="cse_sub_cycle_3", domain=[3, 4])
    proto.variables.add(name="vc_splat_cycle_5_2", domain=[5, 12])
    proto.variables.add(name="completion_c1", domain=[0, 500])
    before = proto.SerializeToString()
    result = measure(proto)
    assert proto.SerializeToString() == before
    assert result["issue"] == {"count": 2, "free": 1, "values": 6, "max_width": 5, "bits": math.log2(5)}
    assert result["lane"]["bits"] == 3
    assert result["lane_by_shift"]["optional"]["values"] == 4
    assert result["lane_by_shift"]["inactive"]["values"] == 2
    assert result["choice_bits"] == pytest.approx(1 + math.log2(5) + 3 + 1 + 3)


def test_interval_activity_respects_signed_literals_and_fixed_guards():
    proto = cp_model_pb2.CpModelProto()
    for domain in ([0, 0], [1, 1], [0, 1]):
        proto.variables.add(domain=domain)
    for guards in ([], [0], [~0], [1], [~1], [2], [~2]):
        interval = proto.constraints.add(enforcement_literal=guards).interval
        interval.start.offset = 0
        interval.size.offset = interval.end.offset = 1
    proto.constraints.add().bool_or.literals.append(2)
    result = measure(proto)
    assert result["intervals"] == {"active": 3, "optional": 2, "inactive": 2}
    assert result["constraints"] == 8
    assert result["issue"]["max_width"] == result["choice_bits"] == 0
