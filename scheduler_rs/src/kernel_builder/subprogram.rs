//! Scheduling a cut of an SSA program on its own: the sub-program entry point.
//!
//! A *cut* is a set of ops of a finished SSA program (after transforms, dependencies and DCE,
//! numbered as the program's scheduler JSON lists them). Scheduled alone it has
//!
//! * **live-ins**: values its ops read that no op of the cut writes. They are in scratch when
//!   the cut starts, at a declared address or one address assignment picks, and readable from
//!   a declared cycle (default 0): a reader of a live-in ready at cycle r issues at r or later
//!   (`SsaOp::earliest_issue`);
//! * **live-outs**: values the cut writes that ops outside it read (plus any declared). They
//!   stay in scratch after the cut's last cycle (`SsaOp::live_out` keeps the greedy from
//!   dropping their producers);
//! * its stores, which write main memory as in the whole program.
//!
//! The cut runs through the same passes as a whole kernel from "ops ready" on: bounds, the
//! greedy warm start, the production CP-SAT model (`CpSatSchedulePass` → `schedule_ssa_cpsat`,
//! the same rows and `CpsatTuning`; its segment mode holds the live-ins and live-outs in the
//! scratch cumulative), address assignment and lowering. There is no second model.
//!
//! Restrictions (each named wherever a result is reported):
//! * live-ins at declared addresses hold their words for the whole cut (address assignment
//!   reserves them; the CP-SAT budget is reduced by their words), a restriction against reusing
//!   a word after its live-in's last read;
//! * no per-section repair: a greedy warm start over the budget is handed to CP-SAT as is;
//! * the machine is the benchmark machine (the greedy's slot widths are constants);
//! * a cut cannot read a vector group that has producers on both sides of the cut.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use serde::Deserialize;

use crate::types::{Engine, Opcode, SsaOp, VReg, VRegWidth};

// ============================================================================
// Specification
// ============================================================================

/// What the caller declares about one live-in (`SubprogramSpec::live_ins`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LiveInSpec {
    /// First cycle in which the value may be read (default 0).
    #[serde(default)]
    pub ready: i32,
    /// Scratch address of the value (its first word); `None` lets address assignment place it.
    #[serde(default)]
    pub addr: Option<i64>,
}

/// The cut to schedule, as JSON (`schedule_ssa_subprogram`'s `cut_json`).
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SubprogramSpec {
    /// Op ids of the cut, as the program's scheduler JSON (`ssa_ops[].id`) lists them.
    /// Barrier pseudo-ops are ignored.
    pub ops: Vec<usize>,
    /// Declarations for live-ins, by value name as in the scheduler JSON (`"v12_v"`,
    /// `"v7_s"`). Every name must be a live-in of the cut; undeclared live-ins get the defaults.
    #[serde(default)]
    pub live_ins: BTreeMap<String, LiveInSpec>,
    /// Values written by the cut to keep live after it, in addition to those that ops outside
    /// the cut read.
    #[serde(default)]
    pub live_outs: Vec<String>,
    /// Scratch words (addresses `0..scratch_budget`); default: the build's scratch size.
    #[serde(default)]
    pub scratch_budget: Option<usize>,
    /// Fixed exterior issue demands in a local clock of known length.
    pub issue_calendar: Option<IssueCalendar>,
    /// A complete schedule to check instead of optimising (the window probe's all-fixed
    /// check): every op is pinned to it, encodings included. The superset test: a control
    /// solution fixed in a model with more alternatives must be feasible at its makespan.
    #[serde(default)]
    pub fixed: Option<FixedSchedule>,
}

/// Fixed exterior issue demand in an exclusive local cycle window.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IssueCalendar {
    /// All slots emitted by the cut must be in `[0, horizon)`.
    pub horizon: i32,
    /// Disjoint, constant-demand ranges per engine.
    #[serde(default)]
    pub reserved: Vec<IssueReservation>,
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IssueReservation {
    /// Native Engine enum name, for example "Valu" or "Alu".
    pub engine: Engine,
    pub start: i32,
    pub end: i32,
    pub slots: usize,
}

impl IssueCalendar {
    fn validate(&self) -> Result<(), String> {
        if self.horizon <= 0 {
            return Err("cut issue calendar: horizon must be positive".into());
        }
        let mut spans = self.reserved.clone();
        spans.sort_by_key(|r| (r.engine as u8, r.start));
        for r in &spans {
            if !matches!(r.engine, Engine::Alu | Engine::Valu | Engine::Load | Engine::Store | Engine::Flow)
                || r.start < 0
                || r.start >= r.end
                || r.end > self.horizon
                || r.slots == 0
                || r.slots > r.engine.slot_limit()
            {
                return Err(format!("cut issue calendar: invalid reservation {r:?}"));
            }
        }
        if spans.windows(2).any(|w| w[0].engine == w[1].engine && w[0].end > w[1].start) {
            return Err("cut issue calendar: overlapping reservations on the same engine".into());
        }
        Ok(())
    }
}

/// A complete reference schedule of a cut (`SubprogramSpec::fixed`), by op id.
#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FixedSchedule {
    /// Op id -> cycle (the last lane's for an op that runs shifted). Every op of the cut that
    /// is not in `dead` must have one.
    pub cycles: BTreeMap<usize, i32>,
    /// Op id -> the eight lane cycles of an op that runs shifted to the scalar ALU.
    #[serde(default)]
    pub shifted_alu_cycles: BTreeMap<usize, Vec<i32>>,
    /// SelectChoice ops in the multiply-add form (the others are vselects).
    #[serde(default)]
    pub select_fma: Vec<usize>,
    /// ConstChoice ops materialised with add_imm (the others load, unless ALU-derived).
    #[serde(default)]
    pub const_add_imm: Vec<usize>,
    /// ConstChoice ops derived on the scalar ALU: op id -> `{left, right, opcode}`.
    #[serde(default)]
    pub const_alu_derive: BTreeMap<usize, AluDeriveSpec>,
    /// Ops the reference did not run (dead stores, alternatives not taken).
    #[serde(default)]
    pub dead: Vec<usize>,
}

