//! Store-to-load forwarding on straight-line, pre-scheduling SSA.
//!
//! Remember only the most recent store. Forward when a load uses the same scalar address
//! VReg and the same width. The address must be inside a known array and both memory
//! annotations must agree with that address. Reading the stored SSA value then has the
//! semantics of reading the memory version created by the store. All stores remain roots.

use std::collections::HashSet;

use crate::architecture::anthropic_perf_eval::VLEN;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, RuleReport};
use super::surgery::{Finished, Surgery};
use super::values::{MemoryLayout, ValueFacts};

/// The physical block and stored VReg, derived from the store operands.
fn located_store(
    op: &SsaOp,
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: MemoryLayout,
    grouped: &HashSet<VReg>,
) -> Option<(VReg, VReg, MemLocation)> {
    let [Operand::VReg(addr), Operand::VReg(value)] = &op.srcs[..] else {
        return None;
    };
    if op.engine != Engine::Store || !addr.is_scalar() || grouped.contains(value) {
        return None;
    }
    let width = match op.opcode {
        Opcode::Store if value.is_scalar() => 1,
        Opcode::Vstore if value.is_vector() => VLEN as u32,
        _ => return None,
    };
    let a = facts
        .address(graph, *addr)
        .filter(|a| layout.located(*a, width.into()))?;
    let region = match a.word {
        w if w == layout.indices_word => MemRegion::Indices,
        w if w == layout.values_word => MemRegion::Values,
        w if w == layout.tree_word => MemRegion::Tree,
        _ => return None,
    };
    let loc = MemLocation::block(region, a.offset, width);
    (op.mem_loc == Some(loc)).then_some((*addr, *value, loc))
}

