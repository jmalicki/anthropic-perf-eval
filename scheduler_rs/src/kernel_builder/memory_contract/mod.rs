//! Problem-independent memory contract, emission (Stage 1) side (docs/EXECUTION_CONTRACT.md).
//!
//! The Python side (`solver/memory_contract`) declares problem instances, parses and records
//! contracts and checks final memory. Here a contract is the record Python writes: a problem name
//! and a rule per region name. A problem instance supplies a [`RegionMap`] from a store's
//! [`MemLocation`] to the region names it can touch; this benchmark's is [`benchmark`].
//!
//! [`check_store_legality`] rejects, before scheduling, a store that can touch a region whose rule
//! is `preserved`, unless that rule allows a restored borrow and the store is one: the location is
//! fixed, every possibly overlapping store can be resolved to exact word offsets, and replaying
//! the affected words in program order (including loads and XORs) leaves their entry values.
//! This covers save/restore at different access widths, existing copies in other locations, and the
//! in-place XOR involution. A borrow leaves the
//! entry value in memory at exit on every path (the program is straight-line and memory edges keep
//! program order between aliasing accesses). Nothing in this module names a region of a particular
//! problem.

pub mod benchmark;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;

use crate::types::{MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

/// Final-state rule of a region.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
pub enum FinalRule {
    #[serde(rename = "preserved")]
    Preserved,
    #[serde(rename = "may-overwrite")]
    MayOverwrite,
    #[serde(rename = "must-equal")]
    MustEqual,
}

/// A region's rule: final state, and (under `Preserved`) whether a restored borrow is allowed.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RegionRule {
    #[serde(rename = "final")]
    pub final_rule: FinalRule,
    #[serde(default = "yes")]
    pub restore_allowed: bool,
}

fn yes() -> bool {
    true
}

impl RegionRule {
    pub const fn new(final_rule: FinalRule, restore_allowed: bool) -> Self {
        Self { final_rule, restore_allowed }
    }
}

/// The `to_json()` record of `solver.memory_contract.MemoryContract`.
#[derive(Deserialize)]
struct Record {
    problem: String,
    name: String,
    regions: BTreeMap<String, RegionRule>,
    #[serde(default)]
    preconditions: BTreeMap<String, serde_json::Value>,
    #[serde(default)]
    layouts: Vec<String>,
    #[serde(default)]
    absent_regions: BTreeMap<String, Vec<String>>,
}

/// A memory contract: a problem and a rule per region name.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MemoryContract {
    /// The problem instance whose regions the rules name.
    pub problem: String,
    /// The contract's name as Python prints it (for error messages).
    pub name: String,
    pub regions: BTreeMap<String, RegionRule>,
    /// Declared preconditions on the input (named predicates of the problem instance), with the
    /// values the build resolved. A kernel may specialise on a declared precondition only; the
    /// Python validator refuses entries that violate one.
    pub preconditions: BTreeMap<String, serde_json::Value>,
    /// The layouts the contract holds on.
    pub layouts: Vec<String>,
    /// Regions with no words on some of those layouts (region -> layouts), as the problem
    /// instance declares them: never writable, and any access to them is rejected.
    pub absent: BTreeMap<String, Vec<String>>,
}

impl MemoryContract {
    pub fn new(problem: &str, name: &str, regions: &[(&str, RegionRule)]) -> Self {
        Self {
            problem: problem.into(),
            name: name.into(),
            regions: regions.iter().map(|(n, r)| (n.to_string(), *r)).collect(),
            preconditions: BTreeMap::new(),
            layouts: Vec::new(),
            absent: BTreeMap::new(),
        }
    }

    /// Parse the JSON record Python writes (`MemoryContract.to_json()`).
    pub fn from_json(text: &str) -> Result<Self, String> {
        let r: Record = serde_json::from_str(text).map_err(|e| format!("invalid memory_contract: {e}"))?;
        if let Some((name, _)) = r.preconditions.iter().find(|(_, v)| v.is_null()) {
            return Err(format!("memory_contract: precondition '{name}' is declared without a value \
                                (resolve the contract against the build before passing it)"));
        }
        Ok(Self {
            problem: r.problem,
            name: r.name,
            regions: r.regions,
            preconditions: r.preconditions,
            layouts: r.layouts,
            absent: r.absent_regions,
        })
    }

