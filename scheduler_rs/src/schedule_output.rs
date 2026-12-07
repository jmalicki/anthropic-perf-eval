//! Schedule output formatting and JSON serialization.
//!
//! Pure Rust logic for building the SSA scheduler output JSON (`--output-json`).
//! No PyO3 types; used by the Python FFI layer.

use serde::Serialize;
use std::collections::{HashMap, HashSet};

use crate::address_assign::{
    build_vreg_debug_info, compute_liveness_curve, compute_liveness_summary, CycleLiveness,
    LivenessSummary, VRegDebugInfo,
};

// =============================================================================
// SSA schedule output (build_tick_tock_kernel_ssa output_json)
// =============================================================================

#[derive(Serialize)]
struct SsaScheduleOutput {
    #[serde(skip_serializing_if = "Option::is_none")]
    route_lane_report: Option<serde_json::Value>,
    total_cycles: usize,
    total_ops: usize,
    vreg_count: u32,
    peak_live_words: usize,
    max_addr: i64,
    /// Peak liveness of the allocated values by pool (vectors, scalars, words), fixed VRegs
    /// excluded, under the address allocator's exact conflict rule. Absent when address
    /// assignment did not run (e.g. a JSON exported on an earlier error).
    #[serde(skip_serializing_if = "Option::is_none")]
    scratch_pools: Option<crate::address_assign::PoolPeaks>,
    /// Peak words of the per-section scratch check on the greedy schedule, counted with the
    /// allocator's intervals (`SsaScheduleResult::section_check_peak`). Absent if the check
    /// did not run.
    #[serde(skip_serializing_if = "Option::is_none")]
    section_check_peak: Option<usize>,
    /// Non-fixed words the allocator used, from the first allocatable address to the highest
    /// word of a non-fixed value (fragmentation = this - `scratch_pools.words`). Absent with
    /// `scratch_pools`.
    #[serde(skip_serializing_if = "Option::is_none")]
    scratch_words_used: Option<usize>,
    /// First allocatable scratch address.
    scratch_start_addr: i64,
    budget_exceeded: bool,
    valu_shifted: usize,
    usage_accounting: crate::types::UsageAccounting,
    ops: Vec<OpDebugInfo>,
    vreg_to_addr: std::collections::HashMap<String, i64>,
    liveness_summary: LivenessSummary,
    #[serde(skip_serializing_if = "Option::is_none")]
    vregs: Option<Vec<VRegDebugInfo>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    liveness_curve: Option<Vec<CycleLiveness>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    valu_shift_debug: Option<ValuShiftDebug>,
    #[serde(skip_serializing_if = "Option::is_none")]
    schedule_constraints: Option<Vec<crate::schedule_constraints::ScheduleConstraint>>,
    #[serde(skip_serializing_if = "HashMap::is_empty")]
    shifted_alu_cycles: std::collections::HashMap<usize, Vec<i32>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ssa_cycle_assignments: Option<Vec<i32>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ssa_ops_bulk_move: Option<Vec<SsaOpBulkMoveOut>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    ssa_ops: Option<Vec<SsaOpDebugOut>>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    eliminated_vbroadcast_ops: Vec<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    run_options: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    git_sha: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    comment: Option<String>,
    /// Solver lower bound on cycles for the model used by this build (see `lb_scope`).
    #[serde(skip_serializing_if = "Option::is_none")]
    lb_cycles: Option<usize>,
    /// What `lb_cycles` is a bound on: the emission or a restricted search inside it.
    #[serde(skip_serializing_if = "Option::is_none")]
    lb_scope: Option<&'static str>,
    /// Distinguishes checked scope metadata from older unconditional emission labels.
    #[serde(skip_serializing_if = "Option::is_none")]
    lb_scope_version: Option<u8>,
    /// Scratch words the allocator was allowed (1,536 on the machine). Larger only for the
    /// relaxed-scratch reference, whose kernel is not valid on the machine.
    scratch_size: usize,
    /// True when `scratch_size` exceeds the machine's or the CP-SAT model had no scratch
    /// constraint: this run is an analysis reference, never a recorded result.
    scratch_relaxed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pure_cse: Option<crate::kernel_builder::transform::pure_cse::PureCseReport>,
    /// Scratch budget of the full-kernel CP-SAT model (0 = no scratch constraint). CP-SAT only.
    #[serde(skip_serializing_if = "Option::is_none")]
    cpsat_scratch_budget: Option<usize>,
    /// Vector group key/alias VReg id → lane VReg ids, in lane order. Always written (even
    /// when empty) so checkers can tell "no groups" from "JSON predates this field".
    vector_group_lanes: std::collections::BTreeMap<u32, Vec<u32>>,
    /// A cut sub-program's boundary (`kernel_builder::subprogram`): live-ins with their ready
    /// cycle and scratch address, live-outs with their address. Absent for a whole kernel, so
    /// a kernel's JSON is unchanged. Replay tools seed the live-ins' words from it.
    #[serde(skip_serializing_if = "Option::is_none")]
    subprogram: Option<SubprogramOut>,
}

