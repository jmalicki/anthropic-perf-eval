//! Remove lane rows implied by sorted lanes (`--cpsat-lane-compaction`).
//!
//! With a sorted lane model every shiftable op has the chain `lane_0 <= lane_1 <= ... <= lane_7`
//! (`lane_order_*` rows). Many rows bound every lane of an op alike: `lane_i >= c_p + 1` for a
//! producer (`shift_alu_prec_*_valu`, `_off`, select and vbroadcast precedences),
//! `completion >= lane_i` (`completion_ge_alu_*`), `lane_i >= start` (`scratch_shifted_start_ge_alu_*`).
//! Given the chain, the row on one end lane implies the row on every other lane: a row that
//! grows with the lane needs only `lane_0`, a row that shrinks with it only `lane_7`.
//!
//! The pass works on the exported proto and recognises rows by shape, not by name:
//!
//! * a linear row with exactly one variable of a chain, coefficient `a != 0`;
//! * one-sided domain: `[lb, +inf)` or `(-inf, ub]`;
//! * a witness row: the same enforcement literals, the same other terms in the same order, the same
//!   domain, with the chain's end lane instead (`lane_0` if the row is `>= lb` and `a > 0` or
//!   `<= ub` and `a < 0`, `lane_7` otherwise).
//!
//! The row is then implied by its witness and the lane order (Z3: `LANE-compact-*` in
//! `verification/lane_model.py`). The chain rows are checked to be present, unconditional, in
//! the final model before any chain is used; a chain whose order rows are missing is left
//! alone, and order rows are never removed (they mention two lanes of one chain). Rows with a
//! two-sided domain (the pinned lanes, the interval binding) are never candidates. Element-wise
//! rows (`shift_alu_prec_*_on`, lane `i` after lane `i` of another op) have no witness with
//! identical other terms, so they are kept.
//!
//! A witness can itself be removed when its row mentions lanes of two chains: it is on the end
//! lane of chain A but may be a non-end member of chain B's group, removed through B's own
//! witness. That stays sound by induction. Count, for a row, the chains of which it holds a
//! non-end lane: a removed row's witness has one fewer (the same lane of every other chain,
//! the end lane of the chain it was grouped by). So witnesses form chains that strictly
//! decrease this count and end at a row with no non-end lane, which is never removed. Each
//! removed row is implied by the rows kept: follow its witness chain, one Z3 step per link.
//!
//! The rewrite keeps exactly the same feasible assignments. Variables, domains, hints,
//! objective and search strategies are untouched.

use cp_sat::proto::{constraint_proto::Constraint, ConstraintProto, CpModelProto};
use std::collections::BTreeMap;

/// Which side a one-sided row bounds.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
enum Side {
    /// `expr >= lb`
    Lower(i64),
    /// `expr <= ub`
    Upper(i64),
}

/// A row with one chain variable taken out: everything else that must match its witness.
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Debug)]
struct Key {
    chain: usize,
    position_in_row: usize,
    coeff: i64,
    side: Side,
    enforcement: Vec<i32>,
    other_vars: Vec<i32>,
    other_coeffs: Vec<i64>,
}

fn side_of(domain: &[i64]) -> Option<Side> {
    match *domain {
        [lb, ub] if ub == i64::MAX && lb != i64::MIN => Some(Side::Lower(lb)),
        [lb, ub] if lb == i64::MIN && ub != i64::MAX => Some(Side::Upper(ub)),
        _ => None,
    }
}

/// Whether `row` is `chain[k] <= chain[k + 1]` without enforcement, in either orientation.
fn is_order_row(row: &ConstraintProto, low: i32, high: i32) -> bool {
    if !row.enforcement_literal.is_empty() {
        return false;
    }
    let Some(Constraint::Linear(lin)) = row.constraint.as_ref() else {
        return false;
    };
    match (lin.vars.as_slice(), lin.coeffs.as_slice(), side_of(&lin.domain)) {
        // high - low >= lb with lb >= 0, or low - high <= ub with ub <= 0
        ([a, b], [1, -1], Some(Side::Lower(lb))) => *a == high && *b == low && lb >= 0,
        ([a, b], [-1, 1], Some(Side::Lower(lb))) => *a == low && *b == high && lb >= 0,
        ([a, b], [1, -1], Some(Side::Upper(ub))) => *a == low && *b == high && ub <= 0,
        ([a, b], [-1, 1], Some(Side::Upper(ub))) => *a == high && *b == low && ub <= 0,
        _ => false,
    }
}

