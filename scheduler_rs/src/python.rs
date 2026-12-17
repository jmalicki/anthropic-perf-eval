//! Python interface for the scheduler.
//!
//! Contains all PyO3 bindings and the emission of scheduled ops back to Python.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
use std::collections::{HashMap, HashSet};
use std::str::FromStr;

use crate::schedule_output::{write_ssa_schedule_json, LivenessDetail};
use crate::types::{Engine, Op, SlotVal, VLEN};

// ======================================================================        }
// Emission: Rust -> Python
// ======================================================================        }

/// Emit scheduled ops back to Python instruction list
pub fn emit_scheduled<'py>(
    py: Python<'py>,
    ops: &[Op],
    max_cycle: usize,
) -> PyResult<Bound<'py, PyList>> {
    emit_scheduled_with_expanded(py, ops, &[], max_cycle)
}

/// Emit scheduled ops including expanded ALU ops from VALU→ALU shifting
/// Skips ops with engine="shifted_valu" (these are replaced by expanded_ops)
pub fn emit_scheduled_with_expanded<'py>(
    py: Python<'py>,
    ops: &[Op],
    expanded_ops: &[Op],
    max_cycle: usize,
) -> PyResult<Bound<'py, PyList>> {
    let instrs = PyList::empty(py);

    for cycle in 0..max_cycle {
        let instr = PyDict::new(py);

        // Emit regular ops, SKIP shifted_valu (these are replaced by expanded ALU ops)
        for op in ops {
            if op.cycle == cycle as i32
                && op.engine != Engine::ShiftedValu
                && op.engine != Engine::EliminatedBroadcast
            {
                emit_op_to_dict(py, op, &instr)?;
            }
        }

        // Emit expanded ALU ops from VALU→ALU shifting
        for op in expanded_ops {
            if op.cycle == cycle as i32 {
                emit_op_to_dict(py, op, &instr)?;
            }
        }

        // Emit one bundle per cycle so program length = makespan (machine runs one cycle per instruction).
        instrs.append(instr)?;
    }

    Ok(instrs)
}

/// Helper to emit a single op to a dict
fn emit_op_to_dict<'py>(py: Python<'py>, op: &Op, instr: &Bound<'py, PyDict>) -> PyResult<()> {
    let engine_str = op.engine.as_str();

    // Get or create the list for this engine
    if !instr.contains(engine_str)? {
        instr.set_item(engine_str, PyList::empty(py))?;
    }

    let slots = instr.get_item(engine_str)?.unwrap();
    let slots_list = slots.downcast::<PyList>()?;

    // Create tuple from slot
    let py_items: Vec<PyObject> = op
        .slot
        .iter()
        .map(|v| match v {
            SlotVal::Str(s) => s.into_pyobject(py).unwrap().into_any().unbind(),
            SlotVal::Int(n) => n.into_pyobject(py).unwrap().into_any().unbind(),
        })
        .collect();
    let slot_tuple = PyTuple::new(py, &py_items)?;
    slots_list.append(slot_tuple)?;

    Ok(())
}

/// Cycles that have no op emitted (skip ShiftedValu and EliminatedBroadcast).
fn empty_cycles(
    ops: &[Op],
    expanded_ops: &[Op],
    max_cycle: usize,
) -> Vec<usize> {
    let used: HashSet<i32> = ops
        .iter()
        .filter(|op| {
            op.cycle >= 0
                && op.engine != Engine::ShiftedValu
                && op.engine != Engine::EliminatedBroadcast
        })
        .map(|op| op.cycle)
        .chain(expanded_ops.iter().filter(|op| op.cycle >= 0).map(|op| op.cycle))
        .collect();
    (0..max_cycle)
        .filter(|&c| !used.contains(&(c as i32)))
        .collect()
}

// ======================================================================        }
// Kernel Building Functions
// ======================================================================        }

/// Check if CP-SAT scheduler is available (compiled with --features cpsat)
#[pyfunction]
pub fn cpsat_available() -> bool {
    crate::cpsat_scheduler::cpsat_available()
}

// ======================================================================        }
// Optional constraint group (Python wrapper for Rust enum)
// ======================================================================        }

use crate::cpsat_scheduler::OptionalConstraintGroup;

/// Python-exposed wrapper for OptionalConstraintGroup so we can pass enum values over the boundary.
#[pyclass(name = "OptionalConstraintGroup", module = "scheduler_rs")]
#[derive(Clone, Copy)]
pub struct OptionalConstraintGroupPy {
    pub inner: OptionalConstraintGroup,
}

#[pymethods]
impl OptionalConstraintGroupPy {
    /// CLI name for this group (e.g. "redundant_linear_bounds").
    #[getter]
    fn name(&self) -> String {
        self.inner.to_string()
    }

    /// Parse a CLI name into an OptionalConstraintGroup. Raises ValueError on invalid name.
    #[classmethod]
    fn from_str(_cls: &Bound<'_, pyo3::types::PyType>, s: &str) -> PyResult<Self> {
        OptionalConstraintGroup::from_str(s)
            .map(|inner| OptionalConstraintGroupPy { inner })
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(e))
    }

    fn __repr__(&self) -> String {
        format!("OptionalConstraintGroup.{}", self.name())
    }
}

/// Rows of an exported CP-SAT model that lane compaction would remove (the runtime guard of
/// `--cpsat-lane-compaction`, exposed so tests check the same predicate the build applies).
///
/// # Arguments
/// * `model_bytes` - A serialized `CpModelProto`
/// * `chains` - Lane variable indices of each shiftable op, lane 0 first
///
/// # Returns
/// Constraint indices, ascending.
#[cfg(feature = "cpsat")]
#[pyfunction]
pub fn lane_compaction_removable_rows(model_bytes: &[u8], chains: Vec<Vec<i32>>) -> PyResult<Vec<usize>> {
    use prost::Message;
    let model = cp_sat::proto::CpModelProto::decode(model_bytes)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(format!("not a CpModelProto: {e}")))?;
    Ok(crate::cpsat_scheduler::lane_compaction::implied_lane_rows(&model, &chains))
}

/// Resolve CP-SAT tuning options against their defaults.
///
/// # Arguments
/// * `tuning_json` - JSON object with any subset of the `CpsatTuning` keys (None = all defaults).
///
/// # Returns
/// JSON object with every tuning key and its effective value. Raises `ValueError` for an
/// unknown key, a wrong type or an out-of-range value.
#[pyfunction]
#[pyo3(signature = (tuning_json=None))]
pub fn resolve_cpsat_tuning(tuning_json: Option<&str>) -> PyResult<String> {
    crate::cpsat_scheduler::CpsatTuning::from_json(tuning_json)
        .map(|t| t.to_json())
        .map_err(pyo3::exceptions::PyValueError::new_err)
}

/// Returns the list of valid optional constraint group names (for CLI help and validation).
#[pyfunction]
pub fn optional_constraint_group_names() -> Vec<String> {
    use crate::cpsat_scheduler::OptionalConstraintGroup;
    OptionalConstraintGroup::ALL
    .iter()
    .map(|v| v.to_string())
    .collect()
}

// ======================================================================        }
// SSA Kernel Building Functions
// ======================================================================        }

use crate::kernel_builder::{KernelConfig, SsaTickTockKernelBuilder};
use crate::kernel_builder::tick_tock_ssa::KernelBuilderError;

pyo3::create_exception!(
    scheduler_rs,
    ScratchBudgetExceeded,
    pyo3::exceptions::PyRuntimeError,
    "The schedule does not fit the scratch budget. args = (message, peak_live, budget): the \
     numbers of the accounting that raised it (see KernelBuilderError::BudgetExceeded: the \
     greedy pipeline's checks and the CP-SAT pipeline's final address assignment; per-section \
     CP-SAT and merged-hint budget failures are plain RuntimeErrors). A RuntimeError subclass, \
     so callers that catch RuntimeError still do."
);

pyo3::create_exception!(
    scheduler_rs,
    ScratchAllocationFailed,
    pyo3::exceptions::PyRuntimeError,
    "The scratch allocator found no legal contiguous window for a live value."
);

/// Expose allocation refusals separately from other compiler errors.
fn kernel_build_error_to_py(prefix: &str, e: KernelBuilderError) -> PyErr {
    let msg = format!("{}: {}", prefix, e);
    match e {
        KernelBuilderError::BudgetExceeded { peak_live, budget, .. } => {
            PyErr::new::<ScratchBudgetExceeded, _>((msg, peak_live, budget))
        }
        _ if e.is_scratch_window_failure() => ScratchAllocationFailed::new_err(msg),
        _ => pyo3::exceptions::PyRuntimeError::new_err(msg),
    }
}

