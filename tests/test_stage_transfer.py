"""Run both the abstract relation and its compiler obligation in the proof regression suite."""

from verification.stage_transfer import encoded_node_law, theorem


def test_stage_projection_and_cutoff():
    theorem()


def test_encoded_node_frame_and_accounting():
    encoded_node_law()
