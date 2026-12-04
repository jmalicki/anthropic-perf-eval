# Service dates and the first 14 native ticks

At horizon 882 the weighted capacity balance requires at least 691 compulsory arithmetic lanes in ticks 0 through 13. A replayed startup assignment reaches 701 using the binary choices of the advance-542 projected calendar. It issues 125 ALU and 72 VALU instructions, with two LOAD and one FLOW in each of the 14 ticks. The source also gives a separate necessary count for VALU. For this mode vector there are 5,273 VALU issues, at most 5,190 fit in the 865 middle ticks, and at most eight fit in the last three ticks. At least 75 must therefore issue in the first 14 ticks. The 701 prefix leaves a deficit of three VALU issues for these modes.

The construction exchanged service dates among LOAD jobs and among FLOW jobs, then issued arithmetic tasks when their active source predecessors, each issue capacity and fixed service deadlines permitted it. The stored fixture gives original source variable IDs and exact values. The replay fixes native binary decisions to the advance-542 values, places the specified clocks, defers all other active issue clocks to tick 14 or later, and closes the signed source precedence graph. It then evaluates all 195,642 rows of the unrestricted-choice startup projection on that assignment, including its original Boolean encoding constraints. The projection drops issue capacities from tick 14 onward, scratch occupancy, and original rows outside its precedence and Boolean extraction. Full native feasibility remains a separate question.

For the same mode vector, retain lower bounds on ten service clocks at their reference dates clipped to 14. The source release bounds give an upper bound of 117 ALU and 71 VALU issues. Their weighted total of 685 is below the required 691. At least one of the ten clocks must advance to reach the weighted target. Seven are LOAD clocks and three are FLOW clocks. The fixture records their names, IDs and dates. To compute each resource upper bound, count every compulsory job released by a tick and fill that tick to capacity from the jobs available. This relaxes contention with other resources and subsequent precedence.

Run the checker from the repository root with the project's OR-Tools environment.

```sh
python docs/research/native-proof-strength/startup_service.py
```

The output reproduces startup-service-replay.json from the pinned native-control export, joint-flow-witness reference and startup-service-calendar fixture.

A second replay releases all source modes except seven. With those seven variables fixed to zero, it still finds upper bounds of 117 ALU and 71 VALU. Only 0/1 source indices 12027, 12037, 12047, 12057, 12067, 12077 and 12097 are fixed. It handles every other guarded interval as potentially present, even when the opposite mode is also counted. With all modes free the VALU ceiling remains 71 and the ALU ceiling rises to 160. This check uses the anchored clock lower bounds directly, so it also covers modes where one of those service intervals is absent.

The native compiler defines ten indicators for the service-clock lower bounds. Under the checked short-makespan guard, if all ten indicators hold then the total shift count must be at least 908 plus the number of optional vector issues certified to fall in the middle. This follows from the open-mode 71-vector ceiling and the native vector balance. A separate clause requires an earlier service or at least one of the seven original mode flags. The resulting original-objective model independently replays the complete 883 assignment.

Build with the original source and the exact width-14 service export as positional arguments to anchor_service.py. Its optional --root comparison imposes all ten dates and a makespan of at most 882, then projects the total shift count at the root.

With the native makespan capped at 882 and the ten indicators fixed to one on both arms, root propagation on the vector model leaves total shifts in [885, 918]. The anchored cuts narrow this to [908, 918], removing 23 values before branching. The baseline used 0.439249 deterministic units and the candidate used 0.438263, both below the two-unit limit.
