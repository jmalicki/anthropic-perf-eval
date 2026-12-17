//! Pipeline context sub-types.
//!
//! Defines the structured data types that flow through the pipeline:
//! - `SchedulingBounds` — ASAP/ALAP bounds for CP-SAT domains
//! - `SchedulingDecisions` — choice/shift decisions from scheduling passes
//! - `SchedulingMetrics` — cycle count, peak liveness, budget status
//! - `PipelineConfig` — unified configuration for the pipeline
//! - `PassReport` — timing and diagnostics for each pass

use std::collections::{HashMap, HashSet};
use std::time::Duration;

use crate::types::{ConstChoiceEncoding, MachineConfig, SelectChoiceEncoding};

use super::super::config::CompilerConfig;

use crate::cpsat_scheduler::AsapAlapTightening;

#[cfg(feature = "cpsat")]
use crate::cpsat_scheduler::{
    ConstChoiceMode, CpsatTuning, CseGroup, CseGroupResult, OptionalConstraintGroup, SelectChoiceMode, SsaCpsatConfig,
    ValuShiftMode,
};

// ============================================================================
// Scheduling Bounds (CP-SAT domain hints)
// ============================================================================

/// ASAP/ALAP bounds computed from the dependency graph.
///
/// These are domain hints for the CP-SAT solver, not correctness guarantees.
/// Uses min_delay (best-case) for widest valid domains.
#[derive(Debug, Clone, Default)]
pub struct SchedulingBounds {
    /// ASAP (as-soon-as-possible) cycle for each op, keyed by op index.
    pub asap: HashMap<usize, i32>,
    /// ALAP (as-late-as-possible) cycle for each op, keyed by op index.
    pub alap: HashMap<usize, i32>,
}

// ============================================================================
// Scheduling Decisions
// ============================================================================

/// Decisions made by a scheduling pass (greedy or CP-SAT).
///
/// These track which ops were shifted, which encoding was chosen for
/// ConstChoice/SelectChoice, and other scheduling decisions.
#[derive(Debug, Clone, Default)]
pub struct SchedulingDecisions {
    /// VALU ops shifted to ALU (by op ID).
    pub shifted_ops: HashSet<usize>,
    /// SelectChoice encoding per op ID (exactly one variant per SelectChoice op).
    pub select_choice_encoding: HashMap<usize, SelectChoiceEncoding>,
    /// ConstChoice encoding per op ID (exactly one variant per ConstChoice op).
    pub const_choice_encoding: HashMap<usize, ConstChoiceEncoding>,
    /// Individual ALU cycle assignments for shifted VALU ops: op_id → [c0..c7].
    pub shifted_alu_cycles: HashMap<usize, Vec<i32>>,
    /// Op IDs of vbroadcasts eliminated (not emitted; consumers use scalar producer).
    pub eliminated_vbroadcast_ops: HashSet<usize>,
    /// Eliminated vbroadcast op_id → scalar producer op_id mapping.
    pub eliminated_vb_to_scalar_producer: HashMap<usize, usize>,
    /// SelectChoice sub cycles from greedy: op_id → cycle for the sub instruction.
    pub select_sub_cycles: HashMap<usize, i32>,
    /// SelectChoice FMA cycles from greedy: op_id → cycle for the FMA instruction.
    pub select_fma_cycles: HashMap<usize, i32>,
    /// CSE groups for shared SUB (from build_cse_groups). Empty when not used.
    #[cfg(feature = "cpsat")]
    pub cse_groups: Vec<CseGroup>,
    /// CSE group results from CP-SAT (sub_active, sub_cycle per group). Indexed by group.
    #[cfg(feature = "cpsat")]
    pub cse_group_results: Vec<CseGroupResult>,
}

