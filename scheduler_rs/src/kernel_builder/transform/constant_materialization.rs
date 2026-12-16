//! Experimental SSA producer choices for constants and already-paid header lanes.

use std::collections::{BTreeMap, BTreeSet, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::{ConstChoiceMode, CseGroup, ValuShiftMode};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{ConstEncoding, EmissionPhase, Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::constant_dag;
use super::graph::SsaGraph;
use super::pure_cse::supported;
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::values::{MemoryLayout, ValueFacts};

/// Entry header literal promises must come from the caller's memory ABI.
/// Only a full, live, unmodified header read may provide its existing lanes.
pub(crate) fn offer(
    ctx: &mut PipelineContext,
    header: &[Option<u32>; VLEN],
    layout: MemoryLayout,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    offer_impl(ctx, header, layout, cse_groups, shift_hints, None, Recipes::Basic)
}

pub(crate) fn offer_shared(
    ctx: &mut PipelineContext,
    header: &[Option<u32>; VLEN],
    layout: MemoryLayout,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
    const_add_imm_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    offer_impl(ctx, header, layout, cse_groups, shift_hints, const_add_imm_hints, Recipes::Shared)
}

/// In the generic tag pass, an existing broadcast of a proved word can also
/// use a promised header lane. Its scalar literal may then disappear entirely.
/// Keep the two explicit constant policies' historical menus unchanged.
pub(crate) fn offer_tagged(
    ctx: &mut PipelineContext,
    header: &[Option<u32>; VLEN],
    layout: MemoryLayout,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
    const_add_imm_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    offer_impl(ctx, header, layout, cse_groups, shift_hints, const_add_imm_hints, Recipes::Tagged)
}

#[derive(PartialEq)]
enum Recipes {
    Basic,
    Shared,
    Tagged,
}

fn offer_impl(
    ctx: &mut PipelineContext,
    header: &[Option<u32>; VLEN],
    layout: MemoryLayout,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
    const_add_imm_hints: Option<&HashSet<usize>>,
    recipes: Recipes,
) -> Result<usize, String> {
    let shared = recipes != Recipes::Basic;
    let trace = shared && std::env::var_os("CPSAT_CONSTANT_DAG_TRACE").is_some();
    if ctx.subprogram.is_some()
        || !ctx.alt_groups.is_empty()
        || ctx
            .ops
            .iter()
            .any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Barrier))
    {
        return Ok(0);
    }
    let Some(zero) = ctx.zero_vreg.filter(|v| v.is_scalar()) else { return Ok(0) };
    // Memory bounds must only see real operand roles. The emitter's
    // self-comparison is a legal vector read from the same scratch span twice,
    // so that exact exceptional shape still returns one in every lane.
    let zero_self_comparison = |op: &SsaOp| {
        op.engine == Engine::Valu
            && op.opcode == Opcode::Eq
            && op.dest.is_some_and(|dest| dest.is_vector())
            && op.srcs == [Operand::VReg(zero), Operand::VReg(zero)]
    };
    if let Some(op) = ctx.ops.iter().find(|op| !valid_operand_kinds(op) && !zero_self_comparison(op)) {
        if trace {
            eprintln!("constant DAG: role refusal id={} {:?} {:?} {:?}", op.id, op.engine, op.opcode, op.srcs);
        }
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() || graph.def_index(zero).is_some() {
        return Ok(0);
    }
    let facts = ValueFacts::uniform_words(&graph, Some(zero));
    // The address and uniform-word facts use nominal ConstChoice values.
    // Prove the physical encodings and every possible tagged supplier first,
    // including later tags that can become visible after optional DCE.
    let canonical_literals = ctx.ops.iter().all(|op| {
        let positional_menu = match (op.opcode, op.const_alternatives.as_deref()) {
            (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { .. }, alu @ ..])) => {
                alu.iter().all(|entry| entry.alu_opcode().is_some())
            }
            (Opcode::ConstChoice, _) => false,
            (_, menu) => menu.is_none(),
        };
        positional_menu
            && op.produces_constant.is_none_or(|tag| {
                op.dest.and_then(|dest| facts.value(&graph, dest)).map(|word| word as u32) == Some(tag as u32)
            })
    });
    if !canonical_literals
        || !valid_constant_menus(&graph, Some(zero), &facts, &constant_producers(&graph), true)
        || (shared && !constant_dag::valid_literal_menus(&graph, &facts))
    {
        if trace {
            eprintln!("constant DAG: an input const choice does not prove all of its encodings");
        }
        return Ok(0);
    }
    let memory_facts = ValueFacts::compute(&graph, Some(zero), &layout, &[]);
    let addresses = AddressBounds::compute(&graph, &memory_facts, &layout);
    let has_header_alias = ctx.ops.iter().filter(|op| op.writes_memory()).any(|op| {
        let Some(address) = op.srcs.first().and_then(Operand::as_vreg) else { return true };
        let width = if op.opcode == Opcode::Vstore { VLEN as i64 } else { 1 };
        if let Some(point) = facts.value(&graph, address) {
            return !(VLEN as i64..=i64::from(i32::MAX)).contains(&point);
        }
        // These ranges are relative to each ABI's Indices base. Use the more
        // restrictive of the two header upper bounds when taking their union.
        !layout.n_nodes.is_some_and(|nodes| {
            addresses
                .reg(address)
                .and_then(|bound| bound.physical_access(&layout, width, &[7, 8]))
                .is_some_and(|span| span.start >= VLEN as i64 - 7 - nodes)
        })
    });
    let alias_regs: HashSet<_> = ctx
        .vector_group_lanes
        .iter()
        .flat_map(|(&vector, lanes)| std::iter::once(vector).chain(lanes.iter().copied()))
        .collect();
    if alias_regs.contains(&zero) {
        return Ok(0);
    }

    // Separate operand RAW edges from independent scheduler ordering. The
    // latter carry no output value and cannot follow an implementation rename.
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let mut ordered = HashSet::new();
    let mut ordered_targets = Vec::new();
    let mut data_users = BTreeMap::<usize, Vec<usize>>::new();
    let mut tagged_producers = BTreeMap::<i64, Vec<usize>>::new();
    for op in &ctx.ops {
        if let Some(tag) = op.produces_constant {
            tagged_producers.entry(tag).or_default().push(op.id);
        }
    }
    let mut implicit = HashSet::new();
    // Scalar constant encodings also name operands by value rather than SSA
    // register. Match the scheduler's first-producer lookup and keep those
    // producers mandatory before exposing any tagged vector broadcast.
    if shared {
        let mut named = BTreeMap::new();
        for op in &ctx.ops {
            if let Some(word) = op.produces_constant {
                named.entry(word).or_insert(op.id);
            }
        }
        for op in &ctx.ops {
            for encoding in op.const_alternatives.iter().flatten() {
                for word in encoding.dependencies() {
                    if let Some(&producer) = named.get(&word) {
                        ordered.insert(producer);
                    }
                }
            }
        }
    }
    for op in &ctx.ops {
        let data: HashSet<_> = op
            .reads()
            .flat_map(|reg| aliases.resolve_owned(reg))
            .filter_map(|reg| graph.def_op(reg).map(|source| source.id))
            .collect();
        for &source in &data {
            data_users.entry(source).or_default().push(op.id);
        }
        // Physical encodings can read words that are absent from the
        // ordinary operand list. A forced ALU recipe may require a tagged
        // supplier, including a later one after a dead-code removal.
        for source in op
            .delta_vreg
            .into_iter()
            .flat_map(|reg| aliases.resolve_owned(reg))
            .filter_map(|reg| graph.def_op(reg).map(|op| op.id))
            .chain(
                op.const_alternatives
                    .iter()
                    .flatten()
                    .flat_map(ConstEncoding::dependencies)
                    .flat_map(|word| tagged_producers.get(&word).into_iter().flatten().copied()),
            )
        {
            data_users.entry(source).or_default().push(op.id);
        }
        let mut has_independent_order = op.earliest_issue.is_some();
        for &from in op.dep_ids.iter().filter(|id| !data.contains(id)) {
            ordered.insert(from);
            has_independent_order = true;
        }
        for &from in op.mem_deps.iter().map(|(id, _)| id).chain(&op.fma_only_deps).chain(&op.vselect_only_deps) {
            ordered.insert(from);
            has_independent_order = true;
        }
        if has_independent_order {
            ordered_targets.push(op.id);
        }
        implicit.extend([op.delta_vreg, op.sub_temp_vreg].into_iter().flatten());
        if shared && op.opcode == Opcode::Shl {
            let safe_shift = op
                .srcs
                .get(1)
                .and_then(Operand::as_vreg)
                .and_then(|v| facts.value(&graph, v))
                .is_some_and(|word| (0..32).contains(&word));
            if !safe_shift {
                ordered.insert(op.id);
            }
        }
    }
    // A replacement can drop a transitive ordering path even when every
    // explicitly ordered producer is retained for another consumer.
    let mut inherited_order = HashSet::new();
    while let Some(op) = ordered_targets.pop() {
        if inherited_order.insert(op) {
            ordered_targets.extend(data_users.get(&op).into_iter().flatten().copied());
        }
    }
    ordered.extend(inherited_order);
    let hinted_shift =
        |id| ctx.greedy_decisions.shifted_ops.contains(&id) || shift_hints.is_some_and(|ids| ids.contains(&id));
    let protect_elision = ctx.config.compiler.enable_valu_shift
        && ctx.config.cpsat.as_ref().is_some_and(|config| config.enable_vbroadcast_elimination);
    let force_vector_to_alu = ctx.config.compiler.enable_valu_shift
        && ctx.config.cpsat.as_ref().is_some_and(|config| config.valu_shift_mode == ValuShiftMode::ForceAlu);
    let maybe_elided = |i: usize, op: &SsaOp| {
        shared
            && protect_elision
            && op.opcode == Opcode::Vbroadcast
            && graph.readers(i).iter().all(|&reader| {
                let op = &ctx.ops[reader];
                op.engine == Engine::Valu && op.opcode.can_shift_to_alu()
            })
    };
    for (i, op) in ctx.ops.iter().enumerate() {
        if maybe_elided(i, op) {
            ordered.insert(op.id);
            if let Some(source) = op.srcs.first().and_then(Operand::as_vreg).and_then(|reg| graph.def_op(reg)) {
                ordered.insert(source.id);
            }
        }
    }
    let mut providers = BTreeMap::new();
    let ordinary = |op: &SsaOp, dest: VReg| {
        supported(op, dest)
            && !alias_regs.contains(&dest)
            && !implicit.contains(&dest)
            && !ordered.contains(&op.id)
            && !hinted_shift(op.id)
            && !graph.is_kept_live(dest)
            && !op.live_out
            && op.earliest_issue.is_none()
            && op.mem_deps.is_empty()
            && op.vector_const_alternatives.is_none()
            && !op.packet_address_alternative
            && op.produces_constant.is_none_or(|word| {
                shared
                    && op.opcode == Opcode::Vbroadcast
                    && facts.value(&graph, dest).is_some_and(|proved| proved as u32 == word as u32)
            })
    };
    let mut next_id = ctx.ops.iter().map(|op| op.id).max().map_or(0, |id| id + 1);
    let first_vreg = cse_groups.iter().map(|group| group.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let mut next_reg = ctx.vreg_count.max(first_vreg);
    let mut defs = ctx.vreg_def.clone();
    let mut make = |parent: &SsaOp, engine, opcode, args| {
        let out = if parent.dest.unwrap().is_scalar() { VReg::scalar(next_reg) } else { VReg::vector(next_reg) };
        let mut op = SsaOp::new(next_id, engine, opcode, Some(out), args);
        op.source = parent.source;
        op.source_info = parent.source_info.clone();
        op.var_type = parent.var_type;
        op.region = parent.region;
        defs.insert(out, next_id);
        next_id += 1;
        next_reg += 1;
        op
    };

    let mut groups = Vec::new();
    let mut targets = Vec::new();
    let users = shared.then(|| graph.users());
    let observed = |i: usize| {
        users.as_ref().is_some_and(|users| {
            users[i].iter().any(|&reader| ctx.ops[reader].dest.and_then(|value| facts.value(&graph, value)).is_none())
        })
    };
    let mut paired = None;
    for (i, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if !graph.is_live(i) || paired == Some(i) {
            continue;
        }
        if !has_header_alias
            && op.engine == Engine::Load
            && op.opcode == Opcode::Vload
            && dest.is_vector()
            && op.srcs == [Operand::VReg(zero)]
            && op.mem_loc == Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32))
        {
            if let Some(lanes) = graph.group_lanes(dest).filter(|lanes| lanes.len() == VLEN) {
                for (lane, known) in header.iter().enumerate() {
                    let reg = lanes[lane];
                    if let Some(word) = known.filter(|_| {
                        reg.is_scalar()
                            && graph.def_index(reg).is_none()
                            && graph.element_of(reg) == Some((dest, lane))
                            && ctx.vector_group_lanes.values().filter(|lanes| lanes.contains(&reg)).count() == 1
                    }) {
                        providers.entry(i64::from(word)).or_insert(reg);
                    }
                }
            }
        }
        let Some(word) = facts.value(&graph, dest) else { continue };
        if !ordinary(op, dest) || (shared && (!observed(i) || maybe_elided(i, op))) {
            continue;
        }
        let mut inline = vec![op.id];
        let mut outputs = vec![dest];
        let mut alternatives = Vec::new();
        if (op.engine == Engine::Alu && dest.is_scalar())
            || (op.engine == Engine::Flow && op.opcode == Opcode::AddImm && op.srcs[0] != Operand::VReg(zero))
        {
            let pair = ctx.ops.get(i + 1).filter(|next| {
                next.opcode == Opcode::Vbroadcast
                    && next.srcs == [Operand::VReg(dest)]
                    && next.dest.is_some_and(|v| ordinary(next, v))
                    && graph.is_live(i + 1)
                    && providers.contains_key(&word)
            });
            if let Some(vector) = pair {
                inline.push(vector.id);
                outputs.push(vector.dest.unwrap());
                paired = Some(i + 1);
            }
            for (name, engine, opcode, args) in [
                ("absolute-flow", Engine::Flow, Opcode::AddImm, vec![Operand::VReg(zero), Operand::Imm(word)]),
                ("literal-load", Engine::Load, Opcode::Const, vec![Operand::Imm(word)]),
            ] {
                let mut ops = vec![make(op, engine, opcode, args)];
                if let Some(vector) = pair {
                    ops.push(make(vector, Engine::Valu, Opcode::Vbroadcast, vec![Operand::VReg(providers[&word])]));
                }
                alternatives.push(AltImpl {
                    name: name.into(),
                    outputs: ops.iter().map(|o| o.dest.unwrap()).collect(),
                    ops,
                });
            }
        } else if op.engine == Engine::Valu
            && (op.opcode != Opcode::Vbroadcast || recipes == Recipes::Tagged)
            && !(ctx.config.compiler.enable_valu_shift && op.opcode.can_shift_to_alu())
        {
            if let Some(&provider) = providers.get(&word) {
                let mut template = make(op, Engine::Valu, Opcode::Vbroadcast, vec![Operand::VReg(provider)]);
                template.produces_constant = op.produces_constant;
                alternatives.push(AltImpl {
                    name: "header-broadcast".into(),
                    outputs: vec![template.dest.unwrap()],
                    ops: vec![template],
                });
            }
        }
        let synthesize = outputs.len() == 1
            && matches!(op.engine, Engine::Alu | Engine::Valu | Engine::Flow)
            && op.source_info.as_ref().is_none_or(|src| src.phase == EmissionPhase::Init)
            && !(dest.is_vector() && force_vector_to_alu)
            && !(op.engine == Engine::Valu && ctx.config.compiler.enable_valu_shift && op.opcode.can_shift_to_alu())
            && observed(i);
        if synthesize {
            targets.push((groups.len(), i, word as u32, dest.is_vector()));
        }
        if synthesize || !alternatives.is_empty() {
            let mut implementations = vec![AltImpl { name: "original".into(), ops: vec![], outputs: outputs.clone() }];
            implementations.extend(alternatives);
            groups.push(AltGroup {
                conditional_scratch_input: None,
                inline_ops: inline,
                outputs,
                implementations,
                address_bindings: vec![],
            });
        }
    }

    let mut setup = Vec::new();
    let reserved: HashSet<_> = groups.iter().flat_map(|g| g.outputs.iter().copied()).collect();
    for vector in [false, true] {
        let selected: Vec<_> = targets.iter().filter(|target| target.3 == vector).collect();
        let Some(first) = selected.first() else { continue };
        let first = &ctx.ops[first.1];
        let first_index = graph.def_index(first.dest.unwrap()).unwrap();
        let engine = if vector { Engine::Valu } else { Engine::Alu };
        let mut anchors = BTreeMap::new();
        if !vector {
            anchors.insert(0, zero);
        }
        for (i, op) in ctx.ops[..first_index].iter().enumerate() {
            let Some(dest) = op.dest.filter(|v| v.is_vector() == vector && !reserved.contains(v)) else { continue };
            if graph.is_live(i) && !maybe_elided(i, op) {
                if let Some(word) = facts.value(&graph, dest) {
                    anchors.entry(word as u32).or_insert(dest);
                }
            }
        }
        let mut words: BTreeSet<_> = anchors.keys().copied().collect();
        // Register one is itself a paid, optional root when the region does
        // not already compute it. It is shared exactly like any other helper.
        words.insert(1);
        let values = selected.iter().map(|target| target.2).collect();
        let offers = constant_dag::synthesize(&words, &values);
        let needs_one = offers.iter().any(|offer| {
            offer.recipe.operands.contains(&1) || offer.helper.is_some_and(|(_, recipe)| recipe.operands.contains(&1))
        });
        if needs_one && !anchors.contains_key(&1) {
            let one = make(first, engine, Opcode::Eq, vec![Operand::VReg(zero); 2]);
            anchors.insert(1, one.dest.unwrap());
            setup.push(one);
        }
        let mut helpers = BTreeMap::new();
        for offer in offers {
            let helper = offer.helper.map(|(word, recipe)| {
                let reg = *helpers.entry(word).or_insert_with(|| {
                    let srcs = recipe.operands.map(|word| Operand::VReg(anchors[&word]));
                    let op = make(first, engine, recipe.opcode, srcs.to_vec());
                    let dst = op.dest.unwrap();
                    setup.push(op);
                    dst
                });
                (word, reg)
            });
            let srcs = offer.recipe.operands.map(|word| {
                Operand::VReg(
                    helper.filter(|(helper_word, _)| *helper_word == word).map_or_else(|| anchors[&word], |(_, v)| v),
                )
            });
            for &&(group, index, _, _) in selected.iter().filter(|target| target.2 == offer.output) {
                let mut op = make(&ctx.ops[index], engine, offer.recipe.opcode, srcs.to_vec());
                op.produces_constant = ctx.ops[index].produces_constant;
                groups[group].implementations.push(AltImpl {
                    name: if let Some((word, _)) = helper {
                        format!("shared-{word}-{}", offer.recipe.opcode.as_str())
                    } else {
                        format!("direct-{}", offer.recipe.opcode.as_str())
                    },
                    outputs: vec![op.dest.unwrap()],
                    ops: vec![op],
                });
            }
        }
        let mut earlier = BTreeSet::new();
        let mut inspected = first_index;
        for &(group, index, word, _) in selected {
            for (before, op) in ctx.ops.iter().enumerate().take(index).skip(inspected) {
                let Some(dest) = op.dest.filter(|v| v.is_vector() == vector && !reserved.contains(v)) else { continue };
                if graph.is_live(before) && !maybe_elided(before, op) {
                    if let Some(value) = facts.value(&graph, dest).map(|v| v as u32) {
                        if let std::collections::btree_map::Entry::Vacant(entry) = anchors.entry(value) {
                            entry.insert(dest);
                            earlier.insert(value);
                        }
                    }
                }
            }
            inspected = index;
            let op = &ctx.ops[index];
            let words = anchors.keys().copied().collect();
            for recipe in constant_dag::from_earlier(&words, &earlier, word) {
                let srcs = recipe.operands.map(|word| Operand::VReg(anchors[&word]));
                if op.engine == engine && op.opcode == recipe.opcode && op.srcs == srcs {
                    continue;
                }
                let mut alt = make(op, engine, recipe.opcode, srcs.to_vec());
                alt.produces_constant = op.produces_constant;
                groups[group].implementations.push(AltImpl {
                    name: format!("earlier-{}", recipe.opcode.as_str()),
                    outputs: vec![alt.dest.unwrap()],
                    ops: vec![alt],
                });
            }
            if !anchors.contains_key(&word) {
                earlier.insert(word);
                anchors.insert(word, op.dest.unwrap());
            }
        }
    }
    groups.retain(|group| group.implementations.len() > 1);
    if trace {
        eprintln!(
            "constant DAG: {} candidate groups, {} unique setup instructions, targets={targets:?}",
            groups.len(),
            setup.len()
        );
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let mut staged = ctx.ops.clone();
    if shared && ctx.config.cpsat.as_ref().is_some_and(|cfg| cfg.const_choice_mode == ConstChoiceMode::Optimize) {
        let restrictions = &ctx.config.cpsat.as_ref().unwrap().tuning.choice_restrictions;
        let restricted: HashSet<usize> = restrictions
            .fix_not
            .iter()
            .filter(|(_, encodings)| !encodings.is_empty())
            .map(|(site, _)| site)
            .chain(restrictions.count_rows.iter().flat_map(|row| &row.sites))
            .filter_map(|site| site.parse().ok())
            .collect();
        let new_reads: HashSet<_> = groups
            .iter()
            .flat_map(|g| &g.implementations)
            .flat_map(|imp| &imp.ops)
            .chain(&setup)
            .flat_map(SsaOp::reads)
            .collect();
        for group in &mut groups {
            let [output] = group.outputs.as_slice() else { continue };
            let Some(index) = graph.def_index(*output) else { continue };
            let broadcast = &ctx.ops[index];
            let [Operand::VReg(input)] = broadcast.srcs.as_slice() else { continue };
            if broadcast.opcode != Opcode::Vbroadcast
                || alias_regs.contains(input)
                || implicit.contains(input)
                || new_reads.contains(input)
                || graph.is_kept_live(*input)
            {
                continue;
            }
            let Some(owner) = graph.def_index(*input) else { continue };
            let literal = &ctx.ops[owner];
            if literal.opcode != Opcode::ConstChoice
                || graph.readers(owner) != [index]
                || ordered.contains(&literal.id)
                || restricted.contains(&literal.id)
                || literal.symmetry_hint.is_some()
                || literal.earliest_issue.is_some()
                || literal.trace_id.is_some()
                || literal.keep_live.is_some()
                || literal.live_out
            {
                continue;
            }
            let Some(encodings) = literal.const_alternatives.as_deref() else { continue };
            let Some(value) = facts.value(&graph, *input) else { continue };
            if encodings.iter().any(|encoding| match encoding {
                ConstEncoding::Load => false,
                ConstEncoding::AddImm { value: addend } => *addend as u32 != value as u32,
                _ => true,
            }) {
                continue;
            }
            let load = encodings.iter().any(|e| matches!(e, ConstEncoding::Load));
            let flow = encodings.iter().any(|e| matches!(e, ConstEncoding::AddImm { .. }));
            if !(load && flow) {
                continue;
            }
            let use_flow = const_add_imm_hints.is_some_and(|ids| ids.contains(&literal.id));
            let materialize = |as_flow| {
                if as_flow {
                    (Engine::Flow, Opcode::AddImm, vec![Operand::VReg(zero), Operand::Imm(value)])
                } else {
                    (Engine::Load, Opcode::Const, vec![Operand::Imm(value)])
                }
            };
            let (engine, opcode, srcs) = materialize(use_flow);
            staged[owner].engine = engine;
            staged[owner].opcode = opcode;
            staged[owner].srcs = srcs;
            staged[owner].const_alternatives = None;
            group.inline_ops.insert(0, literal.id);
            if load && flow {
                let (engine, opcode, srcs) = materialize(!use_flow);
                let scalar = make(literal, engine, opcode, srcs);
                let mut vector =
                    make(broadcast, Engine::Valu, Opcode::Vbroadcast, vec![Operand::VReg(scalar.dest.unwrap())]);
                vector.produces_constant = broadcast.produces_constant;
                group.implementations.push(AltImpl {
                    name: if use_flow { "original-literal-load".into() } else { "original-literal-flow".into() },
                    outputs: vec![vector.dest.unwrap()],
                    ops: vec![scalar, vector],
                });
            }
            if trace {
                eprintln!(
                    "constant DAG: exclusive literal {} / broadcast {} word {}: load={load} flow={flow}",
                    literal.id, broadcast.id, value
                );
            }
        }
    }
    for template in groups.iter_mut().flat_map(|group| &mut group.implementations) {
        compute_ssa_dependencies(&mut template.ops, &defs, Some(zero), Some(&ctx.vector_group_lanes));
    }
    compute_ssa_dependencies(&mut setup, &defs, Some(zero), Some(&ctx.vector_group_lanes));
    staged.extend(setup);
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expanded = match Expansion::build(&staged, &groups, &roots, Some(&ctx.vector_group_lanes)) {
        Ok(expanded) => expanded,
        Err(error) => {
            if trace {
                eprintln!("constant DAG: expansion refusal: {error}");
            }
            return Ok(0);
        }
    };
    if expanded.optional[ctx.ops.len()..staged.len()].iter().any(Option::is_none) {
        return Ok(0);
    }
    if let Err(error) = expanded.check_shared_subtractions(cse_groups, Some(&ctx.vector_group_lanes)) {
        if trace {
            eprintln!("constant DAG: shared CSE refusal: {error}");
        }
        return Ok(0);
    }
    if let Some((_, op)) = expanded.optional.iter().zip(&ctx.ops).find(|(presence, op)| {
        presence.is_some()
            && (op.is_memory_op()
                || op.live_out
                || op.earliest_issue.is_some()
                || op.symmetry_hint.is_some()
                || op.keep_live.is_some()
                || op.vector_const_alternatives.is_some()
                || op.packet_address_alternative
                || matches!(op.opcode, Opcode::Div | Opcode::Cdiv | Opcode::Mod)
                || (op.engine == Engine::Valu && op.opcode.can_shift_to_alu() && ctx.config.compiler.enable_valu_shift)
                || !op.mem_deps.is_empty()
                || ordered.contains(&op.id)
                || hinted_shift(op.id))
    }) {
        if trace {
            eprintln!(
                "constant DAG: unsafe optional op {} {:?} {:?}, shift hint={} ordered={}",
                op.id,
                op.engine,
                op.opcode,
                hinted_shift(op.id),
                ordered.contains(&op.id)
            );
        }
        return Ok(0);
    }
    ctx.ops = staged;
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    let count = groups.len();
    ctx.alt_groups = groups;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::apply_resolution;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, SsaCpsatHints, SymmetryRows};
    use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};

    const K: i64 = 19;

    fn fixture(vector_only: bool, with_shared_select: bool) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let incoming = emit.emit_vload(zero);
        emit.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        emit.decompose_vector(incoming);
        let thirteen = emit.emit_const_choice(13);
        let six = emit.emit_const_choice(6);
        let (address, uniform) = if vector_only {
            let a = emit.emit_vbroadcast(thirteen);
            let b = emit.emit_vbroadcast(six);
            let uniform = emit.emit_valu(Opcode::Add, a, b);
            (emit.emit_const_choice(K), uniform)
        } else {
            let address = emit.emit_alu(Opcode::Add, thirteen, six);
            (address, emit.emit_vbroadcast(address))
        };
        let result = if with_shared_select {
            emit.emit_select_choice(incoming, uniform, incoming)
        } else {
            emit.emit_valu(Opcode::Xor, incoming, uniform)
        };
        emit.emit_vstore(address, result);
        emit.ops.last_mut().unwrap().mem_loc = Some(MemLocation::block(MemRegion::Tree, 11, VLEN as u32));
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            deterministic_time_limit: Some(0.25),
            force_zero_gap: true,
            ..Default::default()
        });
        let tuning = &mut config.cpsat.as_mut().unwrap().tuning;
        tuning.workers = 1;
        tuning.random_seed = Some(0);
        tuning.objective = CpsatObjective::Makespan;
        tuning.symmetry_rows = SymmetryRows::None;
        tuning.greedy_alap_slack = None;
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_unplaced_pipeline(false).unwrap();
        ctx
    }

    #[test]
    fn greedy_resolution_of_constant_recipes_keeps_memory() {
        // #949 review (d): every implementation of every group resolved in turn and interpreted,
        // including absolute-flow and header-broadcast (which relies on the header promise).
        use crate::kernel_builder::pipeline::passes::resolve_alt_groups::assert_each_implementation_preserves_memory;
        let mut covered = std::collections::BTreeSet::new();
        for vector_only in [false, true] {
            let make = || {
                let mut ctx = fixture(vector_only, false);
                ctx.config.cpsat = None;
                ctx.config.compiler.transform_header = Some(promise());
                ctx.config.compiler.transform_n_nodes = Some(15);
                ctx.config.compiler.transform_batch_size = Some(16);
                ctx
            };
            // Word 0 is promised on both layouts. Lane 7 reads a tree word on frozen7
            // and the extra-room pointer on local8.
            let memories: Vec<Vec<u32>> = (0..8u32)
                .map(|seed| {
                    let tree = 7 + seed % 2;
                    let mut mem: Vec<u32> =
                        (0..64u32).map(|i| i.wrapping_mul(2_654_435_761).wrapping_add(seed)).collect();
                    mem[..7].copy_from_slice(&[K as u32, 15, 16, 3, tree, tree + 15, tree + 31]);
                    if tree == 8 {
                        mem[7] = tree + 47;
                    }
                    mem
                })
                .collect();
            covered.extend(assert_each_implementation_preserves_memory(make, &memories));
        }
        for name in ["absolute-flow", "literal-load", "header-broadcast"] {
            assert!(covered.contains(name), "{name} not interpreted; covered: {covered:?}");
        }
    }

    fn promise() -> [Option<u32>; VLEN] {
        let mut lanes = [None; VLEN];
        lanes[0] = Some(K as u32);
        lanes
    }

    #[test]
    fn tagged_header_replaces_a_private_literal_alongside_select_and_unit_fmas() {
        use crate::cpsat_scheduler::alt_groups::{resolve, unplaced_resolution};
        use crate::kernel_builder::transform::{boolean_select_fma, interp, unit_fma};

        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        e.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        let input = e.emit_vload(zero);
        e.decompose_vector(input);
        let literal = e.emit_const_choice(K);
        let target = e.emit_vbroadcast(literal);
        let pred = e.emit_valu(Opcode::Lt, input, target);
        // The select's delta is -K. The FMA may not derive it from the scalar
        // K hidden inside the literal/broadcast group, since it may disappear.
        let a = e.emit_const_force(41);
        let b = e.emit_const_force(41 + K);
        let yes = e.emit_vbroadcast(a);
        let no = e.emit_vbroadcast(b);
        let selected = e.emit_vselect(pred, yes, no);
        let one = e.emit_valu(Opcode::Eq, input, input);
        let sum = e.emit_fma(input, one, selected);
        let out = e.emit_const_force(24);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Tree, 16, VLEN as u32));
        e.emit_vstore(out, sum);
        let program = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.cpsat = Some(CpSatPipelineConfig::default());
        let literal_id = program.vreg_def[&literal];
        let flow_hint = HashSet::from([literal_id]);
        for (header, flow) in [([None; VLEN], false), (promise(), true), (promise(), false)] {
            let mut trial = PipelineContext::new(program.clone(), config.clone());
            trial.run_unplaced_pipeline(false).unwrap();
            offer_tagged(&mut trial, &header, MemoryLayout::problem(0), &[], None, flow.then_some(&flow_hint)).unwrap();
            let header_arm = trial
                .alt_groups
                .iter()
                .find(|g| g.outputs == [target])
                .and_then(|g| g.implementations.iter().position(|arm| arm.name == "header-broadcast"));
            if header[0].is_none() {
                assert!(header_arm.is_none());
                continue;
            }
            let group = trial.alt_groups.iter().position(|g| g.outputs == [target]).unwrap();
            assert_eq!(trial.alt_groups[group].inline_ops, [literal_id, program.vreg_def[&target]]);
            let inline = trial.ops.iter().find(|op| op.id == literal_id).unwrap();
            assert_eq!(inline.opcode, if flow { Opcode::AddImm } else { Opcode::Const });
            assert_eq!(boolean_select_fma::offer_boolean_select_fma(&mut trial, 0, true, false, &[]).unwrap(), 1);
            assert_eq!(unit_fma::offer_unit_fma(&mut trial, 0).unwrap(), 1);
            let expanded = Expansion::build(
                &trial.ops,
                &trial.alt_groups,
                &|op| op.engine == Engine::Store,
                Some(&trial.vector_group_lanes),
            )
            .unwrap();
            let mut choices = vec![0; trial.alt_groups.len()];
            choices[group] = header_arm.unwrap();
            let n = choices.len();
            choices[n - 2..].fill(1);
            let res = unplaced_resolution(&expanded, &choices).unwrap();
            let ops = resolve(&expanded, &vec![-1; expanded.ops.len()], &res).unwrap();
            assert!(ops.iter().all(|op| op.id != literal_id));
            let result = SsaProgram {
                ops,
                vreg_def: trial.vreg_def,
                vreg_count: trial.vreg_count,
                const_alternatives: trial.const_alternatives,
                zero_vreg: trial.zero_vreg,
                vector_group_lanes: trial.vector_group_lanes,
            };
            let mut data: Vec<_> = (0..48u32).collect();
            data[..VLEN].copy_from_slice(&[K as u32, 0, 18, 20, u32::MAX, 7, 10, 100]);
            let mut expected = data.clone();
            for i in 0..VLEN {
                expected[24 + i] = data[i].wrapping_add(if data[i] < K as u32 { 41 } else { 41 + K as u32 });
            }
            interp::run(&result, &mut data).unwrap();
            assert_eq!(data, expected);
        }
    }

    #[test]
    fn does_not_borrow_an_unpromised_header_lane() {
        let mut ctx = fixture(false, false);
        assert_eq!(offer(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &[], None).unwrap(), 1);
        assert_eq!(ctx.alt_groups[0].outputs.len(), 1);
    }

    #[test]
    fn refuses_a_header_lane_when_a_store_can_alias_the_header() {
        let mut ctx = fixture(false, false);
        let store = ctx.ops.last_mut().unwrap();
        store.srcs[0] = Operand::VReg(ctx.zero_vreg.unwrap());
        store.mem_loc = Some(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem(0), &[], None).unwrap(), 1);
        assert_eq!(ctx.alt_groups[0].outputs.len(), 1);
    }

    #[test]
    fn refuses_nominal_constants_that_a_native_encoding_can_change() {
        let mut ctx = fixture(false, false);
        let op = ctx.ops.iter_mut().find(|op| op.produces_constant == Some(6)).unwrap();
        op.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 6 },
            ConstEncoding::Add { a_value: 13, b_value: 13 },
        ]);
        let mut header = [None; VLEN];
        header[0] = Some(K as u32);
        let layout = MemoryLayout::problem_with_tree(31, 8);
        let original_defs = ctx.vreg_def.clone();
        assert_eq!(offer(&mut ctx, &header, layout, &[], None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
        assert_eq!(ctx.vreg_def, original_defs);
    }

    #[test]
    fn rejects_header_store_addresses_with_immediates_in_scratch_positions() {
        let mut ctx = fixture(false, false);
        let addr = VReg::scalar(ctx.vreg_count);
        ctx.vreg_count += 1;
        let id = ctx.ops.last().unwrap().id + 1;
        ctx.vreg_def.insert(addr, id);
        // Treating these immediate encodings as values would prove the STORE
        // targets word 16. Lowered ALU operands instead read scratch word 8.
        ctx.ops.push(SsaOp::new(id, Engine::Alu, Opcode::Add, Some(addr), vec![Operand::Imm(8); 2]));
        let mut store = SsaOp::new(
            id + 1,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::VReg(addr), Operand::VReg(ctx.zero_vreg.unwrap())],
        );
        store.mem_loc = Some(MemLocation::block(MemRegion::Tree, 8, 1));
        ctx.ops.push(store);
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem_with_tree(31, 16), &[], None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn preserves_an_independent_ordering_edge() {
        let mut ctx = fixture(false, false);
        let scalar = ctx.ops.iter().find(|op| op.engine == Engine::Alu && op.opcode == Opcode::Add).unwrap().id;
        let consumer = ctx.ops.iter_mut().find(|op| op.engine == Engine::Valu && op.opcode == Opcode::Xor).unwrap();
        assert!(consumer.dep_ids.insert(scalar));
        assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem(0), &[], None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());

        let mut ctx = fixture(false, false);
        let header = ctx.ops.iter().find(|op| op.opcode == Opcode::Vload).unwrap().id;
        let scalar = ctx.ops.iter_mut().find(|op| op.engine == Engine::Alu && op.opcode == Opcode::Add).unwrap();
        assert!(scalar.dep_ids.insert(header));
        assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem(0), &[], None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn preserves_order_through_retained_constant_ancestors() {
        let cases = [
            (false, false, false),
            (true, false, false),
            (false, true, false),
            (false, false, true),
            (true, false, true),
        ];
        for (shared, (explicit, release, named_recipe)) in
            [false, true].into_iter().flat_map(|shared| cases.into_iter().map(move |case| (shared, case)))
        {
            let mut emit = SsaEmitContext::new();
            emit.reserve_zero_vreg();
            let ten = emit.emit_const_choice(10);
            let out_of_bounds = emit.emit_const_choice(300);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::ExtraRoom, 0));
            let fault = emit.emit_load(out_of_bounds);
            let kept = emit.emit_alu(Opcode::Add, ten, ten);
            let middle = if named_recipe {
                emit.ops.last_mut().unwrap().produces_constant = Some(20);
                let literal = emit.emit_const_choice(30);
                emit.ops.last_mut().unwrap().const_alternatives = Some(vec![
                    ConstEncoding::Load,
                    ConstEncoding::AddImm { value: 30 },
                    ConstEncoding::Add { a_value: 20, b_value: 10 },
                ]);
                literal
            } else {
                emit.emit_add_imm(kept, 1)
            };
            let descendant = emit.emit_alu(Opcode::Add, middle, ten);
            let independent = emit.emit_alu(Opcode::Sub, ten, ten);
            for (offset, result) in [fault, kept, descendant, independent].into_iter().enumerate() {
                let address = emit.emit_const_choice(40 + offset as i64);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset as i64));
                emit.emit_store(address, result);
            }
            let mut ctx = PipelineContext::new(
                SsaProgram {
                    ops: emit.ops,
                    vreg_def: emit.vreg_def,
                    vreg_count: emit.next_vreg_id,
                    const_alternatives: emit.const_alternatives,
                    zero_vreg: emit.zero_vreg,
                    vector_group_lanes: emit.vector_group_lanes,
                },
                PipelineConfig::default(),
            );
            ctx.run_unplaced_pipeline(false).unwrap();
            let fault_id = ctx.vreg_def[&fault];
            let ancestor = ctx.ops.iter_mut().find(|op| op.dest == Some(kept)).unwrap();
            if explicit {
                ancestor.dep_ids.insert(fault_id);
            }
            if release {
                ancestor.earliest_issue = Some(8);
            }
            let layout = MemoryLayout::problem_with_tree(31, 8);
            if shared {
                offer_shared(&mut ctx, &[None; VLEN], layout, &[], None, None).unwrap();
            } else {
                offer(&mut ctx, &[None; VLEN], layout, &[], None).unwrap();
            }
            let offered = |reg| ctx.alt_groups.iter().any(|group| group.outputs.contains(&reg));
            assert!(offered(independent), "unrelated pure arithmetic remains eligible");
            assert_eq!(offered(descendant), !explicit && !release);
            if !shared || named_recipe || explicit || release {
                assert_eq!(offered(middle), !named_recipe && !explicit && !release);
            }
        }
    }

    #[test]
    fn preserves_a_shared_subtraction_operand() {
        let mut baseline = fixture(false, true);
        assert_eq!(offer(&mut baseline, &promise(), MemoryLayout::problem(0), &[], None).unwrap(), 1);
        let mut ctx = fixture(false, true);
        let shared = crate::cpsat_scheduler::build_cse_groups(&ctx.ops);
        assert_eq!(shared.len(), 1);
        assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem(0), &shared, None).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    #[ignore = "uses deterministic native CP-SAT; run under solver slot"]
    fn paired_outputs_on_reduced_input() {
        solve_fixture(false, "original", None, 5);
        solve_fixture(false, "flow", Some([1]), 4);
        solve_fixture(false, "load", Some([2]), 4);
        solve_fixture(false, "open", None, 4);
    }

    #[test]
    #[ignore = "uses deterministic native CP-SAT; run under solver slot"]
    fn direct_vector_on_reduced_input() {
        solve_fixture(true, "original", None, 5);
        solve_fixture(true, "header", Some([1]), 4);
        solve_fixture(true, "open", None, 4);
    }

    fn solve_fixture(vector_only: bool, name: &str, fixed: Option<[usize; 1]>, makespan: usize) {
        let mut ctx = fixture(vector_only, false);
        if name != "original" {
            assert_eq!(offer(&mut ctx, &promise(), MemoryLayout::problem(0), &[], None).unwrap(), 1);
            assert_eq!(ctx.alt_groups[0].outputs.len(), if vector_only { 1 } else { 2 });
        }
        let mut solution = schedule_ssa_cpsat(
            &ctx.ops,
            ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(ctx.cpsat_scratch_budget()),
            SsaCpsatHints {
                vector_group_lanes: Some(&ctx.vector_group_lanes),
                zero_reserved: true,
                alt_groups: Some(&ctx.alt_groups),
                fixed_alt_choices: fixed.as_ref().map(|choice| &choice[..]),
                ..Default::default()
            },
            None,
        )
        .unwrap()
        .unwrap();
        assert_eq!(solution.makespan, makespan);
        assert_eq!(solution.lb_cycles, Some(makespan));
        let chosen = solution.alt_resolution.as_ref().map(|res| res.chosen[0]);
        if let Some([expected]) = fixed {
            assert_eq!(chosen, Some(expected));
        }
        if !ctx.alt_groups.is_empty() {
            apply_resolution(
                &mut ctx.ops,
                &mut ctx.vreg_def,
                &ctx.alt_groups,
                Some(&ctx.vector_group_lanes),
                &solution.cycle_assignments,
                solution.alt_resolution.as_ref(),
                &mut solution.schedule_constraints,
                &mut Vec::new(),
            )
            .unwrap();
        } else {
            for (op, &cycle) in ctx.ops.iter_mut().zip(&solution.cycle_assignments) {
                op.cycle = cycle;
            }
        }
        ctx.final_metrics.cycles = solution.makespan;
        ctx.final_decisions.const_choice_encoding = solution.const_choice_encoding;
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();
        let tape = ctx.lowered_ops.unwrap();
        for salt in [1u32, 13, u32::MAX] {
            let mut data: Vec<_> = (0..48u32).map(|word| word.wrapping_mul(salt)).collect();
            data[0] = K as u32;
            let mut expected = data.clone();
            for lane in 0..VLEN {
                expected[K as usize + lane] = data[lane] ^ K as u32;
            }
            replay_lowered_fixture(&tape, &mut data);
            assert_eq!(data, expected);
        }
        eprintln!(
            "vector_only={vector_only} {name} {:?} {}/ {:?} {:?} issues {:?} deterministic time {}",
            chosen,
            solution.makespan,
            solution.lb_cycles,
            solution.status,
            tape.iter().fold([0; 5], |mut n, op| {
                let i = match op.engine {
                    Engine::Alu => 0,
                    Engine::Valu => 1,
                    Engine::Load => 2,
                    Engine::Flow => 3,
                    Engine::Store => 4,
                    other => panic!("unexpected {other:?}"),
                };
                n[i] += 1;
                n
            }),
            solution.solve_stats.unwrap().deterministic_time
        );
    }
}