    /// The declared value of precondition `name`, if any.
    pub fn precondition(&self, name: &str) -> Option<&serde_json::Value> {
        self.preconditions.get(name)
    }

    pub fn rule(&self, region: &str) -> Option<RegionRule> {
        self.regions.get(region).copied()
    }

    /// May the kernel leave `region` changed at exit? False for a region the contract does not
    /// name (never a silent permission).
    pub fn may_write(&self, region: &str) -> bool {
        !self.absent.contains_key(region) && self.rule(region).is_some_and(|r| r.final_rule != FinalRule::Preserved)
    }

    /// May the kernel store into `region` at all (a lasting change, or a restored borrow)?
    pub fn may_borrow(&self, region: &str) -> bool {
        !self.absent.contains_key(region)
            && self.rule(region).is_some_and(|r| r.final_rule != FinalRule::Preserved || r.restore_allowed)
    }
}

/// A problem instance's map from main-memory locations to its region names.
pub trait RegionMap: Send + Sync {
    /// The problem these region names belong to (checked against the contract's).
    fn problem(&self) -> &str;
    /// Names of every region `loc` can touch.
    fn regions_of(&self, loc: &MemLocation) -> Vec<&'static str>;
}

/// A word is the XOR of a set of SSA values and entry memory words.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
enum Atom {
    Entry(MemRegion, i64),
    Value(VReg, u32),
}
type Content = BTreeSet<Atom>;
type Definitions = HashMap<VReg, Option<usize>>;

fn xor(a: &Content, b: &Content) -> Content {
    a.symmetric_difference(b).cloned().collect()
}

fn fixed_lane(access: MemLocation, word: MemLocation) -> Option<u32> {
    let (MemOffset::Const(start), MemOffset::Const(target)) = (access.offset, word.offset) else {
        return None;
    };
    if access.region != word.region || matches!(access.region, MemRegion::SplitPacket { .. }) {
        return None;
    }
    let lane = u32::try_from(target.checked_sub(start)?).ok()?;
    (lane < access.width).then_some(lane)
}

fn access_width(opcode: Opcode, value: VReg) -> Option<u32> {
    match opcode {
        Opcode::Load | Opcode::Store if value.is_scalar() => Some(1),
        Opcode::Vload | Opcode::Vstore if value.is_vector() => Some(VLEN as u32),
        _ => None,
    }
}

struct WordHistory<'a> {
    ops: &'a [SsaOp],
    definitions: &'a Definitions,
    stores: &'a [usize],
    aliases: &'a HashMap<(VReg, u32), Option<(VReg, u32)>>,
}

