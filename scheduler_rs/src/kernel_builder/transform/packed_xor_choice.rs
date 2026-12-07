//! Factor a common per-lane XOR across a whole-word register select.
use super::boolean_select_fma::boolean_definition;
use super::graph::SsaGraph;
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::values::ValueFacts;
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::cpsat_scheduler::{CseGroup, SelectChoiceMode};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::packet_select::{selections, PacketSelect};
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};
use std::collections::{HashMap, HashSet};

struct Site {
    index: usize,
    common: VReg,
    predicate: VReg,
    packs: [VReg; 2],
    fields: [Vec<VReg>; 2],
}

fn find(graph: &SsaGraph, index: usize, packet_fields: &HashSet<VReg>) -> Option<Site> {
    let select = &graph.ops[index];
    if select.engine != Engine::Flow
        || !matches!(select.opcode, Opcode::Vselect | Opcode::SelectChoice)
        || select.live_out
        || select.keep_live.is_some()
        || select.trace_id.is_some()
        || select.earliest_issue.is_some()
        || select.delta_vreg.is_some()
        || !select.mem_deps.is_empty()
        || !select.dest?.is_vector()
        || !select.fma_only_deps.is_empty()
        || !select.vselect_only_deps.is_empty()
        || (select.opcode == Opcode::SelectChoice && (!select.needs_subtraction || select.sub_temp_vreg.is_none()))
    {
        return None;
    }
    let [Operand::VReg(p), Operand::VReg(a), Operand::VReg(b)] = select.srcs.as_slice() else { return None };
    // Explicit vector definitions own their lanes. Both arms must instead be
    // assembled from independent scalar XOR writers.
    if !p.is_vector() || graph.def_op(*a).is_some() || graph.def_op(*b).is_some() {
        return None;
    }
    let arms = [graph.group_lanes(*a)?, graph.group_lanes(*b)?];
    if arms.iter().any(|arm| arm.len() != VLEN) {
        return None;
    }
    let args = |reg| {
        if graph.element_of(reg).is_some() {
            return None;
        }
        let op = graph.def_op(reg)?;
        let [Operand::VReg(l), Operand::VReg(r)] = op.srcs.as_slice() else { return None };
        (op.opcode == Opcode::Xor
            && op.engine == Engine::Alu
            && l.is_scalar()
            && r.is_scalar()
            && op.trace_id.is_none()
            && op.keep_live.is_none()
            && op.earliest_issue.is_none()
            && !op.live_out
            && op.mem_deps.is_empty())
        .then_some([*l, *r])
    };
    for base in args(arms[0][0])? {
        let Some((common, 0)) = graph.element_of(base) else { continue };
        let common_lanes = graph.group_lanes(common)?;
        if common_lanes.len() != VLEN {
            continue;
        }
        let fields = |pack: &[VReg]| -> Option<Vec<VReg>> {
            pack.iter()
                .zip(common_lanes)
                .enumerate()
                .map(|(row_index, (&row, &x))| {
                    let [l, r] = args(row)?;
                    let field = if l == x {
                        r
                    } else if r == x {
                        l
                    } else {
                        return None;
                    };
                    (!packet_fields.contains(&field)
                        && !packet_fields.contains(&x)
                        && graph.element_of(x) == Some((common, row_index))
                        && graph.def_op(x).is_none())
                    .then_some(field)
                })
                .collect()
        };
        if let (Some(left), Some(right)) = (fields(arms[0]), fields(arms[1])) {
            return Some(Site { index, common, predicate: *p, packs: [*a, *b], fields: [left, right] });
        }
    }
    None
}