/// Mark the rows implied by sorted lane chains. `chains` lists, per shiftable op, its lane
/// variables in order (lane 0 first).
fn find_implied_rows(model: &CpModelProto, chains: &[Vec<i32>]) -> Vec<bool> {
    let mut removed = vec![false; model.constraints.len()];
    // Chains whose every order row is present and unconditional.
    let mut order_present: BTreeMap<(i32, i32), bool> = BTreeMap::new();
    for chain in chains {
        for w in chain.windows(2) {
            order_present.insert((w[0], w[1]), false);
        }
    }
    for row in &model.constraints {
        if let Some(Constraint::Linear(lin)) = row.constraint.as_ref() {
            if let [a, b] = lin.vars[..] {
                for (low, high) in [(a, b), (b, a)] {
                    if let Some(seen) = order_present.get_mut(&(low, high)) {
                        if is_order_row(row, low, high) {
                            *seen = true;
                        }
                    }
                }
            }
        }
    }
    let mut lane_of: BTreeMap<i32, (usize, usize)> = BTreeMap::new();
    for (ci, chain) in chains.iter().enumerate() {
        if chain.len() < 2 || !chain.windows(2).all(|w| order_present[&(w[0], w[1])]) {
            continue;
        }
        for (k, &v) in chain.iter().enumerate() {
            lane_of.insert(v, (ci, k));
        }
    }

    // Group candidate rows by everything but the chain variable.
    let mut groups: BTreeMap<Key, Vec<(usize, usize)>> = BTreeMap::new(); // key -> (lane index, row)
    for (r, row) in model.constraints.iter().enumerate() {
        let Some(Constraint::Linear(lin)) = row.constraint.as_ref() else {
            continue;
        };
        let Some(side) = side_of(&lin.domain) else {
            continue;
        };
        let hits: Vec<(usize, usize, usize)> =
            lin.vars.iter().enumerate().filter_map(|(pos, v)| lane_of.get(v).map(|&(c, k)| (pos, c, k))).collect();
        // Exactly one variable of a given chain; other chains' lanes may appear as other terms.
        let mut by_chain: BTreeMap<usize, Vec<(usize, usize)>> = BTreeMap::new();
        for &(pos, c, k) in &hits {
            by_chain.entry(c).or_default().push((pos, k));
        }
        for (&chain, at) in &by_chain {
            let [(pos, k)] = at[..] else { continue };
            let coeff = lin.coeffs[pos];
            if coeff == 0 {
                continue;
            }
            let mut enforcement = row.enforcement_literal.clone();
            enforcement.sort_unstable();
            let key = Key {
                chain,
                position_in_row: pos,
                coeff,
                side,
                enforcement,
                other_vars: lin.vars.iter().enumerate().filter(|&(i, _)| i != pos).map(|(_, &v)| v).collect(),
                other_coeffs: lin.coeffs.iter().enumerate().filter(|&(i, _)| i != pos).map(|(_, &c)| c).collect(),
            };
            groups.entry(key).or_default().push((k, r));
        }
    }

    for (key, members) in &groups {
        let last = chains[key.chain].len() - 1;
        // The row grows with the lane when it is a lower bound and a > 0, or an upper bound
        // and a < 0: then the smallest lane is the hardest, lane 0. Otherwise lane `last`.
        let grows = matches!((key.side, key.coeff > 0), (Side::Lower(_), true) | (Side::Upper(_), false));
        let end = if grows { 0 } else { last };
        if !members.iter().any(|&(k, _)| k == end) {
            continue;
        }
        for &(k, r) in members {
            if k != end {
                removed[r] = true;
            }
        }
    }
    removed
}

/// Remove the lane rows implied by sorted lanes, in place.
///
/// # Arguments
/// * `model` - The finished model (call after the last use of constraint handles)
/// * `chains` - Lane variable indices of each shiftable op, lane 0 first
///
/// # Returns
/// The number of rows removed.
pub(super) fn compact_sorted_lanes(model: &mut CpModelProto, chains: &[Vec<i32>]) -> usize {
    let removed = find_implied_rows(model, chains);
    super::precedence_compaction::remove_rows(model, &removed)
}

