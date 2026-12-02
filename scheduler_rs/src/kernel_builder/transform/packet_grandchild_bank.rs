//! Lower an exclusive two-predicate tree over four packet lane packs into
//! ordered writes and a single contiguous reload.

use std::collections::{BTreeMap, HashMap, HashSet};

use super::super::{pipeline::passes::transform::TransformOutcome, SsaProgram};
use super::graph::SsaGraph;
use super::memory_bank_select::{checked_windows, fixed_address, select_site, Site, Window};
use super::route_produced_lanes::unpack;
use super::surgery::{Finished, Stamp, Surgery};
use super::temporary_memory::TemporaryMemory;
use super::values::{MemoryLayout, ValueFacts};
use crate::types::{Engine, MemLocation, MemOffset, Opcode, Operand, SsaOp, VReg, VLEN};

fn plain_select(graph: &SsaGraph, facts: &ValueFacts, index: usize) -> Option<Site> {
    let op: &SsaOp = &graph.ops[index];
    if op.keep_live.is_some()
        || op.trace_id.is_some()
        || (op.opcode == Opcode::SelectChoice
            && (op.engine != Engine::Flow
                || !op.needs_subtraction
                || op.delta_vreg.is_some()
                || !op.sub_temp_vreg.is_some_and(|v| v.is_vector())))
    {
        return None;
    }
    select_site(graph, facts, index)
}

#[derive(Clone)]
struct PacketChoice {
    root: Site,
    first: VReg,
    /// Order indexed by (second predicate, first predicate).
    payloads: [Vec<VReg>; 4],
}

impl PacketChoice {
    fn find(graph: &SsaGraph, facts: &ValueFacts, at: usize, zero: VReg) -> Option<Self> {
        let root = plain_select(graph, facts, at)?;
        let branch = |v| {
            let index = graph.def_index(v)?;
            if graph.readers(index) != [at] || graph.is_kept_live(v) {
                return None;
            }
            plain_select(graph, facts, index)
        };
        let f = branch(root.when_false)?;
        let t = branch(root.when_true)?;
        if f.cond != t.cond {
            return None;
        }
        let packs = [f.when_false, f.when_true, t.when_false, t.when_true];
        // Each input pack must be independently removable and backed by the
        // same per-lane packet loads. Derive the record word mapping from SSA.
        let mut seen = HashSet::new();
        let mut packed_lanes = HashSet::new();
        for vector in [root.cond, f.cond] {
            packed_lanes.extend(graph.group_lanes(vector).into_iter().flatten().copied());
        }
        for pack in packs {
            if !seen.insert(pack) || !graph.group_lanes(pack)?.iter().all(|&v| v.is_scalar() && packed_lanes.insert(v))
            {
                return None;
            }
        }
        let payloads = [
            unpack(graph, packs[0], f.index, zero)?,
            unpack(graph, packs[1], f.index, zero)?,
            unpack(graph, packs[2], t.index, zero)?,
            unpack(graph, packs[3], t.index, zero)?,
        ];
        let words = |lane: usize| -> Option<[(VReg, usize); 4]> {
            Some([
                graph.element_of(payloads[0][lane])?,
                graph.element_of(payloads[1][lane])?,
                graph.element_of(payloads[2][lane])?,
                graph.element_of(payloads[3][lane])?,
            ])
        };
        let offsets = words(0)?.map(|(_, i)| i);
        if offsets.into_iter().collect::<HashSet<_>>().len() != 4 {
            return None;
        }
        let mut loads = HashSet::new();
        for lane in 0..VLEN {
            let words = words(lane)?;
            let packet = words[0].0;
            if !loads.insert(packet)
                || words != offsets.map(|offset| (packet, offset))
                || !graph.def_op(packet).is_some_and(|op| op.engine == Engine::Load && op.opcode == Opcode::Vload)
            {
                return None;
            }
        }
        Some(Self { root, first: f.cond, payloads })
    }
}

