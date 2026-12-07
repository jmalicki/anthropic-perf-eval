//! CP-SAT selection over the native allocator's checked window palettes.

use cp_sat::builder::{CpModelBuilder, LinearExpr};
use cp_sat::proto::{CpSolverStatus, SatParameters};

use super::{
    allocate_banks, apply, check_child_lease, site_key, BankAllocation, BankPlan, BankSelectionReport, ChildChoice,
    Engine, HashMap, HashSet, PacketChoice, SiteKey, SsaGraph, SsaProgram, TemporaryMemory, ValueFacts, Window, VLEN,
};

/// Issue-work projection at this transform boundary. Later lowering, dependencies and allocation
/// determine runtime. This model does not schedule instructions.
struct Work {
    arithmetic_lanes: i64,
    scalar_alu: i64,
    loads: i64,
    stores: i64,
    flow: i64,
}

impl Work {
    fn count(program: &SsaProgram) -> Self {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let mut work = Self { arithmetic_lanes: 0, scalar_alu: 0, loads: 0, stores: 0, flow: 0 };
        for (op, live) in program.ops.iter().zip(graph.live()) {
            if !live {
                continue;
            }
            match op.engine {
                Engine::Alu => {
                    work.arithmetic_lanes += 1;
                    work.scalar_alu += 1;
                }
                Engine::Valu => work.arithmetic_lanes += VLEN as i64,
                Engine::Load => work.loads += 1,
                Engine::Store => work.stores += 1,
                Engine::Flow => work.flow += 1,
                _ => {}
            }
        }
        work
    }
}

struct Palette {
    cap: usize,
    allocation: BankAllocation,
    // A child is offered only when both windows assigned to its parent pass the extended lease.
    children: Vec<ChildOffer>,
    work: Work,
}

struct ChildOffer {
    site: SiteKey,
    scalar_arm_ops: i64,
    vector_xor: bool,
    shared_route: bool,
    route_start: i64,
    route_end: i64,
}

fn source_order_peak<'a>(offers: impl IntoIterator<Item = &'a ChildOffer>) -> usize {
    let mut events = Vec::new();
    for offer in offers {
        events.push((offer.route_start, VLEN as i64));
        events.push((offer.route_end, -(VLEN as i64)));
    }
    events.sort_unstable();
    let (mut live, mut peak) = (0, 0);
    for (_, delta) in events {
        live += delta;
        peak = peak.max(live);
    }
    peak as usize
}

pub(super) struct Chosen {
    pub allocation: BankAllocation,
    pub report: BankSelectionReport,
}

