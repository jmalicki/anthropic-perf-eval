//! The critical-path rewrites R16 to R19 (docs/CRITICAL_PATH.md) as rules on a finished SSA
//! program. The emitter options `--reassociate-gather-xor`, `--index-early-terms` and
//! `--select-xor-pushdown` write the same programs directly. The rules read no emitter state.
//!
//! Each rule shortens a dependency chain by regrouping ops; none needs a precondition on the
//! program's inputs. The identities are on 32-bit words, for any operand values
//! (`verification/rewrites.py`):
//!
//! * **`reassociate-gather-xor`** (R16-gather-xor-reassociation): `val ^ (node ^ K) = (val ^ K)
//!   ^ node`.
//!   - Match: a vector XOR `r = val ^ x` whose operand `x = node ^ K` is a vector XOR read by
//!     `r` only, where `node` is a gathered vector: a vector group without a definer of its
//!     own, every lane written by a load. `K` is the other operand, whatever it is.
//!   - Replace: `t = val ^ K` and `r = t ^ node` where `r` was; `x` is removed. One XOR
//!     follows the gather loads instead of two; same op count.
//! * **`index-early-final`, `index-early-first-gather`** (R17-index-early-terms): `V - (2p + b)
//!   = (p * (-2) + V) - b`.
//!   - Match: a vector SUB `o = V - n` with `n = multiply_add(p, 2, b)` (factors in either
//!     order, 2 a broadcast constant). Which SUBs are rewritten is a choice of sites, read
//!     from the ops: *final*, every reader of `o` is a store (the final index conversion);
//!     *first gather*, `o` is a gather address (decomposed into lanes, every reader a load)
//!     and no gather address is computed from `p` (as `V' - p`, or in the early form this
//!     rule writes), i.e. the round that produced `n` did not gather.
//!     `index-early-first-gather` rewrites both kinds, as `--index-early-terms first-gather`
//!     does.
//!   - Replace: `m = multiply_add(p, -2, V)` and `o = m - b` where `o` was. `n` stays if
//!     something else reads it and dies otherwise. The vector constant -2 is created before
//!     the first site (or reused).
//! * **`select-xor-pushdown-first-pass`, `select-xor-pushdown-all`** (R18-select-xor-pushdown):
//!   `val ^ sel(c, a, b) = sel(c, val ^ a, val ^ b)`.
//!   - Match: a vector XOR `r = val ^ s` whose operand `s` is a `SelectChoice` read by `r`
//!     only. `c` keeps its role as the condition, so the new select needs of it exactly what
//!     the old one did (0 or 1 in every lane for the multiply-add lowering).
//!   - Replace: `x_a = val ^ a`, `x_b = val ^ b`, `r = SelectChoice(c, x_a, x_b)` where `r`
//!     was; `s` is removed. The new select has no precomputed delta (a delta of `s` belongs to
//!     `a` and `b`), so its multiply-add lowering subtracts.
//!   - An XOR that is itself an input of a select is left alone, so the XOR goes one level
//!     down and applying the rule twice changes nothing more.
//!   - An XOR of a select with a broadcast is not a site. Standard cached selection XORs the
//!     deferred constant into the selected node (`sel ^ K`) and the round XOR reads that; the
//!     rule leaves it alone, as `--select-xor-pushdown` (an error with standard selection) does.
//!   - `first-pass` rewrites only sites whose round label is at most the forest height (the
//!     rounds up to the first wrap). The label is the emitter's tag: it chooses among sites
//!     that are all valid, nothing else depends on it, and an untagged site is not rewritten.
//!
//! * **`early-branch-bit`** (R19): recover the lazy hash parity from a different
//!   multiply_add of the stage-4 input. The branch bit can reach the existing load address
//!   arithmetic without waiting for the final hash XOR.
//!
//! In these rules the rewritten op keeps its VReg, labels, trace id and `keep_live`, so no
//! reader is rewired; ops the rewrite removes or makes dead must not be kept live, traced or
//! part of a vector group, or the site is rejected. Sites are matched on the original program
//! and applied together, so a site that reads or edits an op an earlier accepted site removes
//! or edits is rejected too (`Overlap`); the emitter writes no such pair.

use std::collections::{BTreeMap, BTreeSet};

use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VarType, VLEN};

use super::super::{config::HASH_STAGES, SsaProgram};
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::rule::{AlternativeSpec, Fact, FactSource, Proposal, Rejection, Rule};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::ValueFacts;

/// Rule ids (the `--transform` spellings).
pub const GATHER_XOR_RULE: &str = "reassociate-gather-xor";
/// Rule id of R17 on the final index conversion.
pub const INDEX_EARLY_FINAL_RULE: &str = "index-early-final";
/// Rule id of R17 on the final index conversion and each group's first gather.
pub const INDEX_EARLY_FIRST_GATHER_RULE: &str = "index-early-first-gather";
/// Rule id of R18 in the first pass.
pub const SELECT_XOR_FIRST_PASS_RULE: &str = "select-xor-pushdown-first-pass";
/// Rule id of R18 in every round.
pub const SELECT_XOR_ALL_RULE: &str = "select-xor-pushdown-all";

/// Alternatives of a gather XOR site.
pub const GATHER_XOR_ALTERNATIVES: [AlternativeSpec; 2] = [
    AlternativeSpec { name: "node-first", proofs: &[] },
    AlternativeSpec {
        name: "value-first",
        proofs: &["R16-gather-xor-reassociation-general", "R16-gather-xor-reassociation"],
    },
];
/// Alternatives of an index term site.
pub const INDEX_EARLY_ALTERNATIVES: [AlternativeSpec; 2] = [
    AlternativeSpec { name: "late", proofs: &[] },
    AlternativeSpec { name: "early", proofs: &["R17-index-early-terms"] },
];
/// Alternatives of a select XOR site.
pub const SELECT_XOR_ALTERNATIVES: [AlternativeSpec; 2] = [
    AlternativeSpec { name: "xor-after", proofs: &[] },
    AlternativeSpec { name: "xor-before", proofs: &["R18-select-xor-pushdown"] },
];

/// -2 as a 32-bit word.
const MINUS_TWO: i64 = 0xFFFF_FFFE;

fn reject<T>(s: &str) -> Result<T, Rejection> {
    Err(Rejection(s.to_string()))
}

/// The two VReg operands of a binary vector op with opcode `opcode` and a destination.
fn binary(op: &SsaOp, opcode: Opcode) -> Option<(VReg, [VReg; 2])> {
    if op.engine != Engine::Valu || op.opcode != opcode || op.srcs.len() != 2 {
        return None;
    }
    Some((op.dest?, [op.srcs[0].as_vreg()?, op.srcs[1].as_vreg()?]))
}

