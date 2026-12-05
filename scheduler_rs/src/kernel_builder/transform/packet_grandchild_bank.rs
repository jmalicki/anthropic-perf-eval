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

struct PacketChoice {
    root: Site,
    first: VReg,
    /// Order indexed by (second predicate, first predicate).
    payloads: [Vec<VReg>; 4],
    offsets: [usize; 4],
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
        let repeated = offsets.into_iter().collect::<HashSet<_>>().len() < 4;
        if repeated
            && [root.index, f.index, t.index].into_iter().any(|index| {
                let op = &graph.ops[index];
                op.opcode != Opcode::Vselect
                    || op.earliest_issue.is_some()
                    || op.live_out
                    || op.delta_vreg.is_some()
                    || op.sub_temp_vreg.is_some()
                    || op.select_choice_parent.is_some()
                    || op.packet_address_alternative
                    || !op.vselect_only_deps.is_empty()
                    || !op.fma_only_deps.is_empty()
                    || op.keep_live.is_some()
                    || op.trace_id.is_some()
                    || op.vector_const_alternatives.is_some()
                    || op.const_alternatives.is_some()
                    || op.produces_constant.is_some()
                    || op.mem_loc.is_some()
                    || !op.mem_deps.is_empty()
            })
        {
            return None;
        }
        if repeated
            && packs.into_iter().any(|pack| {
                graph.group_lanes(pack).is_none_or(|lanes| {
                    lanes.iter().any(|&lane| {
                        graph.def_op(lane).is_none_or(|op| {
                            op.earliest_issue.is_some()
                                || op.live_out
                                || op.keep_live.is_some()
                                || op.trace_id.is_some()
                                || op.delta_vreg.is_some()
                                || op.sub_temp_vreg.is_some()
                                || op.select_choice_parent.is_some()
                                || op.vector_const_alternatives.is_some()
                                || op.const_alternatives.is_some()
                                || op.produces_constant.is_some()
                                || op.mem_loc.is_some()
                                || !op.mem_deps.is_empty()
                                || op.packet_address_alternative
                                || !op.vselect_only_deps.is_empty()
                                || !op.fma_only_deps.is_empty()
                        })
                    })
                })
            })
        {
            return None;
        }
        if repeated {
            let plan = routing_plan(offsets);
            // Keep both predicate computations on the observed result path.
            // A smaller constant/one-predicate plan needs a separate proof of
            // effect and fault ordering for the removed condition cone.
            if !plan.iter().any(|(mask, _)| matches!(*mask, 10 | 8))
                || !plan.iter().any(|(mask, _)| matches!(*mask, 12 | 8))
            {
                return None;
            }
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
        Some(Self { root, first: f.cond, payloads, offsets })
    }
}

