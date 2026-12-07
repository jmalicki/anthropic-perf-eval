# Native CP-SAT engine workload rows

The experimental `--cpsat-makespan-rows engine_load` mode replaces the legacy direct VALU, ALU, Load, and Flow capacity rows with one selected-workload inequality per engine that has issue work. It includes Store and uses the target machine's capacities. The engine cumulatives, Flow no-overlap, and existing makespan domain remain in the model. The existing per-engine disable groups also apply to the corresponding workload rows. The default mode remains `none`.

Each row counts the unit issue intervals the scheduler already puts in that engine's resource constraint. Required issues contribute one. An optional issue contributes its presence literal; a negated literal contributes one minus its Boolean variable. The coefficient for a variable is the sum of its contributions, so repeated choices share a coefficient and opposite contributions cancel. Each implementation-group literal charges only its selected issues. The same construction also accounts for optional producer presence, shift lanes, vbroadcast elimination, and every modeled SelectChoice and ConstChoice encoding. The row uses the existing variables and needs no new hints.

## Preserving feasible assignments

For an engine of capacity `C`, let `M` be makespan and `W` be the number of active unit issue intervals included in the row. Every counted interval starts in `[0, M)` and ends at its start plus one. Normal and multiply-add issue cycles have nonnegative domains and are bounded by `max_cycle = M - 1`. A shifted lane is bounded by its completion cycle, which is also bounded by `max_cycle`. A shared subtract is counted when its activity implies a precedence to at least one active, bounded multiply-add consumer. Exterior reservations can end after the local makespan and contribute only to the cumulative. Window solves count the issues retained in their resource constraints.

Sum the resource constraint over cycles zero through `M - 1`. Each active issue contributes one to this sum, and each cycle contributes at most `C`. In the capacity-one Flow model the same statement also follows from no-overlap. Thus `W <= C * M` holds for every feasible assignment. Replacing the implied legacy workload rows with these implied inequalities preserves the feasible assignments of the original schedule and choice variables. The new rows can expose workload consequences to CP-SAT's linear reasoning without forcing particular encodings.

## Small native comparison

The production regression with four alternative groups solves the original and engine-load models at one worker and a deterministic limit of 1 per solve. Both prove makespan 5 and the same tie-break objective. On the local OR-Tools 9.15.9999 build, deterministic time was 0.0217756 with the legacy rows and 0.020295 with the aggregate rows. Both used 361 branches and 73 conflicts. This example checks that the real build path admits the same optimum with alternative implementations.