impl SchedulingDecisions {
    /// ConstChoice ops derived on the ALU, by op id (their lowered op reads the producers at
    /// its own cycle, which extends the producers' live intervals).
    pub fn alu_derive_ops(&self) -> HashMap<usize, crate::types::AluDeriveInfo> {
        self.const_choice_encoding
            .iter()
            .filter_map(|(id, enc)| match enc {
                ConstChoiceEncoding::AluDerive(info) => Some((*id, info.clone())),
                _ => None,
            })
            .collect()
    }

    /// SelectChoice ops on the multiply-add path, by op id.
    pub fn select_fma_ops(&self) -> HashSet<usize> {
        self.select_choice_encoding
            .iter()
            .filter(|(_, e)| matches!(e, SelectChoiceEncoding::Fma))
            .map(|(id, _)| *id)
            .collect()
    }
}

// ============================================================================
// Scheduling Metrics
// ============================================================================

/// Metrics from a scheduling pass.
#[derive(Debug, Clone, Default)]
pub struct SchedulingMetrics {
    /// Number of cycles in the schedule.
    pub cycles: usize,
    /// Peak simultaneously-live words.
    pub peak_live: usize,
    /// Whether the scratch budget was exceeded.
    pub budget_exceeded: bool,
    /// Scratch budget the scheduler was given, in words (0 if no scheduler has run).
    pub budget: usize,
    /// Number of cycles in which the greedy scheduler force-scheduled past the budget.
    pub over_budget_cycles: usize,
}

// ============================================================================
// Pipeline Configuration
// ============================================================================

/// Configuration for ASAP/ALAP bounds computation.
///
/// Always available (not feature-gated). Used by both greedy and CP-SAT
/// pipelines. The greedy pipeline uses bounds for ASAP inflation; the CP-SAT
/// pipeline uses them as domain hints for cycle variables.
#[derive(Debug, Clone)]
pub struct BoundsConfig {
    /// ASAP/ALAP tightening mode: none, simple, symmetry-aware, or energetic (default).
    pub asap_alap_tightening: AsapAlapTightening,
    /// When true, symmetry ordering considers precedence in tie-breaking (experimental).
    pub symmetry_precedence_integrated: bool,
    /// When true (default), use capacity-aware deferral in greedy when Full bounds. Uses energetic logic.
    pub enable_capacity_deferral: bool,
}

impl Default for BoundsConfig {
    fn default() -> Self {
        Self {
            asap_alap_tightening: AsapAlapTightening::SymmetryAware,
            symmetry_precedence_integrated: false,
            enable_capacity_deferral: true,
        }
    }
}

/// CP-SAT-specific pipeline configuration.
#[cfg(feature = "cpsat")]
#[derive(Debug, Clone)]
pub struct CpSatPipelineConfig {
    /// Time limit for the full-kernel CP-SAT solve.
    pub time_limit_secs: f64,
    /// Per-solve budget in CP-SAT deterministic time (None = wall-clock limit only).
    pub deterministic_time_limit: Option<f64>,
    /// Switchable solver configuration for the full-kernel solve (default = unchanged behaviour).
    pub tuning: CpsatTuning,
    /// Whether to print verbose solver output.
    pub verbose: bool,
    /// Per-section optimization time (None or Some(0) = feasibility only).
    pub per_section_optimize_secs: Option<f64>,
    /// Forced shift set (ops that must be shifted to ALU).
    pub forced_shifts: Option<HashSet<usize>>,
    /// ConstChoice handling mode.
    pub const_choice_mode: ConstChoiceMode,
    /// SelectChoice handling mode.
    pub select_choice_mode: SelectChoiceMode,
    /// VALU shift handling mode.
    pub valu_shift_mode: ValuShiftMode,
    /// Force zero optimality gap (proven optimal).
    pub force_zero_gap: bool,
    /// ASAP/ALAP tightening mode: none, simple, symmetry-aware, or energetic (default).
    pub asap_alap_tightening: AsapAlapTightening,
    /// Symmetry ordering: integrate precedence in tie-breaking (experimental).
    pub symmetry_precedence_integrated: bool,
    /// Optional constraint groups to disable (redundant/helper constraints). See SsaCpsatConfig.
    pub disable_optional_constraint_groups: HashSet<OptionalConstraintGroup>,
    /// When true (default), build CSE groups for shared SelectChoice SUB. When false, disable for debugging.
    pub enable_cse_groups: bool,
}