/// Why op `idx` (its value `v`) cannot be removed by a rewrite, if so.
fn not_removable(graph: &SsaGraph, idx: usize, v: VReg, name: &str) -> Option<String> {
    let op = &graph.ops[idx];
    if graph.is_redefined(v) {
        Some(format!("{} is defined more than once (not single assignment)", name))
    } else if graph.is_kept_live(v) {
        Some(format!("{} (or a lane of it) is kept live by another op", name))
    } else if op.keep_live.as_ref().map_or(false, |k| !k.is_empty()) {
        Some(format!("{} carries keep_live", name))
    } else if op.trace_id.is_some() {
        Some(format!("{} carries a trace id", name))
    } else if graph.group_lanes(v).is_some() || graph.element_of(v).is_some() {
        Some(format!("{} belongs to a vector group", name))
    } else {
        None
    }
}

/// Whether `v` is a gathered vector: a vector group with no definer of its own whose lanes
/// are each written by a load.
fn is_gathered(graph: &SsaGraph, v: VReg) -> bool {
    graph.def_index(v).is_none()
        && graph.group_lanes(v).map_or(false, |ls| {
            !ls.is_empty() && ls.iter().all(|&l| graph.def_op(l).map_or(false, |o| o.reads_memory()))
        })
}

/// Whether op `idx` computes a gather address: its vector is decomposed into lanes and every
/// reader is a load.
fn is_gather_address(graph: &SsaGraph, idx: usize) -> bool {
    let Some(v) = graph.ops[idx].dest else { return false };
    let readers = graph.readers(idx);
    graph.group_lanes(v).is_some() && !readers.is_empty() && readers.iter().all(|&r| graph.ops[r].reads_memory())
}

/// `(p, b)` if `v` is `multiply_add(p, k, b)` with `k` the broadcast constant `factor`
/// (factors in either order) and `v` has one definer.
fn fma_with_multiplier(graph: &SsaGraph, v: VReg, factor: i64) -> Option<(VReg, VReg)> {
    let u = graph.def_op(v).filter(|_| !graph.is_redefined(v))?;
    if u.engine != Engine::Valu || u.opcode != Opcode::MultiplyAdd || u.srcs.len() != 3 {
        return None;
    }
    let (f0, f1, addend) = (u.srcs[0].as_vreg()?, u.srcs[1].as_vreg()?, u.srcs[2].as_vreg()?);
    match (graph.broadcast_const(f0), graph.broadcast_const(f1)) {
        (_, Some(k)) if k == factor => Some((f0, addend)),
        (Some(k), _) if k == factor => Some((f1, addend)),
        _ => None,
    }
}

/// Whether some gather address is computed from the index `n`: `V - n`, or its early form
/// `multiply_add(p, -2, V) - b` for `n = multiply_add(p, 2, b)` (what this rule writes).
fn feeds_gather_address(graph: &SsaGraph, n: VReg) -> bool {
    let Some(def) = graph.def_index(n) else { return false };
    let direct = graph
        .readers(def)
        .iter()
        .any(|&r| is_gather_address(graph, r) && binary(&graph.ops[r], Opcode::Sub).map_or(false, |(_, s)| s[1] == n));
    if direct {
        return true;
    }
    let Some((p, b)) = fma_with_multiplier(graph, n, 2) else { return false };
    let Some(bit_def) = graph.def_index(b) else { return false };
    graph.readers(bit_def).iter().any(|&r| {
        is_gather_address(graph, r)
            && binary(&graph.ops[r], Opcode::Sub).map_or(false, |(_, s)| {
                s[1] == b && fma_with_multiplier(graph, s[0], MINUS_TWO).map_or(false, |(q, _)| q == p)
            })
    })
}

fn proposals(graph: &SsaGraph, pred: impl Fn(&SsaOp) -> bool) -> Vec<Proposal> {
    graph
        .ops
        .iter()
        .enumerate()
        .filter(|(_, op)| pred(op))
        .map(|(i, op)| Proposal {
            region_id: op.region.map(|t| t.id),
            round: op.region.and_then(|t| t.round),
            group: op.region.and_then(|t| t.group),
            depth: op.region.and_then(|t| t.depth),
            ops: vec![i],
        })
        .collect()
}

fn find<R: Rule>(rule: &R, graph: &SsaGraph) -> (Vec<R::Site>, BTreeMap<String, usize>) {
    find_with(rule.propose(graph), |p| rule.match_site(graph, p))
}

fn find_with<T>(
    proposals: Vec<Proposal>,
    match_site: impl Fn(&Proposal) -> Result<T, Rejection>,
) -> (Vec<T>, BTreeMap<String, usize>) {
    let mut sites = Vec::new();
    let mut rejected: BTreeMap<String, usize> = BTreeMap::new();
    for p in proposals {
        match match_site(&p) {
            Ok(site) => sites.push(site),
            Err(e) => *rejected.entry(e.0).or_default() += 1,
        }
    }
    (sites, rejected)
}

// ============================================================================
// R16: reassociate the gather XOR
// ============================================================================

/// Rule `reassociate-gather-xor`.
#[derive(Clone, Copy, Debug, Default)]
pub struct GatherXorRule;

/// A matched site of `GatherXorRule`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GatherXorSite {
    /// `r = val ^ x`.
    pub xor: usize,
    /// `x = node ^ K`.
    pub inner: usize,
    /// The value.
    pub val: VReg,
    /// The gathered node vector.
    pub node: VReg,
    /// The other operand of `x`.
    pub k: VReg,
    /// Position of `x` among the operands of `r` (0 or 1).
    pub inner_pos: usize,
    /// Facts the match relies on.
    pub facts: Vec<Fact>,
}

impl Rule for GatherXorRule {
    type Site = GatherXorSite;

    fn id(&self) -> &'static str {
        GATHER_XOR_RULE
    }

    fn alternatives(&self) -> &'static [AlternativeSpec] {
        &GATHER_XOR_ALTERNATIVES
    }

    /// Every vector XOR, in op order.
    fn propose(&self, graph: &SsaGraph) -> Vec<Proposal> {
        proposals(graph, |op| op.engine == Engine::Valu && op.opcode == Opcode::Xor)
    }

    fn match_site(&self, graph: &SsaGraph, proposal: &Proposal) -> Result<GatherXorSite, Rejection> {
        let Some(&i) = proposal.ops.first() else { return reject("empty proposal") };
        let Some((r, srcs)) = binary(&graph.ops[i], Opcode::Xor) else { return reject("not a binary vector xor") };
        if graph.is_redefined(r) {
            return reject("r is defined more than once (not single assignment)");
        }
        // The operand that is `node ^ K`; the last one if both are (the emitter writes
        // `val ^ x`).
        let mut reason = "no operand is a gathered node xor another value".to_string();
        let mut found = None;
        for pos in [1usize, 0] {
            let Some(inner) = graph.def_index(srcs[pos]) else { continue };
            let Some((_, xs)) = binary(&graph.ops[inner], Opcode::Xor) else { continue };
            let (node, k) = match (is_gathered(graph, xs[0]), is_gathered(graph, xs[1])) {
                (true, false) => (xs[0], xs[1]),
                (false, true) => (xs[1], xs[0]),
                // Two gathered operands: nothing arrives early, nothing to gain.
                _ => continue,
            };
            if srcs[0] == srcs[1] {
                return reject("both operands are the same value");
            }
            if graph.readers(inner) != [i] {
                reason = "the node xor has other readers".into();
                continue;
            }
            if let Some(why) = not_removable(graph, inner, srcs[pos], "the node xor") {
                reason = why;
                continue;
            }
            found = Some((pos, inner, node, k));
            break;
        }
        let (pos, inner, node, k) = found.ok_or(Rejection(reason))?;
        Ok(GatherXorSite {
            xor: i,
            inner,
            val: srcs[1 - pos],
            node,
            k,
            inner_pos: pos,
            facts: vec![
                Fact {
                    name: "gathered",
                    value: "node is a vector group written lane by lane by loads".into(),
                    source: FactSource::Structure,
                },
                Fact {
                    name: "single_use",
                    value: "node ^ K is read by the value xor only".into(),
                    source: FactSource::Structure,
                },
            ],
        })
    }
}