pub(crate) fn apply_memory_forward(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport {
        rule: "memory-forward",
        ..Default::default()
    };
    if program
        .ops
        .iter()
        .any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump))
    {
        report.refused = Some("control flow requires a dominance proof".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    // A lane may have implicit users through its group. Surgery rewrites explicit uses.
    let grouped: HashSet<_> = program
        .vector_group_lanes
        .iter()
        .flat_map(|(key, lanes)| std::iter::once(*key).chain(lanes.iter().copied()))
        .collect();
    let mut store = None;
    let mut sites = Vec::new();
    for (index, op) in program.ops.iter().enumerate() {
        if matches!(op.opcode, Opcode::Barrier | Opcode::Halt) {
            store = None;
        }
        if op.writes_memory() {
            // Even a store whose address is unknown invalidates the remembered version.
            store = located_store(op, &graph, &facts, layout, &grouped);
            continue;
        }
        let Some((addr, value, loc)) = store else {
            continue;
        };
        let Some(dest) = op.dest else { continue };
        if op.engine == Engine::Load
            && matches!(
                (op.opcode, value.is_vector()),
                (Opcode::Load, false) | (Opcode::Vload, true)
            )
            && dest.is_vector() == value.is_vector()
            && op.srcs.as_slice() == [Operand::VReg(addr)]
            && op.mem_loc == Some(loc)
            && !grouped.contains(&dest)
            && op.keep_live.is_none()
            && op.trace_id.is_none()
        {
            sites.push((index, dest, value));
        }
    }
    if !sites.is_empty() {
        let live = graph.live();
        sites.retain(|(i, _, _)| live[*i]);
    }
    if sites.is_empty() {
        return Ok((program, report));
    }
    let per_site = counts_of([&program.ops[sites[0].0]])?.map(|n| -n);
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for &(index, dest, value) in &sites {
        surgery.remove(index);
        surgery.replace_uses(dest, value);
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.sites.insert("reload", sites.len());
            report
                .site_classes
                .insert(("reload", per_site), sites.len());
            report.add_facts(&[layout.fact()]);
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::pipeline::passes::transform::apply_transform;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;

    fn fixture(vector: bool, between: impl FnOnce(&mut SsaEmitContext, VReg, VReg)) -> SsaProgram {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let buf = e.emit_const_choice(5);
        let out = e.emit_const_choice(6);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        let addr = e.emit_load(buf);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let output = e.emit_load(out);
        let width = if vector { VLEN as u32 } else { 1 };
        let buf_loc = MemLocation::block(MemRegion::Indices, 0, width);
        let out_loc = MemLocation::block(MemRegion::Values, 0, width);
        e.set_next_mem_loc(out_loc);
        let value = if vector {
            e.emit_vload(output)
        } else {
            e.emit_load(output)
        };
        e.set_next_mem_loc(buf_loc);
        if vector {
            e.emit_vstore(addr, value)
        } else {
            e.emit_store(addr, value)
        }
        between(&mut e, addr, output);
        e.set_next_mem_loc(buf_loc);
        let read = if vector {
            e.emit_vload(addr)
        } else {
            e.emit_load(addr)
        };
        e.set_next_mem_loc(out_loc);
        if vector {
            e.emit_vstore(output, read)
        } else {
            e.emit_store(output, read)
        }
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        }
    }

    fn rewrite(p: SsaProgram, batch: usize) -> (SsaProgram, usize) {
        let t = TransformKind::from_str("memory-forward").unwrap();
        let (q, outcome) = apply_transform(p, t, Some(batch)).unwrap();
        (q, outcome.sites)
    }

    #[test]
    fn replaces_scalar_and_vector_reloads_and_keeps_both_stores() {
        for vector in [false, true] {
            let p = fixture(vector, |_, _, _| {});
            let (q, sites) = rewrite(clone_program(&p), 8);
            assert_eq!(sites, 1);
            assert_eq!(q.ops.len() + 1, p.ops.len());
            let stores: Vec<_> = q.ops.iter().filter(|op| op.writes_memory()).collect();
            assert_eq!(stores.len(), 2);
            assert_eq!(stores[0].srcs[1], stores[1].srcs[1]);
            for header in [7, 8] {
                let mut input = vec![0; header + 1 + 16];
                input[4] = header as u32;
                input[5] = input[4] + 1;
                input[6] = input[5] + 8;
                let base = input[6] as usize;
                input[base..].copy_from_slice(&[0, u32::MAX, 5, 9, 2, 11, 99, 17]);
                let mut expected = input.clone();
                interp::run(&p, &mut expected).unwrap();
                interp::run(&q, &mut input).unwrap();
                assert_eq!(input, expected);
            }
            assert_eq!(rewrite(q, 8).1, 0);
        }
    }

    #[test]
    fn schedules_and_lowers_forwarded_vector_reload() {
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
        let mut config = PipelineConfig::default();
        config.compiler.transforms = vec![TransformKind::MemoryForward];
        config.compiler.transform_batch_size = Some(8);
        let mut ctx = PipelineContext::new(fixture(true, |_, _, _| {}), config);
        ctx.run_greedy_pipeline(true).unwrap();
        assert_eq!(ctx.transform_sites, vec![("memory-forward".into(), 1)]);
        assert_eq!(
            ctx.ops
                .iter()
                .filter(|op| op.opcode == Opcode::Vstore)
                .count(),
            2
        );
        assert_eq!(
            ctx.ops
                .iter()
                .filter(|op| op.opcode == Opcode::Vload)
                .count(),
            1
        );
        assert!(ctx.lowered_ops.is_some());
    }

    #[test]
    fn intervening_partial_write_and_barrier_invalidate_store() {
        let partial = fixture(true, |e, addr, _| {
            let word = e.emit_const_choice(99);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
            e.emit_store(addr, word);
        });
        assert_eq!(rewrite(partial, 8).1, 0);
        assert_eq!(rewrite(fixture(false, |e, _, _| e.emit_barrier()), 8).1, 0);
    }

    #[test]
    fn forwards_only_the_latest_store_across_pure_computation() {
        let p = fixture(false, |e, addr, _| {
            let word = e.emit_const_choice(71);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
            e.emit_store(addr, word);
            e.emit_const_choice(13);
        });
        let (q, sites) = rewrite(p, 8);
        assert_eq!(sites, 1);
        let stores: Vec<_> = q.ops.iter().filter(|op| op.writes_memory()).collect();
        assert_eq!(stores.len(), 3);
        assert_eq!(stores[2].srcs[1], stores[1].srcs[1]);
        assert_ne!(stores[2].srcs[1], stores[0].srcs[1]);
    }

    #[test]
    fn refuses_control_flow_and_ignores_untrusted_load_annotations() {
        let p = fixture(false, |_, _, _| {});
        let reload = p.ops.len() - 2;
        let mut wrong_address = clone_program(&p);
        // The reload still claims the indices region but now uses the values pointer.
        wrong_address.ops[reload].srcs[0] = p.ops.last().unwrap().srcs[0].clone();
        assert_eq!(rewrite(wrong_address, 8).1, 0);
        let mut branched = p;
        branched.ops.push(SsaOp::new(
            branched.ops.len(),
            Engine::Flow,
            Opcode::Jump,
            None,
            vec![Operand::Imm(0)],
        ));
        assert_eq!(rewrite(branched, 8).1, 0);
    }

    #[test]
    fn requires_in_bounds_matching_location_and_supported_result() {
        assert_eq!(rewrite(fixture(true, |_, _, _| {}), 7).1, 0);
        let p = fixture(true, |_, _, _| {});
        let reload = p.ops.len() - 2;
        let mut wrong = clone_program(&p);
        wrong.ops[reload].mem_loc = Some(MemLocation::block(MemRegion::Tree, 0, 8));
        assert_eq!(rewrite(wrong, 8).1, 0);
        let mut grouped = p;
        let lanes = (grouped.vreg_count..grouped.vreg_count + VLEN as u32)
            .map(VReg::scalar)
            .collect();
        grouped.vreg_count += VLEN as u32;
        grouped
            .vector_group_lanes
            .insert(grouped.ops[reload].dest.unwrap(), lanes);
        assert_eq!(rewrite(grouped, 8).1, 0);
    }
}
