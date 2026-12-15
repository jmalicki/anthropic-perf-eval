"""R42 covers exactly the opcodes the constant recipes use.

`verification/rewrites.py::RECIPE_OPCODES` is the opcode set R42 proves the recipe evaluator
equal to the machine for; `scheduler_rs/src/kernel_builder/transform/constant_dag.rs::OPS` is
the set `constant_dag` synthesizes recipes from. An opcode added in Rust without the lemma (or a
lemma opcode the Rust no longer uses) fails here.
"""

import re
from pathlib import Path

from verification.rewrites import RECIPE_OPCODES

ROOT = Path(__file__).resolve().parents[1]
CONSTANT_DAG = ROOT / "scheduler_rs/src/kernel_builder/transform/constant_dag.rs"

# Rust `Opcode` variants as the machine's ALU opcode strings (problem.py `alu`).
MACHINE = {"Add": "+", "Sub": "-", "Mul": "*", "Xor": "^", "And": "&", "Or": "|", "Shl": "<<", "Shr": ">>"}


def rust_recipe_variants() -> list[str]:
    source = CONSTANT_DAG.read_text()
    match = re.search(r"const OPS: \[Opcode; (\d+)\]\s*=\s*\[(.*?)\];", source, re.S)
    assert match, "constant_dag.rs no longer declares `const OPS: [Opcode; N] = [...]`"
    variants = re.findall(r"Opcode::(\w+)", match.group(2))
    assert len(variants) == int(match.group(1))
    return variants


def test_lemma_opcodes_equal_the_recipe_opcodes():
    variants = rust_recipe_variants()
    unknown = [v for v in variants if v not in MACHINE]
    assert not unknown, f"constant_dag::OPS uses {unknown}: extend R42 (RECIPE_OPCODES) and this map"
    assert sorted(MACHINE[v] for v in variants) == sorted(RECIPE_OPCODES)


def test_every_recipe_opcode_has_an_evaluator_arm():
    source = CONSTANT_DAG.read_text()
    body = source[source.index("fn result(self) -> u32") :]
    body = body[: body.index("_ => unreachable!")]
    assert sorted(re.findall(r"Opcode::(\w+) =>", body)) == sorted(rust_recipe_variants())