/// The guard itself, for the coverage test: indices of the rows `compact_sorted_lanes` would
/// remove from `model` (the precondition of LANE-compact-implied holds for each of them).
pub(crate) fn implied_lane_rows(model: &CpModelProto, chains: &[Vec<i32>]) -> Vec<usize> {
    find_implied_rows(model, chains).into_iter().enumerate().filter_map(|(r, gone)| gone.then_some(r)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{IntegerVariableProto, LinearConstraintProto};

    fn lin(name: &str, vars: &[i32], coeffs: &[i64], domain: [i64; 2], guards: &[i32]) -> ConstraintProto {
        ConstraintProto {
            name: name.into(),
            enforcement_literal: guards.to_vec(),
            constraint: Some(Constraint::Linear(LinearConstraintProto {
                vars: vars.to_vec(),
                coeffs: coeffs.to_vec(),
                domain: domain.to_vec(),
            })),
            ..Default::default()
        }
    }

    const INF: i64 = i64::MAX;
    const NINF: i64 = i64::MIN;

    /// Variables 0..3: lanes of op A; 4: producer cycle; 5: completion; 6: shift literal;
    /// 7..10: lanes of op B.
    fn base(order: bool) -> CpModelProto {
        let mut constraints = Vec::new();
        if order {
            for k in 0..3 {
                constraints.push(lin(&format!("order_a_{k}"), &[k + 1, k], &[1, -1], [0, INF], &[]));
                constraints.push(lin(&format!("order_b_{k}"), &[k + 8, k + 7], &[1, -1], [0, INF], &[]));
            }
        }
        CpModelProto {
            variables: (0..11)
                .map(|i| IntegerVariableProto {
                    domain: if i == 6 { vec![0, 1] } else { vec![0, 50] },
                    ..Default::default()
                })
                .collect(),
            constraints,
            ..Default::default()
        }
    }

    fn names(model: &CpModelProto) -> Vec<String> {
        model.constraints.iter().map(|r| r.name.clone()).filter(|n| !n.starts_with("order")).collect()
    }

    #[test]
    fn keeps_the_end_lane_of_each_one_sided_row_family() {
        let mut model = base(true);
        for k in 0..4 {
            // lane_k - c_p >= 1 (enforced by the shift literal): keep lane 0
            model.constraints.push(lin(&format!("prec_{k}"), &[k, 4], &[1, -1], [1, INF], &[6]));
            // completion - lane_k >= 0: keep lane 3
            model.constraints.push(lin(&format!("compl_{k}"), &[5, k], &[1, -1], [0, INF], &[]));
            // lane_k - c_p <= 40 (upper side, a > 0): keep lane 3
            model.constraints.push(lin(&format!("upper_{k}"), &[k, 4], &[1, -1], [NINF, 40], &[]));
            // element-wise: lane_k(A) - lane_k(B) >= 1: no witness, kept
            model.constraints.push(lin(&format!("elem_{k}"), &[k, k + 7], &[1, -1], [1, INF], &[6]));
        }
        let removed = compact_sorted_lanes(&mut model, &[vec![0, 1, 2, 3], vec![7, 8, 9, 10]]);
        assert_eq!(removed, 9);
        assert_eq!(names(&model), ["prec_0", "elem_0", "elem_1", "elem_2", "compl_3", "upper_3", "elem_3"]);
    }

    #[test]
    fn needs_identical_guards_domain_and_other_terms() {
        let mut model = base(true);
        model.constraints.push(lin("w", &[0, 4], &[1, -1], [1, INF], &[6]));
        model.constraints.push(lin("other_guard", &[1, 4], &[1, -1], [1, INF], &[-7]));
        model.constraints.push(lin("other_lb", &[2, 4], &[1, -1], [2, INF], &[6]));
        model.constraints.push(lin("other_coeff", &[3, 4], &[1, -2], [1, INF], &[6]));
        model.constraints.push(lin("two_sided", &[1, 4], &[1, -1], [1, 9], &[6]));
        assert_eq!(compact_sorted_lanes(&mut model, &[vec![0, 1, 2, 3]]), 0);
    }

    #[test]
    fn leaves_a_chain_without_its_order_rows_alone() {
        let mut model = base(false);
        model.constraints.push(lin("a", &[0, 4], &[1, -1], [1, INF], &[]));
        model.constraints.push(lin("b", &[1, 4], &[1, -1], [1, INF], &[]));
        assert_eq!(compact_sorted_lanes(&mut model, &[vec![0, 1, 2, 3]]), 0);
        // One conditional order row is not enough either.
        let mut model = base(true);
        model.constraints[0].enforcement_literal = vec![6];
        model.constraints.push(lin("a", &[0, 4], &[1, -1], [1, INF], &[]));
        model.constraints.push(lin("b", &[1, 4], &[1, -1], [1, INF], &[]));
        assert_eq!(compact_sorted_lanes(&mut model, &[vec![0, 1, 2, 3]]), 0);
    }

    /// xorshift64* (deterministic; no dependency).
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
        }
        fn below(&mut self, n: u64) -> u64 {
            self.next() % n
        }
    }

    /// Whether `x` (one value per variable) satisfies every linear row of `model`.
    fn feasible(model: &CpModelProto, x: &[i64]) -> bool {
        model.constraints.iter().all(|row| {
            let Some(Constraint::Linear(lin)) = row.constraint.as_ref() else { return true };
            let lit = |l: i32| if l >= 0 { x[l as usize] == 1 } else { x[(!l) as usize] == 0 };
            if !row.enforcement_literal.iter().all(|&l| lit(l)) {
                return true;
            }
            let v: i64 = lin.vars.iter().zip(&lin.coeffs).map(|(&v, &c)| c * x[v as usize]).sum();
            lin.domain.chunks(2).any(|d| d[0] <= v && v <= d[1])
        })
    }

    /// Property test against the Z3 statement: on random small models (two 3-lane chains,
    /// two other integers, one literal, values 0..=2) the compact model has exactly the
    /// feasible assignments of the original, for every assignment.
    #[test]
    fn random_models_keep_exactly_their_feasible_assignments() {
        let mut rng = Rng(0x9E37_79B9_7F4A_7C15);
        let chains = vec![vec![0, 1, 2], vec![3, 4, 5]];
        let (others, lit) = ([6, 7], 8);
        let mut total_removed = 0;
        for _ in 0..300 {
            let mut model = CpModelProto {
                variables: (0..9)
                    .map(|i| IntegerVariableProto {
                        domain: if i == lit { vec![0, 1] } else { vec![0, 2] },
                        ..Default::default()
                    })
                    .collect(),
                ..Default::default()
            };
            for chain in &chains {
                for w in chain.windows(2) {
                    if rng.below(10) > 0 {
                        model.constraints.push(lin("order", &[w[1], w[0]], &[1, -1], [0, INF], &[]));
                    }
                }
            }
            for _ in 0..6 {
                let ci = rng.below(2) as usize;
                let (chain, other) = (&chains[ci], &chains[1 - ci]);
                let coeff = [-2i64, -1, 1, 2][rng.below(4) as usize];
                let mut vars = vec![0];
                let mut coeffs = vec![coeff];
                for &o in &others {
                    if rng.below(2) == 0 {
                        vars.push(o);
                        coeffs.push([-1i64, 1][rng.below(2) as usize]);
                    }
                }
                if rng.below(4) == 0 {
                    // a lane of the other chain: same index (element-wise) or a fixed one
                    vars.push(-1);
                    coeffs.push(-1);
                }
                let b = rng.below(7) as i64 - 3;
                let domain = match rng.below(3) {
                    0 => [b, INF],
                    1 => [NINF, b],
                    _ => [b, b + 2],
                };
                let guards: Vec<i32> = match rng.below(3) {
                    0 => vec![],
                    1 => vec![lit],
                    _ => vec![!lit],
                };
                let elementwise = rng.below(2) == 0;
                // The same row on every lane of the chain (sometimes one lane missing).
                let skip = if rng.below(3) == 0 { rng.below(3) as usize } else { usize::MAX };
                for k in 0..chain.len() {
                    if k == skip {
                        continue;
                    }
                    let vs: Vec<i32> = vars
                        .iter()
                        .enumerate()
                        .map(|(i, &v)| match (i, v) {
                            (0, _) => chain[k],
                            (_, -1) => other[if elementwise { k } else { 0 }],
                            _ => v,
                        })
                        .collect();
                    model.constraints.push(lin("row", &vs, &coeffs, domain, &guards));
                }
            }
            let before = model.clone();
            total_removed += compact_sorted_lanes(&mut model, &chains);
            for code in 0..3i64.pow(8) * 2 {
                let mut x = vec![0i64; 9];
                let mut c = code;
                x[lit as usize] = c % 2;
                c /= 2;
                for v in x.iter_mut().take(8) {
                    *v = c % 3;
                    c /= 3;
                }
                assert_eq!(feasible(&before, &x), feasible(&model, &x), "assignment {x:?}");
            }
        }
        assert!(total_removed > 100, "the property test exercised too few removals: {total_removed}");
    }

    /// The guard rejects an unproved shape: lane k of a reader waiting for its own producer
    /// p_k (LANE-sort-lane-specific-producers). No row of that family is removed.
    #[test]
    fn guard_rejects_lane_specific_producers() {
        let mut model = base(true);
        model.variables.extend((0..4).map(|_| IntegerVariableProto { domain: vec![0, 50], ..Default::default() }));
        for k in 0..4 {
            model.constraints.push(lin(&format!("own_{k}"), &[k, 11 + k], &[1, -1], [1, INF], &[]));
        }
        assert!(implied_lane_rows(&model, &[vec![0, 1, 2, 3]]).is_empty());
    }

    #[test]
    fn without_the_end_lane_row_nothing_is_removed() {
        let mut model = base(true);
        model.constraints.push(lin("b", &[1, 4], &[1, -1], [1, INF], &[]));
        model.constraints.push(lin("c", &[2, 4], &[1, -1], [1, INF], &[]));
        assert_eq!(compact_sorted_lanes(&mut model, &[vec![0, 1, 2, 3]]), 0);
    }
}
