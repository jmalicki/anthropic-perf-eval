# Checking a bounded conditional memory route

`solver.count_bounds.memory_effects.verify(route, layouts)` checks an ordered memory epoch on arbitrary symbolic data. It returns `VERIFIED` after checking every layout and finite guard assignment. `INVALID` identifies a failing layout, guard assignment and obligation. `UNKNOWN` means the case budget was insufficient. A malformed layout or guard declaration raises `ValueError`.

Each `Layout` gives the extent, named base addresses, half-open owned ranges and optional discard ranges. Each `Route` selects one address unit, byte or word. `Case(key, arms)` can choose among two or more addresses or expected data sources. A packet reads its starting memory image, then commits overlapping stores in slot order. A store payload can copy an earlier `Loaded` lane. Same-packet result forwarding is rejected.

A named observation checks the values at a specific read, including reads before or during an overwrite. Data tokens are independent words, so checking token identity proves the equality for all actual payload values. Every write must stay inside owned memory, and every written word outside the discard ranges must finish with its original value. Read and write summaries report separate may and must sets per layout, both for individual events and for the full epoch. Each observed lane also reports the possible last store and its source lane, or initial memory.

An `Epoch` concatenates acquisition packets, ordered member routes, and release packets. Each shared acquisition and release appears once in that composition. Discard addresses, including sinks and vector overhangs, require a caller-proved lifetime. The caller supplies the external owner fences and all potentially aliasing interior accesses. Existing pinned windows retain their boundary and alias obligations. The effect check does not establish a schedule, scratch allocation, pointer computation, or the absence of unmodeled observers.

The tests exercise a shifted vector-store mux on two layouts, a three-way byte FIFO on a six-byte machine, a wrong-sink collision, stale same-packet reads, native register forwarding, and restoration of a live frame.

```sh
python -m pytest -q tests/test_memory_effects.py
```
