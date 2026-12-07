//! Per-constant choice of a lane-uniform constant vector, as CP-SAT alternatives.
//!
//! `--transform vector-constants-choice` (PR 1) offers, on each `vbroadcast` of a small
//! constant, a second way to produce the same vector (`SsaOp::vector_const_alternatives`):
//! `Ones` (`z == z`, no operand) or `Derive` (one VALU op on other constant vectors, named by
//! value). Every alternative is one VALU op at the op's issue cycle, so the engine use is the
//! same; what differs is what the op waits for and what it keeps live:
//!
//! * `Broadcast` reads the scalar root (a ConstChoice): issue >= root visible, the root is
//!   live until the read.
//! * `Ones` reads nothing a model op produces (the reserved zero register).
//! * `Derive` reads the vectors of its operand values: issue >= each operand's visible, each
//!   operand is live until the read.
//!
//! A scalar root whose every reader is an offering broadcast is needed only when one of them
//! takes `Broadcast` (or an ALU-derived ConstChoice alternative that names it is chosen). Such
//! a root is optional: its ConstChoice encodings sum to its presence literal instead of 1 and
//! its scratch interval is optional. With every root present and every site on `Broadcast`
//! the model is today's model, so the greedy schedule (which never takes an alternative) is a
//! complete hint; with the alternatives taken and the roots absent it contains the schedules
//! of the program `--transform vector-constants` writes (every derivation of that rule is an
//! alternative here when its operands are broadcast in the program).
//!
//! The choice is resolved after the solve by [`apply_resolution`]: each site that took its alternative
//! is rewritten to that op and absent roots are removed, so address assignment, lowering, the
//! scheduler JSON and the dataflow replay see an ordinary SSA program.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use crate::types::{Opcode, Operand, SsaOp, VReg, VecConstEncoding};

#[cfg(feature = "cpsat")]
use super::op_times::OpTimes;
#[cfg(feature = "cpsat")]
use cp_sat::builder::{BoolVar, CpModelBuilder, LinearExpr};

const WORD: i64 = 1 << 32;

fn word(v: i64) -> i64 {
    v.rem_euclid(WORD)
}

/// What the offered alternative of a site reads.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum AltOperands {
    /// `z == z`: nothing a model op produces
    Ones,
    /// One VALU op whose operands are the results of these ops (indices into `ops`)
    Derive { opcode: Opcode, operands: Vec<usize> },
}

/// One offering broadcast.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Site {
    /// Index of the vbroadcast
    pub(crate) idx: usize,
    /// Index of the op defining its scalar operand
    pub(crate) root: usize,
    /// The offered alternative
    pub(crate) alt: AltOperands,
}

/// The sites of a program and the roots that may be absent.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct Plan {
    /// Offering broadcasts, in op order
    pub(crate) sites: Vec<Site>,
    /// Root index -> positions in `sites` of the broadcasts that read it. Only ConstChoice
    /// roots whose every reader is one of these sites.
    pub(crate) optional_roots: BTreeMap<usize, Vec<usize>>,
}