/// Find a shortest causal last-writer plan over the first, second, and joint
/// predicate masks. Mask case order is FF, TF, FT, TT. Equal packet offsets
/// represent equal input words, even when their SSA lane packs are distinct.
fn routing_plan(offsets: [usize; 4]) -> Vec<(u8, usize)> {
    if offsets.into_iter().collect::<HashSet<_>>().len() == 4 {
        return vec![(15, 0), (10, 1), (12, 2), (8, 3)];
    }
    let mut best: Option<((usize, usize), Vec<(u8, usize)>)> = None;
    for default in 0..4 {
        for length in 0..=3 {
            let choices = 12_usize.pow(length);
            for mut code in 0..choices {
                let mut plan = vec![(15, default)];
                for _ in 0..length {
                    let digit = code % 12;
                    code /= 12;
                    plan.push(([10, 12, 8][digit / 4], digit % 4));
                }
                if (0..4).any(|case| {
                    let last = plan.iter().rev().find(|(mask, _)| mask & (1 << case) != 0).unwrap().1;
                    offsets[last] != offsets[case]
                }) {
                    continue;
                }
                let first = plan.iter().any(|(mask, _)| matches!(*mask, 10 | 8));
                let second = plan.iter().any(|(mask, _)| *mask == 12);
                let both = plan.iter().any(|(mask, _)| *mask == 8);
                let cost = (usize::from(first) + usize::from(second) + usize::from(both), plan.len());
                if best.as_ref().is_none_or(|(old, _)| cost < *old) {
                    best = Some((cost, plan));
                }
            }
        }
    }
    best.expect("four-case selector basis is complete").1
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
    let plan = routing_plan(site.offsets);
    let needs_first = plan.iter().any(|(mask, _)| matches!(*mask, 10 | 8));
    let needs_second = plan.iter().any(|(mask, _)| *mask == 12);
    let first = needs_first.then(|| child_route.unwrap_or_else(|| choose(site.first, shared.bank_lanes)));
    let second = needs_second.then(|| choose(site.root.cond, shared.bank_lanes));
    let both = plan.iter().any(|(mask, _)| *mask == 8).then(|| choose(site.root.cond, first.unwrap()));
    let targets: Vec<_> = plan
        .iter()
        .map(|(mask, _)| match mask {
            15 => shared.bank_lanes,
            10 => first.unwrap(),
            12 => second.unwrap(),
            8 => both.unwrap(),
            _ => unreachable!("invalid routing mask"),
        })
        .collect();
    let payloads = plan.iter().map(|(_, field)| site.payloads[*field].clone()).collect::<Vec<_>>();
    write_and_reload(edit, at, &stamp, pair, shared.bank, targets, payloads, Some(site.root.dest));
    edit.remove(at);
}