#[derive(Serialize)]
struct SubprogramOut {
    /// Value name (`v12_v`) -> `{ready, addr}`.
    live_ins: std::collections::BTreeMap<String, serde_json::Value>,
    /// Value name -> scratch address after the last cycle.
    live_outs: std::collections::BTreeMap<String, Option<i64>>,
}

pub(crate) fn unplaced_ssa_json(
    ops: &[crate::types::SsaOp], forest_height: usize, n_nodes: usize, batch_size: usize, rounds: usize,
) -> serde_json::Value {
    let auxiliary_uses: Vec<_> = ops
        .iter()
        .filter_map(|op| {
            let reads: Vec<_> = op
                .keep_live
                .iter()
                .flatten()
                .chain(op.delta_vreg.iter())
                .map(|reg| format!("v{}_{}", reg.id, if reg.is_scalar() { "s" } else { "v" }))
                .collect();
            (!reads.is_empty() || op.trace_id.is_some()).then(|| serde_json::json!({
                "op": op.id,
                "reads": reads,
                "observed": op.trace_id.is_some(),
            }))
        })
        .collect();
    serde_json::json!({
        "ssa_placement": "unplaced",
        "ssa_ops": serialize_ssa_ops(ops),
        "auxiliary_uses": auxiliary_uses,
        "run_options": {"forest_height": forest_height, "n_nodes": n_nodes, "batch_size": batch_size, "rounds": rounds},
    })
}