#[cfg(feature = "cpsat")]
impl Default for CpSatPipelineConfig {
    fn default() -> Self {
        CpSatPipelineConfig {
            time_limit_secs: 3600.0,
            deterministic_time_limit: None,
            tuning: CpsatTuning::default(),
            verbose: true,
            per_section_optimize_secs: None,
            forced_shifts: None,
            const_choice_mode: ConstChoiceMode::Optimize,
            select_choice_mode: SelectChoiceMode::Optimize,
            valu_shift_mode: ValuShiftMode::Optimize,
            force_zero_gap: false,
            asap_alap_tightening: AsapAlapTightening::SymmetryAware,
            symmetry_precedence_integrated: false,
            disable_optional_constraint_groups: HashSet::new(),
            enable_cse_groups: true,
        }
    }
}

#[cfg(feature = "cpsat")]
impl PipelineConfig {
    /// Build an `SsaCpsatConfig` for the full-kernel CP-SAT solve.
    pub fn to_full_kernel_config(&self, scratch_budget: usize) -> SsaCpsatConfig {
        let cpsat = self.cpsat.as_ref().expect("full kernel requires CP-SAT config");
        SsaCpsatConfig {
            debug_ablations: self.compiler.debug_ablations,
            time_limit_secs: cpsat.time_limit_secs,
            deterministic_time_limit: cpsat.deterministic_time_limit,
            tuning: cpsat.tuning.clone(),
            verbose: cpsat.verbose,
            stop_after_first_solution: false,
            enable_valu_shift: false, // set by caller from pipeline config
            scratch_budget,
            model_name: Some("full_kernel_optimization".to_string()),
            machine: MachineConfig::default(),
            const_choice_mode: cpsat.const_choice_mode,
            select_choice_mode: cpsat.select_choice_mode,
            valu_shift_mode: cpsat.valu_shift_mode,
            force_zero_gap: cpsat.force_zero_gap,
            asap_alap_tightening: cpsat.asap_alap_tightening,
            symmetry_precedence_integrated: cpsat.symmetry_precedence_integrated,
            disable_optional_constraint_groups: cpsat.disable_optional_constraint_groups.clone(),
            ..Default::default()
        }
    }
}

/// Unified pipeline configuration.
#[derive(Debug, Clone)]
pub struct PipelineConfig {
    /// Compilation config (DCE, VALU shift, etc.).
    pub compiler: CompilerConfig,
    /// Machine slot limits.
    pub machine: MachineConfig,
    /// Hardware scratch budget in words.
    pub scratch_budget: usize,
    /// Whether to print verbose output.
    pub verbose: bool,
    /// Whether the greedy scheduler prints its detailed diagnostics (liveness breakdown when
    /// it goes over budget, ASAP inflation stats). Separate from `verbose`, which also turns
    /// on per-pass pipeline logging. The one-line over-budget summary is printed regardless.
    pub greedy_verbose: bool,
    /// Bounds computation configuration (used by both greedy and CP-SAT).
    pub bounds: BoundsConfig,
    /// CP-SAT specific configuration (None for greedy-only pipeline).
    #[cfg(feature = "cpsat")]
    pub cpsat: Option<CpSatPipelineConfig>,
    /// Individually forced shifts for the greedy-only pipeline (ops that must run as 8 scalar
    /// ALU ops). The CP-SAT pipeline carries them in `cpsat.forced_shifts`; read both through
    /// [`PipelineConfig::forced_shift_ids`].
    pub forced_shifts: Option<HashSet<usize>>,
    /// The VALU shift mode the caller asked for, for the greedy-only pipeline (the CP-SAT
    /// pipeline carries it in `cpsat.valu_shift_mode`). Here it only decides whether
    /// `forced_shifts` applies: the greedy-only build does not apply the mode itself (BUGS.md).
    pub valu_shift_mode: crate::cpsat_scheduler::ValuShiftMode,
}