impl Plan {
    /// Find the sites and the optional roots.
    ///
    /// # Arguments
    /// * `ops` - SSA ops of the model
    /// * `vector_group_lanes` - Vector-group aliases (a root that is a lane of a group is never
    ///   optional)
    /// * `whole_kernel` - False for a section or window model: no site is offered there (an
    ///   operand or reader may live in another section)
    /// * `roots_optional` - False unless ConstChoices are optimised (`--const-choice optimize`):
    ///   a forced encoding has no literal to tie to a presence
    ///
    /// # Returns
    /// The plan; empty when no op offers an alternative.
    pub(crate) fn find(
        ops: &[SsaOp],
        vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
        whole_kernel: bool,
        roots_optional: bool,
    ) -> Result<Plan, String> {
        if !whole_kernel || ops.iter().all(|op| op.vector_const_alternatives.is_none()) {
            return Ok(Plan::default());
        }
        let empty = HashMap::new();
        let certified = crate::kernel_builder::transform::vector_constants::broadcast_literals(
            ops,
            vector_group_lanes.unwrap_or(&empty),
            true,
        );
        // The ordinary scratch model includes a donor only if the original graph
        // already reads it. A dead equal broadcast can survive with DCE disabled.
        let read: HashSet<_> = ops.iter().flat_map(SsaOp::reads).collect();
        let mut vector_of = BTreeMap::new();
        for (&idx, &(_, value)) in &certified {
            if ops[idx].dest.is_some_and(|v| read.contains(&v)) {
                vector_of.entry(value).or_insert(idx);
            }
        }
        let mut sites = Vec::new();
        for (i, op) in ops.iter().enumerate() {
            let Some(alts) = &op.vector_const_alternatives else { continue };
            if op.opcode != Opcode::Vbroadcast || alts.len() != 2 || alts[0] != VecConstEncoding::Broadcast {
                return Err(format!(
                    "op {}: vector-constant alternatives must be [Broadcast, alternative] on a vbroadcast, got {:?} on {:?}",
                    op.id, alts, op.opcode
                ));
            }
            let Some(&(root, value)) = certified.get(&i) else { continue };
            if crate::kernel_builder::transform::vector_constants::encoding_of(value).as_ref() != Some(&alts[1]) {
                continue;
            }
            let alt = match &alts[1] {
                VecConstEncoding::Ones => AltOperands::Ones,
                VecConstEncoding::Derive { opcode, operands } => {
                    let found: Option<Vec<usize>> =
                        operands.iter().map(|v| vector_of.get(&word(*v)).copied()).collect();
                    match found {
                        Some(operands) if !operands.contains(&i) => AltOperands::Derive { opcode: *opcode, operands },
                        // An operand is not broadcast here (dead code elimination removed it):
                        // the alternative is off.
                        _ => continue,
                    }
                }
                VecConstEncoding::Broadcast => {
                    return Err(format!("op {}: Broadcast offered as the alternative", op.id));
                }
            };
            sites.push(Site { idx: i, root, alt });
        }
        // Roots read only by sites.
        let lanes: HashSet<VReg> = vector_group_lanes
            .map(|g| g.iter().flat_map(|(k, l)| std::iter::once(*k).chain(l.iter().copied())).collect())
            .unwrap_or_default();
        let mut readers: HashMap<VReg, Vec<usize>> = HashMap::new();
        for (i, op) in ops.iter().enumerate() {
            for v in op.reads().chain(op.keep_live.iter().flatten().copied()).chain(op.delta_vreg) {
                readers.entry(v).or_default().push(i);
            }
        }
        let site_pos: HashMap<usize, usize> = sites.iter().enumerate().map(|(p, s)| (s.idx, p)).collect();
        let mut optional_roots: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
        let roots: BTreeSet<usize> =
            if roots_optional { sites.iter().map(|s| s.root).collect() } else { BTreeSet::new() };
        // Deleting a root cannot discard an independent issue requirement
        // or a materialized external value. Real scalar reads by the
        // offering broadcast are the only ordinary edges removed with it.
        let broadcast_edges: HashSet<_> = sites.iter().map(|site| (ops[site.idx].id, ops[site.root].id)).collect();
        let protected: HashSet<_> = ops
            .iter()
            .flat_map(|reader| {
                reader
                    .dep_ids
                    .iter()
                    .filter(|id| !broadcast_edges.contains(&(reader.id, **id)))
                    .chain(&reader.fma_only_deps)
                    .chain(&reader.vselect_only_deps)
                    .chain(reader.mem_deps.iter().map(|(id, _)| id))
                    .copied()
            })
            .collect();
        for root in roots {
            let op = &ops[root];
            let Some(dest) = op.dest else { continue };
            if op.opcode != Opcode::ConstChoice
                || op.keep_live.is_some()
                || lanes.contains(&dest)
                || op.live_out
                || !op.dep_ids.is_empty()
                || !op.mem_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || protected.contains(&op.id)
            {
                continue;
            }
            let rs = readers.get(&dest).map_or(&[] as &[usize], Vec::as_slice);
            let positions: Option<Vec<usize>> = rs.iter().map(|r| site_pos.get(r).copied()).collect();
            if let Some(positions) = positions.filter(|p| !p.is_empty() && p.iter().all(|&pos| sites[pos].root == root))
            {
                optional_roots.insert(root, positions);
            }
        }
        Ok(Plan { sites, optional_roots })
    }

    /// True when the RAW edge `dep_idx -> idx` is a site's read of its root, which only the
    /// `Broadcast` alternative makes ([`Plan::add_precedences`] adds it under that literal).
    pub(crate) fn is_root_edge(&self, idx: usize, dep_idx: usize) -> bool {
        self.sites.iter().any(|s| s.idx == idx && s.root == dep_idx)
    }

    /// The ops with the edges of every alternative removed from the sites (no RAW edge to the
    /// root, none to Derive operands): ASAP/ALAP and tightening computed on it give domains
    /// that contain every schedule of every alternative (fewer edges, wider domains).
    pub(crate) fn relaxed_ops(&self, ops: &[SsaOp]) -> Vec<SsaOp> {
        let mut out = ops.to_vec();
        for s in &self.sites {
            out[s.idx].dep_ids.remove(&ops[s.root].id);
        }
        out
    }
}

