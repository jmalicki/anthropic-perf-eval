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
    order_tied_stores,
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
        // Reader-changing implementations offered after this pass may observe more
        // lanes than the inline graph. Future greedy scratch pressure is not
        // known here, so also keep the edges if rematerialization may run.
        #[cfg(feature = "cpsat")]
        let stable = ctx.config.cpsat.as_ref().is_none_or(|config| {
            let tuning = &config.tuning;
            !(tuning.affine_bit_join
                || tuning.affine_displacement_choice
                || tuning.boolean_select_fma
                || tuning.factored_shallow_addresses
                || tuning.carrier_rebias
                || tuning.cursor_mask_choice
                || tuning.compact_child_staging
                || tuning.loaded_address_field_choice
                || tuning.resident_scalar_const
                || tuning.supplied_affine_select
                || tuning.unit_fma_choice
                || ctx.ops.iter().any(|op| op.parallel_mux_choice)
                || crate::kernel_builder::transform::rematerialize::eligible_mode(
                    ctx.cpsat_scratch_budget(),
                    compiler.enable_valu_shift,
                    tuning.makespan_rows,
                ))
        });
        #[cfg(not(feature = "cpsat"))]
        let stable = true;
        let mem = if let Some(problem) = compiler.transform_n_nodes.zip(compiler.transform_batch_size).filter(|_| {
            refine
                && stable
                && ctx.alt_groups.is_empty()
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
        let ordered_stores = if compiler.allow_ordered_store_ties && ctx.alt_groups.is_empty() {
            order_tied_stores(&mut ctx.ops, compiler.transform_n_nodes.zip(compiler.transform_batch_size))
        } else {
            0
        };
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