/// Rewrite every `reassociate-gather-xor` site of `program` chosen by `select`.
///
/// # Arguments
/// * `program` - A finished program (before dependency computation).
/// * `rule` - The rule.
/// * `select` - Which matched sites to rewrite (`|_| true` for all).
///
/// # Returns
/// The rewritten program and the report; the program is unchanged when nothing matched or
/// the surgery refused it (`RuleReport::refused`).
pub fn apply_gather_xor(
    program: SsaProgram,
    rule: &GatherXorRule,
    select: impl Fn(&GatherXorSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let (sites, mut rejections) = find(rule, &SsaGraph::new(&program.ops, &program.vector_group_lanes));
    let sites: Vec<GatherXorSite> = sites.into_iter().filter(|s| select(s)).collect();
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let mut overlap = Overlap::default();
        disjoint(sites, &mut rejections, |s| overlap.admit(&graph, &[s.inner], s.xor, &[s.val, s.k]))
    };
    run(program, GATHER_XOR_RULE, rejections, sites.len(), |surgery, report| {
        for s in &sites {
            let old = surgery.ops()[s.xor].clone();
            let inner_type = surgery.ops()[s.inner].var_type;
            let stamp = Stamp::of(&old);
            // t = val ^ K, labelled as the op it stands in for (node ^ K) but created here.
            let t = surgery.valu_before(s.xor, Opcode::Xor, &[s.val, s.k], &stamp.clone().with_var_type(inner_type));
            let mut new = old.clone();
            new.srcs = if s.inner_pos == 1 {
                vec![Operand::VReg(t), Operand::VReg(s.node)]
            } else {
                vec![Operand::VReg(s.node), Operand::VReg(t)]
            };
            surgery.insert_before(s.xor, new, &stamp);
            surgery.remove(s.xor);
            surgery.remove(s.inner);
            record(report, "gather-xor", &s.facts, &[&old, &surgery.ops()[s.inner]], 2);
        }
    })
}

// ============================================================================
// R17: index terms without the newest bit
// ============================================================================

/// Which SUBs `IndexEarlyRule` rewrites.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IndexEarlySites {
    /// The final index conversion (`--index-early-terms final`).
    Final,
    /// Also each group's first gather address (`--index-early-terms first-gather`).
    FirstGather,
}

/// What an index term site feeds.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum IndexEarlyKind {
    /// Every reader is a store.
    Final,
    /// A gather address after a round that did not gather.
    FirstGather,
}

/// Rules `index-early-final` and `index-early-first-gather`.
#[derive(Clone, Copy, Debug)]
pub struct IndexEarlyRule {
    /// Which sites.
    pub sites: IndexEarlySites,
}

/// A matched site of `IndexEarlyRule`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct IndexEarlySite {
    /// `o = V - n`.
    pub sub: usize,
    /// `n = multiply_add(p, 2, b)`.
    pub update: usize,
    /// `V`.
    pub minuend: VReg,
    /// `p`.
    pub prev: VReg,
    /// `b`.
    pub bit: VReg,
    /// What the site feeds.
    pub kind: IndexEarlyKind,
    /// Facts the match relies on.
    pub facts: Vec<Fact>,
}

impl Rule for IndexEarlyRule {
    type Site = IndexEarlySite;

    fn id(&self) -> &'static str {
        match self.sites {
            IndexEarlySites::Final => INDEX_EARLY_FINAL_RULE,
            IndexEarlySites::FirstGather => INDEX_EARLY_FIRST_GATHER_RULE,
        }
    }

    fn alternatives(&self) -> &'static [AlternativeSpec] {
        &INDEX_EARLY_ALTERNATIVES
    }

    /// Every vector SUB, in op order.
    fn propose(&self, graph: &SsaGraph) -> Vec<Proposal> {
        proposals(graph, |op| op.engine == Engine::Valu && op.opcode == Opcode::Sub)
    }

    fn match_site(&self, graph: &SsaGraph, proposal: &Proposal) -> Result<IndexEarlySite, Rejection> {
        let Some(&i) = proposal.ops.first() else { return reject("empty proposal") };
        let Some((o, [minuend, n])) = binary(&graph.ops[i], Opcode::Sub) else {
            return reject("not a binary vector sub");
        };
        if graph.is_redefined(o) {
            return reject("o is defined more than once (not single assignment)");
        }
        let Some(update) = graph.def_index(n).filter(|_| !graph.is_redefined(n)) else {
            return reject("the subtrahend has no single definer");
        };
        if graph.ops[update].opcode != Opcode::MultiplyAdd {
            return reject("the subtrahend is not a vector multiply_add");
        }
        let Some((prev, bit)) = fma_with_multiplier(graph, n, 2) else {
            return reject("the multiply_add does not multiply by the constant 2");
        };
        let readers = graph.readers(i);
        let kind = if !readers.is_empty() && readers.iter().all(|&r| graph.ops[r].writes_memory()) {
            IndexEarlyKind::Final
        } else if is_gather_address(graph, i) {
            // The round that produced n gathered if a gather address is computed from p.
            if feeds_gather_address(graph, prev) {
                return reject("a gather address after a round that gathered (not a first gather)");
            }
            IndexEarlyKind::FirstGather
        } else {
            return reject("the difference is neither stored nor a gather address");
        };
        if kind == IndexEarlyKind::FirstGather && self.sites == IndexEarlySites::Final {
            return reject("a first gather address (not rewritten by index-early-final)");
        }
        // The SUB is replaced by an op with the same VReg; only its own trace would move.
        if graph.ops[i].trace_id.is_some() {
            return reject("the difference carries a trace id");
        }
        // Dead readers disappear during DCE and cannot preserve a traced or kept-live update.
        if let Some(why) = not_removable(graph, update, n, "the index update") {
            let live = graph.live();
            let survives = graph
                .readers(update)
                .iter()
                .any(|&r| live[r] && !binary(&graph.ops[r], Opcode::Sub).is_some_and(|(_, args)| args[1] == n));
            if !survives {
                return Err(Rejection(why));
            }
        }
        Ok(IndexEarlySite {
            sub: i,
            update,
            minuend,
            prev,
            bit,
            kind,
            facts: vec![
                Fact {
                    name: "update",
                    value: "n = multiply_add(p, 2, b), 2 a broadcast constant".into(),
                    source: FactSource::Structure,
                },
                Fact {
                    name: "kind",
                    value: match kind {
                        IndexEarlyKind::Final => "every reader is a store".into(),
                        IndexEarlyKind::FirstGather => "a gather address; no gather address is computed from p".into(),
                    },
                    source: FactSource::Structure,
                },
            ],
        })
    }
}