impl Plan {
    /// The model's (value, definer, readers, delta-only readers) list for the program the
    /// choice resolves to: values of absent roots dropped, a site that took its alternative no
    /// longer a reader of its root, a Derive site that took it a reader of its operands, and
    /// selected scalar ALU derivations readers of their optional roots.
    pub(crate) fn resolve_scratch_values(
        &self,
        ops: &[SsaOp],
        values: &[(VReg, usize, Vec<usize>, Vec<(usize, bool)>)],
        resolution: &Resolution,
        const_encodings: &HashMap<usize, crate::types::ConstChoiceEncoding>,
    ) -> Vec<(VReg, usize, Vec<usize>, Vec<(usize, bool)>)> {
        use crate::types::ConstChoiceEncoding;
        if resolution.is_empty() && self.optional_roots.is_empty() {
            return values.to_vec();
        }
        let mut scalar_readers: HashMap<usize, Vec<usize>> = HashMap::new();
        for (reader, op) in ops.iter().enumerate() {
            if let Some(ConstChoiceEncoding::AluDerive(info)) = const_encodings.get(&op.id) {
                scalar_readers.entry(info.left_op_id).or_default().push(reader);
                if info.right_op_id != info.left_op_id {
                    scalar_readers.entry(info.right_op_id).or_default().push(reader);
                }
            }
        }
        let taken = |s: &Site| resolution.alternative_taken.contains(&ops[s.idx].id);
        let mut out = Vec::with_capacity(values.len());
        for (vreg, def, readers, delta) in values {
            if resolution.absent_roots.contains(&ops[*def].id) {
                continue;
            }
            // (reader, reads in the resolved program) for every conditional read of this value
            let conditional: Vec<(usize, bool)> = self
                .sites
                .iter()
                .flat_map(|s| {
                    let root = (s.root == *def).then_some((s.idx, !taken(s)));
                    let operand = match &s.alt {
                        AltOperands::Derive { operands, .. } if operands.contains(def) => Some((s.idx, taken(s))),
                        _ => None,
                    };
                    root.into_iter().chain(operand)
                })
                .collect();
            let mut readers: Vec<usize> =
                readers.iter().copied().filter(|r| !conditional.iter().any(|(x, _)| x == r)).collect();
            readers.extend(conditional.iter().filter(|(_, on)| *on).map(|(r, _)| *r));
            if self.optional_roots.contains_key(def) {
                readers.extend(scalar_readers.get(&ops[*def].id).into_iter().flatten().copied());
            }
            readers.sort_unstable();
            readers.dedup();
            out.push((*vreg, *def, readers, delta.clone()));
        }
        out
    }
}

/// Literals of the choice.
#[cfg(feature = "cpsat")]
pub(crate) struct Vars {
    /// Per site (indexed like `Plan::sites`): true = the offered alternative, false = Broadcast
    pub(crate) alt: Vec<BoolVar>,
    /// Presence of each optional root, by root index
    pub(crate) present: BTreeMap<usize, BoolVar>,
}

#[cfg(feature = "cpsat")]
impl Vars {
    /// Presence literal of `root` when it is optional.
    pub(crate) fn presence(&self, root: usize) -> Option<BoolVar> {
        self.present.get(&root).copied()
    }
}

#[cfg(feature = "cpsat")]
impl Plan {
    /// Create the literals (after every other per-op variable, so a model without sites has
    /// the same variables in the same order as before).
    pub(crate) fn create_vars(&self, model: &mut CpModelBuilder) -> Vars {
        let alt = self.sites.iter().map(|s| model.new_bool_var_with_name(format!("vc_alt_{}", s.idx))).collect();
        let present = self
            .optional_roots
            .keys()
            .map(|&r| (r, model.new_bool_var_with_name(format!("vc_root_present_{}", r))))
            .collect();
        Vars { alt, present }
    }

    /// Precedences of each alternative, enforced by its literal: `Broadcast` waits for the
    /// root, `Derive` for each operand vector. A site taking `Broadcast` needs its root.
    pub(crate) fn add_precedences(&self, model: &mut CpModelBuilder, times: &[OpTimes], vars: &Vars) {
        for (p, s) in self.sites.iter().enumerate() {
            let alt = vars.alt[p];
            let c = model.add_ge(times[s.idx].issue(), times[s.root].visible());
            model.only_enforce_if(c, [!alt]);
            model.set_constraint_name(c, &format!("vc_prec_root_{}_{}", s.idx, s.root));
            if let AltOperands::Derive { operands, .. } = &s.alt {
                for &o in operands {
                    let c = model.add_ge(times[s.idx].issue(), times[o].visible());
                    model.only_enforce_if(c, [alt]);
                    model.set_constraint_name(c, &format!("vc_prec_derive_{}_{}", s.idx, o));
                }
            }
        }
    }

    /// Presence of each optional root: present iff a site reading it takes `Broadcast` or one
    /// of `other_needs` (ALU-derived ConstChoice alternatives naming its value) is true.
    pub(crate) fn add_presence(
        &self,
        model: &mut CpModelBuilder,
        vars: &Vars,
        other_needs: &BTreeMap<usize, Vec<(usize, BoolVar)>>,
    ) {
        for (&root, positions) in &self.optional_roots {
            let present = vars.present[&root];
            let mut needs: Vec<LinearExpr> = Vec::new();
            for &p in positions {
                // present >= !alt
                let c = model.add_ge(LinearExpr::from(present) + LinearExpr::from(vars.alt[p]), 1);
                model.set_constraint_name(c, &format!("vc_root_needed_{}_{}", root, self.sites[p].idx));
                needs.push(LinearExpr::from(1) - LinearExpr::from(vars.alt[p]));
            }
            for (k, &(_, need)) in other_needs.get(&root).into_iter().flatten().enumerate() {
                let c = model.add_implication(need, present);
                model.set_constraint_name(c, &format!("vc_root_needed_{}_alu_{}", root, k));
                needs.push(LinearExpr::from(need));
            }
            // present <= sum of needs: an unread root is not emitted.
            let sum = needs.into_iter().fold(LinearExpr::default(), |a, b| a + b);
            let c = model.add_le(LinearExpr::from(present), sum);
            model.set_constraint_name(c, &format!("vc_root_unneeded_{}", root));
        }
    }

