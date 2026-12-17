//! Pipeline abstraction for the SSA scheduling pipeline.
//!
//! This module formalizes the scheduling pipeline as a sequence of passes
//! operating on shared `PipelineContext`. Each pass implements the `Pass` trait,
//! reads from the context, performs its work, and writes results back.
//!
//! ## Pipeline Variants
//!
//! - **Greedy pipeline**: [Transforms] → Dependencies → DCE → Greedy → Barriers → Filter → Addresses → Lower
//! - **CP-SAT pipeline**: [Transforms] → Dependencies → DCE → Bounds → Greedy (hints) → Per-section feasibility
//!   → Barriers → CP-SAT → Filter → Addresses → Lower
//!
//! ## Design
//!
//! The `PipelineContext` struct consolidates the 20+ local variables that previously
//! flowed through `build_and_schedule_with_options` and `build_and_schedule_cpsat`.
//! Each pass is a unit struct that delegates to the existing function implementations.

pub mod context;
pub mod passes;

use std::collections::HashMap;
use std::time::Instant;

use crate::address_assign::{build_vreg_metadata, AddressAssignmentResult, VRegMeta};
use crate::schedule_constraints::ScheduleConstraint;
use crate::types::{MemLocation, Op, SsaOp, UsageAccounting, VReg};

use super::emit_ssa::ConstAlternative;
use super::ssa_program::SsaProgram;
use super::tick_tock_ssa::SsaScheduleResult;

use passes::{
    AssignAddressesPass, ComputeBoundsPass, ComputeDependenciesPass, DcePass, ElideBarriersPass,
    FilterDeadStoresPass, GreedyJustifyPass, GreedySchedulePass, LowerToOpsPass, TransformPass,
};
use passes::{
    ConstChoiceHintPass, ScheduleWithFixedChoicesPass, SelectChoiceHintPass, ValuShiftHintPass,
};
#[cfg(feature = "cpsat")]
use passes::{BulkMoveCompactionPass, CpSatSchedulePass};

pub use context::{
    BoundsConfig, PassReport, PipelineConfig, SchedulingBounds, SchedulingDecisions,
    SchedulingMetrics,
};
#[cfg(feature = "cpsat")]
pub use context::CpSatPipelineConfig;

// ============================================================================
// Pass Trait
// ============================================================================

/// A single optimization or transformation pass in the pipeline.
///
/// Each pass reads from and writes to `PipelineContext`. The `run` method
/// returns a short summary string on success (e.g. "213 cycles") or an
/// error message on failure.
pub trait Pass {
    /// Human-readable name for this pass (used in reports and logging).
    fn name(&self) -> &'static str;

    /// Execute this pass, reading from and writing to the pipeline context.
    ///
    /// Returns a short summary string on success, or an error string on failure.
    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String>;
}

// ============================================================================
// CP-SAT Extra Results
// ============================================================================

/// Additional CP-SAT-specific results that aren't part of the core pipeline.
///
/// These are only populated when the CP-SAT path is used and are forwarded
/// into `SsaScheduleResult` for bulk-move simulation and diagnostics.
#[derive(Debug, Clone, Default)]
pub struct CpSatExtra {
    /// Empty cycle count in the schedule.
    pub empty_cycle_count: usize,
    /// Whether makespan was driven by capacity lower bound.
    pub makespan_driven_by_capacity: bool,
    /// Schedule constraints for bulk-move simulator.
    pub schedule_constraints: Vec<ScheduleConstraint>,
    /// SSA-level cycle assignments (same index space as schedule_constraints).
    pub ssa_cycle_assignments: Vec<i32>,
    /// SSA-level (id, dep_ids) per op for bulk-move.
    pub ssa_ops_bulk_move: Vec<(usize, Vec<usize>)>,
    /// Proven lower bound on cycles.
    pub lb_cycles: Option<usize>,
    /// Scope of the CP-SAT bound.
    pub lb_scope: Option<&'static str>,
    /// Scratch budget the full-kernel CP-SAT model was given (0 = no scratch constraint).
    pub cpsat_scratch_budget: Option<usize>,
    /// Status and timing of the schedule’s native CP-SAT solve, when there was one.
    pub solve: Option<(crate::cpsat_scheduler::window::WindowSolveStats, crate::cpsat_scheduler::CpsatStatus)>,
}

// ============================================================================
// Pipeline Context
// ============================================================================

