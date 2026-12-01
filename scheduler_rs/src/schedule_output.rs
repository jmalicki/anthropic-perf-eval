//! Schedule output formatting and JSON serialization.
//!
//! Pure Rust logic for building schedule_output.json and SSA schedule JSON.
//! No PyO3 types; used by the Python FFI layer.

use serde::Serialize;
use std::collections::{BTreeSet, HashMap, HashSet};

use crate::address_assign::{
    build_vreg_debug_info, compute_liveness_curve, compute_liveness_summary, CycleLiveness,
    LivenessSummary, VRegDebugInfo,
};
use crate::scheduler::PriorityMode;
use crate::types::{Engine, Op, SlotVal};

// =============================================================================
// Non-SSA schedule output (schedule_to_json)
// =============================================================================

/// Format an address with prefix for readability
pub fn format_addr(val: i64, context: &str, slot_idx: usize) -> String {
    match context {
        "const" => {
            if slot_idx == 1 {
                format!("s{}", val)
            } else {
                format!("i{}", val)
            }
        }
        "load" | "vload" | "store" | "vstore" => format!("s{}", val),
        "vbroadcast" => {
            if slot_idx == 1 {
                format!("v{}", val)
            } else {
                format!("s{}", val)
            }
        }
        "vselect" | "multiply_add" | "vmultiply_add" => format!("v{}", val),
        "+" | "-" | "*" | "/" | "%" | "&" | "|" | "^" | "<<" | ">>" | "==" | "!=" | "<" | "<="
        | ">" | ">=" => format!("s{}", val),
        "add_imm" => {
            if slot_idx == 3 {
                format!("i{}", val)
            } else {
                format!("s{}", val)
            }
        }
        "pause" | "jump" | "branch" => format!("p{}", val),
        _ => val.to_string(),
    }
}

/// Format an op's compact string with an optional comment (deps, dependents, const)
pub fn format_op_with_comment(
    op: &Op,
    compact: String,
    op_id_to_cycle: &HashMap<usize, i32>,
    dependents_map: &HashMap<usize, Vec<usize>>,
) -> String {
    let mut comment_parts: Vec<String> = Vec::new();

    if let Some(c) = op.produces_constant {
        comment_parts.push(format!("const={}", c));
    }

    let dep_cycles: BTreeSet<i32> = op
        .dep_ids
        .iter()
        .filter_map(|id| op_id_to_cycle.get(id).copied())
        .collect();
    if !dep_cycles.is_empty() {
        let cycles_vec: Vec<i32> = dep_cycles.into_iter().collect();
        comment_parts.push(format!("deps={:?}", cycles_vec));
    }

    if let Some(deps) = dependents_map.get(&op.id) {
        let dependent_cycles: BTreeSet<i32> = deps
            .iter()
            .filter_map(|id| op_id_to_cycle.get(id).copied())
            .collect();
        if !dependent_cycles.is_empty() {
            let cycles_vec: Vec<i32> = dependent_cycles.into_iter().collect();
            comment_parts.push(format!("dependents={:?}", cycles_vec));
        }
    }

    if comment_parts.is_empty() {
        compact
    } else {
        format!("{} // {}", compact, comment_parts.join(" "))
    }
}

#[derive(Serialize)]
pub(crate) struct CycleOutput {
    cycle: usize,
    load: Vec<String>,
    load_empty: usize,
    store: Vec<String>,
    store_empty: usize,
    alu: Vec<String>,
    alu_empty: usize,
    valu: Vec<String>,
    valu_empty: usize,
    flow: Vec<String>,
    flow_empty: usize,
}

#[derive(Serialize)]
pub(crate) struct ScheduleOutput {
    total_cycles: usize,
    total_ops: usize,
    best_mode: String,
    slot_limits: HashMap<String, usize>,
    cycles: Vec<CycleOutput>,
    summary: ScheduleSummary,
}

#[derive(Serialize)]
pub(crate) struct ScheduleSummary {
    load_utilization_pct: f64,
    store_utilization_pct: f64,
    alu_utilization_pct: f64,
    valu_utilization_pct: f64,
    total_empty_load: usize,
    total_empty_store: usize,
    total_empty_alu: usize,
    total_empty_valu: usize,
}

