//! Alternative discovery and greedy-only resolution (`--greedy-alt-policy`).
//!
//! The whole-kernel CP-SAT solve chooses among the implementations of an alternative group
//! (`cpsat_scheduler::alt_groups`). A greedy-only build never offered groups, so the greedy
//! scheduled implementation 0 of everything. This pass lets a greedy-only build make the choice
//! itself, once, before the greedy runs: it offers groups, picks one implementation per group by a
//! [`GreedyAltPolicy`], and rewrites the program with the existing `unplaced_resolution`,
//! `resolve` and `install_resolved`. The greedy then schedules an ordinary program: nothing in the
//! greedy core changes, and no op or VReg is swapped during scheduling.
//!
//! With Tag, the greedy schedules the original program. After hint capture the
//! whole-kernel path calls tag_alt_groups and keeps the groups open until the solver returns.
//!
//! # Offered groups (greedy-only controls)
//!
//! Only transforms whose implementations rest on a proved rewrite and that need no CP-SAT tuning,
//! offered in this order (`constant_materialization` refuses a program that already has groups):
//!
//! * `constant_materialization` (the shared constant-DAG form, `offer_shared`; needs
//!   `CompilerConfig::transform_header`): a proved constant word produced another way.
//!   `absolute-flow` (`add_imm(zero, w)`), `literal-load` (`const w`), `header-broadcast` (a lane
//!   of the header vload through the zero word, broadcast), `original-literal-load` /
//!   `original-literal-flow` (a ConstChoice's word as `const w` or `add_imm(zero, w)`, then the
//!   same broadcast), and one ALU/VALU op on known constant words (`direct-`, `shared-`,
//!   `earlier-<op>`, from `constant_dag`, with `one = zero == zero`). Lemmas: R42
//!   (`R42-constant-recipes`: the recipe evaluator equals the machine for every opcode it uses,
//!   `add_imm(zero, w) = w`, `zero == zero` is 1), R30 (header lanes), R21 and R25 (the operand
//!   words `ValueFacts` proves). The header words themselves are the memory ABI's promise.
//! * `boolean_select_fma` with single deltas (`individual = true`, not the factored shallow
//!   form): a VSELECT on a Boolean selector as `multiply_add(c, delta, no)`. Lemmas: R24
//!   (`R24-select-forms`, a Boolean multiply_add is a select) and R4 (`R4-fma-select`), with the
//!   selector's Boolean status from the syntactic rule `boolean_definition` (comparisons, AND
//!   with a bit, OR/XOR of bits, broadcast of a bit). The delta step: both arms are broadcasts of
//!   scalars with affine forms `base + offset` over one shared base, so `delta = yes - no` is the
//!   constant `offset_yes - offset_no` (wrapping u32 subtraction), taken from a scalar already
//!   proved to hold it, or computed as `zero - x` from a scalar x proved to hold `-delta`
//!   (`zero_vreg` holds 0), or loaded with `const delta`; then broadcast (R21: linear forms are
//!   exact modulo 2^32).
//!
//! Excluded because no class lemma covers their implementations (they rely on per-instance value
//! facts): `semantic_splat`, `resident_scalar_const`.
//!
//! Each source is checked end to end on its own test fixture by
//! [`assert_each_implementation_preserves_memory`] (interpreted memory before and after
//! resolving each group to each of its implementations in turn).
//!
//! # Adding a source of groups (interface for later transforms)
//!
//! A transform plugs in by appending its groups to `ctx.alt_groups` in [`offer`] (with its
//! templates' ids and VRegs reserved past `ctx.vreg_count`, as for CP-SAT). It must state the
//! lemma that covers each implementation. The policy and the resolution are generic: they see
//! only the expansion.
//!
//! # Policies
//!
//! * `Off` (default): the pass does not run.
//! * `First`: offer, then keep implementation 0 everywhere. The program must come back unchanged
//!   (the regression check of the offer/resolve round trip).
//! * `Floor`: group by group in offer order, the implementation that minimises this emission's
//!   capacity floor (pooled arithmetic lanes at 60 per cycle, LOAD at 2, FLOW at 1, STORE at 2),
//!   ties to implementation 0. A global count: it does not see when an op can issue.
//! * `Last`: every group takes its last implementation. An ablation and the end-to-end check of
//!   the resolution path (`First` and a `Floor` that keeps implementation 0 never exercise it).
//!
//! # Cost
//!
//! `Floor` re-resolves the whole expansion for every implementation of every group: about
//! groups x implementations x expanded ops x producer-fixpoint passes. It is fine for hundreds
//! of groups on a 16-round program (seconds); a source that offers thousands needs an
//! incremental floor instead.
use crate::cpsat_scheduler::alt_groups::{install_resolved, present_ops, resolve, unplaced_resolution, Expansion};
use crate::kernel_builder::pipeline::{Pass, PipelineContext};
use crate::types::{Engine, SsaOp, VLEN};