/// Shared mutable state flowing through the scheduling pipeline.
///
/// Consolidates the 20+ local variables from the old orchestration functions
/// into a single struct that each pass reads from and writes to.
pub struct PipelineContext {
    // --- Program IR ---
    /// SSA operations (modified in-place by passes).
    pub ops: Vec<SsaOp>,
    /// VReg → defining op index.
    pub vreg_def: HashMap<VReg, usize>,
    /// Total VRegs allocated during emission.
    pub vreg_count: u32,
    /// Constant encoding alternatives (Load vs AddImm vs AluDerive).
    pub const_alternatives: Vec<ConstAlternative>,
    /// VReg representing constant 0 (address 0), if reserved.
    pub zero_vreg: Option<VReg>,
    /// Maps vector group alias VRegs to their 8 scalar lane VRegs (for scatter loads).
    pub vector_group_lanes: HashMap<VReg, Vec<VReg>>,
    /// Alternative groups offered to the whole-kernel CP-SAT solve (cpsat_scheduler/alt_groups.rs);
    /// empty unless a pass adds them. Resolved right after the solve.
    pub alt_groups: Vec<crate::cpsat_scheduler::alt_groups::AltGroup>,
    /// Per transform applied by `TransformPass`, in order: its name and the sites it rewrote
    /// (0 when it matched nothing or refused the program).
    pub transform_sites: Vec<(String, usize)>,
    pub two_bit_path_candidates: Vec<(u32, usize)>,
    pub early_branch_bit_sites: Vec<(u32, u32)>,
    pub shared_route_report: Option<crate::kernel_builder::transform::shared_route::SharedRouteReport>,
    pub route_lane_report: crate::kernel_builder::transform::route_produced_lanes::RouteReport,
    pub packet_bank_selection: Option<crate::kernel_builder::transform::packet_grandchild_bank::BankSelectionReport>,
    pub pure_cse: Option<crate::kernel_builder::transform::pure_cse::PureCseReport>,
    /// Input of the `tree-access` transform: the emission options of the program and the
    /// record of the alternatives the emitter built next to each choice site. Set by the
    /// kernel builder when that transform is requested; `TransformPass` takes it.
    pub tree_access: Option<(
        crate::kernel_builder::config::ProblemSpec,
        crate::kernel_builder::transform::TreeAccessInstantiation,
    )>,

    /// Exact footprint of the restored D3 table, when emitted.
    pub(crate) restored_affine_tree: Option<MemLocation>,

    // --- Scheduling state ---
    /// ASAP/ALAP bounds (populated by ComputeBoundsPass, consumed by greedy + CP-SAT).
    pub bounds: Option<SchedulingBounds>,
    /// Decisions from the greedy scheduling pass (used as CP-SAT hints).
    pub greedy_decisions: SchedulingDecisions,
    /// Final scheduling decisions (greedy or CP-SAT).
    pub final_decisions: SchedulingDecisions,
    /// Metrics from the greedy scheduling pass.
    pub greedy_metrics: SchedulingMetrics,
    /// Metrics from the final scheduling pass.
    pub final_metrics: SchedulingMetrics,

    // --- Post-scheduling state ---
    /// Address assignment result (populated by AssignAddressesPass).
    pub address_result: Option<AddressAssignmentResult>,
    /// Lowered concrete ops (populated by LowerToOpsPass).
    pub lowered_ops: Option<Vec<Op>>,
    /// Usage accounting (computed after address assignment, before lowering).
    pub usage_accounting: UsageAccounting,
    /// VReg metadata for liveness debugging (computed after address assignment, before lowering).
    pub vreg_metadata: HashMap<VReg, VRegMeta>,
    /// CP-SAT-specific extra results (None for greedy path).
    pub cpsat_extra: Option<CpSatExtra>,

    // --- Configuration ---
    /// Pipeline configuration.
    pub config: PipelineConfig,

    // --- Diagnostics ---
    /// Reports from each pass (timing, summaries).
    pub reports: Vec<PassReport>,
    /// Peak words of the per-section scratch check on the greedy schedule (see
    /// `SsaScheduleResult::section_check_peak`).
    pub section_check_peak: Option<usize>,
    /// Stage 1 store legality (`memory_contract::check_store_legality`), checked by
    /// `ComputeDependenciesPass` on the finished program: the contract and the problem's region
    /// map. Set by the kernel builder; None skips the check.
    pub memory_contract: Option<StoreContract>,
    /// Set when `ops` is a cut of a program (`kernel_builder::subprogram`): its live-ins and
    /// live-outs. The CP-SAT pass then solves in segment mode (the live-ins occupy scratch
    /// until their last read, the live-outs to the end) and address assignment places them.
    /// None for a whole kernel.
    pub subprogram: Option<super::subprogram::SubprogramBoundary>,
}

