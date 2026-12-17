//! Alternative groups: a set of ops that one CP-SAT choice replaces by one of K implementations
//! (docs/ALTERNATIVE_GROUPS.md).
//!
//! The program holds implementation 0 inline (its ops are ordinary ops the greedy schedules);
//! implementations 1..K are templates: ops with pre-reserved ids and VRegs. A template op that
//! defines a group output writes its own VReg (`AltImpl::outputs[j]`), renamed to the group's
//! output VReg by [`resolve`] when that implementation is chosen.
//!
//! The model sees the program ops followed by every template op (the *expanded* list):
//! - one literal per implementation, exactly one true per group;
//! - every op of implementation k is present iff its literal is (optional intervals, precedences
//!   and scratch intervals enforced only when present);
//! - a reader outside the group of output j waits for implementation k's definer of output j
//!   when k is chosen;
//! - an op read only by optional ops (transitively: a chain of producers feeding one
//!   implementation) is an optional producer, present iff one of its readers is;
//! - domains and static bounds come from the expanded ops with every edge that touches an
//!   optional op removed (wider domains, valid for every choice).
//!
//! Restrictions (H): optional ops are not shiftable (H-shift); checked symmetry ignores groups
//! (H-sym); section and window solves offer no groups (H-window); ConstChoice and SelectChoice
//! ops cannot be in a group. A pure binary ConstChoice feeding mux groups may also guard its
//! engine choice by its readers; other choice ops remain mandatory.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::kernel_builder::transform::pure_cse;
use crate::schedule_constraints::{remap_resolved_constraints, ScheduleConstraint};
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

/// One implementation of a group.
#[derive(Clone, Debug)]
pub struct AltImpl {
    /// Short name for logs and reports (e.g. "vselect", "fma")
    pub name: String,
    /// Template ops (ids and VRegs not used anywhere else); empty for implementation 0, which
    /// is the group's inline ops
    pub ops: Vec<SsaOp>,
    /// For each group output, the VReg this implementation defines for it (one of its ops' dest)
    pub outputs: Vec<VReg>,
}

/// Rebind the address operand of an existing memory read in implementation 1.
#[derive(Clone, Copy, Debug)]
pub struct AddressBinding {
    pub reader_id: usize,
    pub field: VReg,
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct ExpandedAddressBinding {
    pub group: usize,
    pub reader: usize,
    pub field: VReg,
    pub owner: VReg,
    pub producer: usize,
}

/// A synthetic assembly of scalar definitions that occupies a vector block in one alternate.
#[derive(Clone, Copy, Debug)]
pub struct ConditionalScratchInput {
    pub alias: VReg,
    pub implementation: usize,
}

/// A group: the inline ops it replaces and its implementations (implementation 0 = inline).
#[derive(Clone, Debug)]
pub struct AltGroup {
    /// Ids of the inline ops (implementation 0)
    pub inline_ops: Vec<usize>,
    /// Output VRegs. Any operand read outside the group, including in another group's
    /// template, must name a declared inline output.
    pub outputs: Vec<VReg>,
    /// Implementations; `implementations[0].ops` is empty and its outputs equal `outputs`
    pub implementations: Vec<AltImpl>,
    /// Bind selected existing scalar memory-read operands instead of defining an output.
    pub address_bindings: Vec<AddressBinding>,
    /// Synthetic input reserved by the producer for an alternate implementation.
    pub conditional_scratch_input: Option<ConditionalScratchInput>,
}

/// Why an op of the expanded list may be absent.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Optional {
    /// Op of implementation `k` of group `g`
    Impl { g: usize, k: usize },
    /// Producer read only by optional ops: present iff one of these readers is (indices into
    /// the expanded list)
    Producer { readers: Vec<usize> },
}

/// The expanded op list and the optional status of each op.
#[derive(Clone, Debug, Default)]
pub struct Expansion {
    /// Program ops followed by every template op
    pub ops: Vec<SsaOp>,
    /// Number of program ops (template ops start here)
    pub program_len: usize,
    /// Per expanded op
    pub optional: Vec<Option<Optional>>,
    /// Extra reads of outputs: (template output VReg, reader index) for every outside reader of
    /// the group output it stands for (the reader's srcs name the inline VReg)
    pub output_reads: Vec<(VReg, usize)>,
    /// Scalar output aliases of a template's physical vector producer.
    pub(crate) lane_owners: HashMap<VReg, VReg>,
    /// Inline assembled vector names with a complete ordered packed alternate.
    pub(crate) assembled_outputs: HashMap<VReg, usize>,
    /// Lanes that occupy one contiguous allocation only in the stated arm.
    pub(crate) conditional_assemblies: Vec<ConditionalAssembly>,
    /// Preexisting scalar-written vector inputs used by gathered instructions. Their
    /// original contiguous allocation remains compulsory in either implementation.
    pub(crate) retained_assemblies: BTreeMap<VReg, Vec<VReg>>,
    /// Target read indexes with address uses guarded by an implementation literal.
    pub(crate) address_bindings: BTreeMap<usize, ExpandedAddressBinding>,
    /// Groups, as given
    pub groups: Vec<AltGroup>,
}

#[derive(Clone, Debug)]
pub(crate) struct ConditionalAssembly {
    pub alias: VReg,
    pub group: usize,
    pub implementation: usize,
    pub lanes: Vec<(VReg, usize)>,
}

