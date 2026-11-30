//! Share one vector memory read among scalar consumers of consecutive words.
//!
//! Place the vector load at the first scalar read. Every replaced read is in the
//! same straight-line section and sees the same memory version. Check the whole
//! vector footprint, including unused lanes, against the physical array extent.

use std::collections::{BTreeMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, SsaOp, VLEN};

use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{MemoryLayout, ValueFacts};

// Avoid allocating eight live scratch words for only a few scalar consumers.
const MIN_READS: usize = VLEN / 2;

struct Window {
    location: MemLocation,
    first: i64,
    reads: Vec<usize>,
}

fn checked_location(
    op: &SsaOp,
    width: u32,
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: MemoryLayout,
) -> Option<MemLocation> {
    let address = op.srcs.first()?.as_vreg().filter(|v| v.is_scalar())?;
    let physical = layout.fixed_location(facts.address(graph, address)?, width)?;
    (op.mem_loc == Some(physical)).then_some(physical)
}

fn commit_window(window: Window, windows: &mut Vec<Window>) {
    if window.reads.len() >= MIN_READS {
        windows.push(window);
    }
}

fn find_windows(program: &SsaProgram, layout: MemoryLayout) -> Vec<Window> {
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let live = graph.live();
    // An implicit read through another vector group cannot be renamed to a lane alias.
    let grouped: HashSet<_> = program
        .vector_group_lanes
        .values()
        .flatten()
        .copied()
        .collect();
    let mut pending = BTreeMap::<MemRegion, Window>::new();
    let mut windows = Vec::new();

    for (index, op) in program.ops.iter().enumerate() {
        if op.writes_memory() || matches!(op.opcode, Opcode::Barrier | Opcode::Halt) {
            let written = match (op.engine, op.opcode, op.srcs.len()) {
                (Engine::Store, Opcode::Store, 2) => {
                    checked_location(op, 1, &graph, &facts, layout)
                }
                (Engine::Store, Opcode::Vstore, 2) => {
                    checked_location(op, VLEN as u32, &graph, &facts, layout)
                }
                _ => None,
            };
            let mut disjoint = BTreeMap::new();
            for (region, window) in std::mem::take(&mut pending) {
                if written.is_some_and(|store| !store.may_alias(&window.location)) {
                    disjoint.insert(region, window);
                } else {
                    commit_window(window, &mut windows);
                }
            }
            pending = disjoint;
            continue;
        }
        if !live[index]
            || op.engine != Engine::Load
            || op.opcode != Opcode::Load
            || op.srcs.len() != 1
            || !op
                .dest
                .is_some_and(|dest| dest.is_scalar() && !grouped.contains(&dest))
            || op.keep_live.is_some()
            || op.trace_id.is_some()
        {
            continue;
        }
        let Some(loc) = checked_location(op, 1, &graph, &facts, layout) else {
            continue;
        };
        let MemOffset::Const(offset) = loc.offset else {
            continue;
        };
        if let Some(mut window) = pending.remove(&loc.region) {
            if offset == window.first + window.reads.len() as i64 {
                window.reads.push(index);
                if window.reads.len() == VLEN {
                    commit_window(window, &mut windows);
                } else {
                    pending.insert(loc.region, window);
                }
                continue;
            }
            commit_window(window, &mut windows);
        }
        let address = op.srcs[0].as_vreg().and_then(|v| facts.address(&graph, v));
        if let Some(location) = address.and_then(|a| layout.fixed_location(a, VLEN as u32)) {
            pending.insert(
                loc.region,
                Window {
                    location,
                    first: offset,
                    reads: vec![index],
                },
            );
        }
    }
    for (_, window) in pending {
        commit_window(window, &mut windows);
    }
    windows.sort_unstable_by_key(|window| window.reads[0]);
    windows
}