/// Build a tick-tock kernel using SSA-based emission.
///
/// This builder uses virtual registers (VRegs) instead of pre-allocated
/// addresses, eliminating false WAW/WAR dependencies for better scheduling.
///
/// Returns a tuple (instructions, stats_dict) where:
/// - instructions: List of scheduled instruction dicts
/// - stats_dict: Dictionary with keys:
///   - cycles: Total scheduled cycles
///   - vreg_count: Number of virtual registers used
///   - peak_live: Peak simultaneous live words
///   - max_addr: Highest scratch address used
///   - budget_exceeded: Whether scratch budget was exceeded
///
/// If verbose is true, prints progress information.
/// If enable_valu_shift is true (default), VALU ops are shifted to ALU when VALU is saturated.
/// If use_cpsat is true, uses CP-SAT scheduler instead of greedy (operates on SSA before register allocation).
/// cpsat_time_limit sets the maximum time for CP-SAT solver (default: 600 seconds / 10 minutes).
/// per_section_optimize_secs: when use_cpsat is true and > 0, each per-section CP-SAT run uses this time limit
/// and optimizes for cycles (no VALU shift in per-section). When 0 or None, per-section runs in feasibility-only mode.
/// enable_cse_groups: when use_cpsat is true, enable CSE (common subexpression) groups so SelectChoice ops sharing
/// the same (true_val, false_val) use one shared SUB per group instead of one SUB per FMA, reducing VALU pressure.
/// Defaults to true when not provided. Has no effect when use_cpsat is false.
/// If output_json is provided, writes schedule with usage accounting to the specified path.
/// liveness_detail controls verbosity of liveness data in JSON: "none", "summary", or "full" (default).
///
/// Emission options (keyword-only; see docs/EMISSION_ABLATION.md). They have
/// their own line in the signature and their own block in the parameter list, first among
/// the keyword-only arguments, so that scheduler options added at the end do not collide:
/// merge_hash_stages: emit hash stages 2 and 3 as two multiply_adds and an XOR (10-op hash).
/// index_form: "zero-based" (default) or "mirrored" (track n = L_d - idx; 2-op index update,
/// initial indices assumed 0 and not loaded).
/// prune_dead_index: zero-based form only; no multiply_add at depth 0, no initial index load,
/// one shared zero vector in the wrap round. Output unchanged.
/// values_only: observe the output values (default) and eliminate dead index stores.
/// Set false to retain the final indices for full-output validation. When omitted with the
/// values-only transform, emission includes index stores so the requested rule can remove them.
/// cached_select: node selection on the cached levels: "standard" (default), "bits" (select
/// tree driven by the branch bits; leaf selects are multiply_adds, the rest SelectChoices),
/// "bits-flow" (leaf selects are SelectChoices too) or "mobius" (2^d - 1 multiply_adds, no flow).
/// select_bit_source: "index" (default; the older bits used at depths 3 and 4 are extracted
/// from the index and not kept; the newest bit and, at depth 2, the depth-0 bit stay live) or
/// "path" (all bits kept live, no extraction ops, more scratch).
/// depth4_select_rounds: with tree_reduce_max_depth=4, "all" (default) selects level 4 on
/// every visit; "after-wrap" gathers it on the first pass and selects only after the wrap.
/// emission_plan: per round, per group the tree-access encoding ("gather", "bits", "bits-flow",
/// "mobius"); a list of `rounds` lists of `batch_size / 8` names. Replaces cached_select,
/// tree_reduce_max_depth and depth4_select_rounds for the choice of tree access (combining it
/// with cached_select or depth4_select_rounds is an error). Plan format: solver/emission_plan.py;
/// see docs/EMISSION_STRUCTURE_MODEL.md.
/// transform: rewrite rules applied to the finished SSA program before scheduling, in order
/// (list of names; default none). "hash-merge": hash stages 2+3 in three ops, found and
/// rewritten from the ops alone; on the default emission the result is the program
/// `merge_hash_stages` emits, op for op up to VReg numbering. Op ids are renumbered, so
/// `forced_shifts` must name ops of the transformed program. See
/// scheduler_rs/src/kernel_builder/transform/hash_merge.rs.
/// "prune-index": the program `prune_dead_index` emits, from the ops (shared wrap zero, depth-0
/// index update from an index shown to be 0, assuming the input indices start at 0); see
/// transform/prune_index.rs. "values-only": declares the final indices unobserved (the program
/// `values_only` emits after dead code elimination); see transform/values_only.rs.
/// "select-bits-path": bit-driven tree access reads the earlier branch bits instead of
/// extracting them from the index (the program `select_bit_source="path"` emits), from forms
/// proved on the ops; see transform/select_bits.rs. On the first pass of a zero-based index
/// (before the wrap) its rewrites assume the input indices start at 0 (`InitialIndicesZero`,
/// as the root broadcast of round 0 already does): a bit derived from a loaded index is
/// replaced by an earlier branch bit, which differs for a nonzero start. Mirrored and
/// post-wrap sites need no such precondition.
/// "mirror-index": every index value to the mirrored form n = L_d - idx, or none (the program
/// `index_form="mirrored"` emits); see transform/mirror_index.rs.
/// "reassociate-gather-xor", "index-early-final", "index-early-first-gather",
/// "select-xor-pushdown-first-pass", "select-xor-pushdown-all": the critical-path rewrites R16 to
/// R18 (the programs `reassociate_gather_xor`, `index_early_terms` and `select_xor_pushdown`
/// emit), matched on the ops, no assumption on the inputs; see transform/critical_path.rs.
/// "tree-access": the tree access of every round and group as `transform_plan` says (the
/// program `emission_plan` emits, op for op up to VReg numbering). The emitter writes the
/// canonical program (gather at every site of depths 1 to 4) with every alternative built next
/// to each site, and the transform selects among them; see transform/apply.rs. It must be the
/// first transform, needs `index_form="mirrored"`, and is an error together with
/// `emission_plan`, `cached_select`, `depth4_select_rounds` or the critical-path rewrites.
/// two_bit_path_prefix: maximum eligible two-bit path sites per producing round.
/// affine_packet_limit: maximum eligible sites for "affine-packet-address" (all if omitted).
/// pointer_immediate_limit: first N eligible Values addresses to lower to FLOW in "pointer-increments".
/// retain_index_header_lane: reuse the index-pointer vector lane for late address readers in "header-read".
/// early_branch_bit_groups: one group prefix per branch round for "early-branch-bit".
/// Omit the option to rewrite every eligible branch feeding a load address.
/// transform_plan: the plan of the "tree-access" transform, in the format of `emission_plan`
/// (required with it, an error without it).
/// route_lane_site: optional zero-based ordinal of an eligible terminal lane route. Omit
/// it to choose the first candidate. Candidate ordinals are relative to the pre-route SSA.
#[pyfunction]
#[pyo3(signature = (forest_height, n_nodes, batch_size, rounds, enable_valu_shift=true, verbose=true, use_cpsat=false, cpsat_time_limit=600.0, per_section_optimize_secs=None, output_json=None, tree_reduce_max_depth=3, const_choice="optimize", select_choice="optimize", valu_shift="optimize", *,
    pointer_immediate_limit=0, retain_index_header_lane=false,
    merge_hash_stages=false, index_form="zero-based", prune_dead_index=false, values_only=None, cached_select="standard", select_bit_source="index", depth4_select_rounds="all", emission_plan=None, packet_groups=0, packet_levels=2, packet_records=None, emit_only=false, packet_third_level_groups=None, packet_layout="packed", packet_strided_select=None, packet_strided_selects=None, raw_root_groups=0, shallow_packet_groups=None, packet_family_exclude=None, _shallow_scratch_groups=None, _shallow_scratch_fma_leaves=0, _shallow_scratch_polynomial_bits=0, _shallow_scratch_polynomial_early=true, _select_choice_forms=false, transform=None, transform_plan=None, early_branch_bit_groups=None, affine_packet_limit=None, two_bit_path_prefix=None, route_lane_site=None, pack_xor_prefix=None, packet_grandchild_bank_limit=None, packet_grandchild_bank_sites=None, packet_grandchild_shared_sink=false, packet_bank_payload_select_groups=None, packet_bank_register_select_groups=None, packet_child_shared_bank_sites=None, packet_child_dedicated_bank=false, packet_child_exchanged_bank_sites=None, relax_dead_sink_waw=false, broadcast_reload_limit=0, force_broadcast_reload=false, allow_ordered_store_ties=false, shared_route=None, deep_pointer_mode="off", deep_pointer_prefix=None, deep_pointer_scalar_payload=None, packet_address_reuse_prefix=None, packet_address_flow_bias=false, packet_address_full_bias_sites=None, _deep_pointer_research_header=None, pure_cse_classes=None, pure_cse_signature=None, reassociate_gather_xor=false, cached_pair_high="sum", index_early_terms="none", select_xor_pushdown="none",
    cpsat_tuning_json=None, liveness_detail=None, forced_shifts=None, force_zero_gap=None, enable_vbroadcast_elimination=None, run_options_json=None, git_sha=None, comment=None, asap_alap_tightening="energetic", enable_scratch_tightening=None, symmetry_precedence_integrated=false, precedence_neutral_horizon=false, scheduling_pressure_policy="adaptive", optional_constraint_groups_to_disable=None, enable_cse_groups=None, enable_trace_ids=None, verify_same_cycle_scratch=true, export_error_json=true, enable_bulk_move=false, greedy_use_full_bounds=false, enable_const_choice_hint_pass=false, enable_select_choice_hint_pass=false, enable_valu_shift_hint_pass=false, enable_schedule_with_fixed_choices=false, cpsat_deterministic_time=None, greedy_barriers="round", greedy_priority="fifo", greedy_stagger_cycles=None, greedy_groups_in_flight=None, greedy_split_shift=false, greedy_split_justify_only=false, parallel_mux_displacements=None, greedy_justify=0, pressure_soft_threshold=None, pressure_critical_threshold=None, pressure_inflation_threshold=None, greedy_budget_headroom=0, scratch_size=None, scratch_constraint=true, scratch_model="words", cpsat_split_shift_hint=false, cpsat_greedy_policy_bounds=false, cpsat_scratch_time="phase", greedy_shift_policy="when-full", greedy_shift_target=None, greedy_load_priority="key", greedy_flow_priority="key", greedy_select_overflow="never", greedy_select_overflow_limit=None, greedy_budget_force="same-cycle", greedy_alu_priority="key", greedy_const_policy="default", greedy_early_stagger=None, route_lane_sites=None, address_forms=None, emit_pauses=true, execution_contract=None, memory_contract=None, encoded_gather_depth=None, encoded_gather_in_place=false, child_arm_banks=None, greedy_store_fanout_first=false,
    packet_grandchild_reload_banks=None, subprogram_json=None, packet_grandchild_cpsat_choice=false, packet_grandchild_cpsat_seed_bounded=false, speculative_build=false, origin_certificate_json=None, origin_speculative=false, greedy_alt_policy="off", window_contract_json=None))]
