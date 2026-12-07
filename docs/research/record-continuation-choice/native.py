"""Exercise four-field and one-base continuations through the normal compiler."""

import argparse
from collections import Counter
import json
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
import scheduler_rs
from tests.test_packet_records import _options, _replay
from verification.kernel_dataflow import check


def build(options, records, graph, path_depth):
    kwargs = args_to_build_kwargs(**options, packet_records=records, output_json=str(graph))
    tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    assert not stats["budget_exceeded"]
    _replay(tape, options, path_depth=path_depth)
    schedule = json.loads(graph.read_text())
    result = check(tape, schedule)
    assert result.ok, result.findings[:1]
    tags = {op["id"]: op["source_info"] for op in schedule["ssa_ops"]}
    rows = [op | {"source_info": tags[op["id"]]} for op in schedule["ops"] if op["id"] in tags]
    count = Counter(e for bundle in tape for e, ops in bundle.items() for _ in ops)
    return tape, rows, dict(cycles=stats["cycles"], issues=dict(count))


def shape(rows, round_id, phase=None):
    return dict(
        Counter(
            f"{op['engine']}:{op['opcode']}"
            for op in rows
            if op["source_info"]["round"] == round_id
            and op["source_info"]["group"] in (0, 1)
            and (phase is None or op["source_info"]["phase"] == phase)
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir()
    print("extension", scheduler_rs.__file__, flush=True)
    options = _options(5, 264)
    for label in ("one-base", "four-fields", "scalar-four-fields"):
        expanded = label != "one-base"
        anchor = {"field": 3, "target_depth": 7, "raw_tree": True, "per_descendant": expanded}
        if label == "scalar-four-fields":
            anchor["scalar_descendant_select"] = True
        record = {
            "depth": 5,
            "offset": 0,
            "fields": [2, 0, 1],
            "anchor": anchor,
            "users": [0, 1],
            "stride": 8 if expanded else 4,
        }
        graph = args.out / f"{label}.schedule.json"
        tape, rows, summary = build(options, [record], graph, 7)
        if label == "scalar-four-fields":
            assert shape(rows, 5).get("alu:+") == 32
            assert shape(rows, 7, "tree_access").get("flow:select") == 48
        (args.out / f"{label}.json").write_text(json.dumps(tape, separators=(",", ":")))
        print(
            json.dumps(
                dict(
                    mode=label,
                    **summary,
                    d5=shape(rows, 5),
                    r7_address_scope=shape(rows, 7, "tree_access"),
                )
            ),
            flush=True,
        )
    options = _options(3, 88)
    anchor = {"field": 3, "target_depth": 5, "per_descendant": True, "scalar_descendant_select": True}
    source = {"depth": 3, "offset": 0, "fields": [2, 0, 1], "stride": 8, "users": [0, 1], "anchor": anchor}
    target = {
        "depth": 5,
        "offset": 64,
        "fields": [2, 0, 1],
        "stride": 3,
        "users": [0, 1],
        "lease_values": True,
        "lookup": "anchor",
    }
    label = "scalar-packet-target"
    tape, rows, summary = build(options, [source, target], args.out / f"{label}.schedule.json", 5)
    assert shape(rows, 5).get("flow:select") == 48
    (args.out / f"{label}.json").write_text(json.dumps(tape, separators=(",", ":")))
    print(json.dumps(dict(mode=label, **summary, d3=shape(rows, 3), d5=shape(rows, 5))))

    invalid = source | {"anchor": anchor | {"per_descendant": False}}
    kwargs = args_to_build_kwargs(**options, packet_records=[invalid, target])
    try:
        scheduler_rs.build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False}))
    except ValueError as error:
        assert "scalar descendant select needs four unbanked fields" in str(error)
    else:
        raise AssertionError("expected the compiler to reject scalar selection from a one-field record")


if __name__ == "__main__":
    main()