fn serialize_ssa_ops(ssa_ops: &[crate::types::SsaOp]) -> Vec<SsaOpDebugOut> {
    use crate::types::{Opcode, Operand, VRegWidth};

    // Values some op produces: what an ALU alternative's operands must be for the model.
    let produced: HashSet<i64> = ssa_ops.iter().filter_map(|op| op.produces_constant).collect();
    // The producer the model resolves a value to: the FIRST op (in op order) that produces it.
    let mut producer: HashMap<i64, usize> = HashMap::new();
    for op in ssa_ops.iter() {
        if let Some(v) = op.produces_constant {
            producer.entry(v).or_insert(op.id);
        }
    }
    ssa_ops
        .iter()
        .map(|op| {
            let srcs: Vec<SsaOperandOut> = op
                .srcs
                .iter()
                .map(|src| match src {
                    Operand::VReg(vreg) => SsaOperandOut::VReg {
                        id: vreg.id,
                        width: match vreg.width {
                            VRegWidth::Scalar => "scalar".to_string(),
                            VRegWidth::Vector => "vector".to_string(),
                        },
                    },
                    Operand::Imm(val) => SsaOperandOut::Imm(*val),
                })
                .collect();

            let source_info = op.source_info.as_ref().map(|info| SsaSourceInfoOut {
                round: info.round,
                phase: Some(info.phase.as_str().to_string()),
                group: info.group,
                tree_depth: info.tree_depth,
                iter: info.iter,
            });
            let is_select = op.opcode == Opcode::SelectChoice;

            SsaOpDebugOut {
                vstore_view: op.vstore_view,
                id: op.id,
                vstore_padding: (op.vstore_padding != 0).then_some(op.vstore_padding),
                engine: op.engine.as_str().to_string(),
                opcode: op.vector_literal_splat.as_ref().map_or(op.opcode.as_str(), |_| "vector_literal_splat").to_string(),
                dest: op.dest.as_ref().map(|v| {
                    format!(
                        "v{}_{}",
                        v.id,
                        match v.width {
                            VRegWidth::Scalar => "s",
                            VRegWidth::Vector => "v",
                        }
                    )
                }),
                srcs,
                dep_ids: op.dep_ids.iter().copied().collect(),
                vselect_only_deps: is_select.then(|| op.vselect_only_deps.iter().copied().collect()),
                fma_only_deps: is_select.then(|| op.fma_only_deps.iter().copied().collect()),
                mem_deps: op
                    .mem_deps
                    .iter()
                    .map(|&(source, kind)| MemDepOut { source, kind: kind.as_str(), latency: kind.latency() })
                    .collect(),
                cycle: op.cycle,
                var_type: op.var_type.as_ref().map(|vt| vt.as_str().to_string()),
                source_info,
                select_fma_vector_ops: is_select.then(|| {
                    if op.delta_vreg.is_some() || !op.needs_subtraction {
                        1
                    } else {
                        2
                    }
                }),
                // The CP-SAT model's own predicate (op_times.rs `delayed_result`, model.rs 5d):
                // the multiply-add form's result is visible 2 cycles after issue iff the op has a
                // sub_temp_vreg; bounds must read this, not select_fma_vector_ops (a count).
                select_result_latency: (op.opcode == crate::types::Opcode::SelectChoice)
                    .then(|| if op.sub_temp_vreg.is_some() { 2 } else { 1 }),
                // model.rs section 6c puts the FMA slot at issue for a precomputed delta and
                // op_times.rs puts it at issue + 1 otherwise. This is independent of result delay.
                select_fma_slot_offset: (op.opcode == crate::types::Opcode::SelectChoice)
                    .then(|| u8::from(op.delta_vreg.is_none())),
                const_alu_derivable: (op.opcode == crate::types::Opcode::ConstChoice)
                    .then(|| const_alu_derivable(op, &produced)),
                const_encodings: (op.opcode == crate::types::Opcode::ConstChoice)
                    .then(|| const_encodings_json(op, &produced, &producer)),
                literal_splat_lanes: op.vector_literal_splat.as_ref().map(|splat| {
                    splat.lanes.iter().map(|&(engine, cycle)| (engine.as_str(), cycle)).collect()
                }),
                vector_const_alternatives: op.vector_const_alternatives.as_ref().map(|alts| {
                    alts.iter()
                        .map(|a| match a {
                            crate::types::VecConstEncoding::Broadcast => serde_json::json!({"enc": "broadcast"}),
                            crate::types::VecConstEncoding::Ones => serde_json::json!({"enc": "ones"}),
                            crate::types::VecConstEncoding::Derive { opcode, operands } => serde_json::json!(
                                {"enc": "derive", "opcode": opcode.as_str(), "operands": operands}),
                        })
                        .collect()
                }),
                region: op.region.map(|r| RegionTagOut {
                    id: r.id,
                    kind: r.kind.as_str(),
                    round: r.round,
                    group: r.group,
                    depth: r.depth,
                }),
            }
        })
        .collect()
}

#[cfg(all(test, feature = "cpsat"))]
mod tests {
    use super::serialize_ssa_ops;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, CpsatObjective, CpsatTuning, SsaCpsatConfig, SsaCpsatHints};
    use crate::types::{Engine, Opcode, Operand, SelectChoiceEncoding, SsaOp, VReg};

    #[test]
    fn terminal_delta_selects_charge_fma_at_issue_even_with_sub_temps() {
        let cond = VReg::vector(0);
        let true_arm = VReg::vector(1);
        let base = VReg::vector(2);
        let delta = VReg::vector(3);
        let ops: Vec<_> = (0..2)
            .map(|id| {
                let mut op = SsaOp::new(
                    id,
                    Engine::Flow,
                    Opcode::SelectChoice,
                    Some(VReg::vector(4 + id as u32)),
                    [cond, true_arm, base].map(Operand::VReg).to_vec(),
                );
                op.delta_vreg = Some(delta);
                op.sub_temp_vreg = Some(VReg::vector(6 + id as u32));
                op
            })
            .collect();
        let live = [(cond, 0), (true_arm, 8), (base, 16), (delta, 24)];
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                enable_valu_shift: false,
                verbose: false,
                tuning: CpsatTuning { objective: CpsatObjective::Makespan, workers: 1, ..Default::default() },
                ..Default::default()
            },
            SsaCpsatHints { initial_live: Some(&live), ..Default::default() },
            None,
        )
        .expect("valid native select model")
        .expect("feasible one-cycle schedule");
        assert_eq!(result.cycle_assignments, [0, 0]);
        assert_eq!(result.makespan, 1);
        assert!(result.select_choice_encoding.values().any(|e| matches!(e, SelectChoiceEncoding::Fma)));
        let encoded = serde_json::to_value(serialize_ssa_ops(&ops)).unwrap();
        for exported in encoded.as_array().unwrap() {
            assert_eq!(exported["select_result_latency"], 2);
            assert_eq!(exported["select_fma_slot_offset"], 0);
        }
    }
}