pub fn build_tick_tock_kernel_ssa<'py>(
    py: Python<'py>,
    forest_height: usize,
    n_nodes: usize,
    batch_size: usize,
    rounds: usize,
    enable_valu_shift: bool,
    verbose: bool,
    use_cpsat: bool,
    cpsat_time_limit: f64,
    per_section_optimize_secs: Option<f64>,
    output_json: Option<String>,
    tree_reduce_max_depth: u32,
    const_choice: &str,
    select_choice: &str,
    valu_shift: &str,
    // Emission options.
    pointer_immediate_limit: usize,
    retain_index_header_lane: bool,
    merge_hash_stages: bool,
    index_form: &str,
    prune_dead_index: bool,
    values_only: Option<bool>,
    cached_select: &str,
    select_bit_source: &str,
    depth4_select_rounds: &str,
    emission_plan: Option<Vec<Vec<String>>>,
    packet_groups: usize,
    packet_levels: usize,
    packet_records: Option<&str>,
    emit_only: bool,
    packet_third_level_groups: Option<usize>,
    packet_layout: &str,
    packet_strided_select: Option<[usize; 3]>,
    packet_strided_selects: Option<Vec<[usize; 3]>>,
    raw_root_groups: usize,
    shallow_packet_groups: Option<Vec<usize>>,
    packet_family_exclude: Option<Vec<usize>>,
    _shallow_scratch_groups: Option<Vec<usize>>,
    _shallow_scratch_fma_leaves: usize,
    _shallow_scratch_polynomial_bits: usize,
    _shallow_scratch_polynomial_early: bool,
    _select_choice_forms: bool,
    transform: Option<Vec<String>>,
    transform_plan: Option<Vec<Vec<String>>>,
    early_branch_bit_groups: Option<Vec<usize>>,
    affine_packet_limit: Option<usize>,
    two_bit_path_prefix: Option<Vec<usize>>,
    route_lane_site: Option<usize>,
    pack_xor_prefix: Option<Vec<usize>>,
    packet_grandchild_bank_limit: Option<usize>,
    packet_grandchild_bank_sites: Option<Vec<(usize, usize)>>,
    packet_grandchild_shared_sink: bool,
    packet_bank_payload_select_groups: Option<Vec<usize>>,
    packet_bank_register_select_groups: Option<Vec<usize>>,
    packet_child_shared_bank_sites: Option<Vec<(usize, usize)>>,
    packet_child_dedicated_bank: bool,
    packet_child_exchanged_bank_sites: Option<Vec<(usize, usize)>>,
    relax_dead_sink_waw: bool,
    broadcast_reload_limit: usize,
    force_broadcast_reload: bool,
    allow_ordered_store_ties: bool,
    shared_route: Option<[usize; 3]>,
    deep_pointer_mode: &str,
    deep_pointer_prefix: Option<Vec<usize>>,
    deep_pointer_scalar_payload: Option<Vec<[usize; 2]>>,
    packet_address_reuse_prefix: Option<Vec<usize>>,
    packet_address_flow_bias: bool,
    packet_address_full_bias_sites: Option<Vec<(usize, usize)>>,
    _deep_pointer_research_header: Option<usize>,
    pure_cse_classes: Option<Vec<usize>>,
    pure_cse_signature: Option<String>,
    reassociate_gather_xor: bool,
    cached_pair_high: &str,
    index_early_terms: &str,
    select_xor_pushdown: &str,
    // Scheduler, solver and output options.
    cpsat_tuning_json: Option<&str>,
    liveness_detail: Option<String>,
    forced_shifts: Option<Vec<usize>>,
    force_zero_gap: Option<bool>,
    enable_vbroadcast_elimination: Option<bool>,
    run_options_json: Option<String>,
    git_sha: Option<String>,
    comment: Option<String>,
    asap_alap_tightening: &str,
    enable_scratch_tightening: Option<bool>,
    symmetry_precedence_integrated: bool,
    precedence_neutral_horizon: bool,
    scheduling_pressure_policy: &str,
    optional_constraint_groups_to_disable: Option<Vec<OptionalConstraintGroupPy>>,
    enable_cse_groups: Option<bool>,
    enable_trace_ids: Option<bool>,
    verify_same_cycle_scratch: bool,
    export_error_json: bool,
    enable_bulk_move: bool,
    greedy_use_full_bounds: bool,
    enable_const_choice_hint_pass: bool,
    enable_select_choice_hint_pass: bool,
    enable_valu_shift_hint_pass: bool,
    enable_schedule_with_fixed_choices: bool,
    cpsat_deterministic_time: Option<f64>,
    greedy_barriers: &str,
    greedy_priority: &str,
    greedy_stagger_cycles: Option<u32>,
    greedy_groups_in_flight: Option<usize>,
    greedy_split_shift: bool,
    greedy_split_justify_only: bool,
    parallel_mux_displacements: Option<Vec<i32>>,
    greedy_justify: usize,
    pressure_soft_threshold: Option<f64>,
    pressure_critical_threshold: Option<f64>,
    pressure_inflation_threshold: Option<f64>,
    greedy_budget_headroom: usize,
    scratch_size: Option<usize>,
    scratch_constraint: bool,
    scratch_model: &str,
    cpsat_split_shift_hint: bool,
    cpsat_greedy_policy_bounds: bool,
    cpsat_scratch_time: &str,
    greedy_shift_policy: &str,
    greedy_shift_target: Option<usize>,
    greedy_load_priority: &str,
    greedy_flow_priority: &str,
    greedy_select_overflow: &str,
    greedy_select_overflow_limit: Option<usize>,
    greedy_budget_force: &str,
    greedy_alu_priority: &str,
    greedy_const_policy: &str,
    greedy_early_stagger: Option<(usize, u32)>,
    route_lane_sites: Option<Vec<usize>>,
    address_forms: Option<Bound<'py, PyDict>>,
    emit_pauses: bool,
    execution_contract: Option<&str>,
    memory_contract: Option<&str>,
    encoded_gather_depth: Option<usize>,
    encoded_gather_in_place: bool,
    child_arm_banks: Option<Vec<(usize, usize, u8)>>,
    greedy_store_fanout_first: bool,
    packet_grandchild_reload_banks: Option<usize>,
    subprogram_json: Option<&str>,
    packet_grandchild_cpsat_choice: bool,
    packet_grandchild_cpsat_seed_bounded: bool,
    speculative_build: bool,
    origin_certificate_json: Option<&str>,
    origin_speculative: bool,
    greedy_alt_policy: &str,
    window_contract_json: Option<&str>,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyDict>)> {
    use crate::kernel_builder::pipeline::passes::resolve_alt_groups::GreedyAltPolicy;
    use crate::kernel_builder::transform::address_forms::AddressFormKey;
    // Preserve the Python keyword API, but never pass loose experimental switches into the pipeline.
    let debug_ablations = crate::debug_ablations::DebugAblations {
        enable_bulk_move,
        enable_vbroadcast_elimination: enable_vbroadcast_elimination.unwrap_or(false),
        enable_scratch_tightening: use_cpsat && enable_scratch_tightening.unwrap_or(false),
        precedence_neutral_horizon,
        greedy_use_full_bounds: !use_cpsat && greedy_use_full_bounds,
        force_broadcast_reload,
        skip_scratch_conflict_check: !verify_same_cycle_scratch,
        disable_scratch_constraint: !scratch_constraint,
        scratch_time: cpsat_scratch_time.parse().map_err(pyo3::exceptions::PyValueError::new_err)?,
    };
    if debug_ablations.force_broadcast_reload && broadcast_reload_limit == 0 {
        return Err(pyo3::exceptions::PyValueError::new_err("forced broadcast reload requires a positive offer limit"));
    }
    if broadcast_reload_limit != 0 && (!use_cpsat || emit_only || subprogram_json.is_some()) {
        return Err(pyo3::exceptions::PyValueError::new_err("broadcast reload requires whole-kernel CP-SAT"));
    }
    let speculative_build = speculative_build || (origin_speculative && origin_certificate_json.is_some());
    let _trial = speculative_build.then(crate::speculative_build::SpeculativeBuild::enter);
    // Ordinary layout screening only issues greedy trials. The selected CP model can
    // still serve the caller's diagnostics. A speculative CP model has no such identity.
    if speculative_build
        && use_cpsat
        && ["CPSAT_WINDOW_PROBE", "CPSAT_EXPORT_ONLY", "CPSAT_REPLAY_DIR"]
            .iter()
            .any(|key| std::env::var_os(key).is_some())
    {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "model-only export, window probe and replay require a fixed packet-bank plan",
        ));
    }

    let mut address_forms_map = std::collections::BTreeMap::new();
    if let Some(forms) = address_forms {
        for (raw_key, raw_form) in forms.iter() {
            let key = if let Ok(text) = raw_key.cast::<PyString>() {
                text.to_str()?.parse().map_err(pyo3::exceptions::PyValueError::new_err)?
            } else {
                AddressFormKey::Vreg(raw_key.extract::<u32>()?)
            };
            let form = raw_form.extract::<String>()?;
            let value = match form.as_str() {
                "a" => 'a',
                "b" => 'b',
                "c" => 'c',
                "d" => 'd',
                "e" => 'e',
                _ => return Err(pyo3::exceptions::PyValueError::new_err(format!(
                    "address_forms[{key}] = {form:?}: expected 'a', 'b', 'c', 'd' or 'e'"
                ))),
            };
            if address_forms_map.insert(key, value).is_some() {
                return Err(pyo3::exceptions::PyValueError::new_err(format!(
                    "duplicate address_forms key {key}"
                )));
            }
        }
    }
    let cpsat_tuning = crate::cpsat_scheduler::CpsatTuning::from_json(cpsat_tuning_json)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    // These inputs refer to a fixed emitted op graph, while selection can change both its IDs and rows.
    if packet_grandchild_cpsat_choice
        && (forced_shifts.as_ref().is_some_and(|ops| !ops.is_empty())
            || (use_cpsat
                && (!cpsat_tuning.choice_restrictions.is_empty() || cpsat_tuning.makespan_lower_bound.is_some())))
    {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "CP-SAT packet bank selection requires a fixed bank plan for op-specific shifts or certificates",
        ));
    }
    let pressure_thresholds = crate::kernel_builder::config::PressureThresholds {
        soft: pressure_soft_threshold,
        critical: pressure_critical_threshold,
        inflation: pressure_inflation_threshold,
    };
    pressure_thresholds
        .validate()
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let scratch_model = crate::kernel_builder::config::ScratchModel::from_str(scratch_model)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let greedy_barriers = crate::kernel_builder::config::GreedyBarrierMode::from_str(greedy_barriers)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let greedy_priority = crate::kernel_builder::config::GreedyPriorityKind::from_str(greedy_priority)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    crate::kernel_builder::config::check_greedy_shape_combinations(
        greedy_priority,
        greedy_load_priority,
        greedy_flow_priority,
        greedy_alu_priority,
        greedy_select_overflow,
        greedy_select_overflow_limit,
        select_choice,
        enable_select_choice_hint_pass,
        enable_schedule_with_fixed_choices,
    )
    .map_err(pyo3::exceptions::PyValueError::new_err)?;
    crate::kernel_builder::config::check_encoding_option_combinations(
        greedy_priority,
        greedy_early_stagger,
        use_cpsat,
        const_choice,
        select_choice,
        valu_shift,
        enable_const_choice_hint_pass,
        enable_select_choice_hint_pass,
        enable_valu_shift_hint_pass,
        greedy_const_policy,
    )
    .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let greedy_alt_policy = GreedyAltPolicy::parse(greedy_alt_policy).map_err(pyo3::exceptions::PyValueError::new_err)?;
    if window_contract_json.is_some() && !use_cpsat {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "window_contract_json (--window-contract) runs CP-SAT windows: it needs use_cpsat=True",
        ));
    }
    if window_contract_json.is_some() && (emit_only || subprogram_json.is_some()) {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "window_contract_json (--window-contract) cannot be combined with emit_only or subprogram_json",
        ));
    }
    if greedy_alt_policy == GreedyAltPolicy::Tag {
        if !use_cpsat || emit_only || subprogram_json.is_some() || window_contract_json.is_some() {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "--greedy-alt-policy tag requires whole-kernel CP-SAT without emit_only, subprogram_json or --window-contract",
            ));
        }
    } else if use_cpsat && greedy_alt_policy != GreedyAltPolicy::Off {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "greedy_alt_policy (--greedy-alt-policy) is greedy-only: with CP-SAT the solver owns the alternative groups",
        ));
    }
    if let Some(dtime) = cpsat_deterministic_time {
        if !(dtime.is_finite() && dtime > 0.0) {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "cpsat_deterministic_time must be a positive finite number, got {}",
                dtime
            )));
        }
    }
    // Relaxed-scratch reference (analysis only): scratch_size above the machine's 1,536 words,
    // or no CP-SAT scratch constraint (then the greedy and the allocator get an effectively
    // unbounded scratch unless scratch_size says otherwise).
    let scratch_size = match scratch_size {
        Some(words) => words,
        None if debug_ablations.disable_scratch_constraint => crate::kernel_builder::config::UNBOUNDED_SCRATCH_WORDS,
        None => crate::kernel_builder::config::SCRATCH_SIZE,
    };
    if scratch_size < 2 * VLEN {
        return Err(pyo3::exceptions::PyValueError::new_err(format!(
            "scratch_size must be at least {} words, got {}",
            2 * VLEN,
            scratch_size
        )));
    }
    if batch_size == 0 || batch_size % VLEN != 0 {
        return Err(pyo3::exceptions::PyValueError::new_err(format!(
            "batch_size must be a positive multiple of VLEN ({}) (got {}). Use e.g. 8, 16, 32.",
            VLEN, batch_size
        )));
    }
    use crate::kernel_builder::config::MAX_TREE_REDUCE_DEPTH;
    let tree_reduce_max_depth = tree_reduce_max_depth.clamp(2, MAX_TREE_REDUCE_DEPTH);
    use crate::kernel_builder::config::{ProblemSpec, CompilerConfig, PressurePolicyKind};
    let pressure_policy_kind = match scheduling_pressure_policy {
        "greedy" => PressurePolicyKind::Greedy,
        "throttled" => PressurePolicyKind::PressureThrottled,
        "gated" => PressurePolicyKind::PressureGated,
        "adaptive" => PressurePolicyKind::Adaptive,
        "cascade" => PressurePolicyKind::Cascade,
        other => {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "Invalid scheduling_pressure_policy '{}': must be 'greedy', 'throttled', 'gated', 'adaptive', or 'cascade'",
                other
            )));
        }
    };
    // Emission options.
    let index_form = crate::kernel_builder::config::IndexForm::from_str(index_form)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let index_early_terms = match index_early_terms {
        "none" => crate::kernel_builder::config::IndexEarlyTerms::None,
        "final" => crate::kernel_builder::config::IndexEarlyTerms::Final,
        "first-gather" => crate::kernel_builder::config::IndexEarlyTerms::FirstGather,
        other => {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "Invalid index_early_terms '{}': must be 'none', 'final' or 'first-gather'",
                other
            )))
        }
    };
    let select_xor_pushdown = match select_xor_pushdown {
        "none" => crate::kernel_builder::config::SelectXorPushdown::None,
        "first-pass" => crate::kernel_builder::config::SelectXorPushdown::FirstPass,
        "all" => crate::kernel_builder::config::SelectXorPushdown::All,
        other => {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "Invalid select_xor_pushdown '{}': must be 'none', 'first-pass' or 'all'",
                other
            )))
        }
    };
    let cached_select = crate::kernel_builder::config::CachedSelect::from_str(cached_select)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let select_bit_source =
        crate::kernel_builder::config::SelectBitSource::from_str(select_bit_source)
            .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let depth4_select_after_wrap_only = match depth4_select_rounds {
        "all" => false,
        "after-wrap" => true,
        other => {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "Invalid depth4_select_rounds '{}': must be 'all' or 'after-wrap'",
                other
            )));
        }
    };
    let access_plan = match emission_plan {
        None => None,
        Some(rows) => {
            if cached_select != crate::kernel_builder::config::CachedSelect::Standard
                || depth4_select_after_wrap_only
            {
                return Err(pyo3::exceptions::PyValueError::new_err(
                    "emission_plan chooses the tree access of every round and group; do not combine it \
                     with cached_select or depth4_select_rounds",
                ));
            }
            let parsed: Result<Vec<Vec<_>>, String> = rows
                .iter()
                .map(|row| {
                    row.iter()
                        .map(|name| crate::kernel_builder::config::AccessEncoding::from_str(name))
                        .collect()
                })
                .collect();
            Some(parsed.map_err(pyo3::exceptions::PyValueError::new_err)?)
        }
    };

    let transforms: Vec<crate::kernel_builder::config::TransformKind> = transform
        .unwrap_or_default()
        .iter()
        .map(|t| crate::kernel_builder::config::TransformKind::from_str(t))
        .collect::<Result<_, _>>()
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let values_only = values_only.unwrap_or_else(|| {
        !transforms.contains(&crate::kernel_builder::config::TransformKind::ValuesOnly)
    });
    let transform_access_plan = match transform_plan {
        None => None,
        Some(rows) => {
            let parsed: Result<Vec<Vec<_>>, String> = rows
                .iter()
                .map(|row| {
                    row.iter()
                        .map(|name| crate::kernel_builder::config::AccessEncoding::from_str(name))
                        .collect()
                })
                .collect();
            Some(parsed.map_err(pyo3::exceptions::PyValueError::new_err)?)
        }
    };

    let config = KernelConfig {
        spec: ProblemSpec {
            forest_height,
            n_nodes,
            batch_size,
            rounds,
            enable_debug: false,
            enable_trace_ids: enable_trace_ids.unwrap_or(false),
            enable_lazy_partition: false,
            partition_frequency: 3,
            enable_partition_stores: false,
            enable_pseudo_consts: false,
            enable_add_imm: true,
            enable_const_load: true,
            enable_const_alu: true,
            max_alu_depth: None,
            tree_reduce_max_depth,
            merge_hash_stages,
            emit_pause_op: execution_contract == Some("per-yield"),
            index_form,
            prune_dead_index,
            values_only,
            memory_contract: memory_contract
                .map(crate::kernel_builder::memory_contract::MemoryContract::from_json)
                .transpose()
                .map_err(pyo3::exceptions::PyValueError::new_err)?
                .unwrap_or_else(crate::kernel_builder::memory_contract::benchmark::frame_preserving),
            cached_select,
            select_bit_source,
            depth4_select_after_wrap_only,
            access_plan,
            packet_groups,
            packet_levels,
            packet_records: packet_records.map(serde_json::from_str).transpose()
                .map_err(|err| pyo3::exceptions::PyValueError::new_err(format!("invalid packet_records: {err}")))?
                .unwrap_or_default(),
            packet_third_level_groups,
            packet_child_first: packet_layout == "child-first",
            packet_strided_selects: packet_strided_select.into_iter()
                .chain(packet_strided_selects.into_iter().flatten()).collect(),
            align_packets: match packet_layout {
                "packed" | "child-first" => false,
                "aligned" => true,
                _ => return Err(pyo3::exceptions::PyValueError::new_err("packet_layout must be packed, child-first or aligned")),
            },
            raw_root_groups,
            shallow_packet_groups: shallow_packet_groups.unwrap_or_default(),
            packet_family_exclude: packet_family_exclude.unwrap_or_default(),
            shallow_scratch_groups: _shallow_scratch_groups.unwrap_or_default(),
            shallow_scratch_fma_leaves: _shallow_scratch_fma_leaves,
            shallow_scratch_polynomial_bits: _shallow_scratch_polynomial_bits,
            shallow_scratch_polynomial_early: _shallow_scratch_polynomial_early,
            select_choice_forms: _select_choice_forms,
            reassociate_gather_xor,
            cached_pair_high_broadcast: match cached_pair_high {
                "sum" => false,
                "broadcast" => true,
                _ => return Err(pyo3::exceptions::PyValueError::new_err("cached_pair_high must be sum or broadcast")),
            },
            deep_pointer_mode: crate::kernel_builder::config::DeepPointerMode::from_options(
                deep_pointer_mode, _deep_pointer_research_header)
                .map_err(pyo3::exceptions::PyValueError::new_err)?,
            deep_pointer_prefix,
            deep_pointer_scalar_payload: deep_pointer_scalar_payload.unwrap_or_default(),
            encoded_gather_depth,
            encoded_gather_in_place,
            packet_address_reuse_prefix,
            packet_address_flow_bias,
            packet_address_full_bias_sites: packet_address_full_bias_sites.unwrap_or_default(),
            index_early_terms,
            select_xor_pushdown,
        },
        compiler: CompilerConfig {
            debug_ablations,
            enable_valu_shift,
            enable_ssa_dce: true, // Remove dead code before scheduling (saves cycles, optimizer time, scratch)
            scheduling_pressure_policy: pressure_policy_kind,
            export_error_json,
            enable_const_choice_hint_pass,
            enable_select_choice_hint_pass,
            enable_valu_shift_hint_pass,
            enable_schedule_with_fixed_choices,
            greedy_barriers,
            greedy_priority,
            greedy_stagger_cycles: greedy_stagger_cycles
                .unwrap_or(crate::kernel_builder::config::DEFAULT_GREEDY_STAGGER_CYCLES),
            greedy_groups_in_flight: greedy_groups_in_flight
                .unwrap_or(crate::kernel_builder::config::DEFAULT_GREEDY_GROUPS_IN_FLIGHT),
            greedy_split_shift,
            greedy_split_justify_only,
            parallel_mux_displacements,
            greedy_justify_iterations: greedy_justify,
            pressure_thresholds,
            greedy_budget_headroom,
            scratch_size,
            scratch_model,
            cpsat_split_shift_hint,
            cpsat_greedy_policy_bounds,
            window_spec_json: window_contract_json.map(str::to_string),
            transforms,
            transform_batch_size: Some(batch_size),
            transform_n_nodes: Some(n_nodes),
            // The greedy build sets the header promise from its spec (build_and_schedule_greedy).
            transform_header: None,
            early_branch_bit_groups,
            affine_packet_limit,
            pointer_immediate_limit,
            retain_index_header_lane,
            select_choice_forms: _select_choice_forms,
            two_bit_path_prefix,
            address_forms: address_forms_map,
            transform_access_plan,
            route_lane_site,
            pack_xor_prefix,
            child_arm_banks: child_arm_banks.unwrap_or_default(),
            packet_grandchild_bank_limit,
            packet_grandchild_bank_sites,
            packet_grandchild_shared_sink,
            packet_bank_payload_select_groups: packet_bank_payload_select_groups.unwrap_or_default(),
            packet_bank_register_select_groups: packet_bank_register_select_groups.unwrap_or_default(),
            packet_grandchild_reload_banks,
            packet_grandchild_cpsat_choice,
            packet_grandchild_cpsat_seed_bounded,
            packet_child_dedicated_bank,
            packet_child_exchanged_bank_sites: packet_child_exchanged_bank_sites.unwrap_or_default(),
            relax_dead_sink_waw,
            broadcast_reload_limit,
            allow_ordered_store_ties,
            packet_child_shared_bank_sites: packet_child_shared_bank_sites.unwrap_or_default(),
            shared_route,
            route_lane_sites,
            pure_cse_classes,
            pure_cse_signature,
            greedy_shift_policy: crate::kernel_builder::config::GreedyShiftPolicyKind::from_str(
                greedy_shift_policy,
            )
            .map_err(pyo3::exceptions::PyValueError::new_err)?,
            greedy_shift_target,
            greedy_load_priority: match greedy_load_priority {
                "key" => crate::kernel_builder::ssa_greedy::LoadPriority::Key,
                "tail" => crate::kernel_builder::ssa_greedy::LoadPriority::Tail,
                "final-last" => crate::kernel_builder::ssa_greedy::LoadPriority::FinalLast,
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_load_priority '{}': must be 'key', 'tail' or 'final-last'",
                        other
                    )))
                }
            },
            greedy_flow_priority: match greedy_flow_priority {
                "key" => crate::kernel_builder::ssa_greedy::FlowPriority::Key,
                "feeds-load-first" => crate::kernel_builder::ssa_greedy::FlowPriority::FeedsLoadFirst,
                "chain-first" => crate::kernel_builder::ssa_greedy::FlowPriority::ChainFirst,
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_flow_priority '{}': must be 'key', 'feeds-load-first' or 'chain-first'",
                        other
                    )))
                }
            },
            greedy_early_stagger: greedy_early_stagger
                .map(|(groups, cycles)| crate::kernel_builder::ssa_greedy::EarlyStagger { groups, cycles }),
            // Set for greedy-only builds below, from the forced modes.
            greedy_forced: Default::default(),
            greedy_const_policy: match greedy_const_policy {
                "default" => crate::kernel_builder::ssa_greedy::ConstPolicy::Default,
                "alu-first" => crate::kernel_builder::ssa_greedy::ConstPolicy::AluFirst,
                "alu-when-load-full" => crate::kernel_builder::ssa_greedy::ConstPolicy::AluWhenLoadFull,
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_const_policy '{}': must be 'default', 'alu-first' or 'alu-when-load-full'",
                        other
                    )))
                }
            },
            greedy_store_fanout_first,
            greedy_alt_policy,
            greedy_alu_priority: match greedy_alu_priority {
                "key" => crate::kernel_builder::ssa_greedy::AluPriority::Key,
                "native-first" => crate::kernel_builder::ssa_greedy::AluPriority::NativeFirst,
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_alu_priority '{}': must be 'key' or 'native-first'",
                        other
                    )))
                }
            },
            greedy_budget_force: match greedy_budget_force {
                "same-cycle" => crate::kernel_builder::ssa_greedy::BudgetForce::SameCycle,
                "stall" => crate::kernel_builder::ssa_greedy::BudgetForce::Stall,
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_budget_force '{}': must be 'same-cycle' or 'stall'",
                        other
                    )))
                }
            },
            greedy_select_overflow: match greedy_select_overflow {
                "never" => crate::kernel_builder::ssa_greedy::SelectOverflow::Never,
                "valu" => crate::kernel_builder::ssa_greedy::SelectOverflow::Valu {
                    limit: greedy_select_overflow_limit,
                },
                "valu2" => crate::kernel_builder::ssa_greedy::SelectOverflow::Valu2 {
                    limit: greedy_select_overflow_limit,
                },
                other => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "Invalid greedy_select_overflow '{}': must be 'never', 'valu' or 'valu2'",
                        other
                    )))
                }
            },
        },
    };
    crate::kernel_builder::memory_contract::benchmark::check_record(&config.spec.memory_contract)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    crate::kernel_builder::memory_contract::benchmark::check_declared_shape(
        &config.spec.memory_contract,
        crate::kernel_builder::memory_contract::benchmark::HeaderShape {
            rounds: config.spec.rounds,
            n_nodes: config.spec.n_nodes,
            batch_size: config.spec.batch_size,
            forest_height: config.spec.forest_height,
        },
    )
    .map_err(pyo3::exceptions::PyValueError::new_err)?;
    config
        .check_transforms()
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    config
        .spec
        .check_access_plan()
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    config
        .spec
        .check_critical_path_options()
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    let (pointer_active, deep_pointer_available, deep_pointer_selected) = config.spec.deep_pointer_plan();
    let mut deep_pointer_start_prefix = vec![0; rounds];
    for (round, states) in pointer_active.windows(2).enumerate() {
        deep_pointer_start_prefix[round + 1] = states[0].iter().zip(&states[1])
            .take_while(|(previous, current)| !**previous && **current)
            .count();
    }
    let scratch_relaxed = config.compiler.is_relaxed_scratch();
    if scratch_relaxed {
        // Keep the protected names in sync with kernel_build_args.NORMAL_KERNEL_PATHS.
        let output_basename = output_json.as_deref().and_then(|path| {
            std::path::Path::new(path).file_name().and_then(|name| name.to_str())
        });
        if matches!(
            output_basename,
            Some("scheduler_output.json" | "kernel_to_validate.json"
                | "kernel_upstream_check.json" | "scheduler_output_upstream_check.json")
        ) {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "Relaxed scratch requires an output_json path separate from normal kernel artifacts.",
            ));
        }
    }
    if scratch_relaxed && verbose {
        println!(
            "RELAXED SCRATCH (analysis only): scratch_size={} words{}; the kernel is NOT valid on \
             the {}-word machine.",
            scratch_size,
            if !debug_ablations.disable_scratch_constraint { "" } else { ", no CP-SAT scratch constraint" },
            crate::kernel_builder::config::SCRATCH_SIZE
        );
    }

    let mut builder = SsaTickTockKernelBuilder::new(config);
    // Sub-program entry point: schedule only this cut of the program (CP-SAT only).
    if let Some(cut) = subprogram_json {
        if !use_cpsat || emit_only {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "subprogram_json schedules a cut with CP-SAT: it needs use_cpsat=True and not emit_only",
            ));
        }
        let spec: crate::kernel_builder::subprogram::SubprogramSpec = serde_json::from_str(cut)
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(format!("subprogram_json: {}", e)))?;
        builder.subprogram = Some(spec);
    }
    builder.origin_certificate = origin_certificate_json.map(
        crate::kernel_builder::transform::origin_delta::Certificate::from_json
    ).transpose().map_err(pyo3::exceptions::PyValueError::new_err)?;
    builder.cpsat_deterministic_time = cpsat_deterministic_time;
    builder.cpsat_tuning = cpsat_tuning;
    if emit_only {
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

        let output = output_json.ok_or_else(|| {
            pyo3::exceptions::PyValueError::new_err("emit_only requires output_json")
        })?;
        let compiler = builder.config.compiler.clone();
        let program = builder.build_checked()
            .map_err(|err| pyo3::exceptions::PyValueError::new_err(err.to_string()))?;
        let restored_placements = builder.restored_packet_placement_windows(&program);
        let mut ctx = PipelineContext::new(program, PipelineConfig {
            verbose,
            compiler: crate::kernel_builder::config::CompilerConfig {
                transform_batch_size: Some(batch_size),
                transform_n_nodes: Some(n_nodes),
                ..compiler.clone()
            },
            ..Default::default()
        });
        ctx.tree_access = builder.take_tree_access_transform_input();
        ctx.restored_affine_tree = builder.restored_affine_tree();
        ctx.run_unplaced_pipeline(compiler.enable_ssa_dce)
            .map_err(pyo3::exceptions::PyValueError::new_err)?;
        if let Some(certificate) = &builder.origin_certificate {
            ctx.apply_origin_certificate(certificate)
                .map_err(pyo3::exceptions::PyValueError::new_err)?;
        }
        let mut graph = crate::schedule_output::unplaced_ssa_json(
            &ctx.ops, forest_height, n_nodes, batch_size, rounds,
        );
        let aliases: std::collections::BTreeMap<_, Vec<_>> = ctx.vector_group_lanes.iter()
            .map(|(vector, lanes)| (vector.id, lanes.iter().map(|lane| lane.id).collect()))
            .collect();
        graph["vector_group_lanes"] = serde_json::json!(aliases);
        if compiler.parallel_mux_displacements.is_some() {
            graph["transform_sites"] = serde_json::json!(ctx.transform_sites);
        }
        if let Some(choice) = &ctx.packet_bank_selection {
            graph["packet_bank_selection"] = serde_json::json!(choice);
        }
        if !restored_placements.is_empty() {
            graph["restored_packet_placement_windows"] = serde_json::json!(restored_placements);
        }
        let spec = &builder.config.spec;
        let mut consumers = Vec::new();
        for round in 0..spec.rounds {
            let depth = spec.round_depth(round);
            if depth > 0 {
                for group in 0..spec.n_groups() {
                    if spec.raw_gather_site(round, group) {
                        consumers.push((depth, round, group));
                    }
                }
            }
        }
        let full_bias_sites: Vec<_> = (0..spec.rounds)
            .flat_map(|round| {
                (0..spec.n_groups())
                    .filter(move |&group| spec.packet_address_full_bias_eligible(round, group))
                    .map(move |group| (round, group))
            })
            .collect();
        graph["packet_address_full_bias_candidates"] = serde_json::json!(full_bias_sites);
        graph["raw_gather_consumers"] = serde_json::json!(consumers);
        std::fs::write(output, graph.to_string())
            .map_err(|err| pyo3::exceptions::PyIOError::new_err(err.to_string()))?;
        return Ok((PyList::empty(py), PyDict::new(py)));
    }

    if use_cpsat && !builder.config.compiler.enable_ssa_dce {
        return Err(pyo3::exceptions::PyRuntimeError::new_err(
            "CP-SAT requires DCE; enable_ssa_dce must be true when use_cpsat is true.",
        ));
    }

    if verbose {
        println!(
            "Building SSA kernel{}...",
            if use_cpsat { " (CP-SAT)" } else { "" }
        );
    }

    let const_choice_mode = crate::cpsat_scheduler::ConstChoiceMode::from_str(const_choice)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e))?;
    let select_choice_mode = crate::cpsat_scheduler::SelectChoiceMode::from_str(select_choice)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e))?;
    let valu_shift_mode = crate::cpsat_scheduler::ValuShiftMode::from_str(valu_shift)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e))?;

    let forced_shifts_set: Option<std::collections::HashSet<usize>> =
        forced_shifts.map(|v| v.into_iter().collect());
    let force_zero_gap = force_zero_gap.unwrap_or(false);
    let asap_alap_tightening = crate::cpsat_scheduler::AsapAlapTightening::from_str(asap_alap_tightening)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e))?;
    let enable_cse_groups = enable_cse_groups.unwrap_or(true);
    let disable_optional_set: Option<HashSet<OptionalConstraintGroup>> =
        optional_constraint_groups_to_disable.map(|v| v.into_iter().map(|p| p.inner).collect());
    let result = if use_cpsat {
        builder
            .build_and_schedule_cpsat(
                cpsat_time_limit,
                verbose,
                enable_valu_shift,
                per_section_optimize_secs,
                forced_shifts_set,
                const_choice_mode,
                select_choice_mode,
                valu_shift_mode,
                force_zero_gap,
                asap_alap_tightening,
                symmetry_precedence_integrated,
                disable_optional_set,
                enable_cse_groups,
            )
            .map_err(|e| kernel_build_error_to_py("SSA CP-SAT build failed", e))?
    } else {
        // Forced encodings must take effect without CP-SAT too (they used to be ignored).
        use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
        use crate::types::{ConstChoiceEncoding, SelectChoiceEncoding};
        builder.config.compiler.greedy_forced = crate::kernel_builder::config::GreedyForcedChoices {
            const_choice: match const_choice_mode {
                ConstChoiceMode::Optimize => None,
                ConstChoiceMode::ForceAddImm => Some(ConstChoiceEncoding::AddImm),
                ConstChoiceMode::ForceLoad => Some(ConstChoiceEncoding::Load),
            },
            select_choice: match select_choice_mode {
                SelectChoiceMode::Optimize => None,
                SelectChoiceMode::ForceFma => Some(SelectChoiceEncoding::Fma),
                SelectChoiceMode::ForceVselect => Some(SelectChoiceEncoding::Vselect),
            },
            valu_shift: match valu_shift_mode {
                ValuShiftMode::Optimize => None,
                ValuShiftMode::ForceAlu => Some(true),
                ValuShiftMode::ForceValu => Some(false),
            },
        };
        let enable_valu_shift = builder.config.compiler.enable_valu_shift;
        // A forced shift is a statement about the kernel's encoding, so the greedy-only build
        // honours it as well. The mode travels with the set: it applies only under `optimize`
        // (decided in `PipelineConfig::forced_shift_ids`, for both pipelines).
        builder.greedy_forced_shifts = forced_shifts_set;
        builder.greedy_valu_shift_mode = valu_shift_mode;
        builder
            .build_and_schedule_greedy(enable_valu_shift, None, verbose)
            .map_err(|e| kernel_build_error_to_py("SSA build failed", e))?
    };

    if verbose {
        println!(
            "SSA kernel: schedule length {} (scheduled cycles, without the pause bundles; not the benchmark count), {} ops, {} VRegs, peak_live={}, max_addr={}, valu_shifted={}",
            result.cycles,
            result.ops.len(),
            result.vreg_count,
            result.address_result.peak_live,
            result.address_result.max_addr,
            result.valu_shifted
        );
        let empty = empty_cycles(&result.ops, &[], result.cycles);
        if !empty.is_empty() {
            const MAX_SHOW: usize = 25;
            let show: Vec<String> = empty
                .iter()
                .take(MAX_SHOW)
                .map(|c| c.to_string())
                .collect();
            let rest = empty.len().saturating_sub(MAX_SHOW);
            if rest > 0 {
                println!(
                    "  Empty scheduled cycles: {} at {} (suboptimal; first {} shown)",
                    empty.len(),
                    show.join(", ") + &format!(" ... and {} more", rest),
                    MAX_SHOW
                );
            } else {
                println!("  Empty scheduled cycles: {} at {}", empty.len(), show.join(", "));
            }
            if let (Some(ec), Some(true)) = (result.empty_cycle_count, result.makespan_driven_by_capacity) {
                if ec > 0 {
                    let last_op_cycle_plus_one = result.cycles.saturating_sub(ec);
                    println!(
                        "  Scheduled makespan is driven by capacity lower bound ({}); last op cycle+1 = {}.",
                        result.cycles, last_op_cycle_plus_one
                    );
                }
            }
        }
    }

    // Emit scheduled ops (one bundle per cycle; do not elide empty cycles)
    let scheduled = emit_scheduled(py, &result.ops, result.cycles)?;

    // Execution contract (an input): which pause observability the kernel must provide.
    //  * "per-yield-wrapped" (default; `emit_pauses=true`): the schedule between a leading and a
    //    trailing standalone `pause` bundle, as before.
    //  * "graded" (`emit_pauses=false`): no pause (the upstream tests run enable_pause = False and
    //    compare only the final memory).
    //  * "per-yield": the pause is an op of the SSA program (`ProblemSpec::emit_pause_op`), ordered
    //    by memory edges and placed by the scheduler like any other FLOW op; nothing is added here.
    //  * "per-yield-postpass" (legacy fallback): one pause is enough for the two yields of reference_kernel2: run() #1 stops at
    //    it and run() #2 runs to the end of the program. A bundle commits all its slots before the
    //    pause parks the core, so the pause must sit in a bundle strictly before the first bundle
    //    holding any store (a store in the pause's own bundle would already be observed at
    //    yield 0), and may share that bundle's other engines but needs a free FLOW slot; without
    //    one it becomes a standalone leading bundle. Every store counts as observed (a safe
    //    superset of the stores that may write the compared values and indices; an exact window
    //    needs the memory-location analysis, which the lowered ops do not carry).
    let contract = match execution_contract {
        Some(c) => c.to_string(),
        None => (if emit_pauses { "per-yield-wrapped" } else { "graded" }).to_string(),
    };
    if !["graded", "per-yield", "per-yield-postpass", "per-yield-wrapped"].contains(&contract.as_str()) {
        return Err(pyo3::exceptions::PyValueError::new_err(format!(
            "unknown execution_contract {contract:?}; expected graded, per-yield, per-yield-postpass or per-yield-wrapped"
        )));
    }
    let pause_slot = || -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(py, &["pause".into_pyobject(py).unwrap().into_any()])
    };
    let standalone = || -> PyResult<Bound<'py, PyDict>> {
        let d = PyDict::new(py);
        d.set_item("flow", PyList::new(py, &[pause_slot()?])?)?;
        Ok(d)
    };
    let mut flow_used = vec![0usize; result.cycles];
    let mut first_store = usize::MAX;
    for op in result.ops.iter() {
        let c = op.cycle;
        if c < 0 || (c as usize) >= result.cycles {
            continue;
        }
        let c = c as usize;
        if op.engine == Engine::Flow {
            flow_used[c] += 1;
        }
        if op.engine == Engine::Store {
            first_store = first_store.min(c);
        }
    }
    let mut lead_standalone = contract == "per-yield-wrapped";
    let trail_standalone = contract == "per-yield-wrapped";
    let mut pause_cycles: Vec<usize> = Vec::new();
    if contract == "per-yield-postpass" {
        let pause0 = if first_store != usize::MAX {
            (0..first_store).find(|&c| flow_used[c] == 0)
        } else {
            None
        };
        match pause0 {
            Some(c) => {
                let bundle = scheduled.get_item(c)?;
                let bundle = bundle.downcast::<PyDict>()?;
                if !bundle.contains("flow")? {
                    bundle.set_item("flow", PyList::empty(py))?;
                }
                bundle.get_item("flow")?.unwrap().downcast::<PyList>()?.append(pause_slot()?)?;
                pause_cycles.push(c);
            }
            None => lead_standalone = true,
        }
    }
    let instrs = PyList::empty(py);
    if lead_standalone {
        instrs.append(standalone()?)?;
    }
    for item in scheduled.iter() {
        instrs.append(item)?;
    }
    if trail_standalone {
        instrs.append(standalone()?)?;
    }
    let pause_bundles = lead_standalone as usize + trail_standalone as usize;

    // Build stats dict
    let stats = PyDict::new(py);
    stats.set_item("cycles", result.cycles)?;
    stats.set_item("emit_pauses", contract != "graded")?;
    stats.set_item("execution_contract", contract.as_str())?;
    stats.set_item("pause_bundles", pause_bundles)?;
    stats.set_item("pause_ops", match contract.as_str() { "graded" => 0, "per-yield" | "per-yield-postpass" => 1, _ => 2 })?;
    stats.set_item("pause_cycles", pause_cycles)?;
    stats.set_item("vreg_count", result.vreg_count)?;
    stats.set_item("peak_live", result.address_result.peak_live)?;
    // Peak of the per-section scratch check on the greedy schedule and the allocator's peak
    // of the allocatable values (fixed values such as the zero word excluded): equal on the
    // phase timeline when the check counts what address assignment counts.
    stats.set_item("section_check_peak", result.section_check_peak)?;
    stats.set_item(
        "allocator_peak_words",
        result.address_result.pool_peaks.as_ref().map(|p| p.words),
    )?;
    stats.set_item("max_addr", result.address_result.max_addr)?;
    stats.set_item("budget_exceeded", result.budget_exceeded)?;
    stats.set_item("greedy_justify_summary", result.greedy_justify_summary.clone())?;
    stats.set_item("scratch_size", result.address_result.budget)?;
    stats.set_item("scratch_constraint", scratch_constraint)?;
    stats.set_item("relaxed_scratch", result.scratch_relaxed)?;
    if let Some(b) = result.cpsat_scratch_budget {
        stats.set_item("cpsat_scratch_budget", b)?;
    }
    stats.set_item("valu_shifted", result.valu_shifted)?;
    // Sites each `--transform` rewrote, in order: callers decide from the outcome (e.g. whether
    // values-only removed the index stores), not from the request.
    let transform_sites = PyList::empty(py);
    for (name, sites) in &result.transform_sites {
        transform_sites.append((name.as_str(), *sites))?;
    }
    stats.set_item("transform_sites", transform_sites)?;
    if let Some(choice) = &result.packet_bank_selection {
        let report = PyDict::new(py);
        report.set_item("reload_cap", choice.reload_cap)?;
        report.set_item("used_reload_windows", choice.used_reload_windows)?;
        report.set_item("child_sites", &choice.child_sites)?;
        report.set_item("palettes", choice.palettes)?;
        report.set_item("child_route_budget", choice.child_route_budget)?;
        report.set_item("source_order_route_scratch_words", choice.source_order_route_scratch_words)?;
        report.set_item("projected_issue_pressure", choice.projected_issue_pressure)?;
        report.set_item("deterministic_time", choice.deterministic_time)?;
        stats.set_item("packet_bank_selection", report)?;
    }
    stats.set_item("deep_pointer_available", deep_pointer_available)?;
    stats.set_item("deep_pointer_selected", deep_pointer_selected)?;
    stats.set_item("deep_pointer_start_prefix", deep_pointer_start_prefix)?;
    stats.set_item("two_bit_path_candidates", &result.two_bit_path_candidates)?;
    stats.set_item("early_branch_bit_sites", &result.early_branch_bit_sites)?;
    let route = &result.route_lane_report;
    stats.set_item("route_lane_sites", (0..route.candidates.len()).collect::<Vec<_>>())?;
    stats.set_item("route_lane_candidates", &route.candidates)?;
    stats.set_item("route_lane_requested", route.requested)?;
    stats.set_item("route_lane_selected", route.selected)?;
    stats.set_item("route_lane_selected_source", route.selected_source())?;
    if let Some(report) = &result.shared_route_report {
        stats.set_item("shared_route_families", report.three_reader_families)?;
        stats.set_item("shared_route_candidates", &report.candidates)?;
        stats.set_item("shared_route_blocked", &report.blocked)?;
        let cycles: std::collections::HashMap<_, _> = result.ssa_ops.iter().flatten()
            .filter_map(|op| Some((op.dest?.id, op.cycle)))
            .collect();
        let issue: Vec<Vec<_>> = report.candidates.iter().map(|(dests, _)| {
            dests.iter().map(|dest| cycles.get(dest).copied()).collect()
        }).collect();
        stats.set_item("shared_route_issue", issue)?;
        let routed: std::collections::HashSet<_> = result.ssa_ops.iter().flatten()
            .filter(|op| op.writes_memory() && matches!(
                op.mem_loc.map(|loc| loc.offset), Some(crate::types::MemOffset::Pair { .. })
            ))
            .filter_map(|op| op.srcs.first()?.as_vreg())
            .collect();
        let address_defs: std::collections::HashSet<_> = result.ssa_ops.iter().flatten()
            .filter(|op| op.opcode == crate::types::Opcode::MultiplyAdd && op.dest
                .and_then(|dest| result.vector_group_lanes.get(&dest))
                .is_some_and(|lanes| lanes.iter().all(|lane| routed.contains(lane))))
            .map(|op| op.id)
            .collect();
        let issued_fmas: Vec<_> = result.ops.iter()
            .filter(|op| address_defs.contains(&op.id)
                && op.engine == crate::types::Engine::Valu
                && matches!(op.slot.first(), Some(crate::types::SlotVal::Str(name)) if name == "multiply_add"))
            .map(|op| op.cycle)
            .collect();
        stats.set_item("shared_route_address_fma_cycles", issued_fmas)?;
    }
    if let Some(requested) = &route.requested_sites {
        stats.set_item("route_lane_requested_sites", requested)?;
        stats.set_item("route_lane_selected_sites", &route.selected_sites)?;
        stats.set_item("route_lane_selected_sources", route.selected_sources())?;
        stats.set_item("route_lane_refused_reason", &route.refused)?;
    }
    if let Some(cse) = &result.pure_cse {
        stats.set_item("pure_cse_candidates", &cse.candidates)?;
        stats.set_item("pure_cse_selected", &cse.selected)?;
        stats.set_item("pure_cse_signature", &cse.signature)?;
    }
    if let Some(ec) = result.empty_cycle_count {
        stats.set_item("empty_cycle_count", ec)?;
    }
    if let Some(md) = result.makespan_driven_by_capacity {
        stats.set_item("makespan_driven_by_capacity", md)?;
    }
    // The solver's lower bound on cycles for these ops (CP-SAT only; equal to `cycles` when the
    // solve was proved optimal for this model).
    stats.set_item("lb_cycles", result.lb_cycles)?;
    stats.set_item("lb_scope", result.lb_scope)?;
    stats.set_item("lb_scope_version", result.lb_scope.map(|_| 1u8))?;
    if let Some(boundary) = &result.subprogram {
        use crate::kernel_builder::subprogram::vreg_name;
        let addr = |v: &crate::types::VReg| result.address_result.vreg_to_addr.get(v).copied();
        let live_ins = PyDict::new(py);
        for (vreg, live_in) in &boundary.live_ins {
            let d = PyDict::new(py);
            d.set_item("ready", live_in.ready)?;
            d.set_item("addr", addr(vreg))?;
            live_ins.set_item(vreg_name(*vreg), d)?;
        }
        let live_outs = PyDict::new(py);
        for vreg in &boundary.live_outs {
            live_outs.set_item(vreg_name(*vreg), addr(vreg))?;
        }
        stats.set_item("subprogram_live_ins", live_ins)?;
        stats.set_item("subprogram_live_outs", live_outs)?;
    }
    if let Some((solve, status)) = &result.cpsat_solve {
        stats.set_item("cpsat_status", format!("{status:?}"))?;
        stats.set_item("cpsat_stop", &solve.stop)?;
        stats.set_item("cpsat_deterministic_time", solve.deterministic_time)?;
        stats.set_item("cpsat_wall_secs", solve.wall_secs)?;
        if let Some(hint) = &solve.issue_hint {
            let phases = PyDict::new(py);
            phases.set_item("target", hint.target)?;
            phases.set_item("projection", &hint.projection)?;
            phases.set_item("completion", hint.completion.as_deref())?;
            phases.set_item("launch_dtime", hint.launch_time)?;
            phases.set_item("projection_dtime", hint.projection_time)?;
            phases.set_item("completion_dtime", hint.completion_time)?;
            phases.set_item("final_dtime", hint.final_time)?;
            phases.set_item("final_started", hint.final_started)?;
            stats.set_item("cpsat_issue_hint", phases)?;
        }
        stats.set_item("cpsat_variables", solve.num_variables)?;
        stats.set_item("cpsat_constraints", solve.num_constraints)?;
    }

    // Add usage accounting as JSON
    let usage_json =
        serde_json::to_string(&result.usage_accounting).unwrap_or_else(|_| "{}".to_string());
    stats.set_item("usage_accounting_json", usage_json)?;

    // Also add summary stats for easy access
    let usage = &result.usage_accounting;
    stats.set_item("usage_total_vregs", usage.total_vregs)?;
    stats.set_item("usage_total_words", usage.total_words)?;
    stats.set_item("usage_peak_live_words", usage.peak_live_words)?;

    // Write output JSON if requested
    if let Some(output_path) = output_json {
        // Default to "full" liveness detail when output is requested
        let detail = liveness_detail
            .as_ref()
            .map(|s| LivenessDetail::from_str(s))
            .unwrap_or(LivenessDetail::Full);

        let mut run_options: serde_json::Map<String, serde_json::Value> = run_options_json
            .as_ref()
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or_default();
        // The actual build's pause shape, whatever the caller recorded: tools that turn
        // scheduled cycles into simulator cycles read these, not a guess from the contract.
        run_options.insert("execution_contract".into(), contract.as_str().into());
        if let Some(choice) = &result.packet_bank_selection {
            run_options.insert("packet_bank_selection".into(), serde_json::json!(choice));
        }
        run_options.insert("pause_bundles".into(), pause_bundles.into());
        run_options.insert(
            "pause_ops".into(),
            (match contract.as_str() { "graded" => 0usize, "per-yield" | "per-yield-postpass" => 1, _ => 2 }).into(),
        );
        // Physical memory replay needs the shape actually used by the build.
        run_options.insert("forest_height".into(), forest_height.into());
        run_options.insert("n_nodes".into(), n_nodes.into());
        run_options.insert("batch_size".into(), batch_size.into());
        run_options.insert("rounds".into(), rounds.into());
        if pointer_immediate_limit != 0 || run_options.contains_key("pointer_immediate_limit") {
            run_options.insert("pointer_immediate_limit".into(), pointer_immediate_limit.into());
        }
        if retain_index_header_lane || run_options.contains_key("retain_index_header_lane") {
            run_options.insert("retain_index_header_lane".into(), retain_index_header_lane.into());
        }
        write_ssa_schedule_json(
            &result,
            &output_path,
            detail,
            Some(serde_json::Value::Object(run_options)),
            git_sha,
            comment,
        )
        .map_err(|e| {
            pyo3::exceptions::PyIOError::new_err(format!("Failed to write output JSON: {}", e))
        })?;
        if verbose {
            println!(
                "Wrote schedule output with usage accounting to {} (liveness: {:?})",
                output_path, detail
            );
        }
    }

    Ok((instrs, stats))
}

