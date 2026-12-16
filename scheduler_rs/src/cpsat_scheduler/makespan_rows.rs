//! Makespan lower-bound rows from static heads and tails (`--cpsat-makespan-rows`).
//!
//! # Static heads and tails
//!
//! `head(o)` is the longest dependency path from a source to `o`, every edge of latency 1
//! (the minimum over every encoding: vselect, a VALU op that is not shifted, a shifted op
//! lane by lane), except edges out of an eliminable vbroadcast, which have latency 0 (when it
//! is eliminated its shifted readers read the scalar one cycle after the scalar's cycle).
//! `tail(o)` is the longest path from `o` to a sink, the op's own cycle excluded: a sink has
//! tail 0. These are not the model's ASAP/ALAP, which are tightened by slot reasoning and the
//! greedy warm start.
//!
//! Every issue slot charged by the floor, including each shifted lane, lies in
//! `[head(o), makespan - 1 - tail(o)]`. A select's multiply_add may be one cycle
//! later, so the floor charges no work for it. A set of ops with `head >= t` and `tail >= q` that
//! needs `W` slots of an engine with `cap` slots per cycle therefore needs
//! `cap * (makespan - t - q) >= W`. (Counting the op's own cycle in the tail, as a first draft
//! of this definition did, gives a row that is one cycle too strong; the proof in
//! `verification/makespan_rows.py` fails for that variant.)
//!
//! # Rows
//!
//! * **Engine load** (`EngineLoad`): total work of the active unit issue intervals fits in
//!   the elapsed cycles at the configured engine capacity. The interval guards supply the
//!   coefficients directly, including choice literals and their complements.
//! * **Static constant row** (`Floor`, `EncodingWindows`, `Static`, `FactoredStatic`, `Bucketed`): `makespan >= max over engines and (t, q)
//!   of t + q + ceil(W_min / cap)`, where `W_min` takes the cheapest encoding of every op
//!   (shiftable ops count 8 in the joint VALU+ALU row of capacity `8 * VALU + ALU`; selects
//!   and constants count 0). This equals `scripts/static_bounds.py` with `encodings="any"`.
//!   With optional implementations, `Floor` projects the paths and sums the mandatory work
//!   and minimum workload over each group's implementations for every window.
//! * **Encoding windows** (`EncodingWindows`): for each of VALU, ALU, Load and
//!   Flow, choose one intersection of a head and tail window by potential
//!   demand. Only the actual encoding literals enter the inequality.
//! * **Static literal rows** (`Static`, `FactoredStatic`, `Bucketed`): for VALU, ALU, Load and Flow, the work of
//!   a head window (`head >= t`) or a tail window (`tail >= q`) as a linear expression of the
//!   shift, SelectChoice and ConstChoice literals, at up to [`LITERAL_ROWS_PER_SIDE`]
//!   thresholds per side: those whose cheapest-encoding bound is highest.
//! * **Bucketed rows** (`Bucketed`): ops are put in buckets of [`BUCKET_CYCLES`] static-head
//!   cycles. `prefix_end_k` is at least every finish term (issue cycle, completion cycle,
//!   multiply_add cycle) of the ops in buckets `0..=k`; `suffix_start_k` is at most the
//!   start (issue cycle, or each lane when shifted) of the ops in buckets `k..`. Per engine
//!   `cap * (prefix_end_k + 1) >= work(prefix)` and `cap * (makespan - suffix_start_k) >=
//!   work(suffix)`, with the work accumulated in chained auxiliaries so that each op appears
//!   in O(1) rows. Size: `2 * buckets` boundary variables, `5 * 2 * buckets` work
//!   auxiliaries, and per op one row to its bucket's `prefix_end` (three for an op with a
//!   completion or multiply_add cycle) and one to its `suffix_start` (nine for a shiftable
//!   op: eight lanes enforced by the shift literal, the issue cycle by its negation).

use std::collections::{BTreeMap, HashSet};

#[cfg(feature = "cpsat")]
use cp_sat::builder::{BoolVar, CpModelBuilder, IntVar, IntervalVar, LinearExpr};

#[cfg(feature = "cpsat")]
use super::config::{ConstChoiceMode, MakespanRows};
#[cfg(feature = "cpsat")]
use super::op_times::{ConstChoiceVars, FmaPath, OpTimes};
use crate::types::{Engine, Opcode, SsaOp, VLEN};

use super::alt_groups::{Expansion, Optional};

/// Static-head cycles per bucket in `Bucketed` mode.
pub(crate) const BUCKET_CYCLES: i64 = 32;
/// Literal rows per engine and side (head windows, tail windows) in `Static` mode.
pub(crate) const LITERAL_ROWS_PER_SIDE: usize = 8;

/// Rows of the static bound: one per engine, plus the joint VALU+ALU row.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) enum RowEngine {
    Valu,
    Alu,
    Load,
    Store,
    Flow,
    /// VALU and ALU together: a VALU op counts VLEN, a scalar op 1, capacity VLEN*VALU + ALU.
    Joint,
}

impl RowEngine {
    pub(crate) const ALL: [RowEngine; 6] =
        [RowEngine::Valu, RowEngine::Alu, RowEngine::Load, RowEngine::Store, RowEngine::Flow, RowEngine::Joint];

    /// Name used in the scheduler JSON and in `scripts/static_bounds.py`.
    pub(crate) fn name(self) -> &'static str {
        match self {
            RowEngine::Valu => "valu",
            RowEngine::Alu => "alu",
            RowEngine::Load => "load",
            RowEngine::Store => "store",
            RowEngine::Flow => "flow",
            RowEngine::Joint => "alu+valu",
        }
    }
}

/// Slots per cycle of each row engine. Public because `compute_capacity_lower_bound_global`
/// (a public function) takes it.
#[derive(Debug, Clone, Copy)]
pub struct RowCaps {
    pub valu: i64,
    pub alu: i64,
    pub load: i64,
    pub store: i64,
    pub flow: i64,
}

impl RowCaps {
    pub(crate) fn of(&self, engine: RowEngine) -> i64 {
        match engine {
            RowEngine::Valu => self.valu,
            RowEngine::Alu => self.alu,
            RowEngine::Load => self.load,
            RowEngine::Store => self.store,
            RowEngine::Flow => self.flow,
            RowEngine::Joint => VLEN as i64 * self.valu + self.alu,
        }
    }
}

/// How each op can be encoded, for the cheapest-encoding work.
pub(crate) struct OpClasses<'a> {
    /// Ops that may be shifted to scalar ALU (empty when the shift is off)
    pub(crate) shiftable: &'a HashSet<usize>,
    /// Vbroadcasts that may be eliminated (empty when elimination is off)
    pub(crate) eliminable_vbs: &'a HashSet<usize>,
}

/// Static heads and tails of every op (see the module doc).
#[derive(Debug, Clone)]
pub(crate) struct StaticPaths {
    pub(crate) head: Vec<i64>,
    pub(crate) tail: Vec<i64>,
}

/// Longest-path heads and tails over the dependency edges of `ops`.
///
/// # Arguments
/// * `ops` - SSA ops (edges: `dep_ids` and `mem_deps` that name an op of the slice)
/// * `zero_latency_out` - Ops whose out-edges have latency 0 (eliminable vbroadcasts)
///
/// # Returns
/// Heads and tails indexed like `ops`.
#[cfg(test)]
pub(crate) fn static_paths(ops: &[SsaOp], zero_latency_out: &HashSet<usize>) -> StaticPaths {
    dependency_paths(ops, zero_latency_out, None, |_, _| true).expect("dependency graph has a cycle")
}

/// Lower bounds on issue clocks and time remaining, conditional on each operation being present.
pub(crate) fn projected_paths(
    ops: &[SsaOp],
    expansion: Option<&Expansion>,
    omitted: &HashSet<usize>,
    zero_latency_out: &HashSet<usize>,
) -> Option<StaticPaths> {
    if expansion.is_none() && omitted.is_empty() {
        return dependency_paths(ops, zero_latency_out, None, |_, _| true);
    }
    let owner = |i: usize| expansion.and_then(|e| e.optional[i].as_ref());
    let retained = |i| !omitted.contains(&i) && !matches!(owner(i), Some(Optional::Producer { .. }));
    // An active predecessor in every implementation can constrain a common join,
    // even when no individual predecessor is mandatory. The same rule in
    // reverse applies to an output consumed in every implementation.
    if let Some(e) = expansion.filter(|e| !e.groups.is_empty()) {
        let compatible = |p: usize, s: usize| {
            retained(p) && retained(s) && !matches!((owner(p), owner(s)),
                (Some(Optional::Impl { g: a, k: x }), Some(Optional::Impl { g: b, k: y })) if a == b && x != y)
        };
        if let Some(paths) = dependency_paths(ops, zero_latency_out, Some(e), compatible) {
            return Some(paths);
        }
    }
    // Alternative dependency orders can make the union cyclic. Its simpler
    // guarded projections still give independently valid distances.
    let keep = |p, s, boundary| {
        retained(p) && retained(s) && (owner(boundary).is_none() || owner(p) == owner(s))
    };
    let head = dependency_paths(ops, zero_latency_out, None, |p, s| keep(p, s, p))?.head;
    let tail = dependency_paths(ops, zero_latency_out, None, |p, s| keep(p, s, s))?.tail;
    Some(StaticPaths { head, tail })
}

/// For any active job, every mandatory neighbor and every neighbor in its own
/// implementation is present. For another group, one implementation is present:
/// within each arm take the largest known lag, then take the cheapest arm.
/// An arm without an edge contributes zero. The argument works in either direction.
fn adjacent_floor(values: &[i64], edges: &[(usize, i64)], node: usize, choices: Option<&Expansion>) -> i64 {
    let Some(expansion) = choices else {
        return edges.iter().map(|&(p, lag)| values[p] + lag).max().unwrap_or(0);
    };
    let mut floor = 0;
    let mut alternatives: BTreeMap<usize, Vec<i64>> = BTreeMap::new();
    for &(p, lag) in edges {
        let distance = values[p] + lag;
        let neighbor = expansion.optional[p].as_ref();
        if neighbor.is_none() || neighbor == expansion.optional[node].as_ref() {
            floor = floor.max(distance);
        } else if let Some(&Optional::Impl { g, k }) = neighbor {
            let arms = alternatives.entry(g).or_insert_with(|| vec![0; expansion.groups[g].implementations.len()]);
            arms[k] = arms[k].max(distance);
        }
    }
    alternatives.values().filter_map(|arms| arms.iter().min()).copied().fold(floor, i64::max)
}

