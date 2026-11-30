//! Compare separate and reused predicate-derived addresses over one output lease.

use std::collections::{BTreeMap, HashSet};

use super::super::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use super::graph::SsaGraph;
use super::memory_bank_select::{
    fixed_address, fixed_windows, proven_bit, select_site, Site, Window,
};
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{MemoryLayout, ValueFacts};
use crate::types::{Engine, MemLocation, MemOffset, Opcode, Operand, SsaOp};

#[derive(Clone, Debug, Default)]
pub struct SharedRouteReport {
    pub three_reader_families: usize,
    // (three original destination VRegs, legal masks and their offsets)
    pub candidates: Vec<(Vec<u32>, Vec<(usize, i64, i64)>)>,
    pub blocked: Vec<(String, usize)>,
}

struct Family {
    sites: Vec<Site>,
    placements: Vec<(usize, Window, Window)>,
}

fn restoration(
    graph: &SsaGraph,
    memory: &TemporaryMemory,
    window: Window,
    start: usize,
    end: usize,
) -> bool {
    memory
        .lease(window.location, start..end)
        .is_ok_and(|lease| graph.ops[lease.overwrite_index].mem_loc == Some(window.location))
}

pub fn apply(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    selection: Option<[usize; 3]>,
) -> Result<(SsaProgram, TransformOutcome, SharedRouteReport), String> {
    let unchanged = |p, summary: String, report| {
        Ok((
            p,
            TransformOutcome {
                sites: 0,
                summary,
                refused: None,
            },
            report,
        ))
    };
    let mut report = SharedRouteReport::default();
    Surgery::check(&program)?;
    let memory = match TemporaryMemory::analyze_bounded(&program, n_nodes, batch_size) {
        Ok(memory) => memory,
        Err(reason) => {
            if selection.is_some() {
                return Err(reason.0);
            }
            report.blocked.push((reason.0.clone(), 1));
            return unchanged(program, reason.0, report);
        }
    };
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch_size);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let mut grouped: BTreeMap<u32, Vec<Site>> = BTreeMap::new();
    for (i, live) in graph.live().into_iter().enumerate() {
        if let Some(site) = live.then(|| select_site(&graph, &facts, i)).flatten() {
            grouped.entry(site.cond.id).or_default().push(site);
        }
    }
    let families: Vec<_> = grouped
        .into_values()
        .filter_map(|sites| {
            if sites.len() != 3
                || !proven_bit(&graph, &facts, sites[0].cond)
                || sites
                    .iter()
                    .map(|s| (s.when_true, s.when_false))
                    .collect::<HashSet<_>>()
                    .len()
                    != 3
            {
                return None;
            }
            report.three_reader_families += 1;
            let placements: Vec<_> = [3, 5, 6, 7]
                .into_iter()
                .filter_map(|mask| {
                    let included: Vec<_> = sites
                        .iter()
                        .enumerate()
                        .filter_map(|(i, site)| (mask & (1 << i) != 0).then_some(site.index))
                        .collect();
                    let start = included[0];
                    let windows: Vec<_> = fixed_windows(&graph, &facts, &memory, &layout, start)
                        .filter(|&w| {
                            included[1..]
                                .iter()
                                .all(|&at| restoration(&graph, &memory, w, at, at))
                        })
                        .collect();
                    windows.iter().enumerate().find_map(|(i, &sink)| {
                        windows[i + 1..]
                            .iter()
                            .copied()
                            .find(|bank| {
                                bank.base == sink.base && !bank.location.may_alias(&sink.location)
                            })
                            .map(|bank| (mask, bank, sink))
                    })
                })
                .collect();
            if placements.is_empty() {
                let at = sites[2].index;
                let offsets = memory.vector_lease_offsets(layout.values_word, at);
                let reason = match offsets.first() {
                    None => "no final vector value store".to_string(),
                    Some(&offset) => {
                        let block = MemLocation::block(
                            crate::types::MemRegion::Values,
                            offset,
                            crate::types::VLEN as u32,
                        );
                        memory.lease(block, at..at).err().map_or_else(
                            || "first remaining value store backs a point lease only".into(),
                            |reason| reason.0,
                        )
                    }
                };
                if let Some((_, count)) = report.blocked.iter_mut().find(|(key, _)| *key == reason)
                {
                    *count += 1;
                } else {
                    report.blocked.push((reason, 1));
                }
                return None;
            }
            Some(Family { sites, placements })
        })
        .collect();
    report.candidates = families
        .iter()
        .map(|f| {
            (
                f.sites.iter().map(|s| s.dest.id).collect(),
                f.placements
                    .iter()
                    .map(|&(mask, bank, sink)| {
                        (
                            mask,
                            bank.location.word_range().0,
                            sink.location.word_range().0,
                        )
                    })
                    .collect(),
            )
        })
        .collect();
    let Some([family, mask, share]) = selection else {
        return unchanged(
            program,
            format!("shared route: {} eligible families", families.len()),
            report,
        );
    };
    let family = families
        .get(family)
        .ok_or("shared route family ordinal does not exist")?;
    if !matches!(mask, 3 | 5 | 6 | 7) || share > 1 {
        return Err(
            "shared route selection needs a two- or three-reader bitmask and a 0/1 share flag"
                .into(),
        );
    }
    let sites: Vec<_> = family
        .sites
        .iter()
        .enumerate()
        .filter_map(|(i, site)| (mask & (1 << i) != 0).then_some(site))
        .collect();
    let &(_, bank_window, sink_window) = family
        .placements
        .iter()
        .find(|&&(legal, _, _)| legal == mask)
        .ok_or("shared route has no legal lease for the selected payloads")?;
    let block = bank_window.location;
    let bank = block.word_range().0;
    let sink = sink_window.location.word_range().0;
    let start = sites[0].index;
    let cond = sites[0].cond;
    let mut edit = Surgery::new(program)?;
    let stamp = route_stamp(&edit, start);
    let bank_pointer = fixed_address(&mut edit, start, bank_window.base, bank, &stamp);
    let sink_pointer = fixed_address(&mut edit, start, sink_window.base, sink, &stamp);
    let (sinks, lanes) = edit.fresh_decomposed_vector();
    for (i, lane) in lanes.into_iter().enumerate() {
        let offset = edit.constant(i as i64, start - 1, &stamp);
        edit.insert_before(
            start,
            SsaOp::new(
                0,
                Engine::Alu,
                Opcode::Add,
                Some(lane),
                vec![Operand::VReg(sink_pointer), Operand::VReg(offset)],
            ),
            &stamp,
        );
    }
    let stride = edit.vector_constant(bank - sink, start - 1, &stamp, &stamp);
    let mut targets = Vec::new();
    for site in &sites {
        let at = site.index;
        let stamp = route_stamp(&edit, at);
        if share == 0 || targets.is_empty() {
            let routed = edit.fresh(true);
            edit.insert_before(
                at,
                SsaOp::new(
                    0,
                    Engine::Valu,
                    Opcode::MultiplyAdd,
                    Some(routed),
                    vec![
                        Operand::VReg(cond),
                        Operand::VReg(stride),
                        Operand::VReg(sinks),
                    ],
                ),
                &stamp,
            );
            targets = edit.vector_lanes(routed);
        }
        let mut init = SsaOp::new(
            0,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::VReg(bank_pointer), Operand::VReg(site.when_false)],
        );
        init.mem_loc = Some(block);
        edit.insert_before(at, init, &stamp);
        let payload = edit.vector_lanes(site.when_true);
        for (i, (&target, &value)) in targets.iter().zip(&payload).enumerate() {
            let mut store = SsaOp::new(
                0,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::VReg(target), Operand::VReg(value)],
            );
            store.mem_loc = Some(MemLocation {
                region: block.region,
                offset: MemOffset::Pair {
                    first: bank + i as i64,
                    second: sink + i as i64,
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
            vec![Operand::VReg(bank_pointer)],
        );
        reload.mem_loc = Some(block);
        reload.keep_live = edit.ops()[at].keep_live.clone();
        reload.trace_id = edit.ops()[at].trace_id.clone();
        edit.insert_before(at, reload, &stamp);
        edit.remove(at);
    }
    match edit.finish_or_refuse()? {
        Finished::Done(p, _) => Ok((
            p,
            TransformOutcome {
                sites: sites.len(),
                summary: format!(
                    "shared route: {} payloads, {} address FMAs, bank +{bank}, sink +{sink}",
                    sites.len(),
                    if share == 1 { 1 } else { sites.len() }
                ),
                refused: None,
            },
            report,
        )),
        Finished::Refused(_, reason) => Err(reason),
    }
}

fn route_stamp(edit: &Surgery, at: usize) -> Stamp {
    Stamp {
        symmetry_hint: None,
        ..Stamp::of(&edit.ops()[at])
    }
}
