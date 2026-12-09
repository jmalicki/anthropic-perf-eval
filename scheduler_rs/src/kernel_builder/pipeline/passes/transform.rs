//! Transform pass: apply rewrite rules to the finished SSA program.
//!
//! Runs first, before `ComputeDependenciesPass`, on the program exactly as emitted (before
//! dead code elimination). Each rule in `CompilerConfig::transforms` reads only the ops, never
//! emitter state (see `kernel_builder::transform`). With no transforms configured it does
//! nothing, so default output is unchanged.
//!
//! `tree-access` is the exception: the kernel builder emits the canonical program with every
//! alternative of every choice site built next to it by the emitter's own builders (dead code;
//! `PipelineContext::tree_access` holds the record), and the transform selects among them
//! (`transform::apply`). The record's op indices are those of the program as emitted, so it
//! must be the first transform (`KernelConfig::check_transforms`).
//!
//! Rules apply in the order given. `prune-index`, `select-bits-path` and `mirror-index`
//! declare the input precondition `InitialIndicesZero` and `values-only` the output contract `IndicesNotObserved`
//! (`transform::values::Assumption`). The critical-path rules (`reassociate-gather-xor`,
//! `index-early-*`, `select-xor-pushdown-*`) declare nothing: they regroup ops by identities
//! that hold for every operand value.
//!
//! Op ids are renumbered by a transform, so ids that refer to the program (for example the
//! CP-SAT `forced_shifts`) mean ops of the transformed program, as the scheduler JSON of a
//! run with the same transforms lists them; `build_and_schedule_cpsat` checks they name
//! vector ops of it.

use crate::kernel_builder::config::{AccessEncoding, TransformKind};
use crate::kernel_builder::pipeline::{Pass, PipelineContext};
use crate::kernel_builder::transform::affine_packet_address::apply_affine_packet_address;
use crate::kernel_builder::transform::two_bit_path::apply_two_bit_path;
use crate::kernel_builder::transform::coalesce_loads::apply_coalesce_loads;
use crate::kernel_builder::transform::header_read::{apply_header_load_forward, apply_header_read};
use crate::kernel_builder::transform::pointer_increments::apply_pointer_increments;
use crate::kernel_builder::transform::route_produced_lanes::{apply_selected, RouteSelection};
use crate::kernel_builder::transform::{
    apply_early_branch_bit, apply_early_select_bit, apply_gather_xor, apply_hash_tail_fold, HashTailFoldRule, apply_index_early, apply_select_xor, EarlyBranchBitSite, GatherXorRule, IndexEarlyRule, IndexEarlySites, SelectXorRounds,
    SelectXorRule,
};
use crate::kernel_builder::transform::{
    apply_hash_merge, apply_mirror_index, apply_prune_index, apply_select_bits, apply_tree_access_selection,
    apply_values_only, HashMergeRule,
    MirrorIndexRule, PruneIndexRule, SelectBitsRule, ValuesOnlyRule,
};
use crate::kernel_builder::transform::{memory_forward::apply_memory_forward, MemoryLayout};
use crate::kernel_builder::transform::fused_load_window::apply_fused_load_window;
use crate::kernel_builder::transform::pack_xor::{apply_pack_xor, apply_pack_xor_banks};
use crate::kernel_builder::transform::packet_grandchild_bank;
use crate::kernel_builder::transform::address_cse::apply_address_cse;
use crate::kernel_builder::transform::pure_cse::apply_pure_cse;
use crate::kernel_builder::transform::vector_constants::{apply_vector_constant_offers, apply_vector_constants};
use crate::kernel_builder::SsaProgram;

/// What one transform did.
pub struct TransformOutcome {
    /// One line for the log.
    pub summary: String,
    /// Sites rewritten.
    pub sites: usize,
    /// Why the program was left unchanged although sites matched, if it was.
    pub refused: Option<String>,
}

fn rule_outcome((p, r): (SsaProgram, crate::kernel_builder::transform::RuleReport)) -> (SsaProgram, TransformOutcome) {
    let sites = if r.refused.is_some() { 0 } else { r.n_sites() };
    (p, TransformOutcome { summary: r.summary(), sites, refused: r.refused.clone() })
}

/// Apply one transform to a program.
///
/// # Arguments
/// * `program` - The program.
/// * `t` - The transform.
/// * `batch_size` - Batch size for the memory layout (`prune-index`, `values-only`).
///
/// # Returns
/// The rewritten program (unchanged when nothing matched or the surgery refused it) and the
/// outcome; `Err` only for a missing batch size or an inconsistency the surgery found.
pub fn apply_transform(
    program: SsaProgram,
    t: TransformKind,
    batch_size: Option<usize>,
) -> Result<(SsaProgram, TransformOutcome), String> {
    apply_transform_with(program, t, batch_size, None)
}