fn dependency_paths(
    ops: &[SsaOp],
    zero_latency_out: &HashSet<usize>,
    choices: Option<&Expansion>,
    keep: impl Fn(usize, usize) -> bool,
) -> Option<StaticPaths> {
    let n = ops.len();
    let id_to_idx: BTreeMap<usize, usize> = ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    // Edges with their latency: data edges (`dep_ids`, 1, or 0 out of an eliminable
    // vbroadcast) and memory edges (`mem_deps`, the edge's own latency, 0 for WAR).
    let mut preds: Vec<Vec<(usize, i64)>> = vec![Vec::new(); n];
    let mut succs: Vec<Vec<(usize, i64)>> = vec![Vec::new(); n];
    let latency = |from: usize| -> i64 { if zero_latency_out.contains(&from) { 0 } else { 1 } };
    for (i, op) in ops.iter().enumerate() {
        // Hard edges only (`SsaOp::hard_deps`): a one-form edge bounds no path.
        for dep in op.hard_deps() {
            if let Some(&d) = id_to_idx.get(&dep) {
                if d != i && keep(d, i) {
                    preds[i].push((d, latency(d)));
                    succs[d].push((i, latency(d)));
                }
            }
        }
        for &(src, kind) in &op.mem_deps {
            if let Some(&d) = id_to_idx.get(&src).filter(|&&d| keep(d, i)) {
                let l = i64::from(kind.latency());
                preds[i].push((d, l));
                succs[d].push((i, l));
            }
        }
    }
    // Kahn order (dependencies form a DAG); ties by index for determinism.
    let mut indegree: Vec<usize> = preds.iter().map(|p| p.len()).collect();
    let mut ready: std::collections::BTreeSet<usize> = (0..n).filter(|&i| indegree[i] == 0).collect();
    let mut order = Vec::with_capacity(n);
    while let Some(i) = ready.pop_first() {
        order.push(i);
        for &(s, _) in &succs[i] {
            indegree[s] -= 1;
            if indegree[s] == 0 {
                ready.insert(s);
            }
        }
    }
    if order.len() != n {
        return None;
    }
    let mut head = vec![0i64; n];
    for &i in &order {
        head[i] = adjacent_floor(&head, &preds[i], i, choices);
    }
    let mut tail = vec![0i64; n];
    for &i in order.iter().rev() {
        tail[i] = adjacent_floor(&tail, &succs[i], i, choices);
    }
    Some(StaticPaths { head, tail })
}

/// Slots of `engine` op `idx` needs under its cheapest encoding.
pub(crate) fn min_work(ops: &[SsaOp], idx: usize, engine: RowEngine, classes: &OpClasses<'_>) -> i64 {
    let op = &ops[idx];
    if matches!(op.opcode, Opcode::SelectChoice | Opcode::ConstChoice) {
        return 0;
    }
    let vector = op.engine == Engine::Valu && !classes.eliminable_vbs.contains(&idx);
    let shiftable = classes.shiftable.contains(&idx);
    match engine {
        RowEngine::Valu => i64::from(vector && !shiftable),
        RowEngine::Alu => i64::from(op.engine == Engine::Alu),
        RowEngine::Load => i64::from(op.engine == Engine::Load),
        RowEngine::Store => i64::from(op.engine == Engine::Store),
        RowEngine::Flow => i64::from(op.engine == Engine::Flow),
        RowEngine::Joint => {
            if vector {
                VLEN as i64
            } else {
                i64::from(op.engine == Engine::Alu)
            }
        }
    }
}

/// The strongest constant row: `makespan >= bound`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct StaticBound {
    pub(crate) work: i64,
    pub(crate) capacity: i64,
    pub(crate) bound: i64,
    pub(crate) engine: RowEngine,
    pub(crate) t: i64,
    pub(crate) q: i64,
}

/// `max over engines, t, q of t + q + ceil(W(head >= t, tail >= q) / cap)` with the cheapest
/// encoding of every op (None when there is no work).
#[cfg(test)]
pub(crate) fn static_bound(
    ops: &[SsaOp],
    paths: &StaticPaths,
    classes: &OpClasses<'_>,
    caps: &RowCaps,
) -> Option<StaticBound> {
    projected_bound(ops, paths, classes, caps, None, &HashSet::new())
}

/// Work is mandatory demand plus the pointwise minimum demand over each group's forms.
/// An omitted op contributes no work, even when it is a member of an implementation.
pub(crate) fn projected_bound(
    ops: &[SsaOp],
    paths: &StaticPaths,
    classes: &OpClasses<'_>,
    caps: &RowCaps,
    expansion: Option<&Expansion>,
    omitted: &HashSet<usize>,
) -> Option<StaticBound> {
    let mut order: Vec<_> = (0..ops.len()).filter(|i| !omitted.contains(i)).collect();
    order.sort_unstable_by_key(|&i| std::cmp::Reverse(paths.head[i]));
    let mut best: Option<StaticBound> = None;
    for engine in RowEngine::ALL {
        let capacity = caps.of(engine);
        let slots = |i| min_work(ops, i, engine, classes);
        if let Some((bound, t, q, work)) = strongest_window(paths, &order, capacity, expansion, slots) {
            // RowEngine::ALL is in tie-break order.
            if best.is_none_or(|b| bound > b.bound) {
                best = Some(StaticBound { bound, engine, t, q, work, capacity });
            }
        }
    }
    best
}

/// Return (score, head, tail, work) for this engine, maximizing
/// t + q + ceil(work / cap). A score is a valid makespan floor only when
/// `slots` counts compulsory work. Encoding windows use it only for ranking.
fn strongest_window(
    paths: &StaticPaths,
    order: &[usize],
    cap: i64,
    expansion: Option<&Expansion>,
    slots: impl Fn(usize) -> i64,
) -> Option<(i64, i64, i64, i64)> {
    if cap <= 0 {
        return None;
    }
    // Sweep heads downwards. After an equal-head batch the tree contains
    // exactly the ops with head >= t. Between distinct heads demand stays
    // constant, so only the largest t in each such interval can win.
    let max_tail = *paths.tail.iter().max()? as usize;
    let mut tree = TailTree::new(max_tail, cap);
    let mut groups = expansion.map_or_else(Vec::new, |e| {
        e.groups.iter().map(|g| GroupTails::new(g.implementations.len())).collect()
    });
    let mut best = None;
    for batch in order.chunk_by(|&i, &j| paths.head[i] == paths.head[j]) {
        for &i in batch {
            let weight = slots(i);
            if weight == 0 {
                continue;
            }
            let tail = paths.tail[i] as usize;
            match expansion.and_then(|e| e.optional[i].as_ref()) {
                None => tree.add(tail, weight),
                Some(Optional::Impl { g, k }) => groups[*g].insert(*k, tail, weight, &mut tree),
                Some(Optional::Producer { .. }) => {}
            }
        }
        let t = paths.head[batch[0]];
        let score = tree.nodes[1].score;
        let bound = t + (score + cap - 1) / cap;
        // Break rounded ties by smallest t (visited last), then smallest q.
        if score > 0 && best.is_none_or(|(b, _, _, _)| bound >= b) {
            let (q, work) = tree.first_above((bound - t - 1) * cap);
            best = Some((bound, t, q, work));
        }
    }
    best
}

/// For a fixed head threshold, W(q) counts slots with tail >= q. We want
/// max(q + ceil(W(q) / C)) over nonempty windows. Since q is integral, we can
/// maximize C*q + W(q) first and round up just once at the root.
///
/// Store a histogram of *exact* tails. Inserting r changes W(0)..W(r), but
/// changes only one histogram bin. Each segment tree node stores the total
/// slots in its interval and the best score using only slots in that interval.
/// A threshold in the left child also sees every slot in the right child.
/// A threshold in the right child sees none of the left. This gives the merge
/// in add() without a lazy range update or a head-by-tail table.
///
/// Only occupied bins are candidates. An empty bin below the next occupied
/// one has the same suffix work and a smaller q. Above the last occupied bin
/// there is no work, so charging even the head and tail would be unsound.
///
/// Edges cost 0 or 1, hence max_tail < n on a DAG. For ordinary operations
/// the sort and point updates cost O(n log n) time and O(n) space per engine.
#[derive(Clone, Copy, Default)]
struct TailNode {
    slots: i64,
    score: i64,
}

struct TailTree {
    nodes: Vec<TailNode>,
    capacity: i64,
}

impl TailTree {
    fn new(max_tail: usize, capacity: i64) -> Self {
        let leaves = (max_tail + 1).next_power_of_two();
        Self { nodes: vec![TailNode::default(); 2 * leaves], capacity }
    }

    fn add(&mut self, tail: usize, delta: i64) {
        let mut i = self.nodes.len() / 2 + tail;
        let leaf = &mut self.nodes[i];
        leaf.slots += delta;
        debug_assert!(leaf.slots >= 0);
        leaf.score = if leaf.slots == 0 { 0 } else { self.capacity * tail as i64 + leaf.slots };
        while i > 1 {
            i /= 2;
            let (left, right) = (self.nodes[2 * i], self.nodes[2 * i + 1]);
            // An empty left child contributes at most right.slots <= right.score.
            self.nodes[i] = TailNode {
                slots: left.slots + right.slots,
                score: (left.score + right.slots).max(right.score),
            };
        }
    }