impl Expansion {
    /// Expand a program with its groups. Errors name the violated invariant.
    ///
    /// # Arguments
    /// * `ops` - Program ops (dep_ids computed)
    /// * `groups` - Groups offered (empty: the expansion is the program, nothing optional)
    /// * `roots` - Ops that must stay (stores, live-outs): never optional producers
    /// * `vector_group_lanes` - Vector-group aliases used by the input program
    pub fn build(
        ops: &[SsaOp],
        groups: &[AltGroup],
        roots: &dyn Fn(&SsaOp) -> bool,
        vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    ) -> Result<Expansion, String> {
        let n = ops.len();
        let mut out = ops.to_vec();
        let mut optional: Vec<Option<Optional>> = vec![None; n];
        if groups.is_empty() {
            return Ok(Expansion { ops: out, program_len: n, optional, ..Default::default() });
        }
        let id_to_idx: HashMap<usize, usize> = ops.iter().enumerate().map(|(i, o)| (o.id, i)).collect();
        let mut used_ids: BTreeSet<usize> = ops.iter().map(|o| o.id).collect();
        let mut used_vregs: BTreeSet<VReg> = ops.iter().filter_map(|o| o.dest).collect();
        // Definer index (expanded) of every VReg of the program and the templates.
        let mut def: HashMap<VReg, usize> = ops.iter().enumerate().filter_map(|(i, o)| Some((o.dest?, i))).collect();
        let mut template_outputs: HashMap<VReg, Vec<(VReg, usize)>> = HashMap::new();
        let mut lane_owners = HashMap::new();
        let mut vector_lanes = HashMap::new();
        for (g, group) in groups.iter().enumerate() {
            if group.inline_ops.is_empty() {
                return Err(format!("group {}: no inline ops", g));
            }
            let k_count = group.implementations.len();
            if k_count < 2 {
                return Err(format!("group {}: fewer than two implementations", g));
            }
            if group.implementations[0].outputs != group.outputs || !group.implementations[0].ops.is_empty() {
                return Err(format!("group {}: implementation 0 must be the inline ops with the group outputs", g));
            }
            for (k, imp) in group.implementations.iter().enumerate() {
                if imp.outputs.iter().collect::<BTreeSet<_>>().len() != imp.outputs.len() {
                    return Err(format!("group {} implementation {}: duplicate output VReg", g, k));
                }
            }
            let inline: Vec<usize> = group
                .inline_ops
                .iter()
                .map(|id| {
                    id_to_idx
                        .get(id)
                        .copied()
                        .ok_or_else(|| format!("group {}: inline op {} not in the program", g, id))
                })
                .collect::<Result<_, _>>()?;
            let is_choice =
                |o: &SsaOp| matches!(o.opcode, crate::types::Opcode::ConstChoice | crate::types::Opcode::SelectChoice);
            if inline.iter().any(|&i| is_choice(&ops[i]))
                || group.implementations.iter().any(|imp| imp.ops.iter().any(is_choice))
            {
                return Err(format!(
                    "group {}: ConstChoice / SelectChoice ops cannot be in a group (they carry their own choice)",
                    g
                ));
            }
            for &i in &inline {
                if optional[i].is_some() {
                    return Err(format!("group {}: op {} is already in another group", g, ops[i].id));
                }
                optional[i] = Some(Optional::Impl { g, k: 0 });
            }
            for v in &group.outputs {
                match def.get(v) {
                    Some(&d) if inline.contains(&d) => {}
                    _ => return Err(format!("group {}: output {:?} is not defined by an inline op", g, v)),
                }
            }
            for (k, imp) in group.implementations.iter().enumerate().skip(1) {
                if imp.outputs.len() != group.outputs.len() {
                    return Err(format!("group {} implementation {}: output count differs", g, k));
                }
                if imp
                    .outputs
                    .iter()
                    .zip(&group.outputs)
                    .any(|(alternate, inline)| alternate.is_vector() != inline.is_vector())
                {
                    return Err(format!("group {} implementation {}: output width differs", g, k));
                }
                let start = out.len();
                for op in &imp.ops {
                    if !used_ids.insert(op.id) {
                        return Err(format!("group {} implementation {}: op id {} already used", g, k, op.id));
                    }
                    if let Some(d) = op.dest {
                        if !used_vregs.insert(d) {
                            return Err(format!("group {} implementation {}: VReg {:?} already defined", g, k, d));
                        }
                        def.insert(d, out.len());
                    }
                    out.push(op.clone());
                    optional.push(Some(Optional::Impl { g, k }));
                }
                for (j, &tv) in imp.outputs.iter().enumerate() {
                    let d = if let Some(&d) = def.get(&tv).filter(|&&d| d >= start) {
                        d
                    } else {
                        let mut owners =
                            vector_group_lanes.into_iter().flatten().filter(|(_, lanes)| lanes.contains(&tv));
                        let projection = owners.next().and_then(|(&owner, lanes)| {
                            let &d = def.get(&owner)?;
                            (owner.is_vector()
                                && tv.is_scalar()
                                && lanes.len() == crate::types::VLEN
                                && lanes.iter().all(VReg::is_scalar)
                                && lanes.iter().collect::<BTreeSet<_>>().len() == crate::types::VLEN
                                && d >= start
                                && owners.next().is_none()
                                && !def.contains_key(&tv)
                                && used_vregs.insert(tv))
                            .then_some((owner, lanes, d))
                        });
                        let Some((owner, lanes, d)) = projection else {
                            return Err(format!(
                                "group {g} implementation {k}: output {tv:?} not defined by its ops or a unique lane"
                            ));
                        };
                        lane_owners.insert(tv, owner);
                        vector_lanes.entry(owner).or_insert_with(|| lanes.clone());
                        d
                    };
                    template_outputs.entry(group.outputs[j]).or_default().push((tv, out[d].id));
                }
            }
        }
        // Look for readers only after appending every template: a group can consume another
        // group's output in any implementation, regardless of the order of the group table.
        let aliases = vector_group_lanes
            .map_or_else(ScratchAliases::default, |groups| ScratchAliases::new(groups, |v| def.contains_key(v)));
        let mut address_bindings = BTreeMap::new();
        for (g, group) in groups.iter().enumerate() {
            if group.address_bindings.is_empty() {
                continue;
            }
            if !group.outputs.is_empty()
                || group.implementations.len() != 2
                || !group.implementations[1].ops.is_empty()
                || group.inline_ops.len() != 1
            {
                return Err(format!(
                    "group {g}: address bindings require one inline address producer and an empty alternate"
                ));
            }
            let pack = id_to_idx[&group.inline_ops[0]];
            if !crate::kernel_builder::transform::loaded_address_field::replaceable_address_producer(&out[pack]) {
                return Err(format!("group {g}: address binding inline op must be a pure address producer"));
            }
            for binding in &group.address_bindings {
                let reader = id_to_idx
                    .get(&binding.reader_id)
                    .copied()
                    .ok_or_else(|| format!("group {g}: bound read {} is missing", binding.reader_id))?;
                let op = &out[reader];
                let [Operand::VReg(original)] = op.srcs.as_slice() else {
                    return Err(format!("group {g}: bound read requires one scratch address"));
                };
                let [owner] = aliases.resolve(&binding.field) else {
                    return Err(format!("group {g}: address field has no unique owner"));
                };
                let producer =
                    def.get(owner).copied().ok_or_else(|| format!("group {g}: address field has no producer"))?;
                if op.engine != Engine::Load
                    || !matches!(op.opcode, Opcode::Load | Opcode::Vload)
                    || op.keep_live.is_some()
                    || op.delta_vreg.is_some()
                    || op.trace_id.is_some()
                    || !original.is_scalar()
                    || !binding.field.is_scalar()
                    || aliases.resolve(original) != [out[pack].dest.ok_or("address pack has no result")?]
                    || !op.dep_ids.contains(&out[pack].id)
                    || producer >= reader
                    || out[producer].engine != Engine::Load
                    || out[producer].opcode != Opcode::Vload
                    || optional[producer].is_some()
                    || optional[reader].is_some()
                {
                    return Err(format!("group {g}: invalid inline address or existing packet field"));
                }
                let expanded =
                    ExpandedAddressBinding { group: g, reader, field: binding.field, owner: *owner, producer };
                if address_bindings.insert(reader, expanded).is_some() {
                    return Err(format!("group {g}: address of read {} already bound", op.id));
                }
            }
        }
        if !address_bindings.is_empty() {
            if out.iter().zip(&optional).any(|(op, presence)| {
                presence.is_some()
                    && (op.is_memory_op()
                        || crate::kernel_builder::emit_ssa::is_dce_root(op)
                        || op.live_out
                        || op.trace_id.is_some()
                        || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv))
            }) {
                return Err("address bindings cannot mix with optional effects".into());
            }
            materialize_memory_dependencies(&mut out[..n])?;
        }
        let mut value_readers: HashMap<VReg, Vec<usize>> = HashMap::new();
        let mut assembled_outputs = HashMap::new();
        let mut readers: Vec<Vec<usize>> = vec![Vec::new(); out.len()];
        for (i, op) in out.iter().enumerate() {
            let references = op
                .reads()
                .map(|v| (v, None))
                .chain(op.delta_vreg.map(|v| (v, Some("delta_vreg"))))
                .chain(op.keep_live.iter().flatten().map(|&v| (v, Some("keep_live"))));
            for (v, kind) in references {
                let owners = aliases.resolve(&v);
                // The binding validator above checked this exact reader, its sole
                // address operand, the inline producer and its RAW edge. The
                // alternate reads an existing field instead of a template output.
                if kind.is_none() && address_bindings.contains_key(&i) {
                    continue;
                }
                if kind.is_none() && owners == [v] {
                    let direct_readers = value_readers.entry(v).or_default();
                    if direct_readers.last() != Some(&i) {
                        direct_readers.push(i);
                    }
                    continue;
                }
                // An inline assembler may read all scalar outputs of one
                // group at once when each alternate is the same lane order
                // of one vector. Price each inline lane and the alternate
                // vector owner as the reaching definitions.
                if kind.is_none() && v.is_vector() && owners.len() == crate::types::VLEN {
                    if let Some(Optional::Impl { g, k: 0 }) = def.get(&owners[0]).and_then(|&d| optional[d].as_ref()) {
                        let group = &groups[*g];
                        if owners == group.outputs.as_slice()
                            && group.implementations.iter().skip(1).all(|implementation| {
                                lane_owners
                                    .get(&implementation.outputs[0])
                                    .is_some_and(|owner| vector_lanes.get(owner) == Some(&implementation.outputs))
                            })
                        {
                            assembled_outputs.insert(v, *g);
                            for &lane in owners {
                                value_readers.entry(lane).or_default().push(i);
                            }
                            continue;
                        }
                    }
                }
                for owner in owners {
                    let Some(&d) = def.get(owner) else { continue };
                    // A private scalar lane of an ordinary vector definition stays
                    // within its implementation. Its base and scratch lifetime are
                    // still those of the vector owner, never a group output rename.
                    if kind.is_none()
                        && owners.len() == 1
                        && owner.is_vector()
                        && !v.is_vector()
                        && optional[d] == optional[i]
                        && matches!(optional[d], Some(Optional::Impl { .. }))
                    {
                        if !op.dep_ids.contains(&out[d].id) {
                            return Err(format!("op {} lacks the RAW edge for its private vector lane {:?}", op.id, v));
                        }
                        readers[d].push(i);
                        continue;
                    }
                    // A scalar lane of a decomposed vector is a direct use of its
                    // vector owner. Treat declared group outputs exactly like direct
                    // vector reads, including the chosen template's dependencies.
                    if kind.is_none()
                        && owners.len() == 1
                        && owner.is_vector()
                        && !v.is_vector()
                        && matches!(optional[d], Some(Optional::Impl { g, k: 0 }) if groups[g].outputs.contains(owner))
                    {
                        let direct_readers = value_readers.entry(*owner).or_default();
                        if direct_readers.last() != Some(&i) {
                            direct_readers.push(i);
                        }
                        continue;
                    }
                    if let Some(Optional::Impl { g, k }) = optional[d] {
                        if kind.is_none() && optional[i] == optional[d] && out[i].dep_ids.contains(&out[d].id) {
                            readers[d].push(i);
                            continue;
                        }
                        return Err(format!(
                            "group {} implementation {}: op {} references {:?} through unsupported {} {:?}",
                            g,
                            k,
                            op.id,
                            owner,
                            kind.unwrap_or("vector-group alias"),
                            v
                        ));
                    }
                    readers[d].push(i);
                }
            }
        }
        let mut output_reads = Vec::new();
        for (d, owner) in optional.iter().enumerate() {
            let Some(Optional::Impl { g, k }) = owner else { continue };
            let Some(v) = out[d].dest else { continue };
            for &r in value_readers.get(&v).into_iter().flatten() {
                if optional[r] == *owner {
                    continue;
                }
                if *k != 0 || matches!(optional[r], Some(Optional::Impl { g: reader_group, .. }) if reader_group == *g)
                {
                    return Err(format!(
                        "group {} implementation {}: op {} reads private value {:?} from another implementation",
                        g, k, out[r].id, v
                    ));
                }
                let outputs = template_outputs.get(&v).ok_or_else(|| {
                    format!("group {}: op {} reads {:?}, which is not a declared output", g, out[r].id, v)
                })?;
                let inline_def_id = out[d].id;
                let vselect_only = out[r].vselect_only_deps.contains(&inline_def_id);
                out[r].dep_ids.insert(inline_def_id);
                for &(tv, def_id) in outputs {
                    out[r].dep_ids.insert(def_id);
                    if vselect_only {
                        out[r].vselect_only_deps.insert(def_id);
                    }
                    output_reads.push((tv, r));
                }
            }
        }
        // Optional producers, transitively: an op none of whose readers is mandatory.
        let idx_of: HashMap<usize, usize> = out.iter().enumerate().map(|(i, o)| (o.id, i)).collect();
        for (i, op) in out.iter().enumerate() {
            for d in op.dep_ids.iter().chain(&op.fma_only_deps) {
                if let Some(&p) = idx_of.get(d) {
                    readers[p].push(i);
                }
            }
        }
        for uses in &mut readers {
            uses.sort_unstable();
            uses.dedup();
        }
        let conditional_bank =
            groups.iter().any(|g| g.inline_ops.iter().any(|id| out[idx_of[id]].packet_bank_predicates.is_some()));
        // Track the demand cones of the marked mux implementations without changing
        // producer eligibility in independent alternative families.
        let mux_groups: Vec<_> = groups
            .iter()
            .map(|group| group.inline_ops.iter().any(|id| ops[id_to_idx[id]].parallel_mux_choice))
            .collect();
        let mut mux_demand: Vec<_> =
            optional.iter().map(|owner| matches!(owner, Some(Optional::Impl{g,..}) if mux_groups[*g])).collect();
        let mut named_tags = BTreeSet::new();
        let mut memory_order = BTreeSet::new();
        if conditional_bank || mux_groups.contains(&true) {
            // ALU encodings name suppliers by tag outside ordinary SSA operand reads.
            named_tags.extend(
                out.iter()
                    .flat_map(|op| op.const_alternatives.iter().flatten())
                    .flat_map(|encoding| encoding.dependencies()),
            );
        }
        if mux_groups.contains(&true) {
            memory_order
                .extend(out.iter().flat_map(|op| op.mem_deps.iter().flat_map(move |(source, _)| [*source, op.id])));
        }
        // Track structural arms reached through optional producer chains.
        let mut covered_arms = vec![BTreeMap::<usize, BTreeSet<usize>>::new(); out.len()];
        loop {
            let mut changed = false;
            for i in 0..out.len() {
                let op = &out[i];
                if optional[i].is_some()
                    || readers[i].is_empty()
                    || roots(op)
                    || op.keep_live.is_some()
                    || readers[i].iter().any(|&r| optional[r].is_none())
                {
                    continue;
                }
                let feeds_mux = readers[i].iter().any(|&r| mux_demand[r]);
                let literal = op.engine == Engine::Load
                    && matches!(op.srcs.as_slice(), [Operand::Imm(_)])
                    && op.dest.is_some_and(|v| v.is_scalar())
                    && op.mem_loc.is_none();
                let binary = literal
                    && op.opcode == Opcode::ConstChoice
                    && matches!(
                        op.const_alternatives.as_deref(),
                        Some([crate::types::ConstEncoding::Load, crate::types::ConstEncoding::AddImm { .. }])
                    );
                let pure = op.dest.is_some_and(|dest| pure_cse::supported(op, dest));
                if feeds_mux
                    && (op.live_out
                        || op.earliest_issue.is_some()
                        || (op.engine == Engine::Valu && op.opcode.can_shift_to_alu())
                        || memory_order.contains(&op.id)
                        || op.trace_id.is_some()
                        || op.produces_constant.is_some_and(|tag| named_tags.contains(&tag))
                        || !(pure || binary || (literal && op.opcode == Opcode::Const)))
                {
                    continue;
                }
                if op.opcode == Opcode::SelectChoice
                    || (op.opcode == Opcode::ConstChoice && (conditional_bank || !(feeds_mux && binary)))
                    || ((!address_bindings.is_empty() || conditional_bank) && (op.live_out || !pure))
                    || (conditional_bank
                        && (op.earliest_issue.is_some()
                            || op.produces_constant.is_some_and(|tag| named_tags.contains(&tag))))
                {
                    continue;
                }
                let mut covered: BTreeMap<usize, BTreeSet<usize>> = BTreeMap::new();
                for &r in &readers[i] {
                    match optional[r].as_ref().expect("every reader is optional") {
                        Optional::Impl { g, k } => {
                            covered.entry(*g).or_default().insert(*k);
                        }
                        Optional::Producer { .. } => {
                            for (&g, arms) in &covered_arms[r] {
                                covered.entry(g).or_default().extend(arms);
                            }
                        }
                    }
                }
                if covered.iter().any(|(&g, ks)| ks.len() == groups[g].implementations.len()) {
                    continue;
                }
                covered_arms[i] = covered;
                optional[i] = Some(Optional::Producer { readers: readers[i].clone() });
                mux_demand[i] = feeds_mux;
                changed = true;
            }
            if !changed {
                break;
            }
        }
        if !address_bindings.is_empty() {
            let template_edges: BTreeSet<_> = output_reads
                .iter()
                .map(|(value, reader)| (*reader, out[def[lane_owners.get(value).unwrap_or(value)]].id))
                .collect();
            // Rebinding can detach any ancestor of the arithmetic output,
            // even one still needed by an unrelated mandatory reader.
            let mut ancestors = BTreeSet::new();
            let mut pending: Vec<_> = groups
                .iter()
                .filter(|group| !group.address_bindings.is_empty())
                .map(|group| idx_of[&group.inline_ops[0]])
                .collect();
            while let Some(index) = pending.pop() {
                if ancestors.insert(index) {
                    pending.extend(
                        out[index]
                            .dep_ids
                            .iter()
                            .chain(&out[index].fma_only_deps)
                            .filter_map(|id| idx_of.get(id).copied()),
                    );
                }
            }
            for (reader, op) in out.iter().enumerate() {
                let can_lose_order = |id| {
                    ancestors.contains(&reader)
                        || optional[reader].is_some()
                        || idx_of.get(&id).is_some_and(|&producer| optional[producer].is_some())
                };
                let data_edges: BTreeSet<_> =
                    aliases.reads(op).filter_map(|value| def.get(&value).map(|&producer| out[producer].id)).collect();
                let removes_explicit = op.dep_ids.iter().find(|&&id| {
                    can_lose_order(id) && !data_edges.contains(&id) && !template_edges.contains(&(reader, id))
                });
                let removes_memory = op.mem_deps.iter().find(|&&(id, _)| can_lose_order(id)).map(|(id, _)| id);
                if let Some(id) = removes_explicit.or(removes_memory) {
                    return Err(format!("address binding would remove explicit precedence {id} -> {}", op.id));
                }
            }
        }
        let mut conditional_assemblies = Vec::new();
        let mut retained_assemblies = BTreeMap::new();
        for (g, group) in groups.iter().enumerate() {
            if group.conditional_scratch_input.is_none() {
                continue;
            }
            // A group of scalar definitions occupies one vector allocation even if
            // the last consumer reads just one lane. Locate its ordered alias.
            let inline_alias = vector_group_lanes
                .into_iter()
                .flatten()
                .filter(|(owner, lanes)| !def.contains_key(owner) && *lanes == &group.outputs)
                .map(|(&owner, _)| owner)
                .min();
            if let Some(alias) = inline_alias.filter(|_| {
                group.implementations.iter().skip(1).all(|imp| {
                    imp.outputs
                        .first()
                        .and_then(|v| lane_owners.get(v))
                        .is_some_and(|owner| vector_lanes.get(owner) == Some(&imp.outputs))
                })
            }) {
                conditional_assemblies.push(ConditionalAssembly {
                    group: g,
                    implementation: 0,
                    alias,
                    lanes: group.outputs.iter().map(|&lane| (lane, def[&lane])).collect(),
                });
            }
            if let Some(ConditionalScratchInput { alias, implementation }) = group.conditional_scratch_input {
                let lanes = vector_group_lanes
                    .and_then(|groups| groups.get(&alias))
                    .filter(|lanes| {
                        alias.is_vector()
                            && !def.contains_key(&alias)
                            && lanes.len() == crate::types::VLEN
                            && lanes.iter().collect::<BTreeSet<_>>().len() == crate::types::VLEN
                    })
                    .ok_or_else(|| format!("group {g}: invalid conditional scratch assembly {alias:?}"))?;
                if implementation == 0
                    || !group.implementations.get(implementation).is_some_and(|imp| {
                        imp.ops.iter().any(|op| {
                            op.dest.is_some_and(|owner| vector_lanes.contains_key(&owner))
                                && op.reads().any(|input| input == alias)
                        })
                    })
                {
                    return Err(format!("group {g}: alternate {implementation} does not use scratch input {alias:?}"));
                }
                // The scalar fallback releases this contiguous allocation. A second vector
                // view or consumer outside this arm would still require it there.
                let shared_lanes = vector_group_lanes
                    .into_iter()
                    .flatten()
                    .any(|(&owner, words)| owner != alias && words.iter().any(|word| lanes.contains(word)));
                let outside_reader = out.iter().enumerate().any(|(i, op)| {
                    op.reads().chain(op.keep_live.iter().flatten().copied()).chain(op.delta_vreg).any(|v| v == alias)
                        && optional[i] != Some(Optional::Impl { g, k: implementation })
                });
                if shared_lanes || outside_reader {
                    return Err(format!("group {g}: conditional scratch input {alias:?} is shared outside its arm"));
                }
                for other in group.implementations[implementation].ops.iter().flat_map(SsaOp::reads) {
                    if other == alias || !other.is_vector() || def.contains_key(&other) {
                        continue;
                    }
                    if let Some(words) = vector_group_lanes.and_then(|groups| groups.get(&other)) {
                        if words.len() != crate::types::VLEN
                            || words.iter().any(|word| !word.is_scalar() || !def.contains_key(word))
                        {
                            return Err(format!("group {g}: invalid existing assembled operand {other:?}"));
                        }
                        retained_assemblies.insert(other, words.clone());
                    }
                }
                let writers = lanes
                    .iter()
                    .map(|&lane| {
                        let &d = def.get(&lane)?;
                        (lane.is_scalar()
                            && d < n
                            && optional[d].is_none()
                            && out[d].engine == Engine::Load
                            && out[d].opcode == Opcode::Load)
                            .then_some((lane, d))
                    })
                    .collect::<Option<_>>()
                    .ok_or_else(|| {
                        format!("group {g}: conditional scratch input {alias:?} needs mandatory scalar load writers")
                    })?;
                conditional_assemblies.push(ConditionalAssembly { group: g, implementation, alias, lanes: writers });
            }
        }
        Ok(Expansion {
            ops: out,
            program_len: n,
            optional,
            output_reads,
            lane_owners,
            assembled_outputs,
            conditional_assemblies,
            retained_assemblies,
            address_bindings,
            groups: groups.to_vec(),
        })
    }

    /// Canonical scratch owner of a selected scalar output lane.
    pub(crate) fn output_owner(&self, value: VReg) -> VReg {
        self.lane_owners.get(&value).copied().unwrap_or(value)
    }

    /// Shared SUB timing and scratch model reads fixed SSA definitions. Those
    /// definitions must remain present under every group choice.
    #[cfg(feature = "cpsat")]
    pub(crate) fn check_shared_subtractions(
        &self,
        groups: &[super::cse_groups::CseGroup],
        vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    ) -> Result<(), String> {
        let defs: HashMap<_, _> = self.ops.iter().enumerate().filter_map(|(i, op)| Some((op.dest?, i))).collect();
        let aliases = vector_group_lanes
            .map_or_else(ScratchAliases::default, |lanes| ScratchAliases::new(lanes, |v| defs.contains_key(v)));
        for group in groups {
            if defs.contains_key(&group.sub_temp_vreg) {
                return Err("alternative groups and shared CSE groups use the same temporary VReg".into());
            }
            if group
                .input_producers(&defs, &aliases)
                .iter()
                .chain(&group.consumer_indices)
                .any(|&i| self.optional.get(i).is_none_or(Option::is_some))
            {
                return Err("alternative groups overlap the mandatory definitions of shared CSE groups".into());
            }
        }
        Ok(())
    }

    /// True when some op is optional.
    pub fn any(&self) -> bool {
        self.optional.iter().any(Option::is_some)
    }

    /// The expanded ops with every data or memory edge touching an optional op removed.
    /// These bounds hold before choosing an implementation; the model guards the full edges.
    pub fn relaxed_ops(&self) -> Vec<SsaOp> {
        let opt_ids: BTreeSet<usize> =
            self.ops.iter().zip(&self.optional).filter(|(_, o)| o.is_some()).map(|(op, _)| op.id).collect();
        let mut out = self.ops.clone();
        for (i, op) in out.iter_mut().enumerate() {
            if self.optional[i].is_some() {
                op.dep_ids.clear();
                op.vselect_only_deps.clear();
                op.fma_only_deps.clear();
                op.mem_deps.clear();
            } else {
                op.dep_ids.retain(|d| !opt_ids.contains(d));
                op.vselect_only_deps.retain(|d| !opt_ids.contains(d));
                op.fma_only_deps.retain(|d| !opt_ids.contains(d));
                op.mem_deps.retain(|(d, _)| !opt_ids.contains(d));
            }
        }
        out
    }

    /// Fewest `engine` ops any choice issues for the optional ops: per group the minimum over
    /// implementations (optional producers count 0). A lower bound for the capacity floor.
    pub fn min_optional_demand(&self, engine: crate::types::Engine) -> i64 {
        let mut per: BTreeMap<(usize, usize), i64> = BTreeMap::new();
        for (i, o) in self.optional.iter().enumerate() {
            if let Some(Optional::Impl { g, k }) = o {
                if self.ops[i].engine == engine {
                    *per.entry((*g, *k)).or_default() += 1;
                }
            }
        }
        self.groups
            .iter()
            .enumerate()
            .map(|(g, group)| {
                (0..group.implementations.len()).map(|k| per.get(&(g, k)).copied().unwrap_or(0)).min().unwrap_or(0)
            })
            .sum()
    }

    /// Count of optional ops per engine (left out of the mandatory counts).
    pub fn optional_count(&self, engine: crate::types::Engine) -> i64 {
        self.ops.iter().zip(&self.optional).filter(|(op, o)| o.is_some() && op.engine == engine).count() as i64
    }
}

