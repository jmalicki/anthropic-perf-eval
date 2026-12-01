"""Four-way, three-output CFG region with a straight-line baseline.

Scratch allocation is fixed for this prototype; the caller supplies two input
words in s1/s2, 12 payloads in s64..75, and three distinct data addresses in
s8..10. The results are written to those three addresses. s0 must be zero and
s3 must be one; these two constants and all payload/address registers are
caller-supplied live-ins, not free instructions. The dispatch key is made from
the low bit of each input, so every 32-bit input has a defined path. The region
owns s12..15 and s48..56 as internal scratch, disjoint from all live-ins.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Alternative:
    id: str
    path_cycles: tuple[int, ...]
    instructions: tuple[dict, ...]
    case_pcs: tuple[int, ...]
    live_ins: tuple[str, ...] = ("zero", "one", "selector0", "selector1", "payloads", "addresses")
    live_outs: tuple[str, ...] = ("store0", "store1", "store2")

    @property
    def worst_cycles(self):
        return max(self.path_cycles)

    @property
    def code_bundles(self):
        return len(self.instructions)


def materialize(kind: str, base_pc: int = 0) -> Alternative:
    """Materialize one relocated alternative; bodies have equal live-out effects."""
    if kind not in ("select", "dispatch") or type(base_pc) is not int or not 0 <= base_pc < 2**32 - 32:
        raise ValueError("unknown alternative or invalid relocation")
    # s3 is a caller-supplied constant 1; each mask reads the old scratch state.
    code = [{"alu": [("&", 12, 1, 3), ("&", 13, 2, 3)]}]
    case_pcs = []
    if kind == "select":
        for i in range(3):
            a = 64 + 4 * i
            t = 48 + 3 * i
            code.append({"flow": [("select", t, 13, a + 1, a)]})
            code.append({"flow": [("select", t + 1, 13, a + 3, a + 2)]})
            code.append({"flow": [("select", t + 2, 12, t + 1, t)]})
            if i:
                code[-3].setdefault("store", []).append(("store", 8 + i - 1, 48 + 3 * (i - 1) + 2))
        code.append({"store": [("store", 10, 56)]})
        costs = (11,) * 4
    else:
        code.extend([{"alu": [("+", 14, 12, 12)]}, {"alu": [("+", 14, 14, 13)]}, {}, {"flow": [("jump_indirect", 15)]}])
        case_pcs = [base_pc + len(code) + i for i in range(4)]
        exit_pc = base_pc + len(code) + 4
        code[3] = {"flow": [("add_imm", 15, 14, case_pcs[0])]}
        for key in range(4):
            code.append(
                {"alu": [("+", 48 + 3 * i + 2, 64 + 4 * i + key, 0) for i in range(3)], "flow": [("jump", exit_pc)]}
            )
        code.extend([{"store": [("store", 8, 50), ("store", 9, 53)]}, {"store": [("store", 10, 56)]}])
        costs = (8,) * 4
    return Alternative(kind, costs, tuple(code), tuple(case_pcs))


def provider_alternatives(api):
    """Map the region to the proposed shared provider API; no hidden default.

    Work is the full dynamic path, not the sum of mutually exclusive bodies.
    Each output is an effect port; the caller must bind disjoint data addresses.
    """
    inputs = tuple(api.Port(k, "value") for k in ("zero", "one", "selector0", "selector1", "payloads", "addresses"))
    outputs = tuple(api.Port(k, "effect") for k in ("store0", "store1", "store2"))
    return (
        api.Provider("switch.select", inputs, outputs, api.Work(alu=2, flow=9, store=3)),
        api.Provider("switch.dispatch", inputs, outputs, api.Work(alu=7, flow=3, store=3)),
    )


def plan_and_materialize(background, base_pc=0):
    """Select a provider by count bounds and return its actual relocated code.

    The count model chooses a cover, not a scheduled whole program. This fixed
    region has the same resource work on every key, so its work is an exact
    per-path vector rather than a componentwise maximum across different paths.
    """
    from solver.count_bounds import providers as api

    alternatives = provider_alternatives(api)
    problem = api.Problem(
        alternatives[0].inputs, alternatives[0].outputs, alternatives, ("switch.select",), background=background
    )
    result = api.solve(problem)
    if result["status"] != "OPTIMAL" or not result["covers"]:
        return result, materialize("select", base_pc)
    cover = result["covers"][0]
    if len(cover) != 1 or cover[0] not in ("switch.select", "switch.dispatch"):
        raise RuntimeError("invalid switch provider cover")
    return result, materialize(cover[0].split(".")[1], base_pc)


def validate_abi(scratch, memory_size):
    """Check concrete ABI premises; static compiler proof must establish these."""
    if len(scratch) < 76 or scratch[0] != 0 or scratch[3] != 1:
        raise ValueError("scratch must provide zero, one and the reserved registers")
    addresses = scratch[8:11]
    if len(set(addresses)) != 3 or any(not 0 <= a < memory_size for a in addresses):
        raise ValueError("output addresses must be distinct and in bounds")


def coissue_independent_scalar_work(kind, count):
    """Schedule independent, observable scalar-only work around this region.

    Each op reads a distinct input s200+i and writes s800+i = s200+i + s3.
    Both slices are disjoint from region scratch, and all 538 outputs fit in
    the machine's scratch. Copies in mutually exclusive dispatch bodies
    describe the same dynamic work, not additional executed work.
    """
    if type(count) is not int or not 0 <= count <= 538:
        raise ValueError("count must be an integer between zero and 538")
    region = materialize(kind)
    code = [{engine: list(slots) for engine, slots in bundle.items()} for bundle in region.instructions]
    if kind == "dispatch":
        # The same background work must occur on all four alternatives.
        stages = [[i] for i in range(region.case_pcs[0])]
        stages.append(list(region.case_pcs))
        stages.extend([[i] for i in range(region.case_pcs[-1] + 1, len(code))])
    else:
        stages = [[i] for i in range(len(code))]
    remaining = count
    position = 0
    for stage in stages:
        free = min(12 - len(code[i].get("alu", [])) for i in stage)
        n = min(free, remaining)
        for i in stage:
            code[i].setdefault("alu", []).extend(("+", 800 + position + j, 200 + position + j, 3) for j in range(n))
            if not code[i]["alu"]:
                del code[i]["alu"]
        remaining -= n
        position += n
    while remaining:
        n = min(12, remaining)
        code.append({"alu": [("+", 800 + position + j, 200 + position + j, 3) for j in range(n)]})
        remaining -= n
        position += n
    return tuple(code)