    /// Find the first occupied q with C*q + W(q) > cutoff. All scores above
    /// C*(k-1) round up to at least k. Carry the slots strictly to the right
    /// of the current subtree so each comparison uses the full suffix.
    fn first_above(&self, cutoff: i64) -> (i64, i64) {
        let mut i = 1;
        let mut extra = 0;
        while i < self.nodes.len() / 2 {
            let (left, right) = (self.nodes[2 * i], self.nodes[2 * i + 1]);
            if left.slots > 0 && left.score + right.slots + extra > cutoff {
                extra += right.slots;
                i *= 2;
            } else {
                i = 2 * i + 1;
            }
        }
        ((i - self.nodes.len() / 2) as i64, self.nodes[i].slots + extra)
    }
}

/// For each implementation, list one tail per unit of demand, greatest first.
/// Its k-th unit belongs to window q iff its k-th tail is >= q. Thus *every*
/// implementation needs at least k units there iff their minimum k-th tail is
/// >= q. Counting these minima in the same tree gives exactly the pointwise
/// minimum work, even when different forms are cheapest at different q.
///
/// An insertion can move earlier minima to higher tails. Replace those bins
/// instead of double counting them. Only ranks present in every form count.
/// For a group of g ops each insertion scans at most O(g) entries and can
/// change O(g) bins, each costing O(log n). Storage stays linear since each
/// op costs at most VLEN. Ordinary ops bypass this bookkeeping entirely.
struct GroupTails {
    forms: Vec<Vec<usize>>,
    minima: Vec<usize>,
}

impl GroupTails {
    fn new(forms: usize) -> Self {
        Self { forms: vec![Vec::new(); forms], minima: Vec::new() }
    }

    fn insert(&mut self, form: usize, tail: usize, slots: i64, tree: &mut TailTree) {
        let tails = &mut self.forms[form];
        let start = tails.partition_point(|&r| r >= tail);
        tails.splice(start..start, std::iter::repeat_n(tail, slots as usize));
        let common = self.forms.iter().map(Vec::len).min().unwrap();
        for k in start..common {
            let q = self.forms.iter().map(|form| form[k]).min().unwrap();
            if k == self.minima.len() {
                self.minima.push(q);
            } else if self.minima[k] != q {
                tree.add(self.minima[k], -1);
                self.minima[k] = q;
            } else {
                continue;
            }
            tree.add(q, 1);
        }
    }
}

// ============================================================================
// Model rows
// ============================================================================

/// Work as `constant + sum(coeff * literal)`.
#[cfg(feature = "cpsat")]
#[derive(Debug, Clone, Default)]
pub(crate) struct LinearWork {
    pub(crate) constant: i64,
    pub(crate) terms: Vec<(i64, BoolVar)>,
}

#[cfg(feature = "cpsat")]
impl LinearWork {
    fn add(&mut self, other: &LinearWork) {
        self.constant += other.constant;
        self.terms.extend_from_slice(&other.terms);
    }
    /// `coeff * b`
    fn lit(coeff: i64, b: BoolVar) -> Self {
        LinearWork { constant: 0, terms: vec![(coeff, b)] }
    }
    /// `coeff * (1 - b)`
    fn not_lit(coeff: i64, b: BoolVar) -> Self {
        LinearWork { constant: coeff, terms: vec![(-coeff, b)] }
    }
    fn constant(c: i64) -> Self {
        LinearWork { constant: c, terms: Vec::new() }
    }
    fn has_literals(&self) -> bool {
        !self.terms.is_empty()
    }
    /// Largest value over all literal assignments.
    fn max_value(&self) -> i64 {
        self.constant + self.terms.iter().map(|&(c, _)| c.max(0)).sum::<i64>()
    }
    /// Value under a hint (`None` if a literal is unhinted).
    fn eval(&self, hint: &dyn Fn(IntVar) -> Option<i64>) -> Option<i64> {
        let mut v = self.constant;
        for &(c, b) in &self.terms {
            v += c * hint(IntVar::from(b))?;
        }
        Some(v)
    }
}

/// Decision literals the work of an op depends on.
#[cfg(feature = "cpsat")]
pub(crate) struct WorkContext<'a> {
    pub(crate) ops: &'a [SsaOp],
    pub(crate) times: &'a [OpTimes],
    pub(crate) classes: OpClasses<'a>,
    pub(crate) const_choice: &'a std::collections::HashMap<usize, ConstChoiceVars>,
    pub(crate) const_choice_mode: ConstChoiceMode,
}

/// Slots of `engine` op `idx` uses, as a function of its encoding literals. Never more than
/// what the op uses in the encoding the literals select, so every row built from it holds
/// in every schedule. SelectChoice VALU slots are left out (CSE groups share subtracts) and
/// an eliminable vbroadcast counts 0; both only weaken the rows.
#[cfg(feature = "cpsat")]
pub(crate) fn op_work(ctx: &WorkContext<'_>, idx: usize, engine: RowEngine) -> LinearWork {
    let op = &ctx.ops[idx];
    let none = LinearWork::default();
    match op.opcode {
        Opcode::SelectChoice => {
            return match (engine, ctx.times[idx].fma_path()) {
                (RowEngine::Flow, Some(FmaPath::Never)) => LinearWork::constant(1),
                (RowEngine::Flow, Some(FmaPath::Chosen(b))) => LinearWork::not_lit(1, b),
                _ => none,
            };
        }
        Opcode::ConstChoice => {
            return match (engine, ctx.const_choice_mode, ctx.const_choice.get(&idx)) {
                (RowEngine::Load, ConstChoiceMode::ForceLoad, _) => LinearWork::constant(1),
                (RowEngine::Flow, ConstChoiceMode::ForceAddImm, _) => LinearWork::constant(1),
                (RowEngine::Load, ConstChoiceMode::Optimize, Some(ConstChoiceVars::AddImm(b))) => {
                    LinearWork::not_lit(1, *b)
                }
                (RowEngine::Flow, ConstChoiceMode::Optimize, Some(ConstChoiceVars::AddImm(b))) => {
                    LinearWork::lit(1, *b)
                }
                (RowEngine::Load, ConstChoiceMode::Optimize, Some(ConstChoiceVars::Encoding(v))) => {
                    LinearWork::lit(1, v[0])
                }
                (RowEngine::Flow, ConstChoiceMode::Optimize, Some(ConstChoiceVars::Encoding(v))) => {
                    LinearWork::lit(1, v[1])
                }
                (RowEngine::Alu, ConstChoiceMode::Optimize, Some(ConstChoiceVars::Encoding(v))) => LinearWork {
                    constant: 0,
                    terms: v[2..].iter().map(|&b| (1, b)).collect(),
                },
                _ => none,
            };
        }
        _ => {}
    }
    match (engine, ctx.times[idx].shift()) {
        (RowEngine::Valu, Some(s)) => LinearWork::not_lit(1, s),
        (RowEngine::Alu, Some(s)) => LinearWork::lit(VLEN as i64, s),
        _ => LinearWork::constant(min_work(ctx.ops, idx, engine, &ctx.classes)),
    }
}

/// One row added to the model, kept so it can be checked against the hint:
/// An interval for `sum(coeff * var)`, enforced by `enforce` when present.
#[cfg(feature = "cpsat")]
#[derive(Debug, Clone)]
pub(crate) struct Row {
    pub(crate) name: String,
    pub(crate) terms: Vec<(i64, IntVar)>,
    pub(crate) domain: (i64, i64),
    pub(crate) enforce: Option<BoolVar>,
}

/// What [`add_makespan_rows`] added.
#[cfg(feature = "cpsat")]
#[derive(Debug, Default)]
pub(crate) struct AddedRows {
    pub(crate) static_bound: Option<StaticBound>,
    pub(crate) literal_rows: usize,
    pub(crate) buckets: usize,
    pub(crate) new_vars: usize,
    pub(crate) factored_nonzeros_saved: usize,
    pub(crate) rows: Vec<Row>,
    /// Hints for the new variables, in creation order
    pub(crate) hints: Vec<(IntVar, i64)>,
}

#[cfg(feature = "cpsat")]
impl AddedRows {
    fn ge(&mut self, model: &mut CpModelBuilder, name: String, terms: Vec<(i64, IntVar)>, rhs: i64, enforce: Option<BoolVar>) {
        self.add(model, Row { name, terms, domain: (rhs, i64::MAX), enforce });
    }

    fn add(&mut self, model: &mut CpModelBuilder, row: Row) {
        let lhs: LinearExpr = row.terms.iter().copied().collect();
        let ct = model.add_linear_constraint(lhs, [row.domain]);
        if let Some(lit) = row.enforce {
            model.only_enforce_if(ct, [lit]);
        }
        model.set_constraint_name(ct, &row.name);
        self.rows.push(row);
    }

    /// Rows the hint (the model's hints plus [`Self::hints`]) violates. Rows whose
    /// enforcement literal is hinted false, or with an unhinted variable, are skipped.
    pub(crate) fn hint_violations(&self, model_hint: &dyn Fn(IntVar) -> Option<i64>) -> Vec<String> {
        let own: std::collections::HashMap<IntVar, i64> = self.hints.iter().copied().collect();
        let value = |v: IntVar| own.get(&v).copied().or_else(|| model_hint(v));
        let literal = |b: BoolVar| -> Option<bool> {
            let positive = b.index() >= 0;
            let var = if positive { IntVar::from(b) } else { IntVar::from(!b) };
            value(var).map(|h| (h != 0) == positive)
        };
        self.rows
            .iter()
            .filter(|row| {
                if let Some(lit) = row.enforce {
                    if literal(lit) != Some(true) {
                        return false;
                    }
                }
                let mut lhs = 0i64;
                for &(c, v) in &row.terms {
                    match value(v) {
                        Some(h) => lhs += c * h,
                        None => return false,
                    }
                }
                !(row.domain.0..=row.domain.1).contains(&lhs)
            })
            .map(|row| row.name.clone())
            .collect()
    }
}