#[derive(Clone, Copy)]
struct BankPair {
    bank: Window,
    sink: Window,
}

impl BankPair {
    fn disjoint(self, other: Self) -> bool {
        [self.bank, self.sink]
            .into_iter()
            .all(|a| [other.bank, other.sink].into_iter().all(|b| !a.location.may_alias(&b.location)))
    }
}

struct Addresses {
    bank: VReg,
    bank_lanes: VReg,
    sink_lanes: VReg,
}

fn addresses(edit: &mut Surgery, window: Window, at: usize, stamp: &Stamp) -> (VReg, VReg) {
    let start = window.location.word_range().0;
    let (vector, lanes) = edit.fresh_decomposed_vector();
    let first = fixed_address(edit, at, window.base, start, stamp);
    let zero = edit.constant(0, at - 1, stamp);
    for (lane, dest) in lanes.into_iter().enumerate() {
        let offset = if lane == 0 { zero } else { edit.constant(lane as i64, at - 1, stamp) };
        edit.insert_before(
            at,
            SsaOp::new(0, Engine::Alu, Opcode::Add, Some(dest), vec![Operand::VReg(first), Operand::VReg(offset)]),
            stamp,
        );
    }
    (first, vector)
}

fn lower(edit: &mut Surgery, site: PacketChoice, pair: BankPair, shared: &Addresses, child_route: Option<VReg>) {
    let at = site.root.index;
    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
    let mut choose = |cond, when_true| {
        let dest = edit.fresh(true);
        edit.insert_before(
            at,
            SsaOp::new(
                0,
                Engine::Flow,
                Opcode::Vselect,
                Some(dest),
                [cond, when_true, shared.sink_lanes].into_iter().map(Operand::VReg).collect(),
            ),
            &stamp,
        );
        dest
    };
    // The bank receives default FF, TF on the first predicate, FT on the second
    // predicate, and TT only on both. Every other write goes to the lane's sink.
    let first = child_route.unwrap_or_else(|| choose(site.first, shared.bank_lanes));
    let second = choose(site.root.cond, shared.bank_lanes);
    let both = choose(site.root.cond, first);
    write_and_reload(
        edit,
        at,
        &stamp,
        pair,
        shared.bank,
        [shared.bank_lanes, first, second, both],
        site.payloads,
        Some(site.root.dest),
    );
    edit.remove(at);
}

/// Every lane receives a default value first. Later stores overwrite its bank
/// or disappear into its sink. The full-vector load observes the selected words.
fn write_and_reload<const N: usize>(
    edit: &mut Surgery,
    at: usize,
    stamp: &Stamp,
    pair: BankPair,
    bank_pointer: VReg,
    targets: [VReg; N],
    payloads: [Vec<VReg>; N],
    dest: Option<VReg>,
) -> VReg {
    let region = pair.bank.location.region;
    let bank = pair.bank.location.word_range().0;
    let sink = pair.sink.location.word_range().0;
    for (index, (target, data)) in targets.into_iter().zip(payloads).enumerate() {
        for (lane, (target, value)) in edit.vector_lanes(target).into_iter().zip(data).enumerate() {
            let mut store =
                SsaOp::new(0, Engine::Store, Opcode::Store, None, vec![Operand::VReg(target), Operand::VReg(value)]);
            let lane = lane as i64;
            let mut location = MemLocation::word(region, bank + lane);
            if index != 0 {
                location.offset = MemOffset::Pair { first: bank + lane, second: sink + lane };
            }
            store.mem_loc = Some(location);
            edit.insert_before(at, store, stamp);
        }
    }
    let dest = dest.unwrap_or_else(|| edit.fresh(true));
    let mut read = SsaOp::new(0, Engine::Load, Opcode::Vload, Some(dest), vec![Operand::VReg(bank_pointer)]);
    read.mem_loc = Some(pair.bank.location);
    edit.insert_before(at, read, stamp);
    dest
}

