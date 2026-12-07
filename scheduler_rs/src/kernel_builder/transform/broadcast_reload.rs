//! CP-SAT may replace a scalar broadcast with eight stores and a vector reload.
//! The greedy hint stays on the unmodified program. All staged sites borrow one
//! proven window and share its ordinary, optional address-producing operations.

use super::graph::SsaGraph;
use super::memory_bank_select::Window;
use super::temporary_memory::TemporaryMemory;
use super::values::{Address, MemoryLayout, ValueFacts};
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::CseGroup;
use crate::kernel_builder::memory_contract::FinalRule;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemEdgeKind, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

pub(crate) fn offer(ctx: &mut PipelineContext, cse_groups: &[CseGroup]) -> Result<usize, String> {
    let limit = ctx.config.compiler.broadcast_reload_limit;
    if limit == 0 {
        return Ok(0);
    }
    if !ctx.alt_groups.is_empty() {
        return Err("broadcast reload requires its own alternative groups".into());
    }
    let n_nodes = ctx.config.compiler.transform_n_nodes.ok_or("broadcast reload requires a tree shape")?;
    let batch = ctx.config.compiler.transform_batch_size.ok_or("broadcast reload requires a batch shape")?;
    let contract = ctx.memory_contract.as_ref().ok_or("broadcast reload requires a memory contract")?;
    let program = SsaProgram {
        ops: ctx.ops.clone(),
        vreg_def: ctx.vreg_def.clone(),
        vreg_count: ctx.vreg_count,
        const_alternatives: vec![],
        zero_vreg: ctx.zero_vreg,
        vector_group_lanes: ctx.vector_group_lanes.clone(),
    };
    if program.ops.iter().any(|op| op.opcode == Opcode::DebugPrint) {
        return Ok(0);
    }
    let memory = match TemporaryMemory::check_totality(
        &program.ops,
        &program.vector_group_lanes,
        program.zero_vreg,
        n_nodes,
        batch,
    ) {
        Ok(memory) => memory,
        Err(reason) => {
            eprintln!("  Broadcast reload: {}", reason.0);
            return Ok(0);
        }
    };
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let candidates: Vec<_> = graph
        .ops
        .iter()
        .enumerate()
        .filter_map(|(i, op)| {
            let dest = op.dest?;
            let [Operand::VReg(source)] = op.srcs.as_slice() else { return None };
            if op.engine != Engine::Valu
                || op.opcode != Opcode::Vbroadcast
                || op.live_out
                || op.earliest_issue.is_some()
                || op.vector_literal_splat.is_some()
                || op.vector_const_alternatives.is_some()
                || op.produces_constant.is_some()
                || op.symmetry_hint.is_some()
                || op.select_choice_parent.is_some()
                || !op.mem_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || graph.element_of(dest).is_some()
                || source.is_vector()
                || !dest.is_vector()
                || graph.group_lanes(dest).is_some()
                || graph.is_kept_live(dest)
                || op.keep_live.as_ref().is_some_and(|values| !values.is_empty())
                || op.trace_id.is_some()
                || graph.readers(i).is_empty()
                || graph.readers(i).iter().any(|&reader| graph.ops[reader].delta_vreg == Some(dest))
            {
                return None;
            }
            Some((i, *source, dest))
        })
        .collect();

    // An unused slice is legal only where the unchanged contract explicitly
    // permits final overwrites. Otherwise require the original covering store.
    let unused_offset = memory.unused_vector_offset(layout.indices_word);
    let mut first_rejection = None;
    let placement = candidates.iter().find_map(|&(at, _, _)| {
        if let Some(offset) = unused_offset {
            let location = MemLocation::block(MemRegion::Indices, offset, VLEN as u32);
            let regions = contract.regions.regions_of(&location);
            if !regions.is_empty()
                && regions.iter().all(|name| {
                    contract.contract.may_write(name)
                        && contract.contract.rule(name).is_some_and(|rule| rule.final_rule == FinalRule::MayOverwrite)
                })
                && !graph.ops[at..].iter().any(is_observer)
            {
                if let Some((base, _)) =
                    address_before(&graph, &facts, at, Address { word: layout.indices_word, offset: 0 })
                {
                    return Some((at, Window { base, location }, None));
                }
            }
        }
        [(MemRegion::Indices, layout.indices_word), (MemRegion::Values, layout.values_word)].into_iter().find_map(
            |(region, word)| {
                let (base, _) = address_before(&graph, &facts, at, Address { word, offset: 0 })?;
                memory.vector_lease_offsets(word, at).into_iter().find_map(|offset| {
                    let location = MemLocation::block(region, offset, VLEN as u32);
                    let regions = contract.regions.regions_of(&location);
                    if regions.is_empty() || !regions.iter().all(|name| contract.contract.may_write(name)) {
                        return None;
                    }
                    let restore = match memory.lease(location, at..at) {
                        Ok(lease) => lease.overwrite_index,
                        Err(reason) => {
                            first_rejection.get_or_insert(reason.0);
                            return None;
                        }
                    };
                    if graph.ops[restore].mem_loc != Some(location) || graph.ops[at..restore].iter().any(is_observer) {
                        return None;
                    }
                    Some((at, Window { base, location }, Some(restore)))
                })
            },
        )
    });
    let Some((first, window, restore)) = placement else {
        eprintln!("  Broadcast reload: no certified physical window for {} live broadcasts", candidates.len());
        if let Some(reason) = first_rejection {
            eprintln!("  Broadcast reload: first lease rejection: {reason}");
        }
        return Ok(0);
    };
    let selected: Vec<_> = candidates
        .into_iter()
        .filter(|&(at, _, _)| first <= at && restore.is_none_or(|end| at < end))
        .take(limit)
        .collect();

    let mut next_id = graph.ops.iter().map(|op| op.id).max().unwrap_or(0) + 1;
    let mut next_vreg = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0).max(ctx.vreg_count);
    let mut fresh = |vector| {
        let v = if vector { VReg::vector(next_vreg) } else { VReg::scalar(next_vreg) };
        next_vreg += 1;
        v
    };
    let mut setup = Vec::new();
    let addresses = address_ops(&graph, &facts, &layout, first, window, &mut next_id, &mut fresh, &mut setup);
    let mut ops = program.ops.clone();
    let mut groups = Vec::with_capacity(selected.len());
    let mut earlier_staged_loads = Vec::new();
    for (at, source, dest) in selected.iter().copied() {
        let original = &graph.ops[at];
        let mut staged = Vec::new();
        for (lane, &(address, address_id)) in addresses.iter().enumerate() {
            let offset = window.location.word_range().0 + lane as i64;
            let location = MemLocation::block(window.location.region, offset, 1);
            let mut store = new_op(
                &mut next_id,
                original,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::VReg(address), Operand::VReg(source)],
            );
            store.dep_ids = original.dep_ids.clone();
            store.dep_ids.insert(address_id);
            store.mem_loc = Some(location);
            // A restored window's lease authenticated the annotations of all
            // physically intersecting accesses, including every lane of a
            // sparse pair. An untouched window has no physical intersection.
            for prior in &graph.ops[..at] {
                if is_observer(prior) || prior.mem_loc.is_some_and(|loc| loc.may_alias(&location)) {
                    let kind =
                        if is_observer(prior) || prior.writes_memory() { MemEdgeKind::Waw } else { MemEdgeKind::War };
                    store.mem_deps.push((prior.id, kind));
                }
            }
            store.mem_deps.extend(earlier_staged_loads.iter().map(|&id| (id, MemEdgeKind::War)));
            if let Some(restore) = restore {
                ops[restore].mem_deps.push((store.id, MemEdgeKind::Waw));
            }
            staged.push(store);
        }
        let output = fresh(true);
        let mut load = new_op(
            &mut next_id,
            original,
            Engine::Load,
            Opcode::Vload,
            Some(output),
            vec![Operand::VReg(addresses[0].0)],
        );
        load.dep_ids.insert(addresses[0].1);
        load.mem_loc = Some(window.location);
        load.mem_deps.extend(staged.iter().map(|op| (op.id, MemEdgeKind::Raw)));
        if let Some(restore) = restore {
            ops[restore].mem_deps.push((load.id, MemEdgeKind::War));
        }
        earlier_staged_loads.push(load.id);
        staged.push(load);
        groups.push(AltGroup {
            inline_ops: vec![original.id],
            outputs: vec![dest],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "vbroadcast".into(), ops: vec![], outputs: vec![dest] },
                AltImpl { name: "store-reload".into(), ops: staged, outputs: vec![output] },
            ],
        });
    }
    // Appending pure setup preserves every pre-existing operation index.
    // Resolution moves the chosen setup before its first staged reader.
    ops.extend(setup);
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ops, &groups, &roots, Some(&program.vector_group_lanes))?;
    let mut original_broadcasts = selected.iter().map(|&(at, _, _)| at).peekable();
    for (index, presence) in expansion.optional.iter().take(program.ops.len()).enumerate() {
        if original_broadcasts.peek().copied() == Some(index) {
            original_broadcasts.next();
        } else if presence.is_some() {
            return Ok(0);
        }
    }
    if expansion.check_shared_subtractions(cse_groups, Some(&program.vector_group_lanes)).is_err() {
        return Ok(0);
    }
    for op in &ops[program.ops.len()..] {
        ctx.vreg_def.insert(op.dest.expect("address output"), op.id);
    }
    ctx.ops = ops;
    ctx.alt_groups = groups;
    ctx.vreg_count = next_vreg;
    eprintln!(
        "  Broadcast reload: {} offers on {} +{}, restore op {:?}",
        selected.len(),
        window.location.region.as_str(),
        window.location.word_range().0,
        restore.map(|i| graph.ops[i].id)
    );
    Ok(selected.len())
}