/// Literals of the groups in a CP-SAT model.
#[cfg(feature = "cpsat")]
pub(crate) struct AltVars {
    /// Per group, one literal per implementation (exactly one true)
    pub(crate) u: Vec<Vec<cp_sat::builder::BoolVar>>,
    /// Per expanded op: its presence literal when it is optional
    pub(crate) presence: Vec<Option<cp_sat::builder::BoolVar>>,
    /// Per expanded op: present in the hint (implementation 0 chosen everywhere)
    pub(crate) hinted: Vec<bool>,
}

#[cfg(feature = "cpsat")]
impl AltVars {
    /// Create the literals, their constraints (exactly one implementation per group; an optional
    /// producer is present iff one of its readers is) and their hint (implementation 0, every
    /// producer present iff a reader is present in the hint).
    pub(crate) fn create(
        model: &mut cp_sat::builder::CpModelBuilder,
        exp: &Expansion,
        fixed: Option<&[usize]>,
        joint: bool,
    ) -> AltVars {
        let u: Vec<Vec<_>> = exp
            .groups
            .iter()
            .enumerate()
            .map(|(g, group)| {
                (0..group.implementations.len())
                    .map(|k| model.new_bool_var_with_name(format!("alt_{}_{}", g, k)))
                    .collect()
            })
            .collect();
        for (g, lits) in u.iter().enumerate() {
            let c = model.add_exactly_one(lits.iter().copied());
            model.set_constraint_name(c, &format!("alt_one_{}", g));
            for (k, &b) in lits.iter().enumerate() {
                model.add_hint(b, i64::from(k == fixed.map_or(0, |choices| choices[g])));
            }
        }
        let mut presence: Vec<Option<cp_sat::builder::BoolVar>> = vec![None; exp.ops.len()];
        let mut hinted: Vec<bool> = vec![true; exp.ops.len()];
        for (i, o) in exp.optional.iter().enumerate() {
            match o {
                Some(Optional::Impl { g, k }) => {
                    presence[i] = Some(u[*g][*k]);
                    hinted[i] = *k == fixed.map_or(0, |choices| choices[*g]);
                }
                Some(Optional::Producer { .. }) => {
                    presence[i] = Some(model.new_bool_var_with_name(format!("alt_present_{}", i)));
                }
                None => {}
            }
        }
        // Producers' hints: present iff a reader is (readers may be producers: iterate).
        loop {
            let mut changed = false;
            for (i, o) in exp.optional.iter().enumerate() {
                if let Some(Optional::Producer { readers }) = o {
                    let h = readers.iter().any(|&r| hinted[r]);
                    if hinted[i] != h {
                        hinted[i] = h;
                        changed = true;
                    }
                }
            }
            if !changed {
                break;
            }
        }
        let vars = AltVars { u, presence, hinted };
        if !joint {
            vars.add_producer_constraints(model, exp, None);
        }
        vars
    }