impl WordHistory<'_> {
    fn before(&self, word: MemLocation, position: usize, depth: usize) -> Option<Content> {
        let end = self.stores.partition_point(|&store| store < position);
        let mut latest = None;
        for &index in &self.stores[..end] {
            let op = &self.ops[index];
            let access = op.mem_loc?;
            if !access.may_alias(&word) {
                continue;
            }
            let lane = fixed_lane(access, word)?;
            if op.vstore_view.is_some() || op.vstore_padding != 0 { return None; }
            let value = op.srcs.get(1)?.as_vreg()?;
            if access_width(op.opcode, value) != Some(access.width) {
                return None;
            }
            latest = Some((value, lane, index));
        }
        if let Some((value, lane, index)) = latest {
            return self.value(value, lane, index, depth);
        }
        let MemOffset::Const(offset) = word.offset else { return None };
        Some(BTreeSet::from([Atom::Entry(word.region, offset)]))
    }

    fn value(&self, value: VReg, lane: u32, before: usize, depth: usize) -> Option<Content> {
        if depth > 64 {
            return None;
        }
        if let Some(target) = self.aliases.get(&(value, lane)) {
            let (reg, pos) = (*target)?;
            return self.value(reg, pos, before, depth + 1);
        }
        let opaque = || Some(BTreeSet::from([Atom::Value(value, lane)]));
        let Some(definition) = self.definitions.get(&value) else {
            return opaque();
        };
        let index = (*definition).filter(|&index| index < before)?;
        let op = &self.ops[index];
        match op.opcode {
            Opcode::Load | Opcode::Vload => {
                let Some(loc) = op.mem_loc else { return opaque() };
                let MemOffset::Const(start) = loc.offset else { return opaque() };
                if access_width(op.opcode, value) != Some(loc.width)
                    || lane >= loc.width
                    || matches!(loc.region, MemRegion::SplitPacket { .. })
                {
                    return opaque();
                }
                let word = MemLocation::word(loc.region, start.checked_add(i64::from(lane))?);
                self.before(word, index, depth + 1).or_else(opaque)
            }
            Opcode::Xor => match op.srcs.as_slice() {
                [Operand::VReg(a), Operand::VReg(b)]
                    if a.is_vector() == value.is_vector() && b.is_vector() == value.is_vector() =>
                {
                    let a = self.value(*a, lane, index, depth + 1)?;
                    let b = self.value(*b, lane, index, depth + 1)?;
                    Some(xor(&a, &b))
                }
                _ => opaque(),
            },
            _ => opaque(),
        }
    }

    /// Prove each word separately. A wide snapshot can supply its corresponding
    /// restore lane across narrower writes, but a shifted snapshot cannot.
    fn restores_entry(&self, loc: MemLocation) -> bool {
        let MemOffset::Const(start) = loc.offset else { return false };
        if loc.width == 0 || loc.width > VLEN as u32 {
            return false;
        }
        (0..loc.width).all(|lane| {
            let Some(offset) = start.checked_add(i64::from(lane)) else { return false };
            let word = MemLocation::word(loc.region, offset);
            self.before(word, self.ops.len(), 0) == Some(BTreeSet::from([Atom::Entry(loc.region, offset)]))
        })
    }
}

/// Reject a store that can leave a preserved region changed (or touch one that allows no
/// borrow). Run on the finished program (after transforms), in program order.
pub fn check_store_legality(ops: &[SsaOp], contract: &MemoryContract, map: &dyn RegionMap) -> Result<(), String> {
    check_store_legality_with_groups(ops, contract, map, &HashMap::new())
}

pub(crate) fn check_store_legality_with_groups(
    ops: &[SsaOp], contract: &MemoryContract, map: &dyn RegionMap, groups: &HashMap<VReg, Vec<VReg>>,
) -> Result<(), String> {
    if contract.problem != map.problem() {
        return Err(format!("memory contract is for problem '{}', the program's regions are '{}'",
                           contract.problem, map.problem()));
    }
    // Any access (load or store) to a region with no words on a target layout leaves the image.
    for op in ops.iter().filter(|o| o.is_memory_op()) {
        let Some(loc) = op.mem_loc else { continue };
        if let Some((region, layouts)) = map.regions_of(&loc).into_iter()
            .find_map(|r| contract.absent.get(r).map(|l| (r, l)))
        {
            return Err(format!(
                "memory op id={} ({}, {:?}) accesses the {region} region, which has no words on layout {} of {} \
                 (memory contract '{}'); restrict the contract's layouts to use it (source: {:?})",
                op.id, op.opcode.as_str(), loc, layouts.join(", "), contract.problem, contract.name, op.source
            ));
        }
    }
    // Source order gives no proof that the scheduler puts a halt after every restore.
    let straight_line = !ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt));
    let mut definitions = None;
    let mut stores = None;
    let mut restored = HashMap::new();
    let mut aliases = None;
    for op in ops.iter() {
        if !op.writes_memory() {
            continue;
        }
        let Some(loc) = op.mem_loc else { continue }; // compute_memory_dependencies reports it
        let mut protected = Vec::new();
        let mut borrow_ok = true;
        for region in map.regions_of(&loc) {
            let rule = contract.rule(region).ok_or_else(|| format!(
                "memory contract '{}' has no rule for region '{region}' of problem '{}'", contract.name, contract.problem))?;
            if rule.final_rule == FinalRule::Preserved {
                protected.push(region);
                borrow_ok &= rule.restore_allowed;
            }
        }
        if protected.is_empty() {
            continue;
        }
        if borrow_ok && straight_line {
            let definitions = definitions.get_or_insert_with(|| {
                let mut def = HashMap::new();
                for (index, value) in ops.iter().enumerate().filter_map(|(i, op)| op.dest.map(|d| (i, d))) {
                    def.entry(value).and_modify(|prior| *prior = None).or_insert(Some(index));
                }
                def
            });
            let stores = stores.get_or_insert_with(|| {
                ops.iter().enumerate().filter_map(|(index, op)| op.writes_memory().then_some(index)).collect::<Vec<_>>()
            });
            let aliases = aliases.get_or_insert_with(|| {
                let mut result = HashMap::new();
                for (&group, lanes) in groups {
                    if !group.is_vector() || lanes.len() != VLEN || lanes.iter().any(|lane| !lane.is_scalar()) {
                        continue;
                    }
                    for (pos, &lane) in lanes.iter().enumerate() {
                        let vector = (group, pos as u32);
                        let scalar = (lane, 0);
                        let (from, to) = if definitions.contains_key(&group) {
                            (scalar, (!definitions.contains_key(&lane)).then_some(vector))
                        } else {
                            (vector, Some(scalar))
                        };
                        result.entry(from).and_modify(|prior| *prior = None).or_insert(to);
                    }
                }
                result
            });
            let history = WordHistory { ops, definitions, stores, aliases };
            if *restored.entry(loc).or_insert_with(|| history.restores_entry(loc)) {
                continue;
            }
        }
        let preset = contract.name.split(',').next().unwrap_or(&contract.name);
        return Err(format!(
            "store op id={} ({}, {:?}) can overwrite the {} region, which memory contract '{}' of {} preserves, \
             and is not {}; use a contract with {}=may-overwrite (e.g. '{preset},{}=may-overwrite') to allow it \
             (source: {:?})",
            op.id, op.opcode.as_str(), loc, protected.join(" and "), contract.name, contract.problem,
            if borrow_ok { "a save/restore borrow" } else { "allowed even as a restored borrow" },
            protected[0], protected[0], op.source
        ));
    }
    Ok(())
}