/// Ownership of alternative groups (`--greedy-alt-policy`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum GreedyAltPolicy {
    /// No groups are offered (default).
    #[default]
    Off,
    /// Preserve the greedy warm start and offer unresolved groups to whole-kernel CP-SAT.
    Tag,
    /// Offer groups and keep implementation 0 (round-trip check).
    First,
    /// Offer groups and choose by the emission's capacity floor.
    Floor,
    /// Offer groups and take each group's last implementation (ablation).
    Last,
}

impl GreedyAltPolicy {
    pub fn parse(name: &str) -> Result<Self, String> {
        match name {
            "off" => Ok(Self::Off),
            "tag" => Ok(Self::Tag),
            "first" => Ok(Self::First),
            "floor" => Ok(Self::Floor),
            "last" => Ok(Self::Last),
            other => {
                Err(format!("Invalid greedy_alt_policy '{}': must be 'off', 'first', 'floor', 'last' or 'tag'", other))
            }
        }
    }
}

/// Offer the proved, tuning-free alternative groups (module docs): returns the number offered by
/// each source, `(constant_materialization, boolean_select_fma)`.
/// `constant_materialization` exists only with the `cpsat` feature; without it only
/// `boolean_select_fma` groups are offered.
pub(crate) fn offer(ctx: &mut PipelineContext) -> Result<(usize, usize), String> {
    #[cfg(feature = "cpsat")]
    let constants = {
        use crate::kernel_builder::transform::{constant_materialization, values::MemoryLayout};
        let compiler = &ctx.config.compiler;
        match (compiler.transform_header, compiler.transform_n_nodes, compiler.transform_batch_size) {
            (Some(header), Some(nodes), Some(batch)) => {
                let layout = MemoryLayout::problem_with_tree(nodes, batch);
                constant_materialization::offer_shared(ctx, &header, layout, &[], None, None)?
            }
            _ => 0,
        }
    };
    #[cfg(not(feature = "cpsat"))]
    let constants = 0;
    let first_vreg = ctx.vreg_count;
    let selects = crate::kernel_builder::transform::boolean_select_fma::offer_boolean_select_fma(
        ctx,
        first_vreg,
        true,
        false,
        &[],
    )?;
    Ok((constants, selects))
}

/// Offer groups, choose one implementation per group with `choose`, and resolve them unplaced.
/// Returns (groups offered, groups not on implementation 0) and records the counts in
/// `transform_sites`.
pub(crate) fn offer_and_resolve(
    ctx: &mut PipelineContext,
    choose: impl FnOnce(&Expansion) -> Result<Vec<usize>, String>,
) -> Result<(usize, usize), String> {
    if !ctx.alt_groups.is_empty() || ctx.ops.iter().any(|op| op.cycle >= 0) {
        return Err("greedy alternative groups need an unplaced program without other groups".into());
    }
    let (constants, selects) = offer(ctx)?;
    let offered = constants + selects;
    ctx.transform_sites.push(("greedy-alt-constant-offers".into(), constants));
    ctx.transform_sites.push(("greedy-alt-select-offers".into(), selects));
    ctx.transform_sites.push(("greedy-alt-offers".into(), offered));
    if ctx.alt_groups.is_empty() {
        ctx.transform_sites.push(("greedy-alt-taken".into(), 0));
        return Ok((0, 0));
    }
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let exp = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
    let chosen = choose(&exp)?;
    let taken = chosen.iter().filter(|&&k| k > 0).count();
    let res = unplaced_resolution(&exp, &chosen)?;
    let resolved = resolve(&exp, &vec![-1; exp.ops.len()], &res)?;
    // Nothing is scheduled yet: there are no schedule constraints or CSE groups to remap.
    let (mut constraints, mut cse_groups) = (Vec::new(), Vec::new());
    install_resolved(
        &mut ctx.ops,
        &mut ctx.vreg_def,
        Some(&ctx.vector_group_lanes),
        &exp,
        resolved,
        &mut constraints,
        &mut cse_groups,
    )?;
    // As the CP-SAT path: lane aliases a gather pack reserved for an untaken arm go too.
    #[cfg(feature = "cpsat")]
    ctx.discard_unused_gather_pack_inputs();
    ctx.alt_groups.clear();
    ctx.transform_sites.push(("greedy-alt-taken".into(), taken));
    Ok((offered, taken))
}

