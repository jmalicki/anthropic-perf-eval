use std::collections::{HashMap, HashSet, VecDeque};

use crate::types::{Engine, MachineConfig, Op, Opcode, PrecedenceOffset, SsaOp, VReg};

use super::cse_groups::CseGroup;

use super::config::{
    ConstChoiceMode, CpsatStatus, CpsatTuning, OptionalConstraintGroup,
    SelectChoiceMode, ValuShiftMode,
};

// ============================================================================
// Precedence Offset Diagnostics
// ============================================================================

/// Result of [`diagnose_precedence_bounds`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct PrecedenceDiagnosis {
    /// Number of edges (data or memory) whose ASAP or ALAP bounds violate the edge's delay.
    pub edge_violations: usize,
    /// Up to 3 human-readable descriptions of violations and empty domains, in the order found.
    pub samples: Vec<String>,
    /// Number of ops with `asap > alap`.
    pub empty_domains: usize,
}

/// Diagnose precedence bound violations in ASAP/ALAP values.
///
/// Checks that for every RAW edge (pred → succ):
/// - Forward (ASAP): `asap[succ] >= asap[pred] + pred.offset_for_asap(pred_is_shiftable)`
/// - Backward (ALAP): `alap[pred] <= alap[succ] - pred.offset_for_asap(pred_is_shiftable)` (same min delay as ASAP for domain consistency)
///
/// Also checks domain consistency: `asap[op] <= alap[op]` for all ops.
///
/// # Returns
/// A [`PrecedenceDiagnosis`].
pub(crate) fn diagnose_precedence_bounds(
    ops: &[SsaOp],
    asap: &HashMap<usize, i32>,
    alap: &HashMap<usize, i32>,
    shiftable_set: &HashSet<usize>,
) -> PrecedenceDiagnosis {
    let id_to_idx: HashMap<usize, usize> = ops
        .iter()
        .enumerate()
        .map(|(idx, op)| (op.id, idx))
        .collect();

    let mut violation_count = 0usize;
    let mut samples: Vec<String> = Vec::new();

    // Check each RAW edge
    for (succ_idx, succ_op) in ops.iter().enumerate() {
        // One-form edges are checked by the model, not as domain edges.
        for dep_id in succ_op.hard_deps() {
            let pred_idx = match id_to_idx.get(&dep_id) {
                Some(&idx) => idx,
                None => continue,
            };
            let pred_op = &ops[pred_idx];
            let pred_is_shiftable = shiftable_set.contains(&pred_idx);
            let asap_offset = pred_op.precedence_offset_for_asap(pred_is_shiftable);
            // Use min_delay (asap offset) for both ASAP and ALAP domain checking.
            // Domain bounds use conservative (wide) offsets; the CP-SAT model
            // handles actual shifted latency via completion_cycle constraints.
            let alap_offset = pred_op.precedence_offset_for_asap(pred_is_shiftable);

            let pred_asap = *asap.get(&pred_op.id).unwrap_or(&0);
            let succ_asap = *asap.get(&succ_op.id).unwrap_or(&0);
            let pred_alap = *alap.get(&pred_op.id).unwrap_or(&0);
            let succ_alap = *alap.get(&succ_op.id).unwrap_or(&0);

            // Forward check: succ_asap >= pred_asap + asap_offset
            if succ_asap < pred_asap + asap_offset {
                violation_count += 1;
                if samples.len() < 3 {
                    samples.push(format!(
                        "ASAP violation: op[{}](asap={}) → op[{}](asap={}), expected >= {} (offset={})",
                        pred_op.id, pred_asap, succ_op.id, succ_asap,
                        pred_asap + asap_offset, asap_offset
                    ));
                }
            }

            // Backward check: pred_alap <= succ_alap - alap_offset
            if pred_alap > succ_alap - alap_offset {
                violation_count += 1;
                if samples.len() < 3 {
                    samples.push(format!(
                        "ALAP violation: op[{}](alap={}) → op[{}](alap={}), expected <= {} (offset={})",
                        pred_op.id, pred_alap, succ_op.id, succ_alap,
                        succ_alap - alap_offset, alap_offset
                    ));
                }
            }
        }
        // Memory edges, with their own latency
        for &(src_id, kind) in &succ_op.mem_deps {
            if !id_to_idx.contains_key(&src_id) {
                continue;
            }
            let latency = kind.latency();
            let pred_asap = *asap.get(&src_id).unwrap_or(&0);
            let succ_asap = *asap.get(&succ_op.id).unwrap_or(&0);
            let pred_alap = *alap.get(&src_id).unwrap_or(&0);
            let succ_alap = *alap.get(&succ_op.id).unwrap_or(&0);
            if succ_asap < pred_asap + latency || pred_alap > succ_alap - latency {
                violation_count += 1;
                if samples.len() < 3 {
                    samples.push(format!(
                        "Memory {} edge violation: op[{}](asap={}, alap={}) → op[{}](asap={}, alap={}), latency {}",
                        kind.as_str(), src_id, pred_asap, pred_alap, succ_op.id, succ_asap, succ_alap, latency
                    ));
                }
            }
        }
    }

    // Check domain consistency
    let mut empty_domain_count = 0usize;
    for op in ops {
        let op_asap = *asap.get(&op.id).unwrap_or(&0);
        let op_alap = *alap.get(&op.id).unwrap_or(&0);
        if op_asap > op_alap {
            empty_domain_count += 1;
            if samples.len() < 3 {
                samples.push(format!(
                    "Empty domain: op[{}] asap={} > alap={}",
                    op.id, op_asap, op_alap
                ));
            }
        }
    }

    PrecedenceDiagnosis {
        edge_violations: violation_count,
        samples,
        empty_domains: empty_domain_count,
    }
}

// ============================================================================
// Live Interval Computation (for scratch memory tracking)
// ============================================================================

/// Live interval for scratch memory tracking
#[derive(Debug, Clone)]
pub struct LiveInterval {
    /// The scratch memory address
    pub address: i64,
    /// Op index that writes this address
    pub def_op_idx: usize,
    /// Op index that last reads this address
    pub last_use_op_idx: usize,
    /// Size (1 for scalar, 8 for vector)
    pub size: i64,
}

/// Compute live intervals for all scratch addresses.
pub fn compute_live_intervals(ops: &[Op]) -> Vec<LiveInterval> {
    // Map: address -> (def_op_idx, last_use_op_idx)
    let mut addr_info: HashMap<i64, (usize, usize)> = HashMap::new();

    // First pass: find def and last use for each address
    for (idx, op) in ops.iter().enumerate() {
        // Record writes (definitions)
        for &addr in &op.writes {
            addr_info.entry(addr).or_insert((idx, idx)).0 = idx;
        }

        // Record reads (uses) - update last use if this is later
        for &addr in &op.reads {
            if let Some(info) = addr_info.get_mut(&addr) {
                if idx > info.1 {
                    info.1 = idx;
                }
            }
        }
    }

    // Convert to LiveInterval structs
    addr_info
        .into_iter()
        .filter(|(_, (def, last_use))| def < last_use) // Only intervals that span cycles
        .map(|(address, (def_op_idx, last_use_op_idx))| LiveInterval {
            address,
            def_op_idx,
            last_use_op_idx,
            size: 1, // Assume scalar; could be extended for vectors
        })
        .collect()
}

// ============================================================================
// SSA CP-SAT Scheduling
// ============================================================================

/// ASAP/ALAP tightening mode: one of four mutually exclusive options.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum AsapAlapTightening {
    /// No slot tightening; only raw precedence-derived ASAP/ALAP (and optional scratch tightening).
    None,
    /// Precedence-only: fixpoint after bounds, no symmetry ordering, no slot exclusions.
    Simple,
    /// Symmetry-aware slot tightening: ordering + symmetry pass + fixpoint. Its bounds are
    /// valid only together with the declared ordering rows (`SymmetryRows::Declared`, which
    /// are not justified by a proven symmetry; see BUGS.md), so `schedule_ssa_cpsat` skips the
    /// pass when those rows are not in the model.
    SymmetryAware,
    /// Default: symmetry-aware (same condition) plus resource-aware heads and tails
    /// (`resource_bounds.rs`). The resource-aware pass excludes no schedule of the model
    /// (soundness checks in `verification/resource_bounds.py`).
    #[default]
    Energetic,
}

