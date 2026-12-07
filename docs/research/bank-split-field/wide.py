"""Physical paired full-word stores when both fields have real disjoint backing."""

import json
import random

import problem
from upstream.tests import frozen_problem

WIDTH = 8


def checked_windows(homes, sinks, image_size):
    starts = [*homes, *sinks]
    if len(homes) != WIDTH or len(sinks) != WIDTH:
        raise ValueError("one home and sink per query are required")
    if any(not 0 <= address <= image_size - WIDTH for address in starts):
        raise ValueError("wide write outside disposable memory")
    if any(right - left < WIDTH for left, right in zip(sorted(starts), sorted(starts)[1:])):
        raise ValueError("wide writes share backing")


def run(model):
    rng = random.Random(9241)
    image = model.build_mem_image(
        model.Tree(10, [rng.getrandbits(32) for _ in range(2047)]), model.Input([0] * 8, [0] * 8, 1)
    )
    tail = len(image) - 16 * WIDTH
    homes = list(range(tail, tail + WIDTH * WIDTH, WIDTH))
    sinks = list(range(tail + WIDTH * WIDTH, len(image), WIDTH))
    checked_windows(homes, sinks, len(image))
    # Breadth of one actual VSTORE source: payload and an independently live
    # even successor followed by six words written into disposable backing.
    records = [
        [(rng.getrandbits(32), image[4] + 255 + 8 * lane - 2 * case, *([0] * 6)) for lane in range(WIDTH)]
        for case in (0, 2, 1, 3)
    ]
    first = [lane // 2 % 2 for lane in range(WIDTH)]
    second = [lane % 2 for lane in range(WIDTH)]
    tape = [
        {"flow": [("vselect", 32, 64, 48, 56)]},
        {"flow": [("vselect", 40, 72, 48, 56)]},
        {"flow": [("vselect", 80, 72, 32, 56)]},
    ]
    for case, route in enumerate((48, 32, 40, 80)):
        for lane in range(0, WIDTH, 2):
            tape.append(
                {"store": [("vstore", route + lane + j, 128 + WIDTH * (case * WIDTH + lane + j)) for j in range(2)]}
            )
    for lane in range(WIDTH):
        tape.append({"load": [("load", 400 + lane, 48 + lane), ("load", 408 + lane, 96 + lane)]})
    for lane in range(0, WIDTH, 2):
        tape.append({"load": [("load", 416 + lane + j, 408 + lane + j) for j in range(2)]})
    machine = model.Machine(image, tape, model.DebugInfo(scratch_map={}))
    machine.enable_pause = False
    machine.enable_debug = False
    scratch = machine.cores[0].scratch
    scratch[48:56] = homes
    scratch[56:64] = sinks
    scratch[64:72] = first
    scratch[72:80] = second
    scratch[96:104] = [home + 1 for home in homes]
    scratch[128:384] = [value for case in records for record in case for value in record]
    machine.run()
    assert machine.mem[:tail] == image[:tail]
    for lane in range(WIDTH):
        case = first[lane] + 2 * second[lane]
        assert (scratch[400 + lane], scratch[408 + lane]) == records[case][lane][:2]
        assert scratch[408 + lane] == image[4] + 255 + 8 * lane - 4 * first[lane] - 2 * second[lane]
        assert scratch[416 + lane] == image[scratch[408 + lane]]
    # The same wide store routing cannot preserve other homes at unit pitch.
    try:
        checked_windows(list(range(tail, tail + WIDTH)), sinks, len(image))
    except ValueError as error:
        assert str(error) == "wide writes share backing"
    else:
        raise AssertionError("wide writes accepted adjacent client homes")
    return {
        "cycles_given_inputs": machine.cycle,
        "wide_stores": 32,
        "scalar_reloads": 16,
        "downstream_tree_loads": 8,
        "flow": 3,
        "disposable_backing_words": 128,
        "prepacked_input_words": 256,
        "rejected_unit_pitch": True,
    }


if __name__ == "__main__":
    print(json.dumps({model.__name__: run(model) for model in (problem, frozen_problem)}, indent=2))
