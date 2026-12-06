"""Reproduce the bulk scanner and ordered physical-memory control."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import random
import problem
from upstream.tests import frozen_problem
from pathlib import Path
import donor
import forward
import lane_calendar
import retire
import screens
import stage
from verification.packet_layout_frame import compare


def digest(tape):
    return sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()


def load(path, expected):
    raw = json.loads(path.read_bytes())
    t = raw["instrs"] if isinstance(raw, dict) else raw
    if digest(t) != expected:
        raise ValueError(f"unexpected tape in {path}")
    return t


def replays(source, candidate):
    outcomes = []
    for impl in (frozen_problem, problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = impl.Tree.generate(10)
            inp = impl.Input.generate(tree, 256, 16)
            image = impl.build_mem_image(tree, inp)
            header, indices, values = image[4:7]
            impl.reference_kernel(tree, inp)
            images = []
            for code in (source, candidate):
                machine = impl.Machine(image.copy(), code, impl.DebugInfo(scratch_map={}), n_cores=1)
                machine.enable_pause = machine.enable_debug = False
                machine.run()
                assert machine.cycle == len(code)
                assert machine.mem[values : values + 256] == inp.values
                images.append(machine.mem)
            assert images[0] == images[1]
            outcomes.append(
                dict(
                    header=header,
                    seed=seed,
                    cycles=len(candidate),
                    changed_header_tree_words=sum(a != b for a, b in zip(image[:indices], images[1][:indices])),
                    memory_sha256=digest(images[1]),
                )
            )
    return outcomes


def check(t):
    new, sites = forward.plans(t)
    checked = []
    for h in (7, 8):
        i = h + 2047
        result = compare(t, new, initial_scratch_zero=True, header=[16, 2047, 256, 10, h, i, i + 256, i + 512][:h])
        if result != "PROVED":
            raise ValueError(f"ordered equivalence: {result}")
        checked.append(h)
    engines = lambda code: {e: sum(len(b.get(e, ())) for b in code) for e in ["alu", "valu", "load", "store", "flow"]}
    return dict(
        source=digest(t),
        candidate=digest(new),
        cycles=len(new),
        before=engines(t),
        after=engines(new),
        forwarding=sites,
        proved_headers=checked,
        simulator_replays=replays(t, new),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("tagged", "ordinary", "donor"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    t = load(args.tagged, "940c4e25bd1067d309db05dbae9609d7e787277df8cbec1542c85863c75fe3b6")
    ordinary = load(args.ordinary, "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b")
    public = load(args.donor, "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4")
    rows = lane_calendar.analyze(t)
    frontier = max(r["first"] for r in rows)
    holes = {
        e: [i for i, b in enumerate(t[:frontier]) for _ in range(cap - len(b.get(e, [])))]
        for e, cap in [("flow", 1), ("load", 2)]
    }
    matched = sum(min(len(r["live"]), r["anytime"]) for r in rows)
    need = sum(len(r["live"]) for r in rows)
    retired = retire.analyze(t)
    scalar_upper = 8 * len(rows) - (need - matched)
    actual = {s: donor.run(public, s) for s in (123, 9241)}
    print(
        json.dumps(
            dict(
                native=check(t),
                ordinary=check(ordinary),
                distinct_uniform_values=len({str(r["src"]) for r in rows}),
                required_words=need,
                recognized_native_words=matched,
                scalar_upper=scalar_upper,
                holes=holes,
                relaxed_upper=scalar_upper + 8 * sum(map(len, holes.values())),
                native_rows=rows,
                pure_producers_retired_if_all_inputs_free=dict(Counter(r[1] for r, _ in retired)),
                staging=stage.scan(t),
                donor_splats=screens.analyze(public),
                executed_donor_fma_arms=actual,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
