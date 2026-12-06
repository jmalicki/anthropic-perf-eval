"""Solve for affine address origins on typed SSA before scheduling or scratch allocation."""

import re
from dataclasses import dataclass
from math import isfinite
from typing import Any

from ortools.sat.python import cp_model

from problem import VLEN


@dataclass(frozen=True)
class Word:
    constant: int | None
    shift: int


def signed(x):
    modulus = 2**32
    return (x + modulus // 2) % modulus - modulus // 2


def typed_words(reg, vector, lanes):
    if not vector:
        return (reg,)
    # A vector with no explicit scalar aliases still has distinct virtual words.
    return tuple(lanes.get(str(reg), [(reg, i) for i in range(VLEN)]))


def instruction_words(op, lanes):
    src = [
        typed_words(arg["VReg"]["id"], arg["VReg"]["width"] == "vector", lanes)
        for arg in op["srcs"]
        if "VReg" in arg
    ]
    name = op.get("dest")
    dst = (
        typed_words(int(name[1:].split("_")[0]), name.endswith("_v"), lanes)
        if name
        else ()
    )
    return dst, src


def narrow_ssa(
    ops: list[dict[str, Any]],
    lanes,
    safe_windows,
    mode="open",
    budget=2,
    *,
    certificate=False,
    auxiliary_uses=(),
):
    """Rewrite a closed, well-formed SSA program. safe_windows certifies the entire original read.

    Supply the complete auxiliary-use inventory (empty for constructed programs
    without hidden reads). Keep-live and cached-delta operands retain their
    values. Trace observations require a separate intermediate-state contract.
    """
    if not isfinite(budget) or budget <= 0:
        raise ValueError("expected a positive deterministic budget")
    if len({op["id"] for op in ops}) != len(ops):
        raise ValueError("duplicate SSA operation identity")
    if mode not in ("original", "all", "open"):
        raise ValueError("unknown narrowing mode")
    if any(op.get("trace_id") is not None or op.get("keep_live") for op in ops):
        raise ValueError(
            "explicit intermediate observations require a separate contract"
        )
    # Only the structured, straight-line load/store IR is supported. Additional
    # effects (control transfers, offset loads, external calls) need their own rules.
    valid = {
        "load": ("const", "const_choice", "vload", "load"),
        "store": ("store", "vstore"),
        "flow": (
            "select",
            "select_choice",
            "demanded_packet_select",
            "vselect",
            "add_imm",
        ),
    }
    for op in ops:
        if op["engine"] not in ("alu", "valu", *valid) or (
            op["engine"] in valid and op["opcode"] not in valid[op["engine"]]
        ):
            raise ValueError("unsupported effects")
        if op["engine"] != "store" and not op["dest"]:
            raise ValueError("expected a single SSA result")
    statements = [(op, *instruction_words(op, lanes)) for op in ops]
    definitions = {}
    for position, (_, dst, _) in enumerate(statements):
        for word in dst:
            if word in definitions:
                raise ValueError("overlapping SSA definitions")
            definitions[word] = position
    for position, (_, _, inputs) in enumerate(statements):
        if any(
            definitions.get(word, -1) >= position
            for operand in inputs
            for word in operand
        ):
            raise ValueError("SSA operand is used before definition")
    readers = {w for _, _, src in statements for arg in src for w in arg}
    positions = {op["id"]: i for i, op in enumerate(ops)}
    auxiliary_words = set()
    seen = set()
    for use in auxiliary_uses:
        if (
            not isinstance(use, dict)
            or set(use) != {"op", "reads", "observed"}
            or type(use["op"]) is not int
            or use["op"] not in positions
            or use["op"] in seen
            or not isinstance(use["reads"], list)
            or type(use["observed"]) is not bool
        ):
            raise ValueError("malformed auxiliary SSA use")
        if use["observed"]:
            raise ValueError(
                "intermediate trace observations require a separate contract"
            )
        seen.add(use["op"])
        for name in use["reads"]:
            match = (
                re.fullmatch(r"v(0|[1-9][0-9]*)_([sv])", name)
                if isinstance(name, str)
                else None
            )
            if match is None:
                raise ValueError("malformed auxiliary SSA register")
            words = typed_words(int(match[1]), match[2] == "v", lanes)
            if any(
                (word not in definitions and word != 0)
                or definitions.get(word, -1) >= positions[use["op"]]
                for word in words
            ):
                raise ValueError("auxiliary SSA operand has no preceding definition")
            auxiliary_words.update(words)
    readers.update(auxiliary_words)
    fma_inputs = {ref for op in ops for ref in op.get("fma_only_deps", ())}
    readers.update(
        word for op, dst, _ in statements if op["id"] in fma_inputs for word in dst
    )
    protected = set()
    # Keep vectors with no existing scalar definition for the surviving lane.
    for op in ops:
        if op["opcode"] == "vload" and op["dest"][1:].split("_")[0] not in lanes:
            protected.add(op["id"])
    model = cp_model.CpModel()
    offsets = [0]
    literals = {}
    choices = {}
    state = {}
    fixed_shifts = set()
    expressions = {}

    def variable():
        offsets.append(model.new_int_var(-(2**31), 2**31 - 1, "displacement"))
        return len(offsets) - 1

    def require_shift_zero(x):
        if x and x not in fixed_shifts:
            model.add(offsets[x] == 0)
            fixed_shifts.add(x)

    def combine(a, b, coefficient):
        # Return the modeled displacement of coefficient*a+b.
        if not a or not coefficient:
            return b
        if coefficient == 1 and not b:
            return a
        formula = (a, b, coefficient)
        if formula not in expressions:
            if abs(coefficient) > 65536:
                # Split large word coefficients so CP-SAT's signed 64-bit
                # constraint activity remains representable over every domain.
                high, low = divmod(coefficient, 65536)
                upper = combine(a, 0, high)
                lower = combine(a, b, low)
                dest = combine(upper, lower, 65536)
            else:
                dest = variable()
                radius = (abs(coefficient) + 1) // 2 + 1
                carry = model.new_int_var(-radius, radius, "word_wrap")
                model.add(
                    offsets[dest] + 2**32 * carry
                    == coefficient * offsets[a] + offsets[b]
                )
            expressions[formula] = dest
        return expressions[formula]

    def get(word):
        return state.get(word, Word(None, 0))

    for op, dst, src in statements:
        ref, code, engine = op["id"], op["opcode"], op["engine"]
        if engine == "store":
            for operand in src:
                for word in operand:
                    require_shift_zero(get(word).shift)
            continue
        width = len(dst)
        if code in ("const", "const_choice", "add_imm"):
            prior = get(src[0][0]) if code == "add_imm" else Word(0, 0)
            delta = variable()
            literals[ref] = delta, prior.shift
            value = (
                None
                if prior.constant is None
                else signed(prior.constant + op["srcs"][-1]["Imm"])
            )
            state[dst[0]] = Word(value, delta)
            continue
        if engine == "load":
            [(word,)] = src
            shift = get(word).shift
            mask = sum(1 << i for i, word in enumerate(dst) if word in readers)
            if (
                code == "vload"
                and mask.bit_count() == 1
                and ref in safe_windows
                and ref not in protected
            ):
                lane = mask.bit_length() - 1
                selected = model.new_bool_var("narrow")
                model.add(offsets[shift] == lane * selected)
                if mode != "open":
                    model.add(selected == int(mode == "all"))
                choices[ref] = selected, lane
            else:
                require_shift_zero(shift)
            state.update((word, Word(None, 0)) for word in dst)
            continue
        for lane in range(width):
            operands = [get(arg[lane if len(arg) > 1 else 0]) for arg in src]
            values = [w.constant for w in operands]
            shifts = [w.shift for w in operands]
            val, shift = None, 0
            if code == "vbroadcast":
                val, shift = values[0], shifts[0]
            elif code in ("vselect", "select", "select_choice"):
                require_shift_zero(shifts[0])
                a, b = shifts[1:]
                if code == "select_choice":
                    # A one-operation FMA with no cached delta relies on the
                    # false arm being zero. An opaque encoding can also have
                    # implicit operands that the exported source list omits.
                    shape = (
                        op.get("select_fma_vector_ops"),
                        op.get("select_fma_slot_offset"),
                    )
                    # A cached delta may alias an explicit arm, so the
                    # (1, 0) form cannot establish its hidden identity.
                    if shape != (2, 1):
                        require_shift_zero(b)
                if a != b:
                    model.add(offsets[a] == offsets[b])
                shift = a
                if values[1] == values[2]:
                    val = values[1]
            elif code in ("+", "-"):
                coefficient = 1 if code == "+" else -1
                shift = combine(shifts[1], shifts[0], coefficient)
                if None not in values:
                    val = signed(values[0] + coefficient * values[1])
            elif code in ("multiply_add", "*") and any(
                x is not None for x in values[:2]
            ):
                fixed = 1 if values[1] is not None else 0
                coeff = values[fixed]
                require_shift_zero(shifts[fixed])
                shift = combine(
                    shifts[1 - fixed], shifts[2] if len(shifts) == 3 else 0, coeff
                )
                if None not in values:
                    val = signed(
                        values[0] * values[1] + (values[2] if len(values) == 3 else 0)
                    )
            else:
                # A scalar unknown operation can read a complete vector. Keep
                # every operand unchanged for all opaque instructions.
                for arg in src:
                    for word in arg:
                        require_shift_zero(get(word).shift)
                if code == "==" and src[0] == src[1]:
                    val = 1
                elif code == "<<" and None not in values:
                    val = signed(values[0] << values[1]) if 0 <= values[1] < 32 else 0
            state[dst[lane]] = Word(val, shift)
    # Precomputed select deltas are implicit operands of the FMA encoding.
    # Translating both arms by the same word leaves their difference invariant.
    # Preserve any extra, encoding-only producer read by this implementation.
    for op, dst, _ in statements:
        if op["id"] in fma_inputs:
            for word in dst:
                require_shift_zero(get(word).shift)
    for word in sorted(auxiliary_words, key=str):
        require_shift_zero(get(word).shift)
    edits = {}
    for ref, (a, b) in literals.items():
        edit = model.new_bool_var("literal_edit")
        model.add(offsets[a] == offsets[b]).only_enforce_if(edit.negated())
        model.add(offsets[a] != offsets[b]).only_enforce_if(edit)
        edits[ref] = edit
    model.maximize(
        (len(edits) + 1) * sum(v for v, _ in choices.values()) - sum(edits.values())
    )
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    receipt = {
        "status": solver.status_name(status),
        "deterministic": round(solver.response_proto.deterministic_time, 12),
        "eligible_loads": len(choices),
        "objective_bound": solver.best_objective_bound,
    }
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, receipt
    shifted = {
        op["id"]
        for op, dst, _ in statements
        if any(solver.value(offsets[get(w).shift]) for w in dst)
    }
    # Derived vector recipes name their operands by original constant value.
    # A displacement can invalidate both an edited broadcast's own recipe
    # and recipes of other vectors that relied on the old provider.
    changed_constants = {
        get(dst[0]).constant
        for op, dst, _ in statements
        if op["opcode"] == "vbroadcast" and op["id"] in shifted
    }
    rewritten = []
    retained_groups = dict(lanes)
    replacements = []
    selected = []
    for op in ops:
        ref = op["id"]
        updated: dict[str, Any] = dict(op)
        if ref in choices:
            flag, lane = choices[ref]
            if solver.value(flag):
                vector = op["dest"][1:].split("_")[0]
                reg = retained_groups.pop(vector)[lane]
                updated.update(opcode="load", dest=f"v{reg}_s")
                selected.append([ref, lane])
        if ref in literals:
            dest_shift, source_shift = literals[ref]
            change = solver.value(offsets[dest_shift]) - solver.value(
                offsets[source_shift]
            )
            if change:
                old = op["srcs"][-1]["Imm"]
                new = signed(old + change)
                replacements.append([ref, old, new])
                updated["srcs"] = [*op["srcs"][:-1], {"Imm": new}]
        if op.get("const_encodings"):
            encodings = [
                e
                for e in op["const_encodings"]
                if e["enc"] in ("load", "add_imm")
                or (
                    ref not in shifted
                    and not shifted.intersection(e.get("producers", ()))
                )
            ]
            if encodings != op["const_encodings"]:
                updated.update(
                    const_encodings=encodings,
                    const_alu_derivable=any(e["enc"] == "alu" for e in encodings),
                )
        elif shifted and op.get("const_alu_derivable"):
            # Legacy exports record no operands for this low-cost encoding.
            # We cannot establish that its value and providers still match.
            updated["const_alu_derivable"] = False
        if changed_constants and op.get("vector_const_alternatives"):
            encodings = []
            for e in op["vector_const_alternatives"]:
                if (
                    e["enc"] == "broadcast"
                    or ref not in shifted
                    and (
                        e["enc"] == "ones"
                        or (
                            e["enc"] == "derive"
                            and None not in changed_constants
                            and all(
                                signed(v) not in changed_constants
                                for v in e["operands"]
                            )
                        )
                    )
                ):
                    encodings.append(e)
            if not encodings:
                raise ValueError("no valid broadcast encoding after translation")
            updated["vector_const_alternatives"] = encodings
        rewritten.append(updated)
    receipt.update(
        selected=selected, literals=replacements, objective=solver.objective_value
    )
    if certificate:
        receipt["displacements"] = [
            [
                op["id"],
                [solver.value(offsets[get(word).shift]) & 0xFFFFFFFF for word in dst],
            ]
            for op, dst, _ in statements
            if dst
        ]
    return (rewritten, retained_groups), receipt
