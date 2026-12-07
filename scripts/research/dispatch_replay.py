"""Materialize and check an executed calendar for the native dispatch rungs."""

from collections import Counter
from dataclasses import replace
from random import Random
from unittest.mock import patch

from problem import DebugInfo, Machine
from upstream.problem import DebugInfo as FrozenDebugInfo
from upstream.problem import Machine as FrozenMachine
from verification.cfg_dataflow import ENGINES, CfgReport, verify
from verification.kernel_dataflow import Terms

from . import dispatch_rungs as rung

CONTROL = {"jump", "jump_indirect", "cond_jump", "cond_jump_rel", "halt", "pause"}


def fixture(name, groups, *, layout, case_origin=None, record_fields=(0, 1, 2)):
    """Build a canonical rung with fixed addresses and resident background constants."""
    header = rung.LAYOUT_HEADERS[layout]
    if name in ("native-chain", "native-chain-promoted"):
        program = rung.build_native_chain(
            groups, mem_out=header[5], case_origin=case_origin, record_fields=record_fields
        )
    elif name == "native-gather" and case_origin is None:
        program = rung.build_native_gather(groups, record_fields=record_fields)
    else:
        raise ValueError("expected a native dispatch fixture (native-gather has no case_origin)")
    program = replace(
        program,
        constants={
            **program.constants,
            rung.P_WORD: header[5] + 245,
            rung.ONE: 1,
            **dict.fromkeys(range(rung.ONE_VEC, rung.ONE_VEC + rung.VLEN), 1),
        },
    )
    if name == "native-chain-promoted":
        from .dispatch_promotion import promote_children

        program = replace(promote_children(program, groups), name=name)
    return program


def _counts(bundles):
    return Counter((engine, tuple(slot)) for bundle in bundles for engine, slots in bundle.items() for slot in slots)


def _check_bundles(bundles):
    if any(
        engine not in rung.CAPS or not slots or len(slots) > rung.CAPS[engine]
        for bundle in bundles
        for engine, slots in bundle.items()
    ):
        raise ValueError("calendar contains an invalid engine or issue capacity")