    pub(crate) fn add_producer_constraints(
        &self,
        model: &mut cp_sat::builder::CpModelBuilder,
        exp: &Expansion,
        joint: Option<&super::vector_const_choice::GroupOperands>,
    ) {
        use cp_sat::builder::LinearExpr;
        for (i, o) in exp.optional.iter().enumerate() {
            if let Some(Optional::Producer { readers }) = o {
                let p = self.presence[i].expect("producer literal");
                let mut sum = LinearExpr::default();
                for &r in readers {
                    if joint.is_some_and(|j| j.replaced.contains(&(i, r))) {
                        continue;
                    }
                    let pr = self.presence[r].expect("a producer's ordinary readers are optional");
                    let c = model.add_implication(pr, p);
                    model.set_constraint_name(c, &format!("alt_needed_{}_{}", i, r));
                    sum = sum + LinearExpr::from(pr);
                }
                if let Some(joint) = joint {
                    for (_, uses) in joint.reads.range((i, 0)..=(i, usize::MAX)) {
                        for &(read, _) in uses {
                            sum = sum + LinearExpr::from(read);
                        }
                    }
                }
                let c = model.add_le(LinearExpr::from(p), sum);
                model.set_constraint_name(c, &format!("alt_unneeded_{}", i));
                model.add_hint(p, i64::from(self.hinted[i]));
            }
        }
    }

    /// Enforce constraint `c` only when every optional op among `idxs` is present.
    pub(crate) fn enforce(
        &self,
        model: &mut cp_sat::builder::CpModelBuilder,
        c: cp_sat::builder::Constraint,
        idxs: &[usize],
    ) {
        let lits: Vec<_> = idxs.iter().filter_map(|&i| self.presence.get(i).copied().flatten()).collect();
        if !lits.is_empty() {
            model.only_enforce_if(c, lits);
        }
    }

    /// The choice in a solution.
    pub(crate) fn resolution(&self, exp: &Expansion, response: &cp_sat::proto::CpSolverResponse) -> AltResolution {
        AltResolution {
            chosen: self
                .u
                .iter()
                .map(|lits| lits.iter().position(|b| b.solution_value(response)).unwrap_or(0))
                .collect(),
            absent_producers: exp
                .optional
                .iter()
                .enumerate()
                .filter(|(i, o)| {
                    matches!(o, Some(Optional::Producer { .. }))
                        && !self.presence[*i].expect("producer literal").solution_value(response)
                })
                .map(|(i, _)| i)
                .collect(),
        }
    }
}

/// The choice a solve made.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct AltResolution {
    /// Chosen implementation per group
    pub chosen: Vec<usize>,
    /// Expanded indices of the optional producers that are absent
    pub absent_producers: BTreeSet<usize>,
}

/// The resolution of a choice made without a schedule (the greedy-only resolver,
/// `kernel_builder::pipeline::passes::resolve_alt_groups`): implementation `chosen[g]` for
/// group `g`, and every optional producer absent unless some present op reads it. Presence of
/// producers is computed to a fixpoint, so a producer read only by absent producers is absent.
///
/// # Returns
/// `Err` when `chosen` has the wrong length or names an implementation a group does not have.
pub fn unplaced_resolution(exp: &Expansion, chosen: &[usize]) -> Result<AltResolution, String> {
    if chosen.len() != exp.groups.len() {
        return Err(format!("{} choices for {} groups", chosen.len(), exp.groups.len()));
    }
    for (g, (&k, group)) in chosen.iter().zip(&exp.groups).enumerate() {
        if k >= group.implementations.len() {
            return Err(format!("group {}: no implementation {}", g, k));
        }
    }
    let mut present: Vec<bool> = exp
        .optional
        .iter()
        .map(|o| match o {
            Some(Optional::Impl { g, k }) => chosen[*g] == *k,
            _ => true,
        })
        .collect();
    loop {
        let mut changed = false;
        for (i, o) in exp.optional.iter().enumerate() {
            if let Some(Optional::Producer { readers }) = o {
                if present[i] && !readers.iter().any(|&r| present[r]) {
                    present[i] = false;
                    changed = true;
                }
            }
        }
        if !changed {
            break;
        }
    }
    let absent_producers = exp
        .optional
        .iter()
        .enumerate()
        .filter(|(i, o)| matches!(o, Some(Optional::Producer { .. })) && !present[*i])
        .map(|(i, _)| i)
        .collect();
    Ok(AltResolution { chosen: chosen.to_vec(), absent_producers })
}

/// Which expanded ops are present under a resolution (the same rule `resolve` applies).
pub fn present_ops(exp: &Expansion, res: &AltResolution) -> Vec<bool> {
    exp.optional
        .iter()
        .enumerate()
        .map(|(i, o)| match o {
            Some(Optional::Impl { g, k }) => res.chosen.get(*g) == Some(k),
            Some(Optional::Producer { .. }) => !res.absent_producers.contains(&i),
            None => true,
        })
        .collect()
}

/// Rewrite the program to the choice: drop the inline ops of every group whose implementation
/// k > 0 was chosen, splice in that implementation's ops (cycles from `cycles`, indexed like
/// the expansion) right after the group's last inline op, rename each template output VReg to
/// the group output, and drop absent optional producers. Readers' `dep_ids` are rewritten from
/// the inline definers to the chosen ones.
pub fn resolve(exp: &Expansion, cycles: &[i32], res: &AltResolution) -> Result<Vec<SsaOp>, String> {
    let mut present = vec![true; exp.ops.len()];
    for (i, o) in exp.optional.iter().enumerate() {
        match o {
            Some(Optional::Impl { g, k }) => present[i] = res.chosen.get(*g) == Some(k),
            Some(Optional::Producer { .. }) => present[i] = !res.absent_producers.contains(&i),
            None => {}
        }
    }
    let mut rename: HashMap<VReg, VReg> = HashMap::new();
    let mut redirected_reads = HashMap::new();
    let mut def_of_output: HashMap<VReg, usize> = HashMap::new(); // group output -> chosen definer id
    let idx_of: HashMap<usize, usize> = exp.ops.iter().enumerate().map(|(i, o)| (o.id, i)).collect();
    for (g, group) in exp.groups.iter().enumerate() {
        let k = *res.chosen.get(g).ok_or_else(|| format!("group {}: no choice", g))?;
        let imp = group.implementations.get(k).ok_or_else(|| format!("group {}: no implementation {}", g, k))?;
        for (j, &tv) in imp.outputs.iter().enumerate() {
            if k > 0 {
                if exp.output_owner(tv) != tv {
                    redirected_reads.insert(group.outputs[j], tv);
                    continue;
                }
                rename.insert(tv, group.outputs[j]);
                let d = exp.ops.iter().position(|o| o.dest == Some(tv)).expect("template output defined");
                def_of_output.insert(group.outputs[j], exp.ops[d].id);
            }
        }
    }
    for (&inline, &g) in &exp.assembled_outputs {
        let k = res.chosen[g];
        if k > 0 {
            let lane = exp.groups[g].implementations[k].outputs[0];
            redirected_reads.insert(inline, exp.output_owner(lane));
        }
    }
    // Order: program order, each chosen implementation's ops right after its group's last
    // inline op (templates are appended to the expansion; keep emission order for the passes
    // after scheduling).
    let mut order: Vec<usize> = Vec::with_capacity(exp.ops.len());
    let mut after: HashMap<usize, Vec<usize>> = HashMap::new(); // program index -> template indices
    for (g, group) in exp.groups.iter().enumerate() {
        let last = group.inline_ops.iter().filter_map(|id| idx_of.get(id)).copied().max().expect("inline ops");
        let tmpl: Vec<usize> = (exp.program_len..exp.ops.len())
            .filter(|&i| matches!(exp.optional[i], Some(Optional::Impl { g: gg, .. }) if gg == g))
            .collect();
        after.entry(last).or_default().extend(tmpl);
    }
    for i in 0..exp.program_len {
        order.push(i);
        if let Some(t) = after.get(&i) {
            order.extend(t.iter().copied());
        }
    }
    // A compiler may reserve shared pure setup at the end of the inline
    // program to keep original hint indices. Once a chosen template reads
    // that setup, restore its def-before-use order without moving memory ops.
    let mut seen = vec![None; exp.ops.len()];
    let mut ordered = Vec::with_capacity(order.len());
    for i in order {
        place_optional_setup(i, exp, &idx_of, &present, &mut seen, &mut ordered)?;
    }
    let mut out: Vec<SsaOp> = Vec::with_capacity(exp.ops.len());
    for i in ordered {
        let op = &exp.ops[i];
        if !present[i] {
            continue;
        }
        let mut op = op.clone();
        op.cycle = cycles.get(i).copied().unwrap_or(op.cycle);
        if let Some(d) = op.dest {
            if let Some(&r) = rename.get(&d) {
                op.dest = Some(r);
            }
        }
        for src in op.srcs.iter_mut() {
            if let crate::types::Operand::VReg(v) = src {
                if let Some(&r) = redirected_reads.get(v).or_else(|| rename.get(v)) {
                    *v = r;
                }
            }
        }
        // Keep only dep edges to present definers; reads of a group output follow the choice.
        let is_present = |d: &usize| idx_of.get(d).is_some_and(|&p| present[p]);
        op.dep_ids.retain(is_present);
        op.vselect_only_deps.retain(is_present);
        op.fma_only_deps.retain(is_present);
        op.mem_deps.retain(|(d, _)| is_present(d));
        if let Some(binding) = exp.address_bindings.get(&i).filter(|binding| res.chosen[binding.group] == 1) {
            op.srcs[0] = Operand::VReg(binding.field);
            op.dep_ids.insert(exp.ops[binding.producer].id);
        }
        for v in op.reads().collect::<Vec<_>>() {
            if let Some(&id) = def_of_output.get(&v) {
                op.dep_ids.insert(id);
            }
        }
        out.push(op);
    }
    // Every read must have a present definer (or none in the program: live-ins, zero).
    let defined: HashMap<VReg, usize> = out.iter().filter_map(|o| Some((o.dest?, o.id))).collect();
    let program_defs: BTreeSet<VReg> = exp.ops.iter().filter_map(|o| o.dest).collect();
    for op in &out {
        for v in op.reads() {
            if program_defs.contains(&v) && !defined.contains_key(&v) && !rename.values().any(|&r| r == v) {
                return Err(format!("op {} reads {:?}, whose definer is absent", op.id, v));
            }
        }
    }
    Ok(out)
}

fn place_optional_setup(
    i: usize,
    exp: &Expansion,
    idx_of: &HashMap<usize, usize>,
    present: &[bool],
    seen: &mut [Option<bool>],
    order: &mut Vec<usize>,
) -> Result<(), String> {
    if !present[i] || seen[i] == Some(true) {
        return Ok(());
    }
    if seen[i] == Some(false) {
        return Err(format!("cycle through optional setup at op {}", exp.ops[i].id));
    }
    seen[i] = Some(false);
    let op = &exp.ops[i];
    for &d in &op.dep_ids {
        let Some(&j) = idx_of.get(&d) else { continue };
        if !present[j] || seen[j] == Some(true) || !matches!(exp.optional[j], Some(Optional::Producer { .. })) {
            continue;
        }
        let setup = &exp.ops[j];
        if !setup.mem_deps.is_empty()
            || !matches!(
                (setup.engine, setup.opcode),
                (crate::types::Engine::Alu | crate::types::Engine::Valu, _)
                    | (crate::types::Engine::Load, crate::types::Opcode::Const)
            )
        {
            continue;
        }
        place_optional_setup(j, exp, idx_of, present, seen, order)?;
    }
    order.push(i);
    seen[i] = Some(true);
    Ok(())
}