    /// Reads that happen only under a literal: a site reads its root's result only on
    /// `Broadcast` (literal `!alt`), and a Derive site reads each operand's result only on its
    /// alternative (`alt`, a read that is not in the op's operands).
    ///
    /// # Returns
    /// (value, reader index) -> (literal under which the read happens, its value in the hint).
    pub(crate) fn conditional_reads(&self, ops: &[SsaOp], vars: &Vars) -> BTreeMap<(VReg, usize), (BoolVar, bool)> {
        let mut out = BTreeMap::new();
        for (p, s) in self.sites.iter().enumerate() {
            if let Some(d) = ops[s.root].dest {
                out.insert((d, s.idx), (!vars.alt[p], true));
            }
            if let AltOperands::Derive { operands, .. } = &s.alt {
                for &o in operands {
                    if let Some(d) = ops[o].dest {
                        out.insert((d, s.idx), (vars.alt[p], false));
                    }
                }
            }
        }
        out
    }

    /// Hint today's encoding: every site on `Broadcast`, every root present.
    pub(crate) fn add_hints(&self, model: &mut CpModelBuilder, vars: &Vars) {
        for &a in &vars.alt {
            model.add_hint(a, 0);
        }
        for &p in vars.present.values() {
            model.add_hint(p, 1);
        }
    }
}

/// The choice a solve made.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Resolution {
    /// Op ids of the sites that took their alternative
    pub alternative_taken: BTreeSet<usize>,
    /// Op ids of the roots that are absent
    pub absent_roots: BTreeSet<usize>,
}

impl Resolution {
    /// True when nothing changes.
    pub fn is_empty(&self) -> bool {
        self.alternative_taken.is_empty() && self.absent_roots.is_empty()
    }
}

/// Rewrite the program to the choice: each site that took its alternative becomes that op
/// (`z == z` or the derivation on the operand vectors), absent roots are removed, and every
/// op loses its offered alternatives. Cycles stay on the ops.
///
/// # Arguments
/// * `ops` - The solved ops (cycles assigned)
/// * `resolution` - The choice
/// * `zero` - The reserved zero VReg (required when a `Ones` alternative was taken)
///
/// # Returns
/// The ops of the resolved program, or an error when the resolution names an op that does
/// not offer what it took or an absent root that is still read.
#[cfg(test)]
fn resolve(ops: Vec<SsaOp>, resolution: &Resolution, zero: Option<VReg>) -> Result<Vec<SsaOp>, String> {
    resolve_program(&ops, resolution, zero, None)
}

fn resolve_program(
    ops: &[SsaOp],
    resolution: &Resolution,
    zero: Option<VReg>,
    lanes: Option<&HashMap<VReg, Vec<VReg>>>,
) -> Result<Vec<SsaOp>, String> {
    let taken_ones = Plan::find(ops, lanes, true, false)?
        .sites
        .iter()
        .any(|s| s.alt == AltOperands::Ones && resolution.alternative_taken.contains(&ops[s.idx].id));
    if taken_ones && zero.is_none() {
        return Err("a Ones alternative was taken but the program has no zero VReg".into());
    }
    let mut out = resolve_in_place(ops, resolution, zero, lanes)?;
    out.retain(|op| !resolution.absent_roots.contains(&op.id));
    Ok(out)
}

/// Apply a solve's resolution to a builder's program in place: resolve the ops (cycles
/// already assigned) and drop the absent roots' results from `vreg_def`. A no-op for an
/// empty resolution. Every caller of a whole-kernel solve runs this before address assignment.
pub fn apply_resolution(
    ops: &mut Vec<SsaOp>,
    vreg_def: &mut HashMap<VReg, usize>,
    resolution: &Resolution,
    zero: Option<VReg>,
    lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    cse_groups: &mut [super::cse_groups::CseGroup],
    constraints: &mut Vec<crate::schedule_constraints::ScheduleConstraint>,
) -> Result<(), String> {
    use crate::schedule_constraints::ScheduleConstraint;

    if resolution.is_empty() {
        return Ok(());
    }
    let resolved = resolve_program(ops, resolution, zero, lanes)?;
    if !resolution.absent_roots.is_empty() {
        let mut next = 0;
        let indices: Vec<_> = ops
            .iter()
            .map(|op| {
                if resolution.absent_roots.contains(&op.id) {
                    if let Some(dest) = op.dest {
                        vreg_def.remove(&dest);
                    }
                    None
                } else {
                    let new = next;
                    next += 1;
                    Some(new)
                }
            })
            .collect();
        let remap = |old: usize| indices[old];
        for group in cse_groups {
            for idx in &mut group.consumer_indices {
                *idx = remap(*idx).expect("an absent scalar root cannot be a SelectChoice");
            }
            group.producer_true_idx = group.producer_true_idx.and_then(remap);
            group.producer_false_idx = group.producer_false_idx.and_then(remap);
        }
        constraints.retain_mut(|constraint| match constraint {
            ScheduleConstraint::Precedence { consumer_idx, dep_idx, .. } => {
                let (Some(consumer), Some(dep)) = (remap(*consumer_idx), remap(*dep_idx)) else { return false };
                (*consumer_idx, *dep_idx) = (consumer, dep);
                true
            }
            ScheduleConstraint::Ordering { before_idx, after_idx } => {
                let (Some(before), Some(after)) = (remap(*before_idx), remap(*after_idx)) else { return false };
                (*before_idx, *after_idx) = (before, after);
                true
            }
            ScheduleConstraint::Domain { idx, .. } => {
                let Some(new) = remap(*idx) else { return false };
                *idx = new;
                true
            }
        });
    }
    *ops = resolved;
    Ok(())
}