impl PipelineConfig {
    /// Ids of the individually forced shifts that apply to this run, in id order.
    ///
    /// The one place that decides it, for both pipelines: the set and the shift mode come
    /// from the CP-SAT configuration when there is one, else from the greedy-only fields, and
    /// the set applies only under `ValuShiftMode::Optimize`, as in the CP-SAT model (under
    /// `alu` / `valu` every shift decision is fixed by the mode and the set is not read).
    ///
    /// # Returns
    /// The forced ids; empty when no shift is forced or the mode is not `Optimize`.
    pub fn forced_shift_ids(&self) -> std::collections::BTreeSet<usize> {
        use crate::cpsat_scheduler::ValuShiftMode;

        #[cfg(feature = "cpsat")]
        let from_cpsat = self.cpsat.as_ref().map(|c| (c.forced_shifts.as_ref(), c.valu_shift_mode));
        #[cfg(not(feature = "cpsat"))]
        let from_cpsat: Option<(Option<&HashSet<usize>>, ValuShiftMode)> = None;
        let (ids, mode) = from_cpsat.unwrap_or((self.forced_shifts.as_ref(), self.valu_shift_mode));
        if mode != ValuShiftMode::Optimize {
            return Default::default();
        }
        ids.map(|ids| ids.iter().copied().collect()).unwrap_or_default()
    }
}

impl Default for PipelineConfig {
    fn default() -> Self {
        PipelineConfig {
            compiler: CompilerConfig::default(),
            machine: MachineConfig::default(),
            scratch_budget: 1536,
            verbose: true,
            greedy_verbose: false,
            bounds: BoundsConfig::default(),
            #[cfg(feature = "cpsat")]
            cpsat: None,
            forced_shifts: None,
            valu_shift_mode: crate::cpsat_scheduler::ValuShiftMode::Optimize,
        }
    }
}

// ============================================================================
// Pass Report
// ============================================================================

/// Report from a single pass execution.
#[derive(Debug, Clone)]
pub struct PassReport {
    /// Pass name.
    pub name: &'static str,
    /// How long the pass took.
    pub duration: Duration,
    /// Optional detail string (e.g. "213 cycles, peak 1530 words").
    pub detail: String,
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::ValuShiftMode;

    /// The forced set applies only under `ValuShiftMode::Optimize`, in the greedy-only
    /// pipeline exactly as in the CP-SAT pipeline (whose model reads it only there).
    #[test]
    fn test_forced_shift_ids_apply_only_under_optimize() {
        let forced: HashSet<usize> = [7, 3].into_iter().collect();
        let expected: std::collections::BTreeSet<usize> = [3, 7].into_iter().collect();
        for mode in [ValuShiftMode::Optimize, ValuShiftMode::ForceAlu, ValuShiftMode::ForceValu] {
            let want = if mode == ValuShiftMode::Optimize { expected.clone() } else { Default::default() };

            let greedy_only =
                PipelineConfig { forced_shifts: Some(forced.clone()), valu_shift_mode: mode, ..Default::default() };
            assert_eq!(greedy_only.forced_shift_ids(), want, "greedy-only, {:?}", mode);

            #[cfg(feature = "cpsat")]
            {
                let with_cpsat = PipelineConfig {
                    cpsat: Some(CpSatPipelineConfig {
                        forced_shifts: Some(forced.clone()),
                        valu_shift_mode: mode,
                        ..Default::default()
                    }),
                    // The greedy-only fields are not read when CP-SAT follows.
                    forced_shifts: Some([99].into_iter().collect()),
                    valu_shift_mode: ValuShiftMode::Optimize,
                    ..Default::default()
                };
                assert_eq!(with_cpsat.forced_shift_ids(), want, "CP-SAT pipeline, {:?}", mode);
            }
        }
        assert!(PipelineConfig::default().forced_shift_ids().is_empty());
    }
}