/// An ALU derivation of a constant: `left opcode right`, from the values two producer ops write.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AluDeriveSpec {
    pub left: usize,
    pub right: usize,
    /// ALU opcode as the kernel writes it (`+`, `-`, `*`, `<<`).
    pub opcode: String,
}

/// A live-in of a cut: where it is and when it can be read.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct LiveIn {
    /// First cycle in which the value may be read.
    pub ready: i32,
    /// Declared scratch address, if any.
    pub addr: Option<i64>,
}

/// Live-ins and live-outs of a cut (`PipelineContext::subprogram`).
#[derive(Clone, Debug, Default)]
pub struct SubprogramBoundary {
    /// Values read by the cut and written outside it.
    pub live_ins: BTreeMap<VReg, LiveIn>,
    /// Values written by the cut and read after it.
    pub live_outs: BTreeSet<VReg>,
    pub issue_calendar: Option<IssueCalendar>,
    /// The reference to check instead of optimising (`SubprogramSpec::fixed`), indexed by the
    /// cut's op positions; None = optimise.
    #[cfg(feature = "cpsat")]
    pub fixed: Option<crate::cpsat_scheduler::window::WindowReference>,
}

impl SubprogramBoundary {
    /// Words held by live-ins at declared addresses (reserved for the whole cut).
    pub fn fixed_words(&self) -> usize {
        self.live_ins.iter().filter(|(_, l)| l.addr.is_some()).map(|(v, _)| v.size()).sum()
    }

    /// The CP-SAT model's segment inputs: live-ins without a declared address, each with the
    /// index of one of its readers (the model takes the latest read over all readers; the index
    /// is its fallback), and the live-out set.
    ///
    /// # Arguments
    /// * `ops` - The cut's ops, in the order handed to the model
    ///
    /// # Returns
    /// `(initial_live, live_out_vregs)` for `SsaCpsatHints`.
    pub fn segment_inputs(
        &self,
        ops: &[SsaOp],
        vector_group_lanes: &HashMap<VReg, Vec<VReg>>,
    ) -> (Vec<(VReg, usize)>, HashSet<VReg>) {
        let group_of: HashMap<VReg, VReg> =
            vector_group_lanes.iter().flat_map(|(key, lanes)| lanes.iter().map(move |lane| (*lane, *key))).collect();
        let mut reader: BTreeMap<VReg, usize> = BTreeMap::new();
        for (idx, op) in ops.iter().enumerate() {
            for vreg in value_reads(op) {
                let vreg = group_of.get(&vreg).copied().unwrap_or(vreg);
                if self.live_ins.get(&vreg).is_some_and(|l| l.addr.is_none()) {
                    reader.insert(vreg, idx);
                }
            }
        }
        (reader.into_iter().collect(), self.live_outs.iter().copied().collect())
    }
}

// ============================================================================
// Cutting a program
// ============================================================================

/// Parse a value name as the scheduler JSON writes it: `v<id>_s` or `v<id>_v`.
pub fn parse_vreg_name(name: &str) -> Result<VReg, String> {
    let bad = || format!("bad value name {:?} (expected v<id>_s or v<id>_v)", name);
    let rest = name.strip_prefix('v').ok_or_else(bad)?;
    let (id, width) = rest.rsplit_once('_').ok_or_else(bad)?;
    let id: u32 = id.parse().map_err(|_| bad())?;
    match width {
        "s" => Ok(VReg::scalar(id)),
        "v" => Ok(VReg::vector(id)),
        _ => Err(bad()),
    }
}

/// A value name as the scheduler JSON writes it.
pub fn vreg_name(vreg: VReg) -> String {
    format!("v{}_{}", vreg.id, if vreg.width == VRegWidth::Scalar { "s" } else { "v" })
}

/// Every value an op reads or holds live: its operands, its precomputed select delta and its
/// `keep_live` values (what `unplaced_ssa_json` lists as auxiliary uses).
fn value_reads(op: &SsaOp) -> impl Iterator<Item = VReg> + '_ {
    op.reads().chain(op.delta_vreg).chain(op.keep_live.iter().flatten().copied())
}

/// The cut's ops and boundary, ready for `PipelineContext`.
#[derive(Debug)]
pub struct Cut {
    /// The cut's ops in program order, with dependencies and memory edges inside the cut only,
    /// `earliest_issue` on readers of late live-ins and `live_out` on live-out producers.
    pub ops: Vec<SsaOp>,
    /// Defining op index (into `ops`) of every value the cut writes.
    pub vreg_def: HashMap<VReg, usize>,
    /// Live-ins and live-outs.
    pub boundary: SubprogramBoundary,
}

