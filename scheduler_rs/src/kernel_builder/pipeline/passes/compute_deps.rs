//! Dependency computation pass.
//!
//! Computes VReg RAW dependencies, main-memory ordering, packet scratch ordering, and, with `CompilerConfig::greedy_barriers` = round, the
//! round barrier constraints.

use crate::kernel_builder::barrier_elision::{count_barriers, elide_barriers};
use crate::kernel_builder::config::GreedyBarrierMode;
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::memory_contract::check_store_legality_with_groups;
use crate::kernel_builder::memory_deps::{
    add_barrier_dependencies, compute_memory_dependencies_with_sinks, order_tied_stores,
};
use crate::kernel_builder::packet_select;
use crate::kernel_builder::pipeline::{Pass, PipelineContext};

/// Computes SSA dependencies.
///
/// Sets `op.dep_ids` on each SSA op from RAW data dependencies and, in
/// `GreedyBarrierMode::Round`, the barrier ordering constraints, and `op.mem_deps` from the
/// main-memory edges that the data dependencies do not imply.
/// Fails if a memory op has no memory location, or (when `PipelineContext::memory_contract`
/// is set) if a store can overwrite a region the memory contract preserves. In
/// `GreedyBarrierMode::None` the barrier pseudo-ops are removed here, so every later pass
/// (bounds, greedy, per-section budget check, CP-SAT) sees one section ordered by data
/// and memory dependencies.
pub struct ComputeDependenciesPass;

impl Pass for ComputeDependenciesPass {
    fn name(&self) -> &'static str {
        "ComputeDependencies"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let mut removed = 0;
        if ctx.config.compiler.greedy_barriers == GreedyBarrierMode::None {
            removed = count_barriers(&ctx.ops);
            if removed > 0 {
                ctx.ops = elide_barriers(std::mem::take(&mut ctx.ops));
            }
        }
        let vgl = if ctx.vector_group_lanes.is_empty() {
            None
        } else {
            Some(&ctx.vector_group_lanes)
        };
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, vgl);
        if let Some(c) = &ctx.memory_contract {
            check_store_legality_with_groups(&ctx.ops, &c.contract, c.regions.as_ref(), &ctx.vector_group_lanes)?;
        }
        // Memory edges are filtered against data paths only, before the barrier edges are
        // added: barriers are elided before CP-SAT, so they cannot be what implies an edge.
        let compiler = &ctx.config.compiler;
        let shape = compiler.transform_n_nodes.zip(compiler.transform_batch_size)
            .filter(|_| compiler.relax_dead_sink_waw);
        let mem = compute_memory_dependencies_with_sinks(&mut ctx.ops, shape)?;
        let ordered_stores = if compiler.allow_ordered_store_ties && ctx.alt_groups.is_empty() {
            order_tied_stores(&mut ctx.ops, compiler.transform_n_nodes.zip(compiler.transform_batch_size))
        } else {
            0
        };
        // These edges order scratch versions of overlapping packet loads. They
        // have the same issue latencies as the main-memory ordering edges.
        for (source, target, kind) in packet_select::scratch_edges(
            &ctx.ops, &ctx.vector_group_lanes,
        )? {
            let source_id = ctx.ops[source].id;
            ctx.ops[target].mem_deps.push((source_id, kind));
            ctx.ops[target].mem_deps.sort_unstable();
            ctx.ops[target].mem_deps.dedup();
        }
        if ctx.config.compiler.greedy_barriers == GreedyBarrierMode::Round {
            add_barrier_dependencies(&mut ctx.ops);
        }
        let summary = if ordered_stores > 0 {
            format!("{}; {ordered_stores} WAW edges allow ordered STORE slots", mem.summary())
        } else {
            mem.summary()
        };
        Ok(if removed > 0 {
            format!("{} ops ({} round barriers dropped); {summary}", ctx.ops.len(), removed)
        } else {
            format!("{} ops; {summary}", ctx.ops.len())
        })
    }
}
