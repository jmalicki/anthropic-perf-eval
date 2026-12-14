//! Greedy-only resolution of alternative groups before scheduling (`--greedy-alt-policy`).
//!
//! The whole-kernel CP-SAT solve chooses among the implementations of an alternative group
//! (`cpsat_scheduler::alt_groups`). A greedy-only build never offered groups, so the greedy
//! scheduled implementation 0 of everything. This pass lets a greedy-only build make the choice
//! itself, once, before the greedy runs: it offers groups, picks one implementation per group by a
//! [`GreedyAltPolicy`], and rewrites the program with the existing `unplaced_resolution`,
//! `resolve` and `install_resolved`. The greedy then schedules an ordinary program: nothing in the
//! greedy core changes, and no op or VReg is swapped during scheduling.
//!
//! # Offered groups
//!
//! Only transforms whose implementations rest on a proved rewrite and that need no CP-SAT tuning:
//!
//! * `boolean_select_fma` with single deltas (`individual = true`, not the factored shallow
//!   form): a VSELECT on a Boolean selector as `multiply_add(c, yes - no, no)`. Lemmas: R24
//!   (`R24-select-forms`, a Boolean multiply_add is a select) and R4 (`R4-fma-select`), with the
//!   selector's Boolean status from the syntactic rule `boolean_definition` (comparisons, AND
//!   with a bit, OR/XOR of bits, broadcast of a bit).
//!
//! Excluded because no class lemma covers their implementations (they rely on per-instance value
//! facts): `constant_materialization`, `constant_dag`, `semantic_splat`, `resident_scalar_const`.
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

use crate::cpsat_scheduler::alt_groups::{install_resolved, present_ops, resolve, unplaced_resolution, Expansion};
use crate::kernel_builder::pipeline::{Pass, PipelineContext};
use crate::types::{Engine, SsaOp, VLEN};

/// How a greedy-only build resolves alternative groups (`--greedy-alt-policy`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum GreedyAltPolicy {
    /// No groups are offered (default).
    #[default]
    Off,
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
            "first" => Ok(Self::First),
            "floor" => Ok(Self::Floor),
            "last" => Ok(Self::Last),
            other => Err(format!("Invalid greedy_alt_policy '{}': must be 'off', 'first', 'floor' or 'last'", other)),
        }
    }
}

/// Offer the proved, tuning-free alternative groups. Returns how many were offered.
pub(crate) fn offer(ctx: &mut PipelineContext) -> Result<usize, String> {
    let first_vreg = ctx.vreg_count;
    crate::kernel_builder::transform::boolean_select_fma::offer_boolean_select_fma(ctx, first_vreg, true, false, &[])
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
        if !ctx.alt_groups.is_empty() || ctx.ops.iter().any(|op| op.cycle >= 0) {
            return Err("greedy alternative groups need an unplaced program without other groups".into());
        }
        let offered = offer(ctx)?;
        ctx.transform_sites.push(("greedy-alt-offers".into(), offered));
        if ctx.alt_groups.is_empty() {
            ctx.transform_sites.push(("greedy-alt-taken".into(), 0));
            return Ok("no groups offered".into());
        }
        let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
        let exp = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
        let chosen = match policy {
            GreedyAltPolicy::First => vec![0; exp.groups.len()],
            GreedyAltPolicy::Floor => floor_choice(&exp)?,
            GreedyAltPolicy::Last => exp.groups.iter().map(|g| g.implementations.len() - 1).collect(),
            GreedyAltPolicy::Off => unreachable!(),
        };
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
        ctx.alt_groups.clear();
        ctx.transform_sites.push(("greedy-alt-taken".into(), taken));
        Ok(format!("{:?}: {} of {} groups on another implementation", policy, taken, offered))
    }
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