// ======================================================================        }
// Bulk-move simulator (load from JSON, run Rust simulator, return result)
// ======================================================================        }

#[derive(serde::Deserialize)]
struct BulkMoveJsonInput {
    total_cycles: usize,
    #[serde(default)]
    ops: Option<Vec<OpBulkMove>>,
    #[serde(default)]
    schedule_constraints: Option<Vec<crate::schedule_constraints::ScheduleConstraint>>,
    /// JSON object keys are strings (op id as string)
    #[serde(default)]
    shifted_alu_cycles: std::collections::HashMap<String, Vec<i32>>,
    /// SSA-level data (same index space as schedule_constraints). Prefer over ops for bulk-move.
    #[serde(default)]
    ssa_cycle_assignments: Option<Vec<i32>>,
    /// SSA ops: id and dep_ids only; cycle comes from ssa_cycle_assignments by index.
    #[serde(default)]
    ssa_ops_bulk_move: Option<Vec<SsaOpBulkMoveIn>>,
}

#[derive(serde::Deserialize)]
struct SsaOpBulkMoveIn {
    id: usize,
    #[serde(default)]
    dep_ids: Vec<usize>,
}

/// Tree-access cost table derived by instantiation (`kernel_builder::transform::cost`).
///
/// Emits the canonical program (root from the shared vector, every other round gathering)
/// with every alternative of every choice site (round at depth 1 to 4, group) built next
/// to it, and reduces each op's liveness to the features of `scripts/emission_structure.py`.
/// The emission options are the context; no tree-access option may be given. Defaults are the
/// structure model's context (merged hash, mirrored index); other contexts may report problems.
///
/// Returns a JSON string: `rule`, `context` (as the Python `Context`), `alternatives` (names
/// and proof ids), `coefficients` (feature -> category -> count, the `CostTable` layout),
/// `sites` (per site: counts of each alternative, the facts the match used and their
/// sources), `resources` (shared setup grouped by the OR of features it lives under) and
/// `problems` (anything that does not fit the feature model; empty when exact).
/// This diagnostic derives the full-output cost table by default.
#[pyfunction]
#[pyo3(signature = (forest_height, n_nodes, batch_size, rounds, *, merge_hash_stages=true, index_form="mirrored", select_bit_source="index", values_only=false))]
pub fn derive_tree_access_cost_table(
    forest_height: usize,
    n_nodes: usize,
    batch_size: usize,
    rounds: usize,
    merge_hash_stages: bool,
    index_form: &str,
    select_bit_source: &str,
    values_only: bool,
) -> PyResult<String> {
    use crate::kernel_builder::config::{IndexForm, ProblemSpec, SelectBitSource};
    let spec = ProblemSpec {
        forest_height,
        n_nodes,
        batch_size,
        rounds,
        merge_hash_stages,
        index_form: IndexForm::from_str(index_form).map_err(pyo3::exceptions::PyValueError::new_err)?,
        select_bit_source: SelectBitSource::from_str(select_bit_source)
            .map_err(pyo3::exceptions::PyValueError::new_err)?,
        values_only,
        ..Default::default()
    };
    let table = crate::kernel_builder::transform::derive_tree_access_costs(&spec)
        .map_err(pyo3::exceptions::PyValueError::new_err)?;
    Ok(table.to_json().to_string())
}

