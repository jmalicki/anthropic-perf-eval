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
//! With alternative groups, Broadcast and Derive exist only when the site does. Each
//! Derive operand selects an available expanded producer. The same literal controls
//! that producer's presence, the RAW edge, and its scratch lifetime.
//!
//! The choice is resolved after the solve by [`apply_resolution`]: each site that took its alternative
//! is rewritten to that op and absent roots are removed, so address assignment, lowering, the
//! scheduler JSON and the dataflow replay see an ordinary SSA program.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use crate::types::{Opcode, Operand, SsaOp, VReg, VecConstEncoding, VectorLiteralSplat};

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
    /// Broadcast and literal splat are the only offered forms.
    SplatOnly,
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
    /// Ordinary readers of a scalar root that can themselves be absent.
    group_root_reads: BTreeMap<usize, Vec<usize>>,
    /// Offering operation index and its compiler-proved 32-bit literal.
    pub(crate) splat_values: BTreeMap<usize, i64>,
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
        Self::find_with_groups(ops, vector_group_lanes, whole_kernel, roots_optional, None, false)
    }

    pub(crate) fn find_with_groups(
        ops: &[SsaOp],
        vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
        whole_kernel: bool,
        roots_optional: bool,
        expansion: Option<&super::alt_groups::Expansion>,
        enable_splats: bool,
    ) -> Result<Plan, String> {
        if !whole_kernel || (!enable_splats && ops.iter().all(|op| op.vector_const_alternatives.is_none())) {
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
        let outputs: HashSet<_> =
            expansion.into_iter().flat_map(|e| &e.groups).flat_map(|g| g.outputs.iter().copied()).collect();
        // Named scalar encodings resolve to their first tagged producer. If a group
        // can replace that producer, a literal proof on the inline SSA is insufficient.
        let named: HashSet<_> = ops
            .iter()
            .flat_map(|op| op.const_alternatives.iter().flatten())
            .flat_map(crate::types::ConstEncoding::dependencies)
            .collect();
        if ops.iter().any(|op| {
            op.dest.is_some_and(|v| v.is_scalar() && outputs.contains(&v))
                && op.produces_constant.is_some_and(|tag| named.contains(&tag))
        }) {
            return Ok(Plan::default());
        }
        let mut vector_of = BTreeMap::new();
        for (&idx, &(_, value)) in &certified {
            if !outputs.contains(&ops[certified[&idx].0].dest.unwrap())
                && (expansion.is_some() || ops[idx].dest.is_some_and(|v| read.contains(&v)))
            {
                vector_of.entry(value).or_insert_with(Vec::new).push(idx);
            }
        }
        let mut sites = Vec::new();
        let mut splat_values = BTreeMap::new();
        for (i, op) in ops.iter().enumerate() {
            let literal = certified.get(&i).copied().filter(|&(root, _)| {
                enable_splats
                    && !outputs.contains(&ops[root].dest.unwrap())
                    && !expansion.is_some_and(|exp| exp.optional[root].is_some())
                    && op.earliest_issue.is_none()
                    && op.mem_deps.is_empty()
                    && op.dep_ids.iter().all(|id| *id == ops[root].id)
            });
            if let Some((_, value)) = literal {
                splat_values.insert(i, value);
            }
            let Some(alts) = &op.vector_const_alternatives else {
                if let Some((root, _)) = literal {
                    sites.push(Site { idx: i, root, alt: AltOperands::SplatOnly });
                }
                continue;
            };
            if op.opcode != Opcode::Vbroadcast || alts.len() != 2 || alts[0] != VecConstEncoding::Broadcast {
                return Err(format!(
                    "op {}: vector-constant alternatives must be [Broadcast, alternative] on a vbroadcast, got {:?} on {:?}",
                    op.id, alts, op.opcode
                ));
            }
            let Some(&(root, value)) = certified.get(&i) else { continue };
            if outputs.contains(&ops[root].dest.unwrap()) || expansion.is_some_and(|e| e.optional[root].is_some()) {
                // A group-owned scalar already has a distinct issue-presence literal.
                continue;
            }
            if crate::kernel_builder::transform::vector_constants::encoding_of(value).as_ref() != Some(&alts[1]) {
                continue;
            }
            let alt = match &alts[1] {
                VecConstEncoding::Ones => AltOperands::Ones,
                VecConstEncoding::Derive { opcode, operands } => {
                    let found: Option<Vec<usize>> =
                        operands.iter().map(|v| vector_of.get(&word(*v))?.iter().copied().find(|&o| o != i)).collect();
                    match found {
                        Some(operands) if !operands.contains(&i) => AltOperands::Derive { opcode: *opcode, operands },
                        // An operand is not broadcast here (dead code elimination removed it):
                        // the alternative is off.
                        None if literal.is_some() => AltOperands::SplatOnly,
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
        Ok(Plan { sites, optional_roots, splat_values, ..Default::default() })
    }

    /// In a grouped model a scalar reader that exists only on some implementations keeps
    /// its root only when that reader is present.
    pub(crate) fn include_group_readers(
        &mut self,
        exp: &super::alt_groups::Expansion,
        vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
        roots_optional: bool,
    ) {
        if !roots_optional {
            return;
        }
        for root in self.sites.iter().map(|site| site.root).collect::<BTreeSet<_>>() {
            let op = &exp.ops[root];
            if op.opcode != Opcode::ConstChoice
                || op.keep_live.is_some()
                || op.trace_id.is_some()
                || op.live_out
                || !op.dep_ids.is_empty()
                || !op.mem_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
            {
                continue;
            }
            let Some(dest) = op.dest else { continue };
            if vector_group_lanes
                .is_some_and(|groups| groups.iter().any(|(v, lanes)| *v == dest || lanes.contains(&dest)))
            {
                continue;
            }
            let mut positions = Vec::new();
            let mut readers = Vec::new();
            let mut mandatory = false;
            for (r, user) in exp.ops.iter().enumerate() {
                if user.mem_deps.iter().any(|&(id, _)| id == op.id)
                    || user.fma_only_deps.contains(&op.id)
                    || user.vselect_only_deps.contains(&op.id)
                {
                    mandatory = true;
                    break;
                }
                let reads_value = user
                    .reads()
                    .chain(user.keep_live.iter().flatten().copied())
                    .chain(user.delta_vreg)
                    .any(|v| v == dest);
                if !reads_value {
                    if user.dep_ids.contains(&op.id) {
                        mandatory = true;
                        break;
                    }
                    continue;
                }
                if let Some(p) = self.sites.iter().position(|site| site.idx == r && site.root == root) {
                    positions.push(p);
                } else if exp.optional[r].is_some() {
                    readers.push(r);
                } else {
                    mandatory = true;
                    break;
                }
            }
            if mandatory {
                self.optional_roots.remove(&root);
            } else if !readers.is_empty() {
                self.optional_roots.insert(root, positions);
                self.group_root_reads.insert(root, readers);
            }
        }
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
            // The issue-cycle relaxation has no mandatory work on a
            // particular engine when a literal can use LOAD or FLOW.
            if self.splat_values.contains_key(&s.idx) {
                out[s.idx].engine = crate::types::Engine::Barrier;
            }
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
                    let splatted = resolution.splats.contains_key(&ops[s.idx].id);
                    let root = (s.root == *def).then_some((s.idx, !taken(s) && !splatted));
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
    pub(crate) literal_splats: BTreeMap<usize, super::vector_literal_splat::SplatVars>,
}

#[cfg(feature = "cpsat")]
impl Vars {
    /// Presence literal of `root` when it is optional.
    pub(crate) fn presence(&self, root: usize) -> Option<BoolVar> {
        self.present.get(&root).copied()
    }

    fn broadcast(&self, p: usize, idx: usize) -> BoolVar {
        self.literal_splats.get(&idx).map_or(!self.alt[p], |s| s.broadcast)
    }
}

#[cfg(feature = "cpsat")]
impl Plan {
    /// Create the literals (after every other per-op variable, so a model without sites has
    /// the same variables in the same order as before).
    pub(crate) fn create_vars(
        &self,
        model: &mut CpModelBuilder,
        times: &[OpTimes],
        groups: Option<&super::alt_groups::AltVars>,
        horizon: i64,
        zero_reserved: bool,
    ) -> Vars {
        let alt: Vec<_> =
            self.sites.iter().map(|s| model.new_bool_var_with_name(format!("vc_alt_{}", s.idx))).collect();
        let present = self
            .optional_roots
            .keys()
            .map(|&r| (r, model.new_bool_var_with_name(format!("vc_root_present_{}", r))))
            .collect();
        let literal_splats = self
            .sites
            .iter()
            .zip(&alt)
            .filter_map(|(site, &alternative)| {
                let idx = site.idx;
                let value = *self.splat_values.get(&idx)?;
                let group_presence = groups.and_then(|g| g.presence[idx]);
                let present_in_hint = groups.is_none_or(|g| g.hinted[idx]);
                Some((
                    idx,
                    super::vector_literal_splat::SplatVars::create(
                        model,
                        idx,
                        value,
                        alternative,
                        site.alt == AltOperands::SplatOnly,
                        group_presence,
                        present_in_hint,
                        &times[idx],
                        horizon,
                        zero_reserved,
                    ),
                ))
            })
            .collect();
        Vars { alt, present, literal_splats }
    }

    /// Precedences of each alternative, enforced by its literal: `Broadcast` waits for the
    /// root, `Derive` for each operand vector. A site taking `Broadcast` needs its root.
    pub(crate) fn add_precedences(&self, model: &mut CpModelBuilder, times: &[OpTimes], vars: &Vars) {
        for (p, s) in self.sites.iter().enumerate() {
            let alt = vars.alt[p];
            let c = model.add_ge(times[s.idx].issue(), times[s.root].visible());
            model.only_enforce_if(c, [vars.broadcast(p, s.idx)]);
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
        joint: Option<&GroupOperands>,
    ) {
        for (&root, positions) in &self.optional_roots {
            let present = vars.present[&root];
            let mut needs: Vec<LinearExpr> = Vec::new();
            if let Some(joint) = joint {
                for (_, uses) in joint.reads.range((root, 0)..=(root, usize::MAX)) {
                    for &(read, _) in uses {
                        model.add_implication(read, present);
                        needs.push(LinearExpr::from(read));
                    }
                }
            } else {
                for &p in positions {
                    let site = self.sites[p].idx;
                    let broadcast = vars.broadcast(p, site);
                    let c = model.add_implication(broadcast, present);
                    model.set_constraint_name(c, &format!("vc_root_needed_{}_{}", root, site));
                    needs.push(LinearExpr::from(broadcast));
                }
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
                out.insert((d, s.idx), (vars.broadcast(p, s.idx), true));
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
    pub(crate) fn add_hints(&self, model: &mut CpModelBuilder, vars: &Vars, joint: Option<&GroupOperands>) {
        for &a in &vars.alt {
            model.add_hint(a, 0);
        }
        for (&root, &p) in &vars.present {
            let hinted = joint.is_none_or(|j| j.root_hinted(root));
            model.add_hint(p, i64::from(hinted));
        }
    }
}

/// A conditional read in the expanded model, keyed by (producer, reader).
#[cfg(feature = "cpsat")]
pub(crate) type GroupReads = BTreeMap<(usize, usize), Vec<(BoolVar, bool)>>;

/// Joint operand choices. Producer indices name the expanded graph, including templates.
#[cfg(feature = "cpsat")]
#[derive(Default)]
pub(crate) struct GroupOperands {
    /// Replaces these ordinary reads (including every implementation of an inline output).
    pub(crate) replaced: BTreeSet<(usize, usize)>,
    pub(crate) reads: GroupReads,
    /// Per Derive site and operand: producer index and selection literal.
    derivations: BTreeMap<usize, Vec<Vec<(usize, BoolVar)>>>,
}

fn output_implementations(groups: &super::alt_groups::Expansion) -> BTreeMap<usize, Vec<usize>> {
    let ops = &groups.ops;
    let defs: HashMap<VReg, usize> = ops.iter().enumerate().filter_map(|(i, op)| Some((op.dest?, i))).collect();
    let mut defs_for_output = BTreeMap::new();
    for group in &groups.groups {
        for (j, &output) in group.outputs.iter().enumerate() {
            defs_for_output.insert(
                defs[&output],
                group.implementations.iter().map(|imp| defs[&imp.outputs[j]]).collect::<Vec<_>>(),
            );
        }
    }
    defs_for_output
}

fn grouped_vector_suppliers(
    ops: &[SsaOp],
    defs_for_output: &BTreeMap<usize, Vec<usize>>,
    lanes: Option<&HashMap<VReg, Vec<VReg>>>,
) -> BTreeMap<i64, BTreeSet<usize>> {
    let equivalents = |producer| defs_for_output.get(&producer).cloned().unwrap_or_else(|| vec![producer]);
    let mut broadcasts: BTreeMap<i64, BTreeSet<usize>> = BTreeMap::new();
    let empty = HashMap::new();
    let lanes = lanes.unwrap_or(&empty);
    let certified = crate::kernel_builder::transform::vector_constants::broadcast_literals(ops, lanes, true);
    for (&idx, &(root, value)) in &certified {
        if defs_for_output.contains_key(&root) {
            continue;
        }
        let entry = broadcasts.entry(value).or_default();
        for candidate in equivalents(idx) {
            let op = &ops[candidate];
            let proved =
                certified.get(&candidate).is_some_and(|&(r, v)| v == value && !defs_for_output.contains_key(&r));
            let equal = value == 1
                && op.engine == crate::types::Engine::Valu
                && op.opcode == Opcode::Eq
                && op.dest.is_some_and(|v| v.is_vector() && !lanes.contains_key(&v))
                && matches!(op.srcs.as_slice(), [Operand::VReg(a), Operand::VReg(b)] if a == b && (a.is_vector() || *a == VReg::scalar(0)));
            if proved || equal {
                entry.insert(candidate);
            }
        }
    }
    broadcasts
}

#[cfg(feature = "cpsat")]
impl GroupOperands {
    pub(crate) fn build(
        model: &mut CpModelBuilder,
        plan: &Plan,
        vars: &Vars,
        groups: &super::alt_groups::Expansion,
        group_vars: &super::alt_groups::AltVars,
        times: &[OpTimes],
        lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    ) -> Self {
        let mut out = Self::default();
        let ops = &groups.ops;
        let defs_for_output = output_implementations(groups);
        let broadcasts = grouped_vector_suppliers(ops, &defs_for_output, lanes);
        for (p, site) in plan.sites.iter().enumerate() {
            let r = site.idx;
            let derive = vars.alt[p];
            let broadcast = if let Some(splat) = vars.literal_splats.get(&r) {
                splat.broadcast
            } else if let Some(present) = group_vars.presence[r] {
                let b = model.new_bool_var_with_name(format!("vc_broadcast_{}", r));
                let both = LinearExpr::from(b) + LinearExpr::from(derive);
                model.add_eq(both, LinearExpr::from(present));
                model.add_hint(b, i64::from(group_vars.hinted[r]));
                b
            } else {
                !derive
            };
            let roots = [site.root];
            out.replaced.extend(roots.iter().map(|&producer| (producer, r)));
            out.add_operand(model, &roots, r, 0, broadcast, group_vars.hinted[r], group_vars, times);
            if let AltOperands::Derive { .. } = &site.alt {
                let Some(VecConstEncoding::Derive { operands, .. }) =
                    ops[r].vector_const_alternatives.as_ref().and_then(|a| a.get(1))
                else {
                    unreachable!("a derivation has an annotated operand list")
                };
                let mut inputs = Vec::new();
                for (j, value) in operands.iter().enumerate() {
                    let candidates: Vec<_> = broadcasts[&word(*value)].iter().copied().filter(|&i| i != r).collect();
                    inputs.push(out.add_operand(model, &candidates, r, j + 1, derive, false, group_vars, times));
                }
                out.derivations.insert(r, inputs);
            }
        }
        for (&root, readers) in &plan.group_root_reads {
            for &reader in readers {
                let read = group_vars.presence[reader].expect("conditional group reader");
                out.reads.entry((root, reader)).or_default().push((read, group_vars.hinted[reader]));
                out.replaced.insert((root, reader));
            }
        }
        out
    }

    #[allow(clippy::too_many_arguments)]
    fn add_operand(
        &mut self,
        model: &mut CpModelBuilder,
        candidates: &[usize],
        reader: usize,
        operand: usize,
        encoding: BoolVar,
        hinted: bool,
        groups: &super::alt_groups::AltVars,
        times: &[OpTimes],
    ) -> Vec<(usize, BoolVar)> {
        let mut choices = Vec::new();
        let mut hint_available = hinted;
        for &producer in candidates {
            let on = hint_available && groups.hinted[producer];
            let read = if candidates.len() == 1 {
                encoding
            } else {
                let lit = model.new_bool_var_with_name(format!("vc_read_{}_{}_{}", reader, operand, producer));
                model.add_hint(lit, i64::from(on));
                lit
            };
            hint_available &= !on;
            if let Some(present) = groups.presence[producer] {
                model.add_implication(read, present);
            }
            let c = model.add_ge(times[reader].issue(), times[producer].visible());
            model.only_enforce_if(c, [read]);
            model.set_constraint_name(c, &format!("vc_group_prec_{}_{}_{}", reader, operand, producer));
            self.reads.entry((producer, reader)).or_default().push((read, on));
            choices.push((producer, read));
        }
        if choices.len() != 1 {
            let total = choices.iter().fold(LinearExpr::default(), |sum, &(_, read)| sum + LinearExpr::from(read));
            let c = model.add_eq(total, LinearExpr::from(encoding));
            model.set_constraint_name(c, &format!("vc_group_operand_{}_{}", reader, operand));
        }
        choices
    }

    pub(crate) fn root_hinted(&self, root: usize) -> bool {
        self.reads.range((root, 0)..=(root, usize::MAX)).any(|(_, uses)| uses.iter().any(|&(_, h)| h))
    }

    pub(crate) fn derivation_readers(&self, producer: usize) -> impl Iterator<Item = BoolVar> + '_ {
        self.derivations.values().flatten().flatten().filter_map(move |&(i, chosen)| (i == producer).then_some(chosen))
    }

    pub(crate) fn chosen_inputs(
        &self,
        ops: &[SsaOp],
        response: &cp_sat::proto::CpSolverResponse,
    ) -> BTreeMap<usize, Vec<usize>> {
        self.derivations
            .iter()
            .filter_map(|(&site, inputs)| {
                let ids: Option<Vec<_>> = inputs
                    .iter()
                    .map(|choices| {
                        choices.iter().find(|(_, read)| read.solution_value(response)).map(|(i, _)| ops[*i].id)
                    })
                    .collect();
                Some((ops[site].id, ids?))
            })
            .collect()
    }
}

/// The choice a solve made.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Resolution {
    /// Op ids of the sites that took their alternative
    pub alternative_taken: BTreeSet<usize>,
    /// Op ids of the roots that are absent
    pub absent_roots: BTreeSet<usize>,
    /// Chosen producer IDs for each Derive site when its inputs came from an expanded graph.
    pub derive_inputs: BTreeMap<usize, Vec<usize>>,
    pub splats: BTreeMap<usize, VectorLiteralSplat>,
}

impl Resolution {
    /// True when nothing changes.
    pub fn is_empty(&self) -> bool {
        self.alternative_taken.is_empty()
            && self.absent_roots.is_empty()
            && self.derive_inputs.is_empty()
            && self.splats.is_empty()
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
    if zero.is_none() && !resolution.splats.is_empty() {
        return Err("literal splats require a whole kernel with reserved zero".into());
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

/// Resolve both choice families against their common expanded indices. Rewrite the chosen
/// vector instructions before splicing group templates, so no selected operand can change
/// when the final program assigns the group outputs their original VReg names.
pub(crate) fn apply_solver_result(
    ops: &mut Vec<SsaOp>,
    vreg_def: &mut HashMap<VReg, usize>,
    groups: &[super::alt_groups::AltGroup],
    lanes: &HashMap<VReg, Vec<VReg>>,
    zero: Option<VReg>,
    cse_groups: &mut Vec<super::cse_groups::CseGroup>,
    result: &mut super::SsaCpsatResult,
) -> Result<(), String> {
    let vc = &result.vector_const_resolution;
    if zero.is_none() && !vc.splats.is_empty() {
        return Err("literal splats require a whole kernel with reserved zero".into());
    }
    let Some(group_result) = &result.alt_resolution else {
        return apply_resolution(ops, vreg_def, vc, zero, Some(lanes), cse_groups, &mut result.schedule_constraints);
    };
    use super::alt_groups::{self, Expansion, Optional};
    let has_offers = ops
        .iter()
        .chain(groups.iter().flat_map(|g| g.implementations.iter().flat_map(|implementation| &implementation.ops)))
        .any(|op| op.vector_const_alternatives.is_some());
    if !has_offers && vc.is_empty() {
        return alt_groups::apply_resolution(
            ops,
            vreg_def,
            groups,
            Some(lanes),
            &result.cycle_assignments,
            Some(group_result),
            &mut result.schedule_constraints,
            cse_groups,
        );
    }
    let roots = |op: &SsaOp| matches!(op.engine, crate::types::Engine::Store) || op.trace_id.is_some();
    let mut expanded = Expansion::build(ops, groups, &roots, Some(lanes))?;
    let absent: HashSet<_> = expanded
        .ops
        .iter()
        .zip(&expanded.optional)
        .enumerate()
        .filter_map(|(i, (op, kind))| {
            let is_absent = match kind {
                Some(Optional::Impl { g, k }) => group_result.chosen.get(*g) != Some(k),
                Some(Optional::Producer { .. }) => group_result.absent_producers.contains(&i),
                None => false,
            };
            is_absent.then_some(op.id)
        })
        .collect();
    let rewritten = resolve_in_place_with_absent(&expanded.ops, vc, zero, Some(lanes), &absent, Some(&expanded))?;
    if zero.is_none()
        && rewritten
            .iter()
            .any(|op| vc.alternative_taken.contains(&op.id) && op.opcode == Opcode::Eq && op.srcs.is_empty())
    {
        return Err("a Ones alternative was taken but the program has no zero VReg".into());
    }
    expanded.ops = rewritten;
    let mut resolved = alt_groups::resolve(&expanded, &result.cycle_assignments, group_result)?;
    resolved.retain(|op| !vc.absent_roots.contains(&op.id));
    alt_groups::install_resolved(
        ops,
        vreg_def,
        Some(lanes),
        &expanded,
        resolved,
        &mut result.schedule_constraints,
        cse_groups,
    )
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
    resolve_in_place_with_absent(ops, resolution, zero, lanes, &HashSet::new(), None)
}

pub(crate) fn resolve_in_place_with_absent(
    ops: &[SsaOp],
    resolution: &Resolution,
    zero: Option<VReg>,
    lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    absent: &HashSet<usize>,
    expansion: Option<&super::alt_groups::Expansion>,
) -> Result<Vec<SsaOp>, String> {
    let mut plan = Plan::find_with_groups(ops, lanes, true, true, expansion, !resolution.splats.is_empty())?;
    if let Some(exp) = expansion {
        plan.include_group_readers(exp, lanes, true);
    }
    let by_id: HashMap<usize, usize> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    for id in &resolution.alternative_taken {
        if !plan.sites.iter().any(|s| ops[s.idx].id == *id) {
            return Err(format!("op {}: took a vector-constant alternative it does not offer", id));
        }
    }
    let grouped = expansion.map(|exp| grouped_vector_suppliers(ops, &output_implementations(exp), lanes));
    if resolution.derive_inputs.keys().any(|id| !resolution.alternative_taken.contains(id)) {
        return Err("explicit vector producers require a selected derivation".into());
    }
    let mut out = ops.to_vec();
    for s in &plan.sites {
        if !resolution.alternative_taken.contains(&ops[s.idx].id) {
            continue;
        }
        let op = &mut out[s.idx];
        op.dep_ids.remove(&ops[s.root].id);
        match &s.alt {
            AltOperands::SplatOnly => return Err(format!("op {}: no VALU alternative", op.id)),
            AltOperands::Ones => {
                if resolution.derive_inputs.contains_key(&op.id) {
                    return Err("Ones does not take selected vector operands".into());
                }
                op.opcode = Opcode::Eq;
                op.srcs = zero.map_or_else(Vec::new, |z| vec![Operand::VReg(z), Operand::VReg(z)]);
            }
            AltOperands::Derive { opcode, operands } => {
                op.opcode = *opcode;
                let producers = if let Some(candidates) = &grouped {
                    let Some(ids) = resolution.derive_inputs.get(&op.id) else {
                        return Err("missing chosen grouped vector inputs".into());
                    };
                    let Some(VecConstEncoding::Derive { operands: values, .. }) =
                        ops[s.idx].vector_const_alternatives.as_ref().and_then(|menu| menu.get(1))
                    else {
                        return Err("missing grouped Derive encoding".into());
                    };
                    if ids.len() != values.len() {
                        return Err("wrong arity for grouped vector inputs".into());
                    }
                    ids.iter()
                        .zip(values)
                        .map(|(id, value)| {
                            by_id
                                .get(id)
                                .copied()
                                .filter(|idx| {
                                    !absent.contains(id)
                                        && *id != op.id
                                        && candidates.get(&word(*value)).is_some_and(|allowed| allowed.contains(idx))
                                })
                                .ok_or_else(|| format!("unproved or absent vector producer {id}"))
                        })
                        .collect::<Result<Vec<_>, _>>()?
                } else {
                    if resolution.derive_inputs.contains_key(&op.id) {
                        return Err("unexpected explicit producers outside grouped solve".into());
                    }
                    operands.clone()
                };
                op.srcs = producers.iter().map(|&o| Operand::VReg(ops[o].dest.expect("vector operand"))).collect();
                op.dep_ids.extend(producers.iter().map(|&o| ops[o].id));
            }
        }
    }
    if !resolution.splats.is_empty() {
        for (&id, splat) in &resolution.splats {
            let idx = by_id.get(&id).copied().ok_or_else(|| format!("unknown literal splat op {id}"))?;
            if plan.splat_values.get(&idx) != Some(&splat.value)
                || resolution.alternative_taken.contains(&id)
                || absent.contains(&id)
            {
                return Err(format!("op {id} does not prove the selected literal splat"));
            }
            if splat.lanes.len() != crate::types::VLEN
                || splat.lanes.iter().any(|&(engine, cycle)| {
                    !matches!(engine, crate::types::Engine::Load | crate::types::Engine::Flow) || cycle < 0
                })
                || splat.lanes.windows(2).any(|pair| pair[0].1 > pair[1].1)
            {
                return Err(format!("op {id} has malformed literal splat lanes"));
            }
            let root = plan.sites.iter().find(|s| s.idx == idx).ok_or("missing splat site")?.root;
            let op = &mut out[idx];
            op.vector_literal_splat = Some(splat.clone());
            op.srcs = vec![Operand::Imm(splat.value)];
            op.dep_ids.remove(&ops[root].id);
        }
    }
    for op in &mut out {
        op.vector_const_alternatives = None;
        if resolution.absent_roots.contains(&op.id) || absent.contains(&op.id) {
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
                && !absent.contains(&op.id)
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
        let choice = Resolution { alternative_taken: [2].into(), ..Default::default() };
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
        let choice = Resolution { alternative_taken: [4].into(), absent_roots: [3].into(), ..Default::default() };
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
        let choice = Resolution { alternative_taken: [2].into(), absent_roots: [1].into(), ..Default::default() };
        let resolved = resolve(ops, &choice, Some(zero)).unwrap();
        assert!(resolved.iter().find(|op| op.id == 2).unwrap().dep_ids.contains(&0));
    }

    #[test]
    fn splat_first_write_respects_release_edges_and_authenticated_literal() {
        let (ops, _) = program();
        let offered = |ops: &[SsaOp]| {
            Plan::find_with_groups(ops, None, true, true, None, true).unwrap().splat_values.contains_key(&1)
        };
        assert!(offered(&ops));
        for change in 0..5 {
            let mut ops = ops.clone();
            match change {
                0 => ops[1].earliest_issue = Some(7),
                1 => {
                    ops[1].dep_ids.insert(999);
                }
                2 => {
                    ops[1].fma_only_deps.insert(999);
                }
                3 => {
                    ops[1].mem_deps.push((999, crate::types::MemEdgeKind::Raw));
                }
                _ => {
                    ops[0].const_alternatives = Some(vec![crate::types::ConstEncoding::Add { a_value: 7, b_value: 9 }]);
                }
            }
            assert!(!offered(&ops), "unsafe splat variant {change}");
        }
    }

    #[test]
    fn splat_resolution_validates_dates_engine_value_and_disjoint_choice() {
        let (ops, zero) = program();
        let valid = VectorLiteralSplat { value: 1, lanes: vec![(Engine::Load, 0); crate::types::VLEN] };
        let choice = Resolution { splats: [(2, valid)].into(), ..Default::default() };
        assert!(resolve_program(&ops, &choice, Some(zero), None).is_ok());
        for variant in 0..5 {
            let mut bad = choice.clone();
            let splat = bad.splats.get_mut(&2).unwrap();
            match variant {
                0 => {
                    splat.lanes.pop();
                }
                1 => splat.lanes[1].1 = -1,
                2 => splat.lanes[0].0 = Engine::Store,
                3 => splat.value = 2,
                _ => {
                    bad.alternative_taken.insert(2);
                }
            }
            assert!(resolve_program(&ops, &bad, Some(zero), None).is_err());
        }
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
        let res = Resolution { alternative_taken: [2, 4].into(), absent_roots: [1, 3].into(), ..Default::default() };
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
        let res = Resolution { alternative_taken: BTreeSet::new(), absent_roots: [1].into(), ..Default::default() };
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
            SsaCpsatConfig {
                enable_valu_shift: true,
                debug_ablations: crate::debug_ablations::DebugAblations {
                    enable_vbroadcast_elimination: true,
                    ..Default::default()
                },
                ..Default::default()
            },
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

    #[test]
    fn mux_owned_scalar_keeps_its_structural_presence() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion, Optional};
        use crate::types::Engine;
        let (mut ops, zero) = program(&[1], true);
        let zero = zero.unwrap();
        let root = ops.iter().position(|op| op.opcode == Opcode::ConstChoice).unwrap();
        let offered = ops.iter().position(|op| op.opcode == Opcode::Vbroadcast).unwrap();
        ops[offered].parallel_mux_choice = true;
        let source = ops[offered].clone();
        let mut second = SsaOp::new(30, Engine::Valu, Opcode::Vbroadcast, Some(VReg::vector(30)), source.srcs.clone());
        second.dep_ids.insert(ops[root].id);
        ops.push(second);
        let template = |id| {
            SsaOp::new(
                id,
                Engine::Valu,
                Opcode::Eq,
                Some(VReg::vector(u32::try_from(id).unwrap())),
                vec![Operand::VReg(zero); 2],
            )
        };
        let original = vec![source.dest.unwrap(), VReg::vector(30)];
        let groups = vec![AltGroup {
            conditional_scratch_input: None,
            inline_ops: vec![source.id, 30],
            address_bindings: vec![],
            outputs: original.clone(),
            implementations: vec![
                AltImpl { name: "two-broadcasts".into(), ops: vec![], outputs: original },
                AltImpl {
                    name: "two-ones".into(),
                    ops: vec![template(40), template(41)],
                    outputs: vec![VReg::vector(40), VReg::vector(41)],
                },
            ],
        }];
        let exp = Expansion::build(&ops, &groups, &|_| false, None).unwrap();
        assert!(matches!(exp.optional[root], Some(Optional::Producer { .. })));
        let plan = Plan::find_with_groups(&exp.ops, None, true, true, Some(&exp), false).unwrap();
        assert!(plan.sites.iter().all(|site| site.root != root));
        assert!(!plan.optional_roots.contains_key(&root));
    }

    #[test]
    fn joint_choices_schedule_and_lower_the_shortest_implementation() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::ssa_program::SsaProgram;
        use crate::kernel_builder::transform::interp;
        use crate::types::{Engine, MemLocation, MemRegion, SlotVal};

        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let root = emit.emit_const_choice(1);
        let vector = emit.emit_vbroadcast(root);
        let a = emit.emit_valu(Opcode::Add, vector, vector);
        let b = emit.emit_valu(Opcode::Add, a, a);
        let c = emit.emit_valu(Opcode::Or, b, b);
        let address = emit.emit_const_choice(16);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
        emit.emit_vstore(address, c);
        let root_id = emit.ops[emit.vreg_def[&root]].id;
        let vector_index = emit.vreg_def[&vector];
        let vector_id = emit.ops[vector_index].id;
        emit.ops[vector_index].vector_const_alternatives =
            Some(vec![VecConstEncoding::Broadcast, VecConstEncoding::Ones]);
        let first = emit.fresh_vector();
        let last = emit.fresh_vector();
        let first_id = emit.peek_op_id();
        let last_id = first_id + 1;
        let add = |id, dest, src, dep_id| {
            let mut op =
                SsaOp::new(id, Engine::Valu, Opcode::Add, Some(dest), vec![Operand::VReg(src), Operand::VReg(src)]);
            op.dep_ids.insert(dep_id);
            op
        };
        let groups = vec![AltGroup {
            conditional_scratch_input: None,
            address_bindings: vec![],
            inline_ops: [a, b, c].iter().map(|reg| emit.ops[emit.vreg_def[reg]].id).collect(),
            outputs: vec![c],
            implementations: vec![
                AltImpl { name: "redundant-or".into(), ops: vec![], outputs: vec![c] },
                AltImpl {
                    name: "two-adds".into(),
                    ops: vec![add(first_id, first, vector, vector_id), add(last_id, last, first, first_id)],
                    outputs: vec![last],
                },
            ],
        }];
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut reference = [0; 32];
        interp::run(&program, &mut reference).unwrap();
        assert_eq!(&reference[16..24], &[4; 8]);

        // Prove all four objectives with a one-worker deterministic budget.
        for (group, vector_choice, makespan) in [(false, false, 6), (false, true, 5), (true, false, 5), (true, true, 4)]
        {
            let mut ops = program.ops.clone();
            if !vector_choice {
                ops[vector_index].vector_const_alternatives = None;
            }
            let mut config = SsaCpsatConfig { scratch_budget: 32, ..SsaCpsatConfig::default() };
            config.tuning.workers = 1;
            let result = solve_with_options(
                &ops,
                config,
                SsaCpsatHints { alt_groups: group.then_some(groups.as_slice()), ..Default::default() },
            );
            assert_eq!(
                (result.makespan, result.lb_cycles),
                (makespan, Some(makespan)),
                "group={group}, vector choice={vector_choice}",
            );
            if group && vector_choice {
                assert_eq!(result.alt_resolution.as_ref().unwrap().chosen, [1]);
                assert!(result.vector_const_resolution.alternative_taken.contains(&vector_id));
                assert!(result.vector_const_resolution.absent_roots.contains(&root_id));
            }
        }

        let mut cpsat = CpSatPipelineConfig {
            deterministic_time_limit: Some(1.0),
            force_zero_gap: true,
            enable_cse_groups: false,
            ..Default::default()
        };
        cpsat.tuning.workers = 1;
        let mut context = PipelineContext::new(
            program,
            PipelineConfig { cpsat: Some(cpsat), scratch_budget: 32, verbose: false, ..Default::default() },
        );
        context.alt_groups = groups;
        context.run_cpsat_pipeline(false).unwrap();
        assert!(context.ops.iter().any(|op| op.id == vector_id && op.opcode == Opcode::Eq));
        assert!(context.ops.iter().any(|op| op.id == first_id && op.cycle == 1));
        assert!(context.ops.iter().any(|op| op.id == last_id && op.cycle == 2));
        assert!(context.ops.iter().all(|op| op.id != root_id));
        let mut cycles = vec![BTreeMap::<&str, Vec<Vec<serde_json::Value>>>::new(); 4];
        for op in context.lowered_ops.unwrap() {
            cycles[op.cycle as usize].entry(op.engine.as_str()).or_default().push(
                op.slot
                    .iter()
                    .map(|value| match value {
                        SlotVal::Str(value) => serde_json::json!(value),
                        SlotVal::Int(value) => serde_json::json!(value),
                    })
                    .collect(),
            );
        }
        assert_eq!(cycles[3]["store"][0][0], "vstore");
        if let Some(path) = std::env::var_os("APE_TEST_JOINT_BUNDLES") {
            std::fs::write(path, serde_json::to_vec(&cycles).unwrap()).unwrap();
        }
    }

    #[test]
    fn joint_derivation_reads_the_chosen_groups_output() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
        use crate::kernel_builder::ssa_program::SsaProgram;
        use crate::kernel_builder::transform::interp;
        use crate::types::Engine;

        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let root_1 = emit.emit_const_choice(1);
        let one = emit.emit_vbroadcast(root_1);
        let root_2 = emit.emit_const_choice(2);
        let two = emit.emit_vbroadcast(root_2);
        let address = emit.emit_const_choice(16);
        emit.emit_vstore(address, two);
        let root_1_index = emit.vreg_def[&root_1];
        let root_2_index = emit.vreg_def[&root_2];
        let one_index = emit.vreg_def[&one];
        let two_index = emit.vreg_def[&two];
        let one_id = emit.ops[one_index].id;
        let two_id = emit.ops[two_index].id;
        let root_1_id = emit.ops[root_1_index].id;
        let root_2_id = emit.ops[root_2_index].id;
        emit.ops[two_index].vector_const_alternatives = Some(vec![
            VecConstEncoding::Broadcast,
            VecConstEncoding::Derive { opcode: Opcode::Add, operands: vec![1, 1] },
        ]);
        let alt_id = emit.peek_op_id();
        let alt_output = emit.fresh_vector();
        let groups = vec![AltGroup {
            conditional_scratch_input: None,
            address_bindings: vec![],
            inline_ops: vec![one_id],
            outputs: vec![one],
            implementations: vec![
                AltImpl { name: "broadcast".into(), ops: vec![], outputs: vec![one] },
                AltImpl {
                    name: "ones".into(),
                    ops: vec![SsaOp::new(
                        alt_id,
                        Engine::Valu,
                        Opcode::Eq,
                        Some(alt_output),
                        vec![Operand::VReg(zero), Operand::VReg(zero)],
                    )],
                    outputs: vec![alt_output],
                },
            ],
        }];
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        // Give the scalar 2 path one more readiness edge, so its Broadcast cannot
        // finish in the 3 cycles the template + Derive path requires.
        emit.ops[root_2_index].dep_ids.insert(root_1_id);
        let mut config = SsaCpsatConfig { scratch_budget: 32, ..SsaCpsatConfig::default() };
        config.tuning.workers = 1;
        let mut result =
            solve_with_options(&emit.ops, config, SsaCpsatHints { alt_groups: Some(&groups), ..Default::default() });
        assert_eq!((result.makespan, result.lb_cycles), (3, Some(3)));
        assert_eq!(result.alt_resolution.as_ref().unwrap().chosen, [1]);
        assert_eq!(result.vector_const_resolution.derive_inputs[&two_id], [alt_id, alt_id]);
        for bad in [vec![alt_id], vec![root_2_id, root_2_id], vec![one_id, one_id]] {
            let prior = result.vector_const_resolution.derive_inputs.insert(two_id, bad).unwrap();
            assert!(apply_solver_result(
                &mut emit.ops.clone(),
                &mut emit.vreg_def.clone(),
                &groups,
                &emit.vector_group_lanes,
                emit.zero_vreg,
                &mut Vec::new(),
                &mut result
            )
            .is_err());
            result.vector_const_resolution.derive_inputs.insert(two_id, prior);
        }
        assert!(!result.vector_const_resolution.absent_roots.contains(&root_2_id));
        apply_solver_result(
            &mut emit.ops,
            &mut emit.vreg_def,
            &groups,
            &emit.vector_group_lanes,
            emit.zero_vreg,
            &mut Vec::new(),
            &mut result,
        )
        .unwrap();
        let derivation = emit.ops.iter().find(|op| op.id == two_id).unwrap();
        assert_eq!(derivation.opcode, Opcode::Add);
        assert_eq!(derivation.srcs, vec![Operand::VReg(one), Operand::VReg(one)]);
        assert_eq!(derivation.dep_ids, [alt_id].into());
        assert!(emit.ops.iter().any(|op| op.id == root_2_id && op.dep_ids.contains(&root_1_id)));
        assert!(emit.ops.iter().all(|op| op.id != one_id));
        let cycles: Vec<_> = emit.ops.iter().map(|op| op.cycle).collect();
        crate::schedule_constraints::check_schedule_constraints(
            &emit.ops,
            &cycles,
            &HashMap::new(),
            &result.schedule_constraints,
        )
        .unwrap();
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut memory = [0; 32];
        interp::run(&program, &mut memory).unwrap();
        assert_eq!(&memory[16..24], &[2; 8]);
    }

    #[test]
    fn absent_implementation_does_not_keep_an_optional_scalar_live() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
        use crate::types::Engine;

        let (ops, _) = program(&[1], true);
        let root = ops.iter().find(|op| op.opcode == Opcode::ConstChoice).unwrap();
        let site = ops.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap();
        let scalar_copy = VReg::scalar(100);
        let template_out = VReg::vector(101);
        let inline_out = site.dest.unwrap();
        let scalar_id = ops.iter().map(|op| op.id).max().unwrap() + 1;
        let mut copy = SsaOp::new(
            scalar_id,
            Engine::Alu,
            Opcode::Or,
            Some(scalar_copy),
            vec![Operand::VReg(root.dest.unwrap()), Operand::VReg(root.dest.unwrap())],
        );
        copy.dep_ids.insert(root.id);
        let groups = [AltGroup {
            conditional_scratch_input: None,
            address_bindings: vec![],
            inline_ops: vec![site.id],
            outputs: vec![inline_out],
            implementations: vec![
                AltImpl { name: "site".into(), ops: vec![], outputs: vec![inline_out] },
                AltImpl {
                    name: "copy-then-broadcast".into(),
                    ops: vec![
                        copy,
                        SsaOp::new(
                            scalar_id + 1,
                            Engine::Valu,
                            Opcode::Vbroadcast,
                            Some(template_out),
                            vec![Operand::VReg(scalar_copy)],
                        ),
                    ],
                    outputs: vec![template_out],
                },
            ],
        }];
        let mut config = SsaCpsatConfig { scratch_budget: 16, ..SsaCpsatConfig::default() };
        config.tuning.workers = 1;
        config.tuning.vector_literal_splats = true;
        let result = solve_with_options(
            &ops,
            config,
            SsaCpsatHints { alt_groups: Some(&groups), zero_reserved: true, ..Default::default() },
        );
        assert_eq!((result.makespan, result.lb_cycles), (2, Some(2)));
        assert_eq!(result.alt_resolution.unwrap().chosen, [0]);
        assert!(result.vector_const_resolution.alternative_taken.contains(&site.id));
        assert!(result.vector_const_resolution.absent_roots.contains(&root.id));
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