def materialize(program, common, family_ticks, finish):
    """Turn executed issue ticks into physical PCs while keeping every original case slot.

    Common slots list all prefix/suffix work and any work replicated across
    cases at a family tick. The prefix contains the original indirect entry
    instruction. Original case PCs (and hence computed targets) stay fixed.
    """
    if type(finish) is not int or finish <= 0:
        raise ValueError("finish must be a positive exclusive issue tick")
    calendar = [{} for _ in range(finish)]
    controls = []
    for tick, engine, slot in common:
        if type(tick) is not int or not 0 <= tick < finish or engine not in rung.CAPS or not slot:
            raise ValueError("invalid common issue")
        slot = tuple(slot)
        calendar[tick].setdefault(engine, []).append(slot)
        if engine == "flow" and slot[0] in CONTROL:
            controls.append((tick, slot))
    _check_bundles(calendar)
    source_common = _counts(program.code[stage[0]] for stage in program.stages if len(stage) == 1)
    if source_common - _counts(calendar):
        raise ValueError("calendar drops or changes an original common instruction")

    indexed_families = [(i, stage) for i, stage in enumerate(program.stages) if len(stage) > 1]
    families = [list(stage) for _, stage in indexed_families]
    if not program.tables and not families:
        if family_ticks or controls or not all(calendar):
            raise ValueError("straight-line fixture requires a dense control-free calendar")
        return replace(program, code=calendar, stages=[[pc] for pc in range(finish)])

    if (
        not program.tables
        or not families
        or any(stage != list(range(stage[0], stage[0] + len(stage))) for stage in families)
    ):
        raise ValueError("expected contiguous physical native case families")
    bases = [stage[0] for stage in families]
    if any(current[0] != prior[-1] + 1 for prior, current in zip(families, families[1:])):
        raise ValueError("native case families must be contiguous and ordered")
    if family_ticks.keys() != set(bases) or any(type(tick) is not int for tick in family_ticks.values()):
        raise ValueError("calendar must assign one tick to each source family")
    if len(controls) != 1 or controls[0][1][0] != "jump_indirect":
        raise ValueError("calendar must retain exactly one common indirect entry jump")
    entry_tick, entry_slot = controls[0]
    if [family_ticks[pc] for pc in bases] != list(range(entry_tick + 1, entry_tick + 1 + len(bases))):
        raise ValueError("native case ticks must follow entry consecutively")
    last_tick = family_ticks[bases[-1]]
    if last_tick >= finish or entry_tick >= bases[0]:
        raise ValueError("prefix overlaps a case table or finish precedes a case")
    prefix = calendar[: entry_tick + 1]
    suffix = calendar[last_tick + 1 :]
    if not all(prefix) or not all(suffix):
        raise ValueError("calendar contains an empty counted prefix or suffix tick")

    case_pcs = {pc for family in families for pc in family}
    source_entry = set(program.tables) - case_pcs
    if len(source_entry) != 1:
        raise ValueError("expected one source table outside the case families")
    (source_entry,) = source_entry
    if tuple(program.tables[source_entry]) != tuple(families[0]) or program.code[source_entry]["flow"] != [entry_slot]:
        raise ValueError("calendar changed the source indirect entry")
    exit_pc = families[-1][-1] + 1
    after_cases = program.stages[indexed_families[-1][0] + 1 :]
    if not after_cases or after_cases != [[pc] for pc in range(exit_pc, exit_pc + len(after_cases))]:
        raise ValueError("expected a straight-line suffix from the original native rejoin")
    if program.code[exit_pc] or any(
        slot[0] in CONTROL for (pc,) in after_cases for slot in program.code[pc].get("flow", ())
    ):
        raise ValueError("expected the empty source rejoin and no further control transfer")

    code = [*prefix, *({} for _ in range(bases[0] - len(prefix)))]
    targets_by_family = [tuple(family) for family in families]
    tables = {entry_tick: targets_by_family[0]}
    for index, family in enumerate(families):
        following = targets_by_family[index + 1] if index + 1 < len(families) else None
        extra = calendar[family_ticks[family[0]]]
        checked_targets = set()
        for pc in family:
            bundle = {engine: list(slots) for engine, slots in program.code[pc].items()}
            (jump,) = bundle["flow"]
            if following is None:
                if jump != ("jump", exit_pc) or pc in program.tables:
                    raise ValueError("source family does not jump to its original rejoin")
            else:
                source_targets = program.tables.get(pc)
                if jump[0] != "jump_indirect" or source_targets is None:
                    raise ValueError("source case does not jump to its original later family")
                # Wide cases all jump to the same later family. Validate each
                # shared source sequence once and keep one immutable copy.
                if id(source_targets) not in checked_targets:
                    if tuple(source_targets) != following:
                        raise ValueError("source case changed the targets of its later family")
                    checked_targets.add(id(source_targets))
                tables[pc] = following
            for engine, slots in extra.items():
                bundle.setdefault(engine, []).extend(slots)
            code.append(bundle)
    code.extend(suffix or [{}])
    _check_bundles(code)
    stages = [[pc] for pc in range(len(prefix))] + families + [[pc] for pc in range(exit_pc, len(code))]
    return replace(program, code=code, stages=stages, tables=tables)


def _expected_cycles(program, expected):
    count = 0
    for stage in program.stages:
        counts = {bool(program.code[pc]) for pc in stage}
        if len(counts) != 1:
            raise ValueError("case family mixes counted and empty bundles")
        count += counts.pop()
    if expected is not None and count != expected:
        raise ValueError(f"expected {expected} counted ticks, got {count} from the materialized stages")
    return count


def _check_contract(program, layout):
    header = rung.LAYOUT_HEADERS[layout]
    if program.constants.get(rung.P_WORD) != header[5] + 245:
        raise ValueError("program must use the fixture pointer for its layout")
    from .dispatch_setup import store_address_constants

    report = rung.contract_check(program.code, store_address_constants(program), layout)
    if not report["allowed"]["frame-preserving"] or not report["allowed"]["graded"]:
        raise ValueError("program stores violate the selected memory contract")
    return header