/// Enumerate guarded ordinary packet-table layouts without scheduling them.
#[pyfunction]
pub fn ordinary_packet_layouts(
    forest_height: usize,
    n_nodes: usize,
    batch_size: usize,
    rounds: usize,
    values_only: bool,
    memory_contract: &str,
) -> PyResult<String> {
    use crate::kernel_builder::config::{DeepPointerMode, IndexForm, ProblemSpec, SelectBitSource};
    use crate::kernel_builder::memory_contract::MemoryContract;
    let spec = ProblemSpec {
        forest_height,
        n_nodes,
        batch_size,
        rounds,
        values_only,
        index_form: IndexForm::Mirrored,
        select_bit_source: SelectBitSource::Path,
        memory_contract: MemoryContract::from_json(memory_contract).map_err(pyo3::exceptions::PyValueError::new_err)?,
        ..ProblemSpec::default()
    };
    let rows: Vec<_> = spec.ordinary_packet_layouts().into_iter().map(|candidate| {
        serde_json::json!({
            "packet_groups": candidate.packet_groups,
            "packet_levels": candidate.packet_levels,
            "shallow_packet_groups": candidate.shallow_packet_groups,
            "packet_layout": "child-first",
            "deep_pointer_mode": if candidate.deep_pointer_mode == DeepPointerMode::WindowFlow { "window-flow" } else { "off" },
            "packet_address_reuse_prefix": candidate.packet_address_reuse_prefix,
            "packet_address_flow_bias": candidate.packet_address_flow_bias,
        })
    }).collect();
    Ok(serde_json::json!(rows).to_string())
}

