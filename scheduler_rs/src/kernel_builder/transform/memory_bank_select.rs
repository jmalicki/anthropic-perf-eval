//! Materialize one live vector select through two disjoint, restored output slices.
//! Every lane gets a private sink in the same physical array as the reload bank.

use super::super::pipeline::passes::transform::TransformOutcome;
use super::super::SsaProgram;
use super::graph::SsaGraph;
use super::rule::Rejection;
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{Address, MemoryLayout, ValueFacts};
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

pub(super) struct Site {
    pub index: usize,
    pub dest: VReg,
    pub cond: VReg,
    pub when_true: VReg,
    pub when_false: VReg,
}

struct Placement {
    region: MemRegion,
    base: VReg,
    bank: i64,
    sink: i64,
}

pub(super) fn proven_bit(graph: &SsaGraph, facts: &ValueFacts, cond: VReg) -> bool {
    facts.value(graph, cond).is_some_and(|value| value <= 1)
        || graph.def_op(cond).is_some_and(|c| {
            c.engine == Engine::Valu
                && c.srcs.len() == 2
                && (matches!(c.opcode, Opcode::Eq | Opcode::Lt)
                    || c.opcode == Opcode::And
                        && c.srcs.iter().any(|s| {
                            s.as_vreg().and_then(|v| facts.value(graph, v)) == Some(1)
                        }))
        })
}

pub(super) fn select_site(graph: &SsaGraph, facts: &ValueFacts, index: usize) -> Option<Site> {
    let op = &graph.ops[index];
    let dest = op.dest.filter(|v| v.is_vector())?;
    let [Operand::VReg(cond), Operand::VReg(when_true), Operand::VReg(when_false)] =
        op.srcs.as_slice()
    else {
        return None;
    };
    if ![cond, when_true, when_false].iter().all(|v| v.is_vector()) {
        return None;
    }

    match op.opcode {
        Opcode::Vselect if op.engine == Engine::Flow => {}
        Opcode::SelectChoice => {
            // The FMA interpretation equals vselect only for a bit and the actual delta.
            if !proven_bit(graph, facts, *cond) {
                return None;
            }
            if let Some(delta) = op.delta_vreg {
                let sum = graph.def_op(*when_true)?;
                let f = Operand::VReg(*when_false);
                let d = Operand::VReg(delta);
                if !delta.is_vector()
                    || sum.opcode != Opcode::Add
                    || sum.engine != Engine::Valu
                    || (sum.srcs != [f.clone(), d.clone()] && sum.srcs != [d, f])
                {
                    return None;
                }
            } else if !op.needs_subtraction && facts.value(graph, *when_false) != Some(0) {
                return None;
            }
        }
        _ => return None,
    }

    Some(Site {
        index,
        dest,
        cond: *cond,
        when_true: *when_true,
        when_false: *when_false,
    })
}

#[derive(Clone, Copy)]
pub(super) struct Window {
    pub base: VReg,
    pub location: MemLocation,
}

pub(super) fn fixed_windows<'a>(
    graph: &'a SsaGraph<'a>,
    facts: &'a ValueFacts,
    memory: &'a TemporaryMemory,
    layout: &'a MemoryLayout,
    at: usize,
) -> impl Iterator<Item = Window> + 'a {
    checked_windows(graph, facts, memory, layout, at).filter_map(Result::ok)
}

pub(super) fn checked_windows<'a>(
    graph: &'a SsaGraph<'a>,
    facts: &'a ValueFacts,
    memory: &'a TemporaryMemory,
    layout: &'a MemoryLayout,
    at: usize,
) -> impl Iterator<Item = Result<Window, Rejection>> + 'a {
    [
        (MemRegion::Indices, layout.indices_word),
        (MemRegion::Values, layout.values_word),
    ]
    .into_iter()
    .filter_map(move |(region, word)| {
        graph.ops[..at]
            .iter()
            .filter_map(|op| op.dest)
            .find(|&v| facts.address(graph, v) == Some(Address { word, offset: 0 }))
            .map(|base| (region, word, base))
    })
    .flat_map(move |(region, word, base)| {
        memory
            .vector_lease_offsets(word, at)
            .into_iter()
            .map(move |offset| {
                let location = MemLocation::block(region, offset, VLEN as u32);
                let lease = memory.lease(location, at..at)?;
                // The covering store must advertise its true location so
                // the dependency pass will serialize the inserted accesses.
                if graph.ops[lease.overwrite_index].mem_loc != Some(location) {
                    return Err(Rejection(format!(
                        "covering op {} has no exact footprint", lease.overwrite_index
                    )));
                }
                Ok(Window { base, location })
            })
    })
}

fn find_placement(
    graph: &SsaGraph,
    facts: &ValueFacts,
    memory: &TemporaryMemory,
    layout: &MemoryLayout,
    at: usize,
) -> Option<Placement> {
    let mut first: Option<Window> = None;
    for window in fixed_windows(graph, facts, memory, layout, at) {
        let loc = window.location;
        if let Some(bank) = first.filter(|first| first.location.region == loc.region) {
            if !bank.location.may_alias(&loc) {
                return Some(Placement {
                    region: loc.region,
                    base: window.base,
                    bank: bank.location.word_range().0,
                    sink: loc.word_range().0,
                });
            }
        } else {
            first = Some(window);
        }
    }
    None
}