/// Cut `spec.ops` out of a finished program.
///
/// # Arguments
/// * `ops` - The whole program, after transforms, dependencies and DCE
/// * `zero_vreg` - The reserved zero value (scratch word 0), never a live-in
/// * `vector_group_lanes` - The program's vector groups (key/alias -> lanes)
/// * `spec` - The cut
/// * `scratch_size` - Scratch words the cut may use (declared addresses must lie below it)
///
/// # Returns
/// The cut, or why it cannot be scheduled alone.
pub fn cut_program(
    ops: &[SsaOp],
    zero_vreg: Option<VReg>,
    vector_group_lanes: &HashMap<VReg, Vec<VReg>>,
    spec: &SubprogramSpec,
    scratch_size: usize,
) -> Result<Cut, String> {
    if let Some(calendar) = &spec.issue_calendar {
        calendar.validate()?;
    }
    let program_ids: HashSet<usize> = ops.iter().map(|op| op.id).collect();
    if let Some(missing) = spec.ops.iter().find(|id| !program_ids.contains(id)) {
        return Err(format!("cut: op {} is not in the program", missing));
    }
    let wanted: HashSet<usize> = spec.ops.iter().copied().collect();
    let in_cut = |op: &SsaOp| wanted.contains(&op.id) && op.opcode != Opcode::Barrier;
    let mut cut_ops: Vec<SsaOp> = ops.iter().filter(|op| in_cut(op)).cloned().collect();
    if cut_ops.is_empty() {
        return Err("cut: no ops".to_string());
    }
    let cut_ids: HashSet<usize> = cut_ops.iter().map(|op| op.id).collect();

    // Values written inside / outside the cut. A vector group is written where its key or any
    // lane is written; reading a lane or the alias reads the group.
    let mut group_of: HashMap<VReg, VReg> = HashMap::new();
    for (key, lanes) in vector_group_lanes {
        for lane in lanes {
            group_of.insert(*lane, *key);
        }
    }
    let written_in: HashSet<VReg> = cut_ops.iter().filter_map(|op| op.dest).collect();
    // Live-ins: read here, written outside. A read of a vector group's lane or alias is a read
    // of the group's 8-word block: the live-in is the group key (its lanes are words of it).
    let owner = |v: VReg| group_of.get(&v).copied().unwrap_or(v);
    let mut live_in_set: BTreeSet<VReg> = BTreeSet::new();
    for op in &cut_ops {
        for vreg in value_reads(op) {
            let key = owner(vreg);
            if Some(vreg) == zero_vreg || written_in.contains(&vreg) || written_in.contains(&key) {
                continue;
            }
            if let Some(lanes) = vector_group_lanes.get(&key) {
                if lanes.iter().all(|lane| written_in.contains(lane)) {
                    continue;
                }
                // The model and allocator track this value as one block. They cannot place a
                // live-in block when the cut also defines part of that block.
                if lanes.iter().any(|lane| written_in.contains(lane)) {
                    return Err(format!(
                        "cut: op {} reads {} from vector group {} with producers on both sides of the cut",
                        op.id,
                        vreg_name(vreg),
                        vreg_name(key)
                    ));
                }
            }
            live_in_set.insert(key);
        }
    }
    let mut live_ins: BTreeMap<VReg, LiveIn> = live_in_set.iter().map(|&v| (v, LiveIn::default())).collect();
    for (name, decl) in &spec.live_ins {
        let vreg = parse_vreg_name(name)?;
        let Some(entry) = live_ins.get_mut(&vreg) else {
            return Err(format!("cut: {} is declared as a live-in but is not one", name));
        };
        if decl.ready < 0 {
            return Err(format!("cut: live-in {} has a negative ready cycle", name));
        }
        *entry = LiveIn { ready: decl.ready, addr: decl.addr };
    }
    // Declared addresses: inside scratch, clear of word 0 and of each other.
    let mut fixed = Vec::new();
    for (&vreg, live_in) in &live_ins {
        let Some(lo) = live_in.addr else { continue };
        let hi = lo.checked_add(vreg.size() as i64);
        let Some(hi) = hi.filter(|&hi| lo >= 1 && usize::try_from(hi).is_ok_and(|hi| hi <= scratch_size)) else {
            return Err(format!(
                "cut: live-in {} at {} ({} words) is outside the allocatable scratch [1, {})",
                vreg_name(vreg),
                lo,
                vreg.size(),
                scratch_size
            ));
        };
        fixed.push((lo, hi, vreg));
    }
    fixed.sort_unstable();
    if let Some(w) = fixed.windows(2).find(|w| w[1].0 < w[0].1) {
        return Err(format!("cut: live-ins {} and {} overlap", vreg_name(w[0].2), vreg_name(w[1].2)));
    }

    // Live-outs: written here, read outside (directly or through a vector group), or declared.
    let mut read_outside: HashSet<VReg> = HashSet::new();
    for op in ops.iter().filter(|op| !cut_ids.contains(&op.id)) {
        for vreg in value_reads(op) {
            read_outside.insert(vreg);
            if let Some(key) = group_of.get(&vreg) {
                read_outside.insert(*key);
            }
            if let Some(lanes) = vector_group_lanes.get(&vreg) {
                read_outside.extend(lanes.iter().copied());
            }
        }
    }
    let mut live_outs: BTreeSet<VReg> = written_in.iter().copied().filter(|v| read_outside.contains(v)).collect();
    for name in &spec.live_outs {
        let vreg = parse_vreg_name(name)?;
        if !written_in.contains(&vreg) {
            return Err(format!("cut: {} is declared as a live-out but no op of the cut writes it", name));
        }
        live_outs.insert(vreg);
    }

    // Edges inside the cut only; releases and live-out marks.
    for op in cut_ops.iter_mut() {
        op.dep_ids.retain(|id| cut_ids.contains(id));
        op.vselect_only_deps.retain(|id| cut_ids.contains(id));
        op.fma_only_deps.retain(|id| cut_ids.contains(id));
        op.mem_deps.retain(|(id, _)| cut_ids.contains(id));
        op.cycle = -1;
        let release = value_reads(op).filter_map(|v| live_ins.get(&owner(v))).map(|l| l.ready).max().unwrap_or(0);
        op.earliest_issue = (release > 0).then_some(release);
        op.live_out = op.dest.is_some_and(|d| live_outs.contains(&d));
    }
    let vreg_def: HashMap<VReg, usize> =
        cut_ops.iter().enumerate().filter_map(|(idx, op)| op.dest.map(|d| (d, idx))).collect();
    #[cfg(feature = "cpsat")]
    let fixed = spec.fixed.as_ref().map(|f| fixed_reference(&cut_ops, f)).transpose()?;
    #[cfg(not(feature = "cpsat"))]
    if spec.fixed.is_some() {
        return Err("cut: a fixed reference needs the cpsat feature".to_string());
    }

    Ok(Cut {
        ops: cut_ops,
        vreg_def,
        boundary: SubprogramBoundary {
            live_ins,
            live_outs,
            issue_calendar: spec.issue_calendar.clone(),
            #[cfg(feature = "cpsat")]
            fixed,
        },
    })
}