#[allow(clippy::too_many_arguments)]
pub(super) fn choose(
    program: &SsaProgram,
    graph: &SsaGraph,
    facts: &ValueFacts,
    memory: &TemporaryMemory,
    candidates: &[(PacketChoice, Vec<Window>)],
    limit: Option<usize>,
    requested: Option<&HashSet<SiteKey>>,
    share_sink: bool,
    cap: usize,
    control: BankAllocation,
    seed: &[SiteKey],
    seed_bounded: bool,
    n_nodes: usize,
    batch_size: usize,
    explicit: Option<&[SiteKey]>,
    payloads: &[usize],
    registers: &[usize],
    zero: super::VReg,
) -> Result<Chosen, String> {
    let mut groups = HashMap::new();
    for (&vector, lanes) in &program.vector_group_lanes {
        if vector.is_vector() && lanes.len() == VLEN {
            groups.entry(lanes.clone()).and_modify(|v| *v = None).or_insert(Some(vector));
        }
    }
    let reference: Vec<_> = control.selected.iter().map(|&(i, _)| i).collect();
    let mut palettes = Vec::new();
    // No allocation can use more pairs than there are candidate sites.
    let caps = (1..cap.min(candidates.len())).filter_map(|n| {
        allocate_banks(candidates, graph, limit, requested, share_sink, n).ok().map(|allocation| (n, allocation))
    });
    for (cap, allocation) in caps.chain(std::iter::once((cap, control))) {
        if !allocation.selected.iter().map(|&(i, _)| i).eq(reference.iter().copied()) {
            continue; // Compare equal coverage, including when the plan requests explicit sites.
        }
        let mut seen = HashSet::new();
        let children = allocation
            .selected
            .iter()
            .enumerate()
            .filter_map(|(ordinal, &(site, bank))| {
                let site = &candidates[site].0;
                let child = ChildChoice::find(graph, facts, site, &groups)
                    .or_else(|| ChildChoice::from_packed_fields(graph, facts, site, zero))?;
                let key = site_key(graph, child.select.index)?;
                // Match the order in which native lowering claims a child.
                if !seen.insert(key) {
                    return None;
                }
                check_child_lease(graph, memory, allocation.pairs[bank], &child, site.at).ok()?;
                let removed: HashSet<_> = [child.select.when_false, child.select.when_true]
                    .into_iter()
                    .flat_map(|arm| graph.group_lanes(arm).into_iter().flatten())
                    .collect();
                let shared_route = !payloads.contains(&ordinal) && !registers.contains(&ordinal);
                Some(ChildOffer {
                    site: key,
                    scalar_arm_ops: removed.len() as i64,
                    vector_xor: child.incoming.is_some(),
                    shared_route,
                    route_start: child.select.index as i64,
                    route_end: if shared_route { site.at } else { child.select.index + 1 } as i64,
                })
            })
            .collect();
        let (base, outcome) = apply(
            program.clone(),
            n_nodes,
            batch_size,
            limit,
            explicit,
            share_sink,
            Some(cap),
            &[],
            false,
            payloads,
            registers,
        )?;
        if outcome.sites == allocation.selected.len() {
            palettes.push(Palette { cap, allocation, children, work: Work::count(&base) });
        }
    }
    let control = palettes
        .iter()
        .find(|palette| palette.cap == cap)
        .ok_or("CP-SAT packet bank selection could not materialize its reference palette")?;
    let seed_offers: Vec<_> = control.children.iter().filter(|offer| seed.contains(&offer.site)).collect();
    if seed_offers.len() != seed.len() {
        let missing: Vec<_> =
            seed.iter().filter(|site| !seed_offers.iter().any(|offer| &offer.site == *site)).collect();
        return Err(format!("CP-SAT packet bank resource seed has no legal child lease at {missing:?}"));
    }
    let seed_peak = source_order_peak(seed_offers);
    let envelope = seed_bounded.then_some(seed_peak);
    let (index, mut report) =
        solve(&palettes, seed, envelope, None)?.ok_or("CP-SAT packet bank selection found no legal plan")?;
    let mut portfolio = vec![BankPlan::from(&report)];
    let mut deterministic_time = report.deterministic_time;
    if !seed_bounded {
        // These are strata for the shortlist, not limits on the unrestricted solve.
        // A shortlist of only consecutive best assignments can exhaust its trials on
        // near-identical, high-work routing sets.
        let max_children = palettes.iter().map(|p| p.children.len()).max().unwrap_or_default();
        for count in 0..=max_children {
            if count == report.child_sites.len() {
                continue;
            }
            if let Some((_, candidate)) = solve(&palettes, seed, None, Some(count))? {
                deterministic_time += candidate.deterministic_time;
                portfolio.push(BankPlan::from(&candidate));
            }
        }
        portfolio.sort_by_key(|p| (p.projected_issue_pressure, p.projected_arithmetic_lanes));
    }
    report.deterministic_time = deterministic_time;
    report.seed_reload_cap = cap;
    report.seed_route_scratch_words = seed_peak;
    report.portfolio = portfolio;
    Ok(Chosen { allocation: palettes.swap_remove(index).allocation, report })
}