#[derive(Serialize)]
struct SsaOpBulkMoveOut {
    id: usize,
    dep_ids: Vec<usize>,
}

#[derive(Serialize)]
struct SsaOpDebugOut {
    #[serde(skip_serializing_if = "Option::is_none")]
    vstore_view: Option<u8>,
    id: usize,
    /// Full-width VSTORE lanes with deliberately unspecified data.
    #[serde(skip_serializing_if = "Option::is_none")]
    vstore_padding: Option<u8>,
    engine: String,
    opcode: String,
    dest: Option<String>, // VReg as string
    srcs: Vec<SsaOperandOut>,
    dep_ids: Vec<usize>,
    /// SelectChoice only: the subset of `dep_ids` read only by vselect.
    #[serde(skip_serializing_if = "Option::is_none")]
    vselect_only_deps: Option<Vec<usize>>,
    /// SelectChoice only: additional producers read only by the multiply-add form.
    #[serde(skip_serializing_if = "Option::is_none")]
    fma_only_deps: Option<Vec<usize>>,
    /// Memory ordering edges into this op (`SsaOp::mem_deps`). Written only when non-empty,
    /// so the JSON of a kernel without memory edges (every kernel emitted today) is unchanged.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    mem_deps: Vec<MemDepOut>,
    cycle: i32,
    var_type: Option<String>,
    source_info: Option<SsaSourceInfoOut>,
    /// SelectChoice only: vector ops of its multiply_add encoding, 1 (precomputed delta, or
    /// false value 0: one multiply_add) or 2 (SUB + multiply_add). Its vselect encoding is 1
    /// flow op either way.
    #[serde(skip_serializing_if = "Option::is_none")]
    select_fma_vector_ops: Option<u8>,
    /// SelectChoice only: cycles from issue to visible result in the multiply-add encoding, as
    /// the CP-SAT model has it (2 iff `sub_temp_vreg` is set, else 1; the vselect encoding is 1).
    #[serde(skip_serializing_if = "Option::is_none")]
    select_result_latency: Option<u8>,
    /// SelectChoice only: cycles from issue to the multiply_add VALU slot.
    #[serde(skip_serializing_if = "Option::is_none")]
    select_fma_slot_offset: Option<u8>,
    /// ConstChoice only: true if the CP-SAT model can derive it on the scalar ALU, i.e. one of
    /// its ALU alternatives reads only values some op of the program produces (an alternative
    /// reading the hardware zero, which has no producing op, is kept but switched off).
    #[serde(skip_serializing_if = "Option::is_none")]
    const_alu_derivable: Option<bool>,
    /// ConstChoice only: every encoding the emitter offered whose operands are all produced by
    /// some op of the program (`load`, `add_imm`, and the ALU derivations from constants emitted
    /// earlier), as `{"enc": ..., "opcode"?: ..., "reads"?: [values], "producers"?: [op ids]}`.
    /// `producers` names, per read value, the op the model resolves it to: the first op that
    /// produces that constant (a constant load, add_imm or ConstChoice).
    #[serde(skip_serializing_if = "Option::is_none")]
    const_encodings: Option<Vec<serde_json::Value>>,
    /// Vbroadcast with offered alternatives (`vector-constants-choice`): each as
    /// `{"enc": "broadcast" | "ones" | "derive", "opcode"?: ..., "operands"?: [values]}`.
    #[serde(skip_serializing_if = "Option::is_none")]
    vector_const_alternatives: Option<Vec<serde_json::Value>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    literal_splat_lanes: Option<Vec<(&'static str, i32)>>,
    /// Emitter region tag (`SsaOp::region`): a hint about which region the op was emitted
    /// for, never its semantics. Written only for tagged ops.
    #[serde(skip_serializing_if = "Option::is_none")]
    region: Option<RegionTagOut>,
}

/// `SsaOp::region` in the scheduler output JSON.
#[derive(Serialize)]
struct RegionTagOut {
    id: u32,
    kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    round: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    group: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    depth: Option<u32>,
}

/// One memory ordering edge: the source op, its kind ("raw", "war", "waw") and the minimum
/// cycles from the source to the target (0 for WAR).
#[derive(Serialize)]
struct MemDepOut {
    source: usize,
    kind: &'static str,
    latency: i32,
}

#[derive(Serialize)]
enum SsaOperandOut {
    VReg { id: u32, width: String }, // "scalar" or "vector"
    Imm(i64),
}

#[derive(Serialize)]
struct SsaSourceInfoOut {
    round: Option<usize>,
    phase: Option<String>,
    group: Option<usize>,
    tree_depth: Option<usize>,
    iter: Option<usize>,
}

#[derive(Serialize)]
struct ValuShiftDebug {
    total_shifted: usize,
    spread_count: usize,
    clustered_count: usize,
    samples: Vec<ShiftedValuSample>,
}

#[derive(Serialize)]
struct ShiftedValuSample {
    op_id: usize,
    alu_cycles: Vec<i32>,
    unique_cycles: usize,
    spread: bool,
}

#[derive(Serialize)]
struct OpDebugInfo {
    id: usize,
    cycle: i32,
    engine: String,
    opcode: String,
    slot: Vec<String>,
    dep_ids: Vec<usize>,
    reads: Vec<i64>,
    writes: Vec<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    from_const_choice: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    from_select_choice: Option<usize>,
}

/// Liveness detail level for SSA schedule JSON output.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum LivenessDetail {
    None,
    Summary,
    Full,
}