/// Rewrite every index term site of `program` chosen by `select`.
///
/// # Arguments
/// * `program` - A finished program (before dependency computation).
/// * `rule` - The rule (which kinds of site).
/// * `select` - Which matched sites to rewrite (`|_| true` for all).
///
/// # Returns
/// The rewritten program and the report; the program is unchanged when nothing matched or
/// the surgery refused it (`RuleReport::refused`).
pub fn apply_index_early(
    program: SsaProgram,
    rule: &IndexEarlyRule,
    select: impl Fn(&IndexEarlySite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let (sites, mut rejections) = find(rule, &SsaGraph::new(&program.ops, &program.vector_group_lanes));
    let sites: Vec<IndexEarlySite> = sites.into_iter().filter(|s| select(s)).collect();
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let mut overlap = Overlap::default();
        disjoint(sites, &mut rejections, |s| overlap.admit(&graph, &[], s.sub, &[s.minuend, s.prev, s.bit]))
    };
    run(program, rule.id(), rejections, sites.len(), |surgery, report| {
        for s in &sites {
            let old = surgery.ops()[s.sub].clone();
            let stamp = Stamp::of(&old);
            // The vector -2: created right before the first site that needs it, as the
            // emitter's `v_constant` does, and shared by the later ones.
            let constant = stamp.clone().with_var_type(Some(VarType::Constant));
            let v_minus2 = surgery.vector_constant(MINUS_TWO, s.sub.saturating_sub(1), &constant, &constant);
            let m = surgery.fresh(true);
            let fma = SsaOp::new(
                0,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(m),
                vec![Operand::VReg(s.prev), Operand::VReg(v_minus2), Operand::VReg(s.minuend)],
            );
            surgery.insert_before(s.sub, fma.clone(), &stamp);
            let mut new = old.clone();
            new.srcs = vec![Operand::VReg(m), Operand::VReg(s.bit)];
            surgery.insert_before(s.sub, new, &stamp);
            surgery.remove(s.sub);
            let kind = match s.kind {
                IndexEarlyKind::Final => "final",
                IndexEarlyKind::FirstGather => "first-gather",
            };
            // Per site: one multiply_add more. Whether n dies is the cascade's.
            record_delta(report, kind, &s.facts, counts_of([&fma]));
        }
    })
}

// ============================================================================
// R18: the round XOR below the top select
// ============================================================================

/// Which rounds `SelectXorRule` rewrites.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SelectXorRounds {
    /// Sites whose round label is at most `forest_height` (`--select-xor-pushdown first-pass`).
    FirstPass {
        /// Height of the tree: the first pass is rounds 0 to this.
        forest_height: usize,
    },
    /// Every site (`--select-xor-pushdown all`).
    All,
}

/// Rules `select-xor-pushdown-first-pass` and `select-xor-pushdown-all`.
#[derive(Clone, Copy, Debug)]
pub struct SelectXorRule {
    /// Which rounds.
    pub rounds: SelectXorRounds,
}

/// A matched site of `SelectXorRule`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SelectXorSite {
    /// `r = val ^ s`.
    pub xor: usize,
    /// `s = SelectChoice(c, a, b)`.
    pub select: usize,
    /// The value.
    pub val: VReg,
    /// `c`, `a`, `b`.
    pub operands: [VReg; 3],
    /// The round label of the XOR (tag), if any.
    pub round: Option<u32>,
    /// Facts the match relies on.
    pub facts: Vec<Fact>,
}

impl Rule for SelectXorRule {
    type Site = SelectXorSite;

    fn id(&self) -> &'static str {
        match self.rounds {
            SelectXorRounds::FirstPass { .. } => SELECT_XOR_FIRST_PASS_RULE,
            SelectXorRounds::All => SELECT_XOR_ALL_RULE,
        }
    }

    fn alternatives(&self) -> &'static [AlternativeSpec] {
        &SELECT_XOR_ALTERNATIVES
    }

    /// Every vector XOR, in op order.
    fn propose(&self, graph: &SsaGraph) -> Vec<Proposal> {
        proposals(graph, |op| op.engine == Engine::Valu && op.opcode == Opcode::Xor)
    }

    fn match_site(&self, graph: &SsaGraph, proposal: &Proposal) -> Result<SelectXorSite, Rejection> {
        let Some(&i) = proposal.ops.first() else { return reject("empty proposal") };
        let xop = &graph.ops[i];
        let Some((r, srcs)) = binary(xop, Opcode::Xor) else { return reject("not a binary vector xor") };
        if graph.is_redefined(r) {
            return reject("r is defined more than once (not single assignment)");
        }
        // The operand that is a select; the last one if both are (the emitter writes `val ^ s`).
        let is_select =
            |v: VReg| !graph.is_redefined(v) && graph.def_op(v).map_or(false, |o| o.opcode == Opcode::SelectChoice);
        if !srcs.iter().copied().any(is_select) {
            return reject("no operand is a SelectChoice");
        }
        if srcs[0] == srcs[1] {
            return reject("both operands are the same value");
        }
        let candidate = |pos: usize| {
            // A broadcast as the value is not a round XOR: standard selection XORs the deferred
            // constant into the selected node (`sel ^ K`) before the round XOR reads it. Pushing
            // that constant down would recompute `K ^ a` per group and round, leave the round XOR
            // where it is, and could be applied again. No option does this.
            if graph.broadcast_source(srcs[1 - pos]).is_some() {
                return reject(
                    "the other operand is a broadcast (a constant folded into the node, not the round value)",
                );
            }
            let select = graph.def_index(srcs[pos]).expect("checked by is_select");
            let sop = &graph.ops[select];
            let (Some(c), Some(a), Some(b)) = (
                sop.srcs.first().and_then(|s| s.as_vreg()),
                sop.srcs.get(1).and_then(|s| s.as_vreg()),
                sop.srcs.get(2).and_then(|s| s.as_vreg()),
            ) else {
                return reject("the select's operands are not three VRegs");
            };
            if sop.srcs.len() != 3 || !(c.is_vector() && a.is_vector() && b.is_vector()) {
                return reject("the select is not a vector select of three operands");
            }
            if graph.readers(select) != [i] {
                return reject("the select has other readers");
            }
            if let Some(why) = not_removable(graph, select, srcs[pos], "the select") {
                return Err(Rejection(why));
            }
            Ok((pos, select, [c, a, b]))
        };
        let (pos, select, [c, a, b]) = if is_select(srcs[1]) {
            candidate(1).or_else(|err| if is_select(srcs[0]) { candidate(0) } else { Err(err) })?
        } else {
            candidate(0)?
        };
        // One level only: an XOR that is itself an input of a select is the result of this
        // rewrite (`val ^ a` with `a` the select of the level below). Pushing it further is
        // valid but doubles the XORs at every level, which no option asks for. A later application can
        // still match an outer XOR that reads the newly created select.
        let below_a_select = graph.readers(i).iter().any(|&u| {
            let user = &graph.ops[u];
            user.opcode == Opcode::SelectChoice && user.srcs.iter().skip(1).any(|s| s.as_vreg() == Some(r))
        });
        if below_a_select {
            return reject("the xor is an input of a select already (pushed down)");
        }
        // The label only chooses among valid sites (module doc).
        let round = xop
            .region
            .and_then(|t| t.round)
            .or_else(|| xop.source_info.as_ref().and_then(|s| s.round).map(|r| r as u32));
        let mut facts = vec![Fact {
            name: "single_use",
            value: "the select is read by the value xor only".into(),
            source: FactSource::Structure,
        }];
        if let SelectXorRounds::FirstPass { forest_height } = self.rounds {
            match round {
                Some(rnd) if rnd as usize <= forest_height => {
                    facts.push(Fact {
                        name: "first_pass",
                        value: format!("round label <= {}", forest_height),
                        source: FactSource::Tag,
                    });
                }
                Some(_) => return reject("after the first pass (round label)"),
                None => return reject("no round label (first pass not known)"),
            }
        }
        Ok(SelectXorSite { xor: i, select, val: srcs[1 - pos], operands: [c, a, b], round, facts })
    }
}

