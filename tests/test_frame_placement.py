from scripts.research.frame_placement import (
    Capture,
    Edge,
    Encoding,
    FrameCalendar,
    Resident,
    cover,
    place,
)


def test_representation_cover_uses_deadlines_and_shared_reads():
    choices = [
        Capture("early", {1: (0, 0), 2: (4, 37)}, (0,), "load"),
        Capture("late", {1: (7, 37)}, (1,), "load"),
        Capture("register", {2: (120, 0)}, (), None),
    ]
    status, which = cover({1, 2}, choices, {("load", 0): 1, ("load", 1): 1})
    assert status == "OPTIMAL"
    assert which == {"early": 0}
    status, which = cover({1, 2}, choices, {("load", 1): 1})
    assert status == "OPTIMAL"
    assert which == {"late": 1, "register": None}


def test_placement_guards_donor_memory_and_scratch_and_honors_read_before_commit():
    calendar = FrameCalendar(
        {"load": 1, "alu": 1, "store": 1},
        [{"load": 1}, {}, {}],
        donor_live_after=[set(), set(), {64}],
        donor_scratch_writes=[set(), set(), set()],
        donor_last_memory_touch={19: 1},
    )
    task = {
        "capture": [Encoding("load", ("load", 80, 41), 0, 1)],
        "decode": [
            Encoding("alu", ("^", 64, 80, 92), 1, 2, frozenset({64})),
            Encoding("alu", ("^", 65, 80, 92), 1, 2, frozenset({65})),
        ],
        "restore": [Encoding("store", ("store", 41, 65), 1, 3, memory_writes=frozenset({19}))],
        "last_read": [Encoding("load", ("load", 81, 41), 3, 3)],
    }
    state, assignment = place(
        calendar,
        task,
        [
            Edge("capture", "decode"),
            Edge("decode", "restore"),
            Edge("last_read", "restore", 0),
        ],
        0,
        3,
    )
    assert state == "OPTIMAL"
    assert assignment["capture"][0] == 1
    assert assignment["decode"][0] == 2
    assert assignment["decode"][1].slot[1] == 65
    assert assignment["last_read"][0] == assignment["restore"][0] == 3


def test_residence_rejects_a_donor_clobber_between_save_and_restore():
    calendar = FrameCalendar({"alu": 1, "store": 1}, [])
    task = {
        "save": [Encoding("alu", ("+", 64, 16, 0), 0, 0, frozenset({64}))],
        "use": [Encoding("store", ("store", 20, 64), 2, 2)],
    }
    state, _ = place(
        calendar,
        task,
        [],
        0,
        2,
        residents=[
            Resident("save", "use", scratch=frozenset({64}), donor_clobbers=(1,)),
        ],
    )
    assert state == "INFEASIBLE"


def test_restore_must_follow_the_last_donor_memory_touch():
    calendar = FrameCalendar({"store": 1}, [{}, {}], donor_last_memory_touch={19: 1})
    restore = Encoding("store", ("store", 41, 65), 1, 2, memory_writes=frozenset({19}))
    assert not calendar.accepts(1, restore)
    assert calendar.accepts(2, restore)