impl AsapAlapTightening {
    /// True if any tightening is on (fixpoint runs after slot/scratch when true).
    pub fn enable_tightening(self) -> bool {
        !matches!(self, AsapAlapTightening::None)
    }
    /// True if we need symmetry ordering and symmetry-aware pass (SymmetryAware or Energetic).
    pub fn use_symmetry_ordering(self) -> bool {
        matches!(self, AsapAlapTightening::SymmetryAware | AsapAlapTightening::Energetic)
    }
    /// True if resource-aware heads and tails are applied (`resource_bounds.rs`).
    pub fn use_energetic(self) -> bool {
        matches!(self, AsapAlapTightening::Energetic)
    }
}

impl std::str::FromStr for AsapAlapTightening {
    type Err = String;
    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s.to_lowercase().as_str() {
            "none" => Ok(AsapAlapTightening::None),
            "simple" => Ok(AsapAlapTightening::Simple),
            "symmetry-aware" | "symmetry_aware" => Ok(AsapAlapTightening::SymmetryAware),
            "energetic" => Ok(AsapAlapTightening::Energetic),
            _ => Err(format!(
                "Invalid asap_alap_tightening '{}': must be 'none', 'simple', 'symmetry-aware', or 'energetic'",
                s
            )),
        }
    }
}

impl std::fmt::Display for AsapAlapTightening {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            AsapAlapTightening::None => write!(f, "none"),
            AsapAlapTightening::Simple => write!(f, "simple"),
            AsapAlapTightening::SymmetryAware => write!(f, "symmetry-aware"),
            AsapAlapTightening::Energetic => write!(f, "energetic"),
        }
    }
}

/// Configuration for SSA CP-SAT scheduling.
///
/// Slot capacities come from [`machine`](SsaCpsatConfig::machine); use
/// [`MachineConfig::default()`] for the hardware spec or override for tests (e.g.
/// `MachineConfig { valu_slots: 1, alu_slots: 8, ..Default::default() }` to exercise shifting).
#[derive(Debug, Clone)]
pub struct SsaCpsatConfig {
    /// Maximum solving time in seconds (default: 60.0)
    pub time_limit_secs: f64,
    /// Solve budget in CP-SAT deterministic time (the solver's own work counter). Unlike
    /// `time_limit_secs` it does not depend on machine load, so results are reproducible.
    /// `None` = no deterministic limit (the `CPSAT_MAX_DETERMINISTIC_TIME` environment
    /// variable is used as a fallback if set).
    pub deterministic_time_limit: Option<f64>,
    /// Print solver progress
    pub verbose: bool,
    /// If true, stop after finding the first feasible solution
    pub stop_after_first_solution: bool,
    /// If true, model VALU→ALU shifting as CP-SAT decisions
    pub enable_valu_shift: bool,
    /// Scratch memory budget (max simultaneous live words). 0 = no constraint.
    pub scratch_budget: usize,
    /// Scratch model `pools`: instead of one cumulative over all live words, a cumulative of
    /// live vectors (write groups as one vector) with capacity `N_v` and one of live scalars
    /// with capacity `N_s`, and `8 * N_v + N_s <= scratch_budget`. Address assignment always
    /// fits such a schedule (`address_assign::assign_two_pass`).
    pub scratch_pools: bool,
    /// Timeline of the scratch cumulative: `Phase` (default, same-cycle reuse as address
    /// assignment) or `Cycle` (the earlier overcount, for ablation).
    pub scratch_time: super::config::ScratchTime,
    /// Optional name for the model (appears in solver log, e.g. "Presolved optimization model 'name'").
    pub model_name: Option<String>,
    /// Machine definition: slot capacities per engine per cycle. Default matches hardware (ALU 12, VALU 6, Load 2, Store 2, Flow 1).
    pub machine: MachineConfig,
    /// ConstChoice encoding: Optimize (solver chooses), ForceAddImm, or ForceLoad.
    pub const_choice_mode: ConstChoiceMode,
    /// SelectChoice encoding: Optimize (solver chooses), ForceFma, or ForceVselect.
    pub select_choice_mode: SelectChoiceMode,
    /// VALU shift: Optimize (solver chooses), ForceAlu, or ForceValu.
    pub valu_shift_mode: ValuShiftMode,
    /// If true, allow eliminating vbroadcasts when all consumers are shifted to ALU (single scalar producer).
    /// Only applies when enable_valu_shift is true. Default: true when enable_valu_shift is true.
    pub enable_vbroadcast_elimination: bool,
    /// If true, force 0 integral gap for proven optimality (debugging only).
    /// Default: false (uses scale/3 gap limit for faster convergence).
    pub force_zero_gap: bool,
    /// ASAP/ALAP tightening mode: none, simple, symmetry-aware (default), or energetic.
    pub asap_alap_tightening: AsapAlapTightening,
    /// If true, consider scratch constraints when tightening ASAP/ALAP bounds.
    /// Can be used independently of asap_alap_tightening. Computes maximum scratch usage
    /// over VReg lifetimes and tightens bounds to avoid cycles where scratch exceeds budget.
    /// Default: false (test first, validate carefully).
    pub enable_scratch_tightening: bool,
    /// Symmetry ordering: integrate precedence in tie-breaking (experimental).
    pub symmetry_precedence_integrated: bool,
    /// Use precedence-neutral horizon (2x critical path) instead of greedy-based.
    pub precedence_neutral_horizon: bool,
    /// If true, enable verbose logging of the precedence fixpoint repair pass.
    /// The fixpoint always runs after slot/scratch tightening to restore precedence consistency.
    /// This flag just controls whether to log the number of ASAP/ALAP changes.
    pub debug_fix_precedence_bounds: bool,
    /// Optional constraint groups to disable for debugging. When a group is in this set, the
    /// corresponding constraints are not added (they are redundant/helper constraints that help
    /// propagation but are not required for correctness). Empty by default (all optional groups on).
    pub disable_optional_constraint_groups: HashSet<OptionalConstraintGroup>,
    /// When true (default) and select_choice_hints is None, hint each SelectChoice choice_var to 0 (vselect).
    /// When false, do not add that default hint (solver chooses freely). Used to debug presolve INFEASIBLE.
    pub hint_select_choice_vselect_by_default: bool,
    /// Switchable solver configuration and modelling choices (workers, search mode, ...).
    /// The default reproduces the model and parameters used before the switches existed.
    pub tuning: CpsatTuning,
}

impl Default for SsaCpsatConfig {
    fn default() -> Self {
        Self {
            time_limit_secs: 60.0,
            deterministic_time_limit: None,
            verbose: true, // Default: show optimizer output
            stop_after_first_solution: false,
            enable_valu_shift: false,
            scratch_budget: 1536, // Default hardware limit
            scratch_pools: false,
            scratch_time: super::config::ScratchTime::default(),
            model_name: None,
            machine: MachineConfig::default(),
            const_choice_mode: ConstChoiceMode::default(),
            select_choice_mode: SelectChoiceMode::default(),
            valu_shift_mode: ValuShiftMode::default(),
            enable_vbroadcast_elimination: false, // Set to true by caller when enable_valu_shift is true if desired
            force_zero_gap: false, // Default: use scale/3 gap limit for faster convergence
            asap_alap_tightening: AsapAlapTightening::Energetic, // Default: resource-aware heads and tails
            enable_scratch_tightening: false, // Default: disabled for ablation studies
            symmetry_precedence_integrated: false,
            precedence_neutral_horizon: false,
            debug_fix_precedence_bounds: false, // Default: disabled
            disable_optional_constraint_groups: HashSet::new(),
            hint_select_choice_vselect_by_default: true,
            tuning: CpsatTuning::default(),
        }
    }
}