/// Rewrite every select XOR site of `program` chosen by `select`.
///
/// # Arguments
/// * `program` - A finished program (before dependency computation).
/// * `rule` - The rule (which rounds).
/// * `select` - Which matched sites to rewrite (`|_| true` for all).
///
/// # Returns
/// The rewritten program and the report; the program is unchanged when nothing matched or
/// the surgery refused it (`RuleReport::refused`).
pub fn apply_select_xor(
    program: SsaProgram,
    rule: &SelectXorRule,
    select: impl Fn(&SelectXorSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let (sites, mut rejections) = find(rule, &SsaGraph::new(&program.ops, &program.vector_group_lanes));
    let sites: Vec<SelectXorSite> = sites.into_iter().filter(|s| select(s)).collect();
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let mut overlap = Overlap::default();
        disjoint(sites, &mut rejections, |s| {
            let [c, a, b] = s.operands;
            overlap.admit(&graph, &[s.select], s.xor, &[s.val, c, a, b])
        })
    };
    run(program, rule.id(), rejections, sites.len(), |surgery, report| {
        for s in &sites {
            let old = surgery.ops()[s.xor].clone();
            let stamp = Stamp::of(&old);
            let [c, a, b] = s.operands;
            let state = stamp.clone().with_var_type(Some(VarType::RoundState));
            let x_a = surgery.valu_before(s.xor, Opcode::Xor, &[s.val, a], &state);
            let x_b = surgery.valu_before(s.xor, Opcode::Xor, &[s.val, b], &state);
            // A SelectChoice of two computed values: no precomputed delta, so the multiply-add
            // lowering subtracts into its own temporary (`emit_select_choice`).
            let mut new = SsaOp::new(
                0,
                Engine::Flow,
                Opcode::SelectChoice,
                old.dest,
                vec![Operand::VReg(c), Operand::VReg(x_a), Operand::VReg(x_b)],
            );
            new.needs_subtraction = true;
            new.sub_temp_vreg = Some(surgery.fresh(true));
            new.trace_id = old.trace_id.clone();
            new.keep_live = old.keep_live.clone();
            // One extra XOR and the change from the original select's lowering to the new one.
            let delta =
                counts_of([&old, &new]).and_then(|added| Ok(sub(&added, &counts_of([&surgery.ops()[s.select]])?)));
            surgery.insert_before(s.xor, new, &stamp);
            surgery.remove(s.xor);
            surgery.remove(s.select);
            record_delta(report, "select-xor", &s.facts, delta);
        }
    })
}

// ============================================================================
// R28: fold the deferred constant into the hash tail before its last XOR
// ============================================================================

/// Rule id of R28 (the `--transform` spelling).
pub const HASH_TAIL_FOLD_RULE: &str = "hash-tail-fold";

/// Alternatives of a hash tail fold site.
pub const HASH_TAIL_FOLD_ALTERNATIVES: [AlternativeSpec; 2] = [
    AlternativeSpec { name: "restore-after", proofs: &[] },
    AlternativeSpec { name: "fold-before", proofs: &["R28-hash-tail-fold", "R28-hash-tail-fold-general"] },
];

/// Rule `hash-tail-fold` (R28): `(e ^ u) ^ K = (e ^ K) ^ u` where `u` is computed from `e`
/// (the hash tail `u = e >> 16`) and `K` is a broadcast constant (the deferred stage-5
/// constant). The restore of the true hash then waits for `u` only, not for `e ^ u`: one
/// level less on the chain, same op count. This is the "raw-hash fold with a sole-reader
/// guard" of the public 864 kernel.
///
/// - Match: a vector XOR `x = l ^ K` with `K` a broadcast constant and `l = e ^ u` a vector
///   XOR read by `x` only (the guard: when the lazy word `l` has another reader, such as the
///   branch bit `l & 1`, folding would need `l` as well, one op more), where the definer of
///   `u` reads `e`.
/// - Replace: `t = e ^ K` and `x = t ^ u` where `x` was; `l` is removed.
#[derive(Clone, Copy, Debug, Default)]
pub struct HashTailFoldRule;

/// A matched site of `HashTailFoldRule`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct HashTailFoldSite {
    /// `x = l ^ K`.
    pub xor: usize,
    /// `l = e ^ u`.
    pub inner: usize,
    /// The early operand `e`.
    pub early: VReg,
    /// The operand computed from it, `u`.
    pub late: VReg,
    /// The broadcast constant.
    pub k: VReg,
    /// Position of `l` among the operands of `x` (0 or 1).
    pub inner_pos: usize,
    /// Round and group of the lazy word (emitter tag), if any.
    pub round_group: (Option<u32>, Option<u32>),
    /// Facts the match relies on.
    pub facts: Vec<Fact>,
}

impl Rule for HashTailFoldRule {
    type Site = HashTailFoldSite;

