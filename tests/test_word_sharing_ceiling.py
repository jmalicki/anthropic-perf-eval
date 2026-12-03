import json
from pathlib import Path
import subprocess
import sys

from scripts.research.word_sharing_ceiling import Word, sharing_bound


def test_alternative_producers_need_only_their_common_inputs():
    # Result 4 can come from (1,2) or (1,3), with different paid intermediates.
    words = [
        Word(False, ()),
        Word(True, (0,)),
        Word(True, (0,)),
        Word(True, (0,)),
        Word(True, (1, 2)),
        Word(True, (1, 3)),
    ]
    assert sharing_bound(words, {4}, [0, 1, 2, 3, 4, 4], [True] + [False] * 5) == 2
    # An available free source for the same result can bypass the entire chain.
    words.append(Word(False, (0,)))
    assert sharing_bound(words, {4}, [0, 1, 2, 3, 4, 4, 4], [True] + [False] * 6) == 0


def test_free_copy_cannot_be_first_producer_of_the_same_result():
    assert (
        sharing_bound(
            [Word(False, ()), Word(True, (0,)), Word(False, (1,))],
            {2},
            [0, 1, 1],
            [True, False, False],
        )
        == 1
    )


def test_frozen_machine_sharing_and_dead_arithmetic(tmp_path):
    tape = {
        "forest_height": 1,
        "batch_size": 8,
        "rounds": 1,
        "instrs": [
            {"load": [["const", 1, 7]]},
            {"load": [["load", 2, 1]]},
            {"alu": [["+", 3, 2, 2], ["+", 4, 2, 2], ["^", 5, 2, 2]]},
            {"flow": [["add_imm", 6, 4, 0]]},
            {"store": [["store", 1, 6]]},
        ],
    }
    path = tmp_path / "kernel.json"
    path.write_text(json.dumps(tape))
    result = subprocess.run(
        [sys.executable, "-m", "scripts.research.word_sharing_ceiling", str(path), "--samples", "4"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Source arithmetic lanes 3" in result.stdout
    assert "1 samples: at least 0 arithmetic lanes" in result.stdout
    assert "4 samples: at least 1 arithmetic lanes, at most 2 removable" in result.stdout
    # The VM constructs a complete tree from height. A conflicting node count
    # would run a different memory layout from the one named by the tape.
    for wrong_nodes in (1, 3.0, True):
        tape["n_nodes"] = wrong_nodes
        path.write_text(json.dumps(tape))
        invalid = subprocess.run(result.args, cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
        assert invalid.returncode != 0
        assert "n_nodes must match the complete benchmark tree" in invalid.stderr