/// What `ComputeDependenciesPass` checks stores against: a memory contract and the problem
/// instance's map from memory locations to its region names.
#[derive(Clone)]
pub struct StoreContract {
    pub contract: crate::kernel_builder::memory_contract::MemoryContract,
    pub regions: std::sync::Arc<dyn crate::kernel_builder::memory_contract::RegionMap>,
}

impl std::fmt::Debug for StoreContract {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "StoreContract({} on {})", self.contract.name, self.regions.problem())
    }
}

impl PipelineContext {
    /// Create a new pipeline context from an SsaProgram and configuration.
    pub fn new(program: SsaProgram, config: PipelineConfig) -> Self {
        let SsaProgram {
            ops,
            vreg_def,
            vreg_count,
            const_alternatives,
            zero_vreg,
            vector_group_lanes,
        } = program;

        PipelineContext {
            ops,
            vreg_def,
            vreg_count,
            const_alternatives,
            zero_vreg,
            vector_group_lanes,
            alt_groups: Vec::new(),
            transform_sites: Vec::new(),
            two_bit_path_candidates: Vec::new(),
            early_branch_bit_sites: Vec::new(),
            shared_route_report: None,
            route_lane_report: Default::default(),
            packet_bank_selection: None,
            pure_cse: None,
            tree_access: None,
            restored_affine_tree: None,
            bounds: None,
            greedy_decisions: SchedulingDecisions::default(),
            final_decisions: SchedulingDecisions::default(),
            greedy_metrics: SchedulingMetrics::default(),
            final_metrics: SchedulingMetrics::default(),
            address_result: None,
            lowered_ops: None,
            usage_accounting: UsageAccounting::default(),
            vreg_metadata: HashMap::new(),
            cpsat_extra: None,
            config,
            reports: Vec::new(),
            section_check_peak: None,
            memory_contract: None,
            subprogram: None,
        }
    }

    /// The per-section scratch check on the greedy schedule, before any repair: which
    /// sections the per-section CP-SAT must repair. Counted with the allocator's intervals
    /// (shifted lanes, multiply-add selects, ALU-derived constants, vector groups) on
    /// `scratch_time` (`round_budget::section_budget`): on the phase timeline its peak is
    /// the allocator's peak live words. A section within the budget can still lack an address
    /// layout (the `words` model's known limit, docs/ALLOCATION_CONJECTURES.md); the check
    /// bounds words, not layouts.
    ///
    /// # Arguments
    /// * `budget` - Words available to allocatable values
    /// * `scratch_time` - Timeline of the CP-SAT scratch model
    ///
    /// # Returns
    /// Per-section peaks, or `Err` if the schedule reads a value before it is written.
    pub fn greedy_section_check(
        &self,
        budget: usize,
        scratch_time: crate::cpsat_scheduler::ScratchTime,
    ) -> Result<super::round_budget::SectionBudgetResult, String> {
        let fma = self.greedy_decisions.select_fma_ops();
        let alu_derive = self.greedy_decisions.alu_derive_ops();
        super::round_budget::section_budget(
            &self.ops,
            budget,
            Some(&fma),
            None,
            scratch_time,
            &super::round_budget::SectionLiveness {
                shifted_alu_cycles: Some(&self.greedy_decisions.shifted_alu_cycles),
                const_alu_derive_ops: Some(&alu_derive),
                vector_group_lanes: Some(&self.vector_group_lanes),
            },
        )
    }

    /// Run a pass with timing and report recording.
    pub fn run_pass(&mut self, pass: &impl Pass) -> Result<(), String> {
        let name = pass.name();
        if self.config.verbose {
            eprintln!("[pipeline] Running pass: {}", name);
        }
        let start = Instant::now();
        let detail = pass.run(self)?;
        let duration = start.elapsed();
        if self.config.verbose {
            eprintln!(
                "[pipeline] Pass {} completed in {:.1}ms: {}",
                name,
                duration.as_secs_f64() * 1000.0,
                detail
            );
        }
        self.reports.push(PassReport {
            name,
            duration,
            detail,
        });
        Ok(())
    }