    fn id(&self) -> &'static str {
        HASH_TAIL_FOLD_RULE
    }

    fn alternatives(&self) -> &'static [AlternativeSpec] {
        &HASH_TAIL_FOLD_ALTERNATIVES
    }

    /// Every vector XOR, in op order.
    fn propose(&self, graph: &SsaGraph) -> Vec<Proposal> {
        proposals(graph, |op| op.engine == Engine::Valu && op.opcode == Opcode::Xor)
    }

    fn match_site(&self, graph: &SsaGraph, proposal: &Proposal) -> Result<HashTailFoldSite, Rejection> {
        let Some(&i) = proposal.ops.first() else { return reject("empty proposal") };
        let Some((x, srcs)) = binary(&graph.ops[i], Opcode::Xor) else { return reject("not a binary vector xor") };
        if graph.is_redefined(x) {
            return reject("x is defined more than once (not single assignment)");
        }
        if srcs[0] == srcs[1] {
            return reject("both operands are the same value");
        }
        if !graph.is_live(i) {
            return reject("the restore is dead");
        }
        let mut reason = "no operand is a broadcast constant".to_string();
        for pos in [0usize, 1] {
            let (l, k) = (srcs[pos], srcs[1 - pos]);
            let Some(kv) = graph.broadcast_const(k) else { continue };
            let Some(inner) = graph.def_index(l) else {
                reason = "the other operand has no definer".into();
                continue;
            };
            let Some((_, ls)) = binary(&graph.ops[inner], Opcode::Xor) else {
                reason = "the other operand is not a vector xor".into();
                continue;
            };
            // The operand of l whose definer reads the other one is the late one.
            let reads =
                |a: VReg, b: VReg| graph.def_op(a).map_or(false, |o| o.srcs.iter().any(|s| s.as_vreg() == Some(b)));
            let (early, late) = match (reads(ls[1], ls[0]), reads(ls[0], ls[1])) {
                (true, false) => (ls[0], ls[1]),
                (false, true) => (ls[1], ls[0]),
                _ => {
                    reason = "neither operand of the inner xor is computed from the other".into();
                    continue;
                }
            };
            // Readers that dead code elimination removes do not count (the surgery drops an
            // already-dead op that reads a removed value): with values-only output the last
            // round's branch bit is emitted but dead.
            if graph.readers(inner).iter().any(|&r| r != i && graph.is_live(r)) {
                reason = "the lazy word has other readers (sole-reader guard)".into();
                continue;
            }
            if let Some(why) = not_removable(graph, inner, l, "the lazy word") {
                reason = why;
                continue;
            }
            if early == k || late == k {
                reason = "the constant is an operand of the inner xor".into();
                continue;
            }
            return Ok(HashTailFoldSite {
                xor: i,
                inner,
                early,
                late,
                k,
                inner_pos: pos,
                // The restore itself is emitted outside any round (finalisation): label the
                // site with the lazy word's tag (the hash of its round and group).
                round_group: graph.ops[inner].region.map_or((proposal.round, proposal.group), |t| (t.round, t.group)),
                facts: vec![
                    Fact { name: "constant", value: format!("{:#x}", kv & 0xFFFF_FFFF), source: FactSource::Structure },
                    Fact {
                        name: "sole_reader",
                        value: "e ^ u is read by the restore only".into(),
                        source: FactSource::Structure,
                    },
                    Fact {
                        name: "late_from_early",
                        value: "the definer of u reads e".into(),
                        source: FactSource::Structure,
                    },
                ],
            });
        }
        Err(Rejection(reason))
    }
}

/// Rewrite every `hash-tail-fold` site of `program` chosen by `select`.
///
/// # Arguments
/// * `program` - A finished program (before dependency computation).
/// * `rule` - The rule.
/// * `select` - Which matched sites to rewrite (`|_| true` for all).
///
/// # Returns
/// The rewritten program and the report; the program is unchanged when nothing matched or
/// the surgery refused it (`RuleReport::refused`).
pub fn apply_hash_tail_fold(
    program: SsaProgram,
    rule: &HashTailFoldRule,
    select: impl Fn(&HashTailFoldSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let (sites, mut rejections) = find(rule, &SsaGraph::new(&program.ops, &program.vector_group_lanes));
    let sites: Vec<HashTailFoldSite> = sites.into_iter().filter(|s| select(s)).collect();
    let sites = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let mut overlap = Overlap::default();
        disjoint(sites, &mut rejections, |s| overlap.admit(&graph, &[s.inner], s.xor, &[s.early, s.late, s.k]))
    };
    run(program, HASH_TAIL_FOLD_RULE, rejections, sites.len(), |surgery, report| {
        for s in &sites {
            let old = surgery.ops()[s.xor].clone();
            let inner_type = surgery.ops()[s.inner].var_type;
            let stamp = Stamp::of(&old);
            // t = e ^ K, labelled as the op it stands in for (e ^ u) but created here.
            let t = surgery.valu_before(s.xor, Opcode::Xor, &[s.early, s.k], &stamp.clone().with_var_type(inner_type));
            let mut new = old.clone();
            new.srcs = if s.inner_pos == 0 {
                vec![Operand::VReg(t), Operand::VReg(s.late)]
            } else {
                vec![Operand::VReg(s.late), Operand::VReg(t)]
            };
            surgery.insert_before(s.xor, new, &stamp);
            surgery.remove(s.xor);
            surgery.remove(s.inner);
            record(report, "hash-tail-fold", &s.facts, &[&old, &surgery.ops()[s.inner]], 2);
        }
    })
}

// ============================================================================
// R19: pull the branch bit ahead of the last hash XOR
// ============================================================================

const EARLY_BRANCH_BIT_RULE: &str = "early-branch-bit";

const HASH_TAIL_SHIFT: i64 = HASH_STAGES[5].4;
const HASH_STAGE4_MULTIPLIER: i64 = 1 + (1 << HASH_STAGES[4].4);
const EARLY_BIT_MULTIPLIER: i64 = HASH_STAGE4_MULTIPLIER + (1 << HASH_TAIL_SHIFT);
const HASH_STAGE4_CONSTANT: i64 = HASH_STAGES[4].1;

#[derive(Clone, Copy, Debug, Default)]
pub struct EarlyBranchBitRule;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct EarlyBranchBitSite {
    bit: usize,
    /// Branch production round and group, when supplied by the emitter.
    pub round_group: Option<(u32, u32)>,
    input: VReg,
    mask: VReg,
    shift: VReg,
}

impl Rule for EarlyBranchBitRule {
    type Site = EarlyBranchBitSite;

    fn id(&self) -> &'static str {
        EARLY_BRANCH_BIT_RULE
    }

    fn alternatives(&self) -> &'static [AlternativeSpec] {
        &[
            AlternativeSpec { name: "late", proofs: &[] },
            AlternativeSpec { name: "early", proofs: &["R19-early-branch-bit"] },
        ]
    }

    fn propose(&self, graph: &SsaGraph) -> Vec<Proposal> {
        proposals(graph, |op| op.engine == Engine::Valu && op.opcode == Opcode::And)
    }

    fn match_site(&self, graph: &SsaGraph, proposal: &Proposal) -> Result<EarlyBranchBitSite, Rejection> {
        self.match_with(graph, proposal, |v| graph.broadcast_const(v))
    }
}

