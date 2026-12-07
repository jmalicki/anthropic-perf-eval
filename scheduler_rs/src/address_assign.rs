//! Address assignment for SSA operations.
//!
//! After scheduling completes (when cycle assignments are known), this module
//! assigns physical scratch addresses to virtual registers (VRegs) using
//! linear scan allocation.
//!
//! # Liveness Model
//!
//! **IMPORTANT:** See `types.rs` for the AUTHORITATIVE documentation on VReg liveness.
//! This comment provides a brief summary; `types.rs` is the single source of truth.
//!
//! ## Closed Interval Convention: [start, end]
//!
//! We use **closed intervals** where `end` is the last cycle the VReg is ACCESSED:
//!
//! ```text
//! LiveInterval { start: D, end: R }
//!   - start (D) = cycle when VReg is WRITTEN (definition cycle)
//!   - end (R)   = cycle when VReg is last ACCESSED
//!
//! For LIVE VRegs (has readers):  [def_cycle, last_read_cycle]
//! For DEAD VRegs (no readers):   [def_cycle, def_cycle + 1]
//! ```
//!
//! ## Why Dead VRegs Get `end = def + 1`
//!
//! This is NOT a hack! It precisely models the ISA hardware semantics:
//! - Within a VLIW cycle: ALL reads happen FIRST, then ALL writes happen
//! - A live VReg read at cycle R can be reused at cycle R (read completes before write)
//! - A dead VReg written at cycle D can be reused at cycle D+1 (after write completes)
//!
//! See `types.rs` "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full explanation.
//!
//! ## The Expiration Rule
//!
//! When allocating VReg B at cycle S, expire VReg A when:
//! - `A.end < S`, or
//! - `A.end == S` and B is not a "point" interval [S, S], or
//! - `A.end == S` and A was not a point interval (so A was read then B can write; same-cycle reuse).
//! Point intervals [C, C] (defined and read at C) are never expired when allocating another VReg
//! that starts at C, so two VRegs both read at cycle C get different addresses.
//!
//! ## Algorithm: two-pass allocation
//!
//! 1. Compute live intervals: [def_cycle, last_read_cycle] for live VRegs,
//!    [def_cycle, def_cycle+1] for dead VRegs
//! 2. Turn each interval into a span in half-cycle units (`interval_span`) that encodes the
//!    expiration rule above, widened to the last write of values written over several cycles
//!    (`compute_value_spans`); two values may share a word iff their spans are disjoint
//! 3. Pass 1: 8-word values (vectors, vector groups) in start order, each in an 8-word slot
//!    (the free slot freed most recently, else a new one): exactly max-live-vectors slots
//! 4. Pass 2: scalars in start order, each in the lowest word free for its whole span, holes in
//!    the vector region first, then above it
//!
//! The allocation needs at most `8 * max_vectors + max_scalars` words and at least
//! `max_t (8 v(t) + s(t))` (`compute_pool_peaks`); see `assign_two_pass` for what is and is
//! not guaranteed. (The previous one-pass first-fit allocator fragmented: on 16-round kernels it
//! used 5 to 23 words more than the per-cycle peak.)
//!
//! ## Vector Handling
//!
//! Vector VRegs occupy 8 contiguous words (VLEN=8). The ISA does not require alignment; the
//! allocator places vectors on an 8-word grid starting at `start_addr` (skipping fixed words).
//!
//! ## Liveness special cases (effective write/read cycles)
//!
//! The general rule is: **interval = [first_write_cycle, last_read_cycle]** where write/read
//! cycles are the actual machine cycles. Some ops have effective writes or reads at cycles
//! that differ from `op.cycle` or from `op.srcs`; those are handled explicitly below. Each
//! special case is justified by "effective write/read at cycle X" that isn't obvious from
//! the SSA graph alone.
//!
//! | Scenario | Where | Effective behavior | Reason |
//! |----------|-------|--------------------|--------|
//! | **SelectChoice FMA** | First pass | Dest: `def_cycle = op.cycle + 1`; sub_temp: `[op.cycle, op.cycle+1]` | FMA writes at cycle+1; sub is read by FMA at cycle+1. Not in srcs as a normal consumer. |
//! | **Shifted VALU** | First pass | Dest: `start = min(alu_cycles)`, `end = max(alu_cycles)` | One SSA op expands to 8 ALU ops at (possibly) 8 cycles; block in use from first to last write. |
//! | **SelectChoice FMA reads** | Second pass | Extend cond, **true_val**, false_val, delta to `op.cycle + 1` | Sub (at cycle+1) reads true_val; FMA (at cycle+1) reads cond, sub result, false_val. All src VRegs must be extended so interval includes the cycle they are read. |
//! | **AluDerive** | Separate pass | Extend left/right producer's interval to derive op's cycle | ConstChoice AluDerive has no VReg srcs; the actual reads are implicit at the derive op's cycle. |
//! | **Dead VRegs** | Third pass | Extend `[def, def]` to `[def, def+1]` | Prevents same-cycle write conflict (see types.rs). |
//! | **Vector group** | Separate pass | Synthesize group interval from lane intervals and consumer reads; remove lane VRegs | Structural: lanes share one block; not a single "op" in the usual sense. |
//!
//! Vstore value: The value (srcs[1]) is read at the vstore's cycle C. So "last read" = C is
//! correct; no extra extension is applied. Offset–FMA ordering is enforced by the scheduler
//! (multiply_add must run after its offset producer), not by extending the value's interval.

use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};

use crate::kernel_builder::alternating_splat::{self, AlternatingSplat};
use crate::kernel_builder::packet_select::{self, PacketSelect};
use crate::types::{EmissionPhase, LiveInterval, Opcode, Operand, SsaOp, VReg, VarType, VLEN};

/// Result of address assignment.
#[derive(Clone, Debug, Default)]
pub struct AddressAssignmentResult {
    /// Mapping from VReg to physical address
    pub vreg_to_addr: HashMap<VReg, i64>,
    /// Peak simultaneous live words (inherent to schedule)
    pub peak_live: usize,
    /// Highest address used (max_addr + 1 = total scratch used)
    pub max_addr: i64,
    /// Number of VRegs assigned
    pub vreg_count: usize,
    /// Total words assigned (scalars count as 1, vectors as 8)
    pub total_words: usize,
    /// True if assignment exceeded the scratch budget
    pub budget_exceeded: bool,
    /// The scratch budget that was used
    pub budget: usize,
    /// Live intervals for all VRegs (for debugging liveness)
    pub live_intervals: HashMap<VReg, LiveInterval>,
    /// Peak liveness by pool (vectors, scalars, words) of the allocated values, fixed VRegs
    /// excluded, under the allocator's exact conflict rule (see `compute_pool_peaks`).
    pub pool_peaks: Option<PoolPeaks>,
    /// Non-fixed words from `start_addr` up to the highest word a non-fixed value uses;
    /// fragmentation = `words_used - pool_peaks.words`. 0 when nothing was placed.
    pub words_used: usize,
    /// First allocatable address (`AddressAssignConfig::start_addr`); `max_addr + 1 - start_addr`
    /// words are in use above the reserved ones.
    pub start_addr: i64,
}

/// Configuration for address assignment.
#[derive(Clone, Debug)]
pub struct AddressAssignConfig {
    /// Size of the scratch memory in words (default: 1536). Valid addresses are
    /// `start_addr..budget`, so with `start_addr = 1` there are `budget - 1` assignable words.
    pub budget: usize,
    /// Starting address (default: 1 to reserve 0 for ZERO_REG)
    pub start_addr: i64,
    /// Fixed VRegs that must use specific addresses
    pub fixed_vregs: HashMap<VReg, i64>,
    /// When set, this VReg (address 0) is included in live intervals so peak_live counts it and stays within budget.
    pub zero_vreg: Option<VReg>,
    /// SelectChoice ops in this set (by op.id) that have sub_temp_vreg use def_cycle=op.cycle+1 for their dest (FMA writes at cycle+1; address reserved from then).
    pub select_fma_ops: HashSet<usize>,
    /// VALU ops shifted to ALU (op.id in keys) use min(alu_cycles) as def_cycle for their dest.
    /// The 8 ALU ops write at different cycles; the block is in use from the first write.
    /// Presence in map = shifted; require len==VLEN or panic. Absence = not shifted.
    pub shifted_alu_cycles: std::collections::HashMap<usize, Vec<i32>>,
    /// ConstChoice ops using ALU-derive: op_id → AluDeriveInfo (left_op_id, right_op_id, opcode).
    /// The AluDerive op reads the dest VRegs of its left/right producers at its cycle,
    /// so those producers' live intervals must extend to at least the AluDerive op's cycle.
    pub const_alu_derive_ops: HashMap<usize, crate::types::AluDeriveInfo>,
    /// Maps vector group alias VRegs to their 8 scalar lane VRegs (for scatter loads).
    /// The group is allocated as an 8-word block; lane VRegs derive addresses as base+i.
    pub vector_group_lanes: HashMap<VReg, Vec<VReg>>,
    /// Used when detecting precedence violations (interval end < start) to log producer op id.
    pub vreg_def: HashMap<VReg, usize>,
    /// Op IDs that are CSE group consumers (use shared sub_temp; skip per-op sub_temp).
    pub cse_consumer_op_ids: HashSet<usize>,
    /// CSE shared sub_temp intervals: (sub_temp_vreg, sub_cycle, max_fma_cycle+1) per active group.
    pub cse_shared_sub_temp_intervals: Vec<(VReg, i32, i32)>,
    /// Scratch model `pools`: the schedulers promised `8 * max_v + max_s <= budget - start_addr`
    /// (`PoolPeaks::split_words`). When set, a schedule that breaks it is reported as over budget
    /// even if this allocation happened to fit, so a scheduler/allocator disagreement is never
    /// silent.
    pub scratch_pools: bool,
    /// Cut sub-program (`kernel_builder::subprogram`): values the program reads but no op of
    /// it writes. They are in scratch when the program starts: live from cycle 0 to their last
    /// read (a live-in with a declared address is also in `fixed_vregs`). Empty for a kernel.
    pub live_in_vregs: HashSet<VReg>,
    /// Cut sub-program: values written here that the rest of the program reads; they stay
    /// live after the last cycle (end = last cycle + 1). Empty for a kernel.
    pub live_out_vregs: HashSet<VReg>,
}

impl Default for AddressAssignConfig {
    fn default() -> Self {
        Self {
            budget: 1536,
            start_addr: 1, // Reserve address 0 - scratch memory is always initialized to 0 at startup
            fixed_vregs: HashMap::new(),
            zero_vreg: None,
            select_fma_ops: HashSet::new(),
            shifted_alu_cycles: HashMap::new(),
            const_alu_derive_ops: HashMap::new(),
            vector_group_lanes: HashMap::new(),
            vreg_def: HashMap::new(),
            cse_consumer_op_ids: HashSet::new(),
            cse_shared_sub_temp_intervals: Vec::new(),
            scratch_pools: false,
            live_in_vregs: HashSet::new(),
            live_out_vregs: HashSet::new(),
        }
    }
}

impl AddressAssignConfig {
    /// Computes live intervals for all VRegs from the given SSA ops using this config's
    /// zero_vreg, select_fma_ops, shifted_alu_cycles, const_alu_derive_ops, vector_group_lanes,
    /// vreg_def, cse_consumer_op_ids, and cse_shared_sub_temp_intervals.
    pub fn compute_live_intervals(&self, ops: &[SsaOp]) -> Result<HashMap<VReg, LiveInterval>, String> {
        compute_live_intervals(self, ops)
    }
}

// ---------------------------------------------------------------------------
// Liveness traits: effective write/read cycles per op (see plan "Generalize address-assign liveness")
// ---------------------------------------------------------------------------

/// Context passed to liveness behavior; used to resolve effective def/use cycles.
pub struct LivenessContext<'a> {
    pub select_fma_ops: &'a HashSet<usize>,
    pub shifted_alu_cycles: &'a std::collections::HashMap<usize, Vec<i32>>,
    pub const_alu_derive_ops: &'a HashMap<usize, crate::types::AluDeriveInfo>,
    /// Op IDs in CSE groups (use shared sub_temp; skip per-op sub_temp in aux_defs).
    pub cse_consumer_op_ids: &'a HashSet<usize>,
    pub ops: &'a [SsaOp],
}