impl LivenessDetail {
    pub fn from_str(s: &str) -> Self {
        match s.to_lowercase().as_str() {
            "none" => LivenessDetail::None,
            "summary" => LivenessDetail::Summary,
            "full" => LivenessDetail::Full,
            _ => LivenessDetail::Full,
        }
    }
}

/// The items in ascending order (for serialising hash sets deterministically).
fn sorted<T: Ord>(items: impl Iterator<Item = T>) -> Vec<T> {
    let mut v: Vec<T> = items.collect();
    v.sort_unstable();
    v
}

/// Whether the CP-SAT model can derive this ConstChoice on the scalar ALU: one of its ALU
/// alternatives reads only values in `produced` (values some op of the program produces).
/// An alternative reading the hardware zero has no producer and is switched off in the model.
fn const_alu_derivable(op: &crate::types::SsaOp, produced: &HashSet<i64>) -> bool {
    op.const_alternatives.as_ref().map_or(false, |alts| {
        alts.iter().any(|a| {
            !matches!(a, crate::types::ConstEncoding::Load | crate::types::ConstEncoding::AddImm { .. })
                && a.dependencies().iter().all(|v| produced.contains(v))
        })
    })
}

/// The encodings a ConstChoice offers, as JSON (see `SsaOpDebugOut::const_encodings`).
fn const_encodings_json(
    op: &crate::types::SsaOp,
    produced: &HashSet<i64>,
    producer: &HashMap<i64, usize>,
) -> Vec<serde_json::Value> {
    use crate::types::ConstEncoding as E;
    let alu = |opcode: &str, reads: Vec<i64>| {
        let producers: Vec<usize> = reads.iter().map(|v| producer[v]).collect();
        serde_json::json!({"enc": "alu", "opcode": opcode, "reads": reads, "producers": producers})
    };
    op.const_alternatives
        .iter()
        .flatten()
        .filter(|a| a.dependencies().iter().all(|v| produced.contains(v)))
        .map(|a| match a {
            E::Load => serde_json::json!({"enc": "load"}),
            E::AddImm { .. } => serde_json::json!({"enc": "add_imm"}),
            E::Add { a_value, b_value } => alu("add", vec![*a_value, *b_value]),
            E::Sub { a_value, b_value } => alu("sub", vec![*a_value, *b_value]),
            E::Mul { a_value, b_value } => alu("mul", vec![*a_value, *b_value]),
            E::Shift { base_value, shift_amount } => alu("shl", vec![*base_value, *shift_amount as i64]),
        })
        .collect()
}

