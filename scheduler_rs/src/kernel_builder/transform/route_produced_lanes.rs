//! Fuse a vector select with both input lane packs when the packs only feed the select.
//!
//! Compare writing selected scalars directly into a scratch group with writing them into
//! a restored output slice and vector-reloading the result. Both alternatives consume
//! the original producer lanes and let the obsolete scalar copies die.

use super::super::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use super::graph::SsaGraph;
use super::memory_bank_select::{fixed_address, fixed_windows, select_site, Site, Window};
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{MemoryLayout, ValueFacts};
use crate::types::{Engine, MemLocation, Opcode, Operand, SsaOp, VReg, VLEN};

struct RoutedSite {
    select: Site,
    when_true: Vec<VReg>,
    when_false: Vec<VReg>,
    window: Option<Window>,
}

/// A write-group assembled by scalar copies, only read at this select. Follow the
/// actual operands, so a packed vector that is reused or performs arithmetic is left alone.
pub(super) fn unpack(graph: &SsaGraph, vector: VReg, select: usize, zero: VReg) -> Option<Vec<VReg>> {
    if graph.def_index(vector).is_some() || graph.is_kept_live(vector) {
        return None;
    }
    let lanes = graph
        .group_lanes(vector)
        .filter(|lanes| lanes.len() == VLEN)?;
    lanes
        .iter()
        .map(|&lane| {
            let def = graph.def_index(lane)?;
            let op = &graph.ops[def];
            if op.engine != Engine::Alu
                || op.opcode != Opcode::Add
                || graph.readers(def) != [select]
                || graph.is_kept_live(lane)
                || op.keep_live.is_some()
                || op.trace_id.is_some()
            {
                return None;
            }
            let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else {
                return None;
            };
            match (*a, *b) {
                (a, b) if a == zero && b.is_scalar() => Some(b),
                (a, b) if b == zero && a.is_scalar() => Some(a),
                _ => None,
            }
        })
        .collect()
}

fn lower(edit: &mut Surgery, site: RoutedSite) {
    let at = site.select.index;
    let stamp = Stamp {
        symmetry_hint: None,
        ..Stamp::of(&edit.ops()[at])
    };
    let condition = edit.vector_lanes(site.select.cond);
    let scratch_lanes = site
        .window
        .is_none()
        .then(|| edit.vector_lanes(site.select.dest));
    let mut bank_start = None;
    for (lane, ((condition, when_true), when_false)) in condition
        .into_iter()
        .zip(site.when_true)
        .zip(site.when_false)
        .enumerate()
    {
        let selected = match &scratch_lanes {
            Some(lanes) => lanes[lane],
            None => edit.fresh(false),
        };
        edit.insert_before(
            at,
            SsaOp::new(
                0,
                Engine::Flow,
                Opcode::Select,
                Some(selected),
                vec![condition, when_true, when_false]
                    .into_iter()
                    .map(Operand::VReg)
                    .collect(),
            ),
            &stamp,
        );
        if let Some(window) = site.window {
            let offset = window.location.word_range().0 + lane as i64;
            let addr = fixed_address(edit, at, window.base, offset, &stamp);
            if lane == 0 {
                bank_start = Some(addr);
            }
            let mut store = SsaOp::new(
                0,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::VReg(addr), Operand::VReg(selected)],
            );
            store.mem_loc = Some(MemLocation::word(window.location.region, offset));
            edit.insert_before(at, store, &stamp);
        }
    }
    if let Some((window, bank_start)) = site.window.zip(bank_start) {
        let mut reload = SsaOp::new(
            0,
            Engine::Load,
            Opcode::Vload,
            Some(site.select.dest),
            vec![Operand::VReg(bank_start)],
        );
        reload.mem_loc = Some(window.location);
        edit.insert_before(at, reload, &stamp);
    }
    edit.remove(at);
}

pub(crate) const MAX_ROUTE_LANE_SITES: usize = 256;

#[derive(Clone, Debug, Default)]
pub struct RouteReport {
    /// Pre-route op id, source round and source group, indexed by candidate ordinal.
    pub candidates: Vec<(usize, Option<usize>, Option<usize>)>,
    pub requested: Option<usize>,
    pub discover: bool,
    pub requested_sites: Option<Vec<usize>>,
    pub selected_sites: Vec<usize>,
    /// Ordinal of the route that was actually applied.
    pub selected: Option<usize>,
    pub refused: Option<String>,
}