impl EarlyBranchBitRule {
    fn match_with(
        &self,
        graph: &SsaGraph,
        proposal: &Proposal,
        uniform: impl Fn(VReg) -> Option<i64>,
    ) -> Result<EarlyBranchBitSite, Rejection> {
        let is_constant = |v: VReg, k: i64| v.is_vector() && uniform(v).is_some_and(|value| value as u32 == k as u32);
        let Some(&bit) = proposal.ops.first() else { return reject("empty proposal") };
        let Some((dest, mut bit_args)) = binary(&graph.ops[bit], Opcode::And) else {
            return reject("not a vector AND");
        };
        if !dest.is_vector() || !bit_args.iter().all(|v| v.is_vector()) {
            return reject("mixed operand widths at vector AND");
        }
        if is_constant(bit_args[0], 1) {
            bit_args.swap(0, 1);
        }
        let [hash, mask] = bit_args;
        if !is_constant(mask, 1) || graph.is_redefined(hash) {
            return reject("not an AND of a unique value with a uniform 1");
        }
        let Some((_, xor_args)) = graph.def_op(hash).and_then(|op| binary(op, Opcode::Xor)) else {
            return reject("branch source is not a vector XOR");
        };
        for [stage4, shifted] in [xor_args, [xor_args[1], xor_args[0]]] {
            if !stage4.is_vector() || !shifted.is_vector() || graph.is_redefined(shifted) || graph.is_redefined(stage4)
            {
                continue;
            }
            let Some((_, [unshifted, shift])) = graph.def_op(shifted).and_then(|op| binary(op, Opcode::Shr)) else {
                continue;
            };
            if unshifted != stage4 || !is_constant(shift, HASH_TAIL_SHIFT) {
                continue;
            }
            let Some(fma) = graph.def_op(stage4) else { continue };
            let [Operand::VReg(a), Operand::VReg(b), Operand::VReg(offset)] = fma.srcs.as_slice() else { continue };
            if fma.engine != Engine::Valu
                || fma.opcode != Opcode::MultiplyAdd
                || !is_constant(*offset, HASH_STAGE4_CONSTANT)
            {
                continue;
            }
            for (input, multiplier) in [(*a, *b), (*b, *a)] {
                if input.is_vector() && is_constant(multiplier, HASH_STAGE4_MULTIPLIER) {
                    let round_group = graph.ops[bit].region.and_then(|tag| tag.round.zip(tag.group));
                    return Ok(EarlyBranchBitSite { bit, round_group, input, mask, shift });
                }
            }
        }
        reject("no matching multiply_add and deferred-constant hash tail")
    }
}

/// Mark short paths to actual load addresses through index/address arithmetic. Walking
/// backwards in definition order bounds this search even when many branch bits share path
/// components. Three arithmetic links cover offset, index update, and address conversion.
fn nearby_load_address(graph: &SsaGraph) -> Vec<bool> {
    let live = graph.live();
    let mut distance = vec![u8::MAX; graph.ops.len()];
    for (i, op) in graph.ops.iter().enumerate().rev() {
        if !live[i] {
            continue;
        }
        if op.reads_memory() {
            distance[i] = 0;
        } else if op.engine == Engine::Valu
            && matches!(op.opcode, Opcode::Add | Opcode::Sub | Opcode::MultiplyAdd | Opcode::And)
        {
            if let Some(next) = graph.readers(i).iter().map(|&reader| distance[reader]).min() {
                distance[i] = next.saturating_add(1);
            }
        }
    }
    distance.into_iter().map(|d| (1..=4).contains(&d)).collect()
}

pub fn apply_early_branch_bit(
    program: SsaProgram,
    select: impl FnMut(&EarlyBranchBitSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    apply_early_bit(program, EarlyBitConsumer::LoadAddress, select)
}

pub fn apply_early_select_bit(
    program: SsaProgram,
    select: impl FnMut(&EarlyBranchBitSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    apply_early_bit(program, EarlyBitConsumer::SelectPredicate, select)
}

#[derive(Clone, Copy)]
enum EarlyBitConsumer {
    LoadAddress,
    SelectPredicate,
}

fn select_predicate_groups<'a>(
    graph: &'a SsaGraph<'_>,
    bit: usize,
    live: &'a [bool],
) -> impl Iterator<Item = Option<u32>> + 'a {
    let dest = graph.ops[bit].dest;
    graph.readers(bit).iter().copied().filter_map(move |i| {
        let op = &graph.ops[i];
        (live[i]
            && matches!(op.opcode, Opcode::Vselect | Opcode::SelectChoice)
            && dest.is_some()
            && op.srcs.first().and_then(Operand::as_vreg) == dest)
            .then(|| op.region.and_then(|tag| tag.group))
    })
}

