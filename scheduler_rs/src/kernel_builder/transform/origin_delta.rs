//! Modular arithmetic checks for a proposed per-lane origin displacement.
//!
//! These checks are only one part of a rewrite certificate: the caller must
//! prove constant values for every allowed encoding, memory safety, operand
//! widths, SSA ownership and all observable effects before applying edits.

#[derive(Clone, Copy, Debug)]
pub(crate) enum Formula {
    Literal {
        old: u32,
        new: u32,
    },
    Copy,
    Add,
    Sub,
    Mul {
        left: Option<u32>,
        right: Option<u32>,
    },
    Fma {
        left: Option<u32>,
        right: Option<u32>,
    },
    Select,
    Opaque,
}

/// Check that output displacement follows from input displacements mod 2^32.
/// A supplied constant means the caller proved that value in every legal
/// encoding, including any implicit or alternative producers.
pub(crate) fn check(formula: Formula, input: &[u32], output: u32) -> bool {
    let equal = |expected: u32| expected == output;
    match (formula, input) {
        (Formula::Literal { old, new }, []) => equal(new.wrapping_sub(old)),
        (Formula::Copy, [a]) => equal(*a),
        (Formula::Add, [a, b]) => equal(a.wrapping_add(*b)),
        (Formula::Sub, [a, b]) => equal(a.wrapping_sub(*b)),
        (Formula::Mul { left: Some(k), .. }, [a, b]) if *a == 0 => equal(k.wrapping_mul(*b)),
        (Formula::Mul { right: Some(k), .. }, [a, b]) if *b == 0 => equal(k.wrapping_mul(*a)),
        (Formula::Fma { left: Some(k), .. }, [a, b, c]) if *a == 0 => {
            equal(k.wrapping_mul(*b).wrapping_add(*c))
        }
        (Formula::Fma { right: Some(k), .. }, [a, b, c]) if *b == 0 => {
            equal(k.wrapping_mul(*a).wrapping_add(*c))
        }
        (Formula::Select, [predicate, a, b]) => *predicate == 0 && a == b && equal(*a),
        (Formula::Opaque, values) => values.iter().all(|v| *v == 0) && output == 0,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::{check, Formula};

    #[test]
    fn wrap_and_coupled_product() {
        let k = 0x4000_0001u32;
        for d in [0, 1, 7, u32::MAX] {
            assert!(check(Formula::Literal { old: 0, new: d }, &[], d));
            assert!(check(
                Formula::Mul {
                    left: None,
                    right: Some(k)
                },
                &[d, 0],
                k.wrapping_mul(d)
            ));
            let product = k.wrapping_mul(d);
            assert!(check(Formula::Add, &[product, product.wrapping_neg()], 0));
            assert!(check(Formula::Sub, &[d, d], 0));
            assert!(check(Formula::Copy, &[d], d));
        }
    }

    #[test]
    fn refuses_unproved_factors_and_changed_predicates() {
        assert!(!check(
            Formula::Mul {
                left: None,
                right: None
            },
            &[7, 0],
            0
        ));
        assert!(!check(
            Formula::Mul {
                left: None,
                right: Some(2)
            },
            &[7, 1],
            14
        ));
        assert!(!check(Formula::Select, &[1, 7, 7], 7));
        assert!(!check(Formula::Select, &[0, 7, 8], 7));
        assert!(check(Formula::Select, &[0, 7, 7], 7));
        assert!(check(
            Formula::Fma {
                left: None,
                right: Some(2)
            },
            &[7, 0, 3],
            17
        ));
        assert!(!check(Formula::Opaque, &[0, 1], 0));
        assert!(check(Formula::Opaque, &[0, 0], 0));
    }
}