/// Build schedule output struct from scheduled ops (for schedule_to_json).
pub(crate) fn build_schedule_output(
    ops: &[Op],
    expanded_ops: &[Op],
    max_cycles: usize,
    best_mode: PriorityMode,
) -> ScheduleOutput {
    let mut op_id_to_cycle: HashMap<usize, i32> = HashMap::new();
    for op in ops {
        op_id_to_cycle.insert(op.id, op.cycle);
    }
    for op in expanded_ops {
        op_id_to_cycle.insert(op.id, op.cycle);
    }

    let mut dependents_map: HashMap<usize, Vec<usize>> = HashMap::new();
    for op in ops.iter().chain(expanded_ops.iter()) {
        for &dep_id in &op.dep_ids {
            dependents_map.entry(dep_id).or_default().push(op.id);
        }
    }

    let mut cycles_output: Vec<CycleOutput> = Vec::new();
    let mut total_empty_load = 0usize;
    let mut total_empty_store = 0usize;
    let mut total_empty_alu = 0usize;
    let mut total_empty_valu = 0usize;
    let mut total_load = 0usize;
    let mut total_store = 0usize;
    let mut total_alu = 0usize;
    let mut total_valu = 0usize;

    for cycle in 0..max_cycles {
        let mut load_ops: Vec<String> = Vec::new();
        let mut store_ops: Vec<String> = Vec::new();
        let mut alu_ops: Vec<String> = Vec::new();
        let mut valu_ops: Vec<String> = Vec::new();
        let mut flow_ops: Vec<String> = Vec::new();

        for op in ops {
            if op.cycle == cycle as i32
                && op.engine != Engine::ShiftedValu
                && op.engine != Engine::EliminatedBroadcast
            {
                let opcode = op
                    .slot
                    .get(0)
                    .map(|v| match v {
                        SlotVal::Str(s) => s.as_str(),
                        SlotVal::Int(_) => "",
                    })
                    .unwrap_or("");

                let parts: Vec<String> = op
                    .slot
                    .iter()
                    .enumerate()
                    .map(|(idx, v)| match v {
                        SlotVal::Str(s) => s.clone(),
                        SlotVal::Int(n) => format_addr(*n, opcode, idx),
                    })
                    .collect();
                let compact = parts.join(" ");
                let formatted =
                    format_op_with_comment(op, compact, &op_id_to_cycle, &dependents_map);

                match op.engine {
                    Engine::Load => load_ops.push(formatted),
                    Engine::Store => store_ops.push(formatted),
                    Engine::Alu => alu_ops.push(formatted),
                    Engine::Valu => valu_ops.push(formatted),
                    Engine::Flow => flow_ops.push(formatted),
                    _ => {}
                }
            }
        }

        for op in expanded_ops {
            if op.cycle == cycle as i32 {
                let opcode = op
                    .slot
                    .get(0)
                    .map(|v| match v {
                        SlotVal::Str(s) => s.as_str(),
                        SlotVal::Int(_) => "",
                    })
                    .unwrap_or("");

                let parts: Vec<String> = op
                    .slot
                    .iter()
                    .enumerate()
                    .map(|(idx, v)| match v {
                        SlotVal::Str(s) => s.clone(),
                        SlotVal::Int(n) => format_addr(*n, opcode, idx),
                    })
                    .collect();
                let compact = parts.join(" ");
                let formatted =
                    format_op_with_comment(op, compact, &op_id_to_cycle, &dependents_map);

                alu_ops.push(formatted);
            }
        }

        let load_empty = 2 - load_ops.len().min(2);
        let store_empty = 2 - store_ops.len().min(2);
        let alu_empty = 12 - alu_ops.len().min(12);
        let valu_empty = 6 - valu_ops.len().min(6);
        let flow_empty = 1 - flow_ops.len().min(1);

        total_load += load_ops.len();
        total_store += store_ops.len();
        total_alu += alu_ops.len();
        total_valu += valu_ops.len();
        total_empty_load += load_empty;
        total_empty_store += store_empty;
        total_empty_alu += alu_empty;
        total_empty_valu += valu_empty;

        cycles_output.push(CycleOutput {
            cycle,
            load: load_ops,
            load_empty,
            store: store_ops,
            store_empty,
            alu: alu_ops,
            alu_empty,
            valu: valu_ops,
            valu_empty,
            flow: flow_ops,
            flow_empty,
        });
    }

    let total_load_slots = max_cycles * 2;
    let total_store_slots = max_cycles * 2;
    let total_alu_slots = max_cycles * 12;
    let total_valu_slots = max_cycles * 6;

    let summary = ScheduleSummary {
        load_utilization_pct: (total_load as f64 / total_load_slots as f64) * 100.0,
        store_utilization_pct: (total_store as f64 / total_store_slots as f64) * 100.0,
        alu_utilization_pct: (total_alu as f64 / total_alu_slots as f64) * 100.0,
        valu_utilization_pct: (total_valu as f64 / total_valu_slots as f64) * 100.0,
        total_empty_load,
        total_empty_store,
        total_empty_alu,
        total_empty_valu,
    };

    let mut slot_limits = HashMap::new();
    slot_limits.insert("load".to_string(), 2);
    slot_limits.insert("store".to_string(), 2);
    slot_limits.insert("alu".to_string(), 12);
    slot_limits.insert("valu".to_string(), 6);
    slot_limits.insert("flow".to_string(), 1);

    ScheduleOutput {
        total_cycles: max_cycles,
        total_ops: ops.len() + expanded_ops.len(),
        best_mode: format!("{:?}", best_mode),
        slot_limits,
        cycles: cycles_output,
        summary,
    }
}

