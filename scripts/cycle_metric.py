"""What a persisted "cycles" means, and how to read records written before that was fixed.

Format 2 (records carrying ``"cycle_format": 2``): ``"cycles"`` is the benchmark number, the
cycles the simulator counts (``machine.cycle`` on problem.Machine and on upstream's frozen
Machine). The schedule length, where a record keeps it, is ``"scheduled_cycles"``; code that
ranks or bounds by schedule length (the capacity floor and row bounds bound the schedule, not the
pause bundles) reads that key by name. ``"simulator_cycles"``, where present, equals ``"cycles"``.

Format 1 (no ``"cycle_format"``): ``"cycles"`` meant different things in different producers,
so a reader must say which producer wrote the file (``legacy=``):

* ``"scheduled"``: ``"cycles"`` held the schedule length (``stats["cycles"]``) and
  ``"simulator_cycles"``, if present, the simulator count. Writers: ``emission_structure.measure``
  and the ``emission_loop`` state (builds and trace), ``justify_on_best_sweep``,
  ``greedy_model_fit`` datasets, ``emission_ablation``, ``run_before_after_treeselect``.
* ``"simulator"``: ``"cycles"`` held the simulator count; the schedule length, if any, is under
  ``"schedule"``, ``"scheduled"`` or ``"schedule_cycles"``. Writers: the study and packet scripts
  (``study_*``, ``compose_packet_choices``, ``probe_packet_windows``,
  ``measure_packet_grandchild_bank``, ``emission_packet_choice``, ``emission_shared_route``,
  ``study_reference_oracle``).

Legacy ``scripts/run_cpsat_ablation.py`` results use ``legacy="scheduled"``. New results use
format 2. Compare ``lb_cycles`` and solver incumbent makespans with ``scheduled_cycles`` only.

The binding's in-memory ``stats["cycles"]`` and the scheduler JSON's ``"cycles"`` are the schedule
length; they are not records in this sense and are converted with
``generate_ssa_kernel.cycle_counts`` before anything is persisted.
"""

CYCLE_FORMAT = 2
FORMAT_KEY = "cycle_format"
LEGACY_SCHEDULED_KEYS = ("schedule", "scheduled", "schedule_cycles")
LEGACY_MEANINGS = ("scheduled", "simulator")


def is_current(record) -> bool:
    return record.get(FORMAT_KEY) == CYCLE_FORMAT


def migrate(record: dict, legacy: str) -> dict:
    """`record` in format 2 (a new dict; a format-2 record is returned unchanged).

    `legacy` names what a format-1 record's "cycles" held (see the module docstring); it is
    required so that a reader cannot guess. A record with no cycle count (a failed build) keeps
    None. A format-1 "scheduled" record without "simulator_cycles" gets "cycles": None: its
    simulator count was never measured and is not derived (the scheduled + 2 pause relation holds
    only for a verified kernel shape and minus empty bundles, which old records do not carry).
    """
    if legacy not in LEGACY_MEANINGS:
        raise ValueError(f"legacy must be one of {LEGACY_MEANINGS}, not {legacy!r}")
    if FORMAT_KEY in record:
        if record[FORMAT_KEY] != CYCLE_FORMAT:
            raise ValueError(f"unknown {FORMAT_KEY} {record[FORMAT_KEY]!r}")
        return record
    out = {k: v for k, v in record.items() if k not in LEGACY_SCHEDULED_KEYS}
    if legacy == "scheduled":
        scheduled = record.get("cycles")
        simulator = record.get("simulator_cycles")
    else:
        scheduled = next((record[k] for k in LEGACY_SCHEDULED_KEYS if k in record), None)
        simulator = record.get("cycles", record.get("simulator_cycles"))
    if "cycles" in record or scheduled is not None or simulator is not None:
        out["cycles"] = simulator
        out["scheduled_cycles"] = scheduled
        if "simulator_cycles" in record:
            out["simulator_cycles"] = simulator
    out[FORMAT_KEY] = CYCLE_FORMAT
    return out


def scheduled_cycles_of(record: dict, legacy: str):
    """The schedule length of a record of either format (None if it has none)."""
    return migrate(record, legacy).get("scheduled_cycles")