/// The window probe's reference for a complete fixed schedule of the cut.
///
/// # Arguments
/// * `ops` - The cut's ops, in model order
/// * `fixed` - The reference, by op id
///
/// # Returns
/// The reference indexed by op position, or `Err` naming an op without a cycle, an id that is
/// not in the cut, or a malformed entry.
#[cfg(feature = "cpsat")]
fn fixed_reference(
    ops: &[SsaOp],
    fixed: &FixedSchedule,
) -> Result<crate::cpsat_scheduler::window::WindowReference, String> {
    use crate::types::{AluDeriveInfo, ConstChoiceEncoding, VLEN};

    let ids: HashSet<usize> = ops.iter().map(|op| op.id).collect();
    let named = fixed
        .cycles
        .keys()
        .chain(fixed.shifted_alu_cycles.keys())
        .chain(&fixed.select_fma)
        .chain(&fixed.const_add_imm)
        .chain(fixed.const_alu_derive.keys())
        .chain(&fixed.dead);
    if let Some(stray) = named.into_iter().find(|id| !ids.contains(id)) {
        return Err(format!("fixed: op {} is not in the cut", stray));
    }
    let dead: HashSet<usize> = fixed.dead.iter().copied().collect();
    let mut cycles = Vec::with_capacity(ops.len());
    let mut dead_idx = Vec::new();
    for (idx, op) in ops.iter().enumerate() {
        match fixed.cycles.get(&op.id) {
            Some(&c) if c >= 0 => cycles.push(c),
            _ if dead.contains(&op.id) => {
                cycles.push(-1);
                dead_idx.push(idx);
            }
            _ => return Err(format!("fixed: op {} ({:?}) has no cycle and is not dead", op.id, op.opcode)),
        }
    }
    for (id, lanes) in &fixed.shifted_alu_cycles {
        if lanes.len() != VLEN || lanes.iter().max() != fixed.cycles.get(id) {
            return Err(format!("fixed: op {} needs {} lane cycles whose last is its cycle", id, VLEN));
        }
    }
    let mut const_choice_encoding: HashMap<usize, ConstChoiceEncoding> =
        fixed.const_add_imm.iter().map(|&id| (id, ConstChoiceEncoding::AddImm)).collect();
    for (&id, d) in &fixed.const_alu_derive {
        let opcode = crate::types::Opcode::from_str(&d.opcode)
            .ok_or_else(|| format!("fixed: op {} has an unknown derive opcode {:?}", id, d.opcode))?;
        let info = AluDeriveInfo { left_op_id: d.left, right_op_id: d.right, opcode };
        if const_choice_encoding.insert(id, ConstChoiceEncoding::AluDerive(info)).is_some() {
            return Err(format!("fixed: op {} has two const encodings", id));
        }
    }
    Ok(crate::cpsat_scheduler::window::WindowReference {
        cycles,
        shifted_alu_cycles: fixed.shifted_alu_cycles.iter().map(|(&id, l)| (id, l.clone())).collect(),
        shifted_ops: fixed.shifted_alu_cycles.keys().copied().collect(),
        select_fma_ops: fixed.select_fma.iter().copied().collect(),
        const_choice_encoding,
        dead: dead_idx,
        ..Default::default()
    })
}

// ============================================================================
// Scheduling a cut
// ============================================================================

#[cfg(feature = "cpsat")]
use super::pipeline::PipelineContext;

/// Replace the program in `ctx` (transforms, dependencies and DCE already run) by a cut of it.
///
/// # Arguments
/// * `ctx` - Pipeline context holding the whole program
/// * `spec` - The cut
///
/// # Returns
/// `Err` if the cut cannot be scheduled alone (`cut_program`).
#[cfg(feature = "cpsat")]
pub fn apply_cut(ctx: &mut PipelineContext, spec: &SubprogramSpec) -> Result<(), String> {
    if let Some(budget) = spec.scratch_budget {
        ctx.config.compiler.scratch_size = budget;
        ctx.config.scratch_budget = budget;
    }
    let cut = cut_program(&ctx.ops, ctx.zero_vreg, &ctx.vector_group_lanes, spec, ctx.config.compiler.scratch_size)?;
    ctx.ops = cut.ops;
    ctx.vreg_def = cut.vreg_def;
    ctx.subprogram = Some(cut.boundary);
    Ok(())
}

