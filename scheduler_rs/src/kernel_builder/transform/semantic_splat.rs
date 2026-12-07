//! Offer a FLOW splat of a scalar as an alternative to an ordinary broadcast.

use std::collections::HashSet;

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::CseGroup;
use crate::kernel_builder::alternating_splat;
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::SsaGraph;

pub(crate) fn offer(ctx: &mut PipelineContext, shared: &[CseGroup]) -> Result<usize, String> {
    if ctx.subprogram.is_some()
        || ctx.ops.iter().any(|op| {
            op.trace_id.is_some() || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
        })
    {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Ok(0);
    }
    let placed: HashSet<_> =
        ctx.vector_group_lanes.iter().flat_map(|(&v, lanes)| std::iter::once(v).chain(lanes.iter().copied())).collect();
    let claimed: HashSet<_> = ctx.alt_groups.iter().flat_map(|group| group.inline_ops.iter().copied()).collect();
    let earlier_templates =
        ctx.alt_groups.iter().flat_map(|group| group.implementations.iter().flat_map(|form| &form.ops));
    let protected: HashSet<_> = ctx
        .ops
        .iter()
        .chain(earlier_templates.clone())
        .flat_map(|op| op.keep_live.iter().flatten().copied().chain(op.delta_vreg))
        .chain(shared.iter().flat_map(|group| [group.true_val, group.false_val]))
        .collect();
    let mut sources = HashSet::new();
    let mut candidates = Vec::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        let [Operand::VReg(src)] = op.srcs.as_slice() else { continue };
        let Some(src_def) = graph.def_index(*src).map(|i| &ctx.ops[i]) else { continue };
        let Some(dest) = op.dest.filter(VReg::is_vector) else { continue };
        if (op.engine, op.opcode) != (Engine::Valu, Opcode::Vbroadcast)
            || !src.is_scalar()
            || placed.contains(src)
            || placed.contains(&dest)
            || protected.contains(&dest)
            || claimed.contains(&src_def.id)
            || claimed.contains(&op.id)
            || src_def.opcode == Opcode::ConstChoice
            || src_def.live_out
            || op.live_out
            || !op.fma_only_deps.is_empty()
            || !op.vselect_only_deps.is_empty()
            || op.dep_ids.iter().any(|&id| id != src_def.id)
            || ctx.ops.iter().chain(earlier_templates.clone()).any(|reader| (reader.dep_ids.contains(&op.id) && !reader.reads().any(|word| word == dest))
                || reader.fma_only_deps.contains(&op.id)
                || reader.vselect_only_deps.contains(&op.id) || reader.mem_deps.iter().any(|&(id, _)| id == op.id))
            || op.keep_live.is_some()
            || op.earliest_issue.is_some()
            || op.delta_vreg.is_some()
            || op.vector_const_alternatives.is_some()
            || !op.mem_deps.is_empty()
            // Preserve the original broadcast-elision path. That path can
            // eliminate broadcasts whose every consumer can shift to ALU.
            || !graph.readers(index).iter().any(|&reader| {
                let consumer = &ctx.ops[reader];
                consumer.engine != Engine::Valu || !consumer.opcode.can_shift_to_alu()
            })
            || !sources.insert(*src)
        {
            continue;
        }
        candidates.push((op.id, *src, dest));
    }
    let Some(&(_, first_source, _)) = candidates.first() else { return Ok(0) };
    let seed = ctx.zero_vreg.unwrap_or(first_source);
    // Rehome an existing nonzero literal only when it is needed even if all
    // splats use their inline arm. Require a direct mandatory store reader.
    let mut nonzero = ctx.ops.iter().enumerate().filter_map(|(index, op)| {
        let dest = op.dest.filter(VReg::is_scalar)?;
        (alternating_splat::is_nonzero_constant(op)
            && !op.live_out
            && !claimed.contains(&op.id)
            && !sources.contains(&dest)
            && !placed.contains(&dest)
            && graph.readers(index).iter().any(|&reader| {
                ctx.ops[reader].engine == Engine::Store
                    && !claimed.contains(&ctx.ops[reader].id)
                    && ctx.ops[reader].reads().any(|value| value == dest)
            }))
        .then_some(dest)
    });
    let first_free_vreg = shared.iter().map(|group| group.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let mut next_reg = ctx.vreg_count.max(first_free_vreg);
    let mut next_op = ctx
        .alt_groups
        .iter()
        .flat_map(|group| group.implementations.iter().flat_map(|form| &form.ops))
        .chain(ctx.ops.iter())
        .map(|op| op.id)
        .max()
        .map_or(0, |id| id + 1);
    let mut fresh = |engine, opcode, width: fn(u32) -> VReg, srcs: Vec<VReg>| {
        let dest = width(next_reg);
        next_reg += 1;
        let op = SsaOp::new(next_op, engine, opcode, Some(dest), srcs.into_iter().map(Operand::VReg).collect());
        next_op += 1;
        (dest, op)
    };

    let mut setup = Vec::new();
    let mask: Vec<_> = (0..VLEN)
        .map(|lane| {
            if lane % 2 == 0 {
                if let Some(word) = nonzero.next() {
                    return word;
                }
            }
            let code = if lane % 2 == 0 { Opcode::Eq } else { Opcode::Xor };
            let (word, op) = fresh(Engine::Alu, code, VReg::scalar, vec![seed, seed]);
            setup.push(op);
            word
        })
        .collect();
    let mut defs = ctx.vreg_def.clone();
    defs.extend(setup.iter().filter_map(|op| Some((op.dest?, op.id))));
    compute_ssa_dependencies(&mut setup, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));

    let mut groups = Vec::new();
    for (id, src, dest) in candidates {
        let mut template = Vec::new();
        let mut carrier = [src; VLEN / 2];
        for word in &mut carrier[1..] {
            let (copy, op) = fresh(Engine::Alu, Opcode::And, VReg::scalar, vec![src, src]);
            template.push(op);
            *word = copy;
        }
        let (alternate, splat) =
            fresh(Engine::Flow, Opcode::AlternatingSplat, VReg::vector, mask.iter().copied().chain(carrier).collect());
        template.push(splat);
        defs.extend(template.iter().filter_map(|op| Some((op.dest?, op.id))));
        compute_ssa_dependencies(&mut template, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        groups.push(AltGroup {
            inline_ops: vec![id],
            outputs: vec![dest],
            implementations: vec![
                AltImpl { name: "broadcast".into(), ops: vec![], outputs: vec![dest] },
                AltImpl { name: "alternating-splat".into(), ops: template, outputs: vec![alternate] },
            ],
            address_bindings: Vec::new(),
            conditional_scratch_input: None,
        });
    }

    let count = groups.len();
    let old_len = ctx.ops.len();
    let old_groups = ctx.alt_groups.len();
    ctx.ops.extend(setup);
    ctx.alt_groups.extend(groups);
    let validation = (|| {
        let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
        let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
        expansion.check_shared_subtractions(shared, Some(&ctx.vector_group_lanes))?;
        alternating_splat::windows(&expansion.ops)?;
        if expansion
            .ops
            .iter()
            .zip(&expansion.optional)
            .any(|(op, presence)| presence.is_some() && ctx.greedy_decisions.shifted_ops.contains(&op.id))
        {
            return Err("alternating splats would replace a shifted operation in the ordinary hint".into());
        }
        Ok::<_, String>(())
    })();
    if validation.is_err() {
        ctx.ops.truncate(old_len);
        ctx.alt_groups.truncate(old_groups);
        return Ok(0);
    }

    // Only program definitions belong to the pipeline. Template definitions are
    // added by alternative resolution if that form is selected.
    ctx.vreg_def.extend(ctx.ops[old_len..].iter().filter_map(|op| Some((op.dest?, op.id))));
    ctx.vreg_count = next_reg;
    Ok(count)
}
