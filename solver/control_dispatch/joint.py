"""Joint key-CSE and optional jumps for two bounded non-tree consumers.

The two-bit key and its masked selector bits can be shared or recomputed.
Every provider below lowers to actual machine code via ``materialize``. The
provider cover is a count relaxation; no count-optimality implies schedule
optimality. This bounded fixture deliberately emits the regions sequentially.
"""

from itertools import product
from solver.count_bounds import providers as api

INPUTS = tuple(api.Port(k, "value") for k in ("zero", "one", "selectors", "payloads", "addresses"))
KEY = api.Port("masked.selectors.and.key", "value")
MASKS = api.Port("masked.selectors", "value")
OUTS = (api.Port("user.0.stores", "effect"), api.Port("user.1.stores", "effect"))


def problem(background=api.Work()):
    providers = [
        api.Provider("masks.shared", INPUTS, (MASKS,), api.Work(alu=2)),
        api.Provider("key.shared", (MASKS,), (KEY,), api.Work(alu=2)),
    ]
    for i, n in enumerate((3, 1)):
        for kind, shared in product(("select", "dispatch"), (False, True)):
            name = f"user.{i}.{kind}.{'shared' if shared else 'own'}"
            cost = (
                api.Work(alu=0 if shared else 2, flow=3 * n, store=n)
                if kind == "select"
                else api.Work(alu=n + (0 if shared else 4), flow=3, store=n)
            )
            dependency = (MASKS if kind == "select" else KEY,)
            providers.append(api.Provider(name, INPUTS + (dependency if shared else ()), (OUTS[i],), cost))
    return api.Problem(
        INPUTS, OUTS, tuple(providers), ("user.0.select.own", "user.1.select.own"), background=background
    )


def covers():
    for a, b in product(("select.own", "select.shared", "dispatch.own", "dispatch.shared"), repeat=2):
        selected = [f"user.0.{a}", f"user.1.{b}"]
        if a.endswith("shared") or b.endswith("shared"):
            selected.insert(0, "masks.shared")
        if a == "dispatch.shared" or b == "dispatch.shared":
            selected.insert(1, "key.shared")
        yield tuple(selected)


def materialize(cover, base_pc=0):
    """Compile one validated cover; s0=0, s3=1; all output pointers disjoint."""
    if type(base_pc) is not int or not 0 <= base_pc < 2**32 - 100:
        raise ValueError("invalid relocation")
    api.validate_cover(problem(), cover)
    chosen = set(cover)
    code = []

    def normalize():
        code.append({"alu": [("&", 12, 1, 3), ("&", 13, 2, 3)]})

    def make_key():
        code.extend([{"alu": [("+", 14, 12, 12)]}, {"alu": [("+", 14, 14, 13)]}])

    def key():
        normalize()
        make_key()

    if "masks.shared" in chosen:
        normalize()
    if "key.shared" in chosen:
        make_key()
    for user, n in enumerate((3, 1)):
        matching = [p for p in chosen if p.startswith(f"user.{user}.")]
        if len(matching) != 1:
            raise ValueError("exactly one form per user is required")
        _, _, kind, sharing = matching[0].split(".")
        payload = 64 + 16 * user
        addresses = 8 + 8 * user
        if kind == "select":
            if sharing == "own":
                normalize()
            for i in range(n):
                a = payload + 4 * i
                t = 48 + 3 * i
                code.append({"flow": [("select", t, 13, a + 1, a)]})
                code.append({"flow": [("select", t + 1, 13, a + 3, a + 2)]})
                code.append({"flow": [("select", t + 2, 12, t + 1, t)]})
                if i:
                    code[-3].setdefault("store", []).append(("store", addresses + i - 1, 48 + 3 * (i - 1) + 2))
            code.append({"store": [("store", addresses + n - 1, 48 + 3 * (n - 1) + 2)]})
        else:
            if sharing == "own":
                key()
            target = len(code)
            code.extend([{}, {"flow": [("jump_indirect", 15)]}])
            first = base_pc + len(code)
            join = first + 4
            code[target] = {"flow": [("add_imm", 15, 14, first)]}
            for k in range(4):
                code.append(
                    {"alu": [("+", 48 + 3 * i + 2, payload + 4 * i + k, 0) for i in range(n)], "flow": [("jump", join)]}
                )
            for i in range(0, n, 2):
                code.append({"store": [("store", addresses + j, 48 + 3 * j + 2) for j in range(i, min(i + 2, n))]})
    return tuple(code)


