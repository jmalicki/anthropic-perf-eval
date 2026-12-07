"""Compare the Boolean work projection with exhaustive schedules for four independent choices."""

from itertools import product
from collections import Counter

from profile import cp_model, cp_model_pb2, envelope, solve
from cpsat_lab._model import snapshot
from shared import opportunities


def run():
    source = cp_model.CpModel()
    end = source.new_int_var(1, 20, "finish")
    originals, replacements = [], []
    shared = source.new_bool_var("shared")
    for i in range(4):
        a, b = (source.new_bool_var(f"site_{i}_{j}") for j in range(2))
        source.add_exactly_one(a, b).with_name(f"alt_one_{i}")
        source.add_implication(a, shared)
        originals.append(a)
        replacements.append(b)
    source.add(shared <= sum(originals))
    # A replacement fills one arithmetic tick. Each original and its shared
    # setup occupy one unit of a second independent, unit-capacity resource.
    native = cp_model_pb2.CpModelProto.FromString(snapshot(source))
    extra = Counter({b.index: 60 for b in replacements})
    flows = Counter({a.index: 1 for a in originals + [shared]})
    master, second = envelope(native, end.index, 0, extra, [(flows, 0, 0, 1)])
    expected = []
    for which in product((False, True), repeat=4):
        branch = master.clone()
        for var, value in zip(second, which, strict=True):
            branch.add(var == value)
        solved, status = solve(branch, 0.1)
        # Each resource can issue consecutively, starting in parallel at zero.
        original = which.count(False)
        exact = max(sum(which), original + bool(original))
        assert status == cp_model.OPTIMAL and solved.objective_value == exact
        expected.append(exact)
    solved, status = solve(master, 0.1)
    assert status == cp_model.OPTIMAL and solved.objective_value == min(expected) == 3
    print("All 16 assignments agree with the independent calendar. Open optimum 3.")


def guard_control():
    for extra_guard in (False, True):
        model = cp_model.CpModel()
        original, other, shared, unknown = [model.new_bool_var(s) for s in ("original", "other", "shared", "unknown")]
        model.add_exactly_one(original, other)
        model.add_bool_or([~original, shared])
        issue = model.new_int_var(0, 20, "issue")
        release = model.new_int_var(3, 3, "release")
        finish = model.new_int_var(6, 20, "finish")
        guards = [original, unknown] if extra_guard else [original]
        model.add(issue >= release).only_enforce_if(guards)
        model.add(finish >= issue + 4).only_enforce_if([original, shared])
        native = cp_model_pb2.CpModelProto.FromString(snapshot(model))
        absolute = [v.domain[0] for v in native.variables]
        tails = [-20] * len(absolute)
        tails[finish.index] = 0
        relative = [*absolute, *(v - 20 for v in tails)]
        charged = opportunities(native, absolute, relative, finish.index, [(8, issue.index, shared.index)], 3, 3)
        assert charged == ([] if extra_guard else [(8, [original.index])])
    print("Unknown conjunction blocks the interior charge.")


if __name__ == "__main__":
    run()
    guard_control()