/// `apply_transform` with the tree's size known (`MemoryLayout::n_nodes`), as the pass runs it.
///
/// # Arguments
/// * `program`, `t`, `batch_size` - As `apply_transform`.
/// * `n_nodes` - Words in the tree, if known.
pub fn apply_transform_with(
    program: SsaProgram,
    t: TransformKind,
    batch_size: Option<usize>,
    n_nodes: Option<usize>,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let layout = || -> Result<MemoryLayout, String> {
        let b = batch_size.ok_or_else(|| {
            format!("transform {} needs the batch size (CompilerConfig::transform_batch_size)", t.as_str())
        })?;
        Ok(match n_nodes {
            Some(n) => MemoryLayout::problem_with_tree(n, b),
            None => MemoryLayout::problem(b),
        })
    };
    Ok(match t {
        TransformKind::CoalesceLoads => rule_outcome(apply_coalesce_loads(program, layout()?)?),
        TransformKind::HeaderRead => rule_outcome(apply_header_read(program, layout()?)?),
        TransformKind::HeaderLoadForward => rule_outcome(apply_header_load_forward(program, layout()?)?),
        TransformKind::DeadVstorePadding => rule_outcome(crate::kernel_builder::transform::dead_vstore_padding::apply_dead_vstore_padding(program, layout()?, &crate::kernel_builder::memory_contract::benchmark::frame_preserving())?),
        TransformKind::CompactChildStaging => crate::kernel_builder::transform::child_staging::apply(
            program,
            n_nodes.ok_or("compact-child-staging requires the tree size")?,
            batch_size.ok_or("compact-child-staging requires the batch size")?,
            &crate::kernel_builder::memory_contract::benchmark::frame_preserving(),
        )?,
        TransformKind::PointerIncrements => rule_outcome(apply_pointer_increments(program, layout()?, 0)?),
        TransformKind::LoadedAddressField => rule_outcome(
            crate::kernel_builder::transform::loaded_address_field::apply_loaded_address_field(program, layout()?)?,
        ),
        TransformKind::ParallelMuxDelta | TransformKind::ParallelMuxFma => rule_outcome(
            crate::kernel_builder::transform::collected_field_select::apply_parallel_mux(
                program, MemoryLayout::problem(0), t == TransformKind::ParallelMuxFma,
            )?,
        ),
        TransformKind::CollectedFieldSelectDelta | TransformKind::CollectedFieldSelectFma => rule_outcome(
            crate::kernel_builder::transform::collected_field_select::apply_collected_field_select(
                program,
                layout()?,
                t == TransformKind::CollectedFieldSelectFma,
            )?,
        ),
        TransformKind::MemoryForward => rule_outcome(apply_memory_forward(program, layout()?)?),
        TransformKind::EarlyBranchBit => rule_outcome(apply_early_branch_bit(program, |_| true)?),
        TransformKind::EarlySelectBit => rule_outcome(apply_early_select_bit(program, |_| true)?),
        TransformKind::PacketGrandchildBank => packet_grandchild_bank::apply(
            program,
            n_nodes.ok_or("packet-grandchild-bank needs the tree size")?,
            batch_size.ok_or("packet-grandchild-bank needs the batch size")?,
            None,
            None,
            false,
            None,
            &[],
            false,
            &[],
            &[],
        )?,
        TransformKind::CancelXorMasks => crate::kernel_builder::transform::xor_masks::apply(program, layout()?)?,
        TransformKind::PacketAddressMixed => crate::kernel_builder::transform::address_forms::apply_automatic_mixed(program, layout()?)?,
        TransformKind::PackXorStrided => crate::kernel_builder::transform::pack_xor::apply_strided_pack_xor(program, layout()?)?,
        TransformKind::PackXor => apply_pack_xor(program, layout()?, None)?,
        TransformKind::SharedRoute => return Err("shared-route requires the transform pipeline".into()),
        TransformKind::LatePureCse => return Err("late-pure-cse requires the transform pipeline".into()),
        TransformKind::ResidentVectorLiteral => rule_outcome(crate::kernel_builder::transform::resident_vector_literal::apply(program)?),
        TransformKind::AddressCse => rule_outcome(apply_address_cse(program, layout()?)?),
        TransformKind::UnitScaleFma => rule_outcome(crate::kernel_builder::transform::unit_fma::lower(program)?),
        TransformKind::ObservedVloadLanes => return Err("observed-vload-lanes runs in ComputeDependencies".into()),
        TransformKind::VectorConstants => rule_outcome(apply_vector_constants(program)?),
        TransformKind::VectorConstantsChoice => rule_outcome(apply_vector_constant_offers(program)?),
        TransformKind::PureCse => {
            let (p, report, _) = apply_pure_cse(program, None, None)?;
            rule_outcome((p, report))
        }
        TransformKind::ReassociateGatherXor => rule_outcome(apply_gather_xor(program, &GatherXorRule, |_| true)?),
        TransformKind::HashTailFold => rule_outcome(apply_hash_tail_fold(program, &HashTailFoldRule, |_| true)?),
        TransformKind::IndexEarlyFinal => {
            rule_outcome(apply_index_early(program, &IndexEarlyRule { sites: IndexEarlySites::Final }, |_| true)?)
        }
        TransformKind::IndexEarlyFirstGather => {
            rule_outcome(apply_index_early(program, &IndexEarlyRule { sites: IndexEarlySites::FirstGather }, |_| true)?)
        }
        TransformKind::SelectXorPushdownFirstPass => {
            // The first pass is rounds 0 to the forest height; a full tree of height h has
            // 2^(h+1) - 1 nodes.
            let n = n_nodes.ok_or_else(|| {
                format!("transform {} needs the tree size (CompilerConfig::transform_n_nodes)", t.as_str())
            })?;
            let forest_height = crate::kernel_builder::config::full_tree_height(n)?;
            let rule = SelectXorRule { rounds: SelectXorRounds::FirstPass { forest_height } };
            rule_outcome(apply_select_xor(program, &rule, |_| true)?)
        }
        TransformKind::SelectXorPushdownAll => {
            rule_outcome(apply_select_xor(program, &SelectXorRule { rounds: SelectXorRounds::All }, |_| true)?)
        }
        TransformKind::HashMerge => {
            let (p, r) = apply_hash_merge(program, &HashMergeRule::default(), |_| true)?;
            (p, TransformOutcome { summary: r.summary(), sites: r.sites, refused: r.refused.clone() })
        }
        TransformKind::PruneIndex => {
            let (p, r) = apply_prune_index(program, &PruneIndexRule { layout: layout()?, ..PruneIndexRule::for_problem(0) }, |_| true)?;
            let sites = if r.refused.is_some() { 0 } else { r.n_sites() };
            (p, TransformOutcome { summary: r.summary(), sites, refused: r.refused.clone() })
        }
        TransformKind::ValuesOnly => {
            let (p, r) = apply_values_only(program, &ValuesOnlyRule { layout: layout()?, ..ValuesOnlyRule::for_problem(0) }, |_| true)?;
            let sites = if r.refused.is_some() { 0 } else { r.n_sites() };
            (p, TransformOutcome { summary: r.summary(), sites, refused: r.refused.clone() })
        }
        TransformKind::MirrorIndex => {
            let (p, r) = apply_mirror_index(program, &MirrorIndexRule { layout: layout()?, ..MirrorIndexRule::for_problem(0) })?;
            let sites = if r.refused.is_some() { 0 } else { r.n_sites() };
            (p, TransformOutcome { summary: r.summary(), sites, refused: r.refused.clone() })
        }
        TransformKind::RouteLanesScratchOne | TransformKind::RouteLanesBankOne | TransformKind::RouteLanesBankSites => {
            let nodes = n_nodes.ok_or("lane routing needs the tree size")?;
            let batch = batch_size.ok_or("lane routing needs the batch size")?;
            let selection = RouteSelection {
                bank: t != TransformKind::RouteLanesScratchOne,
                ordinal: None,
                ordinals: None,
                discover: t == TransformKind::RouteLanesBankSites,
            };
            let (program, outcome, _) = apply_selected(program, nodes, batch, selection, 1)?;
            return Ok((program, outcome));
        }
        TransformKind::MemoryBankSelect | TransformKind::MemoryBankSelectForceOne => {
            let nodes = n_nodes.ok_or("memory bank select needs the tree size")?;
            let batch = batch_size.ok_or("memory bank select needs the batch size")?;
            return crate::kernel_builder::transform::memory_bank_select::apply(
                program, nodes, batch, t == TransformKind::MemoryBankSelectForceOne,
            );
        }
        TransformKind::SnapshotTable => return Err("snapshot-table requires the pipeline's memory contract".into()),
        TransformKind::FusedLoadWindow => rule_outcome(apply_fused_load_window(program, layout()?)?),
        TransformKind::TwoBitPath => {
            let (program, report, _) = apply_two_bit_path(program, layout()?, None)?;
            rule_outcome((program, report))
        }
        TransformKind::AffineBitJoin => rule_outcome(crate::kernel_builder::transform::affine_bit_join::force(program)?),
        TransformKind::AffinePacketAddress => rule_outcome(apply_affine_packet_address(program, layout()?, None, false, None)?),
        TransformKind::AffineDisplacement => rule_outcome(
            crate::kernel_builder::transform::affine_displacement::apply(program)?,
        ),
        TransformKind::TreeAccess => {
            return Err("transform tree-access needs the emitter's instantiation record: it runs only in \
                        TransformPass, first, on a program from the kernel builder"
                .into())
        }
        TransformKind::SelectBitsPath => {
            let (p, r) = apply_select_bits(program, &SelectBitsRule { layout: layout()?, ..SelectBitsRule::for_problem(0) }, |_| true)?;
            let sites = if r.refused.is_some() { 0 } else { r.n_sites() };
            (p, TransformOutcome { summary: r.summary(), sites, refused: r.refused.clone() })
        }
    })
}