/// [`apply_resolution`] without removing the absent roots, so op indices stay those of the model (the
/// post-solve checks give absent roots no cycle). Without `zero`, a `Ones` op has no operands
/// (it reads nothing a model op writes either way).
pub(crate) fn resolve_in_place(
    ops: &[SsaOp],
    resolution: &Resolution,
    zero: Option<VReg>,
    lanes: Option<&HashMap<VReg, Vec<VReg>>>,
) -> Result<Vec<SsaOp>, String> {
    let plan = Plan::find(ops, lanes, true, true)?;
    let by_id: HashMap<usize, usize> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    for id in &resolution.alternative_taken {
        if !plan.sites.iter().any(|s| ops[s.idx].id == *id) {
            return Err(format!("op {}: took a vector-constant alternative it does not offer", id));
        }
    }
    let mut out = ops.to_vec();
    for s in &plan.sites {
        if !resolution.alternative_taken.contains(&ops[s.idx].id) {
            continue;
        }
        let op = &mut out[s.idx];
        op.dep_ids.remove(&ops[s.root].id);
        match &s.alt {
            AltOperands::Ones => {
                op.opcode = Opcode::Eq;
                op.srcs = zero.map_or_else(Vec::new, |z| vec![Operand::VReg(z), Operand::VReg(z)]);
            }
            AltOperands::Derive { opcode, operands } => {
                op.opcode = *opcode;
                op.srcs = operands.iter().map(|&o| Operand::VReg(ops[o].dest.expect("vector operand"))).collect();
                op.dep_ids.extend(operands.iter().map(|&o| ops[o].id));
            }
        }
    }
    for op in &mut out {
        op.vector_const_alternatives = None;
        if resolution.absent_roots.contains(&op.id) {
            op.dep_ids.clear();
            op.mem_deps.clear();
        }
    }
    for id in &resolution.absent_roots {
        let i = *by_id.get(id).ok_or_else(|| format!("absent root {} is not an op", id))?;
        if !plan.optional_roots.contains_key(&i) {
            return Err(format!("absent root {} cannot be removed", id));
        }
        let dest = ops[i].dest;
        if let Some(reader) = out.iter().find(|op| {
            !resolution.absent_roots.contains(&op.id)
                && (op.reads().any(|v| Some(v) == dest) || op.dep_ids.contains(id))
        }) {
            return Err(format!("absent root {} is still read by op {}", id, reader.id));
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Engine;

    fn vb(id: usize, dest: VReg, src: VReg) -> SsaOp {
        let mut op = SsaOp::new(id, Engine::Valu, Opcode::Vbroadcast, Some(dest), vec![Operand::VReg(src)]);
        op.dep_ids.insert(id - 1);
        op
    }

    /// const 1 -> vb(1) offering Ones; const 2 -> vb(2) offering 1 + 1; a VALU reader of both.
    fn program() -> (Vec<SsaOp>, VReg) {
        let zero = VReg::scalar(0);
        let s1 = VReg::scalar(1);
        let v1 = VReg::vector(2);
        let s2 = VReg::scalar(3);
        let v2 = VReg::vector(4);
        let out = VReg::vector(5);
        let mut c1 = SsaOp::new(1, Engine::Load, Opcode::ConstChoice, Some(s1), vec![Operand::Imm(1)]);
        c1.produces_constant = Some(1);
        c1.const_alternatives =
            Some(vec![crate::types::ConstEncoding::Load, crate::types::ConstEncoding::AddImm { value: 1 }]);
        let mut b1 = vb(2, v1, s1);
        b1.vector_const_alternatives = Some(vec![VecConstEncoding::Broadcast, VecConstEncoding::Ones]);
        let mut c2 = SsaOp::new(3, Engine::Load, Opcode::ConstChoice, Some(s2), vec![Operand::Imm(2)]);
        c2.produces_constant = Some(2);
        c2.const_alternatives =
            Some(vec![crate::types::ConstEncoding::Load, crate::types::ConstEncoding::AddImm { value: 2 }]);
        let mut b2 = vb(4, v2, s2);
        b2.vector_const_alternatives = Some(vec![
            VecConstEncoding::Broadcast,
            VecConstEncoding::Derive { opcode: Opcode::Add, operands: vec![1, 1] },
        ]);
        let mut r = SsaOp::new(5, Engine::Valu, Opcode::Add, Some(out), vec![Operand::VReg(v1), Operand::VReg(v2)]);
        r.dep_ids.extend([2, 4]);
        (vec![c1, b1, c2, b2, r], zero)
    }

    #[test]
    fn refuses_nominal_one_with_a_physically_different_alu_encoding() {
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use crate::types::{AluDeriveInfo, ConstChoiceEncoding, ConstEncoding, SlotVal};
        let (mut ops, zero) = program();
        ops.truncate(2);
        let two = VReg::scalar(10);
        let mut supplier = SsaOp::new(0, Engine::Load, Opcode::Const, Some(two), vec![Operand::Imm(2)]);
        supplier.produces_constant = Some(2);
        ops.insert(0, supplier);
        ops[1].const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 2, b_value: 2 });
        let encoding =
            ConstChoiceEncoding::AluDerive(AluDeriveInfo { left_op_id: 0, right_op_id: 0, opcode: Opcode::Add });
        let lowered = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &ops,
            vreg_to_addr: &[(two, 8), (VReg::scalar(1), 9), (VReg::vector(2), 16)].into(),
            shifted_ops: &Default::default(),
            const_choice_encoding: &[(1, encoding)].into(),
            select_choice_encoding: &Default::default(),
            shifted_alu_cycles: &Default::default(),
            eliminated_vbroadcast_ops: &Default::default(),
            eliminated_vb_to_scalar_producer: &Default::default(),
            cse_groups: None,
            cse_group_results: None,
        })
        .unwrap();
        assert_eq!(
            lowered[1].slot.as_slice(),
            &[SlotVal::Str("+".into()), SlotVal::Int(9), SlotVal::Int(8), SlotVal::Int(8)]
        );
        assert!(Plan::find(&ops, None, true, true).unwrap().sites.is_empty());
        let choice = Resolution { alternative_taken: [2].into(), absent_roots: Default::default() };
        assert!(resolve(ops, &choice, Some(zero)).is_err());
    }

    #[test]
    fn resolution_uses_the_same_unaliased_supplier_as_the_model() {
        let (mut ops, zero) = program();
        let original = ops[1].dest.unwrap();
        let replacement = VReg::vector(22);
        let mut duplicate = vb(22, replacement, ops[0].dest.unwrap());
        duplicate.dep_ids = [ops[0].id].into();
        ops.insert(2, duplicate);
        let lanes = [(original, (30..38).map(VReg::scalar).collect())].into();
        let choice = Resolution { alternative_taken: [4].into(), absent_roots: [3].into() };
        assert!(resolve_program(&ops, &choice, Some(zero), Some(&lanes)).is_err());
        let reader = ops.iter_mut().find(|op| op.id == 5).unwrap();
        reader.srcs[0] = Operand::VReg(replacement);
        reader.dep_ids.remove(&2);
        reader.dep_ids.insert(22);
        let out = resolve_program(&ops, &choice, Some(zero), Some(&lanes)).unwrap();
        let derive = out.iter().find(|op| op.id == 4).unwrap();
        assert_eq!(derive.srcs, vec![Operand::VReg(replacement); 2]);
        assert!(derive.dep_ids.contains(&22));
    }

    #[test]
    fn taking_an_alternative_keeps_independent_issue_order() {
        let (mut ops, zero) = program();
        let unrelated = SsaOp::new(0, Engine::Load, Opcode::Const, Some(VReg::scalar(10)), vec![Operand::Imm(7)]);
        ops.insert(0, unrelated);
        ops[2].dep_ids.insert(0);
        let plan = Plan::find(&ops, None, true, true).unwrap();
        assert!(plan.relaxed_ops(&ops)[2].dep_ids.contains(&0));
        let choice = Resolution { alternative_taken: [2].into(), absent_roots: [1].into() };
        let resolved = resolve(ops, &choice, Some(zero)).unwrap();
        assert!(resolved.iter().find(|op| op.id == 2).unwrap().dep_ids.contains(&0));
    }

    #[test]
    fn plan_finds_sites_and_optional_roots() {
        let (ops, _) = program();
        let plan = Plan::find(&ops, None, true, true).unwrap();
        assert_eq!(plan.sites.len(), 2);
        assert_eq!(plan.sites[0], Site { idx: 1, root: 0, alt: AltOperands::Ones });
        assert_eq!(
            plan.sites[1],
            Site { idx: 3, root: 2, alt: AltOperands::Derive { opcode: Opcode::Add, operands: vec![1, 1] } }
        );
        assert_eq!(plan.optional_roots.keys().copied().collect::<Vec<_>>(), vec![0, 2]);
        assert!(plan.is_root_edge(1, 0) && !plan.is_root_edge(4, 3));
        assert!(Plan::find(&ops, None, false, true).unwrap().sites.is_empty());
    }

    #[test]
    fn a_root_with_another_reader_is_not_optional() {
        let (mut ops, _) = program();
        let mut extra = SsaOp::new(
            6,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(6)),
            vec![Operand::VReg(VReg::scalar(1)), Operand::VReg(VReg::scalar(1))],
        );
        extra.dep_ids.insert(1);
        ops.push(extra);
        let plan = Plan::find(&ops, None, true, true).unwrap();
        assert_eq!(plan.optional_roots.keys().copied().collect::<Vec<_>>(), vec![2]);
    }

    #[test]
    fn resolve_rewrites_taken_sites_and_drops_absent_roots() {
        let (ops, zero) = program();
        let res = Resolution { alternative_taken: [2, 4].into(), absent_roots: [1, 3].into() };
        let out = resolve(ops, &res, Some(zero)).unwrap();
        assert_eq!(out.iter().map(|o| o.id).collect::<Vec<_>>(), vec![2, 4, 5]);
        assert_eq!(out[0].opcode, Opcode::Eq);
        assert_eq!(out[0].srcs, vec![Operand::VReg(zero), Operand::VReg(zero)]);
        assert!(out[0].dep_ids.is_empty());
        assert_eq!(out[1].opcode, Opcode::Add);
        assert_eq!(out[1].dep_ids.iter().copied().collect::<Vec<_>>(), vec![2]);
        assert!(out.iter().all(|o| o.vector_const_alternatives.is_none()));
    }

    #[test]
    fn resolve_refuses_an_absent_root_that_is_still_read() {
        let (ops, zero) = program();
        let res = Resolution { alternative_taken: BTreeSet::new(), absent_roots: [1].into() };
        assert!(resolve(ops, &res, Some(zero)).unwrap_err().contains("still read"));
    }
}