/// Replace each profitable class of equal Boolean columns by one bounded count.
/// Coefficients include their sign and the row index; equal support alone is insufficient.
/// Substitution preserves every row under the unique extension to the count variables.
#[cfg(feature = "cpsat")]
fn factor_static_work(
    model: &mut CpModelBuilder,
    added: &mut AddedRows,
    rows: &mut [Row],
    makespan: IntVar,
    hint: &dyn Fn(IntVar) -> Option<i64>,
) -> Vec<Row> {
    use std::collections::HashMap;

    // Track first occurrence explicitly so neither the partition nor emitted PB order depends
    // on HashMap iteration. Sum duplicate terms before comparing a variable's coefficients.
    let mut columns = Vec::<(IntVar, Vec<(usize, i64)>)>::new();
    let mut column_index = HashMap::new();
    for (index, row) in rows.iter().enumerate() {
        let mut coefficients = HashMap::<IntVar, i64>::new();
        for &(coeff, var) in &row.terms {
            if var != makespan && var.index() >= 0 && model.proto().variables[var.index() as usize].domain == [0, 1] {
                *coefficients.entry(var).or_default() += coeff;
            }
        }
        for &(_, var) in &row.terms {
            let Some(coeff) = coefficients.remove(&var).filter(|&coeff| coeff != 0) else {
                continue;
            };
            let column = *column_index.entry(var).or_insert_with(|| {
                columns.push((var, Vec::new()));
                columns.len() - 1
            });
            columns[column].1.push((index, coeff));
        }
    }

    let mut groups = Vec::<(&[(usize, i64)], Vec<IntVar>)>::new();
    let mut group_index = HashMap::new();
    for (var, signature) in &columns {
        let group = *group_index.entry(signature.as_slice()).or_insert_with(|| {
            groups.push((signature, Vec::new()));
            groups.len() - 1
        });
        groups[group].1.push(*var);
    }

    let original_terms: usize = rows.iter().map(|row| row.terms.len()).sum();
    let mut definitions = Vec::new();
    let mut replaced = HashSet::new();
    let mut new_terms = vec![Vec::new(); rows.len()];
    for (signature, members) in groups {
        let width = members.len();
        let references = signature.len();
        // The definition costs width + 1 terms and each use costs 1 term.
        let saved = (width * references).saturating_sub(width + 1 + references);
        if saved == 0 {
            continue;
        }
        let index = model.proto().variables.len();
        let aux = model.new_int_var_with_name([(0, width as i64)], format!("static_work_sum_{index}"));
        let terms = members.iter().map(|&var| (1, var)).chain([(-1, aux)]).collect();
        definitions.push(Row { name: format!("static_work_definition_{index}"), terms, domain: (0, 0), enforce: None });
        if let Some(value) = members.iter().map(|&var| hint(var)).sum::<Option<i64>>() {
            added.hints.push((aux, value));
        }
        for &(row, coeff) in signature {
            new_terms[row].push((coeff, aux));
        }
        replaced.extend(members);
        added.new_vars += 1;
    }
    if !replaced.is_empty() {
        for (row, extra) in rows.iter_mut().zip(new_terms) {
            row.terms.retain(|&(_, var)| !replaced.contains(&var));
            row.terms.extend(extra);
        }
    }
    let factored_terms: usize = rows.iter().chain(&definitions).map(|row| row.terms.len()).sum();
    added.factored_nonzeros_saved = original_terms - factored_terms;
    definitions
}

/// Aggregate active unit issues on one engine. The caller supplies intervals that, when
/// present, start at or after zero and end by makespan. Exterior reservations are excluded.
#[cfg(feature = "cpsat")]
pub(crate) struct EngineLoad {
    engine: Engine,
    capacity: i64,
    required: i64,
    coefficients: BTreeMap<i32, i64>,
}

#[cfg(feature = "cpsat")]
impl EngineLoad {
    pub(crate) fn collect(
        model: &CpModelBuilder,
        engine: Engine,
        capacity: i64,
        intervals: impl IntoIterator<Item = IntervalVar>,
    ) -> Self {
        use cp_sat::proto::constraint_proto::Constraint;

        let mut load = Self { engine, capacity, required: 0, coefficients: BTreeMap::new() };
        for interval in intervals {
            let proto = &model.proto().constraints[interval.0 as usize];
            let Some(Constraint::Interval(interval)) = &proto.constraint else {
                continue;
            };
            if !interval.size.as_ref().is_some_and(|size| size.vars.is_empty() && size.offset == 1) {
                continue;
            }
            match proto.enforcement_literal.as_slice() {
                [] => load.required += 1,
                [literal] if *literal >= 0 => *load.coefficients.entry(*literal).or_default() += 1,
                [literal] => {
                    // A negated reference -k-1 contributes 1 - x_k.
                    load.required += 1;
                    *load.coefficients.entry(!*literal).or_default() -= 1;
                }
                _ => {} // A conjunctive guard requires a separate presence indicator.
            }
        }
        load
    }

    pub(crate) fn add_row(self, model: &mut CpModelBuilder, makespan: IntVar) -> bool {
        Self::add_count_row(
            model, makespan, format!("engine_load_{}", self.engine.as_str()),
            self.capacity, self.required, self.coefficients,
        )
    }

    /// Take a nonnegative weighted sum of exact issue loads. The sum cancels
    /// complementary routes to different engines before adding the CP row.
    pub(crate) fn add_pooled_row(
        loads: &[Self],
        weights: &[(Engine, i64)],
        model: &mut CpModelBuilder,
        makespan: IntVar,
        name: &str,
    ) -> Result<bool, String> {
        let overflow = || format!("{name}: pooled issue row exceeds integer range");
        let mut capacity = 0i64;
        let mut required = 0i64;
        let mut coefficients = BTreeMap::<i32, i64>::new();
        for &(engine, weight) in weights {
            let load = loads.iter().find(|load| load.engine == engine)
                .ok_or_else(|| format!("{name}: pooled issue work requires the {} capacity constraint", engine.as_str()))?;
            if weight < 0 || load.capacity < 0 {
                return Err(format!("{name}: negative issue price or capacity"));
            }
            let scaled = |value: i64| value.checked_mul(weight).ok_or_else(overflow);
            capacity = capacity.checked_add(scaled(load.capacity)?).ok_or_else(overflow)?;
            required = required.checked_add(scaled(load.required)?).ok_or_else(overflow)?;
            for (&guard, &count) in &load.coefficients {
                let coefficient = coefficients.entry(guard).or_default();
                *coefficient = coefficient.checked_add(scaled(count)?).ok_or_else(overflow)?;
            }
        }

        // Check the total activity range, including the makespan term.
        // Signed guards are unit Booleans and makespan is nonnegative.
        let domain = &model.proto().variables[makespan.index() as usize].domain;
        let (Some(&start), Some(&horizon)) = (domain.first(), domain.last()) else {
            return Err(format!("{name}: missing makespan domain"));
        };
        if start < 0 {
            return Err(format!("{name}: negative makespan domain"));
        }
        let mut range = capacity.checked_mul(horizon)
            .and_then(|count| count.checked_add(required)).ok_or_else(overflow)?;
        for coefficient in coefficients.values() {
            range = range.checked_add(coefficient.checked_abs().ok_or_else(overflow)?).ok_or_else(overflow)?;
        }
        Ok(Self::add_count_row(model, makespan, name.into(), capacity, required, coefficients))
    }

    fn add_count_row(
        model: &mut CpModelBuilder,
        makespan: IntVar,
        name: String,
        capacity: i64,
        required: i64,
        coefficients: BTreeMap<i32, i64>,
    ) -> bool {
        use cp_sat::proto::{constraint_proto::Constraint, ConstraintProto, LinearConstraintProto};

        let (mut vars, mut coeffs): (Vec<_>, Vec<_>) = coefficients
            .into_iter()
            .filter(|&(_, coeff)| coeff != 0)
            .map(|(var, coeff)| (var, -coeff))
            .unzip();
        if required == 0 && vars.is_empty() {
            return false;
        }
        vars.push(makespan.index());
        coeffs.push(capacity);
        model.proto_mut().constraints.push(ConstraintProto {
            name,
            constraint: Some(Constraint::Linear(LinearConstraintProto {
                vars,
                coeffs,
                domain: vec![required, i64::MAX],
            })),
            ..Default::default()
        });
        true
    }
}

/// `coeff * work` as terms, and its constant times `coeff`.
#[cfg(feature = "cpsat")]
fn work_terms(w: &LinearWork, coeff: i64) -> (Vec<(i64, IntVar)>, i64) {
    (w.terms.iter().map(|&(c, b)| (c * coeff, IntVar::from(b))).collect(), w.constant * coeff)
}

/// Work charged to [t, makespan - q) must fit in cap * (makespan - t - q).
/// For W = constant + sum(a_i * x_i), move the variable terms to the left.
/// A complemented shift literal contributes both a constant and a negative term.
#[cfg(feature = "cpsat")]
fn work_row(name: String, m: IntVar, cap: i64, margin: i64, work: &LinearWork) -> Row {
    let (wt, wc) = work_terms(work, -1);
    let mut terms = vec![(cap, m)];
    terms.extend(wt);
    Row { name, terms, domain: (cap * margin - wc, i64::MAX), enforce: None }
}