struct ChildChoice {
    select: Site,
    incoming: VReg,
    payloads: [Vec<VReg>; 2],
}

impl ChildChoice {
    fn find(
        graph: &SsaGraph,
        facts: &ValueFacts,
        leaf: &PacketChoice,
        groups: &HashMap<Vec<VReg>, Option<VReg>>,
    ) -> Option<Self> {
        let first_bit = graph.def_index(leaf.first)?;
        graph.readers(first_bit).iter().find_map(|&index| {
            let select = plain_select(graph, facts, index)?;
            if index >= leaf.root.index || select.cond != leaf.first || select.when_false == select.when_true {
                return None;
            }
            let unpack_xor = |arm| -> Option<(Vec<VReg>, Vec<VReg>)> {
                if graph.def_index(arm).is_some() || graph.is_kept_live(arm) {
                    return None;
                }
                graph
                    .group_lanes(arm)?
                    .iter()
                    .enumerate()
                    .map(|(lane, &result)| {
                        let packet = graph.element_of(*leaf.payloads[0].get(lane)?)?.0;
                        let def = graph.def_index(result)?;
                        let op = &graph.ops[def];
                        if op.opcode != Opcode::Xor
                            || op.engine != Engine::Alu
                            || op.keep_live.is_some()
                            || op.trace_id.is_some()
                            || graph.is_kept_live(result)
                            || graph.readers(def) != [index]
                        {
                            return None;
                        }
                        let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else {
                            return None;
                        };
                        [(*a, *b), (*b, *a)]
                            .into_iter()
                            .find(|&(value, input)| {
                                value.is_scalar()
                                    && input.is_scalar()
                                    && graph.element_of(value).is_some_and(|(reg, _)| reg == packet)
                                    && graph.element_of(input).is_none_or(|(reg, _)| reg != packet)
                                    && leaf.payloads.iter().all(|arm| arm[lane] != value)
                            })
                            .map(|(word, input)| (word, input))
                    })
                    .collect()
            };
            let (left, input_left) = unpack_xor(select.when_false)?;
            let (right, input_right) = unpack_xor(select.when_true)?;
            if input_left != input_right || left == right {
                return None;
            }
            let incoming = (*groups.get(&input_left)?)?;
            Some(Self { select, incoming, payloads: [left, right] })
        })
    }
}

fn lower_child(edit: &mut Surgery, site: ChildChoice, pair: BankPair, shared: &Addresses) -> VReg {
    let at = site.select.index;
    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
    let routed = edit.fresh(true);
    edit.insert_before(
        at,
        SsaOp::new(
            0,
            Engine::Flow,
            Opcode::Vselect,
            Some(routed),
            [site.select.cond, shared.bank_lanes, shared.sink_lanes].into_iter().map(Operand::VReg).collect(),
        ),
        &stamp,
    );
    let node = write_and_reload(edit, at, &stamp, pair, shared.bank, [shared.bank_lanes, routed], site.payloads, None);
    edit.insert_before(
        at,
        SsaOp::new(
            0,
            Engine::Valu,
            Opcode::Xor,
            Some(site.select.dest),
            vec![Operand::VReg(site.incoming), Operand::VReg(node)],
        ),
        &stamp,
    );
    edit.remove(at);
    routed
}

type SiteKey = (usize, usize);

