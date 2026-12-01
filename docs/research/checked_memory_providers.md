# Conditional memory providers for Stage 1

`solver.count_bounds.memory_provider.checked_provider` registers one ordered lease epoch with the typed provider solver. The caller supplies a #141 pinned `Window`, physical layouts, a native memory width/issue profile, typed input words and address lanes, and observation outputs. Only a verified route with native slot widths and contiguous data operands yields a provider. A counterexample, unknown case coverage, capacity overflow or incompatible native operand yields no selectable provider.

Each candidate consumes the incoming memory-state port and exports a terminal port together with its observed results. The terminal type includes the address unit, physical layouts, owner interval and final frame. Competing variants of a shared epoch export the same terminal. The provider solver enforces one selected producer. Distinct memory epochs still require a proof of disjoint footprints during overlapping lifetimes or an explicit version/ordering dependency from the caller. A Stage 1 count cover alone does not grant memory ownership.

Acquisition and release belong to the whole epoch. For example, two width-two muxes sharing a live frame cost four LOAD and eight STORE in total: two frame loads, two result loads, six routing stores, and two restoring stores. Each member separately consumes its typed pointer provider. One native VSELECT per site computes the destination vector from the prepared true/false address vectors. One shared producer can prepare both address vectors and pay once. The cross-provider test checks this setup, the selected cover and its native counts; a separate three-way byte FIFO uses the same API.

`solver.count_bounds.shifted_child_route.register_shifted_children` produces the checked mux and address providers from packet, predicate, result and pointer-table ports. True/false pointer tables encode the bank position and sink for each lane. Their preparation must be supplied as live-ins or a separately charged producer. For width eight, a live-frame mux costs three LOAD, fourteen STORE and one FLOW with these tables ready. An independently owned dead frame reduces the memory part to one LOAD and twelve STORE.

`lower_frozen(registration, registers, destinations)` emits native scalar/vector memory packets from the checked recipe, preserving packet and store slot order. The scratch mapping uses a conservative disjoint register range for each external value and each loaded result. The lowerer checks actual scratch limits and native slot/width limits. The caller must materialize the address producers, supply correctly bound data and observe the owner fences. Tests run all 256 eight-lane predicate masks on the frozen machine, preserve a nonzero live frame, and reject an overlapping scratch mapping.

```sh
python -m pytest -q tests/test_checked_memory_provider.py tests/test_memory_effects.py tests/test_stage1_providers.py
```

After native output allocation, `registration.output_registers(destinations)` maps each typed result port to the load base that produced it. It uses the retained observation-to-port binding, so callers may supply their dictionaries in any order.