/// Rank strict intersections by the most work this engine might have to do.
/// Maxima across literals need not be jointly feasible. They select thresholds
/// only and never become a constant lower bound. Rebuild W from the original
/// literals for the winning cohort. Even if a particular assignment charges
/// zero slots, a mandatory member's issue clock implies M >= t + q + 1.
///
/// For example, an unshifted vector costs one VALU slot. Shifting it removes
/// that slot and adds VLEN scalar slots, all inside this same window even if
/// the lanes issue on different cycles (MRC1-4 in makespan_rows_class.py).
#[cfg(feature = "cpsat")]
fn encoding_windows(ctx: &WorkContext<'_>, paths: &StaticPaths, caps: &RowCaps, m: IntVar, lb: i64) -> Vec<Row> {
    // Restrict the search to strict intersections. The static family handles one-sided windows.
    let mut order: Vec<_> = (0..ctx.ops.len()).filter(|&i| paths.head[i] > 0 && paths.tail[i] > 0).collect();
    order.sort_unstable_by_key(|&i| std::cmp::Reverse(paths.head[i]));
    let mut rows = Vec::new();
    for engine in [RowEngine::Valu, RowEngine::Alu, RowEngine::Load, RowEngine::Flow] {
        let cap = caps.of(engine);
        let works: Vec<_> = (0..ctx.ops.len()).map(|i| op_work(ctx, i, engine)).collect();
        if !order.iter().any(|&i| works[i].has_literals()) {
            continue;
        }
        let Some((score, t, q, _)) = strongest_window(paths, &order, cap, None, |i| works[i].max_value()) else {
            continue;
        };
        // No encoding in any window can tighten the existing floor.
        if score <= lb {
            continue;
        }
        let mut work = LinearWork::default();
        for (i, w) in works.iter().enumerate() {
            if paths.head[i] >= t && paths.tail[i] >= q {
                work.add(w);
            }
        }
        if work.has_literals() {
            let name = format!("makespan_window_{}_{}_{}", engine.name(), t, q);
            rows.push(work_row(name, m, cap, t + q, &work));
        }
    }
    rows
}

/// Up to `k` thresholds `t >= 1` of one side (head or tail values), highest
/// `t + ceil(work(value >= t) / cap)` first (ties: smaller threshold).
fn top_thresholds(values: &[i64], work: &[i64], cap: i64, k: usize) -> Vec<i64> {
    let max = values.iter().copied().max().unwrap_or(0).max(0) as usize;
    let mut suffix = vec![0i64; max + 2];
    for (&v, &w) in values.iter().zip(work) {
        suffix[v as usize] += w;
    }
    for t in (0..=max).rev() {
        suffix[t] += suffix[t + 1];
    }
    let mut scored: Vec<(i64, i64)> = (1..=max as i64)
        .filter(|&t| suffix[t as usize] > 0)
        .map(|t| (t + (suffix[t as usize] + cap - 1) / cap, t))
        .collect();
    scored.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    scored.into_iter().take(k).map(|(_, t)| t).collect()
}