/// Solver choices recorded with the emitted program so the ordinary fixed route can replay them.
#[derive(Clone, Debug, serde::Serialize)]
pub struct BankSelectionReport {
    pub reload_cap: usize,
    pub used_reload_windows: usize,
    pub child_sites: Vec<(usize, usize)>,
    pub palettes: usize,
    pub child_route_budget: Option<usize>,
    pub source_order_route_scratch_words: usize,
    pub seed_reload_cap: usize,
    pub seed_route_scratch_words: usize,
    pub projected_issue_pressure: i64,
    pub projected_arithmetic_lanes: i64,
    pub deterministic_time: f64,
    pub portfolio: Vec<BankPlan>,
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct BankPlan {
    pub reload_cap: usize,
    pub child_sites: Vec<(usize, usize)>,
    pub projected_issue_pressure: i64,
    pub projected_arithmetic_lanes: i64,
    pub source_order_route_scratch_words: usize,
}

impl From<&BankSelectionReport> for BankPlan {
    fn from(report: &BankSelectionReport) -> Self {
        Self {
            reload_cap: report.reload_cap,
            child_sites: report.child_sites.clone(),
            projected_issue_pressure: report.projected_issue_pressure,
            projected_arithmetic_lanes: report.projected_arithmetic_lanes,
            source_order_route_scratch_words: report.source_order_route_scratch_words,
        }
    }
}

fn site_key(graph: &SsaGraph, index: usize) -> Option<SiteKey> {
    let tag = graph.ops[index].region?;
    Some((tag.round? as usize, tag.group? as usize))
}

struct BankAllocation {
    pairs: Vec<BankPair>,
    selected: Vec<(usize, usize)>, // candidate index, bank pair index
    eligible: usize,
}

fn allocate_banks(
    candidates: &[(PacketChoice, Vec<Window>)],
    graph: &SsaGraph,
    limit: Option<usize>,
    requested: Option<&HashSet<SiteKey>>,
    share_sink: bool,
    max_reload_banks: usize,
) -> Result<BankAllocation, String> {
    let mut pairs = Vec::<BankPair>::new();
    let mut uses = Vec::<usize>::new();
    let mut selected = Vec::new();
    let mut eligible = 0;
    let mut applied = HashSet::new();
    for (candidate, (site, windows)) in candidates.iter().enumerate() {
        let at = site.root.index;
        let available = |window: Window| windows.iter().any(|w| w.location == window.location && w.base == window.base);
        // Cap distinct reload banks so fixed pointer vectors amortize across
        // producer groups. Reused banks still need valid leases at each site.
        if pairs.len() < max_reload_banks {
            // Every reused window still needs an independent lease at this site.
            let common = pairs.first().map(|p| p.sink).filter(|&sink| share_sink && available(sink));
            let shared_pair = common.and_then(|sink| {
                windows
                    .iter()
                    .copied()
                    .find(|w| {
                        w.base == sink.base
                            && pairs.iter().all(|p| {
                                !w.location.may_alias(&p.bank.location) && !w.location.may_alias(&p.sink.location)
                            })
                    })
                    .map(|bank| BankPair { bank, sink })
            });
            let next = shared_pair.or_else(|| {
                windows.iter().enumerate().find_map(|(i, &bank)| {
                    windows[i + 1..]
                        .iter()
                        .copied()
                        .filter(|sink| bank.base == sink.base && !bank.location.may_alias(&sink.location))
                        .map(|sink| BankPair { bank, sink })
                        .find(|&pair| pairs.iter().all(|&previous| pair.disjoint(previous)))
                })
            });
            if let Some(pair) = next {
                pairs.push(pair);
                uses.push(0);
            }
        }
        if let Some(index) =
            (0..pairs.len()).filter(|&i| available(pairs[i].bank) && available(pairs[i].sink)).min_by_key(|&i| uses[i])
        {
            eligible += 1;
            if let Some(requested) = requested {
                // Assign pairs as in the full cover, even when this site's writes are absent.
                // A (round, group) tag identifies a candidate only after its structure and
                // both leases passed the same checks as the ordinary prefix.
                uses[index] += 1;
                if let Some(key) = site_key(graph, at).filter(|key| requested.contains(key)) {
                    if !applied.insert(key) {
                        return Err(format!("ambiguous grandchild bank site {key:?}"));
                    }
                    selected.push((candidate, index));
                }
            } else if limit.is_none_or(|limit| selected.len() < limit) {
                selected.push((candidate, index));
                uses[index] += 1;
            }
        }
    }
    if let Some(requested) = requested {
        if &applied != requested {
            let mut missing: Vec<_> = requested.difference(&applied).copied().collect();
            missing.sort_unstable();
            return Err(format!("no legal grandchild bank site for {missing:?}"));
        }
    }
    Ok(BankAllocation { pairs, selected, eligible })
}

fn check_child_lease(
    graph: &SsaGraph,
    memory: &TemporaryMemory,
    pair: BankPair,
    child: &ChildChoice,
    end: usize,
) -> Result<(), String> {
    let start = child.select.index;
    for window in [pair.bank, pair.sink] {
        if graph.def_index(window.base).is_none_or(|d| d >= start) {
            return Err(format!("packet child {} needs an earlier bank base", child.select.dest.id));
        }
        let lease = memory.lease(window.location, start..end).map_err(|e| e.0)?;
        if graph.ops[lease.overwrite_index].mem_loc != Some(window.location) {
            return Err(format!("packet child {} has no exact covering restore", child.select.dest.id));
        }
    }
    Ok(())
}

fn lower_allocation(
    program: SsaProgram,
    pairs: &[BankPair],
    joint: Vec<(PacketChoice, usize, Option<ChildChoice>)>,
    private_window: Option<Window>,
) -> Result<(Finished, usize), String> {
    let mut private_first = usize::MAX;
    let mut bank_earliest = BTreeMap::<usize, usize>::new();
    let mut sink_earliest = BTreeMap::<(VReg, i64), usize>::new();
    for (site, i, child) in &joint {
        let start = child.as_ref().map_or(site.root.index, |c| c.select.index);
        if let Some(child) = child {
            private_first = private_first.min(child.select.index);
        }
        let bank_start = if private_window.is_some() { site.root.index } else { start };
        bank_earliest.entry(*i).and_modify(|a| *a = (*a).min(bank_start)).or_insert(bank_start);
        let sink = pairs[*i].sink;
        let key = (sink.base, sink.location.word_range().0);
        sink_earliest.entry(key).and_modify(|a| *a = (*a).min(start)).or_insert(start);
    }
    let mut edit = Surgery::new(program)?;
    let mut shared = BTreeMap::new();
    let mut sinks = BTreeMap::new();
    let mut private_addresses = None;
    for (site, i, child) in joint {
        let pair = pairs[i];
        let pointers = shared.entry(i).or_insert_with(|| {
            let at = bank_earliest[&i];
            let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
            let (bank, bank_lanes) = addresses(&mut edit, pair.bank, at, &stamp);
            let key = (pair.sink.base, pair.sink.location.word_range().0);
            let sink_lanes = *sinks.entry(key).or_insert_with(|| {
                let at = sink_earliest[&key];
                let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
                addresses(&mut edit, pair.sink, at, &stamp).1
            });
            Addresses { bank, bank_lanes, sink_lanes }
        });
        let child_route = match (child, private_window) {
            (Some(c), Some(bank)) => {
                let (bank_pointer, bank_lanes) = *private_addresses.get_or_insert_with(|| {
                    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[private_first]) };
                    addresses(&mut edit, bank, private_first, &stamp)
                });
                let addresses = Addresses { bank: bank_pointer, bank_lanes, sink_lanes: pointers.sink_lanes };
                lower_child(&mut edit, c, BankPair { bank, sink: pair.sink }, &addresses);
                None
            }
            (Some(c), None) => Some(lower_child(&mut edit, c, pair, pointers)),
            (None, _) => None,
        };
        lower(&mut edit, site, pair, pointers, child_route);
    }
    Ok((edit.finish_or_refuse()?, shared.len()))
}