pub(crate) fn offer(
    ctx: &mut PipelineContext,
    ordinal: usize,
    cse: &mut Vec<CseGroup>,
    mode: SelectChoiceMode,
) -> Result<(), String> {
    if !ctx.alt_groups.is_empty() || mode == SelectChoiceMode::ForceFma {
        return Err("packed XOR choice requires an independent whole program permitting FLOW selects".into());
    }
    if ctx.config.cpsat.as_ref().is_some_and(|config| !config.tuning.choice_restrictions.is_empty()) {
        return Err("packed XOR choice cannot replace a restricted encoding menu".into());
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Err("packed XOR choice requires SSA".into());
    }
    // Overlapping packet fields admit scalar ALU/STORE consumers only, even
    // when a particular field survives every write. The factored arm would
    // read the field with FLOW or observe its complete vector with VALU.
    let mut packet_fields = HashSet::new();
    for op in selections(&ctx.ops) {
        for v in PacketSelect::parse(op)?.packets {
            packet_fields.extend(graph.group_lanes(v).ok_or("missing packet field aliases")?);
        }
    }
    let site = (0..ctx.ops.len())
        .filter_map(|i| find(&graph, i, &packet_fields))
        .nth(ordinal)
        .ok_or("missing eligible packed XOR select")?;
    if cse.iter().any(|g| g.consumer_indices.len() > 1 && g.consumer_indices.contains(&site.index)) {
        return Err("packed XOR select shares a subtraction group".into());
    }
    // Semantically unobserved producers may still carry external scheduling,
    // alias or named-constant obligations which a replacement must respect.
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let mut changed: HashSet<_> = site
        .packs
        .iter()
        .flat_map(|v| graph.group_lanes(*v).unwrap())
        .filter_map(|v| graph.def_op(*v).map(|op| op.id))
        .collect();
    changed.insert(ctx.ops[site.index].id);
    for op in &ctx.ops {
        let data: HashSet<_> =
            op.reads().flat_map(|v| aliases.resolve_owned(v)).filter_map(|v| graph.def_op(v).map(|p| p.id)).collect();
        if op.dep_ids.iter().any(|id| !data.contains(id) && (changed.contains(id) || changed.contains(&op.id)))
            || op
                .fma_only_deps
                .iter()
                .chain(&op.vselect_only_deps)
                .any(|id| changed.contains(id) || changed.contains(&op.id))
            || op.mem_deps.iter().any(|(id, _)| changed.contains(id))
            || changed.contains(&op.id)
                && (op.produces_constant.is_some() || op.trace_id.is_some() || op.keep_live.is_some())
        {
            return Err("packed XOR operands carry independent ordering or hidden ownership".into());
        }
    }
    if ctx.ops[site.index].opcode == Opcode::SelectChoice && mode == SelectChoiceMode::Optimize {
        let facts = ValueFacts::uniform_words(&graph, ctx.zero_vreg);
        if !valid_constant_menus(&graph, ctx.zero_vreg, &facts, &constant_producers(&graph), true) {
            return Err("unverified constant menu on the original multiply-add path".into());
        }
        let mut bits = HashSet::new();
        for op in &ctx.ops {
            if let Some(dest) = op.dest {
                if facts.value(&graph, dest).is_some_and(|x| matches!(x as u32, 0 | 1))
                    || boolean_definition(op, |v| bits.contains(&v))
                {
                    bits.insert(dest);
                }
            }
        }
        if !bits.contains(&site.predicate) {
            return Err("original multiply-add requires a proven bit".into());
        }
    }
    let original = &ctx.ops[site.index];
    let output = original.dest.unwrap();
    let select_id = original.id;
    let can_fma = original.opcode == Opcode::SelectChoice && mode == SelectChoiceMode::Optimize;
    let mut next = ctx.vreg_count.max(cse.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0));
    let mut fresh = |vector| {
        let id = next;
        next += 1;
        if vector {
            VReg::vector(id)
        } else {
            VReg::scalar(id)
        }
    };
    let pred_lanes = ctx
        .vector_group_lanes
        .entry(site.predicate)
        .or_insert_with(|| (0..VLEN).map(|_| fresh(false)).collect())
        .clone();
    if pred_lanes.len() != VLEN {
        return Err("invalid packed predicate lanes".into());
    }
    let mut id = ctx.ops.iter().map(|op| op.id).max().unwrap_or(0) + 1;
    let mut emit = |engine, opcode, dest, args: Vec<VReg>| {
        let mut op = SsaOp::new(id, engine, opcode, Some(dest), args.into_iter().map(Operand::VReg).collect());
        id += 1;
        op.region = original.region;
        op.source = original.source;
        op
    };
    let mut implementations =
        vec![AltImpl { name: "packed XOR then vector select".into(), ops: vec![], outputs: vec![output] }];
    let mut selectors = Vec::new();
    let mut lanes = Vec::new();
    for (lane, &p) in pred_lanes.iter().enumerate() {
        let dest = fresh(false);
        lanes.push(dest);
        selectors.push(emit(Engine::Flow, Opcode::Select, dest, vec![p, site.fields[0][lane], site.fields[1][lane]]));
    }
    let packed = fresh(true);
    ctx.vector_group_lanes.insert(packed, lanes);
    let dest = fresh(true);
    selectors.push(emit(Engine::Valu, Opcode::Xor, dest, vec![site.common, packed]));
    implementations.push(AltImpl {
        name: "scalar selects then vector XOR".into(),
        ops: selectors,
        outputs: vec![dest],
    });
    if can_fma {
        let sub = fresh(true);
        let dest = fresh(true);
        let [a, b] = site.packs;
        let ops = vec![
            emit(Engine::Valu, Opcode::Sub, sub, vec![a, b]),
            emit(Engine::Valu, Opcode::MultiplyAdd, dest, vec![site.predicate, sub, b]),
        ];
        implementations.push(AltImpl {
            name: "packed XOR then original multiply-add".into(),
            ops,
            outputs: vec![dest],
        });
    }
    let defs: HashMap<_, _> = ctx.ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
    for arm in implementations.iter_mut().skip(1) {
        let mut arm_defs = defs.clone();
        arm_defs.extend(arm.ops.iter().filter_map(|op| Some((op.dest?, op.id))));
        compute_ssa_dependencies(&mut arm.ops, &arm_defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    }
    let inline = &mut ctx.ops[site.index];
    inline.opcode = Opcode::Vselect;
    inline.sub_temp_vreg = None;
    cse.retain(|g| g.consumer_indices != [site.index]);
    ctx.vreg_count = next;
    ctx.alt_groups.push(AltGroup {
        conditional_scratch_input: None,
        inline_ops: vec![select_id],
        outputs: vec![output],
        implementations,
        address_bindings: vec![],
    });
    Ok(())
}