def _expected_issues(program, groups, layout, background, source_program):
    source = fixture(program.name, groups, layout=layout) if source_program is None else source_program
    if (source.ports, source.workspace, source.record_fields) != (
        program.ports,
        program.workspace,
        program.record_fields,
    ):
        raise ValueError("program changed its source fixture ports or workspace")
    if source_program is not None and source.constants != program.constants:
        raise ValueError("program changed its source fixture constants")
    counts = Counter()
    for stage in source.stages:
        uses = {tuple(len(source.code[pc].get(e, ())) for e in ENGINES) for pc in stage}
        if len(uses) != 1:
            raise ValueError("source case family has inconsistent dynamic issue counts")
        counts.update(dict(zip(ENGINES, uses.pop(), strict=True)))
    n_alu, n_valu, n_load, n_flow = background
    extra = {"alu": n_alu, "valu": n_valu, "load": n_load, "flow": n_flow, "store": 0}
    return tuple(counts[e] + extra[e] for e in ENGINES)


def verify_all_paths(
    program,
    groups,
    *,
    layout,
    background=(0, 0, 0, 0),
    expected_cycles=None,
    source_program=None,
    specification=None,
):
    """Prove the dispatch interface and optional extra specification on all paths."""
    header = _check_contract(program, layout)
    terms = Terms()
    expected_cycles = _expected_cycles(program, expected_cycles)
    expected_issues = _expected_issues(program, groups, layout, background, source_program)
    bits = {
        rung.group_inputs(g)[word] + lane: (0, 1)
        for g in range(groups)
        for word in ("b0", "b1", "b2")
        for lane in range(rung.VLEN)
    }
    expected = rung.spec(terms, program, groups, *background, p_value=header[5] + 245)
    if specification is not None:
        spec = specification(terms)
        if spec.cond or (spec.unobserved and spec.unobserved != expected.unobserved):
            raise ValueError("additional specification changed the path assumptions or workspace")
        for original, extra in ((expected.scratch, spec.scratch), (expected.memory, spec.memory)):
            if any(key in original and original[key] != value for key, value in extra.items()):
                raise ValueError("additional specification conflicts with the dispatch interface")
            original.update(extra)
    for word in rung.live_ins(groups):
        initial = terms.const(program.constants[word]) if word in program.constants else terms._intern(("in", word))
        expected.scratch.setdefault(word, initial)
    report: CfgReport = verify(
        program.code,
        expected,
        live_ins=rung.live_ins(groups),
        scratch_constants=program.constants,
        header=header,
        tables=program.tables,
        terms=terms,
        domains=bits,
        order="pc",
    )
    if (
        not report.ok
        or not report.cycles_exact
        or report.cycle_values != (expected_cycles,)
        or report.assumed_distinct
        or report.unproven_bool_conds
        or report.path_issues != (expected_issues,)
        or {f.pc: set(f.targets) for f in report.forks} != {pc: set(ts) for pc, ts in program.tables.items()}
    ):
        raise ValueError(f"native CFG replay failed: {report.status}, {report.cycle_values}, {report.findings[:3]}")
    return report


def _initial_state(program, groups, layout, seed):
    rng = Random(seed)
    header = rung.LAYOUT_HEADERS[layout]
    memory = [rng.getrandbits(32) for _ in range(4096)]
    memory[: len(header)] = header
    scratch = [0] * rung.SCRATCH
    for word in rung.live_ins(groups):
        scratch[word] = rng.getrandbits(32)
    for g in range(groups):
        ports = rung.group_inputs(g)
        for word in ("b0", "b1", "b2"):
            for lane in range(rung.VLEN):
                scratch[ports[word] + lane] = rng.randrange(2)
    for word, value in program.constants.items():
        scratch[word] = value
    return memory, scratch


