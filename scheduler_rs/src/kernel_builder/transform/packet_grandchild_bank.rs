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
    at: usize,
    dest: VReg,
    second: VReg,
    removed: Vec<usize>,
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
        let packet = Self { at, dest: root.dest, second: root.cond, first: f.cond, removed: vec![at], payloads };
        packet.check_records(graph)?;
        Some(packet)
    }

    /// Eight scalar muxes can assemble the same pointer used by scalar gathers
    /// and a vector arithmetic consumer. The reload defines the existing group
    /// directly, preserving both uses of the same lanes.
    fn find_scalar(graph: &SsaGraph, groups: &HashMap<VReg, Vec<VReg>>, dest: VReg, lanes: &[VReg]) -> Option<Self> {
        if graph.def_index(dest).is_some() || graph.is_kept_live(dest) || !dest.is_vector() || lanes.len() != VLEN {
            return None;
        }
        let select = |value| {
            let index = graph.def_index(value)?;
            let op = &graph.ops[index];
            let [Operand::VReg(cond), Operand::VReg(t), Operand::VReg(f)] = op.srcs.as_slice() else {
                return None;
            };
            (value.is_scalar()
                && op.engine == Engine::Flow
                && op.opcode == Opcode::Select
                && [cond, t, f].iter().all(|v| v.is_scalar())
                && op.trace_id.is_none()
                && op.keep_live.is_none()
                && op.mem_loc.is_none()
                && op.mem_deps.is_empty()
                && !op.live_out
                && op.earliest_issue.is_none())
            .then_some((index, *cond, *t, *f))
        };
        let mut removed = Vec::new();
        let mut payloads = std::array::from_fn(|_| Vec::new());
        let mut predicates = None;
        let mut has_sub = false;
        for (lane, &result) in lanes.iter().enumerate() {
            let (root, second, high, low) = select(result)?;
            let (f, first, tf, ff) = select(low)?;
            let (t, high_first, tt, ft) = select(high)?;
            if first != high_first
                || graph.readers(f) != [root]
                || graph.readers(t) != [root]
                || graph.is_kept_live(low)
                || graph.is_kept_live(high)
                || removed.contains(&root)
            {
                return None;
            }
            let (first, first_lane) = graph.element_of(first)?;
            let (second, second_lane) = graph.element_of(second)?;
            if first_lane != lane
                || second_lane != lane
                || *predicates.get_or_insert((first, second)) != (first, second)
            {
                return None;
            }
            let mut has_load = false;
            for &reader in graph.readers(root) {
                let op = &graph.ops[reader];
                has_load |= matches!(op.opcode, Opcode::Load | Opcode::Vload)
                    && op.engine == Engine::Load
                    && op.srcs.first() == Some(&Operand::VReg(result));
                has_sub |=
                    op.engine == Engine::Valu && op.opcode == Opcode::Sub && op.srcs.contains(&Operand::VReg(dest));
            }
            if !has_load {
                return None;
            }
            removed.push(root);
            for (arm, word) in payloads.iter_mut().zip([ff, tf, ft, tt]) {
                arm.push(word);
            }
        }
        let at = *removed.iter().max()?;
        if !has_sub
            || removed.iter().any(|&i| graph.readers(i).iter().any(|&reader| reader <= at))
            || groups.iter().any(|(&group, words)| group != dest && words.iter().any(|v| lanes.contains(v)))
        {
            return None;
        }
        let (first, second) = predicates?;
        let packet = Self { at, dest, first, second, removed, payloads };
        packet.check_records(graph)?;
        Some(packet)
    }

    fn check_records(&self, graph: &SsaGraph) -> Option<()> {
        let payloads = &self.payloads;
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
        Some(())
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
    sink: VReg,
    sink_lanes: VReg,
}