/// Issue counts of the present ops: (arithmetic lanes, load, flow, store).
fn work(ops: &[SsaOp], present: &[bool]) -> [u64; 4] {
    let mut w = [0u64; 4];
    for (op, &on) in ops.iter().zip(present) {
        if !on {
            continue;
        }
        match op.engine {
            Engine::Alu => w[0] += 1,
            Engine::Valu => w[0] += VLEN as u64,
            Engine::Load => w[1] += 1,
            Engine::Flow => w[2] += 1,
            Engine::Store => w[3] += 1,
            _ => {}
        }
    }
    w
}

/// The capacity floor of a work vector: cycles the busiest engine needs at full issue width.
pub(crate) fn floor(w: [u64; 4]) -> u64 {
    let lanes_per_cycle = 12 + 6 * VLEN as u64;
    [w[0].div_ceil(lanes_per_cycle), w[1].div_ceil(2), w[2], w[3].div_ceil(2)].into_iter().max().unwrap_or(0)
}

/// The `Floor` policy: in offer order, each group takes the implementation with the lowest floor
/// given the choices already made (later groups at implementation 0); ties keep the earlier one.
pub(crate) fn floor_choice(exp: &Expansion) -> Result<Vec<usize>, String> {
    let mut chosen = vec![0; exp.groups.len()];
    for g in 0..exp.groups.len() {
        let mut best = (u64::MAX, 0);
        for k in 0..exp.groups[g].implementations.len() {
            chosen[g] = k;
            let res = unplaced_resolution(exp, &chosen)?;
            let f = floor(work(&exp.ops, &present_ops(exp, &res)));
            if f < best.0 {
                best = (f, k);
            }
        }
        chosen[g] = best.1;
    }
    Ok(chosen)
}

/// Offers groups and resolves them before the greedy (see the module documentation).
pub struct ResolveAltGroupsPass;

impl Pass for ResolveAltGroupsPass {
    fn name(&self) -> &'static str {
        "Resolve alternative groups (greedy)"
    }

    fn run(&self, ctx: &mut PipelineContext) -> Result<String, String> {
        let policy = ctx.config.compiler.greedy_alt_policy;
        if policy == GreedyAltPolicy::Off {
            return Ok("off".into());
        }
        if policy == GreedyAltPolicy::Tag {
            return Err("--greedy-alt-policy tag requires whole-kernel CP-SAT".into());
        }
        let (offered, taken) = offer_and_resolve(ctx, |exp| {
            Ok(match policy {
                GreedyAltPolicy::First => vec![0; exp.groups.len()],
                GreedyAltPolicy::Floor => floor_choice(exp)?,
                GreedyAltPolicy::Last => exp.groups.iter().map(|g| g.implementations.len() - 1).collect(),
                GreedyAltPolicy::Off | GreedyAltPolicy::Tag => unreachable!(),
            })
        })?;
        Ok(format!("{:?}: {} of {} groups on another implementation", policy, taken, offered))
    }
}