/// Schedule the cut in `ctx` (`apply_cut`) as a whole kernel is scheduled from "ops ready"
/// on: bounds, greedy warm start (with the configured hint passes and justification),
/// CP-SAT, address assignment, lowering. Per-section repair is not run (the cut has no
/// sections); the CP-SAT model holds the cut's live-ins and live-outs in segment mode.
///
/// # Returns
/// `Err` if a pass fails or the schedule breaks a live-in's ready cycle.
#[cfg(feature = "cpsat")]
pub fn run_subprogram_cpsat(ctx: &mut PipelineContext) -> Result<(), String> {
    use super::pipeline::passes::{
        AssignAddressesPass, BulkMoveCompactionPass, ComputeBoundsPass, ConstChoiceHintPass, CpSatSchedulePass,
        ElideBarriersPass, FilterDeadStoresPass, GreedyJustifyPass, GreedySchedulePass, LowerToOpsPass,
        ScheduleWithFixedChoicesPass, SelectChoiceHintPass, ValuShiftHintPass,
    };
    if ctx.subprogram.is_none() {
        return Err("run_subprogram_cpsat: no cut applied".to_string());
    }
    if ctx.config.cpsat.is_none() {
        return Err("run_subprogram_cpsat: needs the CP-SAT configuration".to_string());
    }
    ctx.run_pass(&ComputeBoundsPass)?;
    ctx.run_pass(&GreedySchedulePass)?;
    let compiler = &ctx.config.compiler;
    let any_hint_pass = compiler.enable_const_choice_hint_pass
        || compiler.enable_select_choice_hint_pass
        || compiler.enable_valu_shift_hint_pass;
    let (const_pass, select_pass, shift_pass, fixed, justify) = (
        compiler.enable_const_choice_hint_pass,
        compiler.enable_select_choice_hint_pass,
        compiler.enable_valu_shift_hint_pass,
        any_hint_pass || compiler.enable_schedule_with_fixed_choices,
        compiler.greedy_justify_iterations > 0,
    );
    if const_pass {
        ctx.run_pass(&ConstChoiceHintPass)?;
    }
    if select_pass {
        ctx.run_pass(&SelectChoiceHintPass)?;
    }
    if shift_pass {
        ctx.run_pass(&ValuShiftHintPass)?;
    }
    if fixed {
        ctx.run_pass(&ScheduleWithFixedChoicesPass)?;
    }
    if justify {
        ctx.run_pass(&GreedyJustifyPass)?;
    }
    ctx.run_pass(&ElideBarriersPass)?;
    ctx.run_pass(&CpSatSchedulePass)?;
    ctx.run_pass(&BulkMoveCompactionPass)?;
    check_releases(ctx)?;
    ctx.run_pass(&FilterDeadStoresPass)?;
    ctx.compute_accounting();
    ctx.run_pass(&AssignAddressesPass)?;
    ctx.run_pass(&LowerToOpsPass)?;
    if let Some(calendar) = ctx.subprogram.as_ref().and_then(|b| b.issue_calendar.as_ref()) {
        let mut counts = HashMap::new();
        for op in ctx.lowered_ops.iter().flatten() {
            if !matches!(op.engine, Engine::Alu | Engine::Valu | Engine::Load | Engine::Store | Engine::Flow) {
                continue;
            }
            if !(0..calendar.horizon).contains(&op.cycle) {
                return Err(format!("cut issue calendar: lowered slot at cycle {} outside horizon", op.cycle));
            }
            *counts.entry((op.engine, op.cycle)).or_insert(0usize) += 1;
        }
        for ((engine, cycle), local) in counts {
            let exterior = calendar
                .reserved
                .iter()
                .find(|r| r.engine == engine && (r.start..r.end).contains(&cycle))
                .map_or(0, |r| r.slots);
            if local + exterior > engine.slot_limit() {
                return Err(format!("cut issue calendar: lowered {engine:?} capacity exceeded at cycle {cycle}"));
            }
        }
    }
    Ok(())
}