enum ChildRoute {
    Shared(VReg),
    Exchanged(VReg),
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

/// A scalar field can share scratch with a later packet load. A new
/// consumer after that load needs a private value captured beforehand.
struct PacketCaptures {
    overwrites: HashMap<VReg, usize>,
    saved: HashMap<VReg, VReg>,
    zero: VReg,
}

impl PacketCaptures {
    fn new(graph: &SsaGraph, zero: VReg) -> Result<Self, String> {
        use super::super::packet_select::{selections, PacketSelect};
        let mut overwrites = HashMap::new();
        for op in selections(graph.ops) {
            let select = PacketSelect::parse(op)?;
            for (i, &packet) in select.packets.iter().enumerate() {
                let lanes = graph.group_lanes(packet).ok_or("packet without lane aliases")?;
                for (j, &field) in lanes.iter().enumerate() {
                    if let Some(next) = select.overwriter(i, j) {
                        let kill = graph.def_index(select.packets[next]).ok_or("missing packet load")?;
                        overwrites.insert(field, kill);
                    }
                }
            }
        }
        let mut saved = HashMap::new();
        for (i, op) in graph.ops.iter().enumerate() {
            if let (Engine::Alu, Opcode::Add, Some(dest), [Operand::VReg(a), Operand::VReg(b)]) =
                (op.engine, op.opcode, op.dest, op.srcs.as_slice())
            {
                let field = if *a == zero {
                    *b
                } else if *b == zero {
                    *a
                } else {
                    continue;
                };
                if dest.is_scalar() && !graph.is_redefined(dest) && overwrites.get(&field).is_some_and(|&kill| i < kill)
                {
                    saved.entry(field).or_insert(dest);
                }
            }
        }
        Ok(Self { overwrites, saved, zero })
    }

    fn preserve<const N: usize>(&mut self, edit: &mut Surgery, at: usize, payloads: &mut [Vec<VReg>; N]) {
        for value in payloads.iter_mut().flatten() {
            let Some(&kill) = self.overwrites.get(value) else { continue };
            if at <= kill {
                continue;
            }
            *value = *self.saved.entry(*value).or_insert_with(|| {
                let dest = edit.fresh(false);
                let stamp = Stamp::of(&edit.ops()[kill]);
                edit.insert_before(
                    kill,
                    SsaOp::new(
                        0,
                        Engine::Alu,
                        Opcode::Add,
                        Some(dest),
                        vec![Operand::VReg(*value), Operand::VReg(self.zero)],
                    ),
                    &stamp,
                );
                dest
            });
        }
    }
}

/// Defining these lanes with FLOW selects allows the allocator to group their
/// destinations without first copying four packet fields to contiguous vectors.
fn select_payload_pair(
    edit: &mut Surgery,
    site: &PacketChoice,
    stamp: &Stamp,
    predicates: &[VReg],
    dests: &[VReg],
    pair: usize,
) {
    for (lane, (&pred, &dest)) in predicates.iter().zip(dests).enumerate() {
        let f = site.payloads[2 * pair][lane];
        let t = site.payloads[2 * pair + 1][lane];
        edit.insert_before(
            site.at,
            SsaOp::new(
                0,
                Engine::Flow,
                Opcode::Select,
                Some(dest),
                [pred, t, f].into_iter().map(Operand::VReg).collect(),
            ),
            stamp,
        );
    }
}

fn lower_register_select(edit: &mut Surgery, site: PacketChoice) {
    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[site.at]) };
    let predicates = edit.vector_lanes(site.first);
    let packs: [VReg; 2] = std::array::from_fn(|pair| {
        let (vector, lanes) = edit.fresh_decomposed_vector();
        select_payload_pair(edit, &site, &stamp, &predicates, &lanes, pair);
        vector
    });
    edit.insert_before(
        site.at,
        SsaOp::new(
            0,
            Engine::Flow,
            Opcode::Vselect,
            Some(site.dest),
            [site.second, packs[1], packs[0]].into_iter().map(Operand::VReg).collect(),
        ),
        &stamp,
    );
    for index in site.removed {
        edit.remove(index);
    }
}

fn lower(
    edit: &mut Surgery,
    mut site: PacketChoice,
    pair: BankPair,
    shared: &Addresses,
    child_route: Option<ChildRoute>,
    select_payload: bool,
) {
    let at = site.at;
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
    if select_payload {
        let second = choose(site.second, shared.bank_lanes);
        let predicates = edit.vector_lanes(site.first);
        let payloads = std::array::from_fn(|pair| {
            let lanes: Vec<_> = (0..VLEN).map(|_| edit.fresh(false)).collect();
            select_payload_pair(edit, &site, &stamp, &predicates, &lanes, pair);
            lanes
        });
        write_and_reload(
            edit,
            at,
            &stamp,
            pair,
            shared.bank,
            [shared.bank_lanes, second],
            payloads,
            Some(site.dest),
            None,
        );
        for index in site.removed {
            edit.remove(index);
        }
        return;
    }
    // The bank receives default FF, TF on the first predicate, FT on the second
    // predicate, and TT only on both. Every other write goes to the lane's sink.
    let (first, predicates) = match child_route {
        Some(ChildRoute::Exchanged(route)) => {
            // In this route false writes to the descendant bank. Swap each
            // first-bit pair so the last writer still carries F,F / T,F / F,T / T,T.
            site.payloads.swap(0, 1);
            site.payloads.swap(2, 3);
            // The ordinary late bank matcher assumes true routes to home.
            (route, None)
        }
        Some(ChildRoute::Shared(route)) => (route, Some((site.first, site.second))),
        None => (choose(site.first, shared.bank_lanes), Some((site.first, site.second))),
    };
    let second = choose(site.second, shared.bank_lanes);
    let both = choose(site.second, first);
    write_and_reload(
        edit,
        at,
        &stamp,
        pair,
        shared.bank,
        [shared.bank_lanes, first, second, both],
        site.payloads,
        Some(site.dest),
        predicates,
    );
    for index in site.removed {
        edit.remove(index);
    }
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
    predicates: Option<(VReg, VReg)>,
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
    read.packet_bank_predicates = predicates;
    edit.insert_before(at, read, stamp);
    dest
}