/// The `tree-access` transform: select the planned alternative of every site.
///
/// # Arguments
/// * `program` - The context's program, as emitted.
/// * `ctx` - The context; its `tree_access` record is taken, so a second application fails.
///
/// # Returns
/// The planned program and the outcome; `sites` counts the sites that no longer gather.
fn apply_tree_access(program: SsaProgram, ctx: &mut PipelineContext) -> Result<(SsaProgram, TransformOutcome), String> {
    let plan = ctx
        .config
        .compiler
        .transform_access_plan
        .clone()
        .ok_or("transform tree-access needs a plan (CompilerConfig::transform_access_plan)")?;
    let (spec, inst) = ctx.tree_access.take().ok_or(
        "transform tree-access: no instantiation record for this program (it must be the first transform, on a \
         program built by the kernel builder with this transform configured)",
    )?;
    let ops_before = program.ops.len();
    let program = apply_tree_access_selection(&spec, &plan, program, &inst)?;
    let sites = inst
        .sites
        .iter()
        .filter(|s| plan[s.round as usize][s.group as usize] != AccessEncoding::Gather)
        .count();
    let summary = format!(
        "tree-access: {} of {} choice sites select instead of gathering; {} ops (instantiated: {})",
        sites,
        inst.sites.len(),
        program.ops.len(),
        ops_before
    );
    Ok((program, TransformOutcome { summary, sites, refused: None }))
}