fn solve(
    palettes: &[Palette],
    seed: &[SiteKey],
    route_scratch: Option<usize>,
    exact_count: Option<usize>,
) -> Result<Option<(usize, BankSelectionReport)>, String> {
    if palettes.is_empty() {
        return Err("CP-SAT packet bank selection found no comparable legal allocator palette".into());
    }
    let mut model = CpModelBuilder::default();
    let mut palettes_on = Vec::new();
    let mut children_on = Vec::new();
    let mut arithmetic = LinearExpr::from(0);
    let mut scalar_alu = LinearExpr::from(0);
    let mut loads = LinearExpr::from(0);
    let mut stores = LinearExpr::from(0);
    let mut flow = LinearExpr::from(0);
    let mut added_children = LinearExpr::from(0);
    let mut seed_retained = LinearExpr::from(0);
    let mut intervals = Vec::new();
    let mut min_lanes = 0;
    let mut max_lanes = 0;
    let mut upper = 0;
    for palette in palettes {
        let on = model.new_bool_var_with_name(format!("reload_cap_{}", palette.cap));
        palettes_on.push(on);
        arithmetic += LinearExpr::from(on) * palette.work.arithmetic_lanes;
        scalar_alu += LinearExpr::from(on) * palette.work.scalar_alu;
        loads += LinearExpr::from(on) * palette.work.loads;
        stores += LinearExpr::from(on) * palette.work.stores;
        flow += LinearExpr::from(on) * palette.work.flow;
        let removable_lanes: i64 = palette.children.iter().map(|offer| offer.scalar_arm_ops).sum();
        min_lanes = min_lanes.min(palette.work.arithmetic_lanes - removable_lanes);
        max_lanes = max_lanes.max(palette.work.arithmetic_lanes + VLEN as i64 * palette.children.len() as i64);
        upper = upper.max(
            palette.work.arithmetic_lanes.max(palette.work.loads).max(palette.work.stores).max(palette.work.flow)
                + 2 * VLEN as i64 * palette.children.len() as i64,
        );
        let mut active = Vec::new();
        for offer in &palette.children {
            let (round, group) = offer.site;
            let child = model.new_bool_var_with_name(format!("cap{}_child_r{round}_g{group}", palette.cap));
            model.add_le(LinearExpr::from(child), LinearExpr::from(on));
            // Replace the scalar XOR arms with one vector XOR. Reuse the earlier
            // address select for the parent, and pay the child's stores and reload.
            arithmetic += LinearExpr::from(child) * (i64::from(offer.vector_xor) * VLEN as i64 - offer.scalar_arm_ops);
            scalar_alu += LinearExpr::from(child) * -offer.scalar_arm_ops;
            loads += LinearExpr::from(child);
            stores += LinearExpr::from(child) * (2 * VLEN as i64);
            flow += LinearExpr::from(child) * -i64::from(offer.shared_route);
            added_children += LinearExpr::from(child);
            if seed.contains(&offer.site) {
                seed_retained += LinearExpr::from(child);
            }
            if route_scratch.is_some() {
                let start = model.new_int_var_with_name(
                    [(offer.route_start, offer.route_start)],
                    format!("cap{}_r{round}_g{group}_route_start", palette.cap),
                );
                intervals.push(model.new_optional_fixed_size_interval_var(
                    start,
                    offer.route_end - offer.route_start,
                    child,
                ));
            }
            active.push(child);
        }
        children_on.push(active);
    }
    model.add_exactly_one(palettes_on.iter().copied());
    if let Some(count) = exact_count {
        model.add_eq(added_children.clone(), count as i64);
    }
    // The optional envelope is a user policy. The unrestricted solve never
    // treats measured seed resource use as a feasibility bound.
    if let Some(route_scratch) = route_scratch {
        model.add_le(added_children, seed.len() as i64);
        if !intervals.is_empty() {
            let demands = vec![VLEN as i64; intervals.len()];
            model.add_cumulative(intervals, demands, route_scratch as i64);
        }
    }
    let pressure = model.new_int_var_with_name([(0, upper)], "projected_issue_pressure");
    let q = LinearExpr::from(pressure);
    let issue = |engine: Engine| engine.slot_limit() as i64;
    model.add_ge(q.clone() * (issue(Engine::Alu) + issue(Engine::Valu) * VLEN as i64), arithmetic.clone());
    model.add_ge(q.clone() * issue(Engine::Alu), scalar_alu);
    model.add_ge(q.clone() * issue(Engine::Load), loads);
    model.add_ge(q.clone() * issue(Engine::Store), stores);
    model.add_ge(q.clone() * issue(Engine::Flow), flow);
    let tie_weight = seed.len() as i64 + 1;
    let arithmetic_var = model.new_int_var_with_name([(min_lanes, max_lanes)], "projected_arithmetic_lanes");
    model.add_eq(arithmetic_var, arithmetic);
    model.minimize((q * (max_lanes - min_lanes + 1) + LinearExpr::from(arithmetic_var)) * tie_weight - seed_retained);
    const DETERMINISTIC_BUDGET: f64 = 1.0;
    const WALL_BACKSTOP: f64 = 30.0;
    let response = model.solve_with_parameters(&SatParameters {
        max_deterministic_time: Some(DETERMINISTIC_BUDGET),
        max_time_in_seconds: Some(WALL_BACKSTOP),
        num_workers: Some(1),
        ..Default::default()
    });
    if response.status() == CpSolverStatus::Infeasible {
        return Ok(None);
    }
    if response.status() != CpSolverStatus::Optimal {
        let stop = if response.wall_time >= 0.999 * WALL_BACKSTOP && response.deterministic_time < DETERMINISTIC_BUDGET
        {
            " at the wall-clock backstop"
        } else {
            ""
        };
        return Err(format!(
            "CP-SAT packet bank selection incomplete{stop} with {:?} after {:.6} deterministic time",
            response.status(),
            response.deterministic_time
        ));
    }
    let index = palettes_on
        .iter()
        .position(|&var| response.solution[var.index() as usize] == 1)
        .ok_or("CP-SAT packet bank selection returned no chosen palette")?;
    let palette = &palettes[index];
    let chosen: Vec<_> = palette
        .children
        .iter()
        .zip(&children_on[index])
        .filter_map(|(offer, &var)| (response.solution[var.index() as usize] == 1).then_some(offer))
        .collect();
    let peak = source_order_peak(chosen.iter().copied());
    let mut children: Vec<_> = chosen.into_iter().map(|offer| offer.site).collect();
    children.sort_unstable();
    let projected = response.solution[pressure.index() as usize];
    let report = BankSelectionReport {
        reload_cap: palette.cap,
        used_reload_windows: palette.allocation.selected.iter().map(|&(_, bank)| bank).collect::<HashSet<_>>().len(),
        child_sites: children,
        palettes: palettes_on.len(),
        child_route_budget: route_scratch.map(|_| seed.len()),
        source_order_route_scratch_words: peak,
        seed_reload_cap: 0,
        seed_route_scratch_words: route_scratch.unwrap_or_default(),
        projected_issue_pressure: projected,
        projected_arithmetic_lanes: response.solution[arithmetic_var.index() as usize],
        deterministic_time: response.deterministic_time,
        portfolio: Vec::new(),
    };
    Ok(Some((index, report)))
}

