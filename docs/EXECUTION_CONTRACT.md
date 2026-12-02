# Execution contract

A kernel's number is only meaningful together with the contract it was built and checked under. The memory contract is a problem-independent mechanism: a *problem instance* declares its memory regions, a *contract* gives each region a rule, and the validator, the write-permission API and the emission check work on any instance. This benchmark is one instance (`solver/memory_contract/benchmark.py`); a second, toy instance lives in `tests/test_memory_contract.py`.

The headline result is still the graded harness (`./scripts/check_upstream.sh --strict`: 7-word image, no pause, output values only). The memory contract states, per result, what else was left intact.

## What existed

- `execution_contract` (`scheduler_rs/src/python.rs`, `kernel_build_args.py`): pause observability only. Its value `graded` means "no pause", not anything about memory.
- `values_only`: which outputs validation compares. Recorded in the saved kernel; `--validate-only` uses it unless a flag overrides.
- Header layout: implicit. Native kernels read every pointer from the header and run on both layouts; public donors hard-code 7-word addresses and fault on the 8-word one.
- Frame checks per study, not per build: `FragmentMemory` (docs/research/fragment-memory-contract.md), `scripts/research/public_8*_frame.py`, `frozen_frame_envelope.py`, `frame_*.py`. The generator's validator compared outputs only.
- Emission: `MemLocation` / `MemRegion` (`scheduler_rs/src/types.rs`) on every load and store, for memory edges. Native emitters keep the frame by construction (tree packet lease saves and restores its band; `encoded_gather_in_place` restores the tree by an XOR involution; route and bank transforms use restored output slices).

## Generic layer (`solver/memory_contract/__init__.py`)

A problem instance (`ProblemInstance`, registered with `register`) declares:

| Declaration | Meaning |
|---|---|
| `regions`: `RegionDecl(name, input, output, conditional_output)` | Named regions. `input`: entry contents are problem input (readable initially). `output`: how the region is observed at exit (`None`: not observed); an output is always `must-equal` unless declared `conditional_output` (observed only under some output contracts) |
| `ranges(layout, entry)` | Each region's address range in an entry image; may depend on layout and header words (symbolic in the layout parameters) |
| `layouts` | Memory layouts the problem is posed in |
| `presets` | Named rule sets, one rule per region |
| `entry`, `reference`, `execute` | Sample input image, reference final memory, run a kernel (final memory and the addresses ever stored to) |
| `preconditions` | Facts about the input the instance's generators assume (named, see below) |

A contract (`MemoryContract`) gives every region a rule:

| Attribute | Values |
|---|---|
| `final` | `preserved` (final contents equal entry contents), `may-overwrite`, `must-equal` (equal the reference; only for regions declared as outputs) |
| `restore_allowed` | Under `preserved`: may the kernel store into the region if the entry value is back at exit on every path (a borrow)? Default yes |

plus `layouts` (where it must hold), `observation` (when memory is observed: `final`, or `final+yields` with pause points; scratch is always private) and declared `preconditions` (checked, see Preconditions). Records name their `problem`; a record without one, or no record, is the default instance's default preset. An unknown problem, preset, region, mode, flag or record key, or a non-boolean `restore_allowed`, is an error: a typo never weakens or silently changes a contract.

"Overwritten" means the final memory differs from the entry. "Input" is the entry image; when a later step reads a word the kernel itself stored, it reads kernel data, and the contract constrains only what is left at exit (and, with `restore_allowed: false`, whether the region is stored to at all). Pointers are resolved once from the entry image, as in `FragmentMemory`.

Problem-independent API: `MemoryContract.parse(spec, problem=None)`, `may_write(region)` (may it be left changed), `may_borrow(region)` (may it be stored to at all), `require_write(region, what=...)` (raises `ContractViolation` naming the region and the contract), `run_and_check(instrs, contract, shape=...)`, `format_effects`. None of them names a region.

## This benchmark's instance (`solver/memory_contract/benchmark.py`)

Problem `tree-hash`, layouts `frozen7` (upstream image, 7-word header) and `local8` (`problem.py`, 8 words). Regions are resolved from the entry header words, so the names cover both layouts.

| Region | Words | Input | Output |
|---|---|---|---|
| `header` | `[0, forest_values_p)` | yes | no |
| `tree` | `n_nodes` at `forest_values_p` | yes | no |
| `indices` | `batch_size` at `inp_indices_p` | yes | final indices (`--full-output` only) |
| `values` | `batch_size` at `inp_values_p` | yes | final values |
| `extra_room` | every word after the values; **local8 only**: upstream's `build_mem_image` assigns `mem[inp_values_p:] = values`, which truncates the frozen7 image at the end of the values (2,566 words at the benchmark size) | no | no |

| Preset | header | tree | indices | values | extra_room |
|---|---|---|---|---|---|
| `frame-preserving` (default) | preserved | preserved | may-overwrite | must-equal | may-overwrite |
| `graded` | may-overwrite | may-overwrite | may-overwrite | must-equal | may-overwrite |

