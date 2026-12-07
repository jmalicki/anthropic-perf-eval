"""Compile and verify packet-address and terminal-pointer forms in the packed family."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from kernel_build_args import args_to_build_kwargs
import problem
from scripts.address_forms_producer import match_sites, materialise
from scripts.inspect_schedule import slot_effects
from scripts.research.dual_header_deep import evaluate
from solver.emission_plan import expand_plan
from upstream.tests import frozen_problem

PLAN = Path("docs/studies/stage1-graded-883-plan.json")
SEEDS = (1, 7, 123, 9241)
LAYOUT_MODES = {7: (frozen_problem, "frozen7"), 8: (problem, "local8")}


def compile_variant(plan, output: Path, label: str, header: int | None, groups: list[int]) -> dict:
    import scheduler_rs

    options = plan["build_options"] | {"deep_pointer_mode": "window" if header else "window-flow"}
    if header:
        _, layout = LAYOUT_MODES[header]
        options["memory_contract"] = f"frame-preserving,layouts={layout}"
    choices = {tuple(site) for site in options.get("packet_address_full_bias_sites", ())}
    choices.update((9, group) for group in groups)
    options["packet_address_full_bias_sites"] = sorted(choices)
    rows = expand_plan(plan, 16, 32, 10)
    ssa = output / f"{label}.ssa.json"

    def build():
        args = args_to_build_kwargs(
            forest_height=10, batch_size=256, emission_plan=rows, output_json=str(ssa), use_git_sha=False, **options
        )
        return scheduler_rs.build_tick_tock_kernel_ssa(
            **(args | {"verbose": False}), _deep_pointer_research_header=header
        )

    build()
    discovery = json.loads(ssa.read_bytes())
    encoding = plan["incumbent"]["address_encoding"]
    forms = {
        str(site["address"]): encoding[site["region"]["group"]]
        for site in match_sites(discovery)
        if site["region"]["round"] == 3
    }
    if len(forms) != 32:
        raise ValueError("all 32 original R3 address sites must be present")
    options.update(materialise(forms, discovery))
    code, stats = build()
    if stats["budget_exceeded"] or stats["relaxed_scratch"] or stats["execution_contract"] != "graded":
        raise ValueError(f"{label} is not a legal graded schedule")
    sampled = {
        h: [evaluate(code, model, seed) for seed in SEEDS]
        for h, (model, _) in LAYOUT_MODES.items()
        if header in (None, h)
    }
    tape = dict(instrs=code, values_only=True, forest_height=10, batch_size=256, rounds=16)
    issues = Counter(engine for bundle in code for engine, slots in bundle.items() for _ in slots)
    (output / f"{label}.kernel.json").write_text(json.dumps(tape, separators=(",", ":")))
    return {
        "label": label,
        "header": header,
        "r9_full_bias_groups": groups,
        "cycles": sampled,
        "issues": dict(sorted(issues.items())),
        "arithmetic_lanes": issues["alu"] + 8 * issues["valu"],
        "peak_scratch": stats["peak_live"],
        "ordered_instruction_sha256": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
    }


def dispatch_prefix(seven, eight, condition, literal):
    # Share identical bundles until the first different operand or issue.
    size = next(
        (tick for tick, (a, b) in enumerate(zip(seven, eight)) if list(a.items()) != list(b.items())),
        min(len(seven), len(eight)),
    )
    shared = seven[:size]
    if size >= 2 and len(shared[1].get("alu", ())) < problem.SLOT_LIMITS["alu"]:
        # Zero-initialized scratch makes a first-bundle VLOAD read memory
        # at zero. The equal-operand comparison produces a uniform one.
        address = next((slot[1] + 4 for slot in shared[0].get("load", ()) if slot[0] == "vload"), None)
        one = next((d for op, d, *src in shared[0].get("valu", ()) if op == "==" and src[0] == src[1]), None)
        if address is not None and one is not None:
            alu = shared[1].get("alu", []) + [["&", condition, address, one]]
            shared[1] = shared[1] | {"alu": alu}
            return shared, size
    return [
        {"load": [["const", condition, 4], ["const", literal, 7]]},
        {"load": [["load", condition, condition]]},
        {"alu": [["==", condition, condition, literal]]},
    ], 0


def dispatch(output: Path, quota: int) -> dict:
    """Clone only the two contracted arms and charge the executed entry and exit."""
    arms = {h: json.loads((output / f"{h}-full{quota}.kernel.json").read_bytes()) for h in LAYOUT_MODES}
    seven, eight = (arms[h]["instrs"] for h in LAYOUT_MODES)
    condition, literal = problem.SCRATCH_SIZE - 2, problem.SCRATCH_SIZE - 1
    for tape in (seven, eight):
        for bundle in tape:
            for engine, slots in bundle.items():
                for slot in slots:
                    if engine == "flow" and slot[0] in {
                        "pause",
                        "halt",
                        "jump",
                        "jump_indirect",
                        "cond_jump",
                        "cond_jump_rel",
                    }:
                        raise ValueError("dispatch requires straight-line arms")
                    writes, reads = slot_effects(engine, slot)
                    if any(base <= literal and condition < base + width for base, width in writes + reads):
                        raise ValueError("dispatch guard would overlap arm scratch")
    guard, shared = dispatch_prefix(seven, eight, condition, literal)
    seven, eight = seven[shared:], eight[shared:]
    needs_exit_bundle = not eight or bool(eight[-1].get("flow"))
    seven_start = len(guard) + 1 + len(eight) + needs_exit_bundle
    end = seven_start + len(seven)
    guard.append({"flow": [["cond_jump", condition, seven_start]]})
    exit_eight = {"flow": [["jump", end]]}
    if needs_exit_bundle:
        eight.append(exit_eight)
    else:
        eight[-1] = eight[-1] | exit_eight
    code = guard + eight + seven
    (output / f"dual-full{quota}.kernel.json").write_text(json.dumps(arms[7] | {"instrs": code}, separators=(",", ":")))
    charges = {}
    for header, (model, _) in LAYOUT_MODES.items():
        executed = guard + (seven if header == 7 else eight)
        charges[header] = {
            "cycles": [evaluate(code, model, seed) for seed in SEEDS],
            "issues": dict(
                sorted(
                    Counter(engine for bundle in executed for engine, slots in bundle.items() for _ in slots).items()
                )
            ),
        }
    return {
        "label": f"dual-full{quota}",
        "shared_prefix_bundles": shared,
        "static_bundles": len(code),
        "executed": charges,
    }


def compile_sweep(args) -> None:
    args.output.mkdir(parents=True)
    plan = json.loads(args.plan.read_bytes())
    results = []
    for header in args.headers:
        for quota in args.quotas:
            label = f"{header or 'portable'}-full{quota}"
            result = compile_variant(plan, args.output, label, header or None, list(range(quota)))
            results.append(result)
            print(json.dumps(result), flush=True)
    if args.dispatch:
        for quota in args.quotas:
            result = dispatch(args.output, quota)
            results.append(result)
            print(json.dumps(result), flush=True)
    (args.output / "report.json").write_text(json.dumps(results, indent=2) + "\n")


def verify_variant(output: Path, label: str) -> dict:
    from verification.kernel_dataflow import _check, _WrittenMemory
    from verification.memory_alias import AliasTerms
    from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, _temporal_program

    class ParityTerms(NormTerms):
        def _binop(self, op: str, a: int, b: int) -> int:
            if op == "&":
                for word, mask in ((a, b), (b, a)):
                    if self.const_value(mask) == 1 and self.defs[word][0] == "xor":
                        constant, atoms = self._xor_parts(word)
                        if constant:
                            low_bit = super()._binop("&", self.xor(sorted(atoms)), mask)
                            # An odd XOR constant complements bit zero. Normalize
                            # 1 - bit as an affine term for the pointer FMA.
                            return self.linear(1, [(low_bit, -1)]) if constant & 1 else low_bit
            return super()._binop(op, a, b)

    control = "portable-full0"
    schedules = [json.loads((output / f"{name}.ssa.json").read_bytes()) for name in (control, label)]
    codes = [json.loads((output / f"{name}.kernel.json").read_bytes())["instrs"] for name in (control, label)]
    layout_label = label.split("-", 1)[0]
    headers = tuple(LAYOUT_MODES) if layout_label == "portable" else (int(layout_label),)
    verified = {}
    for header in headers:
        layout = Layout.from_params(16, 256, 10, upstream=header == 7)
        for code, schedule in zip(codes, schedules, strict=True):
            terms = AliasTerms()
            memory_header = layout.image[:header]
            proof = _check(
                code, schedule, terms, _WrittenMemory(terms, memory_header), _WrittenMemory(terms, memory_header)
            )
            if not proof.ok or proof.unproven_bool_conds:
                raise ValueError(f"{header}-word machine-to-SSA proof failed: {proof}")
        normal = ParityTerms(layout, layout.sample_images(4, 0), temporal_memory=True)
        memories = []
        for name, schedule in zip((control, label), schedules, strict=True):
            memory = _TemporalMemory(normal)
            normal.program = name
            _temporal_program(schedule, normal, name, memory)
            memories.append(memory.words)
        if normal.traps or memories[0] != memories[1]:
            raise ValueError(f"{header}-word normalized temporal proof failed")
        verified[header] = {"equal_written_words": len(memories[0]), "potential_traps": len(normal.traps)}
    return {"label": label, "equivalent_to": control, "layouts": verified}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan", type=Path, default=PLAN)
    parser.add_argument("--headers", type=int, choices=(0, 7, 8), nargs="+", default=(0, 7, 8))
    parser.add_argument("--quotas", type=int, choices=range(33), nargs="+", default=(0, 8, 12, 16, 32))
    parser.add_argument("--dispatch", action="store_true", help="add a guarded tape pairing each 7/8 arm")
    parser.add_argument("--prove", nargs="+", metavar="LABEL", help="verify existing arms against portable-full0")
    args = parser.parse_args()
    if args.prove:
        for label in args.prove:
            print(json.dumps(verify_variant(args.output, label)), flush=True)
        return
    if args.dispatch and not {7, 8} <= set(args.headers):
        parser.error("--dispatch needs both header 7 and header 8")
    compile_sweep(args)


if __name__ == "__main__":
    main()