/// Build schedule output and return JSON string.
pub fn build_schedule_output_json(
    ops: &[Op],
    expanded_ops: &[Op],
    max_cycles: usize,
    best_mode: PriorityMode,
) -> String {
    let output = build_schedule_output(ops, expanded_ops, max_cycles, best_mode);
    serde_json::to_string_pretty(&output).unwrap_or_else(|_| "{}".to_string())
}

/// Build schedule output and write JSON to path.
pub fn write_schedule_output_to_path(
    ops: &[Op],
    expanded_ops: &[Op],
    max_cycles: usize,
    best_mode: PriorityMode,
    path: &str,
) -> std::io::Result<()> {
    let output = build_schedule_output(ops, expanded_ops, max_cycles, best_mode);
    let json = serde_json::to_string_pretty(&output).unwrap_or_else(|_| "{}".to_string());
    std::fs::write(path, &json)
}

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
    /// Solver lower bound on cycles for THIS emission (CP-SAT only): the fewest cycles in which
    /// the ops this build emitted, under the encoding choices the model offers, can be scheduled.
    /// When optimal, equals total_cycles; when feasible, solver best_bound in cycles. It is not a
    /// bound on the problem: an emission with fewer ops has a lower bound (see `lb_scope`).
    #[serde(skip_serializing_if = "Option::is_none")]
    lb_cycles: Option<usize>,
    /// What `lb_cycles` is a bound on. Always "emission" (written whenever `lb_cycles` is):
    /// the emitted op set and its encoding choices, not the kernel problem itself.
    #[serde(skip_serializing_if = "Option::is_none")]
    lb_scope: Option<&'static str>,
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
}

pub(crate) fn unplaced_ssa_json(
    ops: &[crate::types::SsaOp], forest_height: usize, batch_size: usize, rounds: usize,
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
        "ssa_ops": serialize_ssa_ops(ops),
        "auxiliary_uses": auxiliary_uses,
        "run_options": {"forest_height": forest_height, "batch_size": batch_size, "rounds": rounds},
    })
}

fn serialize_ssa_ops(ssa_ops: &[crate::types::SsaOp]) -> Vec<SsaOpDebugOut> {
    use crate::types::{Operand, VRegWidth};

    // Values some op produces: what an ALU alternative's operands must be for the model.
    // Values some op produces, and the producer the model resolves a value to: the FIRST op
    // (in op order) that produces it, a known lane (header vload, declared header shape) included.
    let mut produced: HashSet<i64> = HashSet::new();
    let mut producer: HashMap<i64, usize> = HashMap::new();
    for (v, ps) in crate::types::constant_producers(ssa_ops, false) {
        produced.insert(v);
        producer.insert(v, ssa_ops[ps[0].0].id);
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

            SsaOpDebugOut {
                id: op.id,
                engine: op.engine.as_str().to_string(),
                opcode: op.opcode.as_str().to_string(),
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
                mem_deps: op
                    .mem_deps
                    .iter()
                    .map(|&(source, kind)| MemDepOut { source, kind: kind.as_str(), latency: kind.latency() })
                    .collect(),
                cycle: op.cycle,
                var_type: op.var_type.as_ref().map(|vt| vt.as_str().to_string()),
                source_info,
                select_fma_vector_ops: (op.opcode == crate::types::Opcode::SelectChoice).then(|| {
                    if op.delta_vreg.is_some() || !op.needs_subtraction {
                        1
                    } else {
                        2
                    }
                }),
                const_alu_derivable: (op.opcode == crate::types::Opcode::ConstChoice)
                    .then(|| const_alu_derivable(op, &produced)),
                const_encodings: (op.opcode == crate::types::Opcode::ConstChoice)
                    .then(|| const_encodings_json(op, &produced, &producer)),
                lane_constants: op.lane_constants.clone(),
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

#[derive(Serialize)]
struct SsaOpBulkMoveOut {
    id: usize,
    dep_ids: Vec<usize>,
}

#[derive(Serialize)]
struct SsaOpDebugOut {
    id: usize,
    engine: String,
    opcode: String,
    dest: Option<String>, // VReg as string
    srcs: Vec<SsaOperandOut>,
    dep_ids: Vec<usize>,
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
    /// Known lane values of a vector (the header vload under a declared header shape).
    #[serde(skip_serializing_if = "Option::is_none")]
    lane_constants: Option<Vec<Option<i64>>>,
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
        lb_scope: result.lb_cycles.map(|_| "emission"),
        scratch_size: result.address_result.budget,
        scratch_relaxed: result.scratch_relaxed,
        pure_cse: result.pure_cse.clone(),
        cpsat_scratch_budget: result.cpsat_scratch_budget,
        vector_group_lanes: result
            .vector_group_lanes
            .iter()
            .map(|(group, lanes)| (group.id, lanes.iter().map(|lane| lane.id).collect()))
            .collect(),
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