/// Result of capacity lower bound computation (for makespan domain and redundant constraints).
#[derive(Debug, Clone, Copy)]
pub struct CapacityLowerBoundResult {
    pub capacity_lower_bound: i64,
    pub valu_alu_global_min: i64,
    pub load_bound: i64,
    pub store_bound: i64,
}

/// Minimum VALU ops from SelectChoice when `z` consumers choose FMA and CSE groups exist:
/// one SUB per group that has at least one FMA + z FMAs. Minimized by concentrating z in as few groups as possible.
fn min_valu_from_select_cse(z: i64, group_sizes: &[usize]) -> i64 {
    if z <= 0 {
        return 0;
    }
    let z = z as usize;
    let mut sizes: Vec<usize> = group_sizes.to_vec();
    sizes.sort_by(|a, b| b.cmp(a));
    let mut sum = 0usize;
    for (k, &s) in sizes.iter().enumerate() {
        sum += s;
        if sum >= z {
            return (k + 1) as i64 + z as i64;
        }
    }
    (sizes.len() + z) as i64
}

/// Fewest VALU ops `z` FMA-path selects can issue: one-op selects (precomputed delta, outside CSE
/// groups) first at 1 each, then CSE consumers (largest groups first: one SUB per group used, 1 per
/// FMA), then the rest at 2 (sub + fma). Each next select costs at least as much as the previous
/// one under this order, so the total is the minimum over every set of z selects.
pub(crate) fn min_valu_from_selects(z: i64, single_op: i64, group_sizes: &[usize]) -> i64 {
    let z = z.max(0);
    let ones = z.min(single_op.max(0));
    let rest = z - ones;
    let in_groups: i64 = group_sizes.iter().sum::<usize>() as i64;
    let g = rest.min(in_groups);
    let cse = if g > 0 { min_valu_from_select_cse(g, group_sizes) } else { 0 };
    ones + cse + 2 * (rest - g)
}

/// Compute capacity-based lower bound on makespan by minimizing over choice variables (x, y, z).
/// No CP-SAT needed: pure triple loop over small integer ranges.
///
/// - x = number of shiftable VALU that stay on VALU (0..=shiftable_count)
/// - y = number of ConstChoice that choose add_imm/Flow (0..=const_choice_count)
/// - z = number of SelectChoice that choose FMA/VALU (0..=select_choice_count).
///   VALU ops of z FMA selects, at least (`min_valu_from_selects`): the `select_single_op_count`
///   selects outside CSE groups whose multiply-add path is one VALU op (precomputed delta,
///   SsaOp::select_fma_valu_ops) cost 1 each and are taken first; then CSE consumers (1 SUB per
///   active group + 1 per FMA, largest groups first); then the remaining selects, 2 each (sub + fma).
///
/// For each (x,y,z), computes max(ceil(VALU/6), ceil(ALU/12), ceil(Load/2), Flow, ceil(Store/2))
/// then returns the minimum over all (x,y,z), capped below by critical_path_len.
/// When critical_path_len is 0 (as in the CP-SAT model), the result never overestimates the true
/// minimum makespan: any feasible schedule has makespan ≥ this value.
#[allow(clippy::too_many_arguments)]
pub fn compute_capacity_lower_bound_global(
    valu_count: i64,
    alu_count: i64,
    load_count: i64,
    store_count: i64,
    flow_base: i64,
    shiftable_count: i64,
    const_choice_count: i64,
    select_choice_count: i64,
    enable_valu_shift: bool,
    caps: super::makespan_rows::RowCaps,
    critical_path_len: i64,
    cse_groups: Option<&[CseGroup]>,
    select_single_op_count: i64,
) -> CapacityLowerBoundResult {
    let super::makespan_rows::RowCaps {
        valu: valu_cap,
        alu: alu_cap,
        load: load_cap,
        store: store_cap,
        flow: _flow_cap,
    } = caps;
    let mut capacity_lower_bound = critical_path_len;
    if !enable_valu_shift && valu_count > 0 && valu_cap > 0 {
        let valu_only = (valu_count + valu_cap - 1) / valu_cap;
        capacity_lower_bound = capacity_lower_bound.max(valu_only);
    }
    let store_bound = if store_cap > 0 && store_count > 0 {
        (store_count + store_cap - 1) / store_cap
    } else {
        0
    };
    let cse_group_sizes: Option<Vec<usize>> = cse_groups.map(|g| g.iter().map(|grp| grp.consumer_indices.len()).collect());
    // VALU ops from SelectChoice for each z, computed once: the CSE count sorts the group
    // sizes, and doing that inside the triple loop took minutes at 16 rounds.
    let group_sizes: &[usize] = cse_group_sizes.as_deref().unwrap_or(&[]);
    let valu_select_by_z: Vec<i64> = (0..=select_choice_count.max(0))
        .map(|z| min_valu_from_selects(z, select_single_op_count, group_sizes))
        .collect();
    let mut global_min = i64::MAX;
    for x in 0..=shiftable_count {
        let valu_ops = if enable_valu_shift {
            (valu_count - shiftable_count + x).max(0)
        } else {
            valu_count
        };
        let alu_ops = if enable_valu_shift {
            alu_count + 8 * (shiftable_count - x)
        } else {
            alu_count
        };
        for y in 0..=const_choice_count {
            let load_ops = (load_count - y).max(0);
            for z in 0..=select_choice_count {
                let valu_select = valu_select_by_z[z as usize];
                let valu_with_select = valu_ops + valu_select;
                // flow_base already counts all Flow ops (including SelectChoice). When z choose FMA they use VALU;
                // (select_choice_count - z) use vselect (1 Flow each). So total Flow = flow_base + y - z.
                let flow_ops = flow_base + y - z;
                let v = if valu_with_select > 0 && valu_cap > 0 {
                    (valu_with_select + valu_cap - 1) / valu_cap
                } else {
                    0
                };
                let a = if alu_ops > 0 && alu_cap > 0 {
                    (alu_ops + alu_cap - 1) / alu_cap
                } else {
                    0
                };
                let ld = if load_cap > 0 && load_ops > 0 {
                    (load_ops + load_cap - 1) / load_cap
                } else {
                    0
                };
                let fl = flow_ops;
                let lb = v.max(a).max(ld).max(fl).max(store_bound);
                global_min = global_min.min(lb);
            }
        }
    }
    if global_min != i64::MAX {
        capacity_lower_bound = capacity_lower_bound.max(global_min);
    }
    let valu_alu_global_min = if enable_valu_shift && (valu_count > 0 || alu_count > 0 || shiftable_count > 0) {
        (0..=shiftable_count)
            .map(|x| {
                let valu_ops = (valu_count - shiftable_count + x).max(0);
                let alu_ops = alu_count + 8 * (shiftable_count - x);
                let v = if valu_ops > 0 && valu_cap > 0 {
                    (valu_ops + valu_cap - 1) / valu_cap
                } else {
                    0
                };
                let a = if alu_ops > 0 && alu_cap > 0 {
                    (alu_ops + alu_cap - 1) / alu_cap
                } else {
                    0
                };
                v.max(a)
            })
            .min()
            .unwrap_or(0)
    } else {
        0
    };
    let load_bound = if load_cap > 0 && (load_count - const_choice_count).max(0) > 0 {
        ((load_count - const_choice_count).max(0) + load_cap - 1) / load_cap
    } else {
        0
    };
    CapacityLowerBoundResult {
        capacity_lower_bound,
        valu_alu_global_min,
        load_bound,
        store_bound,
    }
}