/// Test helpers shared by this module's and the instances' tests.
#[cfg(test)]
pub(crate) mod test_ops {
    use crate::types::{Engine, MemLocation, Opcode, Operand, SsaOp, VReg};

    pub fn op(id: usize, opcode: Opcode, dest: Option<VReg>, srcs: Vec<Operand>, loc: MemLocation) -> SsaOp {
        let engine = if matches!(opcode, Opcode::Store | Opcode::Vstore) { Engine::Store } else { Engine::Load };
        let mut o = SsaOp::new(id, engine, opcode, dest, srcs);
        o.mem_loc = Some(loc);
        o
    }

    pub fn xor(id: usize, dest: VReg, a: VReg, b: VReg) -> SsaOp {
        SsaOp::new(id, Engine::Valu, Opcode::Xor, Some(dest), vec![Operand::VReg(a), Operand::VReg(b)])
    }
}

#[cfg(test)]
mod tests {
    //! A toy two-region problem: the generic check does not depend on the benchmark's regions.
    use super::test_ops::{op, xor};
    use super::*;
    use crate::types::{Engine, MemRegion};

    /// Problem "toy": `src` is `MemRegion::Indices`, `dst` is `MemRegion::Values`.
    struct Toy;

    impl RegionMap for Toy {
        fn problem(&self) -> &str {
            "toy"
        }
        fn regions_of(&self, loc: &MemLocation) -> Vec<&'static str> {
            match loc.region {
                MemRegion::Indices => vec!["src"],
                _ => vec!["dst"],
            }
        }
    }

    fn toy(src: RegionRule) -> MemoryContract {
        MemoryContract::new("toy", "toy-contract", &[("src", src), ("dst", RegionRule::new(FinalRule::MustEqual, true))])
    }

    const BORROW: RegionRule = RegionRule::new(FinalRule::Preserved, true);
    const STRICT: RegionRule = RegionRule::new(FinalRule::Preserved, false);
    const FREE: RegionRule = RegionRule::new(FinalRule::MayOverwrite, true);

    fn addr() -> Operand {
        Operand::VReg(VReg::scalar(1))
    }

    fn src() -> MemLocation {
        MemLocation::block(MemRegion::Indices, 0, 8)
    }

    #[test]
    fn lasting_store_needs_may_overwrite() {
        let ops = vec![op(0, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(2))], src())];
        let err = check_store_legality(&ops, &toy(BORROW), &Toy).unwrap_err();
        assert!(err.contains("src region") && err.contains("'toy-contract' of toy"), "{err}");
        check_store_legality(&ops, &toy(FREE), &Toy).unwrap();
        assert!(toy(FREE).may_write("src") && !toy(BORROW).may_write("src") && toy(BORROW).may_borrow("src"));
        assert!(!toy(FREE).may_write("tree"), "an undeclared region is never writable");
    }

    #[test]
    fn save_restore_and_xor_involution_are_borrows() {
        let (saved, data, mask) = (VReg::vector(2), VReg::vector(3), VReg::vector(9));
        let mut ops = vec![
            op(0, Opcode::Vload, Some(saved), vec![addr()], src()),
            op(1, Opcode::Vstore, None, vec![addr(), Operand::VReg(data)], src()),
            op(2, Opcode::Vload, Some(VReg::vector(4)), vec![addr()], src()),
            op(3, Opcode::Vstore, None, vec![addr(), Operand::VReg(saved)], src()),
        ];
        check_store_legality(&ops, &toy(BORROW), &Toy).unwrap();
        assert!(check_store_legality(&ops, &toy(STRICT), &Toy).unwrap_err().contains("even as a restored borrow"));
        ops.pop();
        assert!(check_store_legality(&ops, &toy(BORROW), &Toy).is_err(), "missing restore");
        let late = vec![
            op(0, Opcode::Vstore, None, vec![addr(), Operand::VReg(data)], src()),
            op(1, Opcode::Vload, Some(saved), vec![addr()], src()),
            op(2, Opcode::Vstore, None, vec![addr(), Operand::VReg(saved)], src()),
        ];
        assert!(check_store_legality(&late, &toy(BORROW), &Toy).is_err(), "save after the first store");
        let mut involution = vec![
            op(0, Opcode::Vload, Some(VReg::vector(5)), vec![addr()], src()),
            xor(1, VReg::vector(6), VReg::vector(5), mask),
            op(2, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(6))], src()),
            op(3, Opcode::Vload, Some(VReg::vector(7)), vec![addr()], src()),
            xor(4, VReg::vector(8), VReg::vector(7), mask),
            op(5, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(8))], src()),
        ];
        check_store_legality(&involution, &toy(BORROW), &Toy).unwrap();
        involution.truncate(3);
        assert!(check_store_legality(&involution, &toy(BORROW), &Toy).is_err(), "one application only");
    }

    fn mixed_width_borrow() -> Vec<SsaOp> {
        let saved = VReg::vector(2);
        let scalar = VReg::scalar(3);
        vec![
            op(0, Opcode::Vload, Some(saved), vec![addr()], src()),
            op(1, Opcode::Store, None, vec![addr(), Operand::VReg(scalar)],
               MemLocation::word(MemRegion::Indices, 2)),
            op(2, Opcode::Vload, Some(VReg::vector(4)), vec![addr()], src()),
            op(3, Opcode::Store, None, vec![addr(), Operand::VReg(scalar)],
               MemLocation::word(MemRegion::Indices, 7)),
            op(4, Opcode::Vstore, None, vec![addr(), Operand::VReg(saved)], src()),
        ]
    }

    #[test]
    fn wide_snapshot_restores_narrow_writes_on_their_original_lanes() {
        let ops = mixed_width_borrow();
        check_store_legality(&ops, &toy(BORROW), &Toy).unwrap();
        assert!(check_store_legality(&ops, &toy(STRICT), &Toy).is_err());

        let mut shifted = ops.clone();
        shifted[0].mem_loc = Some(MemLocation::block(MemRegion::Indices, 1, VLEN as u32));
        assert!(check_store_legality(&shifted, &toy(BORROW), &Toy).is_err());

        let mut mislabeled_width = ops.clone();
        mislabeled_width[1].opcode = Opcode::Vstore;
        mislabeled_width[1].srcs[1] = Operand::VReg(VReg::vector(9));
        assert!(check_store_legality(&mislabeled_width, &toy(BORROW), &Toy).is_err());

        let mut escaped = ops.clone();
        escaped[1].mem_loc = Some(MemLocation::word(MemRegion::Indices, 8));
        assert!(check_store_legality(&escaped, &toy(BORROW), &Toy).is_err());
    }

    #[test]
    fn partial_restore_covers_only_the_words_it_writes() {
        let mut ops = mixed_width_borrow();
        let lane = MemLocation::word(MemRegion::Indices, 2);
        let saved = VReg::scalar(8);
        ops.insert(0, op(5, Opcode::Load, Some(saved), vec![addr()], lane));
        *ops.last_mut().unwrap() = op(4, Opcode::Store, None, vec![addr(), Operand::VReg(saved)], lane);
        assert!(check_store_legality(&ops, &toy(BORROW), &Toy).is_err(), "lane seven is still overwritten");
        ops.remove(4);
        check_store_legality(&ops, &toy(BORROW), &Toy).unwrap();
    }

    #[test]
    fn mixed_width_borrow_rejects_invalid_epochs_and_possible_aliases() {
        let ops = mixed_width_borrow();
        let mut late_save = ops.clone();
        late_save.swap(0, 1);
        assert!(check_store_legality(&late_save, &toy(BORROW), &Toy).is_err());

        let mut changed_snapshot = ops.clone();
        changed_snapshot[2].dest = ops[0].dest;
        assert!(check_store_legality(&changed_snapshot, &toy(BORROW), &Toy).is_err());

        let mut unknown_alias = ops.clone();
        unknown_alias[1].mem_loc = Some(MemLocation::word_in(MemRegion::Indices, 2, 9));
        assert!(check_store_legality(&unknown_alias, &toy(BORROW), &Toy).is_err());

        let mut later_write = ops.clone();
        later_write.push(ops[3].clone());
        assert!(check_store_legality(&later_write, &toy(BORROW), &Toy).is_err());

        let mut early_halt = ops;
        early_halt.insert(4, SsaOp::new(5, Engine::Flow, Opcode::Halt, None, vec![]));
        assert!(check_store_legality(&early_halt, &toy(BORROW), &Toy).is_err());
    }

    #[test]
    fn problem_mismatch_and_missing_rules_are_errors() {
        let ops = vec![op(0, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(2))], src())];
        let mut other = toy(FREE);
        other.problem = "tree-hash".into();
        assert!(check_store_legality(&ops, &other, &Toy).unwrap_err().contains("problem"));
        let mut partial = toy(FREE);
        partial.regions.remove("src");
        assert!(check_store_legality(&ops, &partial, &Toy).unwrap_err().contains("no rule for region 'src'"));
    }

    #[test]
    fn absent_regions_are_never_accessed() {
        let mut c = toy(FREE);
        c.absent.insert("src".into(), vec!["small".into()]);
        assert!(!c.may_write("src") && !c.may_borrow("src"));
        let store = vec![op(0, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(2))], src())];
        let load = vec![op(0, Opcode::Vload, Some(VReg::vector(2)), vec![addr()], src())];
        for ops in [store, load] {
            let err = check_store_legality(&ops, &c, &Toy).unwrap_err();
            assert!(err.contains("src region, which has no words on layout small"), "{err}");
        }
    }

    #[test]
    fn parses_the_python_record() {
        let text = r#"{"problem": "toy", "preset": "strict", "name": "strict,src=may-overwrite",
            "regions": {"src": {"final": "may-overwrite", "restore_allowed": true},
                        "dst": {"final": "must-equal", "restore_allowed": true}},
            "layouts": ["flat"], "observation": "final"}"#;
        let c = MemoryContract::from_json(text).unwrap();
        let mut expected = MemoryContract::new("toy", "strict,src=may-overwrite", &[("src", FREE),
                                               ("dst", RegionRule::new(FinalRule::MustEqual, true))]);
        expected.layouts = vec!["flat".into()];
        assert_eq!(c, expected);
        assert!(c.absent.is_empty());
        assert!(MemoryContract::from_json(r#"{"problem": "toy", "name": "x", "regions": {"src": {"final": "kept"}}}"#).is_err());
    }
}