/// Apply a whole-kernel solve's alternative-group choice to the builder's program: rebuild the
/// expansion the solve used, resolve it with the solve's cycles (program ops then template ops)
/// and rebuild `vreg_def`. Move the exported constraint rows to the same index space as
/// the resolved operations and their cycles. A no-op without groups.
pub fn apply_resolution(
    ops: &mut Vec<SsaOp>,
    vreg_def: &mut HashMap<VReg, usize>,
    groups: &[AltGroup],
    vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    cycles: &[i32],
    resolution: Option<&AltResolution>,
    schedule_constraints: &mut Vec<ScheduleConstraint>,
    cse_groups: &mut Vec<super::cse_groups::CseGroup>,
) -> Result<(), String> {
    let Some(res) = resolution else { return Ok(()) };
    if groups.is_empty() {
        return Ok(());
    }
    let roots = |op: &SsaOp| matches!(op.engine, crate::types::Engine::Store) || op.trace_id.is_some();
    let exp = Expansion::build(ops, groups, &roots, vector_group_lanes)?;
    let taken = res.chosen.iter().filter(|&&k| k > 0).count();
    eprintln!(
        "Alternative groups (CP-SAT): {} of {} groups on another implementation, {} optional producers absent",
        taken,
        groups.len(),
        res.absent_producers.len()
    );
    let resolved = resolve(&exp, cycles, res)?;
    install_resolved(ops, vreg_def, vector_group_lanes, &exp, resolved, schedule_constraints, cse_groups)
}

