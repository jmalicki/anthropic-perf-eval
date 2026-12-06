"""Check a concrete wide dispatch calendar by substituting proved family outputs."""

from collections import Counter
from dataclasses import replace

import z3

from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_rungs as rung
from verification.cfg_dataflow import CONTROL, CfgMachine, Prover, State
from verification.kernel_dataflow import Terms


def _bundle(program, pc):
    if not 0 <= pc < len(program.code):
        raise ValueError(f"wide calendar issues outside its code at PC {pc}")
    bundle = {e: [tuple(slot) for slot in slots] for e, slots in program.code[pc].items()}
    if not bundle or any(not 0 < len(slots) <= rung.CAPS.get(e, 0) for e, slots in bundle.items()):
        raise ValueError(f"invalid counted wide bundle at PC {pc}")
    if "store" in bundle:
        raise ValueError(f"promoted wide calendar writes memory at PC {pc}")
    jump = None
    if bundle.get("flow") and bundle["flow"][0][0] in (*CONTROL, "halt"):
        (jump,) = bundle.pop("flow")
        if len(jump) != 2 or type(jump[1]) is not int:
            raise ValueError(f"invalid wide control operand at PC {pc}")
        if jump[0] == "jump_indirect" and not 0 <= jump[1] < rung.SCRATCH:
            raise ValueError(f"wide control target read outside scratch at PC {pc}")
    return bundle, jump


def _family(program, pcs, group, first):
    """Check every concrete static body and extract its branch-invariant work."""
    port = program.ports[group]
    values = rung.group_inputs(group)["v"]
    common = outgoing = None
    for index, pc in enumerate(pcs):
        bundle, jump = _bundle(program, pc)
        expected = set()
        for i in range(4):
            lane = first + i
            digit = (index >> (9 - 3 * i)) & 7
            word = rung.record_word(rung.TMP_BASE, digit, 0)
            expected.update(
                (
                    ("^", port["x"][lane], values + lane, word),
                    ("+", port["c1"][lane], word + 1, 0),
                    ("+", port["c2"][lane], word + 2, 0),
                )
            )
        if len(expected) != 12 or set(bundle.pop("alu", ())) != expected or jump is None:
            raise ValueError(f"wide case at PC {pc} does not implement its keyed lane writes")
        if common is not None and (common != bundle or outgoing != jump):
            raise ValueError("common work or outgoing control varies across one family")
        common, outgoing = bundle, jump
    return common, outgoing


