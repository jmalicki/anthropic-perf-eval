from scripts.research.coissue_dual_header import relocate


def test_entry_relocation_preserves_read_before_write():
    program = [
        {"flow": [["add_imm", 10, 0, 4]], "load": [["const", 11, 6]], "alu": [["+", 13, 10, 0]]},
        {"load": [["load", 12, 10]]},
    ]
    machine = [
        (t, engine, tuple(slot))
        for t, bundle in enumerate(program)
        for engine, slots in bundle.items()
        for slot in slots
    ]
    source = {
        (0, "flow", ("add_imm", 10, 0, 4)): {"reads": [0], "writes": [10]},
        (0, "load", ("const", 11, 6)): {"reads": [], "writes": [11]},
        (0, "alu", ("+", 13, 10, 0)): {"reads": [10, 0], "writes": [13]},
        (1, "load", ("load", 12, 10)): {"reads": [10], "writes": [12]},
    }
    rewritten, _ = relocate({"instrs": program}, machine, source, [100, 101, 102])
    assert rewritten[0]["flow"][0][1] == 100
    assert rewritten[0]["alu"][0][2] == 10  # prior version on same cycle
    assert rewritten[1]["load"][0] == ["load", 102, 100]