struct ChildChoice {
    select: Site,
    incoming: Option<VReg>,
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
            if index >= leaf.at || select.cond != leaf.first || select.when_false == select.when_true {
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
            Some(Self { select, incoming: Some(incoming), payloads: [left, right] })
        })
    }

    /// In canonical SSA the two packet columns may still feed the select directly.
    /// Replacing that select with a reload preserves every use of the selected value.
    fn from_packed_fields(graph: &SsaGraph, facts: &ValueFacts, leaf: &PacketChoice, zero: VReg) -> Option<Self> {
        let predicate = graph.def_index(leaf.first)?;
        graph.readers(predicate).iter().find_map(|&at| {
            let select = plain_select(graph, facts, at)?;
            let op = &graph.ops[at];
            if at >= leaf.at
                || select.cond != leaf.first
                || select.when_true == select.when_false
                || op.live_out
                || op.earliest_issue.is_some()
                || !op.mem_deps.is_empty()
                || op.select_choice_parent.is_some()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
            {
                return None;
            }
            let left = unpack(graph, select.when_false, at, zero)?;
            let right = unpack(graph, select.when_true, at, zero)?;
            for (lane, (&false_word, &true_word)) in left.iter().zip(&right).enumerate() {
                let packet = graph.element_of(leaf.payloads[0][lane])?.0;
                if false_word == true_word
                    || graph.element_of(false_word)?.0 != packet
                    || graph.element_of(true_word)?.0 != packet
                    || leaf.payloads.iter().any(|arm| arm[lane] == false_word || arm[lane] == true_word)
                {
                    return None;
                }
            }
            Some(Self { select, incoming: None, payloads: [left, right] })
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
    let reload_dest = site.incoming.is_none().then_some(site.select.dest);
    let node = write_and_reload(
        edit,
        at,
        &stamp,
        pair,
        shared.bank,
        [shared.bank_lanes, routed],
        site.payloads,
        reload_dest,
        None,
    );
    if let Some(incoming) = site.incoming {
        edit.insert_before(
            at,
            SsaOp::new(
                0,
                Engine::Valu,
                Opcode::Xor,
                Some(site.select.dest),
                vec![Operand::VReg(incoming), Operand::VReg(node)],
            ),
            &stamp,
        );
    }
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
        let at = site.at;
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
    child_sites: &[(usize, usize)],
    dedicated: bool,
    payload_select_groups: &[usize],
    register_select_groups: &[usize],
) -> Result<(SsaProgram, TransformOutcome), String> {
    apply_with_choice(
        program,
        n_nodes,
        batch_size,
        limit,
        explicit,
        share_sink,
        reload_banks,
        child_sites,
        dedicated,
        &[],
        payload_select_groups,
        register_select_groups,
        false,
        false,
    )
    .map(|(program, outcome, _)| (program, outcome))
}

pub(crate) fn apply_with_choice(
    program: SsaProgram,
    n_nodes: usize,
    batch_size: usize,
    limit: Option<usize>,
    explicit: Option<&[(usize, usize)]>,
    share_sink: bool,
    reload_banks: Option<usize>,
    configured_child_sites: &[(usize, usize)],
    dedicated: bool,
    exchanged_sites: &[(usize, usize)],
    payload_select_groups: &[usize],
    register_select_groups: &[usize],
    choose_with_cpsat: bool,
    seed_bounded: bool,
) -> Result<(SsaProgram, TransformOutcome, Option<BankSelectionReport>), String> {
    let exchanged: HashSet<_> = exchanged_sites.iter().copied().collect();
    if exchanged.len() != exchanged_sites.len() || exchanged.iter().any(|key| !configured_child_sites.contains(key)) {
        return Err("exchanged child banks require distinct selected child sites".into());
    }
    if !exchanged.is_empty()
        && (choose_with_cpsat
            || seed_bounded
            || !payload_select_groups.is_empty()
            || !register_select_groups.is_empty())
    {
        return Err("exchanged child banks require fixed ordinary store routing".into());
    }
    if dedicated && choose_with_cpsat {
        return Err("CP-SAT packet bank selection models shared child routing".into());
    }
    #[cfg(not(feature = "cpsat"))]
    if choose_with_cpsat || seed_bounded {
        return Err("CP-SAT packet bank selection needs the cpsat feature".into());
    }
    let routes: HashSet<_> = payload_select_groups.iter().chain(register_select_groups).copied().collect();
    if routes.len() != payload_select_groups.len() + register_select_groups.len() {
        return Err("packet payload routes must use distinct site ordinals".into());
    }
    let requested: HashSet<_> = explicit.into_iter().flatten().copied().collect();
    let unchanged = |program, summary: String, refused| {
        if !requested.is_empty() || !configured_child_sites.is_empty() || !routes.is_empty() || choose_with_cpsat {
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
    let mut matched: Vec<_> = live
        .into_iter()
        .enumerate()
        .filter_map(|(at, live)| live.then(|| PacketChoice::find(&graph, &facts, at, zero)).flatten())
        .collect();
    matched.extend(
        program
            .vector_group_lanes
            .iter()
            .filter_map(|(&dest, lanes)| PacketChoice::find_scalar(&graph, &program.vector_group_lanes, dest, lanes)),
    );
    matched.sort_by_key(|site| site.at);
    let matching = matched.len();
    let mut first_refusal = None;
    let max_reload_banks = reload_banks.unwrap_or(4);
    let candidates: Vec<_> = matched
        .into_iter()
        .map(|site| {
            let windows = checked_windows(&graph, &facts, &memory, &layout, site.at)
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
            n_nodes,
            batch_size,
            explicit,
            payload_select_groups,
            register_select_groups,
            zero,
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
    if routes.iter().any(|&ordinal| ordinal >= sites) {
        return Err(format!("payload route ordinal outside the {sites} selected packet bank sites"));
    }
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
    let mut private_first = usize::MAX;
    let mut joint = Vec::new();
    let mut bank_earliest = BTreeMap::<usize, usize>::new();
    let mut sink_earliest = BTreeMap::<(VReg, i64), usize>::new();
    for (index, i) in selected {
        let site = candidates[index].take().expect("unique selected packet site");
        let at = site.at;
        let pair = pairs[i];
        let child = if remaining.is_empty() {
            None
        } else {
            ChildChoice::find(&graph, &facts, &site, &groups)
                .or_else(|| ChildChoice::from_packed_fields(&graph, &facts, &site, zero))
                .filter(|c| {
                    graph.ops[c.select.index]
                        .region
                        .and_then(|r| Some((r.round? as usize, r.group? as usize)))
                        .is_some_and(|key| remaining.remove(&key))
                })
        };
        let exchange = child.as_ref().is_some_and(|c| {
            graph.ops[c.select.index]
                .region
                .and_then(|r| Some((r.round? as usize, r.group? as usize)))
                .is_some_and(|key| exchanged.contains(&key))
        });
        let private = dedicated && !exchange;
        if let Some(c) = &child {
            let start = c.select.index;
            let (child_bank, end) = if private {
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
        let bank_start = if private { at } else { start };
        bank_earliest.entry(i).and_modify(|a| *a = (*a).min(bank_start)).or_insert(bank_start);
        let sink = (pair.sink.base, pair.sink.location.word_range().0);
        sink_earliest.entry(sink).and_modify(|a| *a = (*a).min(start)).or_insert(start);
        joint.push((site, i, child, private, exchange));
    }
    if !remaining.is_empty() {
        let mut missing: Vec<_> = remaining.into_iter().collect();
        missing.sort_unstable();
        return Err(format!("no matching banked packet children at {missing:?}"));
    }
    let mut captures = PacketCaptures::new(&graph, zero)?;
    let original_count = program.vreg_count;
    let mut edit = Surgery::new(program)?;
    let mut shared = BTreeMap::new();
    let mut sinks = BTreeMap::new();
    let mut private_addresses = None;
    for (ordinal, (mut site, i, mut child, private, exchange)) in joint.into_iter().enumerate() {
        captures.preserve(&mut edit, site.at, &mut site.payloads);
        if let Some(c) = &mut child {
            captures.preserve(&mut edit, c.select.index, &mut c.payloads);
        }
        let pair = pairs[i];
        let pointers = shared.entry(i).or_insert_with(|| {
            let at = bank_earliest[&i];
            let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
            let (bank, bank_lanes) = addresses(&mut edit, pair.bank, at, &stamp);
            let key = (pair.sink.base, pair.sink.location.word_range().0);
            let (sink, sink_lanes) = *sinks.entry(key).or_insert_with(|| {
                let at = sink_earliest[&key];
                let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[at]) };
                addresses(&mut edit, pair.sink, at, &stamp)
            });
            Addresses { bank, bank_lanes, sink, sink_lanes }
        });
        let child_route = match (child, private_window.filter(|_| private)) {
            (Some(c), Some(bank)) => {
                let (bank_pointer, bank_lanes) = *private_addresses.get_or_insert_with(|| {
                    let stamp = Stamp { symmetry_hint: None, ..Stamp::of(&edit.ops()[private_first]) };
                    addresses(&mut edit, bank, private_first, &stamp)
                });
                let addresses =
                    Addresses { bank: bank_pointer, bank_lanes, sink: pointers.sink, sink_lanes: pointers.sink_lanes };
                lower_child(&mut edit, c, BankPair { bank, sink: pair.sink }, &addresses);
                None
            }
            (Some(c), None) if exchange => {
                let reversed = BankPair { bank: pair.sink, sink: pair.bank };
                let addresses = Addresses {
                    bank: pointers.sink,
                    bank_lanes: pointers.sink_lanes,
                    sink: pointers.bank,
                    sink_lanes: pointers.bank_lanes,
                };
                Some(ChildRoute::Exchanged(lower_child(&mut edit, c, reversed, &addresses)))
            }
            (Some(c), None) => Some(ChildRoute::Shared(lower_child(&mut edit, c, pair, pointers))),
            (None, _) => None,
        };
        if register_select_groups.contains(&ordinal) {
            lower_register_select(&mut edit, site);
        } else {
            lower(&mut edit, site, pair, pointers, child_route, payload_select_groups.contains(&ordinal));
        }
    }
    match edit.finish_or_refuse()? {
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
    fn bank_reads_save_only_fields_overwritten_before_the_new_use() {
        use crate::kernel_builder::SsaEmitContext;
        for tail in [false, true] {
            let mut e = SsaEmitContext::new();
            let zero = e.reserve_zero_vreg();
            let address = e.emit_const_choice(64);
            let predicate = e.emit_vbroadcast(zero);
            let first = e.emit_vload(address);
            let fields = e.decompose_vector(first);
            let vulnerable = if tail { 0 } else { 6 };
            let survivor = if tail { 7 } else { 0 };
            let existing = e.emit_alu(Opcode::Add, fields[vulnerable], zero);
            let mut packets = [first, e.emit_vload(address), e.emit_vload(address), e.emit_vload(address)];
            for &packet in &packets[1..] {
                e.decompose_vector(packet);
            }
            let kill = e.vreg_def[&packets[1]];
            if tail {
                packets.reverse();
            }
            e.emit_demanded_packet_select(predicate, packets, 0, tail);
            let program = SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            };
            let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
            let mut captures = PacketCaptures::new(&graph, zero).unwrap();
            let mut edit = Surgery::new(program).unwrap();
            let field = fields[vulnerable];
            let other = fields[vulnerable + 1];
            let live = fields[survivor];
            let mut payloads = [vec![field, other, live, other]];
            captures.preserve(&mut edit, kill, &mut payloads);
            assert_eq!(payloads[0], [field, other, live, other]);
            captures.preserve(&mut edit, kill + 1, &mut payloads);
            assert_eq!(payloads[0][0], existing);
            assert_eq!(payloads[0][2], live);
            assert_ne!(payloads[0][1], other);
            assert_eq!(payloads[0][1], payloads[0][3]);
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
            let (edited, report) = apply(
                clone_program(&original),
                spec.n_nodes,
                spec.batch_size,
                Some(4),
                None,
                true,
                cap,
                &[],
                false,
                &[],
                &[],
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
        let (edited, report) = apply(
            clone_program(&original),
            spec.n_nodes,
            spec.batch_size,
            Some(2),
            None,
            false,
            None,
            &[],
            false,
            &[],
            &[],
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
        let site = (0..graph.ops.len())
            .find_map(|i| PacketChoice::find(&graph, &facts, i, pinned.zero_vreg.unwrap()))
            .unwrap();
        let site = plain_select(&graph, &facts, site.at).unwrap();
        pinned.ops.last_mut().unwrap().keep_live = Some(vec![site.when_true]);
        let (_, report) =
            apply(pinned, spec.n_nodes, spec.batch_size, None, None, false, None, &[], false, &[], &[]).unwrap();
        assert_eq!(report.sites, 1, "{}", report.summary);
    }
}