pub(super) fn fixed_address(
    edit: &mut Surgery,
    at: usize,
    base: VReg,
    offset: i64,
    stamp: &Stamp,
) -> VReg {
    if offset == 0 {
        return base;
    }
    let constant = edit.constant(offset, at - 1, stamp);
    let addr = edit.fresh(false);
    edit.insert_before(
        at,
        SsaOp::new(
            0,
            Engine::Alu,
            Opcode::Add,
            Some(addr),
            vec![Operand::VReg(base), Operand::VReg(constant)],
        ),
        stamp,
    );
    addr
}

/// Apply the experiment policy to finished SSA, before computing memory edges.
/// The conservative policy keeps a single vector select rather than adding eight flow
/// selects, ten memory operations and address arithmetic. Force-one chooses the first
/// legal live site in reverse program order, where restoration tends to be closest.
pub fn apply(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    force_one: bool,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let unchanged = |program, reason: String| {
        let summary = format!("memory bank select: {}", reason);
        (
            program,
            TransformOutcome {
                sites: 0,
                summary,
                refused: Some(reason),
            },
        )
    };
    if let Err(reason) = Surgery::check(&program) {
        return Ok(unchanged(program, reason));
    }
    let memory = match TemporaryMemory::analyze(&program, n_nodes, batch_size) {
        Ok(memory) => memory,
        Err(reason) => return Ok(unchanged(program, reason.0)),
    };
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let live = graph.live();
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch_size);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let mut sites = live.iter().enumerate().rev().filter_map(|(index, &live)| {
        if !live {
            return None;
        }
        select_site(&graph, &facts, index)
    });
    let Some((site, backing)) = sites.find_map(|site| {
        find_placement(&graph, &facts, &memory, &layout, site.index).map(|backing| (site, backing))
    }) else {
        return Ok(unchanged(
            program,
            "no live vector select with two provably restored slices".into(),
        ));
    };
    if !force_one {
        return Ok(unchanged(
            program,
            "kept the vector select under the conservative cost policy".into(),
        ));
    }

    let original = &program.ops[site.index];
    let stamp = Stamp {
        symmetry_hint: None,
        ..Stamp::of(original)
    };
    let keep_live = original.keep_live.clone();
    let trace_id = original.trace_id.clone();
    let vreg_count = program.vreg_count;
    let mut edit = Surgery::new(program)?;
    let cond = edit.vector_lanes(site.cond);
    let when_true = edit.vector_lanes(site.when_true);
    let at = site.index;
    let mut address = |offset| fixed_address(&mut edit, at, backing.base, offset, &stamp);
    let bank: Vec<_> = (0..VLEN)
        .map(|i| address(backing.bank + i as i64))
        .collect();
    let sink: Vec<_> = (0..VLEN)
        .map(|i| address(backing.sink + i as i64))
        .collect();
    let block = MemLocation::block(backing.region, backing.bank, VLEN as u32);

    let mut init = SsaOp::new(
        0,
        Engine::Store,
        Opcode::Vstore,
        None,
        vec![Operand::VReg(bank[0]), Operand::VReg(site.when_false)],
    );
    init.mem_loc = Some(block);
    edit.insert_before(at, init, &stamp);
    for i in 0..VLEN {
        let target = edit.fresh(false);
        edit.insert_before(
            at,
            SsaOp::new(
                0,
                Engine::Flow,
                Opcode::Select,
                Some(target),
                vec![
                    Operand::VReg(cond[i]),
                    Operand::VReg(bank[i]),
                    Operand::VReg(sink[i]),
                ],
            ),
            &stamp,
        );
        let mut store = SsaOp::new(
            0,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::VReg(target), Operand::VReg(when_true[i])],
        );
        store.mem_loc = Some(MemLocation {
            region: backing.region,
            offset: MemOffset::Pair {
                first: backing.bank + i as i64,
                second: backing.sink + i as i64,
            },
            width: 1,
        });
        edit.insert_before(at, store, &stamp);
    }
    let mut reload = SsaOp::new(
        0,
        Engine::Load,
        Opcode::Vload,
        Some(site.dest),
        vec![Operand::VReg(bank[0])],
    );
    reload.mem_loc = Some(block);
    reload.keep_live = keep_live;
    reload.trace_id = trace_id;
    edit.insert_before(at, reload, &stamp);
    edit.remove(at);

    match edit.finish_or_refuse()? {
        Finished::Done(program, _) => {
            let summary = format!(
                "memory bank select: rewrote op {} using {} bank +{} and sink +{}",
                site.index,
                backing.region.as_str(),
                backing.bank,
                backing.sink
            );
            Ok((
                program,
                TransformOutcome {
                    sites: 1,
                    summary,
                    refused: None,
                },
            ))
        }
        Finished::Refused(mut program, reason) => {
            program.vreg_count = vreg_count;
            Ok(unchanged(program, reason))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::super::config::{ProblemSpec, TransformKind};
    use super::super::super::pipeline::{
        passes::transform::apply_transform_with, PipelineConfig, PipelineContext,
    };
    use super::super::tests::{clone_program, raw_program};
    use super::super::tests_interp::{memory, run};
    use super::*;
    use crate::types::MemEdgeKind;

    fn spec() -> ProblemSpec {
        ProblemSpec {
            forest_height: 3,
            n_nodes: 15,
            rounds: 2,
            batch_size: 16,
            ..Default::default()
        }
    }

    #[test]
    fn force_one_pass_schedules_with_physical_edges() {
        let spec = spec();
        let mut config = PipelineConfig::default();
        config.compiler.transform_batch_size = Some(spec.batch_size);
        config.compiler.transform_n_nodes = Some(spec.n_nodes);
        config.compiler.transforms = vec![TransformKind::MemoryBankSelectForceOne];
        let mut ctx = PipelineContext::new(raw_program(&spec), config);
        ctx.run_greedy_pipeline(true).unwrap();
        assert_eq!(
            ctx.transform_sites,
            vec![("memory-bank-select-force-one".into(), 1)]
        );

        let stores: Vec<_> = ctx
            .ops
            .iter()
            .filter(|op| matches!(op.mem_loc.map(|m| m.offset), Some(MemOffset::Pair { .. })))
            .collect();
        assert_eq!(stores.len(), VLEN);
        for store in stores {
            assert_eq!(store.opcode, Opcode::Store);
            assert!(
                !store
                    .mem_deps
                    .iter()
                    .any(|(id, _)| ctx.ops.iter().any(|op| {
                        op.id == *id
                            && matches!(op.mem_loc.map(|m| m.offset), Some(MemOffset::Pair { .. }))
                    })),
                "distinct lane footprints must not create false store-to-store dependencies"
            );
            assert!(store
                .mem_deps
                .iter()
                .any(|&(_, kind)| kind == MemEdgeKind::Waw));
            let reload = ctx
                .ops
                .iter()
                .find(|op| op.mem_deps.contains(&(store.id, MemEdgeKind::Raw)))
                .unwrap();
            assert_eq!(reload.opcode, Opcode::Vload);
            assert!(reload.cycle > store.cycle);
        }
    }

    #[test]
    fn select_restores_the_entire_image_in_both_output_modes() {
        for values_only in [false, true] {
            let spec = ProblemSpec {
                values_only,
                ..spec()
            };
            let original = raw_program(&spec);
            let (edited, outcome) = apply_transform_with(
                clone_program(&original),
                TransformKind::MemoryBankSelectForceOne,
                Some(spec.batch_size),
                Some(spec.n_nodes),
            )
            .unwrap();
            assert_eq!(outcome.sites, 1, "{}", outcome.summary);
            for seed in [1, 7, 12345] {
                let (mut expected, _, _) = memory(&spec, seed);
                let mut got = expected.clone();
                run(&original, &mut expected);
                run(&edited, &mut got);
                assert_eq!(
                    got, expected,
                    "memory differs for seed {seed}, values_only={values_only}"
                );
            }
        }
    }

    #[test]
    fn rejects_unsupported_backing_and_leaves_the_original_program() {
        let spec = spec();
        let original = raw_program(&spec);
        let (_, conservative) = apply(
            clone_program(&original),
            spec.n_nodes,
            spec.batch_size,
            false,
        )
        .unwrap();
        assert_eq!(conservative.sites, 0);
        assert!(conservative.summary.contains("conservative cost policy"));

        let mut untrusted = clone_program(&original);
        // These original accesses precede the select. The underlying pointers still address
        // their respective arrays, so accepting the forged labels would lose WAR edges.
        for op in &mut untrusted.ops {
            if op.opcode == Opcode::Vload
                && op
                    .mem_loc
                    .is_some_and(|m| matches!(m.region, MemRegion::Indices | MemRegion::Values))
            {
                op.mem_loc = Some(MemLocation::block(MemRegion::Tree, 0, VLEN as u32));
            }
        }
        let (unchanged, outcome) = apply(untrusted, spec.n_nodes, spec.batch_size, true).unwrap();
        assert_eq!(outcome.sites, 0);
        assert_eq!(unchanged.ops.len(), original.ops.len());
        assert_eq!(unchanged.vreg_count, original.vreg_count);

        let minimum = ProblemSpec {
            batch_size: VLEN,
            ..spec
        };
        let (unchanged, outcome) = apply(
            raw_program(&minimum),
            minimum.n_nodes,
            minimum.batch_size,
            true,
        )
        .unwrap();
        assert_eq!(outcome.sites, 0);
        assert!(unchanged
            .ops
            .iter()
            .any(|op| op.opcode == Opcode::SelectChoice));
    }
}
