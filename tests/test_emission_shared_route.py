"""Exercise the shared-address lowering on a seed with actual legal leases."""

import json

import pytest

from scripts.emission_shared_route import enumerate_catalog, measure
from verification.kernel_dataflow import check
from verification.ssa_equivalence import check_temporal_equivalence


@pytest.mark.parametrize("values_only", [True, False])
def test_shared_addresses_issue_once_and_restore_both_layouts(tmp_path, values_only):
    pytest.importorskip("scheduler_rs")
    plan = {
        "forest_height": 3,
        "groups": 2,
        "rounds": 4,
        "access": ["bits-flow"] * 4,
        "build_options": {
            "values_only": values_only,
            "use_greedy": True,
            "select_bit_source": "path",
            "index_form": "mirrored",
            "transform": ["pure-cse"],
        },
    }
    discovery = measure(plan, discover=True)
    assert discovery["shared_route_families"] == 2
    catalog = enumerate_catalog(discovery, limit=1)
    separate, shared = (point for point in catalog if point[1] == 7)
    control = measure(plan, output=tmp_path / "control")
    baseline = json.loads((tmp_path / "control.ssa.json").read_text())
    assert control["instruction_sha256"] == discovery["instruction_sha256"]

    rows = []
    for point in (separate, shared):
        rows.append(measure(plan, point, output=tmp_path / "routed"))
        kernel = json.loads((tmp_path / "routed.kernel.json").read_text())
        ssa = json.loads((tmp_path / "routed.ssa.json").read_text())
        assert check(kernel, ssa).ok
        results = check_temporal_equivalence(
            baseline,
            ssa,
            values_only=values_only,
        )
        assert [result.layout.forest_p for result in results] == [7, 8]
        assert all(result.ok for result in results)
    recomputed, reused = rows
    assert len(recomputed["address_fma_cycles"]) == 3
    assert len(reused["address_fma_cycles"]) == 1
    assert recomputed["instruction_sha256"] != reused["instruction_sha256"]
    for row in rows:
        assert row["slot_counts"]["store"] - control["slot_counts"]["store"] == 27
        assert ["shared-route", 3] in [list(site) for site in row["transform_sites"]]
