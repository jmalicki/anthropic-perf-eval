"""Check R8 donor input headers and output provenance."""

import pytest

from scripts.reduced_ladder import tape_sha
from scripts.research.r8_donor_justify import prefix_output, study


@pytest.mark.parametrize(
    "declared",
    [
        {"n_nodes": 2046},
        {"memory_contract": {"preconditions": {"header-matches-shape": {"n_nodes": 2046}}}},
    ],
)
def test_rejects_conflicting_donor_header_before_tracing(declared):
    with pytest.raises(ValueError, match="n_nodes=2046 conflicts"):
        study({"instrs": [], **declared}, 0, 0)


def test_rewritten_donor_keeps_old_receipt_as_parent():
    tape = {"instrs": [], "physical_postpass": {"sha256": "original"}}
    physical = [{"load": [["const", 0, 1]]}]
    report = {"sha256": tape_sha({"instrs": physical})}
    output = prefix_output(tape, physical, {"output_after_rounds": 8}, report)
    assert "physical_postpass" not in output
    assert output["parent_physical_postpass"] == report["parent_physical_postpass"] == tape["physical_postpass"]