def _expectations(program, groups, background, memory, scratch):
    reads = {}
    for g in range(groups):
        incoming = rung.group_inputs(g)
        for lane in range(rung.VLEN):
            a, b, c = (scratch[incoming[name] + lane] for name in ("b0", "b1", "b2"))
            record = scratch[rung.P_WORD] - 3 * (4 * a + 2 * b + c)
            outputs = program.ports[g]
            root, left, right = program.record_fields
            reads["s", outputs["x"][lane]] = scratch[incoming["v"] + lane] ^ memory[record + root]
            for field, name in ((left, "c1"), (right, "c2")):
                out = outputs[name][lane]
                reads[out if isinstance(out, tuple) else ("s", out)] = memory[record + field]
    alu, valu, loads, flow = background
    for start, count, registers, width in (
        (rung.BG_ALU, alu, rung.N_BG_ALU, 1),
        (rung.BG_VALU, valu, rung.N_BG_VALU, rung.VLEN),
    ):
        for i in range(registers):
            plus = count // registers + (i < count % registers)
            for lane in range(width):
                word = start + i * width + lane
                reads["s", word] = (scratch[word] + plus) % 2**32
    for i in range(loads):
        reads["s", rung.BG_LOAD + i % rung.N_BG_LOAD] = i + 1
    reads["s", rung.BG_FLOW] = (scratch[rung.BG_FLOW] + flow) % 2**32
    for word in rung.live_ins(groups):
        reads.setdefault(("s", word), scratch[word])
    return reads


def replay(
    program,
    groups,
    *,
    layout,
    background=(0, 0, 0, 0),
    seeds=(0, 67),
    expected_cycles=None,
    source_program=None,
    expectations=None,
):
    """Replay physical assignments, optionally observing additional output words."""
    _check_contract(program, layout)
    expected_cycles = _expected_cycles(program, expected_cycles)
    expected_issues = _expected_issues(program, groups, layout, background, source_program)
    rows = []
    for seed in seeds:
        memory, scratch = _initial_state(program, groups, layout, seed)
        reads = _expectations(program, groups, background, memory, scratch)
        if expectations is not None:
            extra = expectations(tuple(memory), tuple(scratch))
            if any(word in reads and reads[word] != value for word, value in extra.items()):
                raise ValueError("additional physical expectations conflict with the dispatch interface")
            reads.update(extra)
        for label, machine in (
            ("local", Machine(memory, program.code, DebugInfo({}), n_cores=1)),
            ("frozen", FrozenMachine(memory, program.code, FrozenDebugInfo({}), n_cores=1)),
        ):
            machine.enable_pause = machine.enable_debug = False
            machine.cores[0].scratch[:] = scratch
            execute = machine.step
            visited = []
            issues = Counter()

            def step(bundle, core):
                pc = core.pc - 1  # Machine.run has already advanced the PC.
                if len(visited) >= len(program.stages) or pc not in program.stages[len(visited)]:
                    raise ValueError(f"{label} took an unexpected PC {pc}")
                visited.append(pc)
                issues.update({engine: len(slots) for engine, slots in bundle.items()})
                execute(bundle, core)

            with patch.object(machine, "step", step):
                machine.run()
            if (
                len(visited) != len(program.stages)
                or machine.cycle != expected_cycles
                or tuple(issues[e] for e in ENGINES) != expected_issues
            ):
                raise ValueError(f"{label} replay violated the counted path or static stage skeleton")
            for (kind, word), wanted in reads.items():
                actual = machine.mem[word] if kind == "m" else machine.cores[0].scratch[word]
                if wanted != actual:
                    raise ValueError(f"{label} replay changed expected {kind}[{word}] at seed {seed}")
            if any(
                actual != before and i not in program.workspace
                for i, (actual, before) in enumerate(zip(machine.mem, memory, strict=True))
            ):
                raise ValueError(f"{label} replay writes outside the declared workspace")
            rows.append({"machine": label, "seed": seed, "cycles": machine.cycle, "pcs": visited})
    if not rows:
        raise ValueError("expected at least one concrete replay seed")
    return {"layout": layout, "cycles": expected_cycles, "replays": rows}