impl RouteReport {
    pub(crate) fn selected_source(&self) -> Option<(usize, Option<usize>, Option<usize>)> {
        self.selected.and_then(|site| self.candidates.get(site).copied())
    }

    pub(crate) fn selected_sources(&self) -> Vec<(usize, Option<usize>, Option<usize>)> {
        self.selected_sites.iter().map(|&site| self.candidates[site]).collect()
    }
}

/// The pass's selection and reporting inputs.
#[derive(Clone, Copy)]
pub(crate) struct RouteSelection<'a> {
    pub bank: bool,
    pub ordinal: Option<usize>,
    pub ordinals: Option<&'a [usize]>,
    pub discover: bool,
}

#[cfg(test)]
fn apply(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    bank: bool,
    limit: usize,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let (program, outcome, _) = apply_selected(
        program,
        n_nodes,
        batch_size,
        RouteSelection {
            bank,
            ordinal: None,
            ordinals: None,
            discover: false,
        },
        limit,
    )?;
    Ok((program, outcome))
}

/// Run selected eligible sites in reverse source order. Banks in one rewrite use
/// disjoint slices, so they never serialize each other due to placement.
pub(crate) fn apply_selected(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    selection: RouteSelection<'_>,
    limit: usize,
) -> Result<(SsaProgram, TransformOutcome, RouteReport), String> {
    let mut report = RouteReport {
        requested: selection.ordinal,
        discover: selection.discover || selection.ordinals.is_some_and(|sites| sites.is_empty()),
        requested_sites: selection.ordinals.map(<[usize]>::to_vec),
        ..RouteReport::default()
    };
    let unchanged = |program, reason: String, mut report: RouteReport| {
        report.refused = Some(reason.clone());
        let summary = format!("route produced lanes: {reason}");
        (
            program,
            TransformOutcome {
                sites: 0,
                summary,
                refused: Some(reason),
            },
            report,
        )
    };
    if let Err(reason) = Surgery::check(&program) {
        return Ok(unchanged(program, reason, report));
    }
    let Some(zero) = program.zero_vreg else {
        return Ok(unchanged(
            program,
            "no reserved zero for identity copies".into(),
            report,
        ));
    };
    let memory = if selection.bank {
        match TemporaryMemory::analyze(&program, n_nodes, batch_size) {
            Ok(memory) => Some(memory),
            Err(reason) => return Ok(unchanged(program, reason.0, report)),
        }
    } else {
        None
    };
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch_size);
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let mut leases = Vec::<MemLocation>::new();
    let catalog_limit = if selection.ordinals.is_some() {
        usize::MAX
    } else if limit == 1 {
        MAX_ROUTE_LANE_SITES
    } else {
        limit
    };
    let candidates: Vec<_> = graph
        .live()
        .into_iter()
        .enumerate()
        .rev()
        .filter_map(|(index, live)| {
            let op = &graph.ops[index];
            if !live || op.keep_live.is_some() || op.trace_id.is_some() {
                return None;
            }
            let select = select_site(&graph, &facts, index)?;
            let when_true = unpack(&graph, select.when_true, index, zero)?;
            let when_false = unpack(&graph, select.when_false, index, zero)?;
            let window = if let Some(memory) = &memory {
                let window =
                    fixed_windows(&graph, &facts, memory, &layout, index).find(|window| {
                        leases
                            .iter()
                            .all(|lease| !lease.may_alias(&window.location))
                    })?;
                if limit > 1 {
                    leases.push(window.location);
                }
                Some(window)
            } else {
                None
            };
            Some(RoutedSite {
                select,
                when_true,
                when_false,
                window,
            })
        })
        .take(catalog_limit)
        .collect();
    report.candidates = candidates
        .iter()
        .map(|candidate| {
            let op = &graph.ops[candidate.select.index];
            let source = op.source_info.as_ref();
            (
                op.id,
                source.and_then(|s| s.round),
                source.and_then(|s| s.group),
            )
        })
        .collect();
    if report.discover {
        return Ok((
            program,
            TransformOutcome {
                sites: 0,
                summary: format!(
                    "route produced lanes: found {} eligible sites",
                    report.candidates.len()
                ),
                refused: None,
            },
            report,
        ));
    }
    let mut selected_sites = Vec::new();
    let candidates = if let Some(ordinals) = selection.ordinals {
        if let Some(&ordinal) = ordinals.iter().find(|&&ordinal| ordinal >= candidates.len()) {
            return Ok(unchanged(program, format!("site {ordinal} is unavailable"), report));
        }
        // The graph's reader check excludes packs shared by different sites.
        // Apply in catalog (reverse source) order regardless of request order.
        selected_sites = ordinals.to_vec();
        selected_sites.sort_unstable();
        let mut selected = selected_sites.iter().copied().peekable();
        candidates
            .into_iter()
            .enumerate()
            .filter_map(|(ordinal, candidate)| {
                selected.next_if_eq(&ordinal).map(|_| candidate)
            })
            .collect()
    } else if limit == 1 {
        let ordinal = selection.ordinal.unwrap_or(0);
        match candidates.into_iter().nth(ordinal) {
            Some(candidate) => vec![candidate],
            None if selection.ordinal.is_some() => {
                return Ok(unchanged(
                    program,
                    format!("site {ordinal} is unavailable"),
                    report,
                ));
            }
            None => Vec::new(),
        }
    } else {
        candidates
    };
    let sites = candidates.len();
    if sites == 0 {
        return Ok(unchanged(
            program,
            "no live exclusive lane packs with legal backing".into(),
            report,
        ));
    }
    let original_vreg_count = program.vreg_count;
    let mut edit = Surgery::new(program)?;
    for candidate in candidates {
        lower(&mut edit, candidate);
    }
    match edit.finish_or_refuse()? {
        Finished::Done(program, surgery_report) => {
            if selection.ordinals.is_some() {
                report.selected_sites = selected_sites;
            } else if limit == 1 {
                report.selected = Some(selection.ordinal.unwrap_or(0));
            }
            let copies = surgery_report
                .cascaded
                .iter()
                .filter(|(_, opcode, _)| *opcode == Opcode::Add)
                .count();
            let summary = format!("route produced lanes: replaced {sites} vector selections and removed {copies} dead adds");
            Ok((
                program,
                TransformOutcome {
                    sites,
                    summary,
                    refused: None,
                },
                report,
            ))
        }
        Finished::Refused(mut program, reason) => {
            program.vreg_count = original_vreg_count;
            Ok(unchanged(program, reason, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::super::config::{IndexForm, ProblemSpec};
    use super::super::tests::{clone_program, raw_program};
    use super::super::tests_interp::{memory, run};
    use super::*;

    fn packet_spec() -> ProblemSpec {
        ProblemSpec {
            forest_height: 4,
            n_nodes: 31,
            rounds: 5,
            batch_size: 32,
            shallow_packet_groups: vec![4],
            index_form: IndexForm::Mirrored,
            ..Default::default()
        }
    }

    #[test]
    fn routes_packet_child_lanes_and_preserves_the_complete_image() {
        for bank in [false, true] {
            let spec = packet_spec();
            let original = raw_program(&spec);
            let (candidate, outcome) = apply(
                clone_program(&original),
                spec.n_nodes,
                spec.batch_size,
                bank,
                usize::MAX,
            )
            .unwrap();
            assert_eq!(outcome.sites, 4, "{}", outcome.summary);
            assert!(
                outcome.summary.contains("64 dead adds"),
                "{}",
                outcome.summary
            );

            for seed in [1, 7, 12345] {
                let (mut expected, _, _) = memory(&spec, seed);
                let mut got = expected.clone();
                run(&original, &mut expected);
                run(&candidate, &mut got);
                assert_eq!(got, expected, "seed {seed}, bank={bank}");
            }
            let count_selects = |program: &SsaProgram| {
                program
                    .ops
                    .iter()
                    .filter(|op| op.opcode == Opcode::Select)
                    .count()
            };
            assert_eq!(
                count_selects(&candidate) - count_selects(&original),
                4 * VLEN
            );
        }
    }

    #[test]
    fn selects_an_explicit_site_from_a_stable_discovery_report() {
        let spec = packet_spec();
        let original = raw_program(&spec);
        let run = |ordinal, discover| {
            apply_selected(
                clone_program(&original),
                spec.n_nodes,
                spec.batch_size,
                RouteSelection {
                    bank: true,
                    ordinal,
                    ordinals: None,
                    discover,
                },
                1,
            )
            .unwrap()
        };
        let (discovered, outcome, catalog) = run(None, true);
        assert_eq!(discovered.vreg_count, original.vreg_count);
        assert_eq!(outcome.sites, 0);
        assert_eq!(catalog.candidates.len(), 4);
        assert_eq!(catalog.selected, None);

        let (_, legacy, default) = run(None, false);
        assert_eq!(legacy.sites, 1);
        assert_eq!(default.selected, Some(0));

        let (chosen, outcome, explicit) = run(Some(2), false);
        assert_eq!(outcome.sites, 1, "{}", outcome.summary);
        assert_eq!(explicit.selected, Some(2));
        assert_eq!(explicit.candidates, catalog.candidates);
        let (_, round, group) = catalog.candidates[2];
        let store = chosen
            .ops
            .iter()
            .find(|op| op.opcode == Opcode::Store)
            .unwrap();
        let source = store.source_info.as_ref().unwrap();
        assert_eq!((source.round, source.group), (round, group));

        let (unchanged, outcome, rejected) = run(Some(8), false);
        assert_eq!(outcome.sites, 0);
        assert!(outcome.summary.contains("site 8 is unavailable"));
        assert_eq!(rejected.selected, None);
        assert_eq!(rejected.candidates, catalog.candidates);
        assert_eq!(unchanged.vreg_count, original.vreg_count);
    }

    #[test]
    fn routes_a_scratch_subset_in_one_surgery() {
        let spec = packet_spec();
        let original = raw_program(&spec);
        let (candidate, outcome, report) = apply_selected(
            clone_program(&original),
            spec.n_nodes,
            spec.batch_size,
            RouteSelection {
                bank: false,
                ordinal: None,
                ordinals: Some(&[2, 0]),
                discover: false,
            },
            1,
        )
        .unwrap();
        assert_eq!(report.candidates.len(), 4);
        assert_eq!(report.selected_sites, [0, 2]);
        assert_eq!(outcome.sites, 2, "{}", outcome.summary);
        assert!(outcome.summary.contains("32 dead adds"));

        let sources = report.selected_sources();
        for (_, round, group) in sources {
            let count = candidate.ops.iter().filter(|op| {
                op.opcode == Opcode::Select
                    && op.source_info.as_ref().is_some_and(|source| {
                        (source.round, source.group) == (round, group)
                    })
            }).count();
            assert_eq!(count, VLEN);
        }

        for seed in [1, 7, 12345] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut got = expected.clone();
            run(&original, &mut expected);
            run(&candidate, &mut got);
            assert_eq!(got, expected, "seed {seed}");
        }
    }

    #[test]
    fn scratch_subset_catalog_omits_sites_sharing_a_pack() {
        let spec = packet_spec();
        let mut original = raw_program(&spec);
        let graph = SsaGraph::new(&original.ops, &original.vector_group_lanes);
        let zero = original.zero_vreg.unwrap();
        let sites: Vec<_> = original.ops.iter().enumerate().filter_map(|(i, op)| {
            if op.opcode != Opcode::SelectChoice {
                return None;
            }
            let operand = op.srcs[1].as_vreg()?;
            unpack(&graph, operand, i, zero).map(|_| (i, operand))
        }).collect();
        let [(first, pack), (second, _), ..] = sites.as_slice() else {
            panic!("expected independent scratch routes");
        };
        let shared = [original.ops[*first].id, original.ops[*second].id];
        original.ops[*second].srcs[1] = Operand::VReg(*pack);
        let (_, outcome, report) = apply_selected(
            original,
            spec.n_nodes,
            spec.batch_size,
            RouteSelection {
                bank: false,
                ordinal: None,
                ordinals: Some(&[]),
                discover: false,
            },
            1,
        )
        .unwrap();
        assert_eq!(outcome.sites, 0);
        assert_eq!(report.candidates.len(), 2);
        assert!(report.candidates.iter().all(|(id, _, _)| !shared.contains(id)));
    }

    #[test]
    fn keeps_a_pack_when_another_op_keeps_it_live() {
        let spec = packet_spec();
        let mut original = raw_program(&spec);
        let graph = SsaGraph::new(&original.ops, &original.vector_group_lanes);
        let zero = original.zero_vreg.unwrap();
        let site = original
            .ops
            .iter()
            .enumerate()
            .rev()
            .find_map(|(i, op)| {
                if op.opcode != Opcode::SelectChoice {
                    return None;
                }
                let operand = op.srcs[1].as_vreg()?;
                unpack(&graph, operand, i, zero).map(|_| operand)
            })
            .unwrap();
        original.ops.last_mut().unwrap().keep_live = Some(vec![site]);
        let (_, outcome) =
            apply(original, spec.n_nodes, spec.batch_size, false, usize::MAX).unwrap();
        assert_eq!(outcome.sites, 3, "{}", outcome.summary);
    }
}