fn apply_early_bit(
    program: SsaProgram,
    consumer: EarlyBitConsumer,
    mut select: impl FnMut(&EarlyBranchBitSite) -> bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let rule = EarlyBranchBitRule;
    let (name, site_class) = match consumer {
        EarlyBitConsumer::LoadAddress => (rule.id(), "load-address-bit"),
        EarlyBitConsumer::SelectPredicate => ("early-select-bit", "cached-select-bit"),
    };
    let (sites, rejections) = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let validate_builder = || {
            Surgery::check(&program)?;
            if program.zero_vreg.is_some_and(|v| {
                !v.is_scalar()
                    || graph.def_index(v).is_some()
                    || graph.group_lanes(v).is_some()
                    || graph.element_of(v).is_some()
            }) {
                return Err("reserved zero must have no definition or vector ownership".into());
            }
            if program.vector_group_lanes.iter().any(|(&v, lanes)| {
                graph.def_index(v).is_some()
                    && (!v.is_vector() || lanes.len() != VLEN || lanes.iter().any(|lane| !lane.is_scalar()))
            }) {
                return Err("defined vector groups must own eight scalar lanes".into());
            }
            if program.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
                return Err("uniform constants require a straight-line program".into());
            }
            Ok(())
        };
        if let Err(why) = validate_builder() {
            return Ok((program, RuleReport { rule: name, refused: Some(why), ..Default::default() }));
        }
        let facts = ValueFacts::uniform_words(&graph, program.zero_vreg);
        let (sites, rejections) =
            find_with(rule.propose(&graph), |p| rule.match_with(&graph, p, |v| facts.value(&graph, v)));
        let sites = match consumer {
            EarlyBitConsumer::LoadAddress => {
                let reaches_load = nearby_load_address(&graph);
                sites.into_iter().filter(|site| reaches_load[site.bit] && select(site)).collect::<Vec<_>>()
            }
            EarlyBitConsumer::SelectPredicate => {
                let live = graph.live();
                sites
                    .into_iter()
                    .filter_map(|mut site| {
                        let mut groups = select_predicate_groups(&graph, site.bit, &live);
                        let group = groups.next()?;
                        if site.round_group.is_none() && groups.all(|other| other == group) {
                            let round = graph.ops[site.bit].region.and_then(|tag| tag.round);
                            site.round_group = round.zip(group);
                        }
                        select(&site).then_some(site)
                    })
                    .collect::<Vec<_>>()
            }
        };
        (sites, rejections)
    };
    run_with_finish(program, name, rejections, sites.len(), Surgery::finish_preserving_faults, |surgery, report| {
        for site in &sites {
            let old = surgery.ops()[site.bit].clone();
            let stamp = Stamp::of(&old);
            let constant = stamp.clone().with_var_type(Some(VarType::Constant));
            let anchor = site.bit.saturating_sub(1);
            let multiplier = surgery.vector_constant(EARLY_BIT_MULTIPLIER, anchor, &constant, &constant);
            // The new multiply_add's bit 16 is the actual lazy bit after flipping
            // bit 16 of its constant. All consumers keep their original polarity.
            let offset =
                surgery.vector_constant(HASH_STAGE4_CONSTANT + (1 << HASH_TAIL_SHIFT), anchor, &constant, &constant);
            let early = surgery.fresh(true);
            let fma = SsaOp::new(
                0,
                Engine::Valu,
                Opcode::MultiplyAdd,
                Some(early),
                vec![Operand::VReg(site.input), Operand::VReg(multiplier), Operand::VReg(offset)],
            );
            let shifted = surgery.fresh(true);
            let shift = SsaOp::new(
                0,
                Engine::Valu,
                Opcode::Shr,
                Some(shifted),
                vec![Operand::VReg(early), Operand::VReg(site.shift)],
            );
            let added = counts_of([&fma, &shift]);
            surgery.insert_before(site.bit, fma, &stamp);
            surgery.insert_before(site.bit, shift, &stamp);
            let mut new = old;
            new.srcs = vec![Operand::VReg(shifted), Operand::VReg(site.mask)];
            surgery.insert_before(site.bit, new, &stamp);
            surgery.remove(site.bit);
            record_delta(report, site_class, &[], added);
        }
    })
}

// ============================================================================
// Shared apply frame
// ============================================================================

/// What the sites accepted so far do to the program, to keep sites independent: every site is
/// matched on the original program, so one site must not read an op another removes, nor edit
/// an op another edits.
#[derive(Default)]
struct Overlap {
    /// Ops removed for good.
    gone: BTreeSet<usize>,
    /// Ops replaced by an op with the same VReg.
    replaced: BTreeSet<usize>,
    /// Definers of the values the new ops read.
    read: BTreeSet<usize>,
}

impl Overlap {
    /// Accept a site that removes `gone`, replaces `replaced` and whose new ops read `reads`,
    /// unless it conflicts with an accepted site.
    fn admit(&mut self, graph: &SsaGraph, gone: &[usize], replaced: usize, reads: &[VReg]) -> bool {
        let reads: Vec<usize> = reads.iter().filter_map(|&v| graph.def_index(v)).collect();
        let edited = |i: &usize| self.gone.contains(i) || self.replaced.contains(i);
        let conflict = gone.iter().any(|i| edited(i) || self.read.contains(i))
            || edited(&replaced)
            || reads.iter().any(|i| self.gone.contains(i));
        if !conflict {
            self.gone.extend(gone);
            self.replaced.insert(replaced);
            self.read.extend(reads);
        }
        !conflict
    }
}

/// The sites `admit` accepts, in order; the others are counted as rejected.
fn disjoint<S>(sites: Vec<S>, rejections: &mut BTreeMap<String, usize>, mut admit: impl FnMut(&S) -> bool) -> Vec<S> {
    let mut kept = Vec::with_capacity(sites.len());
    for s in sites {
        if admit(&s) {
            kept.push(s);
        } else {
            *rejections
                .entry("overlaps a site already accepted (rewrite it in a second application)".into())
                .or_default() += 1;
        }
    }
    kept
}

/// Record a site whose own delta is `added` ops like the first of `removed` less `removed`.
fn record(report: &mut RuleReport, kind: &'static str, facts: &[Fact], removed: &[&SsaOp], added: usize) {
    let delta = counts_of(removed.iter().copied()).and_then(|rem| {
        let one = counts_of([removed[0]])?;
        let mut all = [0i64; 10];
        for k in 0..10 {
            all[k] = one[k] * added as i64;
        }
        Ok(sub(&all, &rem))
    });
    record_delta(report, kind, facts, delta);
}

fn record_delta(report: &mut RuleReport, kind: &'static str, facts: &[Fact], delta: Result<[i64; 10], String>) {
    *report.sites.entry(kind).or_default() += 1;
    report.add_facts(facts);
    match delta {
        Ok(d) => *report.site_classes.entry((kind, d)).or_default() += 1,
        Err(e) => {
            report.cost_error.get_or_insert(e);
        }
    }
}

/// The frame every rule here shares: check the program, edit, finish, cost.
fn run(
    program: SsaProgram,
    rule: &'static str,
    rejections: BTreeMap<String, usize>,
    n_sites: usize,
    edit: impl FnOnce(&mut Surgery, &mut RuleReport),
) -> Result<(SsaProgram, RuleReport), String> {
    run_with_finish(program, rule, rejections, n_sites, Surgery::finish_or_refuse, edit)
}

fn run_with_finish(
    program: SsaProgram,
    rule: &'static str,
    rejections: BTreeMap<String, usize>,
    n_sites: usize,
    finish: impl FnOnce(Surgery) -> Result<Finished, String>,
    edit: impl FnOnce(&mut Surgery, &mut RuleReport),
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule, rejections, ..Default::default() };
    if n_sites == 0 {
        return Ok((program, report));
    }
    if let Err(e) = Surgery::check(&program) {
        report.refused = Some(e);
        return Ok((program, report));
    }
    let before = dce_counts(&program).map_err(|e| report.cost_error = Some(e)).ok();
    let mut surgery = Surgery::new(program)?;
    edit(&mut surgery, &mut report);
    let (program, surgery_report) = match finish(surgery)? {
        Finished::Done(program, report) => (program, report),
        Finished::Refused(program, why) => {
            report.refused = Some(why);
            report.facts.clear();
            report.sites = Default::default();
            report.site_classes = Default::default();
            return Ok((program, report));
        }
    };
    report.surgery = surgery_report;
    if report.cost_error.is_some() {
        report.site_classes.clear();
    } else if let Some(before) = before {
        match dce_counts(&program) {
            Ok(after) => report.close(&before, &after),
            Err(e) => report.cost_error = Some(e),
        }
    }
    Ok((program, report))
}