    /// Effective scratch budget accounting for zero_vreg reservation.
    pub fn effective_scratch_budget(&self) -> usize {
        self.config.compiler.effective_scratch_budget(self.zero_vreg.is_some())
    }

    /// Scratch budget for a CP-SAT solve: the effective budget, or 0 (no scratch section in
    /// the model) when the configuration drops the CP-SAT scratch constraint.
    pub fn cpsat_scratch_budget(&self) -> usize {
        self.config.compiler.cpsat_scratch_budget(self.zero_vreg.is_some())
    }

    /// Scratch budget used by the greedy scheduler and justification, after headroom.
    ///
    /// Pool accounting and CP-SAT's policy-only warm start use assignable words,
    /// as the standalone greedy path does. The latter must see the same pressure
    /// budget to reproduce the same calendar when its other settings agree.
    pub fn greedy_budget(&self) -> usize {
        let use_assignable_words = self.config.compiler.scratch_model.is_pools();
        #[cfg(feature = "cpsat")]
        let use_assignable_words = use_assignable_words
            || (self.config.cpsat.is_some()
                && self.config.compiler.cpsat_greedy_policy_bounds
                && !self.config.compiler.debug_ablations.greedy_use_full_bounds);
        let base = if use_assignable_words {
            self.config.scratch_budget.min(self.effective_scratch_budget())
        } else {
            self.config.scratch_budget
        };
        self.config.compiler.greedy_scratch_budget(base)
    }

    // ========================================================================
    // Pipeline orchestration
    // ========================================================================

    /// Lower transforms and compute the live dependency graph before scheduling.
    pub fn run_unplaced_pipeline(&mut self, enable_dce: bool) -> Result<(), String> {
        if self.config.compiler.has_transforms() {
            self.run_pass(&TransformPass)?;
        }
        self.run_pass(&ComputeDependenciesPass)?;
        if enable_dce {
            self.run_pass(&DcePass)?;
            self.run_pass(&ComputeDependenciesPass)?;
        }
        Ok(())
    }

    /// Apply a whole-program origin witness after `run_unplaced_pipeline`.
    /// The original context is unchanged on refusal. Dependencies are checked
    /// against a fresh reconstruction and rebuilt for the selected candidate.
    pub fn apply_origin_certificate(
        &mut self,
        certificate: &crate::kernel_builder::transform::origin_delta::Certificate,
    ) -> Result<(), String> {
        if !self.alt_groups.is_empty()
            || self.subprogram.is_some()
            || self.bounds.is_some()
            || self.address_result.is_some()
            || self.lowered_ops.is_some()
            || self.ops.iter().any(|op| op.cycle >= 0)
        {
            return Err("origin certificate requires an unplaced whole program without alternative groups".into());
        }
        #[cfg(feature = "cpsat")]
        if self.config.cpsat.as_ref().is_some_and(|config| config.tuning.makespan_lower_bound.is_some() || !config.tuning.choice_restrictions.is_empty()) {
            return Err("origin rewrite cannot use external bounds or choice restrictions for a different model".into());
        }
        let shape = self
            .config
            .compiler
            .transform_n_nodes
            .zip(self.config.compiler.transform_batch_size)
            .ok_or_else(|| "origin certificate requires the compiler's concrete program shape".to_string())?;
        let mut ops = self.ops.clone();
        for op in &mut ops {
            op.dep_ids.clear();
            op.mem_deps.clear();
            op.vselect_only_deps.clear();
            op.fma_only_deps.clear();
        }
        let source = SsaProgram {
            ops,
            vreg_def: self.vreg_def.clone(),
            vreg_count: self.vreg_count,
            const_alternatives: self.const_alternatives.clone(),
            zero_vreg: self.zero_vreg,
            vector_group_lanes: self.vector_group_lanes.clone(),
        };
        // A caller may supply explicit edges not derivable from IR metadata.
        // Refuse rather than silently lose any such ordering constraint.
        let baseline = SsaProgram {
            ops: source.ops.clone(),
            vreg_def: source.vreg_def.clone(),
            vreg_count: source.vreg_count,
            const_alternatives: source.const_alternatives.clone(),
            zero_vreg: source.zero_vreg,
            vector_group_lanes: source.vector_group_lanes.clone(),
        };
        let mut rebuilt = PipelineContext::new(baseline, self.config.clone());
        rebuilt.memory_contract = self.memory_contract.clone();
        rebuilt.run_pass(&ComputeDependenciesPass)?;
        if self.ops.len() != rebuilt.ops.len()
            || self.ops.iter().zip(&rebuilt.ops).any(|(a, b)| {
                a.id != b.id
                    || a.dep_ids != b.dep_ids
                    || a.mem_deps != b.mem_deps
                    || a.vselect_only_deps != b.vselect_only_deps
                    || a.fma_only_deps != b.fma_only_deps
            })
        {
            return Err("source dependencies do not match a fresh reconstruction".into());
        }
        let candidate = crate::kernel_builder::transform::origin_apply::propose(&source, shape, certificate)?;
        let mut rebuilt = PipelineContext::new(candidate, self.config.clone());
        rebuilt.memory_contract = self.memory_contract.clone();
        rebuilt.run_pass(&ComputeDependenciesPass)?;
        self.ops = rebuilt.ops;
        self.vreg_def = rebuilt.vreg_def;
        self.vreg_count = rebuilt.vreg_count;
        self.const_alternatives = rebuilt.const_alternatives;
        self.zero_vreg = rebuilt.zero_vreg;
        self.vector_group_lanes = rebuilt.vector_group_lanes;
        Ok(())
    }

