# Share scalar addresses through immediate-form lowering

The late `address-cse` pass now tracks addresses through scalar FLOW `add_imm` as well as register ALU addition. For example, a pointer computed as `indices + (batch + 2)` can also supply a later access through `values + 2`. The existing code establishes the relationship between the entry-header bases, checks both producers for unmatched faulting ancestors and preserves the original memory effects. The new address fact uses the same 32-bit wraparound as the machine. An intervening write that may change the header invalidates a later reload. Only the late pass uses the new address facts. The existing bank admission test still refuses an unrestored sink. The native tests exercise both encodings as the retained value and cover both header sizes.

## Full compiler programs

Each pair uses the ordinary greedy compiler with the same input options. The reuse arm appends `address-cse`. The protected compact control and the relocated controls have separate contracts. The latter allow the leased Indices memory and the 384-word D7 Tree band to change. Physical-to-SSA dataflow and the contractual output comparisons pass on both header ABIs for seeds 123 and 9241. [Full receipts and kernel hashes](full.json)

| Input | Cycles | Arithmetic lanes | LOAD | FLOW | Removed pointer definitions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Protected compact | 885 → 885 | 52,737 → 52,707 | 1,656 → 1,656 | 850 → 850 | 30 |
| Relocated compact | 887 → 884 | 52,739 → 52,691 | 1,707 → 1,658 | 850 → 850 | 48 |
| Four-start register, eight groups | 892 → 890 | 53,025 → 52,978 | 1,702 → 1,667 | 859 → 859 | 48 |
| Four-start bank, eight groups | 1,051 → 1,051 | 52,953 → 52,906 | 1,726 → 1,698 | 858 → 844 | 56 |

The reused addresses include bank and input-setup addresses. The bank pass eliminates 47 ALU and nine FLOW address definitions before scheduling. Its lowered tape frees 28 LOAD and 14 FLOW issues because the changed schedule also affects constant materialization and VALU lane splitting. The number of bank, packet, and raw tree gathers stays fixed. Peak live scratch on the protected compact arm grows from 1,221 to 1,243 words. These full measurements are greedy incumbents.

## Small exact schedule controls

A separate fixed-instruction CP-SAT fixture has two observable loads from one bank word and two disjoint output stores. Runtime bases and output pointers are live in scratch. The original uses either a direct immediate add or a chain of three immediate adds to re-derive the second pointer. The reuse arm gives both loads the same authenticated pointer. Original, forced reuse, and open take **3 / 3 / 3** with the direct add and **5 / 3 / 3** with the chain. The open solver picks the original in the first case and reuse in the second. All bounds close with one worker and a budget of 0.25 deterministic units, and each schedule passes complete-memory replay on both ABIs for seeds 123 and 9241. The production native pass uses compile-time reuse when requested. [Reduced model](reduced.py) · [Solver receipts](reduced.json)

## Reproduction

Run the small fixture from this repository root with the project's Python environment and a fresh output path.

```sh
PYTHONPATH=. python -m scripts.build_slot run --slot S --who immediate-address-cse \
  --purpose 'Check reduced pointer reuse choices' --minutes 3 -- \
  python docs/research/immediate-address-cse/reduced.py "$out/reduced.json"
```

For the full inputs use the compiler study source `00bc2604fa083d2e82edbc659684d50b77394915` from `research/compact-four-r7`. It contains the actual compact and four-start ordinary-input drivers. Build both the original source and the same source with the two-file compiler change in this PR. Run the corresponding native extension through `PYTHONPATH` from the study checkout. The optional wrapper preserves each driver's own dataflow and physical validation.

```sh
python "$tools/compile.py" original docs/research/compact-child-record/build.py "$out/compact-original" --direct
python "$tools/compile.py" reuse docs/research/compact-child-record/build.py "$out/compact-reuse" --direct
python "$tools/compile.py" reuse docs/research/compact-four-cursors/full.py mutable-relocate 0 "$out/relocate-reuse"
python "$tools/compile.py" reuse docs/research/compact-four-cursors/full.py mutable-reg 8 "$out/register-reuse"
python "$tools/compile.py" reuse docs/research/compact-four-cursors/full.py bank-mutable 8 "$out/bank-reuse"
```

Use `original` with the original extension to check the corresponding relocated, register, and bank controls.
