//! Discover alternatives on the SSA used for the final greedy hint. Section repair and
//! barrier elision may have changed both operation IDs and shifts. Only the whole-kernel
//! solver gets these groups. In particular, do not resolve even implementation zero here:
//! it would discard the other implementations and their conditional setup producers.

use super::resolve_alt_groups::GreedyAltPolicy;
use crate::cpsat_scheduler::alt_groups::{Expansion, Optional};
use crate::cpsat_scheduler::{CseGroup, SsaCpsatResult};
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::transform::{
    affine_bit_join, boolean_select_fma, constant_materialization, loaded_address_field, unit_fma, values::MemoryLayout,
};
use crate::types::{Engine, Opcode};
use std::collections::HashSet;
use std::ops::Range;

/// Indices in the append-only group list. Explicit offers outside this pass are
/// neither charged to these families nor mistaken for tagged selections.
pub(crate) struct Tags {
    families: Vec<(&'static str, Range<usize>)>,
    broadcasts: Vec<usize>,
}

impl Tags {
    pub(crate) fn record(&self, ctx: &mut PipelineContext, result: &SsaCpsatResult) -> Result<(), String> {
        let resolution = result.alt_resolution.as_ref();
        let chosen = resolution.map_or(&[][..], |r| r.chosen.as_slice());
        let mut total = 0;
        for (family, range) in &self.families {
            let choices = chosen.get(range.clone()).ok_or("missing CP-SAT resolution for tagged alternatives")?;
            let taken = choices.iter().filter(|&&k| k != 0).count();
            total += taken;
            ctx.transform_sites.push((format!("tag-{family}-taken"), taken));
        }
        ctx.transform_sites.push(("tag-taken".into(), total));
        let retired =
            self.broadcasts.iter().filter(|i| resolution.is_some_and(|r| r.absent_producers.contains(i))).count();
        ctx.transform_sites.push(("tag-broadcasts-retired".into(), retired));
        Ok(())
    }
}

pub(crate) fn enabled(ctx: &PipelineContext) -> bool {
    ctx.config.compiler.greedy_alt_policy == GreedyAltPolicy::Tag
}

pub(crate) fn offer(
    ctx: &mut PipelineContext,
    cse: &[CseGroup],
    shifted: Option<&HashSet<usize>>,
    add_imm: Option<&HashSet<usize>>,
) -> Result<Tags, String> {
    if ctx.subprogram.is_some() || ctx.ops.iter().any(|op| op.cycle >= 0) {
        return Err("tag requires unplaced whole-kernel operations after greedy hint capture".into());
    }
    let original_len = ctx.ops.len();
    let start = ctx.alt_groups.len();
    let reserved = cse.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let mut families = Vec::new();
    let mut next = start;
    let mut record = |name: &'static str, count: usize| {
        families.push((name, next..next + count));
        next += count;
    };

    // Constant recipes need the unexpanded graph. The header promise comes from
    // the build's memory contract, never from observing a particular input.
    let config = &ctx.config.compiler;
    let constants = match (config.transform_header, config.transform_n_nodes, config.transform_batch_size) {
        (Some(header), Some(nodes), Some(batch)) => constant_materialization::offer_tagged(
            ctx,
            &header,
            MemoryLayout::problem_with_tree(nodes, batch),
            cse,
            shifted,
            add_imm,
        )?,
        _ => 0,
    };
    record("constant", constants);
    record("select", boolean_select_fma::offer_tagged_boolean_select_fma(ctx, reserved, cse, shifted)?);
    record("unit-fma", unit_fma::offer_tagged_unit_fma(ctx, reserved, cse, shifted)?);
    record("loaded-address", loaded_address_field::offer_loaded_address_field(ctx)?);
    record("address", affine_bit_join::offer_tagged_addresses(ctx, reserved, cse)?);
    debug_assert_eq!(next, ctx.alt_groups.len());

    // Shared operands are optional producers, not extra independent decisions.
    // A broadcast can disappear only if the selected implementations remove
    // its last live use. Count original broadcasts separately from new setup.
    let roots = |op: &crate::types::SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let exp = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
    exp.check_shared_subtractions(cse, Some(&ctx.vector_group_lanes))?;
    let mut broadcasts = Vec::new();
    let mut shared = 0;
    for (i, membership) in exp.optional.iter().enumerate() {
        if let Some(Optional::Producer { readers }) = membership {
            if i < original_len && exp.ops[i].opcode == Opcode::Vbroadcast {
                broadcasts.push(i);
            }
            if readers.len() > 1 {
                shared += 1;
            }
        }
    }
    for (family, range) in &families {
        ctx.transform_sites.push((format!("tag-{family}-offers"), range.len()));
    }
    ctx.transform_sites.push(("tag-offers".into(), next - start));
    ctx.transform_sites.push(("tag-optional-broadcasts".into(), broadcasts.len()));
    ctx.transform_sites.push(("tag-shared-producers".into(), shared));
    Ok(Tags { families, broadcasts })
}