/// When does this op write its dest (and any aux VRegs like sub_temp)?
pub trait LivenessDef {
    /// (first_write_cycle, last_write_cycle) for the op's dest, if any.
    fn dest_write_interval(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Option<(i32, i32)>;
    /// Auxiliary defs (e.g. sub_temp for SelectChoice FMA): (VReg, start, end).
    fn aux_defs(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Vec<(VReg, i32, i32)>;
}

/// At which cycles does this op read each VReg (including implicit reads)?
///
/// **Contract:** Implementations must report every VReg that this op (or its lowering) reads,
/// at the exact cycle where that read happens. For ops that lower to multiple instructions
/// (e.g. SelectChoice FMA → sub at cycle+1, then FMA at cycle+1), every read by any of those
/// instructions must be included. Missing a read leaves that VReg's interval too short and
/// causes use-def failures when the op is scheduled far from the producer.
pub trait LivenessUse {
    /// (VReg, read_cycle) for each use. Must include every read at the cycle it occurs.
    fn use_cycles(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Vec<(VReg, i32)>;
}

/// Dispatcher: implements LivenessDef and LivenessUse by branching on opcode and context.
pub struct OpLiveness<'a> {
    pub op: &'a SsaOp,
    pub ctx: &'a LivenessContext<'a>,
}

impl LivenessDef for OpLiveness<'_> {
    fn dest_write_interval(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Option<(i32, i32)> {
        op.dest?; // only called when dest is some; return type allows None for consistency
                  // SelectChoice FMA (no delta): FMA writes at cycle+1
        let (first, last) = if let Some(splat) = &op.vector_literal_splat {
            let first = splat.lanes.iter().map(|&(_, cycle)| cycle).min().unwrap_or(op.cycle);
            (first, op.cycle)
        } else if op.opcode == Opcode::SelectChoice && ctx.select_fma_ops.contains(&op.id) && op.sub_temp_vreg.is_some()
        {
            (op.cycle + 1, op.cycle + 1)
        } else if let Some(cycles) = ctx.shifted_alu_cycles.get(&op.id) {
            // Validated at start of compute_live_intervals; debug_assert for sanity.
            debug_assert_eq!(cycles.len(), VLEN, "shifted VALU op {} shifted_alu_cycles len {}", op.id, cycles.len());
            let min_c = *cycles.iter().min().unwrap_or(&op.cycle);
            let max_c = *cycles.iter().max().unwrap_or(&op.cycle);
            (min_c, max_c)
        } else {
            (op.cycle, op.cycle)
        };
        Some((first, last))
    }

    fn aux_defs(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Vec<(VReg, i32, i32)> {
        let mut out = Vec::new();
        if let Some(sub_temp) = op.sub_temp_vreg {
            if op.opcode == Opcode::SelectChoice
                && ctx.select_fma_ops.contains(&op.id)
                && !ctx.cse_consumer_op_ids.contains(&op.id)
            {
                out.push((sub_temp, op.cycle, op.cycle + 1));
            }
        }
        out
    }
}

impl LivenessUse for OpLiveness<'_> {
    fn use_cycles(&self, op: &SsaOp, ctx: &LivenessContext<'_>) -> Vec<(VReg, i32)> {
        let mut out = Vec::new();
        // SelectChoice FMA: cond, true_val, false_val, delta (and sub_temp) read at cycle+1.
        // The lowered FMA path emits sub = true_val - false_val at cycle+1, so true_val is read
        // and its live interval must extend to cycle+1. Previously we skipped index 1 (true_val),
        // which caused use-def violations when the schedule placed SelectChoice at a cycle not
        // covered by true_val's interval (e.g. interval [8,8] vs read at cycle 20).
        if op.opcode == Opcode::SelectChoice && ctx.select_fma_ops.contains(&op.id) && op.srcs.len() >= 3 {
            let read_at = op.cycle + 1;
            // With a precomputed delta the multiply_add reads (cond, delta, false), never the
            // true arm (`SsaOp::true_arm_read_only_by_vselect`).
            let unread = op.true_arm_read_only_by_vselect();
            for src in &op.srcs {
                if let Operand::VReg(v) = src {
                    if Some(*v) != unread {
                        out.push((*v, read_at));
                    }
                }
            }
            if let Some(delta_vreg) = op.delta_vreg {
                out.push((delta_vreg, read_at));
            }
            if let Some(sub_temp) = op.sub_temp_vreg {
                if !ctx.cse_consumer_op_ids.contains(&op.id) {
                    out.push((sub_temp, read_at));
                }
            }
            // Liveness-only dependencies hold through the op's own cycle, as on every path.
            if let Some(ref keep) = op.keep_live {
                for &v in keep {
                    out.push((v, op.cycle));
                }
            }
            return out;
        }
        // Default: each src VReg read at op.cycle
        for src in &op.srcs {
            if let Operand::VReg(v) = src {
                out.push((*v, op.cycle));
            }
        }
        // Liveness-only deps: emission can mark VRegs that must stay live until this op
        // (e.g. transitive pipeline deps) without adding them as semantic srcs.
        if let Some(ref keep) = op.keep_live {
            for &v in keep {
                out.push((v, op.cycle));
            }
        }
        out
    }
}

// ---------------------------------------------------------------------------

/// Compute live intervals for all VRegs based on scheduled cycles.
///
/// Uses **CLOSED intervals** [start, end] as documented in `types.rs`.
/// See `types.rs` "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
///
/// Returns closed intervals where:
/// - `start` = cycle when the VReg is written (definition cycle)
/// - `end` = last cycle the VReg is ACCESSED (last read, or def+1 for dead VRegs)
///
/// NOTE: For shifted VALU ops we treat the entire 8-word block as reserved from the first lane write.
/// This does NOT mean all lanes contain valid data at that moment; it simply blocks reuse until the
/// vector is fully consumed. See TODO(valu-shift-liveness) if we ever add lane-level modeling.
///
/// For a VReg defined at cycle D and last read at cycle R:
/// - Interval = [D, R] (closed)
///
/// For a dead VReg (defined at D, never read):
/// - Interval = [D, D+1] — the "+1" ensures write conflicts are detected
///
/// When `zero_vreg` is Some, it is added with interval [0, max_cycle] so peak_live counts it
/// (address 0 is reserved; total capacity is budget words including zero).
///
/// When `select_fma_ops` contains an op id, SelectChoice ops whose id is in the set and that have
/// `sub_temp_vreg` (FMA path without delta) use **def_cycle = op.cycle+1** for their dest for
/// allocation: the FMA *writes* at op.cycle+1, so the address must be reserved from that cycle
/// to avoid another op (e.g. another SelectChoice's sub at cycle+1) reusing the same address.
/// (Results are visible at cycle+2; precedence constraints enforce that.)
///
/// When `shifted_alu_cycles` contains an op id, VALU ops shifted to ALU use min(alu_cycles)
/// as def_cycle for their dest. The 8 ALU ops write at different cycles; the vector block is
/// in use from the first write.
pub fn compute_live_intervals(
    config: &AddressAssignConfig,
    ops: &[SsaOp],
) -> Result<HashMap<VReg, LiveInterval>, String> {
    let debug = std::env::var("SCHEDULER_DEBUG").is_ok();

    // Validate shifted_alu_cycles before we use it in LivenessDef (avoids panic in dest_write_interval).
    for (op_id, cycles) in &config.shifted_alu_cycles {
        if cycles.len() != VLEN {
            return Err(format!(
                "BUG: shifted VALU op {} has shifted_alu_cycles len {} (expected {})",
                op_id,
                cycles.len(),
                VLEN
            ));
        }
    }

    let mut intervals: HashMap<VReg, LiveInterval> = HashMap::new();

    let ctx = LivenessContext {
        select_fma_ops: &config.select_fma_ops,
        shifted_alu_cycles: &config.shifted_alu_cycles,
        const_alu_derive_ops: &config.const_alu_derive_ops,
        cse_consumer_op_ids: &config.cse_consumer_op_ids,
        ops,
    };

    // First pass: record definition cycles (LivenessDef).
    for op in ops {
        let op_liv = OpLiveness { op, ctx: &ctx };
        if let Some(dest) = op.dest {
            if let Some((first, last)) = op_liv.dest_write_interval(op, &ctx) {
                intervals.insert(dest, LiveInterval::new(first, last));
            }
        }
        for (vreg, s, e) in op_liv.aux_defs(op, &ctx) {
            intervals.insert(vreg, LiveInterval::new(s, e));
        }
    }
    // Live-ins of a cut sub-program: in scratch from cycle 0; the second pass extends them to
    // their last read.
    for vreg in &config.live_in_vregs {
        if intervals.contains_key(vreg) {
            return Err(format!("live-in {:?} is also written by an op of the sub-program", vreg));
        }
        intervals.insert(*vreg, LiveInterval::new(0, 0));
    }

    // Second pass: extend end to last READ cycle (LivenessUse).
    for op in ops {
        if debug && op.opcode == Opcode::Vstore {
            eprintln!("[DEBUG compute_live_intervals] vstore op id={} cycle={} srcs={:?}", op.id, op.cycle, op.srcs);
        }

        let op_liv = OpLiveness { op, ctx: &ctx };
        for (vreg, read_cycle) in op_liv.use_cycles(op, &ctx) {
            if let Some(interval) = intervals.get_mut(&vreg) {
                let old_end = interval.end;
                if read_cycle > interval.end {
                    interval.end = read_cycle;
                }
                if interval.end < interval.start {
                    let producer_op_id = config.vreg_def.get(&vreg).copied();
                    eprintln!(
                        "PRECEDENCE VIOLATION (interval end < start): op id={} opcode={:?} cycle={} \
                         reads value VReg {:?} whose interval is [{}, {}] (start=producer cycle). \
                         Producer op id: {:?}. Schedule has consumer before producer.",
                        op.id, op.opcode, op.cycle, vreg, interval.start, interval.end, producer_op_id
                    );
                    return Err(format!(
                        "BUG: Schedule has op {} (consumer, cycle {}) before producer of {:?} (interval start {}). \
                         Fix the scheduler so cycle[consumer] >= cycle[producer] + 1.",
                        op.id, op.cycle, vreg, interval.start
                    ));
                }
                if debug && op.opcode == Opcode::Vstore && interval.end > old_end {
                    eprintln!(
                        "  Extended {:?} interval from [{}, {}] to [{}, {}] (read by vstore)",
                        vreg, interval.start, old_end, interval.start, interval.end
                    );
                }
            } else if debug && op.opcode == Opcode::Vstore {
                eprintln!("  WARNING: VReg {:?} read by vstore but not in intervals!", vreg);
            }
        }
    }

    // AluDerive pass: extend producer VRegs' intervals to cover AluDerive reads.
    // When a ConstChoice op uses AluDerive (e.g., C = A + B), the lowered instruction
    // reads from A's and B's addresses at C's cycle. These reads aren't in the SSA graph
    // (ConstChoice has no VReg srcs), so we must extend A's and B's intervals explicitly.
    let id_to_info: HashMap<usize, (usize, Option<VReg>)> =
        ops.iter().enumerate().map(|(i, op)| (op.id, (i, op.dest))).collect();

    for (&derive_op_id, info) in &config.const_alu_derive_ops {
        let left_op_id = info.left_op_id;
        let right_op_id = info.right_op_id;
        let derive_cycle = id_to_info.get(&derive_op_id).map(|&(i, _)| ops[i].cycle).unwrap_or(-1);
        if derive_cycle < 0 {
            continue;
        }

        // Extend both producers' dest VReg intervals to cover the AluDerive read. Every
        // scheduled op with a dest has an interval from the first pass (a value no op reads
        // gets [D, D + 1]), so a producer read only by derivations is covered too. A producer
        // missing from `ops` (unscheduled) or without a dest would leave the derive reading an
        // unassigned word: never produced by the schedulers, and an error here (in release
        // builds too: a skipped extension would be a silent liveness undercount).
        for producer_op_id in [left_op_id, right_op_id] {
            let producer_vreg = id_to_info.get(&producer_op_id).and_then(|&(_, dest)| dest);
            let interval = producer_vreg.and_then(|v| intervals.get_mut(&v));
            let Some(interval) = interval else {
                return Err(format!(
                    "BUG: AluDerive op {} (cycle {}) reads op {}, which has no live interval (not scheduled, or \
                     no dest)",
                    derive_op_id, derive_cycle, producer_op_id
                ));
            };
            if derive_cycle > interval.end {
                if debug {
                    eprintln!(
                        "[AluDerive] Extending {:?} (producer op {}) interval end {} -> {} for AluDerive op {}",
                        producer_vreg, producer_op_id, interval.end, derive_cycle, derive_op_id
                    );
                }
                interval.end = derive_cycle;
            }
        }
    }

    // Third pass: extend dead VRegs (start == end, never read) to [start, start+1].
    // This prevents same-cycle write conflicts. See types.rs for explanation.
    // Only extend when the VReg is never read: if it is read at the same cycle as def ([C, C]),
    // we must not extend, so that two such VRegs (e.g. two vstore value sources at cycle C)
    // remain distinct for allocation and get different addresses.
    // An operand the op does not read on its chosen form is no use: a delta select on the
    // multiply-add form does not read its true arm (`SsaOp::true_arm_read_only_by_vselect`).
    let used_vregs: HashSet<VReg> = ops
        .iter()
        .flat_map(|op| {
            let unread = (op.opcode == Opcode::SelectChoice && config.select_fma_ops.contains(&op.id))
                .then(|| op.true_arm_read_only_by_vselect())
                .flatten();
            op.srcs.iter().filter_map(|s| s.as_vreg()).filter(move |v| Some(*v) != unread)
        })
        .collect();
    for (vreg, interval) in intervals.iter_mut() {
        if interval.start == interval.end && !used_vregs.contains(vreg) {
            // Dead VReg: written but never read. Extend by 1 to prevent
            // same-cycle write conflicts with other VRegs.
            interval.end = interval.start + 1;
        }
    }

    // CSE shared sub_temp intervals: add synthetic intervals for shared SUBs.
    for &(vreg, start, end) in &config.cse_shared_sub_temp_intervals {
        intervals.insert(vreg, LiveInterval::new(start, end));
    }

    // Vector group pass: synthesize group interval from lane writes and consumer reads.
    // The group alias VReg occupies 8 contiguous words; lanes share this allocation.
    // After this pass, lane VRegs are removed from intervals (they get addresses derived
    // as base+i from the group's allocation in assign_addresses).
    //
    // Two kinds of groups:
    //   Write group (fresh_vector_group): lanes ARE op destinations (have intervals),
    //     group key is NOT an op destination (no existing interval).
    //   Read group (decompose_vector): lanes are NOT op destinations (no intervals),
    //     group key IS an op destination (has existing interval from its definer).
    //
    // For read groups, we must preserve the existing interval and extend it to cover
    // all ops that read lane VRegs. Lane VRegs lack intervals so we scan ops directly.
    //
    // TODO (future): Have decompose_vector end the vector VReg's liveness and assign
    // independent intervals to each new scalar (lane) VReg, so we can more tightly
    // pack chains of ALU ops that consume lanes at different times. See emit_ssa.rs
    // decompose_vector doc comment and docs/UNIFY_SCRATCH_LIVENESS_PLAN.md.
    // Latest cycle at which each VReg is read (operand or `keep_live`), computed once so
    // the group loop below is a lookup per group and lane, not a scan of every op. The read
    // cycles are `use_cycles`' (a multiply_add select reads at cycle + 1), the same ones the
    // second pass and the A4 check use.
    let mut max_read_cycle: HashMap<VReg, i32> = HashMap::new();
    for op in ops {
        let op_liv = OpLiveness { op, ctx: &ctx };
        for (vreg, read_cycle) in op_liv.use_cycles(op, &ctx) {
            max_read_cycle.entry(vreg).and_modify(|c| *c = (*c).max(read_cycle)).or_insert(read_cycle);
        }
    }
    let reserved = |vreg: &VReg| config.zero_vreg == Some(*vreg) || config.fixed_vregs.contains_key(vreg);
    for (group_vreg, lane_vregs) in &config.vector_group_lanes {
        // Existing interval for the group key (present for read groups / decomposition)
        let existing_start = intervals.get(group_vreg).map(|i| i.start);
        let existing_end = intervals.get(group_vreg).map(|i| i.end);

        // Lane intervals (present for write groups, absent for read groups)
        let lane_start = lane_vregs.iter().filter_map(|lv| intervals.get(lv).map(|i| i.start)).min();
        let lane_end = lane_vregs.iter().filter_map(|lv| intervals.get(lv).map(|i| i.end)).max();

        // Consumer reads of the group alias VReg (ops that use the vector group or hold
        // it through `keep_live`)
        let consumer_end = max_read_cycle.get(group_vreg).copied();

        // Lane VReg uses: ops that read any lane VReg directly or hold one through `keep_live`.
        // Critical for read groups where lane VRegs have no intervals.
        let lane_use_end = lane_vregs.iter().filter_map(|lv| max_read_cycle.get(lv).copied()).max();

        // A rewrite can leave aliases in the group map after DCE removes all
        // their producers and consumers. They occupy no scratch.
        if existing_start.is_none()
            && lane_start.is_none()
            && consumer_end.is_none()
            && lane_use_end.is_none()
            && !reserved(group_vreg)
            && !lane_vregs.iter().any(reserved)
        {
            continue;
        }

        // Combine all sources for start and end
        let start = [lane_start, existing_start].iter().flatten().copied().min().unwrap_or(0);

        let end = [lane_end, consumer_end, lane_use_end, existing_end]
            .iter()
            .flatten()
            .copied()
            .max()
            .unwrap_or(start)
            .max(start + 1);

        intervals.insert(*group_vreg, LiveInterval::new(start, end));

        // Remove lane VRegs — they share the group's 8-word allocation
        for lv in lane_vregs {
            intervals.remove(lv);
        }

        if debug {
            eprintln!(
                "[DEBUG compute_live_intervals] Vector group {:?}: [{}, {}] (8 lanes, existing=[{:?}, {:?}])",
                group_vreg, start, end, existing_start, existing_end
            );
        }
    }

    // Include zero_vreg so peak_live counts the reserved slot (total capacity = budget including zero)
    if let Some(zero) = config.zero_vreg {
        let max_cycle = ops.iter().filter(|op| op.cycle >= 0).map(|op| op.cycle).max().unwrap_or(0);
        intervals.insert(zero, LiveInterval::new(0, max_cycle));
    }

    // Live-outs of a cut sub-program stay in scratch after its last cycle, where the rest of
    // the program reads them: no value written in any cycle of this program may reuse them.
    if !config.live_out_vregs.is_empty() {
        let max_cycle = ops.iter().filter(|op| op.cycle >= 0).map(|op| op.cycle).max().unwrap_or(0);
        let last_lane = config.shifted_alu_cycles.values().flatten().copied().max().unwrap_or(0);
        let end = max_cycle.max(last_lane) + 2;
        for vreg in &config.live_out_vregs {
            // A lane of a vector group lives in its group's block (the group loop above folded
            // the lane's interval into the key's).
            let vreg =
                config.vector_group_lanes.iter().find(|(_, lanes)| lanes.contains(vreg)).map_or(vreg, |(key, _)| key);
            let Some(interval) = intervals.get_mut(vreg) else {
                return Err(format!("live-out {:?} is not written by any op of the sub-program", vreg));
            };
            interval.end = interval.end.max(end);
        }
    }

    // Debug: print all intervals for VRegs used by vstores
    if debug {
        let vstore_vregs: HashSet<VReg> = ops
            .iter()
            .filter(|op| op.opcode == Opcode::Vstore)
            .flat_map(|op| op.srcs.iter().filter_map(|s| s.as_vreg()))
            .collect();

        eprintln!("[DEBUG compute_live_intervals] Final intervals for vstore sources:");
        for vreg in &vstore_vregs {
            if let Some(interval) = intervals.get(vreg) {
                eprintln!("  {:?}: [{}, {}]", vreg, interval.start, interval.end);
            } else {
                eprintln!("  {:?}: NOT FOUND IN INTERVALS!", vreg);
            }
        }
    }

    // A4 sanity check: for VRegs with at least one consumer, end >= max_consumer_cycle.
    let mut max_consumer_cycle: HashMap<VReg, i32> = HashMap::new();
    for op in ops {
        let op_liv = OpLiveness { op, ctx: &ctx };
        for (vreg, read_cycle) in op_liv.use_cycles(op, &ctx) {
            max_consumer_cycle.entry(vreg).and_modify(|m| *m = (*m).max(read_cycle)).or_insert(read_cycle);
        }
    }
    for (vreg, interval) in &intervals {
        if let Some(&max_c) = max_consumer_cycle.get(vreg) {
            assert!(
                interval.end >= max_c,
                "A4 sanity: VReg {:?} has consumer at cycle {} but interval end is {}",
                vreg,
                max_c,
                interval.end
            );
        }
    }

    Ok(intervals)
}

/// Peak liveness in words: the most words live at one time, fixed VRegs included, under the
/// allocator's own conflict rule (`interval_span`, the rule `assign_two_pass` uses).
///
/// A value read at cycle C and one written at C do not overlap (same-cycle reuse). A point
/// interval `[C, C]` overlaps every other value read or written at C; the previous sweep
/// expired it like any interval ending at C and could undercount by the point intervals
/// ending where another value starts (docs/ALLOCATION_CONJECTURES.md, side note 5). Without
/// the ops, multi-cycle writes (`last_write_cycles`) are not seen here; `PoolPeaks::words`
/// from `assign_addresses` includes them.
pub fn compute_peak_liveness(intervals: &HashMap<VReg, LiveInterval>) -> usize {
    let spans: HashMap<VReg, (i64, i64)> = intervals.iter().map(|(v, iv)| (*v, interval_span(iv))).collect();
    compute_pool_peaks(&spans, &HashMap::new()).words
}

// ============================================================================
// Scratch pools: allocator-exact liveness and interval colouring
// ============================================================================

/// Occupancy of a live interval as a closed span `[lo, hi]` in half-cycle units, matching the
/// allocator's expiration rule exactly.
///
/// Each cycle `c` has a read phase (`2c`) followed by a write phase (`2c + 1`): within a VLIW
/// cycle all reads happen before all writes.
/// - A non-point interval `[s, e]` (`e > s`) is written at `s` and last read at `e`, so it holds
///   its words from the write phase of `s` to the read phase of `e`: `[2s + 1, 2e]`.
/// - A point interval `[c, c]` holds its words for the whole of cycle `c`: `[2c, 2c + 1]`.
///
/// Two values may share an address iff their spans are disjoint. This reproduces every rule of
/// the one-pass allocator's expiry loop (replaced by the two-pass allocator, commit 3a47ccbb): a
/// value read at `c` may hand its address to one written at `c` (`2c < 2c + 1`); a point interval
/// at `c` conflicts with anything read or written at `c`; two values written at the same cycle
/// always conflict (that loop's per-cycle `addrs_written_this_cycle` set). An interval with
/// `end < start` (a precedence bug reported elsewhere) is treated as the point interval at
/// `start`, which only makes it conflict with more values.
///
/// # Arguments
/// * `interval` - Live interval `[start, end]` from `compute_live_intervals`
///
/// # Returns
/// `(lo, hi)`, inclusive, with `lo <= hi`.
pub fn interval_span(interval: &LiveInterval) -> (i64, i64) {
    let s = interval.start as i64;
    let e = interval.end as i64;
    if e > s {
        (2 * s + 1, 2 * e)
    } else {
        (2 * s, 2 * s + 1)
    }
}

/// Peak simultaneous liveness of the allocatable values, by pool, under the allocator's exact
/// conflict rule (`interval_span`).
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct PoolPeaks {
    /// Most 8-word vector values (vector groups included) live at one time.
    pub vectors: usize,
    /// Most scalar values live at one time.
    pub scalars: usize,
    /// Most words live at one time, `max_t (8 v(t) + s(t))`: no allocator can use fewer
    /// addresses for these values (overlapping intervals pairwise conflict).
    pub words: usize,
}

impl PoolPeaks {
    /// Words a two-pool allocator needs: `8 * vectors + scalars`.
    pub fn split_words(&self) -> usize {
        VLEN * self.vectors + self.scalars
    }
}

/// Which free slot `colour_pool` gives a value when several are free.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum SlotChoice {
    /// The lowest-indexed free slot. Used by tests, to document what the other rule fixes.
    #[cfg_attr(not(test), allow(dead_code))]
    Lowest,
    /// The free slot whose previous holder ended most recently (ties: lowest index). Slots that
    /// have been free for a long time stay free, and long free stretches are what scalars need
    /// in pass 2 of `assign_two_pass`.
    MostRecentlyFreed,
}

/// Colour values with slot indices: in span-start order, give each value a free slot (one whose
/// holders all ended before this value's span starts), chosen by `choice`, or open a new slot
/// when none is free.
///
/// Uses exactly the maximum number of spans that cover one point, whatever `choice` is: a new
/// slot is opened only when every opened slot is busy, i.e. held by a value whose span started
/// no later than this one and has not ended, so all of them and this value cover this value's
/// start; the slot count therefore never exceeds that maximum (and can never be below it).
///
/// # Arguments
/// * `values` - `(vreg, span)` pairs; the order is irrelevant (sorted here, VReg breaks ties)
/// * `choice` - Which free slot to take
///
/// # Returns
/// `(slot per vreg, slot count)`, with slot indices in `0..slot count`.
fn colour_pool(values: &[(VReg, (i64, i64))], choice: SlotChoice) -> (Vec<(VReg, usize)>, usize) {
    let mut sorted: Vec<(VReg, (i64, i64))> = values.to_vec();
    sorted.sort_by_key(|&(vreg, (lo, hi))| (lo, hi, vreg));
    // Busy slots by span end. Free slots in a max-heap keyed by preference:
    // Lowest -> (0, Reverse(index)); MostRecentlyFreed -> (previous end, Reverse(index)).
    let mut busy: BinaryHeap<Reverse<(i64, usize)>> = BinaryHeap::new();
    let mut free: BinaryHeap<(i64, Reverse<usize>)> = BinaryHeap::new();
    let mut n_slots = 0usize;
    let mut out = Vec::with_capacity(sorted.len());
    for (vreg, (lo, hi)) in sorted {
        while let Some(&Reverse((end, slot))) = busy.peek() {
            if end < lo {
                busy.pop();
                let key = match choice {
                    SlotChoice::Lowest => 0,
                    SlotChoice::MostRecentlyFreed => end,
                };
                free.push((key, Reverse(slot)));
            } else {
                break;
            }
        }
        let slot = match free.pop() {
            Some((_, Reverse(s))) => s,
            None => {
                n_slots += 1;
                n_slots - 1
            }
        };
        busy.push(Reverse((hi, slot)));
        out.push((vreg, slot));
    }
    (out, n_slots)
}

/// Span of every value under the allocator's conflict rule: `interval_span`, widened to the
/// write phase of the value's last write cycle when that cycle is the interval's end.
///
/// An interval records the first write and the last access. A value written over several
/// cycles (a VALU op shifted to 8 ALU ops, or a vector group assembled from lane writes) can
/// still be written in the cycle its interval ends, e.g. a shifted destination whose last lane
/// is written at `e` and never read after. `interval_span` ends at the read phase of `e` (`2e`),
/// which would let another value written at `e` share a word with it; the last write extends
/// the span to `2e + 1`. Values whose last access is a read after their last write keep
/// `interval_span` (a read at `e` still lets a value written at `e` reuse the word).
///
/// # Arguments
/// * `intervals` - Live intervals from `compute_live_intervals`
/// * `last_writes` - Last write cycle of values written in more than one cycle
///   (`last_write_cycles`); values not in the map are written once, at `interval.start`
///
/// # Returns
/// `(lo, hi)` per VReg, inclusive.
pub fn compute_value_spans(
    intervals: &HashMap<VReg, LiveInterval>,
    last_writes: &HashMap<VReg, i32>,
) -> HashMap<VReg, (i64, i64)> {
    intervals
        .iter()
        .map(|(vreg, iv)| {
            let (lo, mut hi) = interval_span(iv);
            if let Some(&w) = last_writes.get(vreg) {
                hi = hi.max(2 * w as i64 + 1);
            }
            (*vreg, (lo, hi))
        })
        .collect()
}

/// Last write cycle of every value written in more than one cycle: destinations of VALU ops
/// shifted to ALU (8 lane writes, possibly in different cycles) and vector groups assembled
/// from lane writes. Values written in one cycle are not listed.
///
/// # Arguments
/// * `ops` - Scheduled SSA operations
/// * `config` - Shifted ALU cycles, SelectChoice FMA ops and vector groups
///
/// # Returns
/// VReg (the group alias for lanes) to its last write cycle.
pub fn last_write_cycles(ops: &[SsaOp], config: &AddressAssignConfig) -> HashMap<VReg, i32> {
    let ctx = LivenessContext {
        select_fma_ops: &config.select_fma_ops,
        shifted_alu_cycles: &config.shifted_alu_cycles,
        const_alu_derive_ops: &config.const_alu_derive_ops,
        cse_consumer_op_ids: &config.cse_consumer_op_ids,
        ops,
    };
    let mut lane_group: HashMap<VReg, VReg> = HashMap::new();
    for (group, lanes) in &config.vector_group_lanes {
        for lane in lanes {
            lane_group.insert(*lane, *group);
        }
    }
    let mut first_last: HashMap<VReg, (i32, i32)> = HashMap::new();
    for op in ops {
        let Some(dest) = op.dest else { continue };
        if op.cycle < 0 {
            continue;
        }
        let Some((first, last)) = (OpLiveness { op, ctx: &ctx }).dest_write_interval(op, &ctx) else {
            continue;
        };
        let key = lane_group.get(&dest).copied().unwrap_or(dest);
        first_last
            .entry(key)
            .and_modify(|(f, l)| {
                *f = (*f).min(first);
                *l = (*l).max(last);
            })
            .or_insert((first, last));
    }
    first_last.into_iter().filter(|(_, (f, l))| l > f).map(|(v, (_, l))| (v, l)).collect()
}

/// Peak liveness by pool of the values the allocator places (fixed VRegs excluded), under the
/// allocator's exact conflict rule. This is the quantity a scheduler must bound for
/// `assign_addresses` to fit: the two-pass layout needs at most `split_words()` non-fixed words
/// above `start_addr`, and no layout needs fewer than `words`.
///
/// # Arguments
/// * `spans` - Value spans from `compute_value_spans`
/// * `fixed_vregs` - VRegs with preassigned addresses (not counted)
///
/// # Returns
/// `PoolPeaks` for the remaining values.
pub fn compute_pool_peaks(spans: &HashMap<VReg, (i64, i64)>, fixed_vregs: &HashMap<VReg, i64>) -> PoolPeaks {
    pool_peaks_with_windows(spans, fixed_vregs, &[])
}

fn pool_peaks_with_windows(
    spans: &HashMap<VReg, (i64, i64)>,
    fixed_vregs: &HashMap<VReg, i64>,
    windows: &[((i64, i64), usize)],
) -> PoolPeaks {
    // Sweep events: +1 at lo, -1 after hi. Sorted, so HashMap order does not matter.
    let mut events: Vec<(i64, i64, i64)> = Vec::new(); // (time, d_vectors, d_scalars)
    for (vreg, &(lo, hi)) in spans {
        if fixed_vregs.contains_key(vreg) {
            continue;
        }
        let (dv, ds) = if vreg.is_vector() { (1, 0) } else { (0, 1) };
        events.push((lo, dv, ds));
        events.push((hi + 1, -dv, -ds));
    }
    for &((lo, hi), words) in windows {
        events.push((lo, 0, words as i64));
        events.push((hi + 1, 0, -(words as i64)));
    }
    // At equal times apply removals first (a span ending at t-1 frees before one starting at t).
    events.sort_by_key(|&(t, dv, ds)| (t, dv + ds));
    let (mut v, mut s) = (0i64, 0i64);
    let mut peaks = PoolPeaks::default();
    for (_, dv, ds) in events {
        v += dv;
        s += ds;
        peaks.vectors = peaks.vectors.max(v as usize);
        peaks.scalars = peaks.scalars.max(s as usize);
        peaks.words = peaks.words.max((VLEN as i64 * v + s) as usize);
    }
    peaks
}

/// Assign physical addresses to VRegs: compute live intervals, then place vectors and scalars
/// with the two-pass allocator (`assign_two_pass`, which states what it guarantees).
///
/// This is the main entry point for SSA address assignment. `budget_exceeded` is set when live
/// words exceed the budget or when any assigned address is at or beyond `budget`.
///
/// # Arguments
/// * `ops` - Scheduled SSA operations (must have cycle assignments)
/// * `config` - Assignment configuration (budget, start address, fixed VRegs)
///
/// # Returns
/// Assignment result with VReg -> address mapping and statistics, or an error string.
pub fn assign_addresses(ops: &[SsaOp], config: &AddressAssignConfig) -> Result<AddressAssignmentResult, String> {
    let debug = std::env::var("SCHEDULER_DEBUG").is_ok();

    // Compute live intervals (include zero_vreg when set so peak_live counts reserved slot)
    let intervals = config.compute_live_intervals(ops)?;

    // Verify use-def: every (vreg, read_cycle) reported by use_cycles must have an interval that
    // includes read_cycle. This uses the same source of truth as interval computation, so we
    // validate the actual read cycles (e.g. op.cycle+1 for SelectChoice FMA), not just op.cycle.
    let ctx = LivenessContext {
        select_fma_ops: &config.select_fma_ops,
        shifted_alu_cycles: &config.shifted_alu_cycles,
        const_alu_derive_ops: &config.const_alu_derive_ops,
        cse_consumer_op_ids: &config.cse_consumer_op_ids,
        ops,
    };
    for op in ops {
        let op_liv = OpLiveness { op, ctx: &ctx };
        for (vreg, read_cycle) in op_liv.use_cycles(op, &ctx) {
            let interval = intervals.get(&vreg).or_else(|| {
                config
                    .vector_group_lanes
                    .iter()
                    .find(|(_, lanes)| lanes.contains(&vreg))
                    .and_then(|(group, _)| intervals.get(group))
            });
            if let Some(interval) = interval {
                if interval.start > read_cycle || read_cycle > interval.end {
                    return Err(format!(
                        "Use-def violation: VReg {:?} read at cycle {} but interval is [{}, {}] (op id={}, opcode={:?}). \
                         The VReg's live interval does not include the read cycle - this indicates a bug in interval computation or use_cycles.",
                        vreg, read_cycle, interval.start, interval.end, op.id, op.opcode
                    ));
                }
            } else {
                return Err(format!(
                    "Use-def violation: VReg {:?} read at cycle {} but has no interval (op id={}, opcode={:?}). \
                     This VReg was never defined or its interval was not computed - indicates an SSA violation or interval computation bug.",
                    vreg, read_cycle, op.id, op.opcode
                ));
            }
        }
    }

    let mut spans = compute_value_spans(&intervals, &last_write_cycles(ops, config));
    let selects = packet_select::selections(ops).map(PacketSelect::parse).collect::<Result<Vec<_>, _>>()?;
    let mut windows = Vec::new();
    let mut window_members = Vec::new();
    if !selects.is_empty() {
        for (source, target, kind) in packet_select::scratch_edges(ops, &config.vector_group_lanes)? {
            if ops[source].cycle + kind.latency() > ops[target].cycle {
                return Err(format!("packet scratch {:?} violation: {} -> {}", kind, ops[source].id, ops[target].id));
            }
        }
        for select in &selects {
            // No other value can occupy any word of the window while any of
            // these packet versions is live. The selected arm reads hold it
            // through their issue cycle, including the unused physical lanes.
            let mut lo = i64::MAX;
            let mut hi = i64::MIN;
            for packet in select.packets {
                let (start, end) =
                    spans.remove(&packet).ok_or_else(|| format!("missing scratch span for packet {:?}", packet))?;
                lo = lo.min(start);
                hi = hi.max(end);
            }
            windows.push(((lo, hi), select.width()));
            window_members.push(
                select.packets.into_iter().enumerate().map(|(i, value)| (value, select.packet_offset(i))).collect(),
            );
        }
    }
    let splat_windows = alternating_splat::windows(ops)?;
    let has_splat_windows = !splat_windows.is_empty();
    for window in splat_windows {
        let mut lo = i64::MAX;
        let mut hi = i64::MIN;
        for &(value, _) in &window.members {
            if config.fixed_vregs.contains_key(&value) {
                return Err(format!("cannot move fixed splat source {value:?} into its scratch window"));
            }
            let (start, end) =
                spans.remove(&value).ok_or_else(|| format!("missing scratch span for splat source {value:?}"))?;
            lo = lo.min(start);
            hi = hi.max(end);
        }
        windows.push(((lo, hi), window.width));
        window_members.push(window.members);
    }
    let pool_peaks = pool_peaks_with_windows(&spans, &config.fixed_vregs, &windows);
    let peak_live = if windows.is_empty() {
        compute_peak_liveness(&intervals)
    } else {
        pool_peaks.words + usize::from(config.zero_vreg.is_some())
    };
    let budget_exceeded = peak_live > config.budget;
    let live_intervals = intervals;

    if live_intervals.is_empty() {
        return Ok(AddressAssignmentResult {
            budget: config.budget,
            peak_live,
            budget_exceeded,
            live_intervals,
            pool_peaks: Some(pool_peaks),
            start_addr: config.start_addr,
            ..Default::default()
        });
    }

    // Spans in allocation order. VReg breaks ties: values that start and end together would
    // otherwise be allocated in HashMap iteration order, giving the same schedule different
    // addresses on every run.
    let mut sorted: Vec<(VReg, (i64, i64))> = spans.into_iter().collect();
    sorted.sort_by_key(|&(vreg, span)| (span, vreg));

    let mut vreg_to_addr = assign_two_pass(&sorted, config, SlotChoice::MostRecentlyFreed);
    let window_top = if windows.is_empty() {
        None
    } else {
        match assign_scratch_windows(&sorted, &window_members, &windows, &mut vreg_to_addr, config) {
            Ok(top)
                if !has_splat_windows
                    || vreg_to_addr.iter().all(|(v, &base)| base + v.size() as i64 <= config.budget as i64) =>
            {
                top
            }
            result if has_splat_windows => {
                // Two-pass placement can strand holes between existing vectors.
                // Retry in temporal order with wider windows first at each write.
                let (replacement, top) = allocate_mixed_windows(&sorted, &window_members, &windows, config)
                    .ok_or_else(|| {
                        result.err().unwrap_or_else(|| "no scratch placement for alternating splats".into())
                    })?;
                vreg_to_addr = replacement;
                Some(top)
            }
            Err(error) => return Err(error),
            Ok(top) => top,
        }
    };
    // Footprint before lane aliases are added: a lane of a fixed group must not count as a
    // placed value (lanes of placed groups lie inside their group anyway).
    let words_used = movable_words_used_through(&vreg_to_addr, config, window_top);

    // Post-allocation: derive lane addresses from vector group base addresses.
    // Each lane VReg gets address = group_base + lane_index.
    for (group_vreg, lane_vregs) in &config.vector_group_lanes {
        if let Some(&base_addr) = vreg_to_addr.get(group_vreg) {
            for (i, lane_vreg) in lane_vregs.iter().enumerate() {
                vreg_to_addr.insert(*lane_vreg, base_addr + i as i64);
            }
            if debug {
                eprintln!(
                    "[DEBUG assign_addresses] Vector group {:?} base={}, lanes: {:?}",
                    group_vreg,
                    base_addr,
                    lane_vregs
                        .iter()
                        .enumerate()
                        .map(|(i, lv)| format!("{:?}={}", lv, base_addr + i as i64))
                        .collect::<Vec<_>>()
                );
            }
        }
    }

    // Calculate statistics
    let max_addr = vreg_to_addr
        .iter()
        .map(|(vreg, &addr)| addr + vreg.size() as i64 - 1)
        .chain(window_top.map(|end| end - 1))
        .max()
        .unwrap_or(0);

    // Mark budget exceeded if we use any address at or above `budget`, the size of the scratch
    // memory (caller may still use result). Liveness alone cannot catch this: the peak can be
    // within budget while fragmentation pushes one value to the top of the range.
    let budget_limit = config.budget as i64;
    let pools_capacity = (config.budget as i64 - config.start_addr).max(0) as usize;
    let pools_exceeded = config.scratch_pools && pool_peaks.split_words() > pools_capacity;
    let budget_exceeded = budget_exceeded || (max_addr >= budget_limit) || pools_exceeded;

    let vreg_count = vreg_to_addr.len();
    let total_words: usize = sorted.iter().map(|(vreg, _)| vreg.size()).sum::<usize>()
        + windows.iter().map(|&(_, width)| width).sum::<usize>();

    Ok(AddressAssignmentResult {
        vreg_to_addr,
        peak_live,
        max_addr,
        vreg_count,
        total_words,
        budget_exceeded,
        budget: config.budget,
        live_intervals,
        pool_peaks: Some(pool_peaks),
        words_used,
        start_addr: config.start_addr,
    })
}

/// Bind each packet window in the normal allocation's word-time holes. This
/// includes values written before the window and read after it. Reserving the
/// full window also protects the ignored select lanes and any leading padding.
fn assign_scratch_windows(
    outside: &[(VReg, (i64, i64))],
    window_members: &[Vec<(VReg, usize)>],
    windows: &[((i64, i64), usize)],
    addresses: &mut HashMap<VReg, i64>,
    config: &AddressAssignConfig,
) -> Result<Option<i64>, String> {
    let mut occupied = vec![Vec::new(); config.budget];
    let mut reserve = |base: i64, width: usize, span: (i64, i64)| {
        for word in base as usize..(base as usize + width).min(config.budget) {
            occupied[word].push(span);
        }
    };
    for (&reg, &base) in &config.fixed_vregs {
        reserve(base, reg.size(), (i64::MIN, i64::MAX));
    }
    for &(reg, span) in outside {
        reserve(addresses[&reg], reg.size(), span);
    }
    let mut top = None;
    for (members, &(span, width)) in window_members.iter().zip(windows) {
        let words = occupied.get(config.start_addr as usize..).unwrap_or_default();
        let has_hole = |window: &[Vec<(i64, i64)>]| {
            window.iter().all(|word| word.iter().all(|&(lo, hi)| hi < span.0 || span.1 < lo))
        };
        let offset = words.windows(width).position(has_hole).ok_or_else(|| {
            format!("no {width}-word scratch window for {:?} over issue {}–{}", members[0].0, span.0 / 2, span.1 / 2)
        })?;
        let base = config.start_addr as usize + offset;
        for word in &mut occupied[base..base + width] {
            word.push(span);
        }
        for &(value, offset) in members {
            addresses.insert(value, (base + offset) as i64);
        }
        top = top.max(Some((base + width) as i64));
    }
    Ok(top)
}

/// First-fit on actual scratch word spans, used if vector-first placement cannot
/// leave a contiguous hole for one of the wider windows.
fn allocate_mixed_windows(
    outside: &[(VReg, (i64, i64))],
    members: &[Vec<(VReg, usize)>],
    windows: &[((i64, i64), usize)],
    config: &AddressAssignConfig,
) -> Option<(HashMap<VReg, i64>, i64)> {
    let mut allocations: Vec<_> = windows.iter().copied().zip(members.iter().cloned()).collect();
    allocations.extend(
        outside
            .iter()
            .filter(|(value, _)| !config.fixed_vregs.contains_key(value))
            .map(|&(value, span)| ((span, value.size()), vec![(value, 0)])),
    );
    allocations.sort_by_key(|&(((start, end), width), ref members)| (start, Reverse(width), end, members[0].0));

    let mut addresses = config.fixed_vregs.clone();
    let mut end_at = vec![i64::MIN; config.budget];
    for (&value, &base) in &addresses {
        end_at.get_mut(usize::try_from(base).ok()?..usize::try_from(base).ok()? + value.size())?.fill(i64::MAX);
    }
    let start_addr = usize::try_from(config.start_addr).ok()?;
    let mut top = start_addr;
    for (((start, end), width), members) in allocations {
        let mut free = 0;
        let base = end_at.get(start_addr..)?.iter().position(|&busy_end| {
            free = if busy_end < start { free + 1 } else { 0 };
            free == width
        })? + start_addr
            + 1
            - width;
        end_at[base..base + width].fill(end);
        for (value, offset) in members {
            addresses.insert(value, (base + offset) as i64);
        }
        top = top.max(base + width);
    }
    Some((addresses, top as i64))
}

/// Two-pass allocator: vectors in 8-word slots by interval colouring, then scalars in any word
/// free for their whole span, holes in the vector region first.
///
/// Pass 1 places every 8-word value (vectors and vector groups) in an 8-word slot of a region
/// starting at `start_addr`, in start order, taking a free slot chosen by `choice` or opening a
/// new one when none is free. This uses exactly `PoolPeaks::vectors` slots (see `colour_pool`).
///
/// Pass 2 places scalars in start order in the lowest word that is free for the scalar's whole
/// span: first the non-fixed words below the end of the vector region (slot words no vector
/// holds during that span, so a word can hold vectors at one time and scalars at another, and
/// words skipped while stepping slots over fixed ranges), then words above the region. Above
/// the region only scalars live, and every scalar placed there that conflicts with the current
/// one is live at the current one's start, so at most `PoolPeaks::scalars` words are used there.
///
/// What is guaranteed: with no fixed VReg at or above `start_addr` (the kernels' only fixed
/// VReg is the zero word at address 0), at most `8 * PoolPeaks::vectors + PoolPeaks::scalars`
/// words above `start_addr`, so the result fits whenever that sum fits; each fixed range inside
/// the region can add up to 7 skipped words to the vector region's span. What is not: fitting
/// whenever the per-cycle peak `PoolPeaks::words` fits.
/// Between the two bounds the result depends on which slot each vector gets, and some interval
/// sets fit only with a vector off the 8-word grid or in an order other than start order
/// (`test_two_pass_temporal_counterexample_most_recently_freed_slot`,
/// `test_two_pass_known_limit_smallest_random_counterexample`). No allocator can promise that:
/// a per-cycle peak within the budget does not imply that any layout exists for sizes {1, 8},
/// and finding one is NP-hard (see docs/ALLOCATION_CONJECTURES.md). On the kernels measured
/// when this was written, `MostRecentlyFreed` used exactly `PoolPeaks::words`, the minimum.
///
/// Conflicts use the value spans of `compute_value_spans` in both passes, which encode the
/// one-pass allocator's rules (same-cycle reuse after a read, point intervals) and keep any two
/// values written in the same cycle, whatever their sizes, off each other's words (including a
/// shifted destination's last lane write). Fixed VRegs keep their addresses, and their words
/// are never given to another value at any time.
///
/// # Arguments
/// * `sorted` - Span of every value to place, sorted by (span, VReg) (fixed VRegs may be included)
/// * `config` - Start address and fixed VRegs
///
/// # Returns
/// Address of every VReg in `sorted` and every fixed VReg.
fn assign_two_pass(
    sorted: &[(VReg, (i64, i64))],
    config: &AddressAssignConfig,
    choice: SlotChoice,
) -> HashMap<VReg, i64> {
    let mut vreg_to_addr: HashMap<VReg, i64> = HashMap::new();
    let mut fixed_ranges: Vec<(i64, i64)> = Vec::new(); // [start, end)
    for (vreg, &addr) in &config.fixed_vregs {
        vreg_to_addr.insert(*vreg, addr);
        fixed_ranges.push((addr, addr + vreg.size() as i64));
    }
    fixed_ranges.sort_unstable();
    let is_fixed = |a: i64| fixed_ranges.iter().any(|&(s, e)| s <= a && a < e);
    // First address >= addr at which [addr, addr + size) avoids every fixed range.
    let next_usable = |mut addr: i64, size: i64| -> i64 {
        loop {
            match fixed_ranges.iter().find(|&&(s, e)| addr < e && s < addr + size) {
                Some(&(_, e)) => addr = e,
                None => return addr,
            }
        }
    };

    let placed = |vreg: &VReg| !config.fixed_vregs.contains_key(vreg);
    let vectors: Vec<(VReg, (i64, i64))> =
        sorted.iter().copied().filter(|(v, _)| placed(v) && v.size() == VLEN).collect();
    let mut scalars: Vec<(VReg, (i64, i64))> =
        sorted.iter().copied().filter(|(v, _)| placed(v) && v.size() != VLEN).collect();
    assert!(scalars.iter().all(|(v, _)| v.size() == 1), "two-pass allocator handles 1- and {}-word values only", VLEN);

    // Pass 1: vectors.
    let (vector_slots, n_slots) = colour_pool(&vectors, choice);
    let mut slot_addr: Vec<i64> = Vec::with_capacity(n_slots);
    let mut addr = config.start_addr;
    for _ in 0..n_slots {
        addr = next_usable(addr, VLEN as i64);
        slot_addr.push(addr);
        addr += VLEN as i64;
    }
    let region_end = addr; // first address above the vector region
    let span_of: HashMap<VReg, (i64, i64)> = vectors.iter().copied().collect();
    // Spans held by each slot, sorted by start (disjoint by construction).
    let mut slot_spans: Vec<Vec<(i64, i64)>> = vec![Vec::new(); n_slots];
    for &(vreg, slot) in &vector_slots {
        vreg_to_addr.insert(vreg, slot_addr[slot]);
        slot_spans[slot].push(span_of[&vreg]);
    }
    for spans in &mut slot_spans {
        spans.sort_unstable();
    }

    // Pass 2: scalars, in start order.
    scalars.sort_by_key(|&(vreg, span)| (span, vreg));
    // Region words: every non-fixed word below the region's end, ascending, with its slot when
    // a vector slot covers it (words skipped while stepping over fixed ranges have none).
    let mut word_slot: HashMap<i64, usize> = HashMap::new();
    for (slot, &base) in slot_addr.iter().enumerate() {
        for i in 0..VLEN as i64 {
            word_slot.insert(base + i, slot);
        }
    }
    let hole_words: Vec<(i64, Option<usize>)> =
        (config.start_addr..region_end).filter(|&a| !is_fixed(a)).map(|a| (a, word_slot.get(&a).copied())).collect();
    // Latest span end of the scalars placed in each region word.
    let mut hole_scalar_hi: Vec<i64> = vec![i64::MIN; hole_words.len()];
    // Per slot: index of the first vector span that can still conflict. Spans ending before
    // the current scalar's start never conflict again (starts only grow), so the cursor only
    // moves forward; it is advanced when the search reaches the slot.
    let mut slot_cursor: Vec<usize> = vec![0; n_slots];
    // Words above the region: colour with a free list (lowest index first).
    let mut above_addr: Vec<i64> = Vec::new();
    let mut above_busy: BinaryHeap<Reverse<(i64, usize)>> = BinaryHeap::new();
    let mut above_free: BinaryHeap<Reverse<usize>> = BinaryHeap::new();

    for &(vreg, (lo, hi)) in &scalars {
        let mut hole = None;
        for (k, &(word, slot)) in hole_words.iter().enumerate() {
            if hole_scalar_hi[k] >= lo {
                continue;
            }
            if let Some(slot) = slot {
                let spans = &slot_spans[slot];
                let c = &mut slot_cursor[slot];
                while *c < spans.len() && spans[*c].1 < lo {
                    *c += 1;
                }
                // spans[c] is the first span ending at or after lo; it conflicts iff it
                // starts by hi.
                if *c < spans.len() && spans[*c].0 <= hi {
                    continue;
                }
            }
            hole = Some((k, word));
            break;
        }
        if let Some((k, word)) = hole {
            hole_scalar_hi[k] = hi;
            vreg_to_addr.insert(vreg, word);
            continue;
        }
        while let Some(&Reverse((end, idx))) = above_busy.peek() {
            if end < lo {
                above_busy.pop();
                above_free.push(Reverse(idx));
            } else {
                break;
            }
        }
        let idx = match above_free.pop() {
            Some(Reverse(i)) => i,
            None => {
                let prev = above_addr.last().map_or(region_end, |&a| a + 1);
                above_addr.push(next_usable(prev, 1));
                above_addr.len() - 1
            }
        };
        above_busy.push(Reverse((hi, idx)));
        vreg_to_addr.insert(vreg, above_addr[idx]);
    }
    vreg_to_addr
}

/// Non-fixed words from `start_addr` up to the highest word any non-fixed value uses: the
/// allocator's footprint, comparable with `PoolPeaks::words` (which also excludes fixed VRegs).
///
/// # Arguments
/// * `vreg_to_addr` - Assigned addresses before vector-group lanes are derived (fixed VRegs
///   may be included)
/// * `config` - Start address and fixed VRegs
///
/// # Returns
/// Words in `[start_addr, top)` that no fixed VReg occupies, `top` being one past the highest
/// word of a non-fixed value; 0 when no non-fixed value was placed.
fn movable_words_used(vreg_to_addr: &HashMap<VReg, i64>, config: &AddressAssignConfig) -> usize {
    movable_words_used_through(vreg_to_addr, config, None)
}

fn movable_words_used_through(
    vreg_to_addr: &HashMap<VReg, i64>,
    config: &AddressAssignConfig,
    reserved_top: Option<i64>,
) -> usize {
    let top = vreg_to_addr
        .iter()
        .filter(|(v, _)| !config.fixed_vregs.contains_key(v))
        .map(|(v, &a)| a + v.size() as i64)
        .chain(reserved_top)
        .max();
    let Some(top) = top else { return 0 };
    // Union of the fixed ranges clipped to [start_addr, top): fixed VRegs may overlap (a fixed
    // group and its fixed lanes), and a word is either fixed or not.
    let mut ranges: Vec<(i64, i64)> = config
        .fixed_vregs
        .iter()
        .map(|(v, &a)| (a.max(config.start_addr), (a + v.size() as i64).min(top)))
        .filter(|(s, e)| s < e)
        .collect();
    ranges.sort_unstable();
    let mut fixed_in_range = 0i64;
    let mut covered_to = config.start_addr;
    for (s, e) in ranges {
        let s = s.max(covered_to);
        if e > s {
            fixed_in_range += e - s;
            covered_to = e;
        }
    }
    (top - config.start_addr - fixed_in_range).max(0) as usize
}

/// An address conflict between two simultaneously-live VRegs.
#[derive(Debug, Clone)]
pub struct AddressConflict {
    pub vreg1: VReg,
    pub vreg2: VReg,
    pub addr1: i64,
    pub addr2: i64,
    pub interval1: LiveInterval,
    pub interval2: LiveInterval,
}

/// Verify that no two simultaneously-live VRegs have overlapping address ranges.
///
/// O(n²) worst case; sorts by address so we only check pairs whose address
/// ranges can overlap (fewer comparisons when addresses are spread out).
///
/// # Arguments
/// * `intervals` - Live intervals for all VRegs (from compute_live_intervals)
/// * `vreg_to_addr` - Assigned addresses (from assign_addresses)
///
/// # Returns
/// Vec of conflicts found. Empty means no conflicts.
pub fn verify_no_address_conflicts(
    intervals: &HashMap<VReg, LiveInterval>,
    vreg_to_addr: &HashMap<VReg, i64>,
) -> Vec<AddressConflict> {
    let mut conflicts = Vec::new();

    // Build entries: (VReg, LiveInterval, address, end_exclusive) for all VRegs in both maps
    let mut entries: Vec<(VReg, &LiveInterval, i64, i64)> =
        intervals.iter().filter_map(|(v, iv)| vreg_to_addr.get(v).map(|&a| (*v, iv, a, a + v.size() as i64))).collect();

    // Sort by start address so we only check j where a_j < end_i (address overlap possible).
    entries.sort_by_key(|(_, _, a, _)| *a);

    for i in 0..entries.len() {
        let (v1, iv1, a1, end1) = entries[i];
        for j in (i + 1)..entries.len() {
            let (v2, iv2, a2, end2) = entries[j];
            if a2 >= end1 {
                break; // no later entry can overlap i's range
            }
            if end2 <= a1 {
                continue;
            }
            if iv1.overlaps(iv2) {
                conflicts.push(AddressConflict {
                    vreg1: v1,
                    vreg2: v2,
                    addr1: a1,
                    addr2: a2,
                    interval1: iv1.clone(),
                    interval2: iv2.clone(),
                });
            }
        }
    }
    conflicts
}

/// O(n log n) verification that no two simultaneously-live VRegs have overlapping
/// address ranges (T2: overlapping intervals must receive disjoint addresses).
///
/// Algorithm: (1) Sort by address and verify disjointness; (2) Group by (addr, size)
/// and within each group verify time intervals do not overlap.
///
/// # Arguments
/// * `intervals` - Live intervals for all VRegs (from compute_live_intervals)
/// * `vreg_to_addr` - Assigned addresses (from assign_addresses)
///
/// # Returns
/// Vec of conflicts found. Empty means no conflicts.
pub fn verify_no_address_conflicts_fast(
    intervals: &HashMap<VReg, LiveInterval>,
    vreg_to_addr: &HashMap<VReg, i64>,
) -> Vec<AddressConflict> {
    let mut conflicts = Vec::new();

    // Build entries: (VReg, LiveInterval, addr, size) for all VRegs in both maps
    let mut entries: Vec<(VReg, LiveInterval, i64, usize)> =
        intervals.iter().filter_map(|(v, iv)| vreg_to_addr.get(v).map(|&a| (*v, iv.clone(), a, v.size()))).collect();

    if entries.is_empty() {
        return conflicts;
    }

    // Step 1: Sort by addr and verify no overlapping address ranges (allocator sanity).
    // Only report when ranges overlap but differ (same (addr, size) is handled in step 2).
    entries.sort_by_key(|(_, _, a, _)| *a);
    for i in 0..entries.len() - 1 {
        let (v1, ref iv1, a1, size1) = entries[i];
        let (v2, ref iv2, a2, size2) = entries[i + 1];
        let end1 = a1 + size1 as i64;
        if a2 < end1 && (a1 != a2 || size1 != size2) {
            // Overlapping but distinct address ranges; conflict iff time intervals overlap (T2)
            if iv1.overlaps(&iv2) {
                conflicts.push(AddressConflict {
                    vreg1: v1,
                    vreg2: v2,
                    addr1: a1,
                    addr2: a2,
                    interval1: iv1.clone(),
                    interval2: iv2.clone(),
                });
            }
        }
    }

    // Step 2: Group by (addr, size); within each group, sort by interval.start and verify
    // interval[i].end <= interval[i+1].start (no time overlap for same-address reuse).
    let mut by_addr_size: HashMap<(i64, usize), Vec<(VReg, LiveInterval)>> = HashMap::new();
    for (vreg, interval, addr, size) in entries {
        by_addr_size.entry((addr, size)).or_default().push((vreg, interval));
    }
    for (&(addr, _), group) in by_addr_size.iter_mut() {
        if group.len() < 2 {
            continue;
        }
        group.sort_by_key(|(_, iv)| iv.start);
        for i in 0..group.len() - 1 {
            let (v1, ref iv1) = group[i];
            let (v2, ref iv2) = group[i + 1];
            if iv1.overlaps(iv2) {
                conflicts.push(AddressConflict {
                    vreg1: v1,
                    vreg2: v2,
                    addr1: addr,
                    addr2: addr,
                    interval1: iv1.clone(),
                    interval2: iv2.clone(),
                });
            }
        }
    }

    conflicts
}

/// Convert scheduled SsaOps to concrete Ops with physical addresses.
///
/// This is the final step after scheduling and address assignment.
/// It replaces VReg references with physical addresses.
use crate::types::{Op, SlotVal};
use arrayvec::ArrayVec;

/// Lower an SsaOp to a concrete Op using the VReg -> address mapping.
pub fn lower_ssa_op(ssa_op: &SsaOp, vreg_to_addr: &HashMap<VReg, i64>) -> Result<Op, String> {
    let select = match ssa_op.opcode {
        Opcode::DemandedPacketSelect => {
            let select = PacketSelect::parse(ssa_op)?;
            let [left, right] = select.arm_bases(vreg_to_addr)?;
            Some([vreg_to_addr[&select.predicate], left, right])
        }
        Opcode::AlternatingSplat => Some(AlternatingSplat::parse(ssa_op)?.bases(vreg_to_addr)?),
        _ => None,
    };
    if let Some([cond, left, right]) = select {
        let dest = vreg_to_addr[&ssa_op.dest.expect("validated select output")];
        return Ok(Op {
            id: ssa_op.id,
            engine: ssa_op.engine,
            slot: [
                SlotVal::Str("vselect".to_owned()),
                SlotVal::Int(dest),
                SlotVal::Int(cond),
                SlotVal::Int(left),
                SlotVal::Int(right),
            ]
            .into_iter()
            .collect(),
            cycle: ssa_op.cycle,
            dep_ids: ssa_op.dep_ids.iter().copied().collect(),
            reads: [cond, left, right].into_iter().flat_map(|base| base..base + VLEN as i64).collect(),
            writes: (dest..dest + VLEN as i64).collect(),
            last_use_reads: HashSet::new(),
            trace_id: ssa_op.trace_id.clone(),
            produces_constant: None,
            from_const_choice: None,
            from_select_choice: None,
        });
    }

    let debug = std::env::var("SCHEDULER_DEBUG").is_ok();

    // Debug logging for vstore operations
    if debug && ssa_op.opcode == Opcode::Vstore {
        eprintln!("[DEBUG lower_ssa_op] vstore op id={} cycle={}", ssa_op.id, ssa_op.cycle);
        for (i, src) in ssa_op.srcs.iter().enumerate() {
            match src {
                Operand::VReg(vreg) => {
                    let addr = vreg_to_addr.get(vreg);
                    eprintln!("  src[{}]: VReg {:?} -> addr {:?}", i, vreg, addr);
                }
                Operand::Imm(val) => {
                    eprintln!("  src[{}]: Imm({})", i, val);
                }
            }
        }
    }

    // Build the slot array based on opcode
    let mut slot: ArrayVec<SlotVal, 6> = ArrayVec::new();
    slot.push(SlotVal::Str(ssa_op.opcode.as_str().to_string()));

    // Add destination address (if any)
    if let Some(dest) = ssa_op.dest {
        let addr =
            vreg_to_addr.get(&dest).copied().ok_or_else(|| format!("VReg {:?} not found in address mapping", dest))?;
        slot.push(SlotVal::Int(addr));
    }

    // Add source addresses/immediates
    for src in &ssa_op.srcs {
        match src {
            Operand::VReg(vreg) => {
                let addr = vreg_to_addr.get(vreg).copied().ok_or_else(|| {
                    format!(
                        "VReg {:?} not found in address mapping (op id={}, cycle={})",
                        vreg, ssa_op.id, ssa_op.cycle
                    )
                })?;
                slot.push(SlotVal::Int(addr));
            }
            Operand::Imm(value) => {
                slot.push(SlotVal::Int(*value));
            }
        }
    }

    if let Some(offset) = ssa_op.vstore_view {
        let [_, Operand::VReg(source)] = ssa_op.srcs.as_slice() else {
            return Err("demanded VSTORE needs one vector source".into());
        };
        if ssa_op.opcode != Opcode::Vstore || !source.is_vector() || usize::from(offset) + 2 > VLEN {
            return Err("invalid demanded VSTORE source view".into());
        }
        let shifted = vreg_to_addr[source] + i64::from(offset);
        if !(0..=crate::architecture::anthropic_perf_eval::SCRATCH_SIZE as i64 - VLEN as i64).contains(&shifted) {
            return Err(format!("demanded VSTORE source at {shifted} needs eight in-range scratch words"));
        }
        slot[2] = SlotVal::Int(shifted);
    }

    // Debug: print resulting slot for vstore
    if debug && ssa_op.opcode == Opcode::Vstore {
        let slot_vals: Vec<String> = slot
            .iter()
            .map(|s| match s {
                SlotVal::Str(s) => s.clone(),
                SlotVal::Int(i) => i.to_string(),
            })
            .collect();
        eprintln!("  -> lowered slot: [{}]", slot_vals.join(", "));
    }

    // Build reads set
    let mut reads: HashSet<i64> = HashSet::new();
    for (source_index, src) in ssa_op.srcs.iter().enumerate() {
        if let Operand::VReg(vreg) = src {
            if let Some(&addr) = vreg_to_addr.get(vreg) {
                if vreg.is_vector() {
                    let first = if source_index == 1 { ssa_op.vstore_view.unwrap_or(0) } else { 0 };
                    for i in 0..VLEN as i64 {
                        reads.insert(addr + i64::from(first) + i);
                    }
                } else {
                    reads.insert(addr);
                }
            }
        }
    }

    // Build writes set
    let mut writes: HashSet<i64> = HashSet::new();
    if let Some(dest) = ssa_op.dest {
        if let Some(&addr) = vreg_to_addr.get(&dest) {
            if dest.is_vector() {
                for i in 0..VLEN as i64 {
                    writes.insert(addr + i);
                }
            } else {
                writes.insert(addr);
            }
        }
    }

    Ok(Op {
        id: ssa_op.id,
        engine: ssa_op.engine,
        slot,
        cycle: ssa_op.cycle,
        dep_ids: ssa_op.dep_ids.iter().copied().collect(),
        reads,
        writes,
        last_use_reads: HashSet::new(), // Will be computed by scheduler
        trace_id: ssa_op.trace_id.clone(),
        produces_constant: ssa_op.produces_constant,
        from_const_choice: None, // This function doesn't handle ConstChoice/SelectChoice
        from_select_choice: None,
    })
}

/// Lower all SsaOps to concrete Ops.
pub fn lower_ssa_ops(ssa_ops: &[SsaOp], vreg_to_addr: &HashMap<VReg, i64>) -> Result<Vec<Op>, String> {
    ssa_ops.iter().map(|op| lower_ssa_op(op, vreg_to_addr)).collect()
}

// ============================================================================
// Liveness Debugging Helpers
// ============================================================================

use serde::Serialize;

/// Liveness information for a single cycle.
#[derive(Debug, Clone, Serialize)]
pub struct CycleLiveness {
    /// The cycle number
    pub cycle: i32,
    /// Total live words at this cycle
    pub total_live_words: usize,
    /// Breakdown by VarType
    pub by_var_type: HashMap<String, usize>,
    /// VReg IDs becoming live at this cycle (defined here)
    pub becoming_live: Vec<u32>,
    /// VReg IDs dying at this cycle (last use here)
    pub dying: Vec<u32>,
}

/// Summary statistics for liveness analysis.
#[derive(Debug, Clone, Serialize)]
pub struct LivenessSummary {
    /// Peak live words across all cycles
    pub peak_live_words: usize,
    /// Cycle at which peak occurs
    pub peak_cycle: i32,
    /// Peak breakdown by VarType (words at peak cycle)
    pub peak_by_var_type: HashMap<String, usize>,
    /// Total number of VRegs
    pub total_vregs: usize,
    /// Number of dead VRegs (never read)
    pub dead_vregs: usize,
    /// Average interval length (in cycles)
    pub avg_interval_length: f64,
    /// Maximum interval length
    pub max_interval_length: i32,
}

/// Debug information for a single VReg.
#[derive(Debug, Clone, Serialize)]
pub struct VRegDebugInfo {
    /// VReg ID (low 31 bits)
    pub id: u32,
    /// Width: "scalar" or "vector"
    pub width: String,
    /// Size in words (1 for scalar, 8 for vector)
    pub size_words: usize,
    /// Interval start (definition cycle)
    pub interval_start: i32,
    /// Interval end (last use cycle, or def+1 for dead)
    pub interval_end: i32,
    /// Allocated address
    pub address: i64,
    /// VarType category (if known)
    pub var_type: Option<String>,
    /// Emission phase (if known)
    pub phase: Option<String>,
    /// Source round (if known)
    pub round: Option<i32>,
    /// True if VReg is never read (dead)
    pub is_dead: bool,
}

/// Emission metadata of one VReg, taken from the op that defines it.
#[derive(Debug, Clone, Default)]
pub struct VRegMeta {
    /// Variable kind of the defining op, if known.
    pub var_type: Option<VarType>,
    /// Emission phase label (`branch_r3` for a Branch-phase op of round 3).
    pub phase: Option<String>,
    /// Round of the defining op, if known.
    pub round: Option<usize>,
}

/// Build VReg metadata from SSA ops.
///
/// Returns a map from VReg to its [`VRegMeta`].
pub fn build_vreg_metadata(ops: &[SsaOp]) -> HashMap<VReg, VRegMeta> {
    let mut metadata = HashMap::new();
    for op in ops {
        if let Some(dest) = op.dest {
            // For Branch phase, include round in the phase label (e.g. branch_r3)
            let phase = op.source_info.as_ref().map(|s| {
                if s.phase == EmissionPhase::Branch {
                    match s.round {
                        Some(r) => format!("branch_r{}", r),
                        None => s.phase.as_str().to_string(),
                    }
                } else {
                    s.phase.as_str().to_string()
                }
            });
            let round = op.source_info.as_ref().and_then(|s| s.round);
            metadata.insert(dest, VRegMeta { var_type: op.var_type, phase, round });
        }
    }
    metadata
}

/// Build VRegDebugInfo for all VRegs.
pub fn build_vreg_debug_info(
    intervals: &HashMap<VReg, LiveInterval>,
    vreg_to_addr: &HashMap<VReg, i64>,
    vreg_metadata: &HashMap<VReg, VRegMeta>,
) -> Vec<VRegDebugInfo> {
    let mut infos: Vec<VRegDebugInfo> = intervals
        .iter()
        .map(|(vreg, interval)| {
            let id = vreg.id;
            let is_vector = vreg.is_vector();
            let size_words = vreg.size();
            let address = *vreg_to_addr.get(vreg).unwrap_or(&-1);

            // Dead check: interval was extended by +1 (start == end - 1 for never-read VRegs)
            // Actually, dead VRegs have interval [def, def+1] so interval length is 1
            // But live VRegs can also have length 1 if read same cycle. Check if start+1 == end and start == end-1
            // A dead VReg has no reads, so start == interval.end - 1 (because we add +1 for dead)
            // Actually the simplest check: a dead VReg was defined and never read, meaning
            // no op reads it. We set end = start + 1 for dead VRegs.
            // We can check if interval length is exactly 1 AND the VReg appears in no sources.
            // For now, approximate: if end == start + 1, it might be dead.
            let is_dead = interval.end == interval.start + 1;

            let VRegMeta { var_type, phase, round } = vreg_metadata.get(vreg).cloned().unwrap_or_default();

            VRegDebugInfo {
                id,
                width: if is_vector { "vector".to_string() } else { "scalar".to_string() },
                size_words,
                interval_start: interval.start,
                interval_end: interval.end,
                address,
                var_type: var_type.map(|vt| format!("{:?}", vt)),
                phase,
                round: round.map(|r| r as i32),
                is_dead,
            }
        })
        .collect();

    // Sort by ID for stable output
    infos.sort_by_key(|info| info.id);
    infos
}

/// Compute per-cycle liveness curve.
///
/// Returns a vector of CycleLiveness entries, one per cycle from 0 to max_cycle.
pub fn compute_liveness_curve(
    intervals: &HashMap<VReg, LiveInterval>,
    max_cycle: i32,
    vreg_metadata: &HashMap<VReg, VRegMeta>,
) -> Vec<CycleLiveness> {
    if intervals.is_empty() || max_cycle < 0 {
        return vec![];
    }

    // For each cycle, track live VRegs
    let mut curve: Vec<CycleLiveness> = Vec::with_capacity((max_cycle + 1) as usize);

    // Build events: (cycle, vreg, is_start)
    let mut events: Vec<(i32, VReg, bool)> = Vec::new();
    for (&vreg, interval) in intervals {
        events.push((interval.start, vreg, true)); // becoming live
        events.push((interval.end, vreg, false)); // dying (at end cycle)
    }
    // Ends before starts at the same cycle; then by VReg, so `becoming_live` / `dying` do not
    // follow the hash order of `intervals`.
    events.sort_by_key(|(cycle, vreg, is_start)| (*cycle, !*is_start, vreg.id, vreg.size()));

    // Track currently live VRegs
    let mut live_set: HashSet<VReg> = HashSet::new();
    let mut event_idx = 0;

    for cycle in 0..=max_cycle {
        let mut becoming_live: Vec<u32> = Vec::new();
        let mut dying: Vec<u32> = Vec::new();

        // Process events for this cycle
        while event_idx < events.len() && events[event_idx].0 == cycle {
            let (_, vreg, is_start) = events[event_idx];
            if is_start {
                live_set.insert(vreg);
                becoming_live.push(vreg.id);
            } else {
                live_set.remove(&vreg);
                dying.push(vreg.id);
            }
            event_idx += 1;
        }

        // Compute totals for this cycle
        let mut total_live_words = 0usize;
        let mut by_var_type: HashMap<String, usize> = HashMap::new();

        for vreg in &live_set {
            let size = vreg.size();
            total_live_words += size;

            if let Some(VRegMeta { var_type, .. }) = vreg_metadata.get(vreg) {
                let key = var_type.map(|vt| format!("{:?}", vt)).unwrap_or_else(|| "Unknown".to_string());
                *by_var_type.entry(key).or_insert(0) += size;
            } else {
                *by_var_type.entry("Unknown".to_string()).or_insert(0) += size;
            }
        }

        curve.push(CycleLiveness { cycle, total_live_words, by_var_type, becoming_live, dying });
    }

    curve
}

/// Compute liveness summary statistics.
pub fn compute_liveness_summary(
    intervals: &HashMap<VReg, LiveInterval>,
    vreg_metadata: &HashMap<VReg, VRegMeta>,
) -> LivenessSummary {
    if intervals.is_empty() {
        return LivenessSummary {
            peak_live_words: 0,
            peak_cycle: 0,
            peak_by_var_type: HashMap::new(),
            total_vregs: 0,
            dead_vregs: 0,
            avg_interval_length: 0.0,
            max_interval_length: 0,
        };
    }

    // Find max cycle for curve computation
    let max_cycle = intervals.values().map(|i| i.end).max().unwrap_or(0);

    // Compute curve to find peak
    let curve = compute_liveness_curve(intervals, max_cycle, vreg_metadata);

    // Find peak
    let (peak_cycle, peak_live_words) =
        curve.iter().map(|c| (c.cycle, c.total_live_words)).max_by_key(|(_, words)| *words).unwrap_or((0, 0));

    // Get breakdown at peak
    let peak_by_var_type =
        curve.iter().find(|c| c.cycle == peak_cycle).map(|c| c.by_var_type.clone()).unwrap_or_default();

    // Count dead VRegs
    let dead_vregs = intervals.values().filter(|i| i.end == i.start + 1).count();

    // Interval statistics
    let total_vregs = intervals.len();
    let interval_lengths: Vec<i32> = intervals.values().map(|i| i.end - i.start).collect();
    let sum_lengths: i64 = interval_lengths.iter().map(|&x| x as i64).sum();
    let avg_interval_length = sum_lengths as f64 / total_vregs as f64;
    let max_interval_length = *interval_lengths.iter().max().unwrap_or(&0);

    LivenessSummary {
        peak_live_words,
        peak_cycle,
        peak_by_var_type,
        total_vregs,
        dead_vregs,
        avg_interval_length,
        max_interval_length,
    }
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::SsaEmitContext;
    use crate::types::{Engine, Opcode, Operand};

    #[test]
    fn test_compute_live_intervals_simple() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(5);
        let _v2 = emit.emit_alu(Opcode::Add, v1, v1);

        // Simulate scheduling
        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;

        let config = AddressAssignConfig::default();
        let intervals = config.compute_live_intervals(&emit.ops).unwrap();

        // v1: defined at cycle 0, last read at cycle 1
        // CLOSED interval: [0, 1] — end = last_read_cycle = 1
        assert_eq!(intervals[&v1], LiveInterval::new(0, 1));
    }