    /// Run the greedy-only scheduling pipeline.
    ///
    /// Pipeline: [Transforms] → Dependencies → [DCE → Dependencies] → Bounds → Greedy(PolicyOnly) → Barriers → Filter → Addresses → Lower
    ///
    /// Bounds are computed so ASAP inflation can work in greedy-only mode.
    /// The greedy scheduler receives `GreedyBoundsUsage::PolicyOnly`, which enables
    /// inflation (policy decisions) without activating ASAP deferral or cycle
    /// clamping (core loop mechanics).
    pub fn run_greedy_pipeline(&mut self, enable_dce: bool) -> Result<(), String> {
        self.run_unplaced_pipeline(enable_dce)?;
        self.run_greedy_after_unplaced()
    }

    /// Continue ordinary greedy scheduling after a validated unplaced rewrite.
    pub fn run_greedy_after_unplaced(&mut self) -> Result<(), String> {
        // Opt-in (--greedy-alt-policy): offer alternative groups and resolve them before the
        // greedy, which then schedules an ordinary program. Off by default: nothing runs.
        if self.config.compiler.greedy_alt_policy != passes::resolve_alt_groups::GreedyAltPolicy::Off {
            self.run_pass(&passes::ResolveAltGroupsPass)?;
            self.run_pass(&ComputeDependenciesPass)?;
        }
        self.run_pass(&ComputeBoundsPass)?;
        self.run_pass(&GreedySchedulePass)?;

        // Hint passes (overwrite greedy_decisions only; run when enabled)
        if self.config.compiler.enable_const_choice_hint_pass {
            self.run_pass(&ConstChoiceHintPass)?;
        }
        if self.config.compiler.enable_select_choice_hint_pass {
            self.run_pass(&SelectChoiceHintPass)?;
        }
        if self.config.compiler.enable_valu_shift_hint_pass {
            self.run_pass(&ValuShiftHintPass)?;
        }
        // When any hint pass ran, re-schedule with fixed encodings so op.cycle matches greedy_decisions
        // (avoids inconsistent hints when CP-SAT or greedy-only uses cycle + encoding).
        let any_hint_pass = self.config.compiler.enable_const_choice_hint_pass
            || self.config.compiler.enable_select_choice_hint_pass
            || self.config.compiler.enable_valu_shift_hint_pass;
        if any_hint_pass || self.config.compiler.enable_schedule_with_fixed_choices {
            self.run_pass(&ScheduleWithFixedChoicesPass)?;
        }
        // Forward/backward justification of the greedy schedule (opt-in).
        if self.config.compiler.greedy_justify_iterations > 0 {
            self.run_pass(&GreedyJustifyPass)?;
        }

        // The check the CP-SAT path runs before its per-section repair, on the phase timeline:
        // reported only, for comparison with the allocator's peak of the same schedule. It
        // never fails or changes a greedy-only build: address assignment below is the judge.
        let budget = self.effective_scratch_budget();
        self.section_check_peak = match self
            .greedy_section_check(budget, crate::cpsat_scheduler::ScratchTime::Phase)
        {
            Ok(r) => r.section_peaks.into_iter().max(),
            Err(e) => {
                eprintln!("section check (report only) could not count this schedule: {}", e);
                None
            }
        };

        // In greedy-only mode, final decisions = greedy decisions
        self.final_decisions = self.greedy_decisions.clone();
        self.final_metrics = self.greedy_metrics.clone();

        self.run_pass(&ElideBarriersPass)?;
        self.run_pass(&FilterDeadStoresPass)?;

        // Compute accounting before address assignment (needs SSA ops with metadata)
        self.compute_accounting();

        self.run_pass(&AssignAddressesPass)?;
        self.run_pass(&LowerToOpsPass)?;
        Ok(())
    }