/// Optional hints and segment input for SSA CP-SAT.
/// Use struct literal syntax to pass only what you need; omit fields for `None`.
/// Example: `SsaCpsatHints { greedy_hints: Some(&hints), ..Default::default() }`
#[derive(Debug, Clone, Default)]
pub struct SsaCpsatHints<'a> {
    /// Cycle assignments from greedy scheduler (warm start).
    pub greedy_hints: Option<&'a [i32]>,
    /// Shift decisions from greedy (op ID -> should shift to ALU).
    pub shift_hints: Option<&'a HashSet<usize>>,
    /// Per-lane cycles of hinted shifted ops whose lanes are not all in the op's cycle (the
    /// greedy's split shifts): op ID -> VLEN lane cycles, the op's hinted cycle being their
    /// maximum. An op in `shift_hints` without an entry runs all lanes in its hinted cycle.
    pub shifted_lane_cycle_hints: Option<&'a HashMap<usize, Vec<i32>>>,
    /// Forced shift decisions (op ID -> must shift to ALU). Unlike shift_hints, these are enforced as constraints.
    pub forced_shifts: Option<&'a HashSet<usize>>,
    /// SelectChoice decisions from greedy (op ID -> use FMA path).
    pub select_choice_hints: Option<&'a HashSet<usize>>,
    /// ConstChoice decisions from greedy (op ID -> use add_imm / Flow). If set, ops in this set get hint 1 (add_imm).
    pub const_add_imm_hints: Option<&'a HashSet<usize>>,
    /// Segment mode: (VReg, op index of last use); adds fixed [0, end] intervals to scratch (per-section feasibility).
    pub initial_live: Option<&'a [(VReg, usize)]>,
    /// A cut clock and exterior reservations shared by every choice of encoding.
    pub issue_calendar: Option<&'a crate::kernel_builder::subprogram::IssueCalendar>,
    /// First readable cycle of each cut live-in, including fixed-address values.
    /// Synthetic shared SUBs read their own subset of these values.
    pub live_in_ready: Option<&'a HashMap<VReg, i32>>,
    /// Segment mode: VRegs defined in this segment but last-used in a later section. Their scratch interval must extend to segment end (max cycle).
    pub live_out_vregs: Option<&'a HashSet<VReg>>,
    /// Segment mode: VRegs defined in the previous section but last-used in a later section (live for the whole of this segment). Their scratch interval is [0, segment_end].
    pub live_through_vregs: Option<&'a HashSet<VReg>>,
    /// Op IDs of vbroadcasts to hint for elimination (try eliminate_vb = true).
    pub eliminate_vbroadcast_hints: Option<&'a HashSet<usize>>,
    /// CSE groups for shared SUB. When set and non-empty, CP-SAT uses shared-SUB model for those groups.
    pub cse_groups: Option<&'a [super::cse_groups::CseGroup]>,
    /// Vector group key/alias → lane VRegs. The scratch model needs it to see that reading a
    /// lane keeps a decomposed vector live and reading an alias keeps its lanes live.
    pub vector_group_lanes: Option<&'a HashMap<VReg, Vec<VReg>>>,
    /// Op ID -> the eight ALU lane cycles to hint for an op hinted as shifted (`shift_hints`).
    /// Without an entry all eight lanes are hinted at the op's cycle (the greedy's convention).
    /// Used to warm-start from an earlier CP-SAT solution whose lanes differ.
    pub alu_lane_hints: Option<&'a HashMap<usize, Vec<i32>>>,
    /// Window optimality probe (analysis only): hold every op outside the window at its
    /// reference cycle and let the ops inside move. See `cpsat_scheduler::window`.
    pub window: Option<&'a super::window::CpsatWindow>,
    /// The zero VReg is reserved (scratch address 0 holds 0, no op produces it). Only then may
    /// an ALU-derived ConstChoice alternative read 0 without a producer (the model switches
    /// such an alternative off); otherwise a missing 0 is an error like any missing operand.
    pub zero_reserved: bool,
    /// Alternative groups offered to the solver (alt_groups.rs); whole-kernel solves only.
    pub alt_groups: Option<&'a [super::alt_groups::AltGroup]>,
    /// Fix the implementation of every offered group for a matched scheduling control.
    /// Supply no inline greedy hint when fixing a non-inline implementation.
    pub fixed_alt_choices: Option<&'a [usize]>,
}

/// Result from SSA CP-SAT scheduling with VALU shift decisions
#[derive(Debug, Clone)]
pub struct SsaCpsatResult {
    /// Cycle assignment for each op (indexed by op position in input slice)
    /// For shifted VALU ops, this is the completion_cycle (max of all 8 ALU cycles)
    pub cycle_assignments: Vec<i32>,
    /// Total makespan (number of cycles)
    pub makespan: usize,
    /// Solver status
    pub status: CpsatStatus,
    /// Time spent solving (seconds)
    pub solve_time_secs: f64,
    /// Native solver response diagnostics. Absent when a solve was unnecessary.
    pub(crate) solve_stats: Option<super::window::WindowSolveStats>,
    /// Makespan gap relative to the incumbent (0.0 when the integer makespan is proved).
    pub gap: f64,
    /// Set of op IDs that should be shifted from VALU to ALU
    pub shifted_ops: HashSet<usize>,
    /// Individual ALU cycle assignments for shifted VALU ops
    /// Maps op ID -> [cycle0, cycle1, ..., cycle7] (8 cycles, one per ALU op)
    pub shifted_alu_cycles: HashMap<usize, Vec<i32>>,
    /// ConstChoice encoding per op ID (exactly one variant per ConstChoice op).
    pub const_choice_encoding: std::collections::HashMap<usize, crate::types::ConstChoiceEncoding>,
    /// SelectChoice encoding per op ID (exactly one variant per SelectChoice op).
    pub select_choice_encoding: std::collections::HashMap<usize, crate::types::SelectChoiceEncoding>,
    /// Number of empty cycles (makespan minus max cycle used). 0 when schedule has no gaps.
    pub empty_cycle_count: usize,
    /// True when makespan equals capacity lower bound (structural bound caused the gap).
    pub makespan_driven_by_capacity: bool,
    /// Proven lower bound from CP-SAT's objective bound, converted to cycles.
    pub lb_cycles: Option<usize>,
    /// Scope of `lb_cycles`, including any heuristic search restrictions on issue dates.
    pub lb_scope: &'static str,
    /// Op IDs of vbroadcasts that were eliminated (not emitted; consumers use scalar producer).
    pub eliminated_vbroadcast_ops: HashSet<usize>,
    /// For each eliminated vb op ID, the op ID of its scalar producer (for lowering).
    pub eliminated_vb_to_scalar_producer: HashMap<usize, usize>,
    /// CSE group results (Phase A: sub_active, sub_cycle). Indexed by group index. Empty when no CSE groups.
    pub cse_group_results: Vec<super::cse_groups::CseGroupResult>,
    /// Same constraints as the CP-SAT model (for bulk-move simulator and validation).
    pub schedule_constraints: Vec<crate::schedule_constraints::ScheduleConstraint>,
    /// Alternative groups: the implementation chosen per group and the absent optional
    /// producers (`None` without groups). `cycle_assignments` then covers the expanded op list
    /// (program ops, then template ops); apply with [`super::alt_groups::resolve`].
    pub alt_resolution: Option<super::alt_groups::AltResolution>,
    /// Vector-constant choice: sites that took their alternative and roots that are absent
    /// (empty without `--transform vector-constants-choice`). Apply it with
    /// [`super::vector_const_choice::resolve`] before address assignment.
    pub vector_const_resolution: super::vector_const_choice::Resolution,
}