    #[test]
    fn test_compute_live_intervals_multiple_uses() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(5);
        let v2 = emit.emit_alu(Opcode::Add, v1, v1);
        let _v3 = emit.emit_alu(Opcode::Mul, v1, v2);

        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;
        emit.ops[2].cycle = 5;

        let config = AddressAssignConfig::default();
        let intervals = config.compute_live_intervals(&emit.ops).unwrap();

        // CLOSED intervals: end = last_read_cycle
        // v1: defined at 0, last read at 5 → [0, 5]
        assert_eq!(intervals[&v1], LiveInterval::new(0, 5));
        // v2: defined at 1, last read at 5 → [1, 5]
        assert_eq!(intervals[&v2], LiveInterval::new(1, 5));
    }

    /// SelectChoice FMA (no delta): dest def_cycle = op.cycle+1 (FMA writes then; reserve address), sub_temp at [op.cycle, op.cycle+1].
    #[test]
    fn test_compute_live_intervals_selectchoice_fma_dest_at_cycle_plus_1() {
        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);
        let sel = emit.emit_select_choice(cond, true_val, false_val);
        let _use = emit.emit_valu(Opcode::Add, sel, sel);

        let select_choice_idx =
            emit.ops.iter().position(|o| o.opcode == Opcode::SelectChoice).expect("one SelectChoice");
        let select_choice_id = emit.ops[select_choice_idx].id;
        assert!(emit.ops[select_choice_idx].sub_temp_vreg.is_some(), "no-delta path");

        // Simulate schedule: SelectChoice at cycle 5, consumer (Add) at cycle 8.
        // Note: dep_ids may be empty if compute_ssa_dependencies wasn't run, so set consumer cycle by finding the op that uses sel.
        emit.ops[select_choice_idx].cycle = 5;
        let dest_vreg = emit.ops[select_choice_idx].dest.unwrap();
        for op in emit.ops.iter_mut() {
            if op.cycle < 0 {
                op.cycle = 0;
            }
            if op.srcs.iter().any(|s| s.as_vreg() == Some(dest_vreg)) {
                op.cycle = 8; // consumer of SelectChoice result
            }
        }

        let mut select_fma_ops = HashSet::new();
        select_fma_ops.insert(select_choice_id);
        let config = AddressAssignConfig { select_fma_ops, ..Default::default() };
        let intervals = config.compute_live_intervals(&emit.ops).unwrap();

        let dest = emit.ops[select_choice_idx].dest.expect("SelectChoice has dest");
        let sub_temp = emit.ops[select_choice_idx].sub_temp_vreg.expect("sub_temp");

        // Dest is written by FMA at cycle 6 → reserve address from cycle 6 (op.cycle+1)
        assert_eq!(intervals[&dest].start, 6, "SelectChoice FMA dest def_cycle must be op.cycle+1 for allocation");
        assert_eq!(intervals[&dest].end, 8, "dest last read by consumer at cycle 8");

        // Sub_temp defined at 5, read by FMA at 6 → [5, 6]
        assert_eq!(intervals[&sub_temp], LiveInterval::new(5, 6));

        // Regression: FMA path reads cond, true_val, false_val at cycle+1 (sub/FMA). use_cycles must
        // report all three so their intervals extend to at least select_cycle+1; otherwise use-def
        // fails when SelectChoice is scheduled far from producers (e.g. zero-gap + no tightening).
        let select_cycle = 5i32;
        let read_at = select_cycle + 1;
        assert!(
            intervals[&cond].end >= read_at,
            "cond must extend to cycle+1 (FMA path reads at cycle+1), got end {}",
            intervals[&cond].end
        );
        assert!(
            intervals[&true_val].end >= read_at,
            "true_val must extend to cycle+1 (sub reads it at cycle+1), got end {}",
            intervals[&true_val].end
        );
        assert!(
            intervals[&false_val].end >= read_at,
            "false_val must extend to cycle+1 (FMA path reads at cycle+1), got end {}",
            intervals[&false_val].end
        );
    }

    /// Two SelectChoice FMA ops: after assign_addresses, no two VRegs with overlapping
    /// intervals may share the same address (catches allocation bugs).
    #[test]
    fn test_assign_two_selectchoice_fma_no_overlapping_same_addr() {
        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true1 = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false1 = emit.emit_vbroadcast(c20);
        let sel1 = emit.emit_select_choice(cond, true1, false1);
        let _u1 = emit.emit_valu(Opcode::Add, sel1, sel1);

        let c30 = emit.emit_const(30);
        let true2 = emit.emit_vbroadcast(c30);
        let c40 = emit.emit_const(40);
        let false2 = emit.emit_vbroadcast(c40);
        let sel2 = emit.emit_select_choice(cond, true2, false2);
        let _u2 = emit.emit_valu(Opcode::Add, sel2, sel2);

        let idx1 = emit.ops.iter().position(|o| o.opcode == Opcode::SelectChoice).expect("first");
        let idx2 = emit
            .ops
            .iter()
            .position(|o| o.opcode == Opcode::SelectChoice && o.id != emit.ops[idx1].id)
            .expect("second");
        let id1 = emit.ops[idx1].id;
        let id2 = emit.ops[idx2].id;

        // Schedule: both SelectChoices at 0 (so shared inputs have interval [0,0] or extended by consumers),
        // sel1 consumer at 5, sel2 consumer at 6. Use srcs to set consumer cycles.
        let sel1_vreg = emit.ops[idx1].dest.unwrap();
        let sel2_vreg = emit.ops[idx2].dest.unwrap();
        for (i, op) in emit.ops.iter_mut().enumerate() {
            let reads_sel1 = op.srcs.iter().any(|s| s.as_vreg() == Some(sel1_vreg));
            let reads_sel2 = op.srcs.iter().any(|s| s.as_vreg() == Some(sel2_vreg));
            op.cycle = if i == idx1 || i == idx2 {
                0
            } else if reads_sel1 && !reads_sel2 {
                5
            } else if reads_sel2 {
                6
            } else {
                0
            };
        }

        let mut select_fma_ops = HashSet::new();
        select_fma_ops.insert(id1);
        select_fma_ops.insert(id2);

        let mut config = AddressAssignConfig::default();
        config.select_fma_ops = select_fma_ops.clone();
        let result = assign_addresses(&emit.ops, &config).unwrap();
        assert!(!result.budget_exceeded);

        let intervals = config.compute_live_intervals(&emit.ops).unwrap();
        for (v1, addr1) in &result.vreg_to_addr {
            for (v2, addr2) in &result.vreg_to_addr {
                if v1 >= v2 {
                    continue;
                }
                if addr1 != addr2 {
                    continue;
                }
                let i1 = intervals.get(v1).expect("interval for v1");
                let i2 = intervals.get(v2).expect("interval for v2");
                assert!(
                    !i1.overlaps(i2),
                    "BUG: VRegs {:?} and {:?} share address {} but intervals [{},{}] and [{},{}] overlap",
                    v1,
                    v2,
                    addr1,
                    i1.start,
                    i1.end,
                    i2.start,
                    i2.end
                );
            }
        }
    }

    #[test]
    fn test_assign_non_overlapping_reuse() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(5);
        let _v2 = emit.emit_alu(Opcode::Add, v1, v1); // uses v1
        let v3 = emit.emit_const(6);
        let _v4 = emit.emit_alu(Opcode::Add, v3, v3); // uses v3

        // Schedule so v1 is dead before v3 is defined
        emit.ops[0].cycle = 0; // v1 defined
        emit.ops[1].cycle = 1; // v1 last used (v2 = v1 + v1)
        emit.ops[2].cycle = 3; // v3 defined (v1 already dead)
        emit.ops[3].cycle = 4; // v3 last used

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // v1 and v3 should share the same address (non-overlapping)
        assert_eq!(result.vreg_to_addr[&v1], result.vreg_to_addr[&v3]);
        assert!(!result.budget_exceeded);
    }

    #[test]
    fn test_assign_overlapping_distinct() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(5);
        let v2 = emit.emit_const(6);
        let _v3 = emit.emit_alu(Opcode::Add, v1, v2); // both live simultaneously

        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;
        emit.ops[2].cycle = 2; // v1 and v2 both live here

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // v1 and v2 must have different addresses
        assert_ne!(result.vreg_to_addr[&v1], result.vreg_to_addr[&v2]);
        assert!(!result.budget_exceeded);
    }

    /// Hash-as-offset scenario: value VReg (consumed by vstore at T+1) and offset VReg
    /// (consumed by multiply_add at T+2) must get different addresses. Value is extended
    /// to op.cycle+1 by the vstore value pass; both intervals overlap so allocator must
    /// assign distinct addresses.
    #[test]
    fn test_value_and_offset_vregs_different_addresses() {
        use crate::types::Operand;
        let value_vreg = VReg::vector(100);
        let offset_vreg = VReg::vector(101);
        let addr_vreg = VReg::scalar(0);
        let idx_vreg = VReg::vector(1);
        let x_vreg = VReg::vector(2);
        let a_vreg = VReg::vector(3);
        let b_vreg = VReg::vector(4);

        let mut op_value = SsaOp::new(
            0,
            Engine::Valu,
            Opcode::Xor,
            Some(value_vreg),
            vec![Operand::VReg(a_vreg), Operand::VReg(b_vreg)],
        );
        op_value.cycle = 10;

        let mut op_offset = SsaOp::new(
            1,
            Engine::Valu,
            Opcode::Sub,
            Some(offset_vreg),
            vec![Operand::VReg(a_vreg), Operand::VReg(b_vreg)],
        );
        op_offset.cycle = 9;

        let mut op_vstore = SsaOp::new(
            2,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::VReg(addr_vreg), Operand::VReg(value_vreg)],
        );
        op_vstore.cycle = 11;

        let mut op_fma = SsaOp::new(
            3,
            Engine::Valu,
            Opcode::MultiplyAdd,
            Some(VReg::vector(102)),
            vec![Operand::VReg(idx_vreg), Operand::VReg(x_vreg), Operand::VReg(offset_vreg)],
        );
        op_fma.cycle = 12;

        // Defs for addr, idx, x, a, b at cycle 0 so they don't overlap with value/offset
        let mut ops = vec![
            SsaOp::new(10, Engine::Load, Opcode::Const, Some(addr_vreg), vec![]),
            SsaOp::new(11, Engine::Valu, Opcode::Xor, Some(idx_vreg), vec![]),
            SsaOp::new(12, Engine::Valu, Opcode::Xor, Some(x_vreg), vec![]),
            SsaOp::new(13, Engine::Load, Opcode::Const, Some(a_vreg), vec![]),
            SsaOp::new(14, Engine::Load, Opcode::Const, Some(b_vreg), vec![]),
        ];
        for op in &mut ops {
            op.cycle = 0;
        }
        ops.push(op_offset);
        ops.push(op_value);
        ops.push(op_vstore);
        ops.push(op_fma);

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&ops, &config).unwrap();

        assert!(!result.budget_exceeded);
        assert_ne!(
            result.vreg_to_addr[&value_vreg], result.vreg_to_addr[&offset_vreg],
            "value (vstore at T+1) and offset (multiply_add at T+2) must get different addresses"
        );
    }

    #[test]
    fn test_assign_vector_contiguous() {
        let mut emit = SsaEmitContext::new();
        let s = emit.emit_const(5);
        let v = emit.emit_vbroadcast(s);

        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // Vector should get 8 contiguous addresses
        let v_addr = result.vreg_to_addr[&v];
        assert!(v.is_vector());
        // Verify the address is assigned (just check it exists)
        assert!(v_addr >= 1);
    }

    #[test]
    fn test_peak_liveness() {
        let mut emit = SsaEmitContext::new();
        let s1 = emit.emit_const(1);
        let _v1 = emit.emit_vbroadcast(s1);
        let _s2 = emit.emit_alu(Opcode::Add, s1, s1);

        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;
        emit.ops[2].cycle = 2;

        let config = AddressAssignConfig::default();
        let intervals = config.compute_live_intervals(&emit.ops).unwrap();
        let peak = compute_peak_liveness(&intervals);

        // CLOSED intervals (see types.rs for authoritative docs):
        // s1: defined at 0, last read at 2 → [0, 2]
        // v1: defined at 1, never read (dead) → [1, 2] (+1 extension)
        // s2: defined at 2, never read (dead) → [2, 3] (+1 extension)
        //
        // At cycle 1: s1 [0,2] is live (1 word), v1 [1,2] starts (8 words)
        // Peak = 1 + 8 = 9
        assert_eq!(peak, 9);
    }

    #[test]
    fn test_assign_exceeds_budget() {
        let mut emit = SsaEmitContext::new();
        // Create many overlapping vectors to exceed a small budget
        let s1 = emit.emit_const(1);
        let v1 = emit.emit_vbroadcast_force(s1);
        let v2 = emit.emit_vbroadcast_force(s1);
        let v3 = emit.emit_vbroadcast_force(s1);
        let _sum = emit.emit_valu(Opcode::Add, v1, v2);
        let _sum2 = emit.emit_valu(Opcode::Add, v1, v3);

        // All scheduled in overlapping cycles
        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;
        emit.ops[2].cycle = 1;
        emit.ops[3].cycle = 1;
        emit.ops[4].cycle = 2;
        emit.ops[5].cycle = 2;

        let config = AddressAssignConfig {
            budget: 20, // Small budget
            start_addr: 1,
            ..Default::default()
        };
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // With 3 vectors (24 words) + 1 scalar, should exceed budget of 20
        assert!(result.budget_exceeded);
    }

    /// Regression: with address 0 reserved (start_addr = 1) the allocator's range and the final
    /// check were both `start_addr + budget`, so a value could be placed at address `budget`,
    /// one past the end of scratch, with `budget_exceeded` false. Seen as a kernel that wrote
    /// scratch word 1536 and crashed the simulator while every check passed.
    #[test]
    fn test_assign_never_uses_address_at_or_beyond_budget() {
        let mut emit = SsaEmitContext::new();
        let s1 = emit.emit_const(1);
        let v1 = emit.emit_vbroadcast_force(s1);
        let v2 = emit.emit_vbroadcast_force(s1);
        let _sum = emit.emit_valu(Opcode::Add, v1, v2);
        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;
        emit.ops[2].cycle = 1;
        emit.ops[3].cycle = 2;

        // 16 words of scratch, address 0 reserved: 15 usable. Two vectors are live together
        // (16 words), so they cannot both fit below address 16.
        let config = AddressAssignConfig { budget: 16, start_addr: 1, ..Default::default() };
        let result = assign_addresses(&emit.ops, &config).unwrap();
        let top = result.vreg_to_addr.iter().map(|(vreg, &addr)| addr + vreg.size() as i64 - 1).max().unwrap();
        assert!(
            result.budget_exceeded || top < 16,
            "address {} is outside a 16-word scratch but budget_exceeded is false",
            top
        );
        assert!(result.budget_exceeded, "two live vectors cannot fit in 15 usable words");
    }

    #[test]
    fn test_lower_ssa_op() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(42);
        let v2 = emit.emit_const(10);
        let _v3 = emit.emit_alu(Opcode::Add, v1, v2);

        let mut vreg_to_addr = HashMap::new();
        vreg_to_addr.insert(v1, 100);
        vreg_to_addr.insert(v2, 101);
        let dest = emit.ops[2].dest.unwrap();
        vreg_to_addr.insert(dest, 102);

        let lowered = lower_ssa_op(&emit.ops[2], &vreg_to_addr).unwrap();

        assert_eq!(lowered.engine, Engine::Alu);
        assert!(lowered.writes.contains(&102));
        assert!(lowered.reads.contains(&100));
        assert!(lowered.reads.contains(&101));

        // Check slot values
        if let SlotVal::Str(op) = &lowered.slot[0] {
            assert_eq!(op, "+");
        }
        if let SlotVal::Int(dest) = &lowered.slot[1] {
            assert_eq!(*dest, 102);
        }
    }

    #[test]
    fn test_lower_ssa_op_checks_entire_vstore_view() {
        let address = VReg::scalar(1);
        let packet = VReg::vector(2);
        let mut view =
            SsaOp::new(0, Engine::Store, Opcode::Vstore, None, vec![Operand::VReg(address), Operand::VReg(packet)]);
        view.vstore_view = Some(4);
        let end = crate::architecture::anthropic_perf_eval::SCRATCH_SIZE as i64;
        let mut scratch = HashMap::from([(address, 1), (packet, end - 12)]);
        let lowered = lower_ssa_op(&view, &scratch).unwrap();
        assert!(matches!(lowered.slot[2], SlotVal::Int(word) if word == end - 8));
        assert_eq!(lowered.reads, [1].into_iter().chain(end - 8..end).collect());
        scratch.insert(packet, end - 11);
        assert!(lower_ssa_op(&view, &scratch).unwrap_err().contains("eight in-range"));
    }

    #[test]
    fn test_fixed_vregs() {
        let mut emit = SsaEmitContext::new();
        let v1 = emit.emit_const(5);
        let v2 = emit.emit_const(6);

        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 1;

        // Force v1 to use address 500
        let mut config = AddressAssignConfig::default();
        config.fixed_vregs.insert(v1, 500);

        let result = assign_addresses(&emit.ops, &config).unwrap();

        assert_eq!(result.vreg_to_addr[&v1], 500);
        // v2 should use a different address
        assert_ne!(result.vreg_to_addr[&v2], 500);
    }

    // ========================================================================
    // Liveness Model Boundary Tests
    // ========================================================================

    #[test]
    fn test_same_cycle_reuse_boundary() {
        // CLOSED INTERVALS: Same-cycle reuse (read before write within a cycle)
        //
        // See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
        //
        // Scenario: VReg A is defined at cycle 0, last READ at cycle 5.
        //           VReg B is defined (WRITTEN) at cycle 5.
        //
        // ISA semantics: Within a cycle, reads happen FIRST, then writes.
        // So at cycle 5: A is read (consumed), then B is written.
        // Therefore A's storage CAN be reused by B.
        //
        // Closed intervals:
        //   A: [0, 5] — defined at 0, last read at 5
        //   B: [5, 10] — defined at 5, last read at 10
        //
        // Expiration check: end <= start → 5 <= 5 ✓ → A expires
        // Result: B can reuse A's address.

        let mut emit = SsaEmitContext::new();

        // VReg A: defined at cycle 0, read at cycle 5 → [0, 5]
        let a = emit.emit_const(100);
        // VReg LONG: defined at cycle 0, read at cycle 10 → [0, 10]
        let long = emit.emit_const(0);
        // VReg B: defined at cycle 5, uses A (so A is read at cycle 5) → [5, 10]
        let b = emit.emit_alu(Opcode::Add, a, long);
        // Use B and LONG at cycle 10 to extend their liveness
        let _c = emit.emit_alu(Opcode::Add, b, long);

        emit.ops[0].cycle = 0; // A defined → [0, 5]
        emit.ops[1].cycle = 0; // LONG defined → [0, 10]
        emit.ops[2].cycle = 5; // B = A + LONG → [5, 10]
        emit.ops[3].cycle = 10; // C = B + LONG

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // With closed intervals:
        // A: [0, 5] — last read at cycle 5
        // B: [5, 10] — defined at cycle 5
        //
        // Expiration: 5 <= 5 ✓ → A expires when B is allocated
        // Result: A and B CAN share the same address (same-cycle reuse)
        assert_eq!(
            result.vreg_to_addr[&a], result.vreg_to_addr[&b],
            "With closed intervals, VRegs at the same-cycle reuse boundary should share addresses"
        );
    }

    #[test]
    fn test_same_cycle_write_conflict() {
        // Two VRegs defined in the SAME cycle must NOT share addresses.
        //
        // See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
        //
        // In VLIW, all ops in a cycle execute concurrently. If two ops both
        // WRITE in cycle 3, they cannot share the same address.
        //
        // Closed intervals:
        // A: defined at 3, dead (no reads) → [3, 4] (+1 extension for dead VRegs)
        // B: defined at 3, last read at 5 → [3, 5]
        //
        // These overlap because both are defined at cycle 3.
        // Expiration check for B: A's end (4) <= B's start (3)? NO, 4 > 3.
        // So A is NOT expired when allocating B → different addresses. ✓

        let mut emit = SsaEmitContext::new();

        // VReg A: defined at cycle 3, immediately dead (no users) → [3, 4]
        let a = emit.emit_const(100);
        // VReg B: defined at cycle 3, used at cycle 5 → [3, 5]
        let b = emit.emit_const(200);
        // Use B at cycle 5 to keep it alive
        let _c = emit.emit_alu(Opcode::Add, b, b);

        emit.ops[0].cycle = 3; // A → [3, 4] (dead, +1 extension)
        emit.ops[1].cycle = 3; // B → [3, 5]
        emit.ops[2].cycle = 5; // C = B + B

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // A and B are BOTH written at cycle 3, so they MUST have different addresses
        assert_ne!(
            result.vreg_to_addr[&a], result.vreg_to_addr[&b],
            "VRegs defined in the SAME cycle must have different addresses (concurrent writes)"
        );
    }

    #[test]
    fn test_same_cycle_vector_and_scalar_ranges_non_overlapping() {
        // Two VRegs written at the SAME cycle where one is a vector (8 words) and one is a scalar (1 word).
        // Their assigned ranges must not overlap (the bug was tracking only base address, so the scalar
        // could get an address inside the vector's block).
        let mut emit = SsaEmitContext::new();
        let s = emit.emit_const(0);
        let v = emit.emit_vbroadcast(s); // vector 8 words
        emit.ops[0].cycle = 5;
        emit.ops[1].cycle = 5; // s and v both written at cycle 5
        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();
        let s_addr = result.vreg_to_addr[&s];
        let v_addr = result.vreg_to_addr[&v];
        let v_end = v_addr + 8;
        assert!(
            s_addr + 1 <= v_addr || s_addr >= v_end,
            "Scalar (addr {}) must not overlap vector [{}, {}); same-cycle writers",
            s_addr,
            v_addr,
            v_end
        );
    }

    #[test]
    fn test_fixed_vreg_same_cycle_other_gets_different_address() {
        // Fixed VReg (e.g. zero at 0) and another VReg both written at cycle 0.
        // The allocator must not assign address 0 (or any in the fixed range) to the other.
        let mut emit = SsaEmitContext::new();
        let zero = emit.emit_const(0);
        let a = emit.emit_const(1);
        emit.ops[0].cycle = 0;
        emit.ops[1].cycle = 0;
        let mut config = AddressAssignConfig::default();
        config.fixed_vregs.insert(zero, 0);
        config.zero_vreg = Some(zero);
        let result = assign_addresses(&emit.ops, &config).unwrap();
        assert_eq!(result.vreg_to_addr[&zero], 0);
        let a_addr = result.vreg_to_addr[&a];
        assert!(a_addr >= 1, "VReg written at same cycle as fixed zero must not get address 0 (got {})", a_addr);
    }

    #[test]
    fn test_sequential_reuse_vectors() {
        // Test sequential reuse with vectors (8 words each).
        // When VReg A's interval ends BEFORE VReg B's interval starts,
        // B can reuse A's address.
        //
        // See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.

        let mut emit = SsaEmitContext::new();

        // VReg A: vector defined at cycle 0, last read at cycle 2 → [0, 2]
        let s1 = emit.emit_const(1);
        let a = emit.emit_vbroadcast_force(s1);
        let _use_a = emit.emit_valu(Opcode::Add, a, a); // A read at cycle 2

        // VReg B: vector defined at cycle 5 (AFTER A's interval [0,2] ends)
        let s2 = emit.emit_const(2);
        let b = emit.emit_vbroadcast_force(s2);
        let _use_b = emit.emit_valu(Opcode::Add, b, b); // B read at cycle 7

        emit.ops[0].cycle = 0; // s1 defined → [0, 0] then read at cycle 0, so [0, 0] (dead after broadcast)
        emit.ops[1].cycle = 0; // A defined → [0, 2] (vector)
        emit.ops[2].cycle = 2; // use_a = A + A (A last read)
        emit.ops[3].cycle = 4; // s2 defined → [4, 4] then read at cycle 5, so [4, 5]
        emit.ops[4].cycle = 5; // B defined → [5, 7] (vector)
        emit.ops[5].cycle = 7; // use_b = B + B (B last read)

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // Closed intervals:
        // - A: [0, 2] — last read at 2
        // - B: [5, 7] — starts at 5
        // Expiration check for B: A's end (2) <= B's start (5)? YES, 2 <= 5.
        // So A is expired when allocating B → they can share.
        assert_eq!(
            result.vreg_to_addr[&a], result.vreg_to_addr[&b],
            "Vector VRegs with non-overlapping intervals should share storage"
        );
    }

    #[test]
    fn test_peak_liveness_adjacent_intervals() {
        // Test peak liveness with adjacent closed intervals.
        //
        // See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
        //
        // Closed intervals [0, 5] and [5, 10]:
        // - [0, 5] covers cycles 0,1,2,3,4,5 — VReg last READ at cycle 5
        // - [5, 10] covers cycles 5,6,7,8,9,10 — VReg DEFINED at cycle 5
        //
        // These are ADJACENT at the boundary (both reference cycle 5), but:
        // - In [0, 5], cycle 5 is the last READ
        // - In [5, 10], cycle 5 is the WRITE
        // - ISA: reads happen before writes within a cycle
        //
        // Linear scan expiration: end <= start → 5 <= 5 ✓ → v1 expires
        // So at cycle 5, v1 is expired before v2 is allocated.
        // Peak = 1 (either v1 OR v2, never both)

        use crate::types::LiveInterval;

        let mut intervals = HashMap::new();
        let v1 = VReg::scalar(1);
        let v2 = VReg::scalar(2);

        intervals.insert(v1, LiveInterval::new(0, 5)); // [0, 5] — last read at 5
        intervals.insert(v2, LiveInterval::new(5, 10)); // [5, 10] — defined at 5

        let peak = compute_peak_liveness(&intervals);

        // Adjacent closed intervals at the same-cycle reuse boundary don't conflict.
        // Peak should be 1 (v1 expires before v2 is allocated)
        assert_eq!(peak, 1, "Adjacent closed intervals [0,5] and [5,10] allow same-cycle reuse; peak = 1");
    }

    // ========================================================================
    // Minimal Reproduction: rounds=2 Memory Write Error
    //
    // See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
    //
    // With rounds=2 and greedy scheduler, the kernel crashes at cycle 81
    // because scratch[4] contains garbage instead of the partition address.
    //
    // Timeline:
    // - Cycle 6: VReg A (partition addr) written to scratch[4]
    // - Cycle 10: VReg B (computation) written to scratch[4], OVERWRITES A
    // - Cycle 81: vstore uses scratch[4] as address → CRASH
    //
    // Closed intervals:
    // - A: [6, 81] — defined at 6, last read at 81
    // - B: [10, 17] — defined at 10, last read at 17
    // These overlap, so they must get different addresses.
    // ========================================================================

    /// Minimal reproduction of the rounds=2 register allocation bug.
    ///
    /// Two VRegs with overlapping intervals must get different addresses.
    #[test]
    fn test_rounds2_overlapping_intervals_bug() {
        let mut emit = SsaEmitContext::new();

        // VReg A: partition address, closed interval [6, 81]
        let partition_addr = emit.emit_const_force(2055); // op 0

        // VReg B: computation result, closed interval [10, 17]
        let x = emit.emit_const_force(256); // op 1
        let y = emit.emit_const_force(256); // op 2 (force to avoid CSE)
        let computation = emit.emit_alu(Opcode::Add, x, y); // op 3

        // VReg B used at cycle 17
        let _use_b = emit.emit_alu(Opcode::Add, computation, y); // op 4

        // VReg A used by vstore at cycle 81
        let data = emit.emit_vbroadcast_force(x); // op 5 (force to avoid CSE)
        emit.emit_vstore(partition_addr, data); // op 6

        // Schedule all ops
        let n_ops = emit.ops.len();
        assert_eq!(n_ops, 7, "Expected 7 ops");

        emit.ops[0].cycle = 6; // partition_addr
        emit.ops[1].cycle = 8; // x
        emit.ops[2].cycle = 8; // y
        emit.ops[3].cycle = 10; // computation
        emit.ops[4].cycle = 17; // use of computation
        emit.ops[5].cycle = 80; // data
        emit.ops[6].cycle = 81; // vstore

        let config = AddressAssignConfig::default();
        let intervals = config.compute_live_intervals(&emit.ops).unwrap();

        // Verify closed intervals
        // partition_addr: defined at 6, last read at 81 → [6, 81]
        assert_eq!(intervals[&partition_addr], LiveInterval::new(6, 81));
        // computation: defined at 10, last read at 17 → [10, 17]
        assert_eq!(intervals[&computation], LiveInterval::new(10, 17));
        // These overlap: 6 < 17 AND 10 < 81
        assert!(intervals[&partition_addr].overlaps(&intervals[&computation]));

        // Assign addresses - this is where the bug would manifest
        let config = AddressAssignConfig::default();
        let result = assign_addresses(&emit.ops, &config).unwrap();

        // These MUST have different addresses (the bug is if they're the same)
        assert_ne!(
            result.vreg_to_addr[&partition_addr], result.vreg_to_addr[&computation],
            "BUG: Overlapping VRegs got the same address"
        );

        // Fast verifier should also report no conflicts for this correct allocation
        let fast_conflicts = verify_no_address_conflicts_fast(&result.live_intervals, &result.vreg_to_addr);
        assert!(fast_conflicts.is_empty(), "Correct allocation should have no conflicts");
    }

    /// Use-def check: assign_addresses returns Err when an op reads a VReg that has no interval
    /// (SSA violation or interval computation bug).
    #[test]
    fn test_use_def_check_rejects_read_with_no_interval() {
        use crate::types::Operand;
        let c1 = VReg::scalar(1);
        let phantom = VReg::scalar(99); // never defined
        let v2 = VReg::scalar(2);
        let mut ops: Vec<SsaOp> = vec![
            SsaOp::new(0, Engine::Load, Opcode::Const, Some(c1), vec![]),
            SsaOp::new(1, Engine::Alu, Opcode::Add, Some(v2), vec![Operand::VReg(c1), Operand::VReg(phantom)]),
        ];
        ops[0].cycle = 0;
        ops[1].cycle = 1;
        let config = AddressAssignConfig::default();
        let result = assign_addresses(&ops, &config);
        assert!(result.is_err(), "assign_addresses should fail when an op reads a VReg with no interval");
        let err = result.unwrap_err();
        assert!(err.contains("Use-def violation"), "error message should mention use-def violation");
        assert!(err.contains("no interval"), "error message should mention no interval");
    }

    /// Overlapping intervals assigned the same address must be reported as conflicts
    /// by both verify_no_address_conflicts and verify_no_address_conflicts_fast.
    #[test]
    fn test_verify_fast_detects_overlapping_same_addr() {
        use crate::types::LiveInterval;
        let v1 = VReg::scalar(1);
        let v2 = VReg::scalar(2);
        let mut intervals = HashMap::new();
        intervals.insert(v1, LiveInterval::new(0, 10));
        intervals.insert(v2, LiveInterval::new(5, 15)); // overlaps [0,10]
        let mut vreg_to_addr = HashMap::new();
        vreg_to_addr.insert(v1, 100);
        vreg_to_addr.insert(v2, 100); // bug: same address

        let conflicts_slow = verify_no_address_conflicts(&intervals, &vreg_to_addr);
        let conflicts_fast = verify_no_address_conflicts_fast(&intervals, &vreg_to_addr);
        assert_eq!(conflicts_slow.len(), 1, "Slow verifier should report one conflict");
        assert_eq!(conflicts_fast.len(), 1, "Fast verifier should report one conflict");
    }

    // ========================================================================
    // Multi-group / last-round store speculations (3r/64, group 4 bug)
    //
    // When multiple groups' final values are vstored, value VRegs can have
    // identical or adjacent intervals. The allocator must never assign the
    // same address to two VRegs that are both read in the same cycle (two
    // vstore value sources at cycle C), even if one interval "ends" at C and
    // the next "starts" at C (end <= start would expire and reuse).
    // ========================================================================

    /// Two VRegs with identical closed interval [C, C] (both defined and
    /// last-used at cycle C) must get different addresses.
    ///
    /// Scenario: two vstore value sources at the same cycle (e.g. two groups'
    /// hash outputs stored at cycle 85). If the scheduler incorrectly places
    /// the producer at the same cycle as the vstore, we get interval [C, C].
    /// The allocator sorts by (start, end); when allocating the second [C, C]
    /// VReg it would expire the first (end <= start) and reuse the same address,
    /// causing one vstore to read the wrong value. Defensive: require distinct
    /// addresses whenever two intervals both include the same cycle.
    #[test]
    fn test_two_vregs_same_interval_both_read_at_same_cycle_distinct_addresses() {
        use crate::types::Operand;
        let a_vreg = VReg::vector(10);
        let b_vreg = VReg::vector(11);
        let c1 = VReg::scalar(1);
        let c2 = VReg::scalar(2);
        let addr1 = VReg::scalar(3);
        let addr2 = VReg::scalar(4);

        let mut ops: Vec<SsaOp> = vec![
            SsaOp::new(0, Engine::Load, Opcode::Const, Some(c1), vec![]),
            SsaOp::new(1, Engine::Load, Opcode::Const, Some(c2), vec![]),
            SsaOp::new(2, Engine::Load, Opcode::Const, Some(addr1), vec![]),
            SsaOp::new(3, Engine::Load, Opcode::Const, Some(addr2), vec![]),
        ];
        for op in &mut ops {
            op.cycle = 0;
        }
        // Producers at cycle 11 (so A and B get def at 11)
        ops.push(SsaOp::new(4, Engine::Valu, Opcode::Xor, Some(a_vreg), vec![Operand::VReg(c1), Operand::VReg(c2)]));
        ops.last_mut().unwrap().cycle = 11;
        ops.push(SsaOp::new(5, Engine::Valu, Opcode::Xor, Some(b_vreg), vec![Operand::VReg(c1), Operand::VReg(c2)]));
        ops.last_mut().unwrap().cycle = 11;
        // Vstores at cycle 11 (so A and B get last use at 11) → intervals [11, 11]
        ops.push(SsaOp::new(6, Engine::Store, Opcode::Vstore, None, vec![Operand::VReg(addr1), Operand::VReg(a_vreg)]));
        ops.last_mut().unwrap().cycle = 11;
        ops.push(SsaOp::new(7, Engine::Store, Opcode::Vstore, None, vec![Operand::VReg(addr2), Operand::VReg(b_vreg)]));
        ops.last_mut().unwrap().cycle = 11;

        let config = AddressAssignConfig::default();
        let intervals = config.compute_live_intervals(&ops).unwrap();
        assert_eq!(intervals[&a_vreg], LiveInterval::new(11, 11));
        assert_eq!(intervals[&b_vreg], LiveInterval::new(11, 11));

        let result = assign_addresses(&ops, &config).unwrap();
        assert_ne!(
            result.vreg_to_addr[&a_vreg], result.vreg_to_addr[&b_vreg],
            "Two VRegs with interval [C,C] (both read at same cycle) must get different addresses \
             so two vstores at the same cycle do not read the same scratch"
        );
    }

    /// Multiple (e.g. 8) value VRegs all last-used at the same cycle by vstores
    /// must get distinct addresses when their intervals overlap.
    ///
    /// Simulates last-round emit_store_data: 8 groups, each with a final hash
    /// value consumed by a vstore. If all 8 vstores are scheduled at cycle 85
    /// and all 8 values are produced by cycle 84, we have 8 intervals [84, 85].
    /// They must get 8 distinct addresses.
    #[test]
    fn test_multiple_vstore_value_vregs_same_last_use_cycle_distinct_addresses() {
        use crate::types::Operand;
        const N: usize = 8;
        let cycle_produce = 84;
        let cycle_vstore = 85;

        let mut ops: Vec<SsaOp> = vec![];
        let c1 = VReg::scalar(100);
        let c2 = VReg::scalar(101);
        ops.push(SsaOp::new(0, Engine::Load, Opcode::Const, Some(c1), vec![]));
        ops.push(SsaOp::new(1, Engine::Load, Opcode::Const, Some(c2), vec![]));
        ops[0].cycle = 0;
        ops[1].cycle = 0;

        let value_vregs: Vec<VReg> = (0..N).map(|i| VReg::vector(200 + i as u32)).collect();
        let addr_vregs: Vec<VReg> = (0..N).map(|i| VReg::scalar(300 + i as u32)).collect();

        for i in 0..N {
            ops.push(SsaOp::new(10 + i * 2, Engine::Load, Opcode::Const, Some(addr_vregs[i]), vec![]));
            ops.last_mut().unwrap().cycle = 0;
            ops.push(SsaOp::new(
                10 + i * 2 + 1,
                Engine::Valu,
                Opcode::Xor,
                Some(value_vregs[i]),
                vec![Operand::VReg(c1), Operand::VReg(c2)],
            ));
            ops.last_mut().unwrap().cycle = cycle_produce;
        }
        for i in 0..N {
            ops.push(SsaOp::new(
                100 + i,
                Engine::Store,
                Opcode::Vstore,
                None,
                vec![Operand::VReg(addr_vregs[i]), Operand::VReg(value_vregs[i])],
            ));
            ops.last_mut().unwrap().cycle = cycle_vstore;
        }

        let config = AddressAssignConfig::default();
        let result = assign_addresses(&ops, &config).unwrap();

        let addrs: std::collections::HashSet<i64> = value_vregs.iter().map(|v| result.vreg_to_addr[v]).collect();
        assert_eq!(
            addrs.len(),
            N,
            "{} vstore value VRegs (last use at same cycle) must get {} distinct addresses",
            N,
            N
        );
    }

    // ========================================================================
    // Fragmentation: two-pass allocator (vectors by colouring, then scalars)
    // ========================================================================

    /// Every pair of values whose address ranges overlap must have disjoint spans (the
    /// allocator's own conflict rule, stricter than `LiveInterval::overlaps` for point intervals).
    fn assert_no_span_conflicts(spans: &[(VReg, (i64, i64))], addrs: &HashMap<VReg, i64>) {
        for (i, &(va, (alo, ahi))) in spans.iter().enumerate() {
            for &(vb, (blo, bhi)) in &spans[i + 1..] {
                let (a, b) = (addrs[&va], addrs[&vb]);
                let overlap = a < b + vb.size() as i64 && b < a + va.size() as i64;
                assert!(
                    !overlap || ahi < blo || bhi < alo,
                    "{:?} span [{},{}] at {} and {:?} span [{},{}] at {} share words while both live",
                    va,
                    alo,
                    ahi,
                    a,
                    vb,
                    blo,
                    bhi,
                    b
                );
            }
        }
    }

    /// One past the highest word of an assignment.
    fn top_addr(addrs: &HashMap<VReg, i64>) -> i64 {
        addrs.iter().map(|(v, &a)| a + v.size() as i64).max().unwrap_or(0)
    }

    /// `(vreg, start, end)` triples as allocator spans (`interval_span`), in allocation order.
    fn sorted_intervals(list: &[(VReg, i32, i32)]) -> Vec<(VReg, (i64, i64))> {
        let mut v: Vec<(VReg, (i64, i64))> =
            list.iter().map(|&(r, s, e)| (r, interval_span(&LiveInterval::new(s, e)))).collect();
        v.sort_by_key(|&(r, span)| (span, r));
        v
    }

    /// Peaks of a span list, as `assign_addresses` computes them.
    fn peaks_of(spans: &[(VReg, (i64, i64))], config: &AddressAssignConfig) -> PoolPeaks {
        let map: HashMap<VReg, (i64, i64)> = spans.iter().copied().collect();
        compute_pool_peaks(&map, &config.fixed_vregs)
    }

    /// Fragmentation of the one-pass first-fit allocator, end to end through `assign_addresses`.
    ///
    /// Scalars `a` [0,5] and `b` [0,20] took words 1 and 2. At cycle 6 `a` has ended, but its
    /// freed word is too small for vector `v` [6,20] and words 3..=9 are one short, so first fit
    /// put `v` at 11..=18, past the end of a 10-word scratch (`budget` 10, 9 assignable words),
    /// and the build failed although at most 9 words (`b` and `v`) are ever live. The two-pass
    /// allocator puts `v` in the first 8-word slot (1..=8), `a` in a hole of that slot (word 1 is
    /// free until `v` is written), and `b` above it at 9.
    #[test]
    fn test_assign_fits_when_liveness_fits_despite_first_fit_fragmentation() {
        let a = VReg::scalar(1);
        let b = VReg::scalar(2);
        let v = VReg::vector(3);
        let def = |id: usize, cycle: i32, dest: VReg| {
            let (engine, opcode) =
                if dest.is_vector() { (Engine::Valu, Opcode::Vbroadcast) } else { (Engine::Load, Opcode::Const) };
            let mut op = SsaOp::new(id, engine, opcode, Some(dest), vec![Operand::Imm(id as i64)]);
            op.cycle = cycle;
            op
        };
        let read = |id: usize, cycle: i32, src: VReg| {
            let opcode = if src.is_vector() { Opcode::Vstore } else { Opcode::Store };
            let mut op =
                SsaOp::new(id, Engine::Store, opcode, None, vec![Operand::Imm(100 + id as i64), Operand::VReg(src)]);
            op.cycle = cycle;
            op
        };
        let ops = vec![def(0, 0, a), def(1, 0, b), read(2, 5, a), def(3, 6, v), read(4, 20, b), read(5, 20, v)];
        let config = AddressAssignConfig { budget: 10, ..Default::default() };
        let result = assign_addresses(&ops, &config).unwrap();
        assert_eq!(result.pool_peaks.as_ref().unwrap().words, 9, "b and v are live together: 9 words");
        assert_eq!(result.pool_peaks.as_ref().unwrap().split_words(), 10);
        assert!(
            !result.budget_exceeded,
            "liveness (9 words) fits the 9 assignable words, but addresses {:?} reach {}",
            result.vreg_to_addr, result.max_addr
        );
        assert_eq!(result.max_addr, 9);
        assert_eq!(result.vreg_to_addr[&v], 1);
        assert_eq!(result.vreg_to_addr[&a], 1, "a fits in a hole of v's slot before v is written");
        assert_eq!(result.vreg_to_addr[&b], 9);
        let iv = sorted_intervals(&[(a, 0, 5), (b, 0, 20), (v, 6, 20)]);
        assert_no_span_conflicts(&iv, &result.vreg_to_addr);
        assert!(verify_no_address_conflicts(&result.live_intervals, &result.vreg_to_addr).is_empty());
    }

    /// Known limit 1: the two-pass allocator is not guaranteed to fit whenever
    /// `max_t (8 v(t) + s(t))` fits; the failure is temporal, not spatial.
    ///
    /// Two vector slots and no spare word (16-word scratch, `start_addr` 0). `V1` [0,1] and `V2`
    /// [0,10] take slots A and B; `V3` [12,20] can take either. Taking the lowest free slot (A)
    /// leaves no word free over scalar `D`'s span [2,20] (A is busy from 12, B until 10), so `D`
    /// goes to word 16, beyond the scratch, although at most 16 words are ever live (`V1` and
    /// `V2` at cycle 0, 9 from cycle 2 on) and a layout exists (`V3` in B, `D` in A). Taking the
    /// slot freed most recently (B, freed at 10 rather than 1) keeps A's long free stretch for
    /// `D` and fits.
    #[test]
    fn test_two_pass_temporal_counterexample_most_recently_freed_slot() {
        let (v1, v2, v3, d) = (VReg::vector(1), VReg::vector(2), VReg::vector(3), VReg::scalar(4));
        let iv = sorted_intervals(&[(v1, 0, 1), (v2, 0, 10), (d, 2, 20), (v3, 12, 20)]);
        let config = AddressAssignConfig { budget: 16, start_addr: 0, ..Default::default() };
        let peaks = peaks_of(&iv, &config);
        assert_eq!((peaks.vectors, peaks.scalars, peaks.words), (2, 1, 16));

        let lowest = assign_two_pass(&iv, &config, SlotChoice::Lowest);
        assert_no_span_conflicts(&iv, &lowest);
        assert_eq!(lowest[&v3], lowest[&v1], "lowest free slot puts V3 back in V1's slot");
        assert_eq!(top_addr(&lowest), 17, "and D no longer fits in 16 words");

        let recent = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_no_span_conflicts(&iv, &recent);
        assert_eq!(recent[&v3], recent[&v2], "V3 takes the slot freed most recently");
        assert_eq!(recent[&d], recent[&v1], "D lives in V1's slot after V1 ends");
        assert_eq!(top_addr(&recent), 16);
    }

    /// Known limit 2: the most-recently-freed rule does not always fit either. Smallest case
    /// found by random search (5 values, 17-word scratch, `start_addr` 0), in closed-interval
    /// terms `(size, first cycle, last cycle)`: scalar (1,6), vectors (4,5), (5,11), scalar
    /// (6,7), vector (7,10). At most 17 words are live at once and a layout exists (vectors at
    /// 1, 9, 0; scalars at 0, 8: it places a vector off the 8-word grid), but start order with
    /// aligned slots needs an 18th word. The cycles here are those triples with the end raised
    /// by one, since `[s, e+1]` in the allocator's model conflicts exactly when closed `[s, e]`
    /// intervals share a cycle.
    #[test]
    fn test_two_pass_known_limit_smallest_random_counterexample() {
        let (s1, s2) = (VReg::scalar(1), VReg::scalar(2));
        let (va, vb, vc) = (VReg::vector(3), VReg::vector(4), VReg::vector(5));
        let iv = sorted_intervals(&[(s1, 1, 7), (va, 4, 6), (vb, 5, 12), (s2, 6, 8), (vc, 7, 11)]);
        let config = AddressAssignConfig { budget: 17, start_addr: 0, ..Default::default() };
        let peaks = peaks_of(&iv, &config);
        assert_eq!(peaks.words, 17, "live words fit the 17-word scratch");
        // The layout found by CP-SAT, checked under the allocator's own conflict rule.
        let exact: HashMap<VReg, i64> = [(s1, 0), (va, 1), (vb, 9), (s2, 8), (vc, 0)].into_iter().collect();
        assert_no_span_conflicts(&iv, &exact);
        assert!(top_addr(&exact) <= 17);
        for choice in [SlotChoice::Lowest, SlotChoice::MostRecentlyFreed] {
            let addrs = assign_two_pass(&iv, &config, choice);
            assert_no_span_conflicts(&iv, &addrs);
            assert_eq!(top_addr(&addrs), 18, "{:?}: two-pass needs one word more than exists", choice);
            assert!(top_addr(&addrs) as usize <= peaks.split_words(), "the guarantee still holds");
        }
    }

    /// Two values written in the same cycle never share a word, whatever their sizes: a scalar
    /// written in cycle C must not land in a word a vector is written to in cycle C, even when
    /// the vector's slot is otherwise free there (the rule the one-pass allocator kept with its
    /// per-cycle `addrs_written_this_cycle` set, carried by `interval_span`).
    #[test]
    fn test_two_pass_same_cycle_writers_across_passes() {
        // Vector V [5,9]; scalar S also written at 5 (dead: [5,6]).
        // Scalar P [0,5] is read at 5, so a value written at 5 may reuse its word.
        let (v, s, p) = (VReg::vector(1), VReg::scalar(2), VReg::scalar(3));
        let iv = sorted_intervals(&[(p, 0, 5), (v, 5, 9), (s, 5, 6)]);
        let config = AddressAssignConfig { budget: 64, start_addr: 1, ..Default::default() };
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_no_span_conflicts(&iv, &addrs);
        let (va, sa) = (addrs[&v], addrs[&s]);
        assert!(sa < va || sa >= va + 8, "S (written at 5) landed in V's words (written at 5)");
        assert!(addrs[&p] >= va && addrs[&p] < va + 8, "P (read at 5) may sit in V's slot");
    }

    /// Point intervals: a value defined and read in cycle C holds its word for all of C, so a
    /// value read at C or written at C may not share it; one written at C+1 may.
    #[test]
    fn test_two_pass_point_intervals() {
        let (pt, before, after, next) = (VReg::scalar(1), VReg::scalar(2), VReg::scalar(3), VReg::scalar(4));
        let iv = sorted_intervals(&[(before, 0, 3), (pt, 3, 3), (after, 3, 8), (next, 4, 8)]);
        let config = AddressAssignConfig { budget: 64, start_addr: 1, ..Default::default() };
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_no_span_conflicts(&iv, &addrs);
        assert_ne!(addrs[&pt], addrs[&before]);
        assert_ne!(addrs[&pt], addrs[&after]);
        // `before` is read at 3 and `after` written at 3: same-cycle reuse is allowed.
        assert_eq!(addrs[&after], addrs[&before]);
        assert_eq!(addrs[&next], addrs[&pt], "the point's word is free again at cycle 4");
    }

    /// Fixed VRegs keep their addresses, and no other value is placed on their words in either
    /// pass, even when a fixed word lies where the pools would otherwise go.
    #[test]
    fn test_two_pass_avoids_fixed_ranges() {
        let fixed = VReg::scalar(100);
        let mut list = vec![(fixed, 0, 1)];
        for k in 0..4u32 {
            list.push((VReg::vector(k + 1), 0, 10));
            list.push((VReg::scalar(k + 10), 0, 10));
            list.push((VReg::scalar(k + 20), 2, 10));
        }
        let iv = sorted_intervals(&list);
        let mut config = AddressAssignConfig { budget: 128, start_addr: 1, ..Default::default() };
        config.fixed_vregs.insert(fixed, 12);
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_eq!(addrs[&fixed], 12);
        for (v, _) in &iv {
            if *v != fixed {
                let a = addrs[v];
                assert!(12 < a || a + (v.size() as i64) <= 12, "{:?} at {} covers fixed word 12", v, a);
            }
        }
        assert_no_span_conflicts(&iv, &addrs);
    }

    /// Random interval sets mixing 1- and 8-word values, point intervals included: the two-pass
    /// allocator never gives conflicting values a shared word, uses exactly `max_v` vector
    /// slots, and uses at most `8 * max_v + max_s` words and at least `max_t (8 v(t) + s(t))`.
    #[test]
    fn test_two_pass_random_intervals_bounds() {
        let mut seed: u64 = 0x2545_F491_4F6C_DD1D;
        let mut rnd = |n: u64| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 33) % n
        };
        for _case in 0..300 {
            let n = 5 + rnd(60) as u32;
            let mut list = Vec::new();
            for id in 0..n {
                let start = rnd(40) as i32;
                let end = start + rnd(12) as i32;
                let vreg = if rnd(3) == 0 { VReg::vector(id) } else { VReg::scalar(id) };
                list.push((vreg, start, end));
            }
            let iv = sorted_intervals(&list);
            let config = AddressAssignConfig { budget: 100_000, start_addr: 1, ..Default::default() };
            let peaks = peaks_of(&iv, &config);
            for choice in [SlotChoice::Lowest, SlotChoice::MostRecentlyFreed] {
                let addrs = assign_two_pass(&iv, &config, choice);
                assert_no_span_conflicts(&iv, &addrs);
                let used = (top_addr(&addrs) - config.start_addr) as usize;
                assert!(used <= peaks.split_words(), "{} words > 8*{} + {}", used, peaks.vectors, peaks.scalars);
                assert!(used >= peaks.words, "{} words < exact peak {}: the peak is wrong", used, peaks.words);
                let vector_top = iv
                    .iter()
                    .filter(|(v, _)| v.is_vector())
                    .map(|(v, _)| addrs[v] + VLEN as i64)
                    .max()
                    .unwrap_or(config.start_addr);
                assert_eq!((vector_top - config.start_addr) as usize, VLEN * peaks.vectors);
            }
        }
    }

    /// A VALU op shifted to 8 ALU ops writes its last lanes in the cycle its interval ends.
    /// Another value written in that cycle must not share its words: two writers in one cycle.
    /// `A` (lanes at 22 and 23, never read: interval [22,23]) and `B` (lanes at 23 and 24:
    /// [23,24]) both write at 23. The interval alone ends at a "last access" of 23, which reads
    /// as read-then-write reuse, and the one-pass allocator (and `interval_span` alone) gave
    /// them the same block; `verify_no_same_cycle_scratch_write_conflict` then rejected the
    /// kernel (BUGS.md, "Same-cycle scratch write conflict (shifted VALU adjacent intervals)").
    #[test]
    fn test_shifted_dest_last_lane_write_blocks_same_cycle_writer() {
        let (a, b) = (VReg::vector(1), VReg::vector(2));
        let shifted_op = |id: usize, cycle: i32, dest: VReg| {
            let mut op = SsaOp::new(id, Engine::Valu, Opcode::Add, Some(dest), vec![Operand::Imm(1), Operand::Imm(2)]);
            op.cycle = cycle;
            op
        };
        let ops = vec![shifted_op(0, 22, a), shifted_op(1, 23, b)];
        let mut config = AddressAssignConfig::default();
        config.shifted_alu_cycles.insert(0, vec![22, 22, 22, 22, 23, 23, 23, 23]);
        config.shifted_alu_cycles.insert(1, vec![23, 23, 23, 23, 24, 24, 24, 24]);
        let result = assign_addresses(&ops, &config).unwrap();
        assert_eq!(result.live_intervals[&a], LiveInterval::new(22, 23));
        assert_eq!(result.live_intervals[&b], LiveInterval::new(23, 24));
        let (aa, ba) = (result.vreg_to_addr[&a], result.vreg_to_addr[&b]);
        assert!(
            aa + 8 <= ba || ba + 8 <= aa,
            "A (lanes written at 23) at {} and B (written at 23) at {} share words",
            aa,
            ba
        );
        assert_eq!(result.pool_peaks.as_ref().unwrap().vectors, 2);
    }

    /// Words skipped while stepping vector slots over a fixed range stay usable by scalars.
    /// Fixed word 4 pushes the only vector slot to 5..=12; a scalar live at the same time must
    /// take one of words 1..=3, not 13 (beyond a 13-word scratch).
    #[test]
    fn test_two_pass_scalars_use_words_skipped_around_fixed_ranges() {
        let (fixed, v, s) = (VReg::scalar(100), VReg::vector(1), VReg::scalar(2));
        let iv = sorted_intervals(&[(fixed, 0, 10), (v, 0, 10), (s, 0, 10)]);
        let mut config = AddressAssignConfig { budget: 13, start_addr: 1, ..Default::default() };
        config.fixed_vregs.insert(fixed, 4);
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_eq!(addrs[&v], 5);
        assert_eq!(addrs[&s], 1);
        assert_no_span_conflicts(&iv, &addrs);
        assert_eq!(movable_words_used(&addrs, &config), 11, "words 1..=12 except fixed 4");
    }

    /// Pool peaks at read/write boundaries: a value read at C and one written at C do not
    /// overlap; two point intervals at the same cycle do.
    #[test]
    fn test_pool_peaks_at_cycle_boundaries() {
        let config = AddressAssignConfig::default();
        let (v1, v2) = (VReg::vector(1), VReg::vector(2));
        let handoff = sorted_intervals(&[(v1, 0, 5), (v2, 5, 9)]);
        assert_eq!(peaks_of(&handoff, &config).words, 8, "read at 5, then written at 5");
        let points = sorted_intervals(&[(v1, 11, 11), (v2, 11, 11)]);
        assert_eq!(peaks_of(&points, &config).words, 16, "both defined and read at 11");
        let point_then_write = sorted_intervals(&[(v1, 11, 11), (v2, 11, 14)]);
        assert_eq!(peaks_of(&point_then_write, &config).words, 16);
    }

    /// The footprint excludes fixed VRegs: a fixed word far above the allocated values is not
    /// counted as words used (nor as fragmentation).
    #[test]
    fn test_words_used_excludes_fixed_vregs() {
        let (fixed, s) = (VReg::scalar(100), VReg::scalar(1));
        let iv = sorted_intervals(&[(fixed, 0, 3), (s, 0, 3)]);
        let mut config = AddressAssignConfig::default();
        config.fixed_vregs.insert(fixed, 500);
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_eq!(addrs[&s], 1);
        assert_eq!(movable_words_used(&addrs, &config), 1);
        let empty: HashMap<VReg, i64> = [(fixed, 500)].into_iter().collect();
        assert_eq!(movable_words_used(&empty, &config), 0, "nothing placed: 0 words");
    }

    #[test]
    fn dead_vector_aliases_do_not_consume_scratch() {
        let mut config = AddressAssignConfig::default();
        config.budget = VLEN;
        let live = VReg::scalar(10);
        let mut op = SsaOp::new(0, Engine::Load, Opcode::Const, Some(live), vec![Operand::Imm(1)]);
        op.cycle = 0;
        for n in 0..2 {
            let group = VReg::vector(100 + n);
            let lanes = (0..VLEN as u32).map(|i| VReg::scalar(200 + n * VLEN as u32 + i)).collect();
            config.vector_group_lanes.insert(group, lanes);
        }
        let result = assign_addresses(&[op], &config).unwrap();
        assert_eq!(result.peak_live, 1);
        assert!(!result.budget_exceeded);
        assert_eq!(result.vreg_to_addr.len(), 1);
        assert!(result.vreg_to_addr.contains_key(&live));
    }

    /// A fixed vector group's lanes get addresses too (base + i), but they are not placed
    /// values: an allocation where everything is fixed uses 0 words.
    #[test]
    fn test_words_used_ignores_lanes_of_fixed_group() {
        let group = VReg::vector(100);
        let lanes: Vec<VReg> = (0..VLEN as u32).map(|i| VReg::scalar(i + 1)).collect();
        let mut ops: Vec<SsaOp> = lanes
            .iter()
            .enumerate()
            .map(|(i, &lane)| {
                let mut op = SsaOp::new(i, Engine::Load, Opcode::Const, Some(lane), vec![Operand::Imm(i as i64)]);
                op.cycle = 0;
                op
            })
            .collect();
        let mut store =
            SsaOp::new(VLEN, Engine::Store, Opcode::Vstore, None, vec![Operand::Imm(64), Operand::VReg(group)]);
        store.cycle = 2;
        ops.push(store);
        let mut config = AddressAssignConfig::default();
        config.fixed_vregs.insert(group, 500);
        config.vector_group_lanes.insert(group, lanes.clone());
        let result = assign_addresses(&ops, &config).unwrap();
        assert_eq!(result.vreg_to_addr[&lanes[3]], 503);
        assert_eq!(result.words_used, 0, "only the fixed group and its lanes are placed");
    }

    /// Review of #76 (CodeRabbit, second pass): a write group whose last use is a select in the
    /// multiply_add form, which reads its sources at cycle + 1 (`use_cycles`). The group's
    /// interval must reach that read; before, the group pass took the select's raw cycle, the
    /// interval ended at `c` and the A4 check panicked on the `c + 1` read.
    #[test]
    fn test_write_group_read_by_multiply_add_select_reaches_cycle_plus_one() {
        let group = VReg::vector(100);
        let lanes: Vec<VReg> = (0..VLEN as u32).map(|i| VReg::scalar(i + 1)).collect();
        let (cond, other, out) = (VReg::vector(200), VReg::vector(300), VReg::vector(400));
        let mut ops: Vec<SsaOp> = lanes
            .iter()
            .enumerate()
            .map(|(i, &lane)| {
                let mut op = SsaOp::new(i, Engine::Load, Opcode::Const, Some(lane), vec![Operand::Imm(i as i64)]);
                op.cycle = 0;
                op
            })
            .collect();
        for (k, v) in [cond, other].into_iter().enumerate() {
            let mut op = SsaOp::new(10 + k, Engine::Valu, Opcode::Vbroadcast, Some(v), vec![Operand::VReg(lanes[0])]);
            op.cycle = 1;
            ops.push(op);
        }
        let mut select = SsaOp::new(
            20,
            Engine::Valu,
            Opcode::SelectChoice,
            Some(out),
            vec![Operand::VReg(cond), Operand::VReg(group), Operand::VReg(other)],
        );
        select.cycle = 4;
        ops.push(select);
        let mut store = SsaOp::new(21, Engine::Store, Opcode::Vstore, None, vec![Operand::Imm(64), Operand::VReg(out)]);
        store.cycle = 6;
        ops.push(store);
        let mut config = AddressAssignConfig::default();
        config.vector_group_lanes.insert(group, lanes.clone());
        config.select_fma_ops.insert(20);
        let intervals = compute_live_intervals(&config, &ops).unwrap();
        assert_eq!(intervals[&group].end, 5, "the group is read by the multiply_add at cycle 4 + 1");
    }

    /// Overlapping fixed ranges (a fixed group and its fixed lanes) are subtracted once.
    #[test]
    fn test_words_used_counts_overlapping_fixed_ranges_once() {
        let group = VReg::vector(100);
        let lane = VReg::scalar(101);
        let s = VReg::scalar(1);
        let mut config = AddressAssignConfig::default();
        config.fixed_vregs.insert(group, 1);
        config.fixed_vregs.insert(lane, 2);
        // A placed value at 9 (just above the fixed block 1..=8): 9 words up to it, 8 fixed.
        let addrs: HashMap<VReg, i64> = [(group, 1), (lane, 2), (s, 9)].into_iter().collect();
        assert_eq!(movable_words_used(&addrs, &config), 1);
    }

    // ------------------------------------------------------------------------
    // Shared counterexamples: verification/allocation_counterexamples.json
    // (docs/ALLOCATION_CONJECTURES.md). Rows are [start, end, size, count] over closed steps;
    // "abstract" values conflict when they share a step, which is allocator interval
    // [start, end + 1]; "real" rows are allocator intervals already. budget = words
    // 0..budget-1 (start_addr 0, so our 8-word slots are 8-aligned).
    // ------------------------------------------------------------------------

    /// `(budget, spans)` of one counterexample entry, or `None` if it has sizes other than 1
    /// and VLEN (the file also covers {1, 2} and {2, 3}, which our allocator never sees).
    fn counterexample_spans(entry: &serde_json::Value) -> Option<(usize, Vec<(VReg, (i64, i64))>)> {
        let budget = entry["budget"].as_u64().unwrap() as usize;
        let real = entry.get("semantics").and_then(|s| s.as_str()) == Some("real");
        let mut list: Vec<(VReg, i32, i32)> = Vec::new();
        let mut id = 0u32;
        for row in entry["values"].as_array().unwrap() {
            let r: Vec<i64> = row.as_array().unwrap().iter().map(|x| x.as_i64().unwrap()).collect();
            let (start, end, size, count) = (r[0] as i32, r[1] as i32, r[2] as usize, r[3]);
            if size != 1 && size != VLEN {
                return None;
            }
            for _ in 0..count {
                id += 1;
                let vreg = if size == VLEN { VReg::vector(id) } else { VReg::scalar(id) };
                list.push((vreg, start, if real { end } else { end + 1 }));
            }
        }
        Some((budget, sorted_intervals(&list)))
    }

    fn counterexamples() -> serde_json::Value {
        serde_json::from_str(include_str!("../../verification/allocation_counterexamples.json"))
            .expect("verification/allocation_counterexamples.json parses")
    }

    /// C1 is false: each counterexample passes the per-cycle word check, has no layout (proved
    /// in the proofs PR), and is rejected by the pool condition `8*max_v + max_s <= budget`
    /// (which the two-pass allocator meets whenever it holds, so it must fail here); our
    /// allocator cannot fit it either.
    #[test]
    fn test_c1_counterexamples_pass_words_fail_pools() {
        let file = counterexamples();
        let mut checked = 0;
        for entry in file["c1_counterexamples"].as_array().unwrap() {
            let name = entry["name"].as_str().unwrap();
            let Some((budget, iv)) = counterexample_spans(entry) else { continue };
            let config = AddressAssignConfig { budget, start_addr: 0, ..Default::default() };
            let peaks = peaks_of(&iv, &config);
            assert!(peaks.words <= budget, "{}: per-cycle peak {} > {}", name, peaks.words, budget);
            assert!(peaks.split_words() > budget, "{}: pools accepts ({:?})", name, peaks);
            let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
            assert_no_span_conflicts(&iv, &addrs);
            assert!(top_addr(&addrs) as usize > budget, "{}: fits, but no layout should exist", name);
            checked += 1;
        }
        assert!(checked >= 3, "expected the {{1, 8}} counterexamples, checked {}", checked);
    }

    /// The greedy-allocator failures of the proofs PR, run through the two-pass allocator:
    /// it never needs more than `8*max_v + max_s` words, so wherever that fits the budget it
    /// places them (several of these defeat one-pass first fit).
    #[test]
    fn test_greedy_failure_cases_fit_two_pass_when_pools_fit() {
        let file = counterexamples();
        for entry in file["greedy_failures"].as_array().unwrap() {
            let Some((budget, iv)) = counterexample_spans(entry) else { continue };
            let config = AddressAssignConfig { budget, start_addr: 0, ..Default::default() };
            let peaks = peaks_of(&iv, &config);
            let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
            assert_no_span_conflicts(&iv, &addrs);
            let used = top_addr(&addrs) as usize;
            assert!(
                used <= peaks.split_words(),
                "{:?}: {} > split {}",
                entry["demonstrates"],
                used,
                peaks.split_words()
            );
            if peaks.split_words() <= budget {
                assert!(used <= budget, "{:?}: pools fit but allocation does not", entry["demonstrates"]);
            }
        }
    }

    /// Finding 4 of docs/ALLOCATION_CONJECTURES.md (the one-pass scan stopped expiring at the
    /// first entry it could not free, so a point interval at the heap head kept later-ending
    /// words busy) does not apply to the two-pass allocator: its expiry condition is the same
    /// for every entry (`span end < start`), so a min-heap pops exactly the expired ones. The
    /// doc's two-word example, one-word intervals [0,0], [0,1], [1,1], [1,2], fits in 2 words.
    #[test]
    fn test_two_pass_expiry_is_not_blocked_by_point_interval_at_heap_head() {
        let s: Vec<VReg> = (1..=4).map(VReg::scalar).collect();
        let iv = sorted_intervals(&[(s[0], 0, 0), (s[1], 0, 1), (s[2], 1, 1), (s[3], 1, 2)]);
        let config = AddressAssignConfig { budget: 2, start_addr: 0, ..Default::default() };
        let addrs = assign_two_pass(&iv, &config, SlotChoice::MostRecentlyFreed);
        assert_no_span_conflicts(&iv, &addrs);
        assert_eq!(top_addr(&addrs), 2);
    }

    /// `compute_peak_liveness` uses the allocator's rule: a point interval `[3,3]` and a value
    /// written at 3 are both live at 3 (the old sweep expired the point first: 8, not 16).
    #[test]
    fn test_peak_liveness_counts_point_interval_with_same_cycle_writer() {
        let (pt, w) = (VReg::vector(1), VReg::vector(2));
        let intervals: HashMap<VReg, LiveInterval> =
            [(pt, LiveInterval::new(3, 3)), (w, LiveInterval::new(3, 5))].into_iter().collect();
        assert_eq!(compute_peak_liveness(&intervals), 16);
        // Same-cycle reuse after a read still counts once.
        let handoff: HashMap<VReg, LiveInterval> =
            [(pt, LiveInterval::new(0, 3)), (w, LiveInterval::new(3, 5))].into_iter().collect();
        assert_eq!(compute_peak_liveness(&handoff), 8);
    }
}
