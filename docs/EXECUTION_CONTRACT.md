# Execution contract

A kernel's number is only meaningful together with the contract it was built and checked under. The contract has four orthogonal fields. Three existed before; the memory contract is new.

| Field | Values | Default | Where it lives |
|---|---|---|---|
| Observed outputs | `values` (`--values-only`), `values+indices` (`--full-output`) | values | `values_only` in run_options and the saved kernel |
| Pause behaviour | `per-yield-wrapped`, `per-yield`, `graded` (`--execution-contract`, `--no-pause`) | per-yield-wrapped | `execution_contract`, `pause_ops`, `pause_bundles` in run_options |
| Header layout | `frozen7` (upstream image, 7 words), `local8` (`problem.py`, 8 words), both | both | `memory_contract.layouts` |
| **Memory contract** | per region `preserved` / `may-overwrite`; presets `frame-preserving`, `graded` (`--memory-contract`) | frame-preserving | `memory_contract` in run_options; in the saved kernel when not the default |

The headline result is still the graded harness (`./scripts/check_upstream.sh --strict`: frozen7, no pause, output values only). The memory contract states, per result, whether input memory was also left intact.

## What existed

- `execution_contract` (`scheduler_rs/src/python.rs`, `kernel_build_args.py`): pause observability only. Its value `graded` means "no pause", not anything about memory.
- `values_only`: which outputs validation compares. Recorded in the saved kernel; `--validate-only` uses it unless a flag overrides.
- Header layout: implicit. Native kernels read every pointer from the header and run on both layouts; `solver/count_bounds/replay.py` (H2) and `sampled_benchmark_cycles` run frozen7, `validate_kernel` runs local8. Public donors hard-code frozen7 addresses and fault on local8.
- Frame checks: per study, not per build. `solver/count_bounds/fragment_memory.FragmentMemory` (docs/research/fragment-memory-contract.md) gives fragments `writes` / `borrowed` / `disposable` regions; `scripts/research/public_8*_frame.py`, `frozen_frame_envelope.py` and `frame_*.py` wrap donors in the strong frame and prove it. The generator's validator compared only the outputs: nothing stopped a native build from changing the header or tree.
- Emission: `MemLocation` / `MemRegion` (`scheduler_rs/src/types.rs`) on every load and store, used for memory edges. Native emitters keep the frame by construction: the tree packet lease saves and restores its band (`packet_setup.rs`), `encoded_gather_in_place` restores the protected tree, the route and bank transforms use "restored output slices".

## Memory contract

### Regions

Resolved from the entry image's own header words, so the same names cover both layouts.

| Region | Words | Notes |
|---|---|---|
| `header` | `[0, forest_values_p)` | 7 words (frozen7) or 8 (local8) |
| `tree` | `n_nodes` words at `forest_values_p` | forest values |
| `indices` | `batch_size` words at `inp_indices_p` | input indices; an output under `--full-output` |
| `values` | `batch_size` words at `inp_values_p` | the output; always writable, not a field |
| `extra_room` | every word after the values | the problem's workspace (`extra_room_p` in local8) |

### Modes

- `preserved`: the region's final memory equals its entry memory. Stores into it are allowed if the entry value is back at exit on every path (a borrow: the tree packet lease, the framed 888's header backups). This is a final-memory property, so "overwritten" means "final memory differs", not "ever written".
- `may-overwrite`: the region's final contents are unconstrained.
- `values` is the output, so its only rule is the output check; stores before the final store (records, leases) are always allowed. Under `--full-output` the index array is an output too and is compared with the reference whatever its field says.

"Input" is the entry image. When a later round reads a word an earlier store of the same kernel changed, it reads the kernel's own data, not input; the contract constrains only what is left at exit. Pointers are resolved once from the entry header, as in `FragmentMemory`.

### Presets

