//! Dependency computation pass.
//!
//! Computes VReg RAW dependencies, main-memory ordering, packet scratch ordering, and, with `CompilerConfig::greedy_barriers` = round, the
//! round barrier constraints.

use crate::kernel_builder::barrier_elision::{count_barriers, elide_barriers};
use crate::kernel_builder::config::{GreedyBarrierMode, TransformKind};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::memory_contract::check_store_legality;
use crate::kernel_builder::memory_deps::{
    add_barrier_dependencies, compute_memory_dependencies_with_observed_loads, compute_memory_dependencies_with_sinks,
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
        let vgl = if ctx.vector_group_lanes.is_empty() { None } else { Some(&ctx.vector_group_lanes) };
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, vgl);
        if let Some(c) = &ctx.memory_contract {
            check_store_legality(&ctx.ops, &c.contract, c.regions.as_ref())?;
        }
        // Memory edges are filtered against data paths only, before the barrier edges are
        // added: barriers are elided before CP-SAT, so they cannot be what implies an edge.
        let compiler = &ctx.config.compiler;
        let shape =
            compiler.transform_n_nodes.zip(compiler.transform_batch_size).filter(|_| compiler.relax_dead_sink_waw);
        let refine = compiler.transforms.contains(&TransformKind::ObservedVloadLanes);
        let mem = if let Some(problem) = compiler.transform_n_nodes.zip(compiler.transform_batch_size).filter(|_| {
            refine
                && ctx.subprogram.is_none()
                && ctx.memory_contract.as_ref().is_some_and(|contract| {
                    contract.contract.problem == crate::kernel_builder::memory_contract::benchmark::PROBLEM
                })
        }) {
            let observed = crate::kernel_builder::transform::observed_loads::prove(
                &ctx.ops,
                &ctx.vector_group_lanes,
                ctx.zero_vreg,
                problem,
            );
            compute_memory_dependencies_with_observed_loads(&mut ctx.ops, shape, &observed)?
        } else {
            compute_memory_dependencies_with_sinks(&mut ctx.ops, shape)?
        };
        if refine {
            let rule = TransformKind::ObservedVloadLanes.as_str();
            ctx.transform_sites.retain(|(name, _)| name != rule);
            ctx.transform_sites.push((rule.into(), mem.undemanded_load_edges));
        }
        // These edges order scratch versions of overlapping packet loads. They
        // have the same issue latencies as the main-memory ordering edges.
        for (source, target, kind) in packet_select::scratch_edges(&ctx.ops, &ctx.vector_group_lanes)? {
            let source_id = ctx.ops[source].id;
            ctx.ops[target].mem_deps.push((source_id, kind));
            ctx.ops[target].mem_deps.sort_unstable();
            ctx.ops[target].mem_deps.dedup();
        }
        if ctx.config.compiler.greedy_barriers == GreedyBarrierMode::Round {
            add_barrier_dependencies(&mut ctx.ops);
        }
        Ok(if removed > 0 {
            format!("{} ops ({} round barriers dropped); {}", ctx.ops.len(), removed, mem.summary())
        } else {
            format!("{} ops; {}", ctx.ops.len(), mem.summary())
        })
    }
}
