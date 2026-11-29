---
name: use-cse-candidates
description: Count redundant pure ops (same opcode and operand values as an earlier op) and XOR pairs that cancel in the SSA program of a scheduler output JSON, with the capacity floor after removing them, and prove the rewritten program equal to the original. Use when asking whether a CSE or XOR-cancellation rewrite has sites in a given emission, whether a later pass already removes a duplication, or whether removing vector ops would move the floor.
---

# CSE and XOR-cancellation candidates

**Script:** `scripts/cse_candidates.py`. Input: scheduler JSONs (`--output-json`). It reads
`ssa_ops`, the program after DCE, so it counts ops that reach the kernel.

## When to use

- Before porting a "share this op" or "these XORs cancel" rewrite: does it have sites in the
  configurations that count, and how many ops go?
- To check that no later pass already removes a duplication (the report says how many of the
  redundant ops have a kernel op).
- To see whether removing those ops moves the capacity floor. On the best kernels loads bind,
  so removed vector ops are usually worth zero cycles of floor.

## How to run

```bash
uv run generate_ssa_kernel.py <flags> --use-greedy --validate -q --output-json sched.json
uv run python -m scripts.cse_candidates sched.json [more.json ...] [--ids] [--markdown] [--json]

# Program-level proof: apply the rewrites to a copy of the SSA program, prove it equal
uv run python -m scripts.cse_candidates sched.json --rewrite rewritten.json [--only cse|xor]
uv run python -m verification.ssa_equivalence sched.json rewritten.json
```

## Reading the output

- **Redundant pure ops**: per site class (opcode, engine, region kind, depth), the ops after
  the first of a value-number class, how many have a kernel op, and their vector-op
  equivalents (a scalar ALU op is 1/8). Proof: `R26-cse-pure-op`. Loads and stores are never
  merged.
- **XOR pairs that cancel**: outer XORs `(x ^ k) ^ (y ^ k)` or `(x ^ B(c)) ^ B(t ^ c)` and
  the inner vector XORs with no other reader. Proof: `R27-xor-pair-cancel`.
- **"the rewrite removes ..."**: the ops missing from the program `--rewrite` produces, and
  the broadcasts it adds. These are exact counts, not estimates per site: an op that stays
  live through a lane alias or another reader is not counted.
- **Capacity floor without them**: `scripts.schedule_report`'s floor for that rewritten
  program, and which engine binds. A floor is for one emission, never a bound on the problem.
- The file written by `--rewrite` is input for `ssa_equivalence` only. Its schedule,
  addresses and lowered ops are those of the original program; do not schedule or report it.

Results for the catalogue's three candidates:
[docs/TRANSFORM_RULE_CATALOGUE.md](../../../docs/TRANSFORM_RULE_CATALOGUE.md), "Candidates
found while reading".
