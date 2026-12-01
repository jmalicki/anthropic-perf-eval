# Affine record packing bounds

The offline model packs independent words for two consumers of a shared row.
The legacy consumer reads the parent words and every descendant's node in one
vector window at a fixed offset. A second consumer chooses a descendant with
binary path digits, uses one vector window at an affine address, and reads its
node and payload. Every full load footprint stays inside the row.

The solver can minimize row words, minimize the number of distinct physical
lanes used by the second consumer, or minimize the sum of each semantic role's
lane counts. Fixed roles require the same lane for each role across all paths.
Varying roles can share physical lanes across different paths. The two lane
objectives are inputs to a downstream choice model. Turning them into cycle
bounds requires a lowering contract for transposes, permutations and selects.

| Vector width | Descendants | Parent words | Words per descendant | Fixed-role row | Varying-role row |
| --- | ---: | ---: | ---: | ---: | ---: |
| 8 | 4 | 3 | 3 | Infeasible | 15 words |
| 8 | 4 | 1 | 2 | 11 words | 9 words |

For the first shape, a 15-word row needs at least four distinct physical lanes
and at least four role-lane pairs. One witness places parent words at 0, 2 and
4 within the legacy window at offset 0. The descendant window starts at
`1 + 2x + 4y`. Its node is in lane 0 and its right child is in lane 7. Its
left child is in lane 5 for `x = y = 0` and lane 6 otherwise. A 16-word row
can use only three distinct physical lanes by permuting multiple roles as the
path changes. Both objectives can therefore affect which variant a consumer
should admit.

For fixed roles, four independently valued descendant nodes in the first
legacy window bound the span of their affine origins to seven words. All
payload words are within seven words of a node. Allowing the row length to
grow beyond 15 cannot create a fixed-role arrangement within that legacy
window. The finite CP-SAT formulation passes full footprint and distinct-field
rechecks before returning a witness.

Run `uv run pytest -q tests/test_record_geometry.py` to reproduce both bounds.

## Native materialization

`native_recipe` turns a checked witness into the ordinary packet-record input.
The main compiler materializes each tree word once in the shared row. The
first lookup consumes its original four-level tree's parent and descendant
nodes. At the second lookup, a group may either use the row's affine window
or keep the already loaded descendant node and use an ordinary child gather.
The per-group model counts setup once and ranks candidates using real
unplaced endpoint graphs. Materialization and replay check the chosen mixture.

For the 16-round, height-10, batch-256 shape, all arms below used the same
access rows and scheduler policy from the graded lease experiment. The
shallow table, when present, starts at input offset 480 in both controls.

| Record plan | Cycles | Peak allocated scratch words |
| --- | ---: | ---: |
| Generic native | 1037 | 1264 |
| Shallow only | 1089 | 1056 |
| Shared depth-5 and depth-7 view only | 1077 | 1496 |
| Shared view and shallow table | 982 | 1299 |
| Same tables, with no descendant-window users | 973 | 1162 |

The 982-cycle build used 504 writable input words. Its 32 varying-role
selectors all shared issue cycles with loads. Whole-machine replay matched
the native SSA on both supported memory layouts, and reference replay checked
an input batch hitting every depth-8 node. The combined candidate's count
ranking was 973, while the best count ranking across duplicate-record
candidates was 966. The per-group study selected the zero-descendant arm. That arm retains setup
because the legacy consumers still use the shared row.
The 895-cycle incumbent uses additional graph rewrites
and a different staging plan.