| Preset | header | tree | indices | extra_room | Meaning |
|---|---|---|---|---|---|
| `frame-preserving` (default) | preserved | preserved | may-overwrite | may-overwrite | What native kernels rely on: header and tree intact (restored borrows allowed); the index array is unobserved under values-only (packet records live there) and the extra room is workspace |
| `graded` | may-overwrite | may-overwrite | may-overwrite | may-overwrite | Exactly what the upstream harness observes: the output values |

Overrides: `--memory-contract frame-preserving,tree=may-overwrite`, `--memory-contract graded,layouts=frozen7`, `--memory-contract frame-preserving,indices=preserved` (stricter than any native kernel needs). A plan can carry `"memory_contract"` (top level or in `build_options`); an explicit flag wins.

## Enforced vs recorded

| What | Status |
|---|---|
| Contract travels CLI → `kernel_build_args` → scheduler JSON `run_options.memory_contract` → saved kernel → `--validate-only` | recorded (legacy files and plans without it read as frame-preserving) |
| `--validate` / `--validate-only`: the kernel runs on every layout of the contract, on the validation seed and 9241; outputs compared with `reference_kernel2`; every preserved region's final memory compared with the entry; prints changed / ever-written words per region and the presets satisfied | **enforced** (exit 1 on violation). Sampled: the executed paths of those inputs, not every input |
| `check_upstream.sh` | unchanged verdict; adds an informational "Memory frame" line (frame-preserving on frozen7 or not) |
| `scripts/memory_contract_report.py --kernel K [--contract S] [--layouts L] [--enforce]` | the same check on any tape, including donors |
| Emission (Stage 1): a store whose `MemLocation` region the contract preserves and that is not a save/restore borrow is rejected with an error naming the region and the contract | second PR (Rust), see below |

Restore "on every path" is checked by final memory on the sampled executions. For straight-line kernels that is every path of those inputs. For kernels with jumps the all-path proof is CFG dataflow replay's job (W9, #247), not this check.

## API

Python (`solver/memory_contract.py`):

```python
from solver.memory_contract import MemoryContract, ContractViolation
c = MemoryContract.parse(spec)          # None, preset, "preset,region=mode,...", or the to_json() dict
c.may_write("tree")                     # -> bool
c.require_write("tree", what="D7 records over the tree")   # raises ContractViolation naming region and contract
MemoryContract.from_record(saved_kernel_or_run_options)    # absent -> frame-preserving
```

Rust (second PR, same names): `kernel_builder::memory_contract::{MemoryContract, ContractRegion}`, `spec.memory_contract.may_write(ContractRegion::Tree)`; the binding takes `memory_contract` (the `to_json()` string). A variant that overwrites input is guarded by `may_write`, not its own flag.

## Measured (2026-12-01)

`scripts/memory_contract_report.py`, two seeds; words changed at exit / ever written.

| Kernel | Layouts | header | tree | indices | extra_room | Satisfies |
|---|---|---|---|---|---|---|
| native 897 witness (docs/research/897-witness) | frozen7, local8 | 0 / 0 | 0 / 0 | 248 / 248 | 0 / 0 | frame-preserving, graded |
| public 880 | frozen7 (faults on local8) | 7 / 7 | 249 / 249 | 32 / 32 | 0 / 0 | graded |
| public 864 | frozen7 | 7 / 7 | 511 / 511 | 8 / 8 | 0 / 0 | graded |
| public 865 | frozen7 | 1 / 1 | 511 / 511 | 32 / 32 | 0 / 0 | graded |
| public 861 | frozen7 | 7 / 7 | 511 / 511 | 162 / 168 | 0 / 0 | graded |

The native witness writes the index array (packet records in consumed index memory, values-only) and nothing else outside the output: it relies on `indices = may-overwrite` and would fail `frame-preserving,indices=preserved`. No public donor uses the extra room; all four overwrite the header and the tree. Framing them costs 880→888, 864→903, 861→912 (docs/research/public-*-frozen-frame.md).