/// Compute ASAP (As Soon As Possible) cycle for each SSA op.
/// Uses the RAW dependencies from dep_ids, with per-edge precedence offsets, and the memory
/// edges from mem_deps, with their own latency (0 for WAR).
///
/// # Arguments
/// * `ops` - SSA operations to compute bounds for
/// * `shiftable_set` - Set of op *indices* that are shiftable VALU ops
pub fn compute_ssa_asap(ops: &[SsaOp], shiftable_set: &HashSet<usize>) -> HashMap<usize, i32> {
    let mut asap: HashMap<usize, i32> = HashMap::new();
    let mut in_degree: HashMap<usize, usize> = HashMap::new();

    // Build id → index mapping for looking up ops by their id
    let id_to_idx: HashMap<usize, usize> = ops
        .iter()
        .enumerate()
        .map(|(idx, op)| (op.id, idx))
        .collect();

    // Edges that hold on one encoding only (a delta SelectChoice's true arm on the vselect
    // form, its delta on the multiply-add form) count like any edge for the order, but bound
    // the op through the cheaper form: ASAP = max(hard edges, min(vselect edges, FMA edges)).
    let fma_only = |op: &SsaOp| op.fma_only_deps.iter().filter(|d| id_to_idx.contains_key(d)).count();
    for op in ops {
        in_degree.insert(op.id, op.dep_ids.len() + op.mem_deps.len() + fma_only(op));
    }

    // Start with ops that have no dependencies. An op's own earliest issue cycle (set only on
    // readers of a live-in of a cut sub-program) is its starting value either way.
    let mut queue: VecDeque<usize> = VecDeque::new();
    for op in ops {
        if let Some(release) = op.earliest_issue {
            asap.insert(op.id, release.max(0));
        }
        if in_degree[&op.id] == 0 {
            queue.push_back(op.id);
            asap.entry(op.id).or_insert(0);
        }
    }

    // Build successor map for efficient lookup
    let mut successors: HashMap<usize, Vec<usize>> = HashMap::new();
    for op in ops {
        for &dep_id in op.dep_ids.iter().chain(op.fma_only_deps.iter().filter(|d| id_to_idx.contains_key(d))) {
            successors.entry(dep_id).or_default().push(op.id);
        }
    }
    // Per-form accumulators of ops with one-form edges.
    let mut on_vselect: HashMap<usize, i32> = HashMap::new();
    let mut on_fma: HashMap<usize, i32> = HashMap::new();
    // Memory edges: successor id and edge latency, by source id
    let mem_successors = memory_successors_by_id(ops);

    // Process in topological order
    while let Some(op_id) = queue.pop_front() {
        let my_asap = *asap.get(&op_id).unwrap_or(&0);
        let pred_idx = id_to_idx[&op_id];
        let pred_is_shiftable = shiftable_set.contains(&pred_idx);
        // Offset is determined by the predecessor (this op): how many cycles until its result is visible
        let offset = ops[pred_idx].precedence_offset_for_asap(pred_is_shiftable);

        let data_succs = successors.get(&op_id).into_iter().flatten().map(|&s| (s, offset));
        let mem_succs = mem_successors.get(&op_id).into_iter().flatten().copied();
        for (succ_id, offset) in data_succs.chain(mem_succs) {
            let new_asap = my_asap + offset;
            let succ = &ops[id_to_idx[&succ_id]];
            let target = if succ.vselect_only_deps.contains(&op_id) {
                on_vselect.entry(succ_id).or_insert(0)
            } else if succ.fma_only_deps.contains(&op_id) {
                on_fma.entry(succ_id).or_insert(0)
            } else {
                asap.entry(succ_id).or_insert(0)
            };
            if new_asap > *target {
                *target = new_asap;
            }

            if let Some(deg) = in_degree.get_mut(&succ_id) {
                *deg -= 1;
                if *deg == 0 {
                    if succ.has_alternative_deps() {
                        let either = on_vselect.get(&succ_id).copied().unwrap_or(0)
                            .min(on_fma.get(&succ_id).copied().unwrap_or(0));
                        let current = asap.entry(succ_id).or_insert(0);
                        *current = (*current).max(either);
                    }
                    queue.push_back(succ_id);
                }
            }
        }
    }

    asap
}

/// Memory-edge successors by source op id: `(target id, latency)`, in op order.
fn memory_successors_by_id(ops: &[SsaOp]) -> HashMap<usize, Vec<(usize, i32)>> {
    let mut succ: HashMap<usize, Vec<(usize, i32)>> = HashMap::new();
    for op in ops {
        for &(src_id, kind) in &op.mem_deps {
            succ.entry(src_id).or_default().push((op.id, kind.latency()));
        }
    }
    succ
}

/// Compute ALAP (As Late As Possible) cycle for each SSA op.
///
/// # Arguments
/// * `ops` - SSA operations to compute bounds for
/// * `horizon` - Maximum cycle (ALAP for sinks = horizon - 1)
/// * `shiftable_set` - Set of op *indices* that are shiftable VALU ops
pub fn compute_ssa_alap(ops: &[SsaOp], horizon: i32, shiftable_set: &HashSet<usize>) -> HashMap<usize, i32> {
    let mut alap: HashMap<usize, i32> = HashMap::new();

    // Build id → index mapping for looking up ops by their id
    let id_to_idx: HashMap<usize, usize> = ops
        .iter()
        .enumerate()
        .map(|(idx, op)| (op.id, idx))
        .collect();

    // Build consumer map (ops that depend on each op)
    let mut consumers: HashMap<usize, Vec<usize>> = HashMap::new();
    for op in ops {
        consumers.insert(op.id, Vec::new());
    }
    for op in ops {
        for &dep_id in &op.dep_ids {
            if let Some(c) = consumers.get_mut(&dep_id) {
                c.push(op.id);
            }
        }
    }
    // Memory-edge successors count towards the out-degree like data consumers.
    let mut mem_out: HashMap<usize, usize> = HashMap::new();
    for op in ops {
        for &(src_id, _) in &op.mem_deps {
            if consumers.contains_key(&src_id) {
                *mem_out.entry(src_id).or_insert(0) += 1;
            }
        }
    }

    // Build out-degree
    let mut out_degree: HashMap<usize, usize> = HashMap::new();
    for op in ops {
        let data = consumers.get(&op.id).map(|c| c.len()).unwrap_or(0);
        out_degree.insert(op.id, data + mem_out.get(&op.id).copied().unwrap_or(0));
    }

    // Start with sinks (ops with no consumers)
    let mut queue: VecDeque<usize> = VecDeque::new();
    for op in ops {
        if out_degree.get(&op.id).copied().unwrap_or(0) == 0 {
            queue.push_back(op.id);
            alap.insert(op.id, horizon - 1);
        }
    }

    let op_by_id: HashMap<usize, &SsaOp> = ops.iter().map(|op| (op.id, op)).collect();

    // Process in reverse topological order
    // In ALAP, we propagate from consumer (op_id) backward to its predecessors (dep_id).
    // The predecessor (dep_id) determines the offset (its result latency).
    while let Some(op_id) = queue.pop_front() {
        let my_alap = *alap.get(&op_id).unwrap_or(&(horizon - 1));

        if let Some(op) = op_by_id.get(&op_id) {
            for &dep_id in &op.dep_ids {
                // A vselect-only edge does not bound its producer: the multiply-add form never
                // reads it (the order still counts it).
                if op.vselect_only_deps.contains(&dep_id) {
                    // Unbounded by this consumer: the horizon, unless another consumer bounds it.
                    alap.entry(dep_id).or_insert(horizon - 1);
                    if let Some(deg) = out_degree.get_mut(&dep_id) {
                        *deg -= 1;
                        if *deg == 0 {
                            queue.push_back(dep_id);
                        }
                    }
                    continue;
                }
                // dep_id is the predecessor — offset is determined by the predecessor
                let pred_idx = id_to_idx[&dep_id];
                let pred_is_shiftable = shiftable_set.contains(&pred_idx);
                // Use min_delay (asap offset) for domain bounding, not max_delay.
                // The CP-SAT model's completion_cycle constraints (section 5c) handle
                // the actual shifted latency; wide domains let the solver decide.
                let offset = ops[pred_idx].precedence_offset_for_asap(pred_is_shiftable);
                let new_alap = my_alap - offset;
                let current = alap.entry(dep_id).or_insert(horizon - 1);
                if new_alap < *current {
                    *current = new_alap;
                }

                if let Some(deg) = out_degree.get_mut(&dep_id) {
                    *deg -= 1;
                    if *deg == 0 {
                        queue.push_back(dep_id);
                    }
                }
            }
            // Memory edges: the source must run `latency` cycles before this op.
            for &(src_id, kind) in &op.mem_deps {
                if !id_to_idx.contains_key(&src_id) {
                    continue;
                }
                let new_alap = my_alap - kind.latency();
                let current = alap.entry(src_id).or_insert(horizon - 1);
                if new_alap < *current {
                    *current = new_alap;
                }
                if let Some(deg) = out_degree.get_mut(&src_id) {
                    *deg -= 1;
                    if *deg == 0 {
                        queue.push_back(src_id);
                    }
                }
            }
        }
    }

    alap
}

