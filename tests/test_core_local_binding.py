from scripts.research.core_guided_retiming import lift_tape
from scripts.research.core_local_binding import counters, expand, schedule
from verification.memory_alias import MemLayout


def test_joint_binding_can_make_room_for_a_witnessed_pack():
    code = [
        {"load": [["const", 1, 7]]},
        {
            "alu": [["^", 200 + lane, 20 + lane, 40 + lane] for lane in range(8)],
            "valu": [["+", 100, 60, 80], *[["vbroadcast", 112 + 8 * i, 1] for i in range(5)]],
        },
    ]
    sites = [[(1, "alu", i) for i in range(8)]]
    binding = expand(lift_tape(code, [MemLayout()]), {1}, sites, direct=False)
    candidate, report = schedule(binding, {1}, 1, 2, 2, 0, 2, require_rebind=True, keep_counts=True)
    assert report["lowered_packs"] == 1
    assert [p["slot"] for p in report["new_packings"]] == [("^", 200, 20, 40)]
    assert counters(candidate) == counters(code)


def test_direct_packing_does_not_bridge_a_noncontiguous_operand():
    code = [{"alu": [["^", 200 + lane, 20 + lane + int(lane == 3), 40 + lane] for lane in range(8)]}]
    sites = [[(0, "alu", i) for i in range(8)]]
    binding = expand(lift_tape(code, [MemLayout()]), {0}, sites, direct=True)
    assert binding.packings == []


def test_capacity_core_replays_only_the_implicated_engine():
    code = [{"flow": [["add_imm", i + 1, 0, i]]} for i in range(3)]
    binding = expand(lift_tape(code, [MemLayout()]), {0, 1, 2}, [], direct=False)
    candidate, report = schedule(binding, {0, 1, 2}, 1, 3, 2, 1, 2, explain=True)
    assert candidate is None
    assert report["status"] == report["capacity_core_only"] == "INFEASIBLE"
    assert report["capacity_core"] == ["flow"]
    assert report["capacity_core_deletions"] == {"flow": "OPTIMAL"}