pub(crate) fn install_resolved(
    ops: &mut Vec<SsaOp>,
    vreg_def: &mut HashMap<VReg, usize>,
    vector_group_lanes: Option<&HashMap<VReg, Vec<VReg>>>,
    exp: &Expansion,
    resolved: Vec<SsaOp>,
    schedule_constraints: &mut Vec<ScheduleConstraint>,
    cse_groups: &mut Vec<super::cse_groups::CseGroup>,
) -> Result<(), String> {
    let constraints = remap_resolved_constraints(schedule_constraints, &exp.ops, &resolved)?;
    if !cse_groups.is_empty() {
        let positions: HashMap<_, _> = resolved.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
        let old_to_new: Vec<_> = ops.iter().map(|op| positions.get(&op.id).copied()).collect();
        super::cse_groups::remap_cse_indices(cse_groups, &old_to_new)?;
    }
    *schedule_constraints = constraints;
    // Scalar aliases of a decomposed output shared the old vector definer.
    // Retarget those aliases to the chosen vector definer before removing old ids.
    if let Some(groups) = vector_group_lanes {
        let new_defs: HashMap<VReg, usize> = resolved.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
        for (vector, lanes) in groups {
            let Some(&new) = new_defs.get(vector) else { continue };
            let old = vreg_def.get(vector).copied();
            if old.is_none() && exp.lane_owners.values().any(|owner| owner == vector) {
                for &lane in lanes {
                    vreg_def.insert(lane, new);
                }
            } else if let Some(old) = old.filter(|&old| old != new) {
                for lane in lanes {
                    if vreg_def.get(lane) == Some(&old) {
                        vreg_def.insert(*lane, new);
                    }
                }
            }
        }
    }
    *ops = resolved;
    // Definers follow the choice; entries of absent ops go (vector-group aliases of present
    // definers stay).
    for op in ops.iter() {
        if let Some(d) = op.dest {
            vreg_def.insert(d, op.id);
        }
    }
    let present: BTreeSet<usize> = ops.iter().map(|o| o.id).collect();
    vreg_def.retain(|_, id| present.contains(id));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Engine, Opcode, Operand};

    fn op(id: usize, engine: Engine, opcode: Opcode, dest: Option<VReg>, srcs: &[VReg], deps: &[usize]) -> SsaOp {
        let mut o = SsaOp::new(id, engine, opcode, dest, srcs.iter().map(|&v| Operand::VReg(v)).collect());
        o.dep_ids.extend(deps.iter().copied());
        o
    }

    /// cond, t, f (loads); select inline as vselect (FLOW); template: d = t - f, fma(cond, d, f)
    /// (VALU); a store reads the select.
    fn program() -> (Vec<SsaOp>, AltGroup) {
        let v = VReg::vector;
        let ops = vec![
            op(1, Engine::Load, Opcode::Vload, Some(v(1)), &[], &[]),
            op(2, Engine::Load, Opcode::Vload, Some(v(2)), &[], &[]),
            op(3, Engine::Load, Opcode::Vload, Some(v(3)), &[], &[]),
            op(4, Engine::Flow, Opcode::Vselect, Some(v(4)), &[v(1), v(2), v(3)], &[1, 2, 3]),
            op(5, Engine::Store, Opcode::Vstore, None, &[v(4)], &[4]),
        ];
        let group = AltGroup {
            inline_ops: vec![4],
            outputs: vec![v(4)],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "vselect".into(), ops: vec![], outputs: vec![v(4)] },
                AltImpl {
                    name: "fma".into(),
                    ops: vec![
                        op(101, Engine::Valu, Opcode::Sub, Some(v(101)), &[v(2), v(3)], &[2, 3]),
                        op(102, Engine::Valu, Opcode::MultiplyAdd, Some(v(102)), &[v(1), v(101), v(3)], &[1, 101, 3]),
                    ],
                    outputs: vec![v(102)],
                },
            ],
        };
        (ops, group)
    }

    fn is_store(o: &SsaOp) -> bool {
        o.opcode == Opcode::Vstore
    }

    #[test]
    fn expansion_appends_templates_and_links_outside_readers() {
        let (ops, group) = program();
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        assert_eq!(exp.ops.len(), 7);
        assert_eq!(exp.optional[3], Some(Optional::Impl { g: 0, k: 0 }));
        assert_eq!(exp.optional[5], Some(Optional::Impl { g: 0, k: 1 }));
        assert!(exp.ops[4].dep_ids.contains(&102), "the store waits for the template definer when chosen");
        assert_eq!(exp.output_reads, vec![(VReg::vector(102), 4)]);
        assert!(exp.optional[0..3].iter().all(Option::is_none), "loads are read by both implementations");
        let relaxed = exp.relaxed_ops();
        assert!(relaxed[4].dep_ids.is_empty() && relaxed[3].dep_ids.is_empty() && relaxed[6].dep_ids.is_empty());
        assert_eq!(exp.min_optional_demand(Engine::Flow), 0);
        assert_eq!(exp.min_optional_demand(Engine::Valu), 0);
        assert_eq!(exp.optional_count(Engine::Valu), 2);
    }

    #[test]
    fn conditional_memory_edges_use_the_chosen_effects() {
        use crate::types::{MemEdgeKind, MemLocation, MemRegion};
        let (mut ops, mut group) = program();
        let block = MemLocation::block(MemRegion::Tree, 0, crate::types::VLEN as u32);
        let address = VReg::scalar(50);
        let mut stage = op(103, Engine::Store, Opcode::Vstore, None, &[address, VReg::vector(1)], &[1]);
        stage.mem_loc = Some(block);
        stage.mem_deps = vec![(2, MemEdgeKind::War)];
        group.implementations[1].ops.push(stage);
        ops[1].mem_loc = Some(block);
        ops[1].srcs = vec![Operand::VReg(address)];
        ops[4].mem_loc = Some(block);
        ops[4].srcs = vec![Operand::VReg(address), Operand::VReg(VReg::vector(4))];
        ops[4].mem_deps = vec![(2, MemEdgeKind::War), (103, MemEdgeKind::Waw)];

        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        let bounds = exp.relaxed_ops();
        assert_eq!(bounds[4].mem_deps, [(2, MemEdgeKind::War)]);
        assert!(bounds[7].mem_deps.is_empty());
        assert_eq!(exp.ops[7].mem_deps, [(2, MemEdgeKind::War)]);

        for selected in [0, 1] {
            let res = AltResolution { chosen: vec![selected], absent_producers: Default::default() };
            let resolved = resolve(&exp, &[0; 8], &res).unwrap();
            let observer = resolved.iter().find(|op| op.id == 5).unwrap();
            assert!(observer.mem_deps.contains(&(2, MemEdgeKind::War)));
            assert_eq!(observer.mem_deps.contains(&(103, MemEdgeKind::Waw)), selected == 1);
            assert_eq!(resolved.iter().any(|op| op.id == 103), selected == 1);
        }
    }

    #[test]
    fn relaxed_memory_dependencies_do_not_impose_inactive_windows() {
        use crate::types::MemEdgeKind::{Raw, War};

        let (mut ops, mut group) = program();
        let kept = ops[0].id;
        let inline = ops[3].id;
        let alternate = group.implementations[1].ops[0].id;
        ops[3].mem_deps = vec![(kept, Raw)];
        group.implementations[1].ops[0].mem_deps = vec![(kept, Raw)];
        ops[4].mem_deps = vec![(kept, War), (inline, Raw), (alternate, Raw)];
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        let relaxed = exp.relaxed_ops();
        assert_eq!(relaxed[4].mem_deps, [(kept, War)]);
        assert!(relaxed[3].mem_deps.is_empty());
        assert!(relaxed[5].mem_deps.is_empty());
        assert_eq!(exp.ops[4].mem_deps.len(), 3);
        for (k, active) in [inline, alternate].into_iter().enumerate() {
            let resolved =
                resolve(&exp, &[0; 7], &AltResolution { chosen: vec![k], absent_producers: BTreeSet::new() }).unwrap();
            assert_eq!(resolved.iter().find(|op| op.id == ops[4].id).unwrap().mem_deps, [(kept, War), (active, Raw)]);
        }
    }

    #[test]
    fn alternative_output_width_must_match_the_inline_output() {
        let (ops, mut group) = program();
        let scalar = VReg::scalar(102);
        group.implementations[1].ops[1].dest = Some(scalar);
        group.implementations[1].outputs[0] = scalar;
        let error = Expansion::build(&ops, &[group], &is_store, None).unwrap_err();
        assert!(error.contains("output width differs"), "{error}");
    }

    #[test]
    fn decomposed_output_lanes_follow_the_selected_vector_definer() {
        let (mut ops, group) = program();
        let vector = VReg::vector(4);
        let lanes: Vec<_> = (10..18).map(VReg::scalar).collect();
        let lane_map = HashMap::from([(vector, lanes.clone())]);
        ops[4] = op(5, Engine::Alu, Opcode::Add, Some(VReg::scalar(20)), &[lanes[0], lanes[0]], &[4]);
        let exp = Expansion::build(&ops, &[group.clone()], &|o| o.id == 5, Some(&lane_map)).unwrap();
        assert!(exp.ops[4].dep_ids.contains(&4));
        assert!(exp.ops[4].dep_ids.contains(&102));
        assert_eq!(exp.output_reads, vec![(VReg::vector(102), 4)]);
        let mut definitions = HashMap::from([(vector, 4)]);
        definitions.extend(lanes.iter().copied().map(|lane| (lane, 4)));
        let selection = AltResolution { chosen: vec![1], ..Default::default() };
        apply_resolution(
            &mut ops,
            &mut definitions,
            &[group],
            Some(&lane_map),
            &vec![0; exp.ops.len()],
            Some(&selection),
            &mut vec![],
            &mut vec![],
        )
        .unwrap();
        assert_eq!(definitions[&vector], 102);
        assert!(lanes.iter().all(|lane| definitions.get(lane) == Some(&102)));
        let reader = ops.iter().find(|o| o.id == 5).unwrap();
        assert_eq!(reader.dep_ids.iter().copied().collect::<Vec<_>>(), vec![102]);
    }

    #[test]
    fn producers_read_only_by_one_implementation_are_optional_transitively() {
        let (mut ops, mut group) = program();
        // a chain c1 -> c2 read only by the template's sub
        let v = VReg::vector;
        ops.insert(0, op(7, Engine::Load, Opcode::Vload, Some(v(7)), &[], &[]));
        ops.insert(1, op(8, Engine::Valu, Opcode::Add, Some(v(8)), &[v(7), v(7)], &[7]));
        group.implementations[1].ops[0] = op(101, Engine::Valu, Opcode::Sub, Some(v(101)), &[v(2), v(8)], &[2, 8]);
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        assert!(matches!(exp.optional[0], Some(Optional::Producer { .. })));
        assert!(matches!(exp.optional[1], Some(Optional::Producer { .. })));
    }

    #[test]
    fn unplaced_resolution_drops_producers_transitively_and_checks_choices() {
        let (mut ops, mut group) = program();
        // The chain c1 -> c2 is read only by implementation 1's sub (as in the test above).
        let v = VReg::vector;
        ops.insert(0, op(7, Engine::Load, Opcode::Vload, Some(v(7)), &[], &[]));
        ops.insert(1, op(8, Engine::Valu, Opcode::Add, Some(v(8)), &[v(7), v(7)], &[7]));
        group.implementations[1].ops[0] = op(101, Engine::Valu, Opcode::Sub, Some(v(101)), &[v(2), v(8)], &[2, 8]);
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();

        let keep = unplaced_resolution(&exp, &[0]).unwrap();
        assert_eq!(keep.absent_producers, BTreeSet::from([0, 1]), "both chain ops go when only the template read them");
        let take = unplaced_resolution(&exp, &[1]).unwrap();
        assert!(take.absent_producers.is_empty(), "the chosen template reads c2, which reads c1");
        let absent: Vec<_> =
            present_ops(&exp, &take).iter().zip(&exp.ops).filter(|(p, _)| !**p).map(|(_, o)| o.id).collect();
        assert_eq!(absent, vec![4], "only the inline op is absent when the template is chosen");
        let ids: Vec<_> = resolve(&exp, &vec![-1; exp.ops.len()], &keep).unwrap().iter().map(|o| o.id).collect();
        assert!(!ids.contains(&7) && !ids.contains(&8) && !ids.contains(&101));

        assert!(unplaced_resolution(&exp, &[]).is_err());
        assert!(unplaced_resolution(&exp, &[2]).is_err());
    }

    #[test]
    fn resolve_splices_the_chosen_implementation() {
        let (ops, group) = program();
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        let cycles = vec![0, 0, 1, 2, 4, 2, 3];
        let out = resolve(&exp, &cycles, &AltResolution { chosen: vec![1], ..Default::default() }).unwrap();
        assert_eq!(
            out.iter().map(|o| o.id).collect::<Vec<_>>(),
            vec![1, 2, 3, 101, 102, 5],
            "templates follow the group"
        );
        let fma = out.iter().find(|o| o.id == 102).unwrap();
        assert_eq!(fma.dest, Some(VReg::vector(4)), "the template output takes the group output VReg");
        let store = out.iter().find(|o| o.id == 5).unwrap();
        assert_eq!(store.dep_ids.iter().copied().collect::<Vec<_>>(), vec![102]);
        let keep = resolve(&exp, &cycles, &AltResolution { chosen: vec![0], ..Default::default() }).unwrap();
        assert_eq!(keep.iter().map(|o| o.id).collect::<Vec<_>>(), vec![1, 2, 3, 4, 5]);
        assert_eq!(keep[4].dep_ids.iter().copied().collect::<Vec<_>>(), vec![4]);
    }

    #[test]
    fn a_selects_true_arm_stays_conditional_through_alternative_outputs() {
        let (mut ops, group) = program();
        let v = VReg::vector;
        let mut select = op(6, Engine::Flow, Opcode::SelectChoice, Some(v(6)), &[v(1), v(4), v(3)], &[1, 4, 3]);
        select.delta_vreg = Some(v(2));
        select.vselect_only_deps.insert(4);
        select.fma_only_deps.insert(2);
        ops[4].srcs[0] = Operand::VReg(v(6));
        ops[4].dep_ids = BTreeSet::from([6]);
        ops.insert(4, select);

        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        assert_eq!(exp.ops[4].vselect_only_deps, BTreeSet::from([4, 102]));
        assert_eq!(exp.output_reads, vec![(v(102), 4)]);
        assert!(exp.relaxed_ops()[4].vselect_only_deps.is_empty());

        let cycles = vec![0; exp.ops.len()];
        for (implementation, true_arm) in [(0, 4), (1, 102)] {
            let out =
                resolve(&exp, &cycles, &AltResolution { chosen: vec![implementation], ..Default::default() }).unwrap();
            let select = out.iter().find(|op| op.id == 6).unwrap();
            assert_eq!(select.vselect_only_deps, BTreeSet::from([true_arm]));
            assert_eq!(select.deps_of_chosen_form(false).collect::<BTreeSet<_>>(), BTreeSet::from([1, 3, true_arm]));
            assert_eq!(select.deps_of_chosen_form(true).collect::<BTreeSet<_>>(), BTreeSet::from([1, 2, 3]));
        }
    }

    #[test]
    fn invalid_groups_are_refused() {
        let (ops, mut group) = program();
        group.inline_ops = vec![99];
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("not in the program"));
        let (ops, mut group) = program();
        group.implementations[1].ops[1].id = 2;
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("already used"));
    }

    #[test]
    fn groups_require_inline_ops_and_distinct_outputs() {
        let (ops, mut group) = program();
        group.inline_ops.clear();
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("no inline ops"));

        let (mut ops, mut group) = program();
        let v = VReg::vector;
        ops.insert(4, op(6, Engine::Valu, Opcode::Xor, Some(v(6)), &[v(1), v(2)], &[1, 2]));
        group.inline_ops.push(6);
        group.outputs.push(v(6));
        group.implementations[0].outputs.push(v(6));
        group.implementations[1].outputs.push(v(102));
        assert!(Expansion::build(&ops, &[group], &is_store, None)
            .unwrap_err()
            .contains("implementation 1: duplicate output VReg"));
    }

    #[test]
    fn an_external_read_requires_a_declared_output() {
        let (ops, mut group) = program();
        group.outputs.clear();
        for implementation in &mut group.implementations {
            implementation.outputs.clear();
        }
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("op 5 reads VReg"));
    }

    #[test]
    fn external_readers_must_use_the_inline_output() {
        let (mut ops, group) = program();
        ops[4].srcs[0] = Operand::VReg(VReg::vector(102));
        ops[4].dep_ids = BTreeSet::from([102]);
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("reads private value"));
    }

    #[test]
    fn group_values_cannot_be_used_as_select_choice_deltas() {
        let (mut ops, group) = program();
        let v = VReg::vector;
        let mut select = op(6, Engine::Flow, Opcode::SelectChoice, Some(v(6)), &[v(1), v(2), v(3)], &[1, 2, 3]);
        select.delta_vreg = Some(v(4));
        ops.insert(4, select);
        ops[5].srcs[0] = Operand::VReg(v(6));
        ops[5].dep_ids = BTreeSet::from([6]);
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("unsupported delta_vreg"));
    }

    #[test]
    fn group_values_cannot_be_used_in_keep_live() {
        let (mut ops, group) = program();
        ops[4].srcs[0] = Operand::VReg(VReg::vector(2));
        ops[4].dep_ids = BTreeSet::from([2]);
        ops[4].keep_live = Some(vec![VReg::vector(4)]);
        assert!(Expansion::build(&ops, &[group], &is_store, None).unwrap_err().contains("unsupported keep_live"));
    }

    #[test]
    fn ordinary_values_are_kept_for_mandatory_implicit_readers() {
        let (mut ops, mut group) = program();
        let v = VReg::vector;
        ops.insert(0, op(7, Engine::Load, Opcode::Vload, Some(v(7)), &[], &[]));
        group.implementations[1].ops[0] = op(101, Engine::Valu, Opcode::Sub, Some(v(101)), &[v(2), v(7)], &[2, 7]);
        ops[5].keep_live = Some(vec![v(7)]);
        let exp = Expansion::build(&ops, &[group], &is_store, None).unwrap();
        assert_eq!(exp.optional[0], None);
    }

    #[test]
    fn assembled_vector_aliases_cannot_read_group_values() {
        let (mut ops, mut group) = program();
        let (vector, lane) = (VReg::vector(4), VReg::scalar(20));
        let aliases = HashMap::from([(vector, vec![lane])]);

        // A vector read refers to the group-defined lane of an assembled vector.
        ops[3].dest = Some(lane);
        ops[4].srcs[0] = Operand::VReg(vector);
        group.outputs = vec![lane];
        group.implementations[0].outputs = vec![lane];
        let alternate = VReg::scalar(102);
        group.implementations[1].ops[1].dest = Some(alternate);
        group.implementations[1].outputs = vec![alternate];
        assert!(Expansion::build(&ops, &[group], &is_store, Some(&aliases))
            .unwrap_err()
            .contains("unsupported vector-group alias"));
    }

    #[test]
    fn schedule_rows_follow_resolved_ops_after_removal_and_template_insertion() {
        use crate::schedule_constraints::{check_schedule_constraints, ScheduleConstraint::*};

        let (mut ops, group) = program();
        let v = VReg::vector;
        // This producer is only used by the inline op. Both are absent on implementation 1.
        ops[3].srcs[1] = Operand::VReg(v(7));
        ops[3].dep_ids.remove(&2);
        ops[3].dep_ids.insert(7);
        ops.insert(0, op(7, Engine::Load, Opcode::Vload, Some(v(7)), &[], &[]));
        let mut vreg_def = ops.iter().filter_map(|op| op.dest.map(|d| (d, op.id))).collect();
        let resolution = AltResolution { chosen: vec![1], absent_producers: BTreeSet::from([0]) };
        // Expanded IDs: [7, 1, 2, 3, 4, 5, 101, 102].
        let cycles = [0, 0, 0, 0, 1, 3, 1, 2];
        let mut rows = vec![
            Domain { idx: 0, lb: 0, ub: 1 },
            Domain { idx: 4, lb: 1, ub: 4 },
            Domain { idx: 6, lb: 1, ub: 2 },
            Precedence { consumer_idx: 4, dep_idx: 1, result_offset: 1, dep_is_shifted: false },
            Precedence { consumer_idx: 5, dep_idx: 4, result_offset: 1, dep_is_shifted: false },
            Precedence { consumer_idx: 5, dep_idx: 7, result_offset: 1, dep_is_shifted: false },
            Precedence { consumer_idx: 7, dep_idx: 1, result_offset: 0, dep_is_shifted: true },
            Ordering { before_idx: 0, after_idx: 5 },
            Ordering { before_idx: 1, after_idx: 4 },
            Ordering { before_idx: 1, after_idx: 7 },
        ];

        apply_resolution(
            &mut ops,
            &mut vreg_def,
            &[group],
            None,
            &cycles,
            Some(&resolution),
            &mut rows,
            &mut Vec::new(),
        )
        .unwrap();

        assert_eq!(ops.iter().map(|op| op.id).collect::<Vec<_>>(), [1, 2, 3, 101, 102, 5]);
        assert_eq!(
            rows,
            [
                Domain { idx: 3, lb: 1, ub: 2 },
                Precedence { consumer_idx: 5, dep_idx: 4, result_offset: 1, dep_is_shifted: false },
                Precedence { consumer_idx: 4, dep_idx: 0, result_offset: 0, dep_is_shifted: true },
                Ordering { before_idx: 0, after_idx: 4 },
            ]
        );
        let mut resolved_cycles: Vec<_> = ops.iter().map(|op| op.cycle).collect();
        assert!(check_schedule_constraints(&ops, &resolved_cycles, &HashMap::new(), &rows).is_ok());
        resolved_cycles[5] -= 1;
        let violation = check_schedule_constraints(&ops, &resolved_cycles, &HashMap::new(), &rows).unwrap_err();
        assert_eq!(violation.constraint, rows[1]);
    }
}