def micro_choose(path_cycles):
    """Rank supplied, already-realized local calendars by their worst path.

    This finite CP-SAT model is exact only for these calendars, not for all
    possible schedules. A caller must validate each path and retain alternatives
    whose calendar has not been explored.
    """
    from ortools.sat.python import cp_model

    items = list(path_cycles.items())
    if not items or any(len(times) != 4 or any(type(t) is not int or t < 0 for t in times) for _, times in items):
        raise ValueError("four nonnegative path costs per calendar required")
    model = cp_model.CpModel()
    choose = [model.NewBoolVar(f"calendar.{i}") for i in range(len(items))]
    model.AddExactlyOne(choose)
    bound = model.NewIntVar(0, max(max(t) for _, t in items), "worst")
    for key in range(4):
        model.Add(bound >= sum(choose[i] * times[key] for i, (_, times) in enumerate(items)))
    model.Minimize(bound)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        return {"status": solver.StatusName(status), "best": None, "covers": []}
    optimum = solver.Value(bound)
    model.Add(bound == optimum)
    model.ClearObjective()
    out = []
    while True:
        status = solver.Solve(model)
        if status == cp_model.INFEASIBLE:
            break
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return {"status": "UNKNOWN", "best": optimum, "covers": out}
        i = next(i for i, v in enumerate(choose) if solver.Value(v))
        out.append(items[i][0])
        model.Add(choose[i] == 0)
    return {"status": "OPTIMAL", "best": optimum, "covers": out, "bools": len(choose), "path_rows": 4}


def static_path_cycles(cover, key, base_pc=0):
    """Derive one emitted calendar's cost from its finite control instructions.

    Only the key-producing subset is evaluated; input payloads and stores do
    not affect control. This is not a scheduler, and rejects unrecognized
    control or data-dependent jumps instead of guessing a path.
    """
    if type(key) is not int or not 0 <= key < 4:
        raise ValueError("key must be in 0..3")
    code = materialize(cover, base_pc)
    regs = {0: 0, 1: key >> 1, 2: key & 1, 3: 1}
    pc = base_pc
    cycles = 0
    steps = 0
    while base_pc <= pc < base_pc + len(code):
        steps += 1
        if steps > len(code) + 1:
            raise ValueError("nonterminating or repeated CFG")
        bundle = code[pc - base_pc]
        next_pc = pc + 1
        pending = {}
        for slot in bundle.get("alu", ()):
            op, d, a, b = slot
            if d not in (12, 13, 14, 15):
                continue
            if a not in regs or b not in regs or op not in ("&", "+"):
                raise ValueError("unknown key-producing operation")
            pending[d] = ((regs[a] & regs[b]) if op == "&" else (regs[a] + regs[b])) & 0xFFFFFFFF
        for slot in bundle.get("flow", ()):
            op, *args = slot
            if op == "add_imm":
                d, a, imm = args
                if a not in regs:
                    raise ValueError("unknown target source")
                pending[d] = (regs[a] + imm) & 0xFFFFFFFF
            elif op == "jump_indirect":
                if args[0] not in regs:
                    raise ValueError("unknown indirect target")
                next_pc = regs[args[0]]
            elif op == "jump":
                next_pc = args[0]
            elif op != "select":
                raise ValueError("unsupported control")
        regs.update(pending)
        cycles += int(any(e != "debug" for e in bundle))
        pc = next_pc
    if pc != base_pc + len(code):
        raise ValueError("target leaves region")
    return cycles