A region can have no words on some layout (`ProblemInstance.region_exists`). On a contract whose layouts include one where it is empty, the region is never writable (`may_write`, `may_borrow` are false, `require_write` names the layout), the record lists it under `absent_regions`, and the Rust check rejects any load or store that reaches it. For this benchmark that is `extra_room` on frozen7: an extra-room technique needs `layouts=local8`, and its numbers are then not graded numbers. `enable_partition_stores` (Rust-only, not reachable from the binding) stores through header word 7, which on frozen7 is the first tree node, and is refused unless the extra room is usable.

`frame-preserving` is what native kernels rely on: header and tree intact (restored borrows allowed), the index array unobserved under values-only (packet records live there). The preset marks the extra room `may-overwrite`, but under its default layouts (both) the extra room is absent (above), so native kernels never touch it. `graded` is exactly what the upstream harness observes. The output contract is applied on top: under `--full-output`, `observe_indices` makes `indices` must-equal. Overrides: `--memory-contract frame-preserving,tree=may-overwrite`, `graded,layouts=frozen7`, `frame-preserving,header=preserved/no-restore`.

## Enforced vs recorded

| What | Status |
|---|---|
| CLI → `kernel_build_args` (or the emission plan's `memory_contract`) → scheduler JSON `run_options.memory_contract` → saved kernel (only when it differs from the default) → `--validate-only` | recorded; legacy files and plans read as frame-preserving |
| `--validate` / `--validate-only`: every contract layout × seeds {validation seed, 9241}; each region checked against its rule; prints words changed / ever written per region and the presets satisfied | **enforced**, sampled (two seeds, the executed paths of those inputs) |
| `observation` (`final` / `final+yields`) | **recorded only**: the validator disables pauses and checks final memory; pause behaviour is checked by cycle accounting under `execution_contract` |
| Output regions | a region the instance declares as an output is always `must-equal` (a contract that weakens it is an error); only a conditional output (`indices`, an output under `--full-output` only) may take another rule |
| `check_upstream.sh` | verdict unchanged; adds an informational "Memory frame" line |
| `scripts/memory_contract_report.py --kernel K [--contract S] [--layouts L] [--enforce]` | same check on any tape, donors included |
| Emission (Stage 1): before scheduling, a store whose `MemLocation` can touch a region whose rule is `preserved` is rejected with an error naming the op, region, contract and problem, unless the rule allows a borrow and the store is one (constant location, every aliasing store at exactly that location, and the stores replayed through loads and XORs leave the entry value: save/restore, or the XOR involution of `encoded_gather_in_place`) | **enforced**, static (all inputs), assuming the emitters' `MemLocation` annotations and `MemLocation::may_alias` are correct; the `emit_only` binding path (unscheduled SSA) installs no check |
| Absent regions (a region with no words on a contract layout: `extra_room` on frozen7, #310): Python `may_write` / `may_borrow` are false and `require_write` names the layout; a record whose `absent_regions` do not follow from its layouts is refused by `MemoryContract.parse` and by the binding (`benchmark::check_record`); before scheduling, `check_store_legality` rejects any load or store whose `MemLocation` can reach the region, including a values window running past the values; `enable_partition_stores` is refused unless the contract targets `local8` only | **enforced**, static (all inputs), under the same `MemLocation` assumption as the row above; at validation, a store past the frozen7 image leaves memory and the run fails with "execution failed" on that layout |

All-path restore for kernels with jumps is a job for CFG dataflow replay (#247), not this sampled check.

## Relation to `MemLocation` and `FragmentMemory`

They are the same idea at two scales:

| Contract (kernel) | `FragmentMemory` (fragment / ladder rung) | `MemLocation` (emitter) |
|---|---|---|
| region, `ranges(layout, entry)` | `WordRegion` over `Layout` bases, `EntryWord` pointers, `Case` arms | `MemRegion` + `MemOffset` (symbolic offset in a region) |
| `input` | `reads`, `readable` | loads |
| `must-equal` | `writes` (named outputs, oracle payloads) | output stores |
| `preserved`, `restore_allowed` | `borrowed` (restore required); undeclared owned words are preserved with no store | save/restore pairs |
| `may-overwrite` | `disposable`, layout `discard` | |

One representation can serve both: a `FragmentMemory` resolved on an entry is an instance whose regions are its named reads, writes, borrowed and disposable spans, with every other owned word one `preserved`, `restore_allowed: false` region. That adapter (and the ladder's `Rung.contract` holding a `MemoryContract`) is a follow-up; this PR fixes the record format so both can share it. In the emitter, an instance's region map (`MemRegion` → region names) is the bridge (#263).

Rust (`scheduler_rs/src/kernel_builder/memory_contract/`): the generic `MemoryContract` (problem, rule per region name; `may_write(name)`, `may_borrow(name)`; an undeclared name is never writable), the `RegionMap` trait (`problem()`, `regions_of(&MemLocation) -> Vec<&str>`) and `check_store_legality(ops, contract, map)`. The benchmark instance (`memory_contract/benchmark.rs`) is the only Rust code naming regions: constants `HEADER`, `TREE`, `INDICES`, `VALUES`, `EXTRA_ROOM`, presets `frame_preserving()`, `graded()`, and `BenchmarkRegions { n_nodes, batch_size }`. Emitters ask `spec.memory_contract.may_write(benchmark::TREE)`. Python applies the output contract (`observe_indices`) before handing the record to the binding, so Rust has no notion of values-only.

## Preconditions

A precondition is a named predicate over the entry image (and layout) that a problem instance declares (`ProblemInstance.preconditions`, with `resolve_precondition` and `check_precondition` for the ones in `enforced_preconditions`). A contract that declares one (`pre=NAME` in a spec) records its value, resolved from the build's own parameters (`MemoryContract.resolve(shape)`, called by `kernel_build_args`; never from literals, and an existing value is never relabelled). Validation (`--validate`, `--validate-only`, `run_and_check`) checks every declared precondition on every sampled entry of every contract layout first and refuses to run the kernel on one that violates it, naming the precondition, the expected and the actual values. The kernel may specialise on a declared precondition and only on a declared one. Under `--validate-only` the kernel's saved preconditions always apply: an explicit `--memory-contract` replaces the region rules and may add preconditions, but must agree with the saved ones and cannot drop them. `validate_kernel` called directly (outside the generator and `run_and_check`) does not check preconditions.

Enforced in the benchmark instance:

- `header-matches-shape`: header words 0-3 equal the build's rounds, n_nodes, batch_size, forest_height. Value `{rounds, n_nodes, batch_size, forest_height}`. Python `benchmark.header_shape(contract)`; Rust `benchmark::header_shape(&contract) -> Option<HeaderShape>`. An emitter that derives values from header words calls `benchmark::require_header_shape(&contract, build_shape, what)`, which is a build error when the precondition is not declared or declares another shape. The binding also rejects a record whose declared shape is not the build's. Default: not declared, so default kernels and records are unchanged.

Named, **not enforced** (they cannot be declared yet; today's emitters assume them without recording them):

- `indices-start-at-zero`: every input index is 0 (mirrored index form, pruned index loads, root broadcast).
- `tree-is-perfect`: n_nodes = 2^(h+1) - 1 in heap order.
- `pointers-from-header`: the data pointers are header words 4-6.
- `word-values`: every word is a 32-bit unsigned value.

A future lifted or tagged input program carries the same object; turning these into declared, checked preconditions is how emitter assumptions become explicit.

## How to declare a new problem

1. Subclass `ProblemInstance`; set `name`, `regions`, `layouts`, `presets` (a rule for every region), `default_preset`.
2. Implement `ranges`, `entry`, `reference`, `execute`.
3. Optionally declare preconditions: name them in `preconditions`, list the checkable ones in `enforced_preconditions`, implement `resolve_precondition` and `check_precondition`.
4. `register(MyProblem())`. Contracts are then `MemoryContract.parse("preset,region=mode", problem="my-problem")`, records carry `"problem": "my-problem"`, and `run_and_check` validates kernels.

The toy instance in `tests/test_memory_contract.py` is complete in about 30 lines: regions `src` (input) and `dst` (output `src + 1`), one layout, presets `strict` (src preserved, no borrow), `borrow`, `scratch-src` (src may-overwrite), and an enforced precondition `src-below` (every src word below a bound). Its tests run the same validator: a kernel that clobbers `src` fails `strict` and passes `scratch-src`; clobber-then-restore fails `strict` and passes `borrow`; a wrong `dst` is reported against the reference.

## Measured (2026-12-01)

`scripts/memory_contract_report.py`, two seeds; words changed at exit / ever written.

| Kernel | Layouts | header | tree | indices | extra_room | Satisfies |
|---|---|---|---|---|---|---|
| native 897 witness (docs/research/897-witness) | frozen7, local8 | 0 / 0 | 0 / 0 | 248 / 248 | 0 / 0 | frame-preserving, graded |
| public 880 | frozen7 (faults on local8) | 7 / 7 | 249 / 249 | 32 / 32 | 0 / 0 | graded |
| public 864 | frozen7 | 7 / 7 | 511 / 511 | 8 / 8 | 0 / 0 | graded |
| public 865 | frozen7 | 1 / 1 | 511 / 511 | 32 / 32 | 0 / 0 | graded |
| public 861 | frozen7 | 7 / 7 | 511 / 511 | 162 / 168 | 0 / 0 | graded |

The native witness writes the index array (packet records, values-only) and nothing else outside the output. No public donor uses the extra room; all four overwrite header and tree. Framing them costs 880→888, 864→903, 861→912 (docs/research/public-*-frozen-frame.md).