#[cfg(all(test, feature = "cpsat"))]
mod cpsat_tests {
    use super::*;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, SsaCpsatConfig, SsaCpsatHints};
    use crate::types::{Engine, Opcode, Operand};

    fn op(id: usize, engine: Engine, opcode: Opcode, dest: Option<VReg>, srcs: &[VReg], deps: &[usize]) -> SsaOp {
        let mut o = SsaOp::new(id, engine, opcode, dest, srcs.iter().map(|&v| Operand::VReg(v)).collect());
        o.dep_ids.extend(deps.iter().copied());
        o
    }

    /// Three loads; `n` selects of them, each stored. Inline: vselect (FLOW, one a cycle);
    /// implementation 1: sub + multiply_add (VALU).
    fn selects(n: usize) -> (Vec<SsaOp>, Vec<AltGroup>) {
        let v = VReg::vector;
        let mut ops = vec![
            op(1, Engine::Load, Opcode::Vload, Some(v(1)), &[], &[]),
            op(2, Engine::Load, Opcode::Vload, Some(v(2)), &[], &[]),
            op(3, Engine::Load, Opcode::Vload, Some(v(3)), &[], &[]),
        ];
        let mut groups = Vec::new();
        for s in 0..n {
            let (sel, st) = (10 + 2 * s, 11 + 2 * s);
            ops.push(op(sel, Engine::Flow, Opcode::Vselect, Some(v(sel as u32)), &[v(1), v(2), v(3)], &[1, 2, 3]));
            ops.push(op(st, Engine::Store, Opcode::Vstore, None, &[v(sel as u32)], &[sel]));
            let (sub, fma) = (100 + 2 * s, 101 + 2 * s);
            groups.push(AltGroup {
                inline_ops: vec![sel],
                outputs: vec![v(sel as u32)],
                conditional_scratch_input: None,
                address_bindings: Vec::new(),
                implementations: vec![
                    AltImpl { name: "vselect".into(), ops: vec![], outputs: vec![v(sel as u32)] },
                    AltImpl {
                        name: "fma".into(),
                        ops: vec![
                            op(sub, Engine::Valu, Opcode::Sub, Some(v(sub as u32)), &[v(2), v(3)], &[2, 3]),
                            op(
                                fma,
                                Engine::Valu,
                                Opcode::MultiplyAdd,
                                Some(v(fma as u32)),
                                &[v(1), v(sub as u32), v(3)],
                                &[1, sub, 3],
                            ),
                        ],
                        outputs: vec![v(fma as u32)],
                    },
                ],
            });
        }
        (ops, groups)
    }

    fn solve(ops: &[SsaOp], groups: Option<&[AltGroup]>) -> crate::cpsat_scheduler::SsaCpsatResult {
        schedule_ssa_cpsat(
            ops,
            SsaCpsatConfig { time_limit_secs: 10.0, verbose: false, ..Default::default() },
            SsaCpsatHints { alt_groups: groups, ..Default::default() },
            None,
        )
        .expect("validated")
        .expect("a solution")
    }

    /// Four vselects need four FLOW cycles; the multiply-add implementation runs them on the VALU.
    #[test]
    fn groups_let_the_solver_take_the_other_implementation() {
        let (ops, groups) = selects(4);
        let plain = solve(&ops, None);
        let offered = solve(&ops, Some(&groups));
        assert!(plain.alt_resolution.is_none());
        assert_eq!(plain.makespan, 7, "loads (2 a cycle), 4 vselects one a cycle, last store");
        assert_eq!(offered.makespan, 5, "loads, sub, multiply_add, stores (2 a cycle)");
        let res = offered.alt_resolution.clone().unwrap();
        assert!(res.chosen.iter().filter(|&&k| k == 1).count() >= 2, "{:?}", res.chosen);
        let exp = Expansion::build(&ops, &groups, &|o: &SsaOp| o.engine == Engine::Store, None).unwrap();
        let out = resolve(&exp, &offered.cycle_assignments, &res).unwrap();
        assert_eq!(
            out.iter().filter(|o| o.opcode == Opcode::Vselect).count(),
            res.chosen.iter().filter(|&&k| k == 0).count(),
            "a vselect stays exactly for the groups left inline"
        );
        let cycle: HashMap<usize, i32> = out.iter().map(|o| (o.id, o.cycle)).collect();
        for o in &out {
            for d in &o.dep_ids {
                assert!(
                    o.cycle >= cycle[d] + 1,
                    "op {} at {} before its producer {} at {}",
                    o.id,
                    o.cycle,
                    d,
                    cycle[d]
                );
            }
        }
    }

    /// A shared broadcast feeds an early store and a later arithmetic use. Three
    /// ordered memory operations keep another vector live between those uses.
    /// Both broadcasts read the same SSA scalar. The early store writes
    /// that scalar back into the first lane of the memory it updates.
    #[test]
    fn pure_recomputation_preserves_early_use_and_releases_shared_vector() {
        use crate::cpsat_scheduler::{CpsatStatus, CpsatTuning};
        let s = VReg::scalar;
        let v = VReg::vector;
        let mut address = op(1, Engine::Load, Opcode::Const, Some(s(1)), &[], &[]);
        address.srcs.push(Operand::Imm(0));
        let ops = vec![
            address,
            op(2, Engine::Load, Opcode::Load, Some(s(2)), &[s(1)], &[1]),
            op(3, Engine::Valu, Opcode::Vbroadcast, Some(v(3)), &[s(2)], &[2]),
            op(4, Engine::Store, Opcode::Vstore, None, &[s(1), v(3)], &[1, 3]),
            op(5, Engine::Load, Opcode::Vload, Some(v(5)), &[s(1)], &[1, 4]),
            op(6, Engine::Store, Opcode::Vstore, None, &[s(1), v(5)], &[1, 5]),
            op(7, Engine::Valu, Opcode::Add, Some(v(7)), &[v(3), v(3)], &[3, 6]),
            op(8, Engine::Store, Opcode::Vstore, None, &[s(1), v(7)], &[1, 7]),
        ];
        let run = |budget| {
            schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    deterministic_time_limit: Some(1.0),
                    scratch_budget: budget,
                    verbose: false,
                    force_zero_gap: true,
                    tuning: CpsatTuning { workers: 1, ..Default::default() },
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .expect("valid native input")
        };
        let shared = run(17).unwrap();
        assert!(matches!(shared.status, CpsatStatus::Optimal));
        assert_eq!(shared.makespan, 8);
        // Independent of solver status and of any horizon: every adjacent
        // operation has a strict precedence. Thus at the middle vector write
        // all prefix definitions with a strict suffix reader are live.
        assert!(ops.windows(2).all(|pair| pair[1].dep_ids.contains(&pair[0].id)));
        let middle = ops.iter().position(|op| op.opcode == Opcode::Vload).unwrap();
        let later_reads: BTreeSet<_> =
            ops[middle + 1..].iter().flat_map(|op| op.srcs.iter().filter_map(Operand::as_vreg)).collect();
        let overlapping: BTreeSet<_> =
            ops[..=middle].iter().filter_map(|op| op.dest).filter(|value| later_reads.contains(value)).collect();
        assert_eq!(overlapping, BTreeSet::from([s(1), v(3), v(5)]));
        let necessary_words: usize = overlapping.iter().map(|value| value.size()).sum();
        assert_eq!(necessary_words, 17);
        // The public scheduler returns None for all unsuccessful statuses.
        // The structural bound above proves infeasibility for this budget.
        assert!(run(10).is_none(), "solver returned a schedule below the proved scratch floor");
        // Exercise the ordinary whole-program pass; it must discover the
        // alternative from the SSA and the measured greedy scratch pressure.
        use crate::kernel_builder::pipeline::passes::{ComputeBoundsPass, CpSatSchedulePass, GreedySchedulePass};
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::SsaProgram;
        let vreg_def = ops.iter().filter_map(|op| op.dest.map(|v| (v, op.id))).collect();
        let mut ctx = PipelineContext::new(
            SsaProgram {
                ops,
                vreg_def,
                vreg_count: 9,
                const_alternatives: Vec::new(),
                zero_vreg: None,
                vector_group_lanes: HashMap::new(),
            },
            PipelineConfig::default(),
        );
        ctx.config.compiler.enable_valu_shift = false;
        ctx.config.compiler.scratch_size = 10;
        ctx.config.compiler.debug_ablations.disable_scratch_constraint = false;
        ctx.config.cpsat = Some(CpSatPipelineConfig {
            deterministic_time_limit: Some(1.0),
            force_zero_gap: true,
            verbose: false,
            tuning: CpsatTuning { workers: 1, random_seed: Some(0), ..Default::default() },
            ..Default::default()
        });
        ctx.run_pass(&ComputeBoundsPass).unwrap();
        ctx.run_pass(&GreedySchedulePass).unwrap();
        assert_eq!(ctx.greedy_metrics.peak_live, 17);
        assert_eq!(ctx.cpsat_scratch_budget(), 10);
        assert!(ctx.alt_groups.is_empty());
        ctx.run_pass(&CpSatSchedulePass).unwrap();
        assert!(ctx.alt_groups.is_empty(), "resolved offers contain retired operation IDs");
        let extra = ctx.cpsat_extra.as_ref().unwrap();
        let (stats, status) = extra.solve.as_ref().unwrap();
        assert_eq!(*status, CpsatStatus::Optimal);
        assert_eq!(ctx.final_metrics.cycles, 8);
        eprintln!(
            "automatic broadcast split: greedy peak {}, chosen makespan {}, deterministic time {}",
            ctx.greedy_metrics.peak_live, ctx.final_metrics.cycles, stats.deterministic_time
        );
        let resolved = ctx.ops.clone();
        let ids: Vec<_> = resolved.iter().map(|op| op.id).collect();
        assert_eq!(ids, [1, 2, 3, 4, 5, 6, 9, 10, 8]);
        assert!(resolved.iter().find(|o| o.id == 8).unwrap().dep_ids.contains(&10));
        assert!(resolved.iter().find(|o| o.id == 4).unwrap().dep_ids.contains(&3));
        // There is no reserved zero register in this fixture. Check actual
        // physical placement after the conditional reader has been removed.
        use crate::address_assign::{assign_addresses, verify_no_address_conflicts, AddressAssignConfig};
        let addresses =
            assign_addresses(&resolved, &AddressAssignConfig { start_addr: 0, budget: 10, ..Default::default() })
                .expect("valid allocated schedule");
        assert!(!addresses.budget_exceeded);
        assert_eq!(addresses.peak_live, 10);
        assert!(verify_no_address_conflicts(&addresses.live_intervals, &addresses.vreg_to_addr).is_empty());
        let lowered = crate::address_assign::lower_ssa_ops(&resolved, &addresses.vreg_to_addr).unwrap();
        for first in [0u32, 17, u32::MAX - 1] {
            let mut memory: Vec<_> = (0..16).map(|i| first.wrapping_add(i)).collect();
            let mut expected = memory.clone();
            expected[..8].fill(first.wrapping_mul(2));
            crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture(&lowered, &mut memory);
            assert_eq!(memory, expected);
        }
        ctx.run_pass(&CpSatSchedulePass).expect("repeat the public pass on its resolved program");
        assert!(ctx.alt_groups.is_empty());
        assert_eq!(ctx.final_metrics.cycles, 8);
        assert_eq!(ctx.ops.iter().map(|op| op.id).collect::<Vec<_>>(), ids);
    }

    #[test]
    fn optional_groups_keep_their_optimum_under_supported_makespan_rows() {
        use crate::cpsat_scheduler::{CpsatStatus, CpsatTuning, MakespanRows};
        use crate::debug_ablations::{BoundAblations, CpsatDebugAblations};

        let (ops, groups) = selects(4);
        for (makespan_rows, disable_makespan_floor) in
            [(MakespanRows::Floor, true), (MakespanRows::Floor, false), (MakespanRows::EngineLoad, false)]
        {
            let solved = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    time_limit_secs: 60.0,
                    deterministic_time_limit: Some(1.0),
                    verbose: false,
                    force_zero_gap: true,
                    tuning: CpsatTuning {
                        makespan_rows,
                        debug_ablations: CpsatDebugAblations {
                            bounds: BoundAblations { disable_makespan_floor, ..Default::default() },
                            ..Default::default()
                        },
                        workers: 1,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints { alt_groups: Some(&groups), ..Default::default() },
                None,
            )
            .expect("valid model")
            .expect("a solution");
            assert!(matches!(solved.status, CpsatStatus::Optimal));
            assert_eq!(solved.makespan, 5);
            assert!(solved.alt_resolution.unwrap().chosen.iter().filter(|&&k| k == 1).count() >= 2);
        }
    }

    #[test]
    fn fixed_graph_certificate_rejects_live_structural_choices() {
        use crate::cpsat_scheduler::config::CertifiedLowerBound;
        use crate::cpsat_scheduler::{CpsatStatus, CpsatTuning};

        let (ops, groups) = selects(4);
        let solve = |groups, makespan_lower_bound| {
            schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    deterministic_time_limit: Some(1.0),
                    verbose: false,
                    tuning: CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        makespan_lower_bound,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints { alt_groups: groups, ..Default::default() },
                None,
            )
        };
        // Three loads require two ticks. Four dependent FLOW selects and
        // one final store require five more on the original graph.
        let original = solve(None, None).unwrap().unwrap();
        assert_eq!((original.status, original.makespan, original.lb_cycles), (CpsatStatus::Optimal, 7, Some(7)));
        let open = solve(Some(&groups), None).unwrap().unwrap();
        assert_eq!((open.status, open.makespan, open.lb_cycles), (CpsatStatus::Optimal, 5, Some(5)));

        let certificate = CertifiedLowerBound { value: 7, certificate_sha256: None, ssa_sha256: None };
        let unchanged = solve(Some(&[]), Some(certificate.clone())).unwrap().unwrap();
        assert_eq!((unchanged.status, unchanged.makespan, unchanged.lb_cycles), (CpsatStatus::Optimal, 7, Some(7)));
        assert_eq!(
            solve(Some(&groups), Some(certificate)).unwrap_err(),
            "a certified makespan lower bound cannot be used with structural alternatives"
        );
    }

    #[test]
    fn alternative_groups_require_constant_makespan_rows() {
        use crate::cpsat_scheduler::{CpsatTuning, MakespanRows};

        let (ops, groups) = selects(1);
        for makespan_rows in [MakespanRows::Static, MakespanRows::FactoredStatic, MakespanRows::Bucketed] {
            let result = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig { tuning: CpsatTuning { makespan_rows, ..Default::default() }, ..Default::default() },
                SsaCpsatHints { alt_groups: Some(&groups), ..Default::default() },
                None,
            );
            assert_eq!(result.unwrap_err(), "alternative groups: use --cpsat-makespan-rows floor or engine_load");
        }
    }

    #[test]
    fn projected_floor_charges_slots_common_to_all_forms() {
        use crate::cpsat_scheduler::makespan_rows::{projected_bound, projected_paths, OpClasses, RowCaps, RowEngine};
        use std::collections::HashSet;

        let (ops, mut groups) = selects(4);
        for group in &mut groups {
            // Give the template the same FLOW work as the inline form so the window
            // contains one required FLOW slot per group.
            let implementation = &mut group.implementations[1];
            let id = implementation.ops[0].id;
            let dest = implementation.outputs[0];
            implementation.ops = vec![op(
                id,
                Engine::Flow,
                Opcode::Vselect,
                Some(dest),
                &[VReg::vector(1), VReg::vector(2), VReg::vector(3)],
                &[1, 2, 3],
            )];
        }
        let expansion = Expansion::build(&ops, &groups, &|o| o.engine == Engine::Store, None).unwrap();
        let empty = HashSet::new();
        let paths = projected_paths(&expansion.ops, Some(&expansion), &empty, &empty).unwrap();
        let classes = OpClasses { shiftable: &empty, eliminable_vbs: &empty };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let row = projected_bound(&expansion.ops, &paths, &classes, &caps, Some(&expansion), &empty).unwrap();
        assert_eq!((row.bound, row.engine, row.t, row.q), (6, RowEngine::Flow, 1, 1));
    }

    /// The model with groups contains the model without them.
    #[test]
    fn groups_never_lengthen_the_schedule() {
        for n in [1, 2, 3] {
            let (ops, groups) = selects(n);
            assert!(solve(&ops, Some(&groups)).makespan <= solve(&ops, None).makespan, "n = {}", n);
        }
    }

    #[test]
    fn warm_start_ignores_absent_templates() {
        let (ops, groups) = selects(4);
        // The three loads take two cycles. Each inline select takes a FLOW slot,
        // and its store issues in the next cycle. Eight absent VALU template ops
        // have placeholder cycle 0, above the six available VALU slots.
        let greedy_hints = [0, 0, 1, 2, 3, 3, 4, 4, 5, 5, 6];
        for scratch_pools in [false, true] {
            let solved = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig { time_limit_secs: 10.0, verbose: false, scratch_pools, ..Default::default() },
                SsaCpsatHints { greedy_hints: Some(&greedy_hints), alt_groups: Some(&groups), ..Default::default() },
                Some(true),
            )
            .expect("valid model")
            .expect("a solution");
            assert_eq!(solved.makespan, 5);
            assert!(solved.alt_resolution.is_some());
        }
    }

    #[test]
    fn constant_derivation_does_not_use_an_optional_definer() {
        use crate::types::{ConstChoiceEncoding, ConstEncoding};

        let v = VReg::scalar;
        let mut group_value = op(1, Engine::Load, Opcode::Const, Some(v(1)), &[], &[]);
        group_value.produces_constant = Some(11);
        let mut template = group_value.clone();
        template.id = 101;
        template.dest = Some(v(101));
        let group = AltGroup {
            inline_ops: vec![1],
            outputs: vec![v(1)],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "inline".into(), ops: vec![], outputs: vec![v(1)] },
                AltImpl { name: "template".into(), ops: vec![template], outputs: vec![v(101)] },
            ],
        };

        let mut derived = op(2, Engine::Load, Opcode::ConstChoice, Some(v(2)), &[], &[]);
        derived.produces_constant = Some(22);
        derived.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 22 },
            ConstEncoding::Add { a_value: 11, b_value: 11 },
        ]);
        let ops = vec![group_value, derived, op(3, Engine::Store, Opcode::Store, None, &[v(1), v(2)], &[1, 2])];
        let solved = solve(&ops, Some(&[group]));
        assert!(matches!(solved.const_choice_encoding[&2], ConstChoiceEncoding::Load | ConstChoiceEncoding::AddImm));
    }

    #[test]
    fn chosen_templates_wait_for_other_groups_chosen_outputs() {
        let v = VReg::vector;
        let mut ops = vec![
            op(1, Engine::Load, Opcode::Vload, Some(v(1)), &[], &[]),
            op(2, Engine::Load, Opcode::Vload, Some(v(2)), &[], &[]),
        ];
        let mut groups = Vec::new();
        // Each group XORs the input with the same mask three times inline, or once in the
        // template. The second group reads the first group's output in both implementations.
        for (input, output, template) in [(1, 5, 101), (5, 8, 102)] {
            let inline_ops: Vec<usize> = (output - 2..=output).collect();
            for (src, &id) in std::iter::once(input).chain(inline_ops.iter().copied()).zip(&inline_ops) {
                ops.push(op(id, Engine::Valu, Opcode::Xor, Some(v(id as u32)), &[v(src as u32), v(2)], &[src, 2]));
            }
            let output_vreg = v(output as u32);
            let template_vreg = v(template as u32);
            groups.push(AltGroup {
                inline_ops,
                outputs: vec![output_vreg],
                conditional_scratch_input: None,
                address_bindings: Vec::new(),
                implementations: vec![
                    AltImpl { name: "inline".into(), ops: vec![], outputs: vec![output_vreg] },
                    AltImpl {
                        name: "single xor".into(),
                        ops: vec![op(
                            template,
                            Engine::Valu,
                            Opcode::Xor,
                            Some(template_vreg),
                            &[v(input as u32), v(2)],
                            &[input, 2],
                        )],
                        outputs: vec![template_vreg],
                    },
                ],
            });
        }
        ops.push(op(9, Engine::Store, Opcode::Vstore, None, &[v(8)], &[8]));

        for reverse in [false, true] {
            if reverse {
                groups.reverse();
            }
            let exp = Expansion::build(&ops, &groups, &|o| o.engine == Engine::Store, None).unwrap();
            let reader = exp.ops.iter().position(|o| o.id == 102).unwrap();
            assert!(exp.ops[reader].dep_ids.contains(&101));
            assert!(exp.output_reads.contains(&(v(101), reader)));
            let solved = solve(&ops, Some(&groups));
            assert_eq!(solved.makespan, 4, "loads, producing XOR, consuming XOR, store");
            let res = solved.alt_resolution.unwrap();
            assert_eq!(res.chosen, vec![1, 1]);
            let out = resolve(&exp, &solved.cycle_assignments, &res).unwrap();
            let producer = out.iter().find(|o| o.id == 101).unwrap();
            let consumer = out.iter().find(|o| o.id == 102).unwrap();
            assert!(consumer.dep_ids.contains(&producer.id));
            assert!(consumer.cycle > producer.cycle);
        }
    }

    #[test]
    fn section_solve_does_not_expand_whole_kernel_groups() {
        let (ops, groups) = selects(1);
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig { time_limit_secs: 10.0, verbose: false, ..Default::default() },
            SsaCpsatHints { initial_live: Some(&[]), alt_groups: Some(&groups), ..Default::default() },
            None,
        )
        .expect("validated")
        .expect("a solution");
        assert!(result.alt_resolution.is_none());
        assert_eq!(result.cycle_assignments.len(), ops.len());
    }

    #[test]
    fn whole_kernel_solve_keeps_an_independent_shared_subtract_with_alternatives() {
        use crate::cpsat_scheduler::SelectChoiceMode;

        let (mut ops, groups) = selects(1);
        let v = VReg::vector;
        for id in [20, 21] {
            let mut select =
                op(id, Engine::Flow, Opcode::SelectChoice, Some(v(id as u32)), &[v(1), v(2), v(3)], &[1, 2, 3]);
            select.sub_temp_vreg = Some(v(200 + id as u32));
            ops.push(select);
            ops.push(op(id + 10, Engine::Store, Opcode::Vstore, None, &[v(id as u32)], &[id]));
        }
        let cse = crate::cpsat_scheduler::build_cse_groups(&ops);
        assert_eq!(cse.len(), 1);
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                select_choice_mode: SelectChoiceMode::ForceFma,
                deterministic_time_limit: Some(1.0),
                ..Default::default()
            },
            SsaCpsatHints { alt_groups: Some(&groups), cse_groups: Some(&cse), ..Default::default() },
            None,
        )
        .unwrap()
        .unwrap();
        assert!(result.alt_resolution.is_some());
        assert!(result.cse_group_results[0].sub_active);
    }

    #[test]
    fn whole_kernel_solve_refuses_shared_subtract_of_an_alternative_output() {
        let (mut ops, groups) = selects(1);
        let v = VReg::vector;
        for id in [20, 21] {
            let mut select =
                op(id, Engine::Flow, Opcode::SelectChoice, Some(v(id as u32)), &[v(1), v(10), v(2)], &[1, 10, 2]);
            select.sub_temp_vreg = Some(v(200 + id as u32));
            ops.push(select);
        }
        let cse = crate::cpsat_scheduler::build_cse_groups(&ops);
        assert_eq!(cse.len(), 1);
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig::default(),
            SsaCpsatHints { alt_groups: Some(&groups), cse_groups: Some(&cse), ..Default::default() },
            None,
        );
        assert!(result.unwrap_err().contains("shared CSE groups"));
    }
}