/// Write SSA schedule with usage accounting to JSON file.
pub fn write_ssa_schedule_json(
    result: &crate::kernel_builder::SsaScheduleResult,
    output_path: &str,
    liveness_detail: LivenessDetail,
    run_options: Option<serde_json::Value>,
    git_sha: Option<String>,
    comment: Option<String>,
) -> Result<(), String> {
    use crate::types::SlotVal;

    let ops_debug: Vec<OpDebugInfo> = result
        .ops
        .iter()
        .map(|op| {
            let slot: Vec<String> = op
                .slot
                .iter()
                .map(|sv| match sv {
                    SlotVal::Str(s) => s.clone(),
                    SlotVal::Int(i) => i.to_string(),
                })
                .collect();

            OpDebugInfo {
                id: op.id,
                cycle: op.cycle,
                engine: op.engine.as_str().to_string(),
                opcode: slot.first().cloned().unwrap_or_default(),
                slot,
                // `reads` / `writes` (and `dep_ids`) are hash sets: sort them so two runs of
                // the same build write the same JSON.
                dep_ids: sorted(op.dep_ids.iter().copied()),
                reads: sorted(op.reads.iter().copied()),
                writes: sorted(op.writes.iter().copied()),
                from_const_choice: op.from_const_choice,
                from_select_choice: op.from_select_choice,
            }
        })
        .collect();

    let vreg_to_addr: std::collections::HashMap<String, i64> = result
        .address_result
        .vreg_to_addr
        .iter()
        .map(|(vreg, addr)| (format!("{:?}", vreg), *addr))
        .collect();

    let (liveness_summary, vregs, liveness_curve) = if liveness_detail == LivenessDetail::None {
        (
            LivenessSummary {
                peak_live_words: result.address_result.peak_live,
                peak_cycle: 0,
                peak_by_var_type: HashMap::new(),
                total_vregs: result.vreg_count as usize,
                dead_vregs: 0,
                avg_interval_length: 0.0,
                max_interval_length: 0,
            },
            None,
            None,
        )
    } else {
        let summary =
            compute_liveness_summary(&result.address_result.live_intervals, &result.vreg_metadata);

        if liveness_detail == LivenessDetail::Full {
            let vreg_infos = build_vreg_debug_info(
                &result.address_result.live_intervals,
                &result.address_result.vreg_to_addr,
                &result.vreg_metadata,
            );

            let max_cycle = result.cycles as i32;
            let curve = compute_liveness_curve(
                &result.address_result.live_intervals,
                max_cycle,
                &result.vreg_metadata,
            );

            (summary, Some(vreg_infos), Some(curve))
        } else {
            (summary, None, None)
        }
    };

    let ssa_ops_debug = result.ssa_ops.as_deref().map(serialize_ssa_ops);

    let valu_shift_debug = if !result.shifted_alu_cycles.is_empty() {
        let mut spread_count = 0;
        let mut clustered_count = 0;
        let mut spread_samples = Vec::new();
        let mut clustered_samples = Vec::new();

        // In op id order: the first ten of each kind are written, and a hash order would
        // pick different samples in every run.
        let mut by_id: Vec<(&usize, &Vec<i32>)> = result.shifted_alu_cycles.iter().collect();
        by_id.sort_unstable_by_key(|(id, _)| **id);
        for (op_id, cycles) in by_id {
            let unique: HashSet<i32> = cycles.iter().copied().collect();
            let is_spread = unique.len() > 1;

            if is_spread {
                spread_count += 1;
                if spread_samples.len() < 10 {
                    spread_samples.push(ShiftedValuSample {
                        op_id: *op_id,
                        alu_cycles: cycles.clone(),
                        unique_cycles: unique.len(),
                        spread: true,
                    });
                }
            } else {
                clustered_count += 1;
                if clustered_samples.len() < 10 {
                    clustered_samples.push(ShiftedValuSample {
                        op_id: *op_id,
                        alu_cycles: cycles.clone(),
                        unique_cycles: 1,
                        spread: false,
                    });
                }
            }
        }

        let mut samples = spread_samples;
        samples.extend(clustered_samples);

        Some(ValuShiftDebug {
            total_shifted: result.shifted_alu_cycles.len(),
            spread_count,
            clustered_count,
            samples,
        })
    } else {
        None
    };

    let route = &result.route_lane_report;
    let route_lane_report = (route.discover || route.requested.is_some()
        || route.selected.is_some() || route.requested_sites.is_some() || route.refused.is_some())
        .then(|| {
            let mut report = serde_json::json!({
                "discover": route.discover,
                "candidates": route.candidates,
                "requested": route.requested,
                "selected": route.selected,
                "selected_source": route.selected_source(),
                "refused": route.refused,
            });
            if let Some(requested) = &route.requested_sites {
                report["requested_sites"] = serde_json::json!(requested);
                report["selected_sites"] = serde_json::json!(route.selected_sites);
                report["selected_sources"] = serde_json::json!(route.selected_sources());
            }
            report
        });

    let output = SsaScheduleOutput {
        route_lane_report,
        total_cycles: result.cycles,
        total_ops: result.ops.len(),
        vreg_count: result.vreg_count,
        peak_live_words: result.address_result.peak_live,
        max_addr: result.address_result.max_addr,
        scratch_pools: result.address_result.pool_peaks.clone(),
        section_check_peak: result.section_check_peak,
        scratch_words_used: result.address_result.pool_peaks.as_ref().map(|_| result.address_result.words_used),
        scratch_start_addr: result.address_result.start_addr,
        budget_exceeded: result.budget_exceeded,
        valu_shifted: result.valu_shifted,
        usage_accounting: result.usage_accounting.clone(),
        ops: ops_debug,
        vreg_to_addr,
        liveness_summary,
        vregs,
        liveness_curve,
        valu_shift_debug,
        schedule_constraints: result.schedule_constraints.clone(),
        shifted_alu_cycles: result.shifted_alu_cycles.clone(),
        ssa_cycle_assignments: result.ssa_cycle_assignments.clone(),
        ssa_ops_bulk_move: result.ssa_ops_bulk_move.as_ref().map(|v| {
            v.iter()
                .map(|(id, dep_ids)| SsaOpBulkMoveOut {
                    id: *id,
                    dep_ids: dep_ids.clone(),
                })
                .collect()
        }),
        ssa_ops: ssa_ops_debug,
        eliminated_vbroadcast_ops: result.eliminated_vbroadcast_ops.clone(),
        run_options,
        git_sha,
        comment,
        lb_cycles: result.lb_cycles,
        lb_scope: result.lb_scope,
        lb_scope_version: result.lb_scope.map(|_| 1),
        scratch_size: result.address_result.budget,
        scratch_relaxed: result.scratch_relaxed,
        pure_cse: result.pure_cse.clone(),
        cpsat_scratch_budget: result.cpsat_scratch_budget,
        vector_group_lanes: result
            .vector_group_lanes
            .iter()
            .map(|(group, lanes)| (group.id, lanes.iter().map(|lane| lane.id).collect()))
            .collect(),
        subprogram: result.subprogram.as_ref().map(|boundary| {
            use crate::kernel_builder::subprogram::vreg_name;
            let addr = |v: &crate::types::VReg| result.address_result.vreg_to_addr.get(v).copied();
            SubprogramOut {
                live_ins: boundary
                    .live_ins
                    .iter()
                    .map(|(v, l)| (vreg_name(*v), serde_json::json!({"ready": l.ready, "addr": addr(v)})))
                    .collect(),
                live_outs: boundary.live_outs.iter().map(|v| (vreg_name(*v), addr(v))).collect(),
            }
        }),
    };

    // Through `serde_json::Value`, whose maps are sorted by key: the output structs hold
    // `HashMap`s, which would otherwise be written in a per-process random order.
    let value = serde_json::to_value(&output).map_err(|e| format!("JSON serialization failed: {}", e))?;
    let json = serde_json::to_string_pretty(&value)
        .map_err(|e| format!("JSON serialization failed: {}", e))?;

    std::fs::write(output_path, &json)
        .map_err(|e| format!("Failed to write {}: {}", output_path, e))?;

    Ok(())
}

#[cfg(test)]
mod const_alu_derivable_tests {
    use super::*;
    use crate::types::{ConstEncoding, Opcode, SsaOp};

    /// Only the kept zero form (`-5 = 0 - 5`, no op produces 0): not derivable; with a
    /// produced operand pair it is.
    #[test]
    fn test_const_alu_derivable_ignores_the_zero_form() {
        let mut op = SsaOp::new(0, crate::types::Engine::Load, Opcode::ConstChoice, None, vec![]);
        op.produces_constant = Some(-5);
        op.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: -5 },
            ConstEncoding::Sub { a_value: 0, b_value: 5 },
        ]);
        let produced: HashSet<i64> = [5].into_iter().collect();
        assert!(!const_alu_derivable(&op, &produced));
        let produced: HashSet<i64> = [0, 5].into_iter().collect();
        assert!(const_alu_derivable(&op, &produced));
        op.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: -5 }]);
        assert!(!const_alu_derivable(&op, &produced));
    }
}
