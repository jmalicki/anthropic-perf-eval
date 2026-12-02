from math import ceil

import pytest

from scripts.research.reduced_packet_machine import HALF, STANDARD, run


@pytest.mark.parametrize("batch", (8, 16))
@pytest.mark.parametrize("capacities", (STANDARD, HALF))
def test_emitted_readout_meets_port_bound_and_restores_input(batch, capacities):
    for overlap in (False, True):
        result, code = run(4, batch, overlap, capacities, (1, 7))
        groups = batch // 8
        bound = 2 * groups + 1 if overlap else ceil(16 * groups / capacities["alu"]) + 1
        assert result["child_readout"] == bound
        assert result["cycles"] == len(code)
        assert result["slots"]["store"] == 2 * 3 * 2**3 + groups
