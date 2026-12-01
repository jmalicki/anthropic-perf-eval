"""Exercise physical word versions without a third-party tape."""

import pytest

from scripts.research.public_reference_reducer import (
    DonorTrace,
    Observation,
    Selection,
    reduce_trace,
    replay,
)


def extract(code, start, end, *observations, preserve_stores=()):
    trace = DonorTrace([3, 5], code, start, end)
    trace.run()
    return reduce_trace(trace, Selection(0, (0, 1), start, end, observations,
                                        preserve_stores=preserve_stores))


def origins(dag):
    return {(o["origin"]["pc"], o["origin"]["engine"], o["origin"]["slot"]): o["id"]
            for o in dag["ops"]}


def test_load_sees_prebundle_memory_and_exports_the_new_owner():
    code = [
        {"load": [["const", 1, 0], ["const", 2, 17]]},
        {"store": [["store", 1, 2]], "load": [["const", 2, 29]]},
        {"load": [["load", 3, 1]], "store": [["store", 1, 2]]},
        {"alu": [["+", 4, 3, 3], ["+", 5, 3, 3]]},
    ]
    case, outputs = extract(code, 1, 3, Observation("mixed", "scratch", 4, 1),
                            Observation("next-owner", "store", 2, 0))
    assert outputs == {"mixed": [34], "next-owner": [29]}
    dag = case["dag"]
    site = origins(dag)
    assert (3, "alu", 1) not in site
    old_writer, reader, overwrite = (site[1, "store", 0], site[2, "load", 0], site[2, "store", 0])
    assert {"from": old_writer, "to": reader, "kind": "RAW",
            "latency": 1, "space": "memory", "address": 0} in dag["edges"]
    assert {"from": reader, "to": overwrite, "kind": "WAR",
            "latency": 0, "space": "memory", "address": 0} in dag["issue_constraints"]
    assert {word["address"]: word["writer"]["pc"] for word in dag["boundary"]["live_in"]} == {1: 0, 2: 0}
    assert all(edge["from"] != overwrite or edge["to"] != reader for edge in dag["edges"])

    for word in dag["boundary"]["live_in"]:
        if word["address"] == 1:
            word["value"] = 1
    with pytest.raises(ValueError, match="Memory footprint guard failed"):
        replay(case)


def test_control_uses_old_predicate_and_guards_taken_path():
    code = [
        {"load": [["const", 1, 1]]},
        {"load": [["const", 1, 0]], "flow": [["cond_jump", 1, 4]]},
        {"flow": [["jump", 4]]},
        {"flow": [["halt"]]},
        {"flow": [["add_imm", 2, 1, 12]]},
    ]
    case, outputs = extract(code, 1, 4, Observation("out", "scratch", 2, 1))
    assert outputs == {"out": [12]}
    assert [step["pc"] for step in case["kernel"]["schedule"]] == [1, 4]
    dag = case["dag"]
    site = origins(dag)
    assert {"from": site[1, "flow", 0], "to": site[4, "flow", 0],
            "kind": "control", "latency": 1} in dag["edges"]
    dag["boundary"]["live_in"][0]["value"] = 0
    with pytest.raises(ValueError, match="Control guard failed"):
        replay(case)


def test_explicit_frame_keeps_shadowed_store_and_same_bundle_write_order():
    code = [
        {"load": [["const", 1, 10], ["const", 2, 20]]},
        {"store": [["store", 0, 1], ["store", 0, 2]]},
    ]
    case, outputs = extract(code, 1, 1, Observation("memory", "memory", 0, 1),
                            preserve_stores=((1, 0),))
    assert outputs == {"memory": [20], "store-frame": [20]}
    dag = case["dag"]
    site = origins(dag)
    assert dag["issue_constraints"] == [
        {"from": site[1, "store", 0], "to": site[1, "store", 1], "kind": "WAW", "latency": 0,
         "space": "memory", "address": 0, "ordered_if_coissued": True}
    ]
    assert dag["boundary"]["live_out"][0]["words"][0]["writer"]["slot"] == 1
