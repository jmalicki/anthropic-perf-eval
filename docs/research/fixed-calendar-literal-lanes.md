# Literal broadcast opportunities on the 884-cycle native schedule

The scheduled native kernel has 32 broadcasts. Eleven have an input-independent scalar value proved by symbolic evaluation and at least one consumer. For each of those eleven, every LOAD and FLOW slot in every eligible lane-write interval is occupied. CP-SAT proves that zero complete broadcasts can be replaced under this fixed calendar. Even the widest interval, covering bundles 0 through 135, contains no capacity on either engine.

This result explains why moving already scheduled constants into otherwise idle slots did not help this kernel. It leaves open whether the compiler can use the same alternatives while choosing issue times and scratch addresses together.

## Model and evidence

For each observed literal broadcast the solver can keep the original VALU slot or place all eight lane writes. LOAD can issue a scalar constant. FLOW can add an immediate to a scratch word that stays zero throughout the program. Each lane keeps its physical destination. Prior and following reads and writes bound its issue window. The model also preserves the order of movable writes to the same word, scratch observations at pauses and halt, and per-engine slot capacities. A consumer reads the scratch contents before same-bundle writes. Symbolic discovery accepts straight-line tapes and rejects unproved conditional simplifications.

The objective counts removed broadcasts. The unchanged schedule is always available. This measures opportunities on a fixed instruction calendar. Shortening the whole schedule requires a scheduler that can also move other operations. A small two-epoch fixture exercises both LOAD and FLOW, reuses the same eight scratch words, and compares full frozen-machine state at pause and halt.

The full input is the schedule from [PR 357](https://github.com/jmalicki/anthropic-perf-eval/pull/357), commit `188b1f3e`. The saved kernel SHA-256 is `5d9b6e2024e9709d41ba3da023974bf81dad6bacbaf9121f34feff1fe542d8ef`. The compact instruction SHA-256 is `03078db45b7f5412c0a939a90b565c7569274ed76017c6640ab56b09c34c875c`. With one worker and a budget of 2 deterministic-time units, CP-SAT returned OPTIMAL, objective 0 and bound 0, consuming 0.00000001 deterministic units. The resulting instruction list was identical to the input.

To reproduce, build the saved 884 emission plan with its recorded build options and address encoding as in `tests/test_891_incumbent_pin.py` at that commit. Supply the saved kernel to the study.

```sh
python -m scripts.research.literal_lane_choices native-884.kernel.json --out replay.kernel.json --deterministic-time 2
python -m pytest -q tests/test_literal_lane_choices.py
```