    /// Run the CP-SAT scheduling pipeline.
    ///
    /// Pipeline: Dependencies → [DCE → Dependencies] → Bounds → Greedy (hints)
    ///   → [Per-section feasibility] → Barriers → CP-SAT → Filter → Addresses → Lower
    #[cfg(feature = "cpsat")]
    pub fn run_cpsat_pipeline(&mut self, enable_dce: bool) -> Result<(), String> {
        self.run_unplaced_pipeline(enable_dce)?;
        self.run_cpsat_after_unplaced()
    }

    /// Attach gather alternatives after ordinary hint preparation and barrier elision.
    #[cfg(feature = "cpsat")]
    pub(crate) fn offer_gather_pack_choices(&mut self, first_free_vreg: u32) -> Result<usize, String> {
        if self.subprogram.is_some() || self.ops.iter().any(|op| op.cycle >= 0) || !self.alt_groups.is_empty() {
            return Ok(0);
        }
        let source = SsaProgram {
            ops: self.ops.clone(),
            vreg_def: self.vreg_def.clone(),
            vreg_count: self.vreg_count.max(first_free_vreg),
            const_alternatives: self.const_alternatives.clone(),
            zero_vreg: self.zero_vreg,
            vector_group_lanes: self.vector_group_lanes.clone(),
        };
        let offers = crate::kernel_builder::transform::gather_pack::discover(&source)?;
        for offer in offers {
            self.vreg_count = offer.next_vreg_id;
            self.vector_group_lanes.extend(offer.aliases);
            self.alt_groups.push(offer.group);
        }
        Ok(self.alt_groups.len())
    }

    #[cfg(feature = "cpsat")]
    pub(crate) fn discard_unused_gather_pack_inputs(&mut self) {
        crate::kernel_builder::transform::gather_pack::prune_unused_inputs(
            &self.ops, &self.alt_groups, &mut self.vector_group_lanes,
        );
    }

    /// Continue ordinary CP-SAT scheduling after a checked unplaced rewrite.
    #[cfg(feature = "cpsat")]
    pub fn run_cpsat_after_unplaced(&mut self) -> Result<(), String> {
        self.run_pass(&ComputeBoundsPass)?;
        self.run_pass(&GreedySchedulePass)?;

        // Hint passes (overwrite greedy_decisions; CP-SAT will use as hints)
        if self.config.compiler.enable_const_choice_hint_pass {
            self.run_pass(&ConstChoiceHintPass)?;
        }
        if self.config.compiler.enable_select_choice_hint_pass {
            self.run_pass(&SelectChoiceHintPass)?;
        }
        if self.config.compiler.enable_valu_shift_hint_pass {
            self.run_pass(&ValuShiftHintPass)?;
        }
        // When any hint pass ran, re-schedule with fixed encodings so cycle hints match greedy_decisions
        // (avoids "Merged hint violates engine capacity" in CP-SAT verification).
        let any_hint_pass = self.config.compiler.enable_const_choice_hint_pass
            || self.config.compiler.enable_select_choice_hint_pass
            || self.config.compiler.enable_valu_shift_hint_pass;
        if any_hint_pass || self.config.compiler.enable_schedule_with_fixed_choices {
            self.run_pass(&ScheduleWithFixedChoicesPass)?;
        }
        // Forward/backward justification of the greedy schedule (opt-in).
        if self.config.compiler.greedy_justify_iterations > 0 {
            self.run_pass(&GreedyJustifyPass)?;
        }

        // Per-section feasibility stays in tick_tock_ssa orchestration (not a pass)
        // — it involves conditional looping with CP-SAT sub-calls per section.

        self.run_pass(&ElideBarriersPass)?;
        self.run_pass(&CpSatSchedulePass)?;
        self.run_pass(&BulkMoveCompactionPass)?;
        self.run_pass(&FilterDeadStoresPass)?;

        // Compute accounting before address assignment (needs SSA ops with metadata)
        self.compute_accounting();

        self.run_pass(&AssignAddressesPass)?;
        self.run_pass(&LowerToOpsPass)?;
        Ok(())
    }