#[cfg(all(test, feature = "deep-tests"))]
mod tests {
    use super::*;

    fn palette(cap: usize, stores: i64, children: Vec<SiteKey>) -> Palette {
        Palette {
            cap,
            allocation: BankAllocation { pairs: Vec::new(), selected: Vec::new(), eligible: 0 },
            children: children
                .into_iter()
                .map(|site| ChildOffer {
                    site,
                    scalar_arm_ops: 16,
                    vector_xor: true,
                    shared_route: true,
                    route_start: 0,
                    route_end: 2,
                })
                .collect(),
            work: Work { arithmetic_lanes: 620 + cap as i64, scalar_alu: 48, loads: 17, stores, flow: 12 },
        }
    }

    #[test]
    fn chooses_bank_and_child_jointly_until_the_store_row_binds() {
        let seed = [(6, 1)];
        let choice =
            solve(&[palette(1, 2, vec![]), palette(2, 2, vec![(6, 1)])], &seed, Some(VLEN), None).unwrap().unwrap().1;
        assert_eq!(choice.reload_cap, 2);
        assert_eq!(choice.child_sites, vec![(6, 1)]);
        let choice =
            solve(&[palette(1, 2, vec![]), palette(2, 18, vec![(6, 1)])], &seed, Some(VLEN), None).unwrap().unwrap().1;
        assert_eq!(choice.reload_cap, 1);
        assert!(choice.child_sites.is_empty());
    }

    #[test]
    fn rejects_overlapping_route_vectors_above_the_seed_peak() {
        let seed = [(6, 1), (6, 2)];
        let choice = solve(&[palette(1, 2, seed.to_vec())], &seed, Some(VLEN), None).unwrap().unwrap().1;
        assert_eq!(choice.child_sites.len(), 1);
    }

    #[test]
    fn unrestricted_selection_can_exceed_both_seed_resources() {
        let seed = [(6, 1)];
        let mut alternatives = [palette(1, 2, vec![(6, 1), (6, 2)])];
        alternatives[0].work.arithmetic_lanes = 1600;
        let bounded = solve(&alternatives, &seed, Some(VLEN), None).unwrap().unwrap().1;
        let unrestricted = solve(&alternatives, &seed, None, None).unwrap().unwrap().1;
        assert_eq!(bounded.child_sites.len(), 1);
        assert_eq!(unrestricted.child_sites.len(), 2);
        assert_eq!(unrestricted.source_order_route_scratch_words, 2 * VLEN);
        assert!(unrestricted.child_route_budget.is_none());
    }

    #[test]
    fn can_replace_the_seed_route_when_another_palette_costs_less() {
        let seed = [(6, 1)];
        let choice = solve(&[palette(1, 2, vec![(6, 9)]), palette(4, 2, seed.to_vec())], &seed, Some(VLEN), None)
            .unwrap()
            .unwrap()
            .1;
        assert_eq!(choice.reload_cap, 1);
        assert_eq!(choice.child_sites, vec![(6, 9)]);
    }
}