pub(crate) fn apply_coalesce_loads(
    program: SsaProgram,
    layout: MemoryLayout,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport {
        rule: "coalesce-loads",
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
    let windows = find_windows(&program, layout);
    if windows.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for window in &windows {
        let first = window.reads[0];
        let anchor = &surgery.ops()[first];
        let srcs = anchor.srcs.clone();
        let stamp = Stamp::of(anchor);
        let (vector, lanes) = surgery.fresh_decomposed_vector();
        let mut load = SsaOp::new(0, Engine::Load, Opcode::Vload, Some(vector), srcs);
        load.mem_loc = Some(window.location);
        let removed = counts_of(window.reads.iter().map(|&i| &surgery.ops()[i]))?;
        let delta = sub(&counts_of([&load])?, &removed);
        *report.site_classes.entry(("window", delta)).or_default() += 1;

        surgery.insert_before(first, load, &stamp);
        for (&index, lane) in window.reads.iter().zip(lanes) {
            let dest = surgery.ops()[index]
                .dest
                .expect("matched scalar load has a result");
            surgery.remove(index);
            surgery.replace_uses(dest, lane);
        }
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, why) => {
            report.refused = Some(why);
            report.site_classes.clear();
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.sites.insert("window", windows.len());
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
    use crate::kernel_builder::transform::{
        interp,
        tests::{canonical_ops, clone_program},
    };
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::VReg;

    fn fixture(
        offsets: &[i64],
        between: impl FnOnce(&mut SsaEmitContext, VReg, VReg),
    ) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let indices_word = emit.emit_const_choice(5);
        let values_word = emit.emit_const_choice(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        let indices = emit.emit_load(indices_word);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values = emit.emit_load(values_word);
        let mut between = Some(between);
        for (i, &offset) in offsets.iter().enumerate() {
            if i == 2 {
                between.take().unwrap()(&mut emit, indices, values);
            }
            let constant = emit.emit_const_choice(offset);
            let address = emit.emit_alu(Opcode::Add, indices, constant);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, offset));
            let word = emit.emit_load(address);
            // Independent consumers, including immediate uses before the next load.
            let constant = emit.emit_const_choice(i as i64);
            let address = emit.emit_alu(Opcode::Add, values, constant);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, i as i64));
            emit.emit_store(address, word);
        }
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    fn rewrite(program: SsaProgram, batch: usize) -> (SsaProgram, usize) {
        let kind = TransformKind::from_str("coalesce-loads").unwrap();
        let (program, outcome) = apply_transform(program, kind, Some(batch)).unwrap();
        (program, outcome.sites)
    }

    #[test]
    fn shares_one_vector_read_and_preserves_lanes_and_frame() {
        for offsets in [&[0, 1, 2, 3, 4, 5, 6, 7][..], &[1, 2, 3, 4, 5, 6, 7][..]] {
            let before = fixture(offsets, |_, _, _| {});
            let (after, sites) = rewrite(clone_program(&before), 16);
            assert_eq!(sites, 1);
            assert_eq!(
                after
                    .ops
                    .iter()
                    .filter(|op| op.opcode == Opcode::Load)
                    .count(),
                2
            );
            assert_eq!(
                after
                    .ops
                    .iter()
                    .filter(|op| op.opcode == Opcode::Vload)
                    .count(),
                1
            );
            assert_eq!(rewrite(clone_program(&after), 16).1, 0);
            Surgery::check(&after).unwrap();
            for header in [7, 8] {
                let mut actual: Vec<u32> = (0..header + 33).map(|i| u32::MAX - i as u32).collect();
                actual[4] = header as u32;
                actual[5] = actual[4] + 1;
                actual[6] = actual[5] + 16;
                let mut expected = actual.clone();
                interp::run(&before, &mut expected).unwrap();
                interp::run(&after, &mut actual).unwrap();
                assert_eq!(actual, expected);
            }
        }
    }

    #[test]
    fn traced_address_refusal_preserves_the_original_program() {
        let mut before = fixture(&[0, 1, 2, 3, 4, 5, 6, 7], |_, _, _| {});
        let load = before
            .ops
            .iter()
            .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Indices, 1)))
            .unwrap();
        let address = load.srcs[0].as_vreg().unwrap();
        let def = before.vreg_def[&address];
        before.ops[def].trace_id = Some("keep_address".into());

        let (after, outcome) = apply_transform(
            clone_program(&before),
            TransformKind::CoalesceLoads,
            Some(8),
        )
        .unwrap();
        assert_eq!(outcome.sites, 0);
        assert!(outcome.refused.unwrap().contains("trace id"));
        assert_eq!(canonical_ops(&after), canonical_ops(&before));
        assert_eq!(after.ops[def].trace_id, before.ops[def].trace_id);
        assert_eq!(after.vreg_def, before.vreg_def);
        assert_eq!(after.vector_group_lanes, before.vector_group_lanes);
        assert_eq!(after.vreg_count, before.vreg_count);
    }

    #[test]
    fn refuses_gaps_out_of_bounds_tails_and_unproved_annotations() {
        let sparse = fixture(&[0, 2, 4, 6, 1, 3, 5, 7], |_, _, _| {});
        assert_eq!(rewrite(sparse, 8).1, 0);
        let tail = fixture(&[1, 2, 3, 4, 5, 6, 7], |_, _, _| {});
        assert_eq!(rewrite(tail, 8).1, 0);
        let mut forged = fixture(&[0, 1, 2, 3], |_, _, _| {});
        let load = forged
            .ops
            .iter_mut()
            .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Indices, 2)))
            .unwrap();
        load.mem_loc = Some(MemLocation::word(MemRegion::Indices, 3));
        assert_eq!(rewrite(forged, 8).1, 0);
    }

    #[test]
    fn overlapping_scalar_and_vector_stores_end_the_window() {
        let offsets = &[0, 1, 2, 3, 4, 5, 6, 7];
        let scalar = fixture(offsets, |emit, indices, _| {
            let offset = emit.emit_const_choice(7);
            let address = emit.emit_alu(Opcode::Add, indices, offset);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 7));
            emit.emit_store(address, offset);
        });
        assert_eq!(rewrite(scalar, 8).1, 0);

        let vector = fixture(offsets, |emit, indices, values| {
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
            let vector = emit.emit_vload(values);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
            emit.emit_vstore(indices, vector);
        });
        assert_eq!(rewrite(vector, 8).1, 0);

        let disjoint = fixture(offsets, |emit, indices, values| {
            let offset = emit.emit_const_choice(8);
            let address = emit.emit_alu(Opcode::Add, indices, offset);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
            let vector = emit.emit_vload(values);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 8, VLEN as u32));
            emit.emit_vstore(address, vector);
        });
        assert_eq!(rewrite(disjoint, 16).1, 1);
    }

    #[test]
    fn lowers_vector_lanes_through_the_normal_pipeline() {
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
        let program = fixture(&[0, 1, 2, 3, 4, 5, 6, 7], |_, _, _| {});
        let mut config = PipelineConfig::default();
        config.compiler.transforms = vec![TransformKind::CoalesceLoads];
        config.compiler.transform_batch_size = Some(8);
        let mut ctx = PipelineContext::new(program, config);
        ctx.run_greedy_pipeline(true).unwrap();
        assert_eq!(ctx.transform_sites, vec![("coalesce-loads".into(), 1)]);
        assert!(ctx.lowered_ops.is_some());
    }
}