/// Test support: for every group and every implementation k > 0 of it, build a fresh context
/// with `make`, resolve that group to k (all others to 0) and interpret the program before and
/// after on each memory image; the final memories must agree. Returns the names of the
/// implementations interpreted, so a test can require the ones it means to cover.
/// Resolution splices templates after their group and leaves setup producers where the offer put
/// them, which the greedy orders by dependencies; the interpreter runs in list order, so both
/// programs are put in a dependency order first.
#[cfg(test)]
pub(crate) fn assert_each_implementation_preserves_memory(
    make: impl Fn() -> PipelineContext,
    memories: &[Vec<u32>],
) -> std::collections::BTreeSet<String> {
    use crate::kernel_builder::ssa_program::SsaProgram;
    use crate::kernel_builder::transform::interp;
    use std::collections::{BTreeSet, HashMap};

    fn dependency_order(ops: &[SsaOp]) -> Vec<SsaOp> {
        let position: HashMap<usize, usize> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
        let mut waiting: Vec<usize> =
            ops.iter().map(|op| op.dep_ids.iter().filter(|id| position.contains_key(id)).count()).collect();
        let mut readers: Vec<Vec<usize>> = vec![Vec::new(); ops.len()];
        for (i, op) in ops.iter().enumerate() {
            for id in &op.dep_ids {
                if let Some(&p) = position.get(id) {
                    readers[p].push(i);
                }
            }
        }
        let mut ready: BTreeSet<usize> = (0..ops.len()).filter(|&i| waiting[i] == 0).collect();
        let mut order = Vec::with_capacity(ops.len());
        while let Some(i) = ready.pop_first() {
            order.push(ops[i].clone());
            for &r in &readers[i] {
                waiting[r] -= 1;
                if waiting[r] == 0 {
                    ready.insert(r);
                }
            }
        }
        assert_eq!(order.len(), ops.len(), "dependency cycle");
        order
    }
    let program = |ctx: &PipelineContext| SsaProgram {
        ops: dependency_order(&ctx.ops),
        vreg_def: ctx.vreg_def.clone(),
        vreg_count: ctx.vreg_count,
        const_alternatives: ctx.const_alternatives.clone(),
        zero_vreg: ctx.zero_vreg,
        vector_group_lanes: ctx.vector_group_lanes.clone(),
    };
    // The groups and their implementations, from one offer on a scratch context.
    let mut probe = make();
    offer(&mut probe).expect("offer");
    let shapes: Vec<Vec<String>> =
        probe.alt_groups.iter().map(|g| g.implementations.iter().map(|imp| imp.name.clone()).collect()).collect();
    let mut covered = BTreeSet::new();
    for (g, names) in shapes.iter().enumerate() {
        for (k, name) in names.iter().enumerate().skip(1) {
            let mut ctx = make();
            let before = program(&ctx);
            // `resolve` rewrites readers' dependencies and the offers computed their templates';
            // the pipeline's full recomputation needs memory locations that bare fixtures lack.
            let (_, taken) = offer_and_resolve(&mut ctx, |exp| {
                assert_eq!(exp.groups.len(), shapes.len(), "the offer is deterministic");
                let mut chosen = vec![0; exp.groups.len()];
                chosen[g] = k;
                Ok(chosen)
            })
            .expect("resolution");
            assert_eq!(taken, 1);
            let after = program(&ctx);
            for memory in memories {
                let (mut a, mut b) = (memory.clone(), memory.clone());
                interp::run(&before, &mut a).expect("baseline runs");
                interp::run(&after, &mut b).expect("resolved program runs");
                assert_eq!(a, b, "group {g} implementation {k} ({name}) writes different memory");
            }
            covered.insert(name.clone());
        }
    }
    covered
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_names_every_policy_and_rejects_others() {
        assert_eq!(GreedyAltPolicy::parse("off"), Ok(GreedyAltPolicy::Off));
        assert_eq!(GreedyAltPolicy::parse("first"), Ok(GreedyAltPolicy::First));
        assert_eq!(GreedyAltPolicy::parse("floor"), Ok(GreedyAltPolicy::Floor));
        assert_eq!(GreedyAltPolicy::parse("last"), Ok(GreedyAltPolicy::Last));
        assert_eq!(GreedyAltPolicy::parse("tag"), Ok(GreedyAltPolicy::Tag));
        assert!(GreedyAltPolicy::parse("priced").is_err());
        assert_eq!(GreedyAltPolicy::default(), GreedyAltPolicy::Off);
    }

    #[test]
    fn floor_is_the_busiest_engine_at_full_width() {
        assert_eq!(floor([0, 0, 0, 0]), 0);
        assert_eq!(floor([60, 0, 0, 0]), 1);
        assert_eq!(floor([61, 0, 0, 0]), 2);
        assert_eq!(floor([0, 3, 0, 0]), 2);
        assert_eq!(floor([0, 0, 5, 1]), 5);
        assert_eq!(floor([52655, 1655, 861, 95]), 878);
    }
}