/// Add the rows of `--cpsat-makespan-rows` to the model (see the module doc).
///
/// # Arguments
/// * `model` - Model under construction, after its hints were added
/// * `ctx` - Ops, times and literals
/// * `bounds_ops` - Relaxed graph without conditional edges of optional alternatives
/// * `expansion` - Structural choices whose guarded edges and work need projection
/// * `caps` - Slots per cycle
/// * `makespan` - The makespan variable
/// * `makespan_lb` - Existing lower bound, including any certificate
/// * `floor_enabled` - Whether to emit the constant row
/// * `horizon` - Upper bound of cycle domains
/// * `mode` - Which family of head/tail rows to add
/// * `hint` - Hinted value of a model variable (to hint the new auxiliaries)
///
/// # Returns
/// What was added; the caller adds [`AddedRows::hints`] to the model.
#[cfg(feature = "cpsat")]
#[allow(clippy::too_many_arguments)]
pub(crate) fn add_makespan_rows(
    model: &mut CpModelBuilder,
    ctx: &WorkContext<'_>,
    bounds_ops: &[SsaOp],
    expansion: Option<&Expansion>,
    caps: &RowCaps,
    makespan: IntVar,
    makespan_lb: i64,
    floor_enabled: bool,
    horizon: i64,
    mode: MakespanRows,
    hint: &dyn Fn(IntVar) -> Option<i64>,
) -> AddedRows {
    let mut added = AddedRows::default();
    let n = ctx.ops.len();
    let m = makespan;

    // 1. Constant row. Projection needs the original edges to distinguish
    // implementations. Without groups, use only the relaxed graph's hard edges.
    let omitted = HashSet::new();
    let graph = if expansion.is_some() { ctx.ops } else { bounds_ops };
    let Some(paths) = projected_paths(graph, expansion, &omitted, ctx.classes.eliminable_vbs) else {
        return added;
    };
    // Keep the same encoding windows when the debug ablation removes the
    // constant row. Its proven value remains valid for ranking windows.
    let windows = mode == MakespanRows::EncodingWindows;
    let floor = if floor_enabled || windows {
        projected_bound(ctx.ops, &paths, &ctx.classes, caps, expansion, &omitted)
    } else {
        None
    };
    let floor_family = mode == MakespanRows::Floor || windows;
    added.static_bound = floor.filter(|sb| floor_enabled && (!floor_family || sb.bound > makespan_lb));
    if let Some(sb) = added.static_bound {
        let name = if expansion.is_some() { "makespan_ge_projected_headtail" } else { "makespan_ge_static_headtail" };
        added.ge(model, name.to_string(), vec![(1, m)], sb.bound, None);
    }

    if windows {
        let lb = floor.map_or(makespan_lb, |sb| makespan_lb.max(sb.bound));
        let rows = encoding_windows(ctx, &paths, caps, m, lb);
        added.literal_rows = rows.len();
        for row in rows {
            added.add(model, row);
        }
    }
    if floor_family {
        return added;
    }

    // 2. Literal rows over head windows (head >= t) and tail windows (tail >= q).
    let mut literal_rows = Vec::new();
    for engine in [RowEngine::Valu, RowEngine::Alu, RowEngine::Load, RowEngine::Flow] {
        let cap = caps.of(engine);
        let works: Vec<LinearWork> = (0..n).map(|i| op_work(ctx, i, engine)).collect();
        if cap <= 0 || !works.iter().any(LinearWork::has_literals) {
            continue;
        }
        // VALU and ALU thresholds are ranked by the joint cheapest-encoding bound (the two
        // rows together are never weaker than it); Load and Flow by their largest work.
        let (score_work, score_cap): (Vec<i64>, i64) = match engine {
            RowEngine::Valu | RowEngine::Alu => (
                (0..n).map(|i| min_work(ctx.ops, i, RowEngine::Joint, &ctx.classes)).collect(),
                caps.of(RowEngine::Joint),
            ),
            _ => (works.iter().map(LinearWork::max_value).collect(), cap),
        };
        for (side, values) in [("head", &paths.head), ("tail", &paths.tail)] {
            for threshold in top_thresholds(values, &score_work, score_cap, LITERAL_ROWS_PER_SIDE) {
                let mut work = LinearWork::default();
                for i in (0..n).filter(|&i| values[i] >= threshold) {
                    work.add(&works[i]);
                }
                if !work.has_literals() {
                    continue;
                }
                // cap * (makespan - threshold) >= work
                let name = format!("makespan_rows_{}_{}_{}", engine.name(), side, threshold);
                literal_rows.push(work_row(name, m, cap, threshold, &work));
            }
        }
    }

    added.literal_rows = literal_rows.len();
    let definitions = if mode == MakespanRows::FactoredStatic {
        factor_static_work(model, &mut added, &mut literal_rows, m, hint)
    } else {
        Vec::new()
    };
    for row in literal_rows.into_iter().chain(definitions) {
        added.add(model, row);
    }

    if mode != MakespanRows::Bucketed {
        return added;
    }

    // 3. Bucketed prefix/suffix rows.
    let max_head = paths.head.iter().copied().max().unwrap_or(0);
    let buckets = (max_head / BUCKET_CYCLES + 1) as usize;
    if buckets < 2 {
        return added;
    }
    added.buckets = buckets;
    let mut members: Vec<Vec<usize>> = vec![Vec::new(); buckets];
    for i in 0..n {
        members[(paths.head[i] / BUCKET_CYCLES) as usize].push(i);
    }
    let hinted_true = |b: BoolVar| hint(IntVar::from(b)).map(|h| h != 0);

    // prefix_end_k (k = 0..buckets-2): at least every finish term of buckets 0..=k.
    let mut prefix_end: Vec<IntVar> = Vec::new();
    let mut prefix_hint: Option<i64> = None;
    let mut min_tail = i64::MAX;
    for k in 0..buckets - 1 {
        let e = model.new_int_var_with_name([(0, horizon - 1)], format!("prefix_end_{}", k));
        added.new_vars += 1;
        if let Some(&prev) = prefix_end.last() {
            added.ge(model, format!("prefix_end_chain_{}", k), vec![(1, e), (-1, prev)], 0, None);
        }
        for &i in &members[k] {
            let t = &ctx.times[i];
            // (variable, cycles by which a reader can be early: a reader on the vselect path
            // may run in the multiply_add cycle of a select)
            let mut finish: Vec<(IntVar, i64)> = vec![(t.issue(), 0)];
            finish.extend(t.completion().map(|c| (c, 0)));
            finish.extend(t.fma_cycle().map(|f| (f, 1)));
            for (j, (v, early)) in finish.into_iter().enumerate() {
                added.ge(model, format!("prefix_end_{}_ge_op{}_{}", k, i, j), vec![(1, e), (-1, v)], 0, None);
                min_tail = min_tail.min((paths.tail[i] - early).max(0));
                if let Some(h) = hint(v) {
                    prefix_hint = Some(prefix_hint.map_or(h, |p| p.max(h)));
                }
            }
        }
        // The op whose finish term is the largest has at least min_tail cycles after it.
        let mt = if min_tail == i64::MAX { 0 } else { min_tail };
        added.ge(model, format!("makespan_ge_prefix_end_{}", k), vec![(1, m), (-1, e)], 1 + mt, None);
        if let Some(h) = prefix_hint {
            added.hints.push((e, h.clamp(0, horizon - 1)));
        }
        prefix_end.push(e);
    }
    // suffix_start_k (k = 1..buckets-1): at most every start of buckets k.. (created last
    // bucket first so each chain row refers to an existing variable).
    let mut suffix_start_rev: Vec<IntVar> = Vec::new();
    let mut suffix_hint: Option<i64> = None;
    for k in (1..buckets).rev() {
        let lo = k as i64 * BUCKET_CYCLES;
        let s = model.new_int_var_with_name([(lo, horizon - 1)], format!("suffix_start_{}", k));
        added.new_vars += 1;
        if let Some(&next) = suffix_start_rev.last() {
            added.ge(model, format!("suffix_start_chain_{}", k), vec![(1, next), (-1, s)], 0, None);
        }
        for &i in &members[k] {
            let t = &ctx.times[i];
            match t.shift() {
                Some(shift) => {
                    for (lane_i, &lane) in t.lanes().iter().enumerate() {
                        added.ge(model, format!("suffix_start_{}_le_op{}_lane{}", k, i, lane_i), vec![(1, lane), (-1, s)], 0, Some(shift));
                    }
                    added.ge(model, format!("suffix_start_{}_le_op{}", k, i), vec![(1, t.issue()), (-1, s)], 0, Some(!shift));
                    let start = match hinted_true(shift) {
                        Some(true) => t.lanes().iter().filter_map(|&l| hint(l)).min(),
                        Some(false) => hint(t.issue()),
                        None => None,
                    };
                    if let Some(h) = start {
                        suffix_hint = Some(suffix_hint.map_or(h, |p| p.min(h)));
                    }
                }
                None => {
                    added.ge(model, format!("suffix_start_{}_le_op{}", k, i), vec![(1, t.issue()), (-1, s)], 0, None);
                    if let Some(h) = hint(t.issue()) {
                        suffix_hint = Some(suffix_hint.map_or(h, |p| p.min(h)));
                    }
                }
            }
        }
        if let Some(h) = suffix_hint {
            added.hints.push((s, h.clamp(lo, horizon - 1)));
        }
        suffix_start_rev.push(s);
    }
    let suffix_start = |k: usize| suffix_start_rev[buckets - 1 - k];

    // Energy rows, the work of a prefix or suffix accumulated in chained auxiliaries.
    for engine in RowEngine::ALL {
        let cap = caps.of(engine);
        if cap <= 0 {
            continue;
        }
        let bucket_work: Vec<LinearWork> = members
            .iter()
            .map(|ms| {
                let mut w = LinearWork::default();
                for &i in ms {
                    if engine == RowEngine::Joint {
                        w.add(&LinearWork::constant(min_work(ctx.ops, i, engine, &ctx.classes)));
                    } else {
                        w.add(&op_work(ctx, i, engine));
                    }
                }
                w
            })
            .collect();
        let max_total: i64 = bucket_work.iter().map(LinearWork::max_value).sum();
        if max_total == 0 {
            continue;
        }
        let constant_only = bucket_work.iter().all(|w| !w.has_literals());
        let name = engine.name().replace('+', "_");
        for (side, range) in [("prefix", (0..buckets - 1).collect::<Vec<_>>()), ("suffix", (1..buckets).rev().collect())] {
            let mut acc = 0i64; // constant work so far
            let mut prev: Option<(IntVar, Option<i64>)> = None;
            for k in range {
                // Span rows: prefix: cap * (prefix_end_k + 1) >= work; suffix: cap * (makespan - suffix_start_k) >= work.
                let span: Vec<(i64, IntVar)> = if side == "prefix" {
                    vec![(cap, prefix_end[k])]
                } else {
                    vec![(cap, m), (-cap, suffix_start(k))]
                };
                let span_const = if side == "prefix" { cap } else { 0 };
                if constant_only {
                    acc += bucket_work[k].constant;
                    added.ge(model, format!("{}_energy_{}_{}", side, name, k), span, acc - span_const, None);
                    continue;
                }
                // aux_k = aux_prev + work_k
                let aux = model.new_int_var_with_name([(0, max_total)], format!("{}_work_{}_{}", side, name, k));
                added.new_vars += 1;
                let (bt, bc) = work_terms(&bucket_work[k], -1);
                let mut terms = vec![(1, aux)];
                if let Some((p, _)) = prev {
                    terms.push((-1, p));
                }
                terms.extend(bt);
                let negated: Vec<(i64, IntVar)> = terms.iter().map(|&(c, v)| (-c, v)).collect();
                // aux - prev - work_terms >= work_const and <= work_const
                added.ge(model, format!("{}_work_{}_{}_ge", side, name, k), terms, -bc, None);
                added.ge(model, format!("{}_work_{}_{}_le", side, name, k), negated, bc, None);
                let mut energy = span;
                energy.push((-1, aux));
                added.ge(model, format!("{}_energy_{}_{}", side, name, k), energy, -span_const, None);
                let aux_hint = match (prev, bucket_work[k].eval(hint)) {
                    (None, Some(w)) => Some(w),
                    (Some((_, Some(p))), Some(w)) => Some(p + w),
                    _ => None,
                };
                if let Some(h) = aux_hint {
                    added.hints.push((aux, h.clamp(0, max_total)));
                }
                prev = Some((aux, aux_hint));
            }
        }
    }
    added
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Operand, VReg};

    fn op(id: usize, engine: Engine, opcode: Opcode, deps: &[usize]) -> SsaOp {
        let mut o = SsaOp::new(id, engine, opcode, Some(VReg::scalar(id as u32)), vec![Operand::VReg(VReg::scalar(1000))]);
        o.dep_ids = deps.iter().copied().collect();
        o
    }

    /// With one tick between the load and store, the joint floor allows all
    /// seven adds (56 <= 60). VALU needs at least one shift and ALU permits at
    /// most one. Neither one-sided window would force that choice.
    #[cfg(feature = "cpsat")]
    #[test]
    fn encoding_windows_tie_demand_to_the_selected_engine() {
        use crate::cpsat_scheduler::op_times::{create_op_variables, OpKinds, TimeDomains};
        let mut ops = vec![op(0, Engine::Load, Opcode::Load, &[])];
        let adds: Vec<_> = (1..=7).collect();
        ops.extend(adds.iter().map(|&i| op(i, Engine::Valu, Opcode::Add, &[0])));
        ops.push(op(8, Engine::Store, Opcode::Store, &adds));
        let mut model = CpModelBuilder::default();
        let m = model.new_int_var([(3, 8)]);
        let times = Default::default();
        let vars = create_op_variables(
            &mut model, &ops,
            &TimeDomains { final_asap: &times, final_alap: &times, asap: &times, alap: &times, horizon: 4 },
            &OpKinds {
                shiftable_valu: &adds, eliminable_vbs: &[], const_choice_ops: &[],
                const_choice_n_way: &BTreeMap::new(), const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_ops: &[], select_choice_mode: Default::default(), cse_groups: None,
            },
            false,
        );
        let ctx = WorkContext {
            ops: &ops,
            times: &vars.times,
            classes: OpClasses { shiftable: &adds.iter().copied().collect(), eliminable_vbs: &HashSet::new() },
            const_choice: &vars.const_choice,
            const_choice_mode: ConstChoiceMode::Optimize,
        };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let result = add_makespan_rows(
            &mut model, &ctx, &ops, None, &caps, m, 2, true, 4, MakespanRows::EncodingWindows, &|_| None,
        );
        assert_eq!(result.static_bound.unwrap().bound, 3);
        assert_eq!((result.literal_rows, result.new_vars), (2, 0));
        // A certificate at seven already covers the maximum ALU demand
        // (56 slots in five ticks) as well as all seven possible VALU slots.
        let result_at_seven = add_makespan_rows(
            &mut model, &ctx, &ops, None, &caps, m, 7, true, 8, MakespanRows::EncodingWindows, &|_| None,
        );
        assert!(result_at_seven.rows.is_empty());
        for mask in 0..128u32 {
            let shifts = mask.count_ones() as i64;
            for span in [3, 4] {
                let violations = result.hint_violations(&|var| {
                    if var == m {
                        return Some(span);
                    }
                    let bit = adds.iter().position(|&i| IntVar::from(vars.times[i].shift().unwrap()) == var).unwrap();
                    Some(i64::from((mask >> bit) & 1))
                });
                assert_eq!(violations.contains(&"makespan_window_valu_1_1".to_string()), 7 - shifts > 6 * (span - 2));
                assert_eq!(violations.contains(&"makespan_window_alu_1_1".to_string()), 8 * shifts > 12 * (span - 2));
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn engine_load_preserves_presence_and_makespan_assignments() {
        use cp_sat::proto::{constraint_proto::Constraint, CpSolverStatus, SatParameters};
        use std::ops::Not;

        let mut template = CpModelBuilder::default();
        let shifted = template.new_bool_var();
        let implementation = template.new_bool_var();
        let makespan = template.new_int_var([(1, 3)]);
        let intervals: Vec<_> = [
            None, Some(shifted), Some(shifted.not()), Some(shifted), Some(implementation), Some(implementation),
        ].into_iter().map(|guard| {
            let cycle = template.new_int_var([(0, 2)]);
            template.add_le(LinearExpr::from(cycle) + 1, makespan);
            match guard {
                Some(guard) => template.new_optional_fixed_size_interval_var(cycle, 1, guard),
                None => template.new_fixed_size_interval_var(cycle, 1),
            }
        }).collect();
        // A calendar reservation can outlive makespan. It remains in the cumulative only.
        let exterior = template.new_fixed_size_interval_var(4, 1);
        template.add_cumulative(intervals.iter().copied().chain([exterior]), [1; 7], 2);

        let mut candidate = CpModelBuilder::default();
        *candidate.proto_mut() = template.proto().clone();
        let load = EngineLoad::collect(&candidate, Engine::Alu, 2, intervals);
        assert!(load.add_row(&mut candidate, makespan));
        let generated = candidate.proto().constraints.last().unwrap();
        let Some(Constraint::Linear(generated)) = &generated.constraint else {
            panic!("expected a workload inequality");
        };
        assert_eq!(generated.vars, [shifted.index(), implementation.index(), makespan.index()]);
        assert_eq!(generated.coeffs, [-1, -2, 2]);
        assert_eq!(generated.domain, [2, i64::MAX]);
        assert_eq!(candidate.proto().variables.len(), template.proto().variables.len());

        let parameters = SatParameters {
            num_workers: Some(1),
            max_deterministic_time: Some(1.0),
            ..Default::default()
        };
        for shifted_value in 0..=1 {
            for implementation_value in 0..=1 {
                for span in 1..=3 {
                    let expected = if 2 + shifted_value + 2 * implementation_value <= 2 * span {
                        CpSolverStatus::Optimal
                    } else {
                        CpSolverStatus::Infeasible
                    };
                    for arm in [&template, &candidate] {
                        let mut fixed = CpModelBuilder::default();
                        *fixed.proto_mut() = arm.proto().clone();
                        fixed.add_eq(shifted, shifted_value);
                        fixed.add_eq(implementation, implementation_value);
                        fixed.add_eq(makespan, span);
                        assert_eq!(fixed.solve_with_parameters(&parameters).status(), expected);
                    }
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn pooled_engine_rows_preserve_complete_assignments() {
        use cp_sat::proto::{constraint_proto::Constraint, CpSolverStatus, SatParameters};
        use std::ops::Not;

        let mut baseline = CpModelBuilder::default();
        let shifted = baseline.new_bool_var();
        let alternate = baseline.new_bool_var();
        let makespan = baseline.new_int_var([(1, 4)]);
        let mut issue = |presence| {
            let cycle = baseline.new_int_var([(0, 3)]);
            baseline.add_le(LinearExpr::from(cycle) + 1, makespan);
            match presence {
                Some(guard) => baseline.new_optional_fixed_size_interval_var(cycle, 1, guard),
                None => baseline.new_fixed_size_interval_var(cycle, 1),
            }
        };
        let alu: Vec<_> = std::iter::once(None).chain(std::iter::repeat_n(Some(shifted), VLEN)).map(&mut issue).collect();
        let valu = [issue(Some(shifted.not())), issue(Some(alternate.not()))];
        let flow = [issue(Some(alternate)), issue(Some(alternate))];
        // The ALU reservation is in the cumulative but outside the elapsed program.
        let exterior = baseline.new_fixed_size_interval_var(5, 1);
        baseline.add_cumulative(alu.iter().copied().chain([exterior]), vec![1; alu.len() + 1], 3);
        baseline.add_cumulative(valu, [1, 1], 2);
        baseline.add_cumulative(flow, [1, 1], 2);
        let loads = [
            EngineLoad::collect(&baseline, Engine::Alu, 3, alu),
            EngineLoad::collect(&baseline, Engine::Valu, 2, valu),
            EngineLoad::collect(&baseline, Engine::Flow, 2, flow),
        ];
        let mut candidate = CpModelBuilder::default();
        *candidate.proto_mut() = baseline.proto().clone();
        for (name, price) in [("arithmetic", 0), ("weighted", 3)] {
            let mut weights = vec![(Engine::Alu, 1), (Engine::Valu, VLEN as i64)];
            if price > 0 {
                weights.push((Engine::Flow, price));
            }
            assert!(EngineLoad::add_pooled_row(&loads, &weights, &mut candidate, makespan, name).unwrap());
            let row = candidate.proto().constraints.last().unwrap();
            let Some(Constraint::Linear(row)) = &row.constraint else {
                panic!("expected a linear load row");
            };
            assert_eq!(row.vars, [alternate.index(), makespan.index()], "shift flag must cancel");
            assert_eq!(row.coeffs, [VLEN as i64 - 2 * price, 3 + 2 * VLEN as i64 + 2 * price]);
            assert_eq!(row.domain, [1 + 2 * VLEN as i64, i64::MAX]);
        }

        for (part, price) in [(Engine::Store, 1), (Engine::Flow, -1), (Engine::Flow, i64::MAX)] {
            assert!(EngineLoad::add_pooled_row(&loads, &[(part, price)], &mut candidate, makespan, "invalid").is_err());
        }
        let parameters = SatParameters {
            num_workers: Some(1),
            max_deterministic_time: Some(1.0),
            ..Default::default()
        };
        for shifted_value in 0..=1 {
            for alternate_value in 0..=1 {
                for span in 1..=4 {
                    let mut fixed = CpModelBuilder::default();
                    *fixed.proto_mut() = baseline.proto().clone();
                    fixed.add_eq(shifted, shifted_value);
                    fixed.add_eq(alternate, alternate_value);
                    fixed.add_eq(makespan, span);
                    let original = fixed.solve_with_parameters(&parameters);
                    let mut checked = CpModelBuilder::default();
                    *checked.proto_mut() = candidate.proto().clone();
                    checked.add_eq(shifted, shifted_value);
                    checked.add_eq(alternate, alternate_value);
                    checked.add_eq(makespan, span);
                    if original.status() == CpSolverStatus::Optimal {
                        let assignment = &original.solution;
                        assert_eq!(assignment.len(), baseline.proto().variables.len());
                        for (var, &word) in checked.proto_mut().variables.iter_mut().zip(assignment) {
                            var.domain = vec![word, word];
                        }
                    }
                    assert_eq!(checked.solve_with_parameters(&parameters).status(), original.status());
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn factored_static_preserves_each_row_and_reduced_optimum() {
        use cp_sat::proto::{CpSolverStatus, SatParameters};

        let build = |factored| {
            let mut model = CpModelBuilder::default();
            let m = model.new_int_var([(0, 30)]);
            let xs: Vec<IntVar> = (0..3).map(|_| model.new_bool_var().into()).collect();
            let fixed = model.new_int_var([(1, 1)]);
            let mut rows: Vec<_> = [(1, 1, 11), (-1, 1, 8), (2, -1, 13)]
                .into_iter()
                .enumerate()
                .map(|(index, (coeff, fixed_coeff, rhs))| Row {
                    name: format!("literal_{index}"),
                    terms: [(1, m), (fixed_coeff, fixed)].into_iter().chain(xs.iter().map(|&x| (coeff, x))).collect(),
                    domain: (rhs, i64::MAX),
                    enforce: None,
                })
                .collect();
            // Its coefficient in the first row is still 1 after combining duplicates.
            rows[0].terms.extend([(2, xs[0]), (-2, xs[0])]);
            model.add_ge(xs.iter().copied().collect::<LinearExpr>(), 1);
            let hint = |var| {
                if var == m {
                    Some(10)
                } else if var == xs[2] {
                    Some(0)
                } else {
                    Some(1)
                }
            };
            let mut added = AddedRows::default();
            if factored {
                let original = rows.clone();
                let definitions = factor_static_work(&mut model, &mut added, &mut rows, m, &hint);
                assert_eq!(definitions.len(), 1);
                assert_eq!(added.factored_nonzeros_saved, 4);
                let (aux, aux_hint) = added.hints[0];
                assert_eq!(aux_hint, 2);
                assert_eq!(model.proto().variables[aux.index() as usize].domain, [0, 3]);
                assert_eq!(definitions[0].domain, (0, 0));
                assert!(definitions[0].terms.iter().all(|&(_, var)| var != fixed));
                for assignment in 0u8..8 {
                    let value = |var| {
                        if var == aux {
                            i64::from(assignment.count_ones())
                        } else if let Some(index) = xs.iter().position(|&x| x == var) {
                            i64::from((assignment >> index) & 1)
                        } else {
                            hint(var).unwrap()
                        }
                    };
                    let lhs = |row: &Row| row.terms.iter().map(|&(c, var)| c * value(var)).sum::<i64>();
                    assert_eq!(lhs(&definitions[0]), 0);
                    for (before, after) in original.iter().zip(&rows) {
                        assert_eq!((&before.name, before.domain, lhs(before)), (&after.name, after.domain, lhs(after)));
                    }
                }
                rows.extend(definitions);
            }
            for row in rows {
                added.add(&mut model, row);
            }
            assert!(added.hint_violations(&hint).is_empty());
            for var in xs.iter().copied().chain([m, fixed]) {
                model.add_hint(var, hint(var).unwrap());
            }
            for (aux, hint_value) in added.hints {
                model.add_hint(aux, hint_value);
            }
            model.minimize(m);
            let solution = model.solve_with_parameters(&SatParameters {
                num_workers: Some(1),
                max_deterministic_time: Some(0.2),
                ..Default::default()
            });
            assert_eq!(solution.status(), CpSolverStatus::Optimal);
            m.solution_value(&solution)
        };
        assert_eq!(build(false), 10);
        assert_eq!(build(true), 10);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn factored_static_skips_equal_columns_without_savings() {
        let mut model = CpModelBuilder::default();
        let m = model.new_int_var([(0, 30)]);
        let terms: Vec<_> = [(1, m)].into_iter().chain((0..3).map(|_| (1, model.new_bool_var().into()))).collect();
        let mut rows = [
            Row { name: "head".into(), terms: terms.clone(), domain: (1, i64::MAX), enforce: None },
            Row { name: "tail".into(), terms: terms.clone(), domain: (2, i64::MAX), enforce: None },
        ];
        let mut added = AddedRows::default();
        assert!(factor_static_work(&mut model, &mut added, &mut rows, m, &|_| None).is_empty());
        assert!(rows.iter().all(|row| row.terms == terms));
        assert_eq!(added.new_vars, 0);
        assert_eq!(added.factored_nonzeros_saved, 0);
        assert!(added.hints.is_empty());
    }

    /// Heads count the longest path, tails exclude the op's own cycle, and an eliminable
    /// vbroadcast passes its head on with latency 0.
    #[test]
    fn test_static_paths() {
        let ops = vec![
            op(0, Engine::Load, Opcode::Load, &[]),
            op(1, Engine::Valu, Opcode::Vbroadcast, &[0]),
            op(2, Engine::Valu, Opcode::Add, &[1]),
            op(3, Engine::Store, Opcode::Store, &[2]),
        ];
        let p = static_paths(&ops, &HashSet::new());
        assert_eq!(p.head, vec![0, 1, 2, 3]);
        assert_eq!(p.tail, vec![3, 2, 1, 0]);
        let p = static_paths(&ops, &[1].into_iter().collect());
        assert_eq!(p.head, vec![0, 1, 1, 2]);
        assert_eq!(p.tail, vec![2, 1, 1, 0]);
    }

    #[test]
    fn projected_floor_agrees_with_the_existing_floor_without_choices() {
        let empty = HashSet::new();
        let ops = vec![
            op(0, Engine::Load, Opcode::Load, &[]),
            op(1, Engine::Valu, Opcode::Vbroadcast, &[0]),
            op(2, Engine::Valu, Opcode::Add, &[1]),
            op(3, Engine::Store, Opcode::Store, &[2]),
        ];
        let zero_latency = HashSet::from([1]);
        let shiftable = HashSet::from([2]);
        let classes = OpClasses { shiftable: &shiftable, eliminable_vbs: &zero_latency };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let paths = static_paths(&ops, &zero_latency);
        let projected = projected_paths(&ops, Some(&Expansion {
            optional: vec![None; ops.len()],
            ..Default::default()
        }), &empty, &zero_latency).unwrap();
        assert_eq!(paths.head, projected.head);
        assert_eq!(paths.tail, projected.tail);
        assert_eq!(
            static_bound(&ops, &paths, &classes, &caps),
            projected_bound(&ops, &projected, &classes, &caps, None, &empty),
        );
    }

    #[test]
    fn projected_paths_stay_inside_one_form() {
        let ops = vec![
            op(0, Engine::Load, Opcode::Load, &[]),
            op(1, Engine::Load, Opcode::Load, &[0]),
            op(2, Engine::Load, Opcode::Load, &[1]),
            op(3, Engine::Load, Opcode::Load, &[2, 4]),
            op(4, Engine::Load, Opcode::Load, &[0]),
            op(5, Engine::Load, Opcode::Load, &[3]),
            op(6, Engine::Load, Opcode::Load, &[3]),
            op(7, Engine::Load, Opcode::Load, &[6]),
            op(8, Engine::Load, Opcode::Load, &[7]),
        ];
        let expansion = Expansion {
            optional: vec![
                None,
                Some(Optional::Impl { g: 0, k: 0 }), Some(Optional::Impl { g: 0, k: 0 }),
                None,
                Some(Optional::Impl { g: 0, k: 1 }),
                Some(Optional::Impl { g: 1, k: 0 }), Some(Optional::Impl { g: 1, k: 1 }),
                Some(Optional::Producer { readers: vec![8] }),
                None,
            ],
            ..Default::default()
        };
        let paths = projected_paths(&ops, Some(&expansion), &HashSet::from([8]), &HashSet::new()).unwrap();
        assert_eq!(paths.head, [0, 1, 2, 0, 1, 1, 1, 0, 0]);
        assert_eq!(paths.tail, [0, 2, 1, 0, 1, 0, 0, 0, 0]);
    }

    #[test]
    fn projected_joins_match_or_relax_every_selected_dag() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
        let group = || AltGroup {
            inline_ops: vec![], outputs: vec![], address_bindings: vec![],
            conditional_scratch_input: None,
            implementations: (0..2).map(|_| AltImpl { name: String::new(), ops: vec![], outputs: vec![] }).collect(),
        };
        let expansion = Expansion {
            optional: vec![
                None, Some(Optional::Impl { g: 0, k: 0 }), Some(Optional::Impl { g: 0, k: 1 }),
                None, Some(Optional::Impl { g: 1, k: 0 }), Some(Optional::Impl { g: 1, k: 1 }), None,
            ],
            groups: vec![group(), group()], ..Default::default()
        };
        let edges = [(0,1), (0,2), (1,3), (2,3), (3,4), (3,5), (4,6), (5,6)];
        let empty = HashSet::new();
        for mask in 0..1 << edges.len() {
            let mut ops: Vec<_> = (0..7).map(|id| op(id, Engine::Load, Opcode::Load, &[])).collect();
            for (bit, &(source, target)) in edges.iter().enumerate() {
                if mask & (1 << bit) != 0 { ops[target].dep_ids.insert(source); }
            }
            let inferred = projected_paths(&ops, Some(&expansion), &empty, &empty).unwrap();
            for first in 0..2 {
                for second in 0..2 {
                    let active = [true, first == 0, first == 1, true, second == 0, second == 1, true];
                    let exact = dependency_paths(&ops, &empty, None, |p, s| active[p] && active[s]).unwrap();
                    for i in 0..7 {
                        if active[i] {
                            assert!(inferred.head[i] <= exact.head[i] && inferred.tail[i] <= exact.tail[i]);
                        }
                    }
                }
            }
            if mask == (1 << edges.len()) - 1 {
                assert_eq!((inferred.head[6], inferred.tail[0]), (4, 4));
                let omitted = HashSet::from([1]);
                let relaxed = projected_paths(&ops, Some(&expansion), &omitted, &empty).unwrap();
                assert_eq!((relaxed.head[6], relaxed.tail[0]), (2, 0));
            }
        }
    }

    /// Direct enumeration is small enough here to check the full witness, including
    /// ties after rounding. Mix duplicated thresholds, absent forms and weighted
    /// vector work with mandatory nodes, omitted nodes and optional producers.
    #[test]
    fn sweep_matches_every_window_on_small_instances() {
        use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
        let group = |count| AltGroup {
            inline_ops: vec![], outputs: vec![], address_bindings: vec![],
            conditional_scratch_input: None,
            implementations: (0..count).map(|_| AltImpl { name: String::new(), ops: vec![], outputs: vec![] }).collect(),
        };
        let mut seed = 11u32;
        let mut draw = |limit| {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 8) as usize % limit
        };
        let empty = HashSet::new();
        let classes = OpClasses { shiftable: &empty, eliminable_vbs: &empty };
        for _ in 0..256 {
            let n = draw(24) + 1;
            let ops: Vec<_> = (0..n).map(|i| {
                op(i, [Engine::Load, Engine::Valu, Engine::Alu][draw(3)], Opcode::Add, &[])
            }).collect();
            let paths = StaticPaths {
                head: (0..n).map(|_| draw(6) as i64).collect(),
                tail: (0..n).map(|_| draw(7) as i64).collect(),
            };
            let expansion = Expansion {
                groups: vec![group(2), group(3)],
                optional: (0..n).map(|_| match draw(8) {
                    0 => Some(Optional::Producer { readers: vec![] }),
                    1..=3 => Some(Optional::Impl { g: 0, k: draw(2) }),
                    4..=6 => Some(Optional::Impl { g: 1, k: draw(3) }),
                    _ => None,
                }).collect(),
                ..Default::default()
            };
            let omitted: HashSet<_> = (0..n).filter(|_| draw(9) == 0).collect();
            let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
            for exp in [None, Some(&expansion)] {
                let mut expected: Option<StaticBound> = None;
                for engine in RowEngine::ALL {
                    let capacity = caps.of(engine);
                    for t in 0..6 {
                        for q in 0..7 {
                            let mut mandatory = 0;
                            let mut forms = [[0i64; 3]; 2];
                            for i in 0..n {
                                if paths.head[i] < t || paths.tail[i] < q || omitted.contains(&i) {
                                    continue;
                                }
                                let slots = min_work(&ops, i, engine, &classes);
                                match exp.and_then(|e| e.optional[i].as_ref()) {
                                    None => mandatory += slots,
                                    Some(Optional::Impl { g, k }) => forms[*g][*k] += slots,
                                    Some(Optional::Producer { .. }) => {}
                                }
                            }
                            let work = mandatory + forms[0][0].min(forms[0][1]) + forms[1].iter().min().unwrap();
                            let bound = t + q + (work + capacity - 1) / capacity;
                            if work > 0 && expected.is_none_or(|b| bound > b.bound) {
                                expected = Some(StaticBound { bound, t, q, work, capacity, engine });
                            }
                        }
                    }
                }
                assert_eq!(projected_bound(&ops, &paths, &classes, &caps, exp, &omitted), expected);
            }
        }
    }

    /// One op: makespan 1 (tail 0, head 0, one slot), not 2.
    #[test]
    fn test_static_bound_single_op() {
        let ops = vec![op(0, Engine::Alu, Opcode::Add, &[])];
        let empty = HashSet::new();
        let classes = OpClasses { shiftable: &empty, eliminable_vbs: &empty };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let p = static_paths(&ops, &empty);
        assert_eq!(static_bound(&ops, &p, &classes, &caps).map(|b| b.bound), Some(1));
    }

    #[test]
    fn long_chain_uses_the_floor_and_cycles_skip_it() {
        let empty = HashSet::new();
        let mut ops = vec![op(0, Engine::Load, Opcode::Load, &[])];
        for i in 1..10_000 {
            ops.push(op(i, Engine::Load, Opcode::Load, &[i - 1]));
        }
        let classes = OpClasses { shiftable: &empty, eliminable_vbs: &empty };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let paths = static_paths(&ops, &empty);
        assert_eq!(static_bound(&ops, &paths, &classes, &caps).unwrap().bound, 10_000);
        ops[0].dep_ids.insert(1);
        assert!(dependency_paths(&ops[..2], &empty, None, |_, _| true).is_none());
    }

    /// Two chained loads, then four loads that need both: the four start at cycle 2 and need
    /// two cycles on two load slots, so the bound is 2 + 2 = 4, above the global ceil(6/2) = 3.
    #[test]
    fn test_static_bound_head_window() {
        let mut ops = vec![op(0, Engine::Load, Opcode::Load, &[]), op(1, Engine::Load, Opcode::Load, &[0])];
        for i in 2..6 {
            ops.push(op(i, Engine::Load, Opcode::Load, &[1]));
        }
        let empty = HashSet::new();
        let classes = OpClasses { shiftable: &empty, eliminable_vbs: &empty };
        let caps = RowCaps { valu: 6, alu: 12, load: 2, store: 2, flow: 1 };
        let p = static_paths(&ops, &empty);
        let b = static_bound(&ops, &p, &classes, &caps).unwrap();
        // head >= 1 (five loads, 1 + 3) ties with head >= 2 (2 + 2); the first one found is kept.
        assert_eq!((b.bound, b.engine, b.t, b.q), (4, RowEngine::Load, 1, 0));
    }
}