#[derive(serde::Deserialize)]
struct OpBulkMove {
    id: usize,
    cycle: i32,
    #[serde(default)]
    dep_ids: Vec<usize>,
}

/// Run the bulk-move simulator on an SSA schedule JSON file.
///
/// The file must be the output of `build_tick_tock_kernel_ssa(..., output_json=path)` with
/// CP-SAT (so it contains `schedule_constraints` and `shifted_alu_cycles`). Uses the same
/// constraint logic as the CP-SAT model to validate each move.
///
/// Returns a dict with:
/// - "result": "NoEmptyCycles" | "ReachedEnd" | "Blocked"
/// - If ReachedEnd: "original_makespan", "final_makespan", "steps"
/// - If Blocked: "empty_c", "violation_message", "steps"
#[pyfunction]
#[pyo3(signature = (path, verbose=false))]
pub fn run_bulk_move_simulator_from_json<'py>(
    py: Python<'py>,
    path: &str,
    verbose: bool,
) -> PyResult<Bound<'py, PyDict>> {
    use crate::schedule_constraints::{run_bulk_move_simulator, BulkMoveResult};
    use crate::types::{Engine, Opcode, Operand, SsaOp};

    let json_str = std::fs::read_to_string(path).map_err(|e| {
        pyo3::exceptions::PyIOError::new_err(format!("Failed to read {}: {}", path, e))
    })?;
    let input: BulkMoveJsonInput = serde_json::from_str(&json_str).map_err(|e| {
        pyo3::exceptions::PyValueError::new_err(format!(
            "Invalid SSA schedule JSON (need schedule_constraints and ops with id, cycle, dep_ids): {}",
            e
        ))
    })?;

    let constraints = input.schedule_constraints.as_deref().ok_or_else(|| {
        pyo3::exceptions::PyValueError::new_err(
            "JSON has no schedule_constraints (run with CP-SAT and output_json to generate it)",
        )
    })?;

    // Prefer SSA-level data (same index space as constraints); fall back to lowered ops (may mismatch).
    let (ops, mut cycle_assignments) = if let (Some(ssa_ops), Some(ssa_cy)) = (
        input.ssa_ops_bulk_move.as_ref(),
        input.ssa_cycle_assignments.as_ref(),
    ) {
        if ssa_ops.len() != ssa_cy.len() {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "ssa_ops_bulk_move length {} != ssa_cycle_assignments length {}",
                ssa_ops.len(),
                ssa_cy.len()
            )));
        }
        let ops: Vec<SsaOp> = ssa_ops
            .iter()
            .map(|o| {
                let mut op = SsaOp::new(
                    o.id,
                    Engine::Alu,
                    Opcode::Add,
                    None,
                    Vec::<Operand>::new(),
                );
                op.dep_ids = o.dep_ids.iter().copied().collect();
                op
            })
            .collect();
        let cy: Vec<i32> = ssa_cy.clone();
        (ops, cy)
    } else if let Some(lowered_ops) = &input.ops {
        let ops: Vec<SsaOp> = lowered_ops
            .iter()
            .map(|o| {
                let mut op = SsaOp::new(
                    o.id,
                    Engine::Alu,
                    Opcode::Add,
                    None,
                    Vec::<Operand>::new(),
                );
                op.dep_ids = o.dep_ids.iter().copied().collect();
                op
            })
            .collect();
        let cy: Vec<i32> = lowered_ops.iter().map(|o| o.cycle).collect();
        (ops, cy)
    } else {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "JSON has neither ssa_ops_bulk_move/ssa_cycle_assignments nor ops (re-run with CP-SAT and output_json)",
        ));
    };

    let n = ops.len();
    let total_cycles = input.total_cycles as i32;
    let mut shifted_alu_cycles: HashMap<usize, Vec<i32>> = input
        .shifted_alu_cycles
        .into_iter()
        .filter_map(|(k, v)| k.parse::<usize>().ok().map(|id| (id, v)))
        .collect();

    if cycle_assignments.len() != n {
        return Err(pyo3::exceptions::PyValueError::new_err(format!(
            "ops/ssa length {} != cycle_assignments length {}",
            n,
            cycle_assignments.len()
        )));
    }

    let result = run_bulk_move_simulator(
        &ops,
        &mut cycle_assignments[..],
        &mut shifted_alu_cycles,
        constraints,
        total_cycles,
        verbose,
    );

    let out = PyDict::new(py);
    match result {
        BulkMoveResult::NoEmptyCycles => {
            out.set_item("result", "NoEmptyCycles")?;
        }
        BulkMoveResult::ReachedEnd {
            original_max_cycle_plus_one,
            final_max_cycle_plus_one,
            steps,
        } => {
            out.set_item("result", "ReachedEnd")?;
            out.set_item("original_makespan", original_max_cycle_plus_one)?;
            out.set_item("final_makespan", final_max_cycle_plus_one)?;
            out.set_item("steps", steps)?;
        }
        BulkMoveResult::Blocked {
            empty_c,
            violation,
            steps,
        } => {
            out.set_item("result", "Blocked")?;
            out.set_item("empty_c", empty_c)?;
            out.set_item("violation_message", violation.message)?;
            out.set_item("steps", steps)?;
        }
    }
    Ok(out)
}