fn is_observer(op: &SsaOp) -> bool {
    matches!(op.opcode, Opcode::Pause | Opcode::DebugPrint)
}

fn new_op(
    id: &mut usize,
    original: &SsaOp,
    engine: Engine,
    opcode: Opcode,
    dest: Option<VReg>,
    srcs: Vec<Operand>,
) -> SsaOp {
    let mut op = SsaOp::new(*id, engine, opcode, dest, srcs);
    *id += 1;
    op.source_info = original.source_info.clone();
    op.region = original.region;
    op
}

fn address_before(graph: &SsaGraph, facts: &ValueFacts, at: usize, address: Address) -> Option<(VReg, usize)> {
    graph.ops[..at].iter().find_map(|op| {
        let dest = op.dest?;
        std::iter::once(dest)
            .chain(graph.group_lanes(dest).into_iter().flatten().copied())
            .find(|&v| v.is_scalar() && facts.address(graph, v) == Some(address))
            .map(|v| (v, op.id))
    })
}

fn address_ops(
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: &MemoryLayout,
    at: usize,
    window: Window,
    next_id: &mut usize,
    fresh: &mut impl FnMut(bool) -> VReg,
    setup: &mut Vec<SsaOp>,
) -> Vec<(VReg, usize)> {
    let word = if window.location.region == MemRegion::Indices { layout.indices_word } else { layout.values_word };
    let (_, base_id) = address_before(graph, facts, at, Address { word, offset: 0 }).expect("window base is defined");
    (0..VLEN)
        .map(|lane| {
            let offset = window.location.word_range().0 + lane as i64;
            if let Some(address) = address_before(graph, facts, at, Address { word, offset }) {
                return address;
            }
            let (delta, delta_id) = graph.ops[..at]
                .iter()
                .find_map(|op| {
                    let v = op.dest?;
                    (v.is_scalar() && facts.value(graph, v) == Some(offset)).then_some((v, op.id))
                })
                .unwrap_or_else(|| {
                    let delta = fresh(false);
                    let constant = new_op(
                        next_id,
                        &graph.ops[at],
                        Engine::Load,
                        Opcode::Const,
                        Some(delta),
                        vec![Operand::Imm(offset)],
                    );
                    let id = constant.id;
                    setup.push(constant);
                    (delta, id)
                });
            let address = fresh(false);
            let mut add = new_op(
                next_id,
                &graph.ops[at],
                Engine::Alu,
                Opcode::Add,
                Some(address),
                vec![Operand::VReg(window.base), Operand::VReg(delta)],
            );
            add.dep_ids.extend([base_id, delta_id]);
            let id = add.id;
            setup.push(add);
            (address, id)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, SsaCpsatConfig, SsaCpsatHints};
    use crate::kernel_builder::memory_contract::benchmark::{frame_preserving, BenchmarkRegions};
    use crate::kernel_builder::pipeline::{PipelineConfig, StoreContract};

    fn test_program() -> PipelineContext {
        let s = VReg::scalar;
        let v = VReg::vector;
        let r = |value| Operand::VReg(value);
        let mut ops = vec![
            SsaOp::new(0, Engine::Load, Opcode::Const, Some(s(0)), vec![Operand::Imm(6)]),
            SsaOp::new(1, Engine::Load, Opcode::Load, Some(s(1)), vec![r(s(0))]),
            SsaOp::new(2, Engine::Load, Opcode::Const, Some(s(2)), vec![Operand::Imm(19)]),
            SsaOp::new(3, Engine::Valu, Opcode::Vbroadcast, Some(v(3)), vec![r(s(2))]),
            SsaOp::new(4, Engine::Load, Opcode::Const, Some(s(4)), vec![Operand::Imm(27)]),
            SsaOp::new(5, Engine::Valu, Opcode::Vbroadcast, Some(v(5)), vec![r(s(4))]),
            SsaOp::new(6, Engine::Valu, Opcode::Xor, Some(v(6)), vec![r(v(3)), r(v(5))]),
            SsaOp::new(7, Engine::Store, Opcode::Vstore, None, vec![r(s(1)), r(v(6))]),
        ];
        ops[0].produces_constant = Some(6);
        ops[1].mem_loc = Some(MemLocation::block(MemRegion::Header, 6, 1));
        ops[7].mem_loc = Some(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let vreg_def = ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
        crate::kernel_builder::emit_ssa::compute_ssa_dependencies(&mut ops, &vreg_def, None, None);
        let program = SsaProgram {
            ops,
            vreg_def,
            vreg_count: 8,
            const_alternatives: vec![],
            zero_vreg: None,
            vector_group_lanes: Default::default(),
        };
        let mut config = PipelineConfig::default();
        config.compiler.broadcast_reload_limit = 2;
        config.compiler.transform_batch_size = Some(VLEN);
        config.compiler.transform_n_nodes = Some(31);
        let mut ctx = PipelineContext::new(program, config);
        ctx.memory_contract = Some(StoreContract {
            contract: frame_preserving(),
            regions: std::sync::Arc::new(BenchmarkRegions { n_nodes: 31, batch_size: VLEN }),
        });
        ctx
    }

    #[test]
    fn rejects_observed_window_without_mutating_source() {
        let mut ctx = test_program();
        let restore = ctx.ops.len() - 1;
        let mut observer =
            SsaOp::new(8, Engine::Load, Opcode::Vload, Some(VReg::vector(8)), vec![Operand::VReg(VReg::scalar(1))]);
        observer.mem_loc = Some(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        ctx.ops.insert(restore, observer);
        ctx.ops.insert(
            restore + 1,
            SsaOp::new(
                9,
                Engine::Valu,
                Opcode::Xor,
                Some(VReg::vector(9)),
                vec![Operand::VReg(VReg::vector(6)), Operand::VReg(VReg::vector(8))],
            ),
        );
        ctx.ops.last_mut().unwrap().srcs[1] = Operand::VReg(VReg::vector(9));
        ctx.vreg_def.extend([(VReg::vector(8), 8), (VReg::vector(9), 9)]);
        ctx.vreg_count = 10;
        let before = format!("{:?}", ctx.ops);
        assert_eq!(offer(&mut ctx, &[]).unwrap(), 0);
        assert_eq!(format!("{:?}", ctx.ops), before);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn prior_read_requires_a_covering_footprint_on_every_aliased_lane() {
        let correct = Some(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        for footprint in [None, Some(MemLocation::block(MemRegion::Indices, 0, VLEN as u32)), correct] {
            let mut ctx = test_program();
            let mut read =
                SsaOp::new(8, Engine::Load, Opcode::Vload, Some(VReg::vector(8)), vec![Operand::VReg(VReg::scalar(1))]);
            read.mem_loc = footprint;
            ctx.ops.insert(3, read);
            let restore = ctx.ops.len() - 1;
            ctx.ops.insert(
                restore,
                SsaOp::new(
                    9,
                    Engine::Valu,
                    Opcode::Xor,
                    Some(VReg::vector(9)),
                    vec![Operand::VReg(VReg::vector(6)), Operand::VReg(VReg::vector(8))],
                ),
            );
            ctx.ops.last_mut().unwrap().srcs[1] = Operand::VReg(VReg::vector(9));
            ctx.vreg_def.extend([(VReg::vector(8), 8), (VReg::vector(9), 9)]);
            ctx.vreg_count = 10;
            let before = format!("{:?}", ctx.ops);
            let sites = offer(&mut ctx, &[]).unwrap();
            if footprint == correct {
                assert_eq!(sites, 2);
                for group in &ctx.alt_groups {
                    let stores: Vec<_> = group.implementations[1].ops.iter().filter(|op| op.writes_memory()).collect();
                    assert_eq!(stores.len(), VLEN);
                    assert!(stores.iter().all(|store| store.mem_deps.contains(&(8, MemEdgeKind::War))));
                }
            } else {
                assert_eq!(sites, 0);
                assert!(ctx.alt_groups.is_empty());
                assert_eq!(format!("{:?}", ctx.ops), before);
            }
        }
    }

    #[test]
    fn rejects_a_possible_fault_before_restore() {
        let mut ctx = test_program();
        ctx.ops.insert(
            6,
            SsaOp::new(
                8,
                Engine::Alu,
                Opcode::Div,
                Some(VReg::scalar(8)),
                vec![Operand::VReg(VReg::scalar(2)), Operand::VReg(VReg::scalar(1))],
            ),
        );
        ctx.vreg_def.insert(VReg::scalar(8), 8);
        ctx.vreg_count = 9;
        assert_eq!(offer(&mut ctx, &[]).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn staged_broadcasts_share_setup_and_restore_after_both_reloads() {
        for encoding in [0, 1] {
            let mut ctx = test_program();
            assert_eq!(offer(&mut ctx, &[]).unwrap(), 2);
            let fixed = [encoding; 2];
            let mut result = schedule_ssa_cpsat(
                &ctx.ops,
                SsaCpsatConfig {
                    deterministic_time_limit: Some(2.0),
                    time_limit_secs: 300.0,
                    verbose: false,
                    tuning: crate::cpsat_scheduler::CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints {
                    alt_groups: Some(&ctx.alt_groups),
                    fixed_alt_choices: Some(&fixed),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .expect("broadcast control must be feasible");
            crate::cpsat_scheduler::alt_groups::apply_resolution(
                &mut ctx.ops,
                &mut ctx.vreg_def,
                &ctx.alt_groups,
                Some(&ctx.vector_group_lanes),
                &result.cycle_assignments,
                result.alt_resolution.as_ref(),
                &mut result.schedule_constraints,
                &mut Vec::new(),
            )
            .unwrap();
            let count = |opcode| ctx.ops.iter().filter(|op| op.opcode == opcode).count();
            if encoding == 0 {
                assert_eq!(ctx.ops.len(), 8);
                assert!(ctx.ops[7].mem_deps.is_empty());
                continue;
            }
            assert_eq!(count(Opcode::Vbroadcast), 0);
            assert_eq!(count(Opcode::Store), 2 * VLEN);
            assert_eq!(count(Opcode::Add), VLEN - 1);
            let [first, second] = ctx.ops.iter().filter(|op| op.opcode == Opcode::Vload).collect::<Vec<_>>()[..] else {
                panic!("expected the two staged reloads")
            };
            let last = ctx.ops.last().unwrap();
            assert_eq!(first.mem_deps.iter().filter(|(_, kind)| *kind == MemEdgeKind::Raw).count(), VLEN);
            assert_eq!(second.mem_deps.iter().filter(|(_, kind)| *kind == MemEdgeKind::Raw).count(), VLEN);
            assert!(ctx
                .ops
                .iter()
                .filter(|op| op.opcode == Opcode::Store)
                .skip(VLEN)
                .all(|op| op.mem_deps.contains(&(first.id, MemEdgeKind::War)) && first.cycle <= op.cycle));
            assert_eq!(last.opcode, Opcode::Vstore);
            assert!(last.mem_deps.contains(&(second.id, MemEdgeKind::War)) && second.cycle <= last.cycle);
        }
    }
}
