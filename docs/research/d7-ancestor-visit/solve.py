"""Check full-slab ancestor reachability and signed physical pointer geometry."""

from ortools.sat.python import cp_model

from layout import key, physical_blocks


def solver(budget):
    result = cp_model.CpSolver()
    result.parameters.num_workers = 1
    result.parameters.max_deterministic_time = budget
    return result


def capacity(bits):
    model = cp_model.CpModel()
    used = [[] for _ in range(63)]
    for tile in range(8):
        used[key(3, tile)].append(3)
    choices = []
    for rank5 in range(32):
        early = model.new_int_var(0, 3, f"early_{rank5}")
        used[key(3, rank5 // 4)].append(early)
        used[key(5, rank5)].append(3 - early)
    for rank6 in range(64):
        words = []
        for depth in (3, 5):
            count = model.new_int_var(0, 6, f"prefetch_{rank6}_{depth}")
            used[key(depth, rank6 >> (6 - depth))].append(count)
            words.append(count)
        options = []
        for depth in (0, 1, 2, 4):
            count = model.new_int_var(0, 6, f"late_{rank6}_{depth}")
            chosen = model.new_bool_var(f"chosen_{rank6}_{depth}")
            model.add(count <= 6 * chosen)
            options.append(chosen)
            used[key(depth, rank6 >> (6 - depth))].append(count)
            words.append(count)
        model.add(sum(options) <= 1)
        model.add(sum(words) == 6)
        choices.append(options)
        if rank6 >= 1 << bits:
            for current, earlier in zip(options, choices[rank6 % (1 << bits)]):
                model.add(current == earlier)
    for words in used:
        model.add(sum(words) <= 8)
    search = solver(5)
    status = search.solve(model)
    return search.status_name(status), search.response_proto.deterministic_time


def geometry():
    model = cp_model.CpModel()
    blocks = [model.new_int_var(0, 62, f"block_{i}") for i in range(63)]
    model.add_all_different(blocks)
    first = model.new_int_var(-31, 31, "first_stride")
    second = model.new_int_var(1, 31, "second_stride")
    delta = [model.new_int_var(-62, 62, f"delta_{i}") for i in range(2)]
    model.add(delta[0] < delta[1])
    for depth in (2, 3, 4):
        for rank in range(1 << depth):
            for branch in (0, 1):
                displacements = [(branch - 2) * first, delta[branch], (branch - 2) * second]
                model.add(
                    blocks[key(depth + 1, 2 * rank + branch)] == blocks[key(depth, rank)] + displacements[depth - 2]
                )
    for i in (0, 1, 3, 4, 5):
        model.add(blocks[i] < blocks[i + 1])
    for var, value in zip(blocks + [first, second, *delta], physical_blocks() + [7, 1, 3, 6]):
        model.add_hint(var, value)
    search = solver(2)
    status = search.solve(model)
    assert status in (cp_model.FEASIBLE, cp_model.OPTIMAL)
    return search.status_name(status), search.response_proto.deterministic_time


if __name__ == "__main__":
    print("signed geometry", geometry())
    for width in (1, 2, 3):
        outcome, dtime = capacity(width)
        print("selector bits", width, outcome, dtime)
        assert outcome == ("OPTIMAL" if width == 3 else "INFEASIBLE")