    // ========================================================================
    // Accounting
    // ========================================================================

    /// Compute usage accounting and VReg metadata from the current SSA ops.
    ///
    /// Must be called after filtering dead stores and before address assignment,
    /// while SSA ops still have their metadata.
    pub fn compute_accounting(&mut self) {
        self.usage_accounting = UsageAccounting::from_ssa_ops(&self.ops);
        self.vreg_metadata = build_vreg_metadata(&self.ops);
    }

    // ========================================================================
    // Result conversion
    // ========================================================================

    /// Convert the pipeline result into an `SsaScheduleResult`.
    ///
    /// This is called after the pipeline completes to produce the return value
    /// expected by the existing callers.
    pub fn into_result(self) -> Result<SsaScheduleResult, String> {
        let address_result = self
            .address_result
            .ok_or_else(|| "Pipeline incomplete: no address assignment result".to_string())?;
        let ops = self
            .lowered_ops
            .ok_or_else(|| "Pipeline incomplete: no lowered ops".to_string())?;

        let budget_exceeded = address_result.budget_exceeded;

        // Update usage accounting with final peak_live
        let mut usage_accounting = self.usage_accounting;
        usage_accounting.set_peak_live(address_result.peak_live);

        // Cycle count from lowered ops (SelectChoice FMA emits sub+FMA across 2 cycles).
        let base_cycles = self.final_metrics.cycles;
        let cycles = ops
            .iter()
            .map(|op| op.cycle.max(0) as usize)
            .max()
            .map(|m| m + 1)
            .unwrap_or(base_cycles)
            .max(base_cycles);

        Ok(SsaScheduleResult {
            ops,
            cycles,
            address_result,
            vreg_count: self.vreg_count,
            valu_shifted: self.final_decisions.shifted_ops.len(),
            budget_exceeded,
            usage_accounting,
            vreg_metadata: self.vreg_metadata,
            shifted_alu_cycles: self.final_decisions.shifted_alu_cycles,
            empty_cycle_count: self
                .cpsat_extra
                .as_ref()
                .map(|e| e.empty_cycle_count),
            makespan_driven_by_capacity: self
                .cpsat_extra
                .as_ref()
                .map(|e| e.makespan_driven_by_capacity),
            schedule_constraints: self
                .cpsat_extra
                .as_ref()
                .map(|e| e.schedule_constraints.clone()),
            ssa_cycle_assignments: self
                .cpsat_extra
                .as_ref()
                .map(|e| e.ssa_cycle_assignments.clone()),
            ssa_ops_bulk_move: self
                .cpsat_extra
                .as_ref()
                .map(|e| e.ssa_ops_bulk_move.clone()),
            ssa_ops: Some(self.ops.clone()), // Include SSA ops for debugging/inspection
            eliminated_vbroadcast_ops: self
                .final_decisions
                .eliminated_vbroadcast_ops
                .into_iter()
                .collect(),
            lb_cycles: self.cpsat_extra.as_ref().and_then(|e| e.lb_cycles),
            lb_scope: self.cpsat_extra.as_ref().and_then(|e| e.lb_scope),
            cpsat_scratch_budget: self.cpsat_extra.as_ref().and_then(|e| e.cpsat_scratch_budget),
            cpsat_solve: self.cpsat_extra.as_ref().and_then(|e| e.solve.clone()),
            scratch_relaxed: self.config.compiler.is_relaxed_scratch(),
            greedy_justify_summary: self
                .reports
                .iter()
                .rev()
                .find(|r| r.name == "GreedyJustify")
                .map(|r| r.detail.clone()),
            vector_group_lanes: self.vector_group_lanes,
            section_check_peak: self.section_check_peak,
            transform_sites: self.transform_sites,
            two_bit_path_candidates: self.two_bit_path_candidates,
            early_branch_bit_sites: self.early_branch_bit_sites,
            shared_route_report: self.shared_route_report,
            route_lane_report: self.route_lane_report,
            packet_bank_selection: self.packet_bank_selection,
            pure_cse: self.pure_cse,
            subprogram: self.subprogram,
        })
    }
}
