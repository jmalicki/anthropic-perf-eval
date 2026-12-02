//! Problem-independent memory contract, emission (Stage 1) side (docs/EXECUTION_CONTRACT.md).
//!
//! The Python side (`solver/memory_contract`) declares problem instances, parses and records
//! contracts and checks final memory. Here a contract is the record Python writes: a problem name
//! and a rule per region name. A problem instance supplies a [`RegionMap`] from a store's
//! [`MemLocation`] to the region names it can touch; this benchmark's is [`benchmark`].
//!
//! [`check_store_legality`] rejects, before scheduling, a store that can touch a region whose rule
//! is `preserved`, unless that rule allows a restored borrow and the store is one: the location is
//! constant, every store that can touch it has exactly that location, and replaying those stores
//! in program order (values read through loads of the location and XORs) ends with the entry
//! value: a save/restore, or the XOR involution of the in-place encoded gather. A borrow leaves the
//! entry value in memory at exit on every path (the program is straight-line and memory edges keep
//! program order between aliasing accesses). Nothing in this module names a region of a particular
//! problem.

pub mod benchmark;

use std::collections::{BTreeMap, BTreeSet, HashMap};

use serde::Deserialize;

use crate::types::{MemLocation, MemOffset, Opcode, Operand, SsaOp, VReg};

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

/// Symbolic word content: the XOR of a set of atoms (`None` = the entry value, `Some(v)` = the
/// value of VReg `v`, opaque). XOR is the symmetric difference.
type Content = BTreeSet<Option<VReg>>;

fn xor(a: &Content, b: &Content) -> Content {
    a.symmetric_difference(b).cloned().collect()
}

/// Whether `loc` holds its entry value at exit: every store that can touch it has exactly this
/// location, and replaying them in program order, with each value read through loads of `loc`
/// (which see the content left by the last earlier store) and XORs, ends with the entry value.
fn restores_entry(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation) -> bool {
    if !matches!(loc.offset, MemOffset::Const(_)) {
        return false;
    }
    let mut stores = Vec::new();
    for (i, op) in ops.iter().enumerate() {
        if op.writes_memory() && op.mem_loc.is_some_and(|l| l.may_alias(&loc)) {
            if op.mem_loc != Some(loc) {
                return false;
            }
            stores.push(i);
        }
    }
    // Content left by the stores before position `p`.
    fn content_before(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation, stores: &[usize],
                      p: usize, depth: usize) -> Content {
        match stores.iter().rev().find(|&&s| s < p) {
            None => BTreeSet::from([None]),
            Some(&s) => match ops[s].srcs.get(1) {
                Some(Operand::VReg(v)) => value(ops, def, loc, stores, *v, depth),
                _ => BTreeSet::from([Some(VReg::scalar(u32::MAX))]),
            },
        }
    }
    fn value(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation, stores: &[usize], v: VReg,
             depth: usize) -> Content {
        let opaque = || BTreeSet::from([Some(v)]);
        let Some(&i) = def.get(&v) else { return opaque() };
        let op = &ops[i];
        if depth > 64 || op.dest != Some(v) {
            return opaque();
        }
        match op.opcode {
            Opcode::Load | Opcode::Vload if op.mem_loc == Some(loc) => {
                content_before(ops, def, loc, stores, i, depth + 1)
            }
            Opcode::Xor => match op.srcs.as_slice() {
                [Operand::VReg(a), Operand::VReg(b)] => xor(&value(ops, def, loc, stores, *a, depth + 1),
                                                            &value(ops, def, loc, stores, *b, depth + 1)),
                _ => opaque(),
            },
            _ => opaque(),
        }
    }
    content_before(ops, def, loc, &stores, ops.len(), 0) == BTreeSet::from([None])
}

/// Reject a store that can leave a preserved region changed (or touch one that allows no
/// borrow). Run on the finished program (after transforms), in program order.
pub fn check_store_legality(ops: &[SsaOp], contract: &MemoryContract, map: &dyn RegionMap) -> Result<(), String> {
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
    let mut def: Option<HashMap<VReg, usize>> = None;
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
        if borrow_ok {
            let def = def.get_or_insert_with(|| {
                ops.iter().enumerate().filter_map(|(i, o)| o.dest.map(|d| (d, i))).collect()
            });
            if restores_entry(ops, def, loc) {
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
    use crate::types::MemRegion;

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