/// Compute the maximum-latency critical path length using ALAP offsets.
///
/// This does a forward ASAP-like pass but uses `precedence_offset_for_alap` (max offsets)
/// instead of `precedence_offset_for_asap` (min offsets). The result determines the minimum
/// horizon needed so that ALAP backward propagation doesn't produce negative values.
pub fn compute_max_latency_critical_path(ops: &[SsaOp], shiftable_set: &HashSet<usize>) -> i32 {
    let mut max_asap: HashMap<usize, i32> = HashMap::new();
    let mut in_degree: HashMap<usize, usize> = HashMap::new();
    let id_to_idx: HashMap<usize, usize> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    for op in ops {
        in_degree.insert(op.id, op.dep_ids.len() + op.mem_deps.len());
    }
    let mut queue: VecDeque<usize> = VecDeque::new();
    for op in ops {
        if op.dep_ids.is_empty() && op.mem_deps.is_empty() {
            queue.push_back(op.id);
            max_asap.insert(op.id, 0);
        }
    }
    let mut successors: HashMap<usize, Vec<usize>> = HashMap::new();
    for op in ops {
        for &dep_id in &op.dep_ids {
            successors.entry(dep_id).or_default().push(op.id);
        }
    }
    // Memory edges keep their own latency (no max-delay variant: memory ops are not shifted)
    let mem_successors = memory_successors_by_id(ops);
    while let Some(op_id) = queue.pop_front() {
        let my_asap = *max_asap.get(&op_id).unwrap_or(&0);
        let pred_idx = id_to_idx[&op_id];
        let pred_is_shiftable = shiftable_set.contains(&pred_idx);
        let offset = ops[pred_idx].precedence_offset_for_alap(pred_is_shiftable);
        let data_succs = successors.get(&op_id).into_iter().flatten().map(|&s| (s, offset));
        let mem_succs = mem_successors.get(&op_id).into_iter().flatten().copied();
        for (succ_id, offset) in data_succs.chain(mem_succs) {
            let new_asap = my_asap + offset;
            let current = max_asap.entry(succ_id).or_insert(0);
            if new_asap > *current {
                *current = new_asap;
            }
            if let Some(deg) = in_degree.get_mut(&succ_id) {
                *deg -= 1;
                if *deg == 0 {
                    queue.push_back(succ_id);
                }
            }
        }
    }
    max_asap.values().max().copied().unwrap_or(0) + 1
}

/// Tighten ASAP/ALAP bounds using scratch memory constraints.
pub(crate) fn tighten_asap_alap_by_scratch(
    ops: &[SsaOp],
    asap: &HashMap<usize, i32>,
    alap: &HashMap<usize, i32>,
    horizon: i32,
    scratch_budget: i32,
    verbose: bool,
) -> Option<(HashMap<usize, i32>, HashMap<usize, i32>)> {
    use std::collections::HashMap as StdHashMap;

    // Build VReg -> defining op index mapping
    let mut vreg_def_op: StdHashMap<VReg, usize> = StdHashMap::new();
    for (idx, op) in ops.iter().enumerate() {
        if let Some(dest) = op.dest {
            vreg_def_op.insert(dest, idx);
        }
    }

    // Build VReg -> last use op index mapping (conservative: use latest index)
    let mut vreg_last_use: StdHashMap<VReg, usize> = StdHashMap::new();
    for (idx, op) in ops.iter().enumerate() {
        for vreg in op.reads() {
            vreg_last_use.insert(vreg, idx);
        }
    }

    // Collect VRegs that have both definition and use
    let live_vregs: Vec<VReg> = vreg_def_op
        .keys()
        .filter(|v| vreg_last_use.contains_key(v))
        .copied()
        .collect();

    if live_vregs.is_empty() {
        return Some((asap.clone(), alap.clone()));
    }

    // Build maximum scratch usage profile over cycles
    // For each cycle t, compute maximum scratch usage assuming worst-case scheduling
    // (VRegs live for their longest possible lifetime: def at ASAP, use at ALAP)
    let horizon_usize = horizon as usize;
    let mut max_scratch = vec![0i32; horizon_usize + 1];

    // For each VReg, determine its maximum lifetime based on op windows
    for vreg in &live_vregs {
        let def_idx = *vreg_def_op.get(vreg)?;
        let use_idx = *vreg_last_use.get(vreg)?;
        let def_op_id = ops[def_idx].id;
        let use_op_id = ops[use_idx].id;

        let def_asap = *asap.get(&def_op_id)? as usize;
        let def_alap = *alap.get(&def_op_id)? as usize;
        let use_asap = *asap.get(&use_op_id)? as usize;
        let use_alap = *alap.get(&use_op_id)? as usize;

        // Maximum lifetime: def at ASAP, use at ALAP (longest possible)
        // This gives us the worst-case scratch usage
        let max_def = def_asap;
        let max_use = use_alap.min(horizon_usize);

        // VReg is live from def cycle to use cycle (inclusive)
        // Update scratch profile for this maximum lifetime
        for t in max_def..=max_use {
            if t <= horizon_usize {
                max_scratch[t] += 1;
            }
        }
    }

    // Find cycles where max scratch exceeds budget
    let mut new_asap = asap.clone();
    let mut new_alap = alap.clone();
    let mut changed = false;

    // For each op, if its window includes cycles where max scratch > budget,
    // tighten bounds to avoid those cycles
    for (idx, op) in ops.iter().enumerate() {
        let op_id = op.id;
        let old_asap = *new_asap.get(&op_id)?;
        let old_alap = *new_alap.get(&op_id)?;

        // Find earliest cycle in window where scratch is within budget
        let mut new_asap_val = old_asap;
        for t in (old_asap as usize)..=(old_alap as usize) {
            if t > horizon_usize {
                break;
            }
            if max_scratch[t] <= scratch_budget {
                new_asap_val = t as i32;
                break;
            }
        }

        // Find latest cycle in window where scratch is within budget
        let mut new_alap_val = old_alap;
        for t in ((old_asap as usize)..=(old_alap as usize)).rev() {
            if t > horizon_usize {
                continue;
            }
            if max_scratch[t] <= scratch_budget {
                new_alap_val = t as i32;
                break;
            }
        }

        // Update bounds if tightened
        if new_asap_val > old_asap || new_alap_val < old_alap {
            if new_asap_val > old_asap {
                new_asap.insert(op_id, new_asap_val);
                changed = true;
            }
            if new_alap_val < old_alap {
                new_alap.insert(op_id, new_alap_val);
                changed = true;
            }
        }
    }

    if verbose && changed {
        eprintln!(
            "  Scratch-aware tightening: tightened {} ops to avoid scratch budget violations",
            new_asap.len().max(new_alap.len())
        );
    }

    Some((new_asap, new_alap))
}