/// Every lane receives a default value first. Later stores overwrite its bank
/// or disappear into its sink. The full-vector load observes the selected words.
fn write_and_reload(
    edit: &mut Surgery,
    at: usize,
    stamp: &Stamp,
    pair: BankPair,
    bank_pointer: VReg,
    targets: impl IntoIterator<Item = VReg>,
    payloads: impl IntoIterator<Item = Vec<VReg>>,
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
    child_sites: &[(usize, usize)],
    dedicated: bool,
) -> Result<(SsaProgram, TransformOutcome), String> {
    let requested: HashSet<_> = explicit.into_iter().flatten().copied().collect();
    let unchanged = |program, summary: String, refused| {
        if !requested.is_empty() || !child_sites.is_empty() {
            return Err(format!("explicit grandchild bank sites were not applied: {summary}"));
        }
        Ok((program, TransformOutcome { sites: 0, summary, refused }))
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
    let mut pairs = Vec::<BankPair>::new();
    let mut uses = Vec::<usize>::new();
    let mut selected = Vec::new();
    let mut eligible = 0;
    let mut applied = HashSet::new();
    for site in matched {
        let at = site.root.index;
        let windows: Vec<_> = checked_windows(&graph, &facts, &memory, &layout, at)
            .filter_map(|choice| match choice {
                Ok(window) => Some(window),
                Err(reason) => {
                    first_refusal.get_or_insert(reason.0);
                    None
                }
            })
            .collect();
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
            if explicit.is_some() {
                // Assign pairs as in the full cover, even when this site's writes are absent.
                // A (round, group) tag identifies a candidate only after its structure and
                // both leases passed the same checks as the ordinary prefix.
                uses[index] += 1;
                if let Some(key) = graph.ops[at]
                    .region
                    .and_then(|tag| Some((tag.round? as usize, tag.group? as usize)))
                    .filter(|key| requested.contains(key))
                {
                    if !applied.insert(key) {
                        return Err(format!("ambiguous grandchild bank site {key:?}"));
                    }
                    selected.push((site, index));
                }
            } else if limit.is_none_or(|limit| selected.len() < limit) {
                selected.push((site, index));
                uses[index] += 1;
            }
        }
    }
    if applied != requested {
        let mut missing: Vec<_> = requested.difference(&applied).copied().collect();
        missing.sort_unstable();
        return Err(format!("no legal grandchild bank site for {missing:?}"));
    }
    let sites = selected.len();
    let summary = format!("packet grandchild bank: {eligible} legal sites, applying {sites}");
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
    let has_repeated_fields =
        selected.iter().any(|(site, _)| site.offsets.into_iter().collect::<HashSet<_>>().len() < 4);
    let mut private_first = usize::MAX;
    let mut joint = Vec::new();
    let mut bank_earliest = BTreeMap::<usize, usize>::new();
    let mut sink_earliest = BTreeMap::<(VReg, i64), usize>::new();
    for (site, i) in selected {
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
                private_first = private_first.min(start);
                (bank, start)
            } else {
                (pair.bank, at)
            };
            for window in [child_bank, pair.sink] {
                if graph.def_index(window.base).is_none_or(|d| d >= start) {
                    return Err(format!("packet child {} needs an earlier bank base", c.select.dest.id));
                }
                let lease = memory.lease(window.location, start..end).map_err(|e| e.0)?;
                if graph.ops[lease.overwrite_index].mem_loc != Some(window.location) {
                    return Err(format!("packet child {} has no exact covering restore", c.select.dest.id));
                }
            }
        }
        let start = child.as_ref().map_or(at, |c| c.select.index);
        let bank_start = if dedicated { at } else { start };
        bank_earliest.entry(i).and_modify(|a| *a = (*a).min(bank_start)).or_insert(bank_start);
        let sink = (pair.sink.base, pair.sink.location.word_range().0);
        sink_earliest.entry(sink).and_modify(|a| *a = (*a).min(start)).or_insert(start);
        joint.push((site, i, child));
    }
    if !remaining.is_empty() {
        let mut missing: Vec<_> = remaining.into_iter().collect();
        missing.sort_unstable();
        return Err(format!("no matching banked packet children at {missing:?}"));
    }
    let original_count = program.vreg_count;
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
    let finished = if has_repeated_fields { edit.finish_preserving_faults()? } else { edit.finish_or_refuse()? };
    match finished {
        Finished::Done(program, report) => Ok((
            program,
            TransformOutcome {
                sites,
                summary: format!(
                    "{summary}; {} bank pairs, {} dead producer operations",
                    shared.len(),
                    report.cascaded.len()
                ),
                refused: None,
            },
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
    fn every_repeated_field_table_has_a_correct_last_writer_plan() {
        for a in 0..4 {
            for b in 0..4 {
                for c in 0..4 {
                    for d in 0..4 {
                        let fields = [a, b, c, d];
                        let plan = routing_plan(fields);
                        assert_eq!(plan[0].0, 15);
                        for case in 0..4 {
                            let selected = plan.iter().rev().find(|(mask, _)| mask & (1 << case) != 0).unwrap().1;
                            assert_eq!(fields[selected], fields[case], "{fields:?} {plan:?}");
                        }
                        assert!(plan.len() <= 4);
                    }
                }
            }
        }
        let ternary = routing_plan([0, 1, 2, 2]);
        assert_eq!(ternary.len(), 3);
        let masks: HashSet<_> = ternary.iter().map(|(mask, _)| *mask).collect();
        assert_eq!(masks, HashSet::from([15, 10, 12]));
    }

    #[test]
    fn repeated_packet_field_uses_three_writes_and_preserves_frame() {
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
        let mut full = raw_program(&spec);
        let mut repeated = clone_program(&full);
        let (changes, selects) = {
            let graph = SsaGraph::new(&repeated.ops, &repeated.vector_group_lanes);
            let facts = ValueFacts::compute(
                &graph,
                repeated.zero_vreg,
                &MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size),
                &[],
            );
            let site = (0..graph.ops.len())
                .find_map(|i| PacketChoice::find(&graph, &facts, i, repeated.zero_vreg.unwrap()))
                .unwrap();
            let inner_index = graph.def_index(site.root.when_true).unwrap();
            let inner = plain_select(&graph, &facts, inner_index).unwrap();
            let changes = graph
                .group_lanes(inner.when_true)
                .unwrap()
                .iter()
                .enumerate()
                .map(|(lane, &v)| (graph.def_index(v).unwrap(), site.payloads[3][lane], site.payloads[2][lane]))
                .collect::<Vec<_>>();
            let other = graph.def_index(site.root.when_false).unwrap();
            (changes, [site.root.index, inner_index, other])
        };
        let original_root = full.ops[selects[0]].clone();
        for program in [&mut full, &mut repeated] {
            for index in selects {
                let op = &mut program.ops[index];
                op.opcode = Opcode::Vselect;
                op.engine = Engine::Flow;
                op.needs_subtraction = false;
                op.sub_temp_vreg = None;
                op.delta_vreg = None;
            }
        }
        let copy_index = changes[0].0;
        for (index, old, new) in changes {
            let op = &mut repeated.ops[index];
            let source = op.srcs.iter_mut().find(|v| **v == Operand::VReg(old)).unwrap();
            *source = Operand::VReg(new);
        }
        let mut unsafe_metadata = clone_program(&repeated);
        unsafe_metadata.ops[selects[0]].earliest_issue = Some(1);
        let graph = SsaGraph::new(&unsafe_metadata.ops, &unsafe_metadata.vector_group_lanes);
        let facts = ValueFacts::compute(
            &graph,
            unsafe_metadata.zero_vreg,
            &MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size),
            &[],
        );
        assert!(PacketChoice::find(&graph, &facts, selects[0], unsafe_metadata.zero_vreg.unwrap()).is_none());
        for live_out in [false, true] {
            let mut protected_copy = clone_program(&repeated);
            protected_copy.ops[copy_index].live_out = live_out;
            protected_copy.ops[copy_index].earliest_issue = (!live_out).then_some(100);
            let graph = SsaGraph::new(&protected_copy.ops, &protected_copy.vector_group_lanes);
            let facts = ValueFacts::compute(
                &graph,
                protected_copy.zero_vreg,
                &MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size),
                &[],
            );
            assert!(PacketChoice::find(&graph, &facts, selects[0], protected_copy.zero_vreg.unwrap()).is_none());
        }
        if original_root.opcode == Opcode::SelectChoice {
            let mut choice = clone_program(&repeated);
            choice.ops[selects[0]] = original_root;
            let graph = SsaGraph::new(&choice.ops, &choice.vector_group_lanes);
            let facts = ValueFacts::compute(
                &graph,
                choice.zero_vreg,
                &MemoryLayout::problem_with_tree(spec.n_nodes, spec.batch_size),
                &[],
            );
            assert!(PacketChoice::find(&graph, &facts, selects[0], choice.zero_vreg.unwrap()).is_none());
        }
        let (four, _) =
            apply(clone_program(&full), spec.n_nodes, spec.batch_size, Some(1), None, false, None, &[], false).unwrap();
        let (three, report) =
            apply(clone_program(&repeated), spec.n_nodes, spec.batch_size, Some(1), None, false, None, &[], false)
                .unwrap();
        assert_eq!(report.sites, 1, "{}", report.summary);
        let count = |program: &SsaProgram, engine| program.ops.iter().filter(|op| op.engine == engine).count();
        assert_eq!(count(&four, Engine::Store), count(&three, Engine::Store) + VLEN);
        assert_eq!(count(&four, Engine::Flow), count(&three, Engine::Flow) + 1);
        for seed in [1, 7, 12345] {
            let (mut expected, _, _) = memory(&spec, seed);
            let mut got = expected.clone();
            run(&repeated, &mut expected);
            run(&three, &mut got);
            assert_eq!(got, expected, "seed {seed}");
        }
    }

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
            let (edited, report) =
                apply(clone_program(&original), spec.n_nodes, spec.batch_size, Some(4), None, true, cap, &[], false)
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
        let (edited, report) =
            apply(clone_program(&original), spec.n_nodes, spec.batch_size, Some(2), None, false, None, &[], false)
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
        let (_, report) = apply(pinned, spec.n_nodes, spec.batch_size, None, None, false, None, &[], false).unwrap();
        assert_eq!(report.sites, 1, "{}", report.summary);
    }
}