#[cfg(all(test, feature = "cpsat"))]
mod cpsat_tests {
    use super::*;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, CpsatStatus, SsaCpsatConfig, SsaCpsatHints};
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

    /// Broadcasts of `values`, the sum of all of them (one VALU chain), and the offers
    /// `--transform vector-constants-choice` would make.
    fn program(values: &[i64], offer: bool) -> (Vec<SsaOp>, Option<VReg>) {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let vectors: Vec<VReg> = values
            .iter()
            .map(|&v| {
                let c = emit.emit_const_choice(v);
                emit.emit_vbroadcast(c)
            })
            .collect();
        let mut acc = vectors[0];
        for &v in &vectors[1..] {
            acc = emit.emit_valu(Opcode::Add, acc, v);
        }
        if vectors.len() == 1 {
            emit.emit_valu(Opcode::Add, acc, acc);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let mut ops = emit.ops;
        if offer {
            let value_of: HashMap<VReg, i64> =
                ops.iter().filter_map(|op| Some((op.dest?, op.produces_constant?))).collect();
            for op in ops.iter_mut().filter(|op| op.opcode == Opcode::Vbroadcast) {
                let v = value_of[&op.srcs[0].as_vreg().unwrap()];
                let alt = match v {
                    1 => VecConstEncoding::Ones,
                    2 => VecConstEncoding::Derive { opcode: Opcode::Add, operands: vec![1, 1] },
                    3 => VecConstEncoding::Derive { opcode: Opcode::Add, operands: vec![1, 2] },
                    9 => VecConstEncoding::Derive { opcode: Opcode::Mul, operands: vec![3, 3] },
                    _ => continue,
                };
                op.vector_const_alternatives = Some(vec![VecConstEncoding::Broadcast, alt]);
            }
        }
        (ops, emit.zero_vreg)
    }

    fn solve(ops: &[SsaOp]) -> crate::cpsat_scheduler::SsaCpsatResult {
        solve_with_options(ops, SsaCpsatConfig::default(), SsaCpsatHints::default())
    }

    fn solve_with_options(
        ops: &[SsaOp],
        mut config: SsaCpsatConfig,
        hints: SsaCpsatHints<'_>,
    ) -> crate::cpsat_scheduler::SsaCpsatResult {
        let hints = SsaCpsatHints { zero_reserved: true, ..hints };
        config.time_limit_secs = 30.0;
        config.deterministic_time_limit = Some(1.0);
        config.force_zero_gap = true;
        let result = schedule_ssa_cpsat(ops, config, hints, None).expect("validated solution").expect("a solution");
        assert_eq!(result.status, CpsatStatus::Optimal);
        result
    }

    /// One constant: `z == z` needs no root, so the sum can issue one cycle earlier and the
    /// root is not emitted.
    #[test]
    fn ones_removes_the_root_and_a_cycle() {
        let (plain, _) = program(&[1], false);
        let (offered, zero) = program(&[1], true);
        let a = solve(&plain);
        let b = solve(&offered);
        assert_eq!(a.makespan, 3);
        assert_eq!(b.makespan, 2);
        assert_eq!(b.vector_const_resolution.alternative_taken.len(), 1);
        assert_eq!(b.vector_const_resolution.absent_roots.len(), 1);
        let mut solved = offered.clone();
        for (op, &c) in solved.iter_mut().zip(&b.cycle_assignments) {
            op.cycle = c;
        }
        let mut constraints = b.schedule_constraints;
        apply_resolution(
            &mut solved,
            &mut HashMap::new(),
            &b.vector_const_resolution,
            zero,
            None,
            &mut [],
            &mut constraints,
        )
        .unwrap();
        assert!(solved.iter().all(|op| op.opcode != Opcode::ConstChoice));
        assert!(solved.iter().any(|op| op.opcode == Opcode::Eq));
        assert_eq!(
            constraints
                .iter()
                .filter(|c| matches!(c, crate::schedule_constraints::ScheduleConstraint::Domain { .. }))
                .count(),
            solved.len()
        );
        let cycles: Vec<_> = solved.iter().map(|op| op.cycle).collect();
        crate::schedule_constraints::check_schedule_constraints(&solved, &cycles, &HashMap::new(), &constraints)
            .unwrap();
    }

    #[test]
    fn ones_remains_available_when_its_only_reader_is_forced_to_shift() {
        let (offered, _) = program(&[1], true);
        let broadcast = offered.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap();
        let reader = offered.iter().find(|op| op.opcode == Opcode::Add).unwrap();
        let forced_shifts = [reader.id].into();
        let result = solve_with_options(
            &offered,
            SsaCpsatConfig { enable_valu_shift: true, enable_vbroadcast_elimination: true, ..Default::default() },
            SsaCpsatHints { forced_shifts: Some(&forced_shifts), ..Default::default() },
        );
        assert_eq!(result.makespan, 2);
        assert!(result.vector_const_resolution.alternative_taken.contains(&broadcast.id));
        assert!(!result.eliminated_vbroadcast_ops.contains(&broadcast.id));
    }

    #[test]
    fn scalar_derivation_keeps_its_root_when_the_vector_takes_ones() {
        use crate::types::{ConstChoiceEncoding, ConstEncoding};

        let (mut ops, _) = program(&[1], true);
        let root = ops.iter().find(|op| op.opcode == Opcode::ConstChoice).unwrap().id;
        let broadcast = ops.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().id;
        let derived = ops.iter().map(|op| op.id).max().unwrap() + 1;
        let mut scalar = SsaOp::new(
            derived,
            crate::types::Engine::Load,
            Opcode::ConstChoice,
            Some(VReg::scalar(1000)),
            vec![Operand::Imm(2)],
        );
        scalar.produces_constant = Some(2);
        scalar.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 2 },
            ConstEncoding::Add { a_value: 1, b_value: 1 },
        ]);
        ops.push(scalar);

        let mut config = SsaCpsatConfig::default();
        config.tuning.choice_restrictions.fix_not.insert(derived.to_string(), vec!["load".into(), "add_imm".into()]);
        let result = solve_with_options(&ops, config, SsaCpsatHints::default());
        assert_eq!(result.makespan, 2);
        assert!(result.vector_const_resolution.alternative_taken.contains(&broadcast));
        assert!(!result.vector_const_resolution.absent_roots.contains(&root));
        assert!(matches!(
            result.const_choice_encoding.get(&derived),
            Some(ConstChoiceEncoding::AluDerive(info)) if info.left_op_id == root && info.right_op_id == root
        ));
    }

    #[test]
    fn rejects_a_certified_floor_for_a_graph_with_vector_constant_offers() {
        use crate::cpsat_scheduler::config::CertifiedLowerBound;

        let (ops, _) = program(&[1], true);
        let mut config = SsaCpsatConfig::default();
        config.tuning.makespan_lower_bound =
            Some(CertifiedLowerBound { value: 3, certificate_sha256: None, ssa_sha256: None });
        let error = schedule_ssa_cpsat(&ops, config, SsaCpsatHints { zero_reserved: true, ..Default::default() }, None)
            .unwrap_err();
        assert!(error.contains("certified makespan lower bound cannot be used with vector-constant alternatives"));
    }

    #[test]
    fn computes_a_derived_vector_without_materializing_its_scalar() {
        let (mut ops, _) = program(&[1, 2], true);
        let first_root = ops.iter_mut().find(|op| op.produces_constant == Some(1)).unwrap();
        first_root.opcode = Opcode::Const;
        first_root.const_alternatives = None;
        let second_root = ops.iter_mut().find(|op| op.produces_constant == Some(2)).unwrap();
        let second_root = second_root.id;
        let derived = ops
            .iter()
            .find(|op| {
                op.vector_const_alternatives.as_ref().is_some_and(|encodings| {
                    encodings.iter().any(|encoding| matches!(encoding, VecConstEncoding::Derive { .. }))
                })
            })
            .unwrap()
            .id;
        // Pin the branch which retires the scalar. An unrestricted optimum may instead
        // broadcast its scalar at the same makespan.
        let mut config = SsaCpsatConfig::default();
        config
            .tuning
            .choice_restrictions
            .fix_not
            .insert(second_root.to_string(), vec!["load".into(), "add_imm".into()]);
        let result = solve_with_options(&ops, config, SsaCpsatHints::default());
        assert_eq!(result.makespan, 3);
        assert!(result.vector_const_resolution.alternative_taken.contains(&derived));
        assert!(result.vector_const_resolution.absent_roots.contains(&second_root));
    }

    /// The model with offers contains the model without them: never a longer schedule.
    #[test]
    fn offers_never_lengthen_the_schedule() {
        for values in [&[1, 2][..], &[1, 2, 3], &[2, 3, 9], &[1, 2, 3, 9]] {
            let (plain, _) = program(values, false);
            let (offered, zero) = program(values, true);
            let a = solve(&plain);
            let b = solve(&offered);
            assert!(b.makespan <= a.makespan, "{:?}: {} with offers, {} without", values, b.makespan, a.makespan);
            let mut solved = offered.clone();
            for (op, &c) in solved.iter_mut().zip(&b.cycle_assignments) {
                op.cycle = c;
            }
            let resolved = resolve(solved, &b.vector_const_resolution, zero).unwrap();
            // Every read of the resolved program is of a value visible by then.
            let cycle_of: HashMap<usize, i32> = resolved.iter().map(|op| (op.id, op.cycle)).collect();
            for op in &resolved {
                for dep in &op.dep_ids {
                    assert!(op.cycle >= cycle_of[dep] + 1, "{:?}: op {} before its producer {}", values, op.id, dep);
                }
            }
        }
    }
}