def verify_wide_calendar(program, groups, *, layout, background, expected_cycles, expected_issues):
    """Prove scheduled target selection, dense ports, consumer outputs and the frame."""
    if program.workspace or set(program.ports) != set(range(groups)):
        raise ValueError("expected promoted wide scratch ports and an unmodified memory frame")
    port_words = []
    for fields in program.ports.values():
        for name in ("x", "c1", "c2", "mixed"):
            words = fields[name]
            if not words or not all(type(word) is int and 0 <= word < rung.SCRATCH for word in words):
                raise ValueError("wide output words are outside scratch")
            if list(words) != list(range(words[0], words[0] + rung.VLEN)):
                raise ValueError("wide output ports are not dense vectors")
            port_words.extend(words)
    if len(set(port_words)) != len(port_words):
        raise ValueError("wide output ports overlap")

    header = rung.LAYOUT_HEADERS[layout]
    if program.constants.get(rung.P_WORD) != header[5] + 245 or program.constants.get(0) != 0:
        raise ValueError("wide calendar changed the record pointer or reserved zero")
    terms = Terms()
    live = rung.live_ins(groups)
    background_load_words = range(rung.BG_LOAD, rung.BG_LOAD + rung.N_BG_LOAD)
    if set(port_words).intersection((*live, *background_load_words)):
        raise ValueError("wide output ports alias the input frame or background results")
    if (set(live) - {rung.P_WORD}).intersection(program.constants):
        raise ValueError("wide calendar fixes an arbitrary live-in")
    bits = {
        rung.group_inputs(g)[name] + lane: (0, 1)
        for g in range(groups)
        for name in ("b0", "b1", "b2")
        for lane in range(rung.VLEN)
    }
    prover = Prover(terms, domains=bits)
    machine = CfgMachine(
        terms,
        prover,
        live_ins=live,
        scratch_constants=program.constants,
        header=header,
    )
    consumer.prove_hash()
    spec = consumer.specification(terms, program, groups, layout=layout, background=background)
    if spec.memory or spec.cond or spec.unobserved:
        raise ValueError("expected an unconditional scratch specification with no memory writes")
    state = State(0, {}, {}, (), terms.const(0))
    equalities = []
    issues = Counter()
    declared_transfers = set()
    families = 0
    cases = 0

    def read(word):
        return state.scratch.get(word, machine.initial_scratch(word))

    def check(a, b):
        if a != b:
            equalities.append((a, b))

    def target(first_pc, index):
        group, half = divmod(index, 2)
        inputs = rung.group_inputs(group)
        offset = terms.const(first_pc)
        for lane in range(4):
            for bit_index, name in enumerate(("b0", "b1", "b2")):
                bit = machine.initial_scratch(inputs[name] + 4 * half + lane)
                weight = terms.const(1 << (11 - 3 * lane - bit_index))
                offset = terms.binop("+", offset, terms.binop("*", weight, bit))
        return offset

    stages = program.stages
    if not stages or stages[0] != [0] or len(stages) != expected_cycles:
        raise ValueError("wide calendar does not have the reported executed stage count")
    for index, pcs in enumerate(stages):
        following = stages[index + 1] if index + 1 < len(stages) else [len(program.code)]
        if len(pcs) > 1:
            group, half = divmod(families, 2)
            if group >= groups or list(pcs) != list(range(pcs[0], pcs[0] + 4096)):
                raise ValueError("wide case family has an incorrect physical domain")
            first = 4 * half
            common, jump = _family(program, pcs, group, first)
            fields = program.ports[group]
            updates = {
                fields[name][lane]: spec.scratch[fields[name][lane]]
                for name in ("x", "c1", "c2")
                for lane in range(first, first + 4)
            }
            check(read(0), machine.zero)
            inputs = rung.group_inputs(group)
            for lane in range(first, first + 4):
                word = inputs["v"] + lane
                check(read(word), machine.initial_scratch(word))
            # The body index is determined by the preceding verified transfer.
            # Each possible record field must denote the initial memory word
            # used in the specification before we substitute the family outputs.
            for key in range(8):
                for field in range(3):
                    word = rung.record_word(rung.TMP_BASE, key, field)
                    expected = machine.initial_memory(terms.const(header[5] + 245 - 3 * key + field))
                    check(read(word), expected)
            families += 1
            cases += len(pcs)
            issues["alu"] += 12
        else:
            (pc,) = pcs
            common, jump = _bundle(program, pc)
            updates = {}
        if jump is None:
            if len(pcs) != 1 or list(following) != [pcs[0] + 1]:
                raise ValueError("invalid fallthrough in wide calendar")
        elif jump[0] == "jump":
            if list(following) != [jump[1]]:
                raise ValueError("direct wide transfer misses its rejoin")
        elif jump[0] == "jump_indirect":
            if len(following) != 4096:
                raise ValueError("indirect wide transfer lacks its next family")
            check(read(jump[1]), target(following[0], families))
            expected = tuple(following)
            inspected = set()
            for pc in pcs:
                targets = program.tables.get(pc)
                if id(targets) not in inspected:
                    if targets is None or tuple(targets) != expected:
                        raise ValueError("wide transfer has an incorrect declared target table")
                    inspected.add(id(targets))
                declared_transfers.add(pc)
        else:
            raise ValueError("unsupported control transfer in wide calendar")
        if jump is not None:
            issues["flow"] += 1
        issues.update({engine: len(slots) for engine, slots in common.items()})
        if updates and any(
            updates.keys() & set(rung.access(engine, slot)[1]) for engine, slots in common.items() for slot in slots
        ):
            raise ValueError("common work collides with the selected lane writes")
        (state,) = machine.step([common], replace(state, pc=0))
        state.scratch.update(updates)

    if families != 2 * groups or declared_transfers != program.tables.keys():
        raise ValueError("wide calendar has incomplete family or control coverage")
    if machine.findings or state.memory or machine.alias_count or terms.unproven_bool_conds:
        raise ValueError("wide symbolic execution needed an unsupported operation or assumption")
    counts = {engine: issues[engine] for engine in rung.CAPS}
    if counts != expected_issues:
        raise ValueError("wide proof disagrees with the retimed issue counts")
    expected_scratch = {word: machine.initial_scratch(word) for word in live} | spec.scratch
    for word, expected in expected_scratch.items():
        check(read(word), expected)
    if equalities:
        proved, reason = prover.valid((), lambda encode: z3.And(*(encode(a) == encode(b) for a, b in equalities)))
        if not proved:
            raise ValueError(f"wide target, source, or final word proof failed: {reason}")
    return dict(
        status="PROVED",
        cycles=expected_cycles,
        case_families=families,
        static_cases=cases,
        scratch_live_outs=len(expected_scratch),
        memory_writes=0,
        issues=counts,
        symbolic_equalities=len(equalities),
        solver_queries=prover.queries,
    )