/// Every reader of a late live-in issues at or after its ready cycle, every lane of a shifted
/// reader included. The model enforces it even on a fixed reference; this checks the solution.
#[cfg(feature = "cpsat")]
fn check_releases(ctx: &PipelineContext) -> Result<(), String> {
    for op in &ctx.ops {
        let Some(release) = op.earliest_issue else { continue };
        if op.cycle < 0 {
            continue;
        }
        let first = ctx
            .final_decisions
            .shifted_alu_cycles
            .get(&op.id)
            .and_then(|lanes| lanes.iter().copied().min())
            .unwrap_or(op.cycle);
        if first < release {
            return Err(format!(
                "BUG: op {} issues at cycle {} but reads a live-in ready at cycle {}",
                op.id, first, release
            ));
        }
    }
    Ok(())
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Engine, Operand};

    fn op(id: usize, engine: Engine, opcode: Opcode, dest: Option<VReg>, srcs: Vec<VReg>) -> SsaOp {
        SsaOp::new(id, engine, opcode, dest, srcs.into_iter().map(Operand::VReg).collect())
    }

    /// a = x + y (outside); b = a ^ a, c = b + z (cut); d = c * c (outside).
    fn program() -> Vec<SsaOp> {
        let (x, y, z) = (VReg::vector(1), VReg::vector(2), VReg::vector(3));
        let (a, b, c, d) = (VReg::vector(10), VReg::vector(11), VReg::vector(12), VReg::vector(13));
        let mut ops = vec![
            op(0, Engine::Valu, Opcode::Add, Some(a), vec![x, y]),
            op(1, Engine::Valu, Opcode::Xor, Some(b), vec![a, a]),
            op(2, Engine::Valu, Opcode::Add, Some(c), vec![b, z]),
            op(3, Engine::Valu, Opcode::Mul, Some(d), vec![c, c]),
        ];
        ops[1].dep_ids.insert(0);
        ops[2].dep_ids.insert(1);
        ops[3].dep_ids.insert(2);
        ops
    }

    #[test]
    fn test_cut_finds_live_ins_and_live_outs() {
        let spec = SubprogramSpec {
            ops: vec![1, 2],
            live_ins: [("v10_v".to_string(), LiveInSpec { ready: 3, addr: Some(100) })].into_iter().collect(),
            ..Default::default()
        };
        let cut = cut_program(&program(), None, &HashMap::new(), &spec, 1536).unwrap();
        let ids: Vec<usize> = cut.ops.iter().map(|o| o.id).collect();
        assert_eq!(ids, vec![1, 2]);
        let live_ins: Vec<VReg> = cut.boundary.live_ins.keys().copied().collect();
        assert_eq!(live_ins, vec![VReg::vector(3), VReg::vector(10)]);
        assert_eq!(cut.boundary.live_ins[&VReg::vector(10)], LiveIn { ready: 3, addr: Some(100) });
        assert_eq!(cut.boundary.live_outs.iter().copied().collect::<Vec<_>>(), vec![VReg::vector(12)]);
        // The edge from op 0 (outside) is gone; the inside edge stays.
        assert!(cut.ops[0].dep_ids.is_empty());
        assert_eq!(cut.ops[1].dep_ids.iter().copied().collect::<Vec<_>>(), vec![1]);
        assert_eq!(cut.ops[0].earliest_issue, Some(3));
        assert_eq!(cut.ops[1].earliest_issue, None);
        assert!(cut.ops[1].live_out && !cut.ops[0].live_out);
        assert_eq!(cut.boundary.fixed_words(), 8);
        let (initial_live, live_out) = cut.boundary.segment_inputs(&cut.ops, &HashMap::new());
        assert_eq!(initial_live, vec![(VReg::vector(3), 1)]);
        assert_eq!(live_out, [VReg::vector(12)].into_iter().collect());
    }

    #[test]
    fn test_issue_calendar_rejects_overlapping_reservations() {
        let reference = IssueReservation { engine: Engine::Valu, start: 0, end: 3, slots: 1 };
        let other = IssueReservation { start: 2, end: 4, ..reference };
        let calendar = IssueCalendar { horizon: 5, reserved: vec![other, reference] };
        assert!(calendar.validate().unwrap_err().contains("overlap"));
        let other = IssueReservation { engine: Engine::Alu, ..other };
        IssueCalendar { horizon: 5, reserved: vec![other, reference] }.validate().unwrap();
    }

    #[test]
    fn test_cut_rejects_bad_declarations() {
        let ops = program();
        let groups = HashMap::new();
        let with = |name: &str, decl: LiveInSpec| SubprogramSpec {
            ops: vec![1, 2],
            live_ins: [(name.to_string(), decl)].into_iter().collect(),
            ..Default::default()
        };
        // Not a live-in (written inside the cut).
        assert!(cut_program(&ops, None, &groups, &with("v11_v", LiveInSpec::default()), 1536).is_err());
        // Outside scratch.
        for addr in [1530, i64::MAX] {
            let far = LiveInSpec { ready: 0, addr: Some(addr) };
            assert!(cut_program(&ops, None, &groups, &with("v10_v", far), 1536)
                .unwrap_err()
                .contains("outside the allocatable scratch"));
        }
        // Unknown op.
        let spec = SubprogramSpec { ops: vec![1, 99], ..Default::default() };
        assert!(cut_program(&ops, None, &groups, &spec, 1536).is_err());
        // Overlapping declared live-ins.
        let spec = SubprogramSpec {
            ops: vec![1, 2],
            live_ins: [
                ("v10_v".to_string(), LiveInSpec { ready: 0, addr: Some(100) }),
                ("v3_v".to_string(), LiveInSpec { ready: 0, addr: Some(104) }),
            ]
            .into_iter()
            .collect(),
            ..Default::default()
        };
        assert!(cut_program(&ops, None, &groups, &spec, 1536).unwrap_err().contains("overlap"));
    }

    #[test]
    fn test_cut_rejects_reads_across_a_partially_produced_vector_group() {
        let group = VReg::vector(10);
        let lanes: Vec<_> = (11..19).map(VReg::scalar).collect();
        let addr = VReg::scalar(0);
        let group_map = HashMap::from([(group, lanes.clone())]);
        let loads: Vec<_> = lanes
            .iter()
            .enumerate()
            .map(|(id, &lane)| op(id, Engine::Load, Opcode::Load, Some(lane), vec![addr]))
            .collect();
        for value in [group, lanes[1]] {
            let mut ops = loads.clone();
            ops.push(op(8, Engine::Alu, Opcode::Add, Some(VReg::scalar(19)), vec![value, value]));
            let spec = SubprogramSpec { ops: vec![0, 8], ..Default::default() };
            assert!(cut_program(&ops, Some(addr), &group_map, &spec, 1536)
                .unwrap_err()
                .contains("producers on both sides of the cut"));
            let spec = SubprogramSpec { ops: vec![8], ..Default::default() };
            assert!(cut_program(&ops, Some(addr), &group_map, &spec, 1536)
                .unwrap()
                .boundary
                .live_ins
                .contains_key(&group));
        }
    }

    /// The program a 1-group, 2-round kernel schedules, after transforms, dependencies and DCE,
    /// with the ids of the (one) group's round-1 hash ops (hash ops carry no group) (a chain of stages, at most three vector ops
    /// wide, so the six vector slots never bind: its optimum is its critical path).
    #[cfg(feature = "cpsat")]
    fn hash_cut() -> (crate::kernel_builder::config::KernelConfig, Vec<SsaOp>, Vec<usize>) {
        use super::super::config::KernelConfig;
        use super::super::pipeline::{PipelineConfig, PipelineContext};
        use super::super::tick_tock_ssa::SsaTickTockKernelBuilder;

        let config = KernelConfig::new(5, 63, 8, 2);
        let mut builder = SsaTickTockKernelBuilder::new(config.clone());
        let program = builder.build_checked().expect("emission");
        let mut ctx = PipelineContext::new(
            program,
            PipelineConfig {
                compiler: super::super::config::CompilerConfig {
                    transform_batch_size: Some(8),
                    transform_n_nodes: Some(63),
                    ..config.compiler.clone()
                },
                verbose: false,
                ..Default::default()
            },
        );
        ctx.run_unplaced_pipeline(config.compiler.enable_ssa_dce).expect("unplaced pipeline");
        let ids: Vec<usize> = ctx
            .ops
            .iter()
            .filter(|op| op.source_info.as_ref().is_some_and(|s| s.round == Some(1) && s.phase.as_str() == "hash"))
            .map(|op| op.id)
            .collect();
        assert!(ids.len() >= 10, "expected a hash chain, got {} ops", ids.len());
        (config, ctx.ops, ids)
    }

    /// Schedule a cut through `build_and_schedule_cpsat` (the binding's path).
    #[cfg(feature = "cpsat")]
    fn schedule_cut(
        config: crate::kernel_builder::config::KernelConfig,
        spec: SubprogramSpec,
    ) -> super::super::tick_tock_ssa::SsaScheduleResult {
        use crate::cpsat_scheduler::{AsapAlapTightening, ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
        let mut builder = super::super::tick_tock_ssa::SsaTickTockKernelBuilder::new(config);
        builder.cpsat_deterministic_time = Some(10.0);
        builder.subprogram = Some(spec);
        builder
            .build_and_schedule_cpsat(
                120.0,
                false,
                true,
                false,
                None,
                None,
                ConstChoiceMode::Optimize,
                SelectChoiceMode::Optimize,
                ValuShiftMode::Optimize,
                false,
                AsapAlapTightening::Energetic,
                false,
                false,
                false,
                None,
                true,
                false,
            )
            .unwrap_or_else(|e| panic!("sub-program schedule failed: {}", e))
    }

    /// A hash chain cut out of a real program: CP-SAT proves its critical path (the hand-known
    /// optimum: capacity never binds), the live-in ready cycle delays it by exactly that many
    /// cycles, live-ins and live-outs get addresses, declared ones are honoured.
    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
    fn test_hash_chain_cut_schedules_at_its_critical_path() {
        use crate::cpsat_scheduler::compute_ssa_asap;

        let (config, ops, ids) = hash_cut();
        let cut =
            cut_program(&ops, None, &HashMap::new(), &SubprogramSpec { ops: ids.clone(), ..Default::default() }, 1536)
                .expect("cut");
        // Critical path of the cut, minimum latencies (every op is ready at cycle 0 or later).
        let asap = compute_ssa_asap(&cut.ops, &HashSet::new());
        let critical_path = asap.values().copied().max().unwrap() + 1;
        // The hash input value: the live-in written in round 1 (the others are setup constants).
        let input = *cut
            .boundary
            .live_ins
            .keys()
            .find(|v| {
                ops.iter().any(|op| op.dest == Some(**v) && op.source_info.as_ref().is_some_and(|s| s.round == Some(1)))
            })
            .expect("hash input live-in");

        let base = schedule_cut(config.clone(), SubprogramSpec { ops: ids.clone(), ..Default::default() });
        assert_eq!(base.cycles as i32, critical_path, "length at the critical path");
        assert_eq!(base.lb_cycles, Some(base.cycles), "CP-SAT proved it");
        let boundary = base.subprogram.as_ref().expect("boundary");
        assert!(!boundary.live_outs.is_empty(), "the hash output is read after the cut");
        for v in boundary.live_ins.keys().chain(boundary.live_outs.iter()) {
            assert!(base.address_result.vreg_to_addr.contains_key(v), "{} has an address", vreg_name(*v));
        }

        let late = SubprogramSpec {
            ops: ids.clone(),
            live_ins: [(vreg_name(input), LiveInSpec { ready: 5, addr: Some(1000) })].into_iter().collect(),
            ..Default::default()
        };
        let delayed = schedule_cut(config, late);
        assert_eq!(delayed.cycles, base.cycles + 5, "ready at 5 delays the chain by 5");
        assert_eq!(delayed.lb_cycles, Some(delayed.cycles));
        assert_eq!(delayed.address_result.vreg_to_addr.get(&input), Some(&1000));
        // No lowered op reads the input before cycle 5 or writes over its words.
        for op in &delayed.ops {
            if op.reads.iter().any(|a| (1000..1008).contains(a)) {
                assert!(op.cycle >= 5, "op at cycle {} reads the live-in early", op.cycle);
            }
            assert!(!op.writes.iter().any(|a| (1000..1008).contains(a)), "a write lands on the live-in's words");
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
    fn test_reserved_arithmetic_capacity_delays_the_real_hash_cut() {
        let (config, _, ids) = hash_cut();
        let base = schedule_cut(config.clone(), SubprogramSpec { ops: ids.clone(), ..Default::default() });
        let first_free = 3;
        let stop = base.cycles as i32 + first_free;
        let mut reserved: Vec<_> = [Engine::Alu, Engine::Valu]
            .into_iter()
            .map(|engine| IssueReservation { engine, start: 0, end: first_free, slots: engine.slot_limit() })
            .collect();
        // Exterior work can continue after the fragment ends.
        reserved.push(IssueReservation { engine: Engine::Valu, start: stop, end: stop + 4, slots: 6 });
        let blocked = schedule_cut(
            config,
            SubprogramSpec {
                ops: ids,
                issue_calendar: Some(IssueCalendar { horizon: stop + 4, reserved }),
                ..Default::default()
            },
        );
        assert_eq!(blocked.cycles, stop as usize);
        assert_eq!(blocked.lb_cycles, Some(blocked.cycles), "the constrained optimum is proved");
        assert!(blocked.ops.iter().all(|op| op.cycle >= first_free));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
    fn test_fixed_subprogram_reference_cannot_widen_a_live_in_release() {
        use crate::cpsat_scheduler::window::{CpsatWindow, WindowReference, LAST_SOLVE};
        use crate::cpsat_scheduler::{schedule_ssa_cpsat, CpsatStatus, SsaCpsatConfig, SsaCpsatHints};

        let spec = SubprogramSpec {
            ops: vec![1, 2],
            live_ins: [("v10_v".to_string(), LiveInSpec { ready: 3, addr: None })].into_iter().collect(),
            ..Default::default()
        };
        let cut = cut_program(&program(), None, &HashMap::new(), &spec, 1536).unwrap();
        let (initial_live, live_out) = cut.boundary.segment_inputs(&cut.ops, &HashMap::new());
        let solve = |cycles| {
            let window = CpsatWindow {
                reference: WindowReference { cycles, ..Default::default() },
                fix_window_encodings: true,
                ..Default::default()
            };
            let mut config = SsaCpsatConfig {
                time_limit_secs: 30.0,
                deterministic_time_limit: Some(1.0),
                force_zero_gap: true,
                verbose: false,
                ..Default::default()
            };
            config.tuning.workers = 1;
            schedule_ssa_cpsat(
                &cut.ops,
                config,
                SsaCpsatHints {
                    initial_live: Some(&initial_live),
                    live_out_vregs: Some(&live_out),
                    window: Some(&window),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
        };
        assert!(solve(vec![3, 4]).is_some());
        assert!(solve(vec![2, 4]).is_none());
        let (stats, status) = LAST_SOLVE.take().unwrap();
        assert_eq!(status, CpsatStatus::Infeasible);
        assert_eq!(stats.stop, "proved");
    }

    #[cfg(feature = "cpsat")]
    fn fixed_shared_subprogram_subtraction(lane_ready: i32, cond_ready: i32) -> Result<i32, String> {
        use super::super::emit_ssa::SsaEmitContext;
        use super::super::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use super::super::ssa_program::SsaProgram;
        use crate::cpsat_scheduler::window::WindowReference;

        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let (true_value, _) = emit.fresh_vector_group();
        let false_value = emit.fresh_vector();
        let condition = emit.fresh_vector();
        emit.emit_select_choice(condition, true_value, false_value);
        emit.emit_select_choice(condition, true_value, false_value);
        let ids: Vec<_> = emit.ops.iter().map(|op| op.id).collect();
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let cpsat = CpSatPipelineConfig {
            deterministic_time_limit: Some(1.0),
            force_zero_gap: true,
            enable_cse_groups: true,
            ..Default::default()
        };
        let mut ctx =
            PipelineContext::new(program, PipelineConfig { cpsat: Some(cpsat), verbose: false, ..Default::default() });
        apply_cut(
            &mut ctx,
            &SubprogramSpec {
                ops: ids.clone(),
                live_ins: [
                    (vreg_name(true_value), LiveInSpec { ready: lane_ready, addr: Some(100) }),
                    (vreg_name(false_value), LiveInSpec { ready: 0, addr: Some(108) }),
                    (vreg_name(condition), LiveInSpec { ready: cond_ready, addr: Some(116) }),
                ]
                .into_iter()
                .collect(),
                ..Default::default()
            },
        )?;
        ctx.subprogram.as_mut().unwrap().fixed = Some(WindowReference {
            cycles: vec![8, 9],
            select_fma_ops: ids.into_iter().collect(),
            cse_sub_cycles: vec![3],
            ..Default::default()
        });
        ctx.run_pass(&super::super::pipeline::passes::CpSatSchedulePass)?;
        let groups = &ctx.final_decisions.cse_group_results;
        assert_eq!(groups.len(), 1);
        assert!(groups[0].sub_active);
        Ok(groups[0].sub_cycle)
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
    fn test_shared_subprogram_subtraction_rejects_an_unready_live_in_lane() {
        let error = fixed_shared_subprogram_subtraction(4, 0).unwrap_err();
        assert!(error.contains("infeasible"), "{error}");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
    fn test_shared_subprogram_subtraction_can_precede_its_consumers_condition() {
        assert_eq!(fixed_shared_subprogram_subtraction(3, 8).unwrap(), 3);
    }

    #[test]
    fn test_vreg_names_round_trip() {
        for v in [VReg::scalar(7), VReg::vector(1234)] {
            assert_eq!(parse_vreg_name(&vreg_name(v)).unwrap(), v);
        }
        assert!(parse_vreg_name("x7_s").is_err());
        assert!(parse_vreg_name("v7_q").is_err());
    }
}
