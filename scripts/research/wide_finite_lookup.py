"""Fuse adjacent promoted lookup cases and form a shared-PC target for four lanes."""

from dataclasses import replace

from scripts.research import dispatch_replay, dispatch_rungs as rung
from solver.control_dispatch.fusion import fuse_register_cases


def source_groups(program):
    cases = [pcs for pcs in program.stages if len(pcs) > 1]
    entry = next(pc for pc in program.tables if pc < cases[0][0])
    targets = [program.code[entry]["flow"][0][1]]
    targets.extend(program.code[pcs[0]]["flow"][0][1] for pcs in cases[:-1])
    return entry, cases, targets


def build_wide(groups, *, layout, case_origin):
    if type(groups) is not int or not 1 <= groups <= 4:
        raise ValueError("the reduced lookup ABI supports one to four groups")
    if type(case_origin) is not int or case_origin < 1 or case_origin + groups * 8192 >= 2**32:
        raise ValueError("case region exceeds the physical target address range")
    source = dispatch_replay.fixture("native-chain-promoted", groups, layout=layout, case_origin=case_origin)
    entry, families, targets = source_groups(source)
    prefix = [{e: list(slots) for e, slots in b.items()} for b in source.code[: entry + 1]]
    del prefix[-1]["flow"]
    prefix = [b for b in prefix if b]
    constants = dict(source.constants)
    # Fresh vectors in the research fixture. Verify these against every source
    # use and every live input/output before introducing their definitions.
    radix = 1344
    target_base = radix + 8
    fresh = set(range(radix, target_base + 8 * groups))
    used = set(source.constants) | set(rung.live_ins(groups))
    for bundle in source.code:
        for e, slots in bundle.items():
            for slot in slots:
                reads, writes = rung.access(e, slot)
                used.update(reads)
                used.update(writes)
    if fresh.intersection(used):
        raise ValueError("wide target scratch aliases the source")
    constants.update(dict.fromkeys(range(radix, radix + 8), 64))

    writers = {slot[1]: slot for b in prefix for slot in b.get("valu", ())}
    fmas = []
    for group in range(groups):
        first = 4 * group
        target = targets[first]
        if targets[first : first + 4] != [target + 2 * i for i in range(4)]:
            raise ValueError("pair keys are not interleaved vector lanes")
        add = writers[target]
        bias = writers[add[3]]
        if add[0] != "+" or bias[0] != "multiply_add":
            raise ValueError("unrecognized affine pair-target producer")
        for pair in range(4):
            word = bias[4] + 2 * pair
            if constants[word] != families[first + pair][0]:
                raise ValueError("source pair target has an unexpected relocation")
            # Leave the first pair relative. Put the new case address on the
            # second. Now radix * pair0 + pair1 is already a physical PC.
            constants[word] = case_origin + 4096 * (2 * group + pair // 2) if pair % 2 else 0
        fmas.append(("multiply_add", target_base + 8 * group, target, radix, target + 2))
    prefix.append({"valu": fmas})
    prefix.append({"flow": [("jump_indirect", target_base)]})
    if len(prefix) > case_origin:
        raise ValueError("wide target setup overlaps case code")
    code = prefix + [{} for _ in range(case_origin - len(prefix))]
    stages = [[i] for i in range(len(prefix))]
    pcs = [list(range(case_origin + 4096 * i, case_origin + 4096 * (i + 1))) for i in range(2 * groups)]
    tables = {len(prefix) - 1: tuple(pcs[0])}
    exit_pc = pcs[-1][-1] + 1
    for i, current in enumerate(pcs):
        if i + 1 == len(pcs):
            jump = ("jump", exit_pc)
        else:
            jump = ("jump_indirect", target_base + 4 * (i + 1))
            following = tuple(pcs[i + 1])
            tables.update(dict.fromkeys(current, following))
        old_first, old_second = families[2 * i : 2 * i + 2]
        if any(source.tables[pc] != old_second for pc in old_first):
            raise ValueError("first source family does not transfer to second family")
        code.extend(
            fuse_register_cases(
                [source.code[pc] for pc in old_first],
                [source.code[pc] for pc in old_second],
                next_jump=jump,
                scratch_access=rung.access,
                capacity=rung.CAPS,
            )
        )
        stages.append(current)
    code.append({})
    stages.append([exit_pc])
    return replace(
        source,
        name="native-wide-promoted",
        code=code,
        stages=stages,
        tables=tables,
        constants=constants,
        how="Cartesian fusion of two source register selections",
    )


def verify_wide(groups, *, layout, case_origin):
    """Check actual prefix targets symbolically and every product case separately.

    Family keys are independent; a case writes only the named lane outputs.
    Checking each table once therefore suffices for every path through the chain.
    """
    import z3

    program = build_wide(groups, layout=layout, case_origin=case_origin)
    entry, families, targets = source_groups(program)
    regs = {w: z3.BitVecVal(v, 32) for w, v in program.constants.items()}
    mem = z3.Array("initial_tree", z3.BitVecSort(32), z3.BitVecSort(32))
    keys = []
    live = set(rung.live_ins(groups))
    for g in range(groups):
        ins = rung.group_inputs(g)
        for lane in range(8):
            bits = []
            for b in ("b0", "b1", "b2"):
                reg = ins[b] + lane
                bit = z3.BitVec(f"selector_{reg}", 1)
                regs[reg] = z3.ZeroExt(31, bit)
                bits.append(bit)
            keys.append(z3.Concat(*bits))

    def read(word):
        return regs.get(word, z3.BitVec(f"entry_s{word}", 32))

    for stage in program.stages:
        if len(stage) > 1:
            break
        updates = {}
        for engine, slots in program.code[stage[0]].items():
            for opcode, *args in slots:
                if engine == "flow" and opcode == "jump_indirect" and stage[0] == entry:
                    continue
                dest, *inputs = args
                for lane in range(8 if engine == "valu" or opcode == "vload" else 1):
                    if opcode == "vload":
                        result = mem[read(inputs[0]) + lane]
                    else:
                        v = [read(w + lane) for w in inputs]
                        if opcode == "multiply_add":
                            result = v[0] * v[1] + v[2]
                        elif opcode == "+":
                            result = v[0] + v[1]
                        elif opcode == "-":
                            result = v[0] - v[1]
                        else:
                            raise ValueError(f"unsupported prefix operation {opcode}")
                    if dest + lane in updates or dest + lane in live:
                        raise ValueError("prefix overwrites an input or has conflicting writes")
                    updates[dest + lane] = result
        regs.update(updates)

    # These are machine operands of the case copies and the table loader.
    # Compare with the entry contract independently of the prefix's contents.
    entry_pointer = rung.LAYOUT_HEADERS[layout][5] + 245
    claims = [read(0) == 0, read(rung.P_WORD) == entry_pointer]
    for key in range(8):
        for field in range(3):
            word = rung.record_word(rung.TMP_BASE, key, field)
            claims.append(read(word) == mem[entry_pointer - 3 * key + field])
    outputs = set()
    for i, pcs in enumerate(families):
        # Concatenation is the specification, independent of the emitted FMAs.
        index = z3.ZeroExt(20, z3.Concat(*keys[4 * i : 4 * i + 4]))
        claims.append(read(targets[i]) == case_origin + 4096 * i + index)
        group = i // 2
        port = program.ports[group]
        first = 4 * (i % 2)
        body_outputs = {port[name][lane] for name in ("x", "c1", "c2") for lane in range(first, first + 4)}
        protected = {0, rung.P_WORD, *targets, *live, *program.constants, *range(rung.TMP_BASE, rung.TMP_BASE + 24)}
        if len(body_outputs) != 12 or body_outputs.intersection(outputs | protected):
            raise ValueError("case outputs alias a later input or another result")
        outputs.update(body_outputs)
        following = tuple(families[i + 1]) if i + 1 < len(families) else ()
        jump = ("jump_indirect", targets[i + 1]) if following else ("jump", pcs[-1] + 1)
        if pcs != list(range(case_origin + i * 4096, case_origin + (i + 1) * 4096)):
            raise ValueError("case layout has a gap or alias")
        for index, pc in enumerate(pcs):
            bundle = program.code[pc]
            if set(bundle) != {"alu", "flow"} or len(bundle["alu"]) != 12 or bundle["flow"] != [jump]:
                raise ValueError("unexpected product case body")
            from_word = {}
            for op, d, a, b in bundle["alu"]:
                if d in from_word:
                    raise ValueError("duplicate case destination")
                from_word[d] = (op, a, b)
            for j in range(4):
                lane = first + j
                digit = (index >> (9 - 3 * j)) & 7
                w = rung.record_word(rung.TMP_BASE, digit, 0)
                expected = [("^", rung.group_inputs(group)["v"] + lane, w), ("+", w + 1, 0), ("+", w + 2, 0)]
                if [from_word[port[name][lane]] for name in ("x", "c1", "c2")] != expected:
                    raise ValueError("product case returns the wrong table field")
    prover = z3.SolverFor("QF_AUFBV")
    prover.add(z3.Not(z3.And(claims)))
    if prover.check() != z3.unsat:
        raise ValueError("prefix failed the key or table proof")
    return dict(groups=groups, families=len(families), cases=sum(map(len, families)), prefix_counterexample="unsat")