// =============================================================================
// Symmetry-aware slot tightening (safe: preserves all valid schedules)
// =============================================================================
//
// The model adds symmetry-breaking constraints: within each ordering_group, ops are
// ordered (cycle[i] <= cycle[j] for consecutive i, j in sort order). So for the k-th
// op (1-based) in a group that uses engine E with capacity C, at most k ops from
// that group can be scheduled at or before any cycle. With capacity C per cycle,
// the earliest cycle that can contain the k-th op is ceil(k/C) - 1. So we can set
// ASAP(op) = max(ASAP(op), ceil(k/C) - 1) for that op. This exclusion is entailed
// by (symmetry + capacity): every feasible schedule satisfying the model's ordering
// constraints already has this op at least at that cycle. No solver needed.
//
// =============================================================================

/// Tighten ASAP using the canonical symmetry ordering and per-engine capacity.
///
/// Requires that `ordering` was built from the same ops and current bounds (see [super::symmetry_ordering::SymmetryOrdering]).
/// For each engine E we take the subsequence of ops in each group that **definitely** use E
/// (same optional-interval exclusions as `tighten_asap_alap_by_slots`). The j-th op (0-based)
/// in that subsequence cannot run before cycle `ceil((j+1)/C) - 1`. We **cap** each push so that
/// we never set `asap[i] > alap[j]` for the next op `j` in the same group, keeping the ordering valid.
///
/// **Strong guarantee:** Only excludes cycles that no feasible schedule uses, given the
/// model's symmetry constraints. All valid schedules are preserved.
pub(crate) fn tighten_asap_by_symmetry_ordering(
    ops: &[SsaOp],
    asap: &HashMap<usize, i32>,
    alap: &HashMap<usize, i32>,
    ordering: &super::symmetry_ordering::SymmetryOrdering,
    caps: super::makespan_rows::RowCaps,
    shiftable_valu: Option<&HashSet<usize>>,
    verbose: bool,
) -> (HashMap<usize, i32>, HashMap<usize, i32>) {
    let super::makespan_rows::RowCaps {
        valu: valu_cap,
        alu: alu_cap,
        load: load_cap,
        store: store_cap,
        flow: flow_cap,
    } = caps;
    use std::collections::HashMap as StdHashMap;

    let engine_caps: StdHashMap<Engine, i64> = [
        (Engine::Valu, valu_cap),
        (Engine::Alu, alu_cap),
        (Engine::Load, load_cap),
        (Engine::Store, store_cap),
        (Engine::Flow, flow_cap),
    ]
    .into_iter()
    .collect();

    let is_optional_on_engine = |idx: usize, engine: Engine| -> bool {
        let op = &ops[idx];
        match engine {
            Engine::Flow => op.opcode == Opcode::SelectChoice,
            Engine::Load => op.opcode == Opcode::ConstChoice,
            Engine::Valu => shiftable_valu.map_or(false, |s| s.contains(&idx)),
            _ => false,
        }
    };

    let mut new_asap = asap.clone();
    let mut new_alap = alap.clone();
    let mut changed_count = 0usize;

    for (_group_key, sorted) in ordering.iter_groups() {
        for (engine, &cap) in &engine_caps {
            if cap <= 0 {
                continue;
            }
            let cap_i64 = cap;

            let engine_chain: Vec<usize> = sorted
                .iter()
                .copied()
                .filter(|&idx| {
                    ops[idx].engine == *engine && !is_optional_on_engine(idx, *engine)
                })
                .collect();

            for (j, &idx) in engine_chain.iter().enumerate() {
                let earliest = ((j + 1) as i64 + cap_i64 - 1) / cap_i64 - 1;
                let earliest_i32 = earliest as i32;
                if earliest_i32 <= 0 {
                    continue;
                }
                // Cap: do not push asap above the next op in the same group's ALAP (keeps ordering valid).
                let pos_in_group = sorted.iter().position(|&p| p == idx).unwrap_or(0);
                let next_alap = if pos_in_group + 1 < sorted.len() {
                    let next_idx = sorted[pos_in_group + 1];
                    *alap.get(&ops[next_idx].id).unwrap_or(&i32::MAX)
                } else {
                    i32::MAX
                };
                let new_asap_val = earliest_i32.min(next_alap);

                let op_id = ops[idx].id;
                let current = *new_asap.get(&op_id).unwrap_or(&0);
                if new_asap_val > current {
                    new_asap.insert(op_id, new_asap_val);
                    changed_count += 1;
                    if verbose && new_asap_val > 100 {
                        eprintln!(
                            "  [symmetry-tighten] ASAP push: idx={} op_id={} engine={:?} pos={}/{} -> {}",
                            idx,
                            op_id,
                            engine,
                            j + 1,
                            engine_chain.len(),
                            new_asap_val
                        );
                    }
                }
            }
        }
    }

    if verbose && changed_count > 0 {
        eprintln!(
            "  Symmetry-aware slot tightening: {} ASAP updates",
            changed_count
        );
    }

    (new_asap, new_alap)
}

/// Build ordering pairs (i, j) for symmetry breaking: cycle[i] <= cycle[j].
///
/// Sort each group by greedy cycle (primary, when available) then ALAP (tiebreaker).
/// Skip a pair whose final domains cannot satisfy its proposed order. This helper is
/// also used to classify declared pairs for diagnostics, so it must not abort a solve.
pub(crate) fn build_ordering_pairs_from_bounds(
    ops: &[SsaOp],
    asap: &HashMap<usize, i32>,
    alap: &HashMap<usize, i32>,
    greedy_hints: Option<&[i32]>,
) -> Vec<(usize, usize)> {
    // Ordered so the pairs come out in the same order on every run.
    let mut groups: std::collections::BTreeMap<Vec<i64>, Vec<usize>> = std::collections::BTreeMap::new();
    for (idx, op) in ops.iter().enumerate() {
        let Some(ref hint) = op.symmetry_hint else {
            continue;
        };
        if hint.ordering_group.is_empty() {
            continue;
        }
        groups
            .entry(hint.ordering_group.clone())
            .or_default()
            .push(idx);
    }
    let mut pairs = Vec::new();
    for indices in groups.values() {
        let mut sorted: Vec<usize> = indices.clone();
        if let Some(hints) = greedy_hints {
            // Primary: greedy cycle. Tiebreaker: ALAP (for determinism and domain consistency).
            sorted.sort_by_key(|&idx| {
                let greedy = hints.get(idx).copied().unwrap_or(0);
                let alap_val = *alap.get(&ops[idx].id).unwrap_or(&0);
                (greedy, alap_val)
            });
        } else {
            sorted.sort_by_key(|&idx| *alap.get(&ops[idx].id).unwrap_or(&0));
        }
        // Verify domain consistency: ASAP[i] <= ALAP[j] for each consecutive pair.
        for w in sorted.windows(2) {
            let i = w[0];
            let j = w[1];
            let asap_i = *asap.get(&ops[i].id).unwrap_or(&0);
            let alap_j = *alap.get(&ops[j].id).unwrap_or(&0);
            if asap_i <= alap_j {
                pairs.push((i, j));
            }
        }
    }
    pairs
}

#[cfg(test)]
#[test]
fn test_ordering_pairs_skip_incompatible_hint_order() {
    use crate::types::SymmetryHint;

    let mut ops = [
        SsaOp::new(3, Engine::Alu, Opcode::Add, None, vec![]),
        SsaOp::new(4, Engine::Alu, Opcode::Add, None, vec![]),
    ];
    for op in &mut ops {
        op.symmetry_hint = Some(SymmetryHint {
            ordering_group: vec![0],
            lexicographic_stream: None,
        });
    }

    let asap = HashMap::from([(3, 4), (4, 1)]);
    let alap = HashMap::from([(3, 5), (4, 2)]);
    assert!(build_ordering_pairs_from_bounds(&ops, &asap, &alap, Some(&[1, 4])).is_empty());
    assert_eq!(build_ordering_pairs_from_bounds(&ops, &asap, &alap, None), vec![(1, 0)]);
    assert_eq!(build_ordering_pairs_from_bounds(&ops, &asap, &alap, Some(&[4, 1])), vec![(1, 0)]);
}