#[cfg(feature = "cpsat")]
#[path = "packet_bank_choice.rs"]
mod choice;

/// Apply a prefix or an explicit set of discovered sites with physical lease checks.
/// Keep several disjoint pairs and reuse them in source order so fixed pointer
/// vectors amortize across readers while their memory effects remain ordered.
pub(crate) fn apply(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    limit: Option<usize>,
    explicit: Option<&[(usize, usize)]>,
    share_sink: bool,
    reload_banks: Option<usize>,
    configured_child_sites: &[(usize, usize)],
    dedicated: bool,
    choose_with_cpsat: bool,
    seed_bounded: bool,
) -> Result<(SsaProgram, TransformOutcome, Option<BankSelectionReport>), String> {
    if dedicated && choose_with_cpsat {
        return Err("CP-SAT packet bank selection models shared child routing".into());
    }
    #[cfg(not(feature = "cpsat"))]
    if choose_with_cpsat || seed_bounded {
        return Err("CP-SAT packet bank selection needs the cpsat feature".into());
    }
    let requested: HashSet<_> = explicit.into_iter().flatten().copied().collect();
    let unchanged = |program, summary: String, refused| {
        if !requested.is_empty() || !configured_child_sites.is_empty() || choose_with_cpsat {
            return Err(format!("explicit grandchild bank sites were not applied: {summary}"));
        }
        Ok((program, TransformOutcome { sites: 0, summary, refused }, None))
    };
    if explicit.is_some_and(<[_]>::is_empty) {
        return unchanged(program, "empty grandchild bank selection".into(), None);
    }
    Surgery::check(&program)?;
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let Some(zero) =
        program.zero_vreg.filter(|&v| v.is_scalar() && graph.def_index(v).is_none() && graph.element_of(v).is_none())
    else {
        let reason = "requires an unwritten scalar zero".to_string();
        return unchanged(program, reason.clone(), Some(reason));
    };
    let memory = match TemporaryMemory::analyze_bounded(&program, n_nodes, batch_size) {
        Ok(memory) => memory,
        Err(reason) => return unchanged(program, reason.0.clone(), Some(reason.0)),
    };
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch_size);
    let facts = ValueFacts::compute(&graph, Some(zero), &layout, &[]);
    let mut live = graph.live();
    // A delayed address uses the mirrored definition to prove memory bounds.
    // Its selected implementation may contain a real four-way pointer route
    // whose only current path to the observed outputs is through keep_live.
    let mut saved: Vec<_> = graph
        .ops
        .iter()
        .enumerate()
        .filter(|(i, op)| live[*i] && op.packet_address_alternative)
        .flat_map(|(_, op)| op.keep_live.iter().flatten().filter_map(|v| graph.def_index(*v)))
        .collect();
    while let Some(i) = saved.pop() {
        if !live[i] {
            live[i] = true;
            saved.extend(graph.producers(i));
        }
    }
    let matched: Vec<_> = live
        .into_iter()
        .enumerate()
        .filter_map(|(at, live)| live.then(|| PacketChoice::find(&graph, &facts, at, zero)).flatten())
        .collect();
    let matching = matched.len();
    let mut first_refusal = None;
    let max_reload_banks = reload_banks.unwrap_or(4);
    let candidates: Vec<_> = matched
        .into_iter()
        .map(|site| {
            let windows = checked_windows(&graph, &facts, &memory, &layout, site.root.index)
                .filter_map(|choice| match choice {
                    Ok(window) => Some(window),
                    Err(reason) => {
                        first_refusal.get_or_insert(reason.0);
                        None
                    }
                })
                .collect();
            (site, windows)
        })
        .collect();
    let explicit_keys = explicit.map(|_| &requested);
    let allocation = allocate_banks(&candidates, &graph, limit, explicit_keys, share_sink, max_reload_banks)?;
    #[cfg(feature = "cpsat")]
    let (allocation, selection_report) = if choose_with_cpsat && !allocation.selected.is_empty() {
        let chosen = choice::choose(
            &program,
            &graph,
            &facts,
            &memory,
            &candidates,
            limit,
            explicit_keys,
            share_sink,
            max_reload_banks,
            allocation,
            configured_child_sites,
            seed_bounded,
        )?;
        (chosen.allocation, Some(chosen.report))
    } else {
        (allocation, None)
    };
    #[cfg(not(feature = "cpsat"))]
    let selection_report: Option<BankSelectionReport> = None;
    let child_sites = selection_report.as_ref().map_or(configured_child_sites, |report| report.child_sites.as_slice());
    let BankAllocation { pairs, selected, eligible } = allocation;
    let mut candidates: Vec<_> = candidates.into_iter().map(|(site, _)| Some(site)).collect();
    let sites = selected.len();
    let mut summary = format!("packet grandchild bank: {eligible} legal sites, applying {sites}");
    if let Some(report) = &selection_report {
        summary.push_str(&format!(
            ". CP-SAT OPTIMAL over {} checked palettes in {:.6} deterministic time, reload cap {}, child sites {:?}, projected issue pressure {}",
            report.palettes, report.deterministic_time, report.reload_cap, report.child_sites, report.projected_issue_pressure,
        ));
    }
    if sites == 0 {
        let summary = match first_refusal {
            Some(reason) if eligible == 0 => {
                format!("{summary}; {matching} structural matches; first lease refusal: {reason}")
            }
            _ => format!("{summary}; {matching} structural matches"),
        };
        return unchanged(program, summary, None);
    }
    let mut remaining: HashSet<_> = child_sites.iter().copied().collect();
    let mut groups = HashMap::new();
    if !remaining.is_empty() {
        for (&vector, lanes) in &program.vector_group_lanes {
            if vector.is_vector() && lanes.len() == VLEN {
                groups.entry(lanes.clone()).and_modify(|v| *v = None).or_insert(Some(vector));
            }
        }
    }
    let mut private_window: Option<Window> = None;
    let mut joint = Vec::new();
    for (index, i) in selected {
        let site = candidates[index].take().expect("unique selected packet site");
        let at = site.root.index;
        let pair = pairs[i];
        let child = if remaining.is_empty() {
            None
        } else {
            ChildChoice::find(&graph, &facts, &site, &groups).filter(|c| {
                graph.ops[c.select.index]
                    .region
                    .and_then(|r| Some((r.round? as usize, r.group? as usize)))
                    .is_some_and(|key| remaining.remove(&key))
            })
        };
        if let Some(c) = &child {
            let start = c.select.index;
            let (child_bank, end) = if dedicated {
                let bank = match private_window {
                    Some(bank) => bank,
                    None => {
                        let bank = checked_windows(&graph, &facts, &memory, &layout, start)
                            .filter_map(Result::ok)
                            .find(|w| {
                                w.base == pair.sink.base
                                    && pairs.iter().all(|p| {
                                        !w.location.may_alias(&p.bank.location)
                                            && !w.location.may_alias(&p.sink.location)
                                    })
                            })
                            .ok_or("no dedicated child bank disjoint from grandchild banks and sinks")?;
                        private_window = Some(bank);
                        bank
                    }
                };
                if bank.base != pair.sink.base {
                    return Err("dedicated child bank and sink require the same array base".into());
                }
                (bank, start)
            } else {
                (pair.bank, at)
            };
            check_child_lease(&graph, &memory, BankPair { bank: child_bank, sink: pair.sink }, c, end)?;
        }
        joint.push((site, i, child));
    }
    if !remaining.is_empty() {
        let mut missing: Vec<_> = remaining.into_iter().collect();
        missing.sort_unstable();
        return Err(format!("no matching banked packet children at {missing:?}"));
    }
    let original_count = program.vreg_count;
    let (finished, bank_count) = lower_allocation(program, &pairs, joint, private_window)?;
    match finished {
        Finished::Done(program, report) => Ok((
            program,
            TransformOutcome {
                sites,
                summary: format!(
                    "{summary}; {} bank pairs, {} dead producer operations",
                    bank_count,
                    report.cascaded.len()
                ),
                refused: None,
            },
            selection_report,
        )),
        Finished::Refused(mut program, reason) => {
            program.vreg_count = original_count;
            unchanged(program, reason.clone(), Some(reason))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::super::config::{IndexForm, ProblemSpec, SelectBitSource};
    use super::super::tests::{clone_program, raw_program};
    use super::super::tests_interp::{memory, run};
    use super::*;

    #[test]
    fn shared_sink_preserves_every_bank_and_the_restored_frame() {
        let spec = ProblemSpec {
            rounds: 8,
            forest_height: 7,
            n_nodes: 255,
            packet_groups: 4,
            packet_levels: 3,
            index_form: IndexForm::Mirrored,
            select_bit_source: SelectBitSource::Path,
            ..Default::default()
        };
        let original = raw_program(&spec);
        for (cap, expected_banks) in [(None, 4), (Some(1), 1)] {
            let (edited, report, _) = apply(
                clone_program(&original),
                spec.n_nodes,
                spec.batch_size,
                Some(4),
                None,
                true,
                cap,
                &[],
                false,
                false,
                false,
            )
            .unwrap();
            assert_eq!(report.sites, 4, "{}", report.summary);
            let mut banks = HashSet::new();
            let mut sinks = HashSet::new();
            for op in &edited.ops {
                if let Some(MemLocation { offset: MemOffset::Pair { first, second }, width: 1, .. }) = op.mem_loc {
                    banks.insert(first);
                    sinks.insert(second);
                }
            }
            assert_eq!(banks.len(), expected_banks * VLEN);
            assert_eq!(sinks.len(), VLEN);
            assert!(banks.is_disjoint(&sinks));
            for seed in [1, 7, 12345] {
                let (mut expected, _, _) = memory(&spec, seed);
                let mut got = expected.clone();
                run(&original, &mut expected);
                run(&edited, &mut got);
                assert_eq!(got, expected, "seed {seed}");
            }
        }
    }

    #[test]
    fn matches_exclusive_packet_choices_and_preserves_restored_memory() {
        let spec = ProblemSpec {
            rounds: 8,
            forest_height: 7,
            n_nodes: 255,
            packet_groups: 2,
            packet_levels: 3,
            index_form: IndexForm::Mirrored,
            select_bit_source: SelectBitSource::Path,
            ..Default::default()
        };
        let original = raw_program(&spec);
        let (edited, report, _) = apply(
            clone_program(&original),
            spec.n_nodes,
            spec.batch_size,
            Some(2),
            None,
            false,
            None,
            &[],
            false,
            false,
            false,
        )
        .unwrap();
        assert_eq!(report.sites, 2, "{}", report.summary);
        for seed in [1, 7, 12345] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut got = expected.clone();
            run(&original, &mut expected);
            run(&edited, &mut got);
            assert_eq!(got, expected, "seed {seed}");
        }

        let mut pinned = original;
        let graph = SsaGraph::new(&pinned.ops, &pinned.vector_group_lanes);
        let layout = MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size);
        let facts = ValueFacts::compute(&graph, pinned.zero_vreg, &layout, &[]);
        let root = (0..graph.ops.len())
            .find_map(|i| PacketChoice::find(&graph, &facts, i, pinned.zero_vreg.unwrap()))
            .unwrap()
            .root;
        pinned.ops.last_mut().unwrap().keep_live = Some(vec![root.when_true]);
        let (_, report, _) =
            apply(pinned, spec.n_nodes, spec.batch_size, None, None, false, None, &[], false, false, false).unwrap();
        assert_eq!(report.sites, 1, "{}", report.summary);
    }
}