/// Applies `CompilerConfig::transforms` in order.
pub struct TransformPass;

impl Pass for TransformPass {
    fn name(&self) -> &'static str {
        "Transform"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let mut transforms = ctx.config.compiler.transforms.clone();
        let late_cse = transforms.contains(&TransformKind::LatePureCse);
        // These consumers need the live addresses selected by the deferred packet pass.
        let after_addresses = |kind: &TransformKind| matches!(
            kind, TransformKind::ParallelMuxFma | TransformKind::ParallelMuxDelta | TransformKind::AddressCse | TransformKind::ResidentVectorLiteral | TransformKind::PacketAddressMixed | TransformKind::UnitScaleFma | TransformKind::AffineBitJoin
        );
        if transforms.contains(&TransformKind::ResidentVectorLiteral) {
            if !ctx.config.forced_shift_ids().is_empty() {
                return Err("resident-vector-literal cannot reuse forced shift IDs from the original graph".into());
            }
            #[cfg(feature = "cpsat")]
            if ctx.config.cpsat.as_ref().is_some_and(|config| {
                !config.tuning.choice_restrictions.is_empty() || config.tuning.makespan_lower_bound.is_some()
            }) {
                return Err("resident-vector-literal requires scheduling certificates for the transformed graph".into());
            }
        }
        if transforms.contains(&TransformKind::AffineBitJoin) {
            if !ctx.config.forced_shift_ids().is_empty() {
                return Err("affine-bit-join cannot reuse forced shift IDs from the original graph".into());
            }
            #[cfg(feature = "cpsat")]
            if ctx.config.cpsat.as_ref().is_some_and(|config| {
                !config.tuning.choice_restrictions.is_empty() || config.tuning.makespan_lower_bound.is_some()
            }) {
                return Err("affine-bit-join requires scheduling certificates for the transformed graph".into());
            }
        }
        if transforms.contains(&TransformKind::PacketAddressMixed) {
            if !ctx.config.forced_shift_ids().is_empty() || !ctx.config.compiler.address_forms.is_empty() {
                return Err("packet-address-mixed requires scheduling choices for the discovered graph".into());
            }
            #[cfg(feature = "cpsat")]
            if ctx.config.cpsat.as_ref().is_some_and(|config| {
                !config.tuning.choice_restrictions.is_empty() || config.tuning.makespan_lower_bound.is_some()
            }) {
                return Err("packet-address-mixed requires scheduling certificates for the transformed graph".into());
            }
        }
        if transforms.contains(&TransformKind::UnitScaleFma) {
            if !ctx.config.forced_shift_ids().is_empty() {
                return Err("unit-scale-fma requires shift IDs from the transformed graph".into());
            }
            #[cfg(feature = "cpsat")]
            if let Some(config) = &ctx.config.cpsat {
                if config.tuning.unit_fma_choice {
                    return Err("choose unit-scale-fma for eager lowering or cpsat-unit-fma-choice for an open choice".into());
                }
                if !config.tuning.choice_restrictions.is_empty() || config.tuning.makespan_lower_bound.is_some() {
                    return Err("unit-scale-fma requires scheduling certificates for the transformed graph".into());
                }
            }
        }
        let late: Vec<_> = transforms.iter().copied().filter(after_addresses).collect();
        transforms.retain(|kind| {
            !matches!(kind, TransformKind::LatePureCse | TransformKind::ObservedVloadLanes) && !after_addresses(kind)
        });
        let ordinal = ctx.config.compiler.route_lane_site;
        if ordinal.is_some() && !matches!(
            transforms.last(), Some(TransformKind::RouteLanesScratchOne | TransformKind::RouteLanesBankOne)
        ) {
            return Err("route_lane_site requires a terminal one-site lane routing transform".into());
        }
        if transforms.is_empty() && !late_cse && late.is_empty() && ctx.config.compiler.address_forms.is_empty() {
            return Ok("none".into());
        }
        if transforms.iter().rev().skip(1).any(|t| {
            matches!(
                t,
                TransformKind::MemoryBankSelect
                    | TransformKind::MemoryBankSelectForceOne
                    | TransformKind::SnapshotTable
                    | TransformKind::RouteLanesScratchOne
                    | TransformKind::RouteLanesBankOne
                    | TransformKind::RouteLanesBankSites
                    | TransformKind::SharedRoute
            )
        }) {
            return Err("a memory bank select, snapshot table, or lane routing transform must run once, after all other transforms".into());
        }
        let batch_size = ctx.config.compiler.transform_batch_size;
        let n_nodes = ctx.config.compiler.transform_n_nodes;
        let mut summaries = Vec::new();
        for t in transforms {
            // A copy: on an error the context keeps the program as it was before this
            // transform (the earlier transforms' result), for the error export.
            let program = SsaProgram {
                ops: ctx.ops.clone(),
                vreg_def: ctx.vreg_def.clone(),
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives.clone(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            };
            let (program, outcome) = if t == TransformKind::TreeAccess {
                apply_tree_access(program, ctx)?
            } else if matches!(t, TransformKind::EarlyBranchBit | TransformKind::EarlySelectBit) {
                let prefix = ctx.config.compiler.early_branch_bit_groups.as_deref();
                let mut selected = Vec::new();
                let choose = |site: &EarlyBranchBitSite| {
                    let include = prefix.is_none_or(|prefix| {
                        site.round_group.is_some_and(|(round, group)| {
                            prefix.get(round as usize).is_some_and(|&n| (group as usize) < n)
                        })
                    });
                    if include {
                        selected.extend(site.round_group);
                    }
                    include
                };
                let (program, report) = if t == TransformKind::EarlyBranchBit {
                    apply_early_branch_bit(program, choose)?
                } else {
                    apply_early_select_bit(program, choose)?
                };
                let sites = if report.refused.is_some() { 0 } else { report.n_sites() };
                if sites > 0 {
                    selected.sort_unstable();
                    ctx.early_branch_bit_sites.extend(selected);
                }
                (program, TransformOutcome { summary: report.summary(), sites, refused: report.refused })
            } else if matches!(t, TransformKind::RouteLanesScratchOne | TransformKind::RouteLanesBankOne | TransformKind::RouteLanesBankSites) {
                let nodes = n_nodes.ok_or("lane routing needs the tree size")?;
                let batch = batch_size.ok_or("lane routing needs the batch size")?;
                let selection = RouteSelection {
                    bank: t != TransformKind::RouteLanesScratchOne,
                    ordinal,
                    ordinals: ctx.config.compiler.route_lane_sites.as_deref(),
                    discover: t == TransformKind::RouteLanesBankSites,
                };
                let (program, outcome, report) = apply_selected(program, nodes, batch, selection, 1)?;
                ctx.route_lane_report = report;
                (program, outcome)
            } else if t == TransformKind::PacketGrandchildBank {
                let (program, outcome, choice) = packet_grandchild_bank::apply_with_choice(
                    program,
                    n_nodes.ok_or("packet-grandchild-bank needs the tree size")?,
                    batch_size.ok_or("packet-grandchild-bank needs the batch size")?,
                    ctx.config.compiler.packet_grandchild_bank_limit,
                    ctx.config.compiler.packet_grandchild_bank_sites.as_deref(),
                    ctx.config.compiler.packet_grandchild_shared_sink,
                    ctx.config.compiler.packet_grandchild_reload_banks,
                    &ctx.config.compiler.packet_child_shared_bank_sites,
                    ctx.config.compiler.packet_child_dedicated_bank,
                    &ctx.config.compiler.packet_child_exchanged_bank_sites,
                    &ctx.config.compiler.packet_bank_payload_select_groups,
                    &ctx.config.compiler.packet_bank_register_select_groups,
                    ctx.config.compiler.packet_grandchild_cpsat_choice,
                    ctx.config.compiler.packet_grandchild_cpsat_seed_bounded,
                )?;
                ctx.packet_bank_selection = choice;
                (program, outcome)
            } else if t == TransformKind::PackXor {
                let b = batch_size.ok_or("pack-xor needs the batch size")?;
                let layout = n_nodes.map_or_else(|| MemoryLayout::problem(b), |n| MemoryLayout::problem_with_tree(n, b));
                apply_pack_xor_banks(
                    program, layout, ctx.config.compiler.pack_xor_prefix.as_deref(),
                    &ctx.config.compiler.child_arm_banks)?
            } else if matches!(t, TransformKind::HeaderRead | TransformKind::PointerIncrements) {
                let batch = batch_size.ok_or("address rewrites require the batch size")?;
                let layout = n_nodes.map_or_else(|| MemoryLayout::problem(batch),
                    |nodes| MemoryLayout::problem_with_tree(nodes, batch));
                let compiler = &ctx.config.compiler;
                rule_outcome(if t == TransformKind::HeaderRead {
                    crate::kernel_builder::transform::header_read::apply_header_read_with_index_lane(
                        program, layout, compiler.retain_index_header_lane,
                    )?
                } else {
                    apply_pointer_increments(program, layout, compiler.pointer_immediate_limit)?
                })
            } else if t == TransformKind::AffinePacketAddress {
                let batch = batch_size.ok_or("affine packet address requires the batch size")?;
                let layout = n_nodes.map_or_else(|| MemoryLayout::problem(batch),
                    |nodes| MemoryLayout::problem_with_tree(nodes, batch));
                rule_outcome(apply_affine_packet_address(program, layout, ctx.config.compiler.affine_packet_limit,
                    ctx.config.compiler.select_choice_forms, ctx.restored_affine_tree)?)
            } else if t == TransformKind::TwoBitPath {
                let batch = batch_size.ok_or("two-bit path requires the batch size")?;
                let layout = n_nodes.map_or_else(|| MemoryLayout::problem(batch),
                    |nodes| MemoryLayout::problem_with_tree(nodes, batch));
                let (program, report, candidates) =
                    apply_two_bit_path(program, layout, ctx.config.compiler.two_bit_path_prefix.as_deref())?;
                ctx.two_bit_path_candidates = candidates;
                rule_outcome((program, report))
            } else if t == TransformKind::SnapshotTable {
                let contract = ctx.memory_contract.as_ref().ok_or("snapshot-table requires a memory contract")?;
                crate::kernel_builder::transform::snapshot_table::apply(
                    program,
                    n_nodes.ok_or("snapshot-table needs the tree size")?,
                    batch_size.ok_or("snapshot-table needs the batch size")?,
                    &contract.contract,
                    contract.regions.as_ref(),
                )?
            } else if t == TransformKind::SharedRoute {
                let nodes = n_nodes.ok_or("shared-route needs the tree size")?;
                let batch = batch_size.ok_or("shared-route needs the batch size")?;
                let (program, outcome, report) = crate::kernel_builder::transform::shared_route::apply(
                    program, nodes, batch, ctx.config.compiler.shared_route,
                )?;
                ctx.shared_route_report = Some(report);
                (program, outcome)
            } else if t == TransformKind::CompactChildStaging {
                let nodes = n_nodes.ok_or("compact-child-staging requires the tree size")?;
                let batch = batch_size.ok_or("compact-child-staging requires the batch size")?;
                let contract = ctx.memory_contract.as_ref().ok_or("compact-child-staging requires a memory contract")?;
                crate::kernel_builder::transform::child_staging::apply(program, nodes, batch, &contract.contract)?
            } else if t == TransformKind::DeadVstorePadding {
                let b = batch_size.ok_or("dead-vstore-padding requires the batch size")?;
                let n = n_nodes.ok_or("dead-vstore-padding requires the tree size")?;
                let contract = ctx.memory_contract.as_ref().ok_or("dead-vstore-padding requires a memory contract")?;
                rule_outcome(crate::kernel_builder::transform::dead_vstore_padding::apply_dead_vstore_padding(
                    program, MemoryLayout::problem_with_tree(n, b), &contract.contract
                )?)
            } else if t == TransformKind::PureCse {
                let (p, report, stats) = apply_pure_cse(
                    program,
                    ctx.config.compiler.pure_cse_classes.as_deref(),
                    ctx.config.compiler.pure_cse_signature.as_deref(),
                )?;
                ctx.pure_cse = stats;
                rule_outcome((p, report))
            } else {
                apply_transform_with(program, t, batch_size, n_nodes)?
            };
            let discovering = t == TransformKind::PureCse
                && ctx.config.compiler.pure_cse_classes.as_ref().is_some_and(Vec::is_empty)
                && outcome.refused.is_none();
            let has_zero_affine_limit = t == TransformKind::AffinePacketAddress
                && ctx.config.compiler.affine_packet_limit == Some(0);
            let discovering_two_bit = t == TransformKind::TwoBitPath && outcome.refused.is_none()
                && ctx.config.compiler.two_bit_path_prefix.as_ref().is_some_and(|p| p.iter().all(|&n| n == 0));
            let empty_packet_bank_selection = t == TransformKind::PacketGrandchildBank
                && ctx.config.compiler.packet_grandchild_bank_sites.as_ref().is_some_and(Vec::is_empty);
            if outcome.sites == 0 && !empty_packet_bank_selection && !discovering && !has_zero_affine_limit && !discovering_two_bit && !matches!(t, TransformKind::RouteLanesBankSites | TransformKind::SharedRoute) {
                // Always shown: a requested rewrite that does nothing is usually a configuration
                // mistake (the flag it stands for is also set, or, for prune-index, the mirrored
                // index form, which has no zero-based update to prune).
                eprintln!(
                    "warning: --transform {} rewrote 0 sites{}",
                    t.as_str(),
                    match (&outcome.refused, t) {
                        (Some(r), _) => format!(" (program refused: {})", r),
                        (None, TransformKind::CoalesceLoads) => " (no eligible contiguous scalar loads)".into(),
                        (None, TransformKind::HeaderRead) => " (no early header load or zero-offset address)".into(),
                        (None, TransformKind::HeaderLoadForward) => " (no repeated read from an earlier live header vector)".into(),
                        (None, TransformKind::CompactChildStaging) => " (no exclusive child staging lease)".into(),
                        (None, TransformKind::DeadVstorePadding) => " (no unobservable VSTORE lane producers)".into(),
                        (None, TransformKind::PointerIncrements) => " (no pointer + 8k address to rebase)".into(),
                        (None, TransformKind::MemoryForward) => " (no eligible store-to-load forwarding pair)".into(),
                        (None, TransformKind::LoadedAddressField) => " (no proved packet field for an exclusive address pack)".into(),
                        (None, TransformKind::ParallelMuxDelta | TransformKind::ParallelMuxFma) => " (no parallel mux arms with equal displacement)".into(),
                        (None, TransformKind::CollectedFieldSelectDelta | TransformKind::CollectedFieldSelectFma) =>
                            " (no Boolean select of packet columns with a uniform displacement)".into(),
                        (None, TransformKind::HashMerge) => " (already merged, e.g. with --merge-hash-stages?)".into(),
                        (None, TransformKind::PruneIndex) => " (mirrored index or --prune-dead-index?)".into(),
                        (None, TransformKind::ValuesOnly) => " (--values-only already set?)".into(),
                        (None, TransformKind::MirrorIndex) => " (already mirrored, e.g. with --index-form mirrored?)".into(),
                        (None, TransformKind::ReassociateGatherXor) => {
                            " (no gather, or --reassociate-gather-xor already set?)".into()
                        }
                        (None, TransformKind::IndexEarlyFirstGather) => {
                            " (needs a mirrored final index store or a qualifying first gather address; or --index-early-terms already set?)".into()
                        }
                        (None, TransformKind::IndexEarlyFinal) => {
                            " (needs the mirrored index and a stored index after an update n' = 2n + bit; or \
                             --index-early-terms already set?)"
                                .into()
                        }
                        (None, TransformKind::SelectXorPushdownFirstPass | TransformKind::SelectXorPushdownAll) => {
                            " (no select tree with a SelectChoice at its top in the rounds covered, or \
                             --select-xor-pushdown already set?)"
                                .into()
                        }
                        (
                            None,
                            TransformKind::MemoryBankSelect
                            | TransformKind::MemoryBankSelectForceOne
                            | TransformKind::SnapshotTable
                            | TransformKind::RouteLanesScratchOne
                            | TransformKind::RouteLanesBankOne
                            | TransformKind::RouteLanesBankSites,
                        ) => String::new(),
                        (None, TransformKind::TwoBitPath) => " (no live proven two-bit index update)".into(),
                        (None, TransformKind::AffinePacketAddress) => " (no exclusive three-bit packet address)".into(),
                        (None, TransformKind::AffineBitJoin) => " (no private Boolean join with a live palette)".into(),
                        (None, TransformKind::AffineDisplacement) => " (no affine FMA with a translated input and a shiftable intercept)".into(),
                        (None, TransformKind::FusedLoadWindow) => " (needs a proved depth 8–10 mirrored gather feeding an XOR)".into(),
                        (None, TransformKind::EarlyBranchBit) => " (no qualifying branch bit for a selected load address)".into(),
                        (None, TransformKind::EarlySelectBit) => " (no qualifying branch bit for a live cached select predicate)".into(),
                        (None, TransformKind::PacketGrandchildBank) => format!(" ({})", outcome.summary),
                        (None, TransformKind::UnitScaleFma) => " (no proven unit multiplier)".into(),
                        (None, TransformKind::CancelXorMasks) => " (no exclusive common-mask intermediate)".into(),
                        (None, TransformKind::PacketAddressMixed) => " (no exclusive three-bit packet address)".into(),
                        (None, TransformKind::PackXorStrided) => " (no legal overlapping packet fields)".into(),
                        (None, TransformKind::PackXor) => " (no selected exclusive lane packs feeding vector XOR)".into(),
                        (None, TransformKind::SharedRoute) => String::new(),
                        (None, TransformKind::VectorConstants) => " (no live broadcast of 1, 2, 3, 9, 16, 19, 33, -3 or -7)".into(),
                        (None, TransformKind::VectorConstantsChoice) => " (no live broadcast of a derivable constant)".into(),
                        (None, TransformKind::ResidentVectorLiteral) => " (no required earlier uniform vector lane)".into(),
                        (None, TransformKind::PureCse | TransformKind::LatePureCse | TransformKind::AddressCse) => " (no eligible duplicate pure expressions)".into(),
                        (None, TransformKind::ObservedVloadLanes) => String::new(),
                        (None, TransformKind::HashTailFold) => {
                            " (every restore's lazy word has another reader, e.g. the branch bit; values-only output?)".into()
                        }
                        (None, TransformKind::TreeAccess) => " (the plan gathers at every choice site)".into(),
                        (None, TransformKind::SelectBitsPath) => {
                            " (no bit-driven access at depth 3 or more, or --select-bit-source path already set?)".into()
                        }
                    }
                );
            }
            ctx.transform_sites.push((t.as_str().to_string(), outcome.sites));
            let summary = outcome.summary;
            ctx.ops = program.ops;
            ctx.vreg_def = program.vreg_def;
            ctx.vreg_count = program.vreg_count;
            ctx.const_alternatives = program.const_alternatives;
            ctx.zero_vreg = program.zero_vreg;
            ctx.vector_group_lanes = program.vector_group_lanes;
            if ctx.config.verbose || ctx.config.greedy_verbose {
                eprintln!("[transform] {}", summary);
            }
            summaries.push(summary);
        }
        if ctx.ops.iter().any(|op| op.packet_address_alternative) {
            let program = SsaProgram {
                ops: ctx.ops.clone(),
                vreg_def: ctx.vreg_def.clone(),
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives.clone(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            };
            let (program, sites) = install_packet_addresses(program)?;
            ctx.ops = program.ops;
            ctx.vreg_def = program.vreg_def;
            ctx.vector_group_lanes = program.vector_group_lanes;
            ctx.transform_sites.push(("packet-address-reuse".into(), sites));
            summaries.push(format!("packet address reuse: installed {sites} equal addresses"));
        }
        if late_cse {
            let program = SsaProgram {
                ops: ctx.ops.clone(),
                vreg_def: ctx.vreg_def.clone(),
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives.clone(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            };
            let (program, report, _) = apply_pure_cse(program, None, None)?;
            if let Some(reason) = report.refused {
                return Err(format!("late-pure-cse refused: {reason}"));
            }
            let sites = report.n_sites();
            ctx.ops = program.ops;
            ctx.vreg_def = program.vreg_def;
            ctx.vreg_count = program.vreg_count;
            ctx.const_alternatives = program.const_alternatives;
            ctx.zero_vreg = program.zero_vreg;
            ctx.vector_group_lanes = program.vector_group_lanes;
            ctx.transform_sites.push(("late-pure-cse".into(), sites));
            summaries.push(format!("late-pure-cse: reused {sites} pure expressions"));
        }
        // Address forms (count-bounds choice producer): after every transform and the late
        // packet-address reuse, so the address's readers (8 VLOAD lanes, the carry) are final.
        if !ctx.config.compiler.address_forms.is_empty() {
            let b = batch_size.ok_or("address_forms needs the batch size")?;
            let layout = match n_nodes {
                Some(n) => crate::kernel_builder::transform::MemoryLayout::problem_with_tree(n, b),
                None => crate::kernel_builder::transform::MemoryLayout::problem(b),
            };
            let program = SsaProgram {
                ops: ctx.ops.clone(),
                vreg_def: ctx.vreg_def.clone(),
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives.clone(),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes.clone(),
            };
            let (program, summary, applied) = crate::kernel_builder::transform::address_forms::apply_address_forms(
                program, layout, &ctx.config.compiler.address_forms)?;
            // Every requested non-baseline form must have been applied: never build silently
            // without part of the plan (legacy keys are SSA VReg ids, which emission changes and
            // earlier transforms can renumber or hide; site keys are not).
            let requested = ctx.config.compiler.address_forms.values().filter(|&&c| c != 'a').count();
            if applied != requested {
                return Err(format!(
                    "address_forms: {requested} non-baseline forms requested, {applied} applied; the map's \
                     keys do not match this program's address sites"
                ));
            }
            ctx.ops = program.ops;
            ctx.vreg_def = program.vreg_def;
            ctx.vreg_count = program.vreg_count;
            ctx.const_alternatives = program.const_alternatives;
            ctx.vector_group_lanes = program.vector_group_lanes;
            ctx.transform_sites.push(("address-forms".into(), applied));
            ctx.transform_sites.push(("address-forms-requested".into(), requested));
            if ctx.config.verbose || ctx.config.greedy_verbose {
                eprintln!("[transform] {summary}");
            }
            summaries.push(summary);
        }
        for kind in late {
            let program = SsaProgram {
                ops: std::mem::take(&mut ctx.ops),
                vreg_def: std::mem::take(&mut ctx.vreg_def),
                vreg_count: ctx.vreg_count,
                const_alternatives: std::mem::take(&mut ctx.const_alternatives),
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: std::mem::take(&mut ctx.vector_group_lanes),
            };
            let (p, outcome) =
                if let (TransformKind::ParallelMuxFma, Some(displacements)) =
                    (kind, &ctx.config.compiler.parallel_mux_displacements)
                {
                    let mut cohorts = std::collections::BTreeMap::new();
                    let outcome = rule_outcome(
                        crate::kernel_builder::transform::collected_field_select::apply_parallel_mux_displacements(
                            program, displacements, &mut cohorts,
                        )?,
                    );
                    ctx.transform_sites.extend(
                        cohorts.into_iter().map(|(delta, count)| (format!("parallel-mux-displacement:{delta}"), count)),
                    );
                    outcome
                } else {
                    apply_transform_with(program, kind, batch_size, n_nodes)?
                };
            if matches!(kind, TransformKind::AddressCse | TransformKind::ResidentVectorLiteral) {
                if let Some(reason) = &outcome.refused {
                    return Err(format!("{} refused: {reason}",kind.as_str()));
                }
            }
            ctx.ops = p.ops;
            ctx.vreg_def = p.vreg_def;
            ctx.vreg_count = p.vreg_count;
            ctx.const_alternatives = p.const_alternatives;
            ctx.zero_vreg = p.zero_vreg;
            ctx.vector_group_lanes = p.vector_group_lanes;
            ctx.transform_sites.push((kind.as_str().into(), outcome.sites));
            if ctx.config.verbose || ctx.config.greedy_verbose { eprintln!("[transform] {}", outcome.summary); }
            summaries.push(outcome.summary);
        }
        Ok(summaries.join("; "))
    }
}

/// Activate the emitter's exact modular recurrences after the memory passes.
/// Only the computation of the address vector changes. Every memory op retains
/// its address VReg and footprint, including the inferred bank ordering edges.
fn install_packet_addresses(program: SsaProgram) -> Result<(SsaProgram, usize), String> {
    use crate::kernel_builder::transform::graph::SsaGraph;
    use crate::kernel_builder::transform::surgery::{Finished, Stamp, Surgery};
    use crate::types::{Engine, Opcode, SsaOp};

    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let mut replacements = Vec::new();
    for (index, op) in program.ops.iter().enumerate() {
        if !op.packet_address_alternative {
            continue;
        }
        let [alternative] = op.keep_live.as_deref().unwrap_or_default() else {
            return Err("missing equal packet address".into());
        };
        let alternative_index = graph.def_index(*alternative)
            .filter(|&definition| definition < index)
            .ok_or("equal packet address no longer dominates its use")?;
        let alternative = &program.ops[alternative_index];
        if op.engine != Engine::Valu || !matches!(op.opcode, Opcode::MultiplyAdd | Opcode::Sub)
            || alternative.engine != Engine::Valu || !matches!(alternative.opcode, Opcode::MultiplyAdd | Opcode::Sub)
        {
            return Err("equal packet address changed shape before substitution".into());
        }
        replacements.push((index, SsaOp::new(
            0, alternative.engine, alternative.opcode, op.dest, alternative.srcs.clone(),
        ), Stamp::of(op)));
    }
    let sites = replacements.len();
    let mut edit = Surgery::new(program)?;
    for (index, replacement, stamp) in replacements {
        edit.insert_before(index, replacement, &stamp);
        edit.remove(index);
    }
    match edit.finish_or_refuse()? {
        Finished::Done(program, _) => Ok((program, sites)),
        Finished::Refused(_, reason) => Err(format!("late packet address reuse: {reason}")),
    }
}
