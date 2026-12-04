//! Offer an exact two-bit packet-bias tree as an alternative to a pair of FMAs.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, Opcode, Operand, RegionKind, SsaOp, VReg};

use super::graph::SsaGraph;
use super::values::{MemoryLayout, ValueFacts};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct ScalarForm {
    base: Option<VReg>,
    negative: bool,
    offset: u32,
}

/// Keep each normal R5 address inline and offer the two-bit bias tree independently.
/// The two vector sums are shared optional producers for every matching site.
pub(crate) fn offer_packet_bias_choices(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    if ctx.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Ok(0);
    }
    let facts = ValueFacts::compute(&graph, ctx.zero_vreg, &MemoryLayout::problem(0), &[]);
    let existing: HashSet<_> = ctx.alt_groups.iter().flat_map(|g| g.inline_ops.iter().copied()).collect();
    let aliases: HashSet<_> =
        ctx.vector_group_lanes.iter().flat_map(|(&v, lanes)| std::iter::once(v).chain(lanes.iter().copied())).collect();
    let mut next_reg = ctx.vreg_count.max(first_vreg);
    let mut next_id = ctx
        .ops
        .iter()
        .map(|op| op.id)
        .chain(
            ctx.alt_groups
                .iter()
                .flat_map(|group| group.implementations.iter())
                .flat_map(|implementation| implementation.ops.iter().map(|op| op.id)),
        )
        .max()
        .map_or(0, |id| id + 1);
    let mut make = |engine, opcode, sources: Vec<VReg>, origin: &SsaOp| {
        let result = VReg::vector(next_reg);
        next_reg += 1;
        let mut op =
            SsaOp::new(next_id, engine, opcode, Some(result), sources.into_iter().map(Operand::VReg).collect());
        next_id += 1;
        op.source = origin.source;
        op.source_info = origin.source_info.clone();
        op.region = origin.region;
        op.var_type = origin.var_type;
        (result, op)
    };
    let safe = |op: &SsaOp, dest: VReg, output: bool| {
        !existing.contains(&op.id)
            && (!aliases.contains(&dest) || (output && ctx.vector_group_lanes.contains_key(&dest)))
            && !graph.is_kept_live(dest)
            && op.trace_id.is_none()
            && op.keep_live.is_none()
            && !op.live_out
            && op.earliest_issue.is_none()
    };
    let is_bit = |v: VReg| {
        let Some(op) = graph.def_op(v) else { return false };
        if op.engine != Engine::Valu || op.opcode != Opcode::And {
            return false;
        }
        let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return false };
        (facts.value(&graph, *a) == Some(1) && !facts.relies_on_assumption(&graph, *a))
            || (facts.value(&graph, *b) == Some(1) && !facts.relies_on_assumption(&graph, *b))
    };
    // Reuse an already-emitted broadcast of the needed scalar affine value.
    // The map only uses proved constants and one symbolic base, so matching
    // forms implies equality for every input and on both header layouts.
    let known = |v| facts.value(&graph, v).filter(|_| !facts.relies_on_assumption(&graph, v)).map(|v| v as u32);
    let mut scalar_forms: HashMap<VReg, ScalarForm> = HashMap::new();
    let mut vector_forms: HashMap<ScalarForm, Vec<(usize, VReg)>> = HashMap::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if dest.is_scalar() {
            let opaque = ScalarForm { base: Some(dest), negative: false, offset: 0 };
            let form = known(dest)
                .map(|offset| ScalarForm { base: None, negative: false, offset })
                .or_else(|| {
                    let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
                    let (a, b) = (*scalar_forms.get(a)?, *scalar_forms.get(b)?);
                    if op.engine != Engine::Alu {
                        return None;
                    }
                    match op.opcode {
                        Opcode::Add if a.base.is_none() => {
                            Some(ScalarForm { offset: a.offset.wrapping_add(b.offset), ..b })
                        }
                        Opcode::Add if b.base.is_none() => {
                            Some(ScalarForm { offset: a.offset.wrapping_add(b.offset), ..a })
                        }
                        Opcode::Sub if b.base.is_none() => {
                            Some(ScalarForm { offset: a.offset.wrapping_sub(b.offset), ..a })
                        }
                        Opcode::Sub if a.base.is_none() => Some(ScalarForm {
                            base: b.base,
                            negative: !b.negative,
                            offset: a.offset.wrapping_sub(b.offset),
                        }),
                        _ => None,
                    }
                })
                .unwrap_or(opaque);
            scalar_forms.insert(dest, form);
        } else if op.engine == Engine::Valu && op.opcode == Opcode::Vbroadcast {
            if let [Operand::VReg(src)] = op.srcs.as_slice() {
                if let Some(&form) = scalar_forms.get(src) {
                    vector_forms.entry(form).or_default().push((index, dest));
                }
            }
        }
    }
    let mut shared: HashMap<(VReg, VReg, VReg), (VReg, VReg)> = HashMap::new();
    let mut setups = Vec::new();
    let mut groups = Vec::new();
    for (index, final_op) in ctx.ops.iter().enumerate() {
        if final_op.engine != Engine::Valu
            || final_op.opcode != Opcode::MultiplyAdd
            || !final_op
                .region
                .is_some_and(|r| matches!(r.kind, RegionKind::TreeAccess(_)) && r.round == Some(5) && r.group.is_some())
        {
            continue;
        }
        let Some(dest) = final_op.dest else { continue };
        let [Operand::VReg(low), Operand::VReg(weight), Operand::VReg(prefix)] = final_op.srcs.as_slice() else {
            continue;
        };
        if !safe(final_op, dest, true) || !is_bit(*low) {
            continue;
        }
        let Some(prefix_index) = graph.def_index(*prefix) else { continue };
        let prefix_op = &ctx.ops[prefix_index];
        if prefix_op.engine != Engine::Valu
            || prefix_op.opcode != Opcode::MultiplyAdd
            || prefix_op.region != final_op.region
            || graph.readers(prefix_index) != [index]
            || !safe(prefix_op, *prefix, false)
        {
            continue;
        }
        let [Operand::VReg(carried), Operand::VReg(scale), Operand::VReg(bias)] = prefix_op.srcs.as_slice() else {
            continue;
        };
        let Some(select_index) = graph.def_index(*bias) else { continue };
        let select = &ctx.ops[select_index];
        if select.engine != Engine::Flow
            || select.opcode != Opcode::Vselect
            || select.region != final_op.region
            || graph.readers(select_index) != [prefix_index]
            || !safe(select, *bias, false)
        {
            continue;
        }
        let [Operand::VReg(high), Operand::VReg(yes), Operand::VReg(no)] = select.srcs.as_slice() else { continue };
        let reuse = |v: VReg| -> Option<VReg> {
            let source = graph.broadcast_source(v)?;
            let mut form = *scalar_forms.get(&source)?;
            form.offset = form.offset.wrapping_add(known(*weight)?);
            vector_forms.get(&form)?.iter().find(|(i, _)| *i < select_index).map(|(_, v)| *v)
        };
        let (yes_plus, no_plus) = *shared.entry((*yes, *no, *weight)).or_insert_with(|| {
            let mut plus = |v| {
                if let Some(existing) = reuse(v) {
                    return existing;
                }
                let (result, mut op) = make(Engine::Valu, Opcode::Add, vec![v, *weight], final_op);
                op.region = None;
                op.source_info = None;
                setups.push(op);
                result
            };
            (plus(*yes), plus(*no))
        });
        let (a, x) = make(Engine::Flow, Opcode::Vselect, vec![*low, yes_plus, *yes], final_op);
        let (b, y) = make(Engine::Flow, Opcode::Vselect, vec![*low, no_plus, *no], final_op);
        let (chosen, z) = make(Engine::Flow, Opcode::Vselect, vec![*high, a, b], final_op);
        let (out, fma) = make(Engine::Valu, Opcode::MultiplyAdd, vec![*carried, *scale, chosen], final_op);
        groups.push(AltGroup {
            inline_ops: vec![select.id, prefix_op.id, final_op.id],
            outputs: vec![dest],
            implementations: vec![
                AltImpl { name: "normal".into(), ops: vec![], outputs: vec![dest] },
                AltImpl { name: "full-bias".into(), ops: vec![x, y, z, fma], outputs: vec![out] },
            ],
        });
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let mut defs = ctx.vreg_def.clone();
    for op in &setups {
        defs.insert(op.dest.expect("setup output"), op.id);
    }
    compute_ssa_dependencies(&mut setups, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    let mut template_defs = defs.clone();
    for group in &groups {
        for op in &group.implementations[1].ops {
            template_defs.insert(op.dest.expect("template output"), op.id);
        }
    }
    for group in &mut groups {
        compute_ssa_dependencies(
            &mut group.implementations[1].ops,
            &template_defs,
            ctx.zero_vreg,
            Some(&ctx.vector_group_lanes),
        );
    }
    let start = ctx.ops.len();
    let setup_count = setups.len();
    ctx.ops.extend(setups);
    let mut combined = ctx.alt_groups.clone();
    combined.extend(groups.iter().cloned());
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ctx.ops, &combined, &roots, Some(&ctx.vector_group_lanes));
    let preserves_hint = expansion.as_ref().is_ok_and(|e| {
        e.optional
            .iter()
            .zip(&e.ops)
            .all(|(presence, op)| presence.is_none() || !ctx.greedy_decisions.shifted_ops.contains(&op.id))
    });
    if !preserves_hint {
        ctx.ops.truncate(start);
        return Err(expansion
            .err()
            .unwrap_or_else(|| "packet bias offers would lose a shifted baseline producer".into()));
    }
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    ctx.transform_sites.push(("packet-full-bias-setup".into(), setup_count));
    let count = groups.len();
    ctx.alt_groups.extend(groups);
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::AccessEncoding;
    use crate::kernel_builder::pipeline::PipelineConfig;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::RegionTag;

    fn fixture(preexisting: bool, mask: i64) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let input = e.emit_load(zero);
        let raw = e.emit_vload(zero);
        let mask = e.emit_const_choice(mask);
        let mask = e.emit_vbroadcast(mask);
        let low = e.emit_valu(Opcode::And, raw, mask);
        let factor = e.emit_const_choice(-3);
        let weight = e.emit_vbroadcast(factor);
        let scale = e.emit_const_choice(4);
        let scale = e.emit_vbroadcast(scale);
        let mut vector = |constant: i64, e: &mut SsaEmitContext| {
            let c = e.emit_const_choice(constant);
            let value = e.emit_alu(Opcode::Sub, c, input);
            e.emit_vbroadcast(value)
        };
        let yes = vector(27, &mut e);
        let no = vector(33, &mut e);
        if preexisting {
            let a = vector(24, &mut e);
            let b = vector(30, &mut e);
            let ptr = e.emit_const_choice(200);
            e.emit_vstore(ptr, a);
            let ptr = e.emit_const_choice(208);
            e.emit_vstore(ptr, b);
        }
        for group in 0..2 {
            let region = RegionTag {
                id: group,
                kind: RegionKind::TreeAccess(AccessEncoding::Gather),
                round: Some(5),
                group: Some(group),
                depth: Some(5),
            };
            let bias = e.emit_vselect(raw, yes, no);
            e.ops.last_mut().unwrap().region = Some(region);
            let prefix = e.emit_fma(raw, scale, bias);
            e.ops.last_mut().unwrap().region = Some(region);
            let out = e.emit_fma(low, weight, prefix);
            e.ops.last_mut().unwrap().region = Some(region);
            if group == 1 {
                for (lane, value) in e.decompose_vector(out).into_iter().enumerate() {
                    let ptr = e.emit_const_choice(24 + lane as i64);
                    e.emit_store(ptr, value);
                }
            } else {
                let ptr = e.emit_const_choice(16);
                e.emit_vstore(ptr, out);
            }
        }
        compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, Some(&e.vector_group_lanes));
        let p = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        };
        PipelineContext::new(p, PipelineConfig::default())
    }

    #[test]
    fn reuses_existing_full_bias_vectors_for_each_independent_site() {
        let mut ctx = fixture(true, 1);
        let start = ctx.ops.len();
        assert_eq!(offer_packet_bias_choices(&mut ctx, 0).unwrap(), 2);
        assert_eq!(ctx.ops.len(), start, "existing full biases need no new setup");
        assert_eq!(ctx.alt_groups.len(), 2);
        for group in &ctx.alt_groups {
            assert_eq!(group.inline_ops.len(), 3);
            assert_eq!(group.implementations[1].ops.len(), 4);
        }
        let exp = Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.engine == Engine::Store,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap();
        assert_eq!(exp.groups.len(), 2);
    }

    #[test]
    fn every_choice_combination_preserves_memory() {
        use crate::cpsat_scheduler::alt_groups::{resolve, AltResolution};
        use crate::kernel_builder::transform::interp;
        use std::collections::{BTreeSet, HashMap};

        for preexisting in [false, true] {
            let mut ctx = fixture(preexisting, 1);
            let baseline = ctx.ops.clone();
            assert_eq!(offer_packet_bias_choices(&mut ctx, 0).unwrap(), 2);
            let expansion = Expansion::build(
                &ctx.ops,
                &ctx.alt_groups,
                &|op| op.engine == Engine::Store,
                Some(&ctx.vector_group_lanes),
            )
            .unwrap();
            let program = |ops| SsaProgram {
                ops,
                vreg_def: HashMap::new(),
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives.clone(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            };
            for choices in [[0, 0], [0, 1], [1, 0], [1, 1]] {
                let absent_producers = BTreeSet::new();
                let resolution = AltResolution { chosen: choices.to_vec(), absent_producers };
                let ops = resolve(&expansion, &vec![0; expansion.ops.len()], &resolution).unwrap();
                for seed in [0u32, 1, u32::MAX - 3] {
                    let memory: Vec<_> = (0u32..216).map(|i| seed.wrapping_add(i.wrapping_mul(31))).collect();
                    let mut expected = memory.clone();
                    let mut actual = memory;
                    interp::run(&program(baseline.clone()), &mut expected).unwrap();
                    interp::run(&program(ops.clone()), &mut actual).unwrap();
                    assert_eq!(actual, expected, "choices {choices:?} with existing={preexisting}");
                }
            }
        }
    }

    #[test]
    fn chosen_decomposed_output_rebinds_each_lane_definer() {
        use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltResolution};
        use std::collections::BTreeSet;

        let mut ctx = fixture(true, 1);
        assert_eq!(offer_packet_bias_choices(&mut ctx, 0).unwrap(), 2);
        let vector = ctx.alt_groups[1].outputs[0];
        let lanes = ctx.vector_group_lanes[&vector].clone();
        let old = ctx.vreg_def[&vector];
        let exp = Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.engine == Engine::Store,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap();
        let template = ctx.alt_groups[1].implementations[1].outputs[0];
        let template_id = ctx.alt_groups[1].implementations[1].ops.last().unwrap().id;
        let readers: Vec<_> = exp
            .ops
            .iter()
            .enumerate()
            .filter(|(_, op)| op.engine == Engine::Store && op.reads().any(|v| lanes.contains(&v)))
            .collect();
        assert_eq!(readers.len(), 8);
        for (index, op) in readers {
            assert!(op.dep_ids.contains(&template_id));
            assert!(exp.output_reads.contains(&(template, index)));
        }
        let res = AltResolution { chosen: vec![0, 1], absent_producers: BTreeSet::new() };
        apply_resolution(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            Some(&ctx.vector_group_lanes),
            &vec![0; exp.ops.len()],
            Some(&res),
            &mut vec![],
            &mut vec![],
        )
        .unwrap();
        let current = ctx.vreg_def[&vector];
        assert_ne!(current, old);
        assert!(lanes.iter().all(|lane| ctx.vreg_def.get(lane) == Some(&current)));
    }

    #[test]
    fn missing_biases_are_shared_optional_setup_and_nonbits_are_rejected() {
        let mut ctx = fixture(false, 1);
        let start = ctx.ops.len();
        assert_eq!(offer_packet_bias_choices(&mut ctx, 0).unwrap(), 2);
        assert_eq!(ctx.ops.len(), start + 2);
        let exp = Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.engine == Engine::Store,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap();
        assert!(exp.optional[start].is_some() && exp.optional[start + 1].is_some());
        let mut bad = fixture(false, 3);
        assert_eq!(offer_packet_bias_choices(&mut bad, 0).unwrap(), 0);
    }
}