/// Fixpoint pass to repair precedence violations in ASAP/ALAP bounds.
///
/// After tightening passes (slot, scratch) may have narrowed bounds without respecting
/// precedence offsets, this pass does bidirectional propagation:
/// - Forward: increase ASAP[succ] to satisfy `asap[succ] >= asap[pred] + pred.offset_for_asap()`
/// - Backward: decrease ALAP[pred] to satisfy `alap[pred] <= alap[succ] - pred.offset_for_asap()` (same min delay)
///
/// Iterates until convergence (bounded by ops.len() iterations).
///
/// # Returns
/// New (asap, alap) maps with all precedence constraints satisfied.
pub(crate) fn fix_precedence_bounds_fixpoint(
    ops: &[SsaOp],
    asap: &HashMap<usize, i32>,
    alap: &HashMap<usize, i32>,
    shiftable_set: &HashSet<usize>,
) -> (HashMap<usize, i32>, HashMap<usize, i32>) {
    let mut current_asap = asap.clone();
    let mut current_alap = alap.clone();

    let id_to_idx: HashMap<usize, usize> = ops
        .iter()
        .enumerate()
        .map(|(idx, op)| (op.id, idx))
        .collect();

    // Build successor map: pred_id → [succ_id], hard edges only (one-form edges below).
    let mut successors: HashMap<usize, Vec<usize>> = HashMap::new();
    for op in ops {
        for dep_id in op.hard_deps() {
            successors.entry(dep_id).or_default().push(op.id);
        }
    }
    let mem_successors = memory_successors_by_id(ops);
    // Result cycle of a producer by its current ASAP.
    let ready = |asap: &HashMap<usize, i32>, dep_id: usize| -> Option<i32> {
        let idx = *id_to_idx.get(&dep_id)?;
        let offset = ops[idx].precedence_offset_for_asap(shiftable_set.contains(&idx));
        Some(*asap.get(&dep_id).unwrap_or(&0) + offset)
    };

    let max_iters = ops.len();
    for _ in 0..max_iters {
        let mut changed = false;

        // Forward pass: propagate ASAP increases
        for op in ops {
            let pred_idx = id_to_idx[&op.id];
            let pred_is_shiftable = shiftable_set.contains(&pred_idx);
            let offset = op.precedence_offset_for_asap(pred_is_shiftable);
            let pred_asap = *current_asap.get(&op.id).unwrap_or(&0);

            if let Some(succs) = successors.get(&op.id) {
                for &succ_id in succs {
                    let required = pred_asap + offset;
                    let current = current_asap.entry(succ_id).or_insert(0);
                    if required > *current {
                        *current = required;
                        changed = true;
                    }
                }
            }
            for &(succ_id, latency) in mem_successors.get(&op.id).into_iter().flatten() {
                let required = pred_asap + latency;
                let current = current_asap.entry(succ_id).or_insert(0);
                if required > *current {
                    *current = required;
                    changed = true;
                }
            }
        }
        // One-form edges: the op waits for the cheaper of its two forms.
        for op in ops.iter().filter(|op| op.has_alternative_deps()) {
            let form = |deps: &std::collections::BTreeSet<usize>| {
                deps.iter().filter_map(|&d| ready(&current_asap, d)).max().unwrap_or(0)
            };
            let required = form(&op.vselect_only_deps).min(form(&op.fma_only_deps));
            let current = current_asap.entry(op.id).or_insert(0);
            if required > *current {
                *current = required;
                changed = true;
            }
        }

        // Backward pass: propagate ALAP decreases (reverse iteration)
        for op in ops.iter().rev() {
            // A one-form edge does not bound its producer (the other form does not read it).
            for dep_id in op.hard_deps() {
                let pred_idx = id_to_idx[&dep_id];
                let pred_is_shiftable = shiftable_set.contains(&pred_idx);
                // Use min_delay for domain bounding (same as compute_ssa_alap)
                let offset = ops[pred_idx].precedence_offset_for_asap(pred_is_shiftable);
                let succ_alap = *current_alap.get(&op.id).unwrap_or(&0);
                let required = succ_alap - offset;
                let current = current_alap.entry(dep_id).or_insert(required);
                if required < *current {
                    *current = required;
                    changed = true;
                }
            }
            for &(src_id, kind) in &op.mem_deps {
                if !id_to_idx.contains_key(&src_id) {
                    continue;
                }
                let succ_alap = *current_alap.get(&op.id).unwrap_or(&0);
                let required = succ_alap - kind.latency();
                let current = current_alap.entry(src_id).or_insert(required);
                if required < *current {
                    *current = required;
                    changed = true;
                }
            }
        }

        if !changed {
            break;
        }
    }

    (current_asap, current_alap)
}

/// Compute ASAP/ALAP bounds (with optional slot/scratch tightening) for use before greedy scheduling.
/// Call this before the greedy pass so greedy can respect the same domains CP-SAT will use.
/// Horizon is computed without greedy hints (2 * critical path, or n).
#[cfg(feature = "cpsat")]
pub fn compute_ssa_asap_alap_bounds(
    ops: &[SsaOp],
    config: &SsaCpsatConfig,
) -> (HashMap<usize, i32>, HashMap<usize, i32>) {
    // Compute shiftable set from config (same logic as schedule_ssa_cpsat)
    let shiftable_set: HashSet<usize> = if config.enable_valu_shift {
        ops.iter()
            .enumerate()
            .filter(|(_, op)| op.engine == Engine::Valu && op.opcode.can_shift_to_alu())
            .map(|(idx, _)| idx)
            .collect()
    } else {
        HashSet::new()
    };

    let asap = compute_ssa_asap(ops, &shiftable_set);
    let n = ops.len();
    let critical_path_len = asap.values().max().copied().unwrap_or(0) + 1;
    let max_latency_critical_path = compute_max_latency_critical_path(ops, &shiftable_set);
    let horizon = (critical_path_len * 2).max(max_latency_critical_path * 2).max(n as i32);
    let alap = compute_ssa_alap(ops, horizon, &shiftable_set);
    let mut current_asap = asap;
    let mut current_alap = alap;
    let machine = &config.machine;
    let valu_cap = machine.valu_slots as i64;
    let alu_cap = machine.alu_slots as i64;
    let load_cap = machine.load_slots as i64;
    let store_cap = machine.store_slots as i64;
    let flow_cap = machine.flow_slots as i64;
    let scratch_budget = config.scratch_budget as i32;
    let verbose = false;

    if config.asap_alap_tightening.use_energetic() {
        let caps = super::makespan_rows::RowCaps {
            valu: valu_cap,
            alu: alu_cap,
            load: load_cap,
            store: store_cap,
            flow: flow_cap,
        };
        let (slot_asap, slot_alap, _) = super::resource_bounds::tighten_asap_alap_by_resources(
            ops,
            &current_asap,
            &current_alap,
            horizon,
            &caps,
            &shiftable_set,
        );
        current_asap = slot_asap;
        current_alap = slot_alap;
    }

    if config.enable_scratch_tightening && scratch_budget > 0 {
        if let Some((scratch_asap, scratch_alap)) = tighten_asap_alap_by_scratch(
            ops,
            &current_asap,
            &current_alap,
            horizon,
            scratch_budget,
            verbose,
        ) {
            current_asap = scratch_asap;
            current_alap = scratch_alap;
        }
    }

    // After tightening, re-propagate precedence constraints to restore consistency.
    // Slot/scratch tightening is precedence-unaware, so it can violate precedence edges.
    if config.asap_alap_tightening.enable_tightening() || config.enable_scratch_tightening {
        let (fixed_asap, fixed_alap) =
            fix_precedence_bounds_fixpoint(ops, &current_asap, &current_alap, &shiftable_set);
        current_asap = fixed_asap;
        current_alap = fixed_alap;
    }

    (current_asap, current_alap)
}
