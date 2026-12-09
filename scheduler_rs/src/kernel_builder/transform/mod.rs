//! Rewrite rules over the emitted SSA program: detect sites, instantiate alternatives,
//! cost them.
//!
//! Target pipeline (docs/EMISSION_STRUCTURE_MODEL.md): emit the canonical program; rules
//! match sites in it; every alternative is built and costed by its op counts per engine
//! category, with shared setup as resources paid once; a selection model chooses one
//! alternative per site; the apply pass rewrites, dead code elimination removes what is no
//! longer used, and the existing scheduling pipeline runs unchanged.
//!
//! This module holds the rules tree access (`tree_access`, instantiated inside the emitter)
//! and hash merge (`hash_merge`, a peephole on the finished program), the cost derivation
//! (`cost`) and the graph surgery API (`surgery`). Emitter region tags (`SsaOp::region`)
//! only propose where to look: every site is verified from the ops' definitions
//! (`Rule::match_site`), and facts that cannot be derived from the ops yet are named on the
//! match with their source (`rule::Fact`).
//!
//! - `graph` - def/use view with dead-code-elimination semantics
//! - `rule` - the `Rule` trait, proposals, facts
//! - `tree_access` - tree access at depth d: matcher, builders, instantiation
//! - `cost` - liveness of every op as a function of the choices, and the cost table
//! - `apply` - rewrite the instantiated canonical program into the program of a selection
//!   (rule `tree-access`, `TransformKind::TreeAccess`)
//! - `surgery` - edits on a finished program: insert, rewire, remove what died, keep the
//!   constants' scheduling alternatives consistent (C13)
//! - `interp` - concrete interpreter of SSA programs, to test that rewrites keep values
//! - `hash_merge` - rule `hash-merge` (hash stages 2+3), a peephole on finished SSA that
//!   reads no emitter state
//! - `values` - constant propagation, the problem's memory layout, declared assumptions
//! - `prune_index` - rule `prune-index` (shared wrap zero, depth-0 index update from a
//!   provably zero index, initial index load dead)
//! - `values_only` - rule `values-only`: the output contract "indices not observed"
//! - `mirror_index` - rule `mirror-index`: the mirrored index `n = L_d - idx` for every index
//!   value or none (catalogue rule 8), depths from the bit-path forms
//! - `select_bits` - rule `select-bits-path`: read the branch bits instead of extracting them
//!   from the index (catalogue rule 11), from bit-path forms proved on the ops
//! - `critical_path` - rules `reassociate-gather-xor`, `index-early-*`, `select-xor-pushdown-*`,
//!   `early-branch-bit`, `hash-tail-fold` (proofs R16 to R19, R28): shorter dependency chains
//!   by regrouping ops
//! - `report` - per-site and cascade cost deltas of a rewrite

pub mod apply;
pub mod address_forms;
pub(crate) mod affine_displacement;
pub(crate) mod affine_packet_address;
pub(crate) mod two_bit_path;
pub(crate) mod coalesce_loads;
pub(crate) mod header_read;
pub(crate) mod pointer_increments;
pub mod cost;
pub mod critical_path;
#[cfg(feature = "cpsat")]
pub(crate) mod gather_pack;
pub mod graph;
#[cfg(feature = "cpsat")]
pub(crate) mod broadcast_reload;
pub mod fused_load_window;
pub mod hash_merge;
pub mod interp;
pub mod memory_bank_select;
pub(crate) mod snapshot_table;
pub(crate) mod loaded_address_field;
pub(crate) mod collected_field_select;
pub(crate) mod child_staging;
pub(crate) mod dead_vstore_padding;
pub mod memory_forward;
pub(crate) mod observed_loads;
pub mod mirror_index;
pub mod prune_index;
pub(crate) mod address_cse;
pub(crate) mod boolean_select_fma;
pub(crate) mod affine_bit_join;
#[cfg(feature = "cpsat")]
pub(crate) mod affine_select;
#[cfg(feature = "cpsat")]
pub(crate) mod carrier_rebias;
pub(crate) mod supplied_affine_select;
pub(crate) mod unit_fma;
#[cfg(feature = "cpsat")]
pub(crate) mod constant_materialization;
#[cfg(feature = "cpsat")]
mod constant_dag;
pub(crate) mod pure_cse;
pub(crate) mod resident_vector_literal;
#[cfg(feature = "cpsat")]
pub(crate) mod resident_scalar_const;
#[cfg(all(test, feature = "cpsat"))]
mod reversible_uniform;
pub(crate) mod rematerialize;
#[cfg(all(test,feature="cpsat"))]
mod tests_stock_rematerialization;
#[cfg(test)]
pub(crate) mod tests_lowered_fixture;
#[cfg(all(test, feature = "cpsat"))]
mod tests_packet_field_lease;
pub(crate) mod pack_xor;
pub(crate) mod xor_masks;
pub(crate) mod packet_grandchild_bank;
pub(crate) mod packet_payload_choice;
#[cfg(feature = "cpsat")]
pub(crate) mod packed_xor_choice;
pub mod report;
pub mod rule;
pub(crate) mod route_produced_lanes;
#[cfg(test)]
mod restored_table;
pub mod joint_table;
pub mod select_bits;
pub mod surgery;
pub mod temporary_memory;
pub mod tree_access;
pub mod values;
pub mod values_only;
pub(crate) mod vector_constants;

#[cfg(test)]
mod tests;
#[cfg(test)]
mod tests_index;
#[cfg(test)]
mod tests_interp;
#[cfg(test)]
mod tests_select_bits;
#[cfg(test)]
mod tests_mirror_index;
#[cfg(test)]
mod tests_tree_access;
#[cfg(test)]
mod tests_values;
#[cfg(test)]
mod tests_framework;
#[cfg(test)]
mod tests_critical_path;

pub use apply::{apply_tree_access_plan, apply_tree_access_selection};
pub use cost::{derive_tree_access_costs, instantiate_tree_access, DerivedCostTable, CATEGORIES};
pub use critical_path::{
    apply_early_branch_bit, apply_early_select_bit, apply_gather_xor, apply_hash_tail_fold, apply_index_early, apply_select_xor, GatherXorRule, HashTailFoldRule,
    HashTailFoldSite, IndexEarlyRule, IndexEarlySites, SelectXorRounds, EarlyBranchBitRule, EarlyBranchBitSite, SelectXorRule,
};
pub use graph::SsaGraph;
pub use hash_merge::{apply_hash_merge, HashMergeReport, HashMergeRule, HashMergeSite, ProposalSource};
pub use mirror_index::{apply_mirror_index, MirrorIndexRule, MirrorPlan};
pub use prune_index::{apply_prune_index, PruneIndexRule, PruneIndexSite, PruneKind};
pub use report::RuleReport;
pub use rule::{Fact, FactSource, Proposal, Rejection, Rule};
pub use select_bits::{apply_select_bits, BitForm, BitPaths, SelectBitsRule, SelectBitsSite};
pub use surgery::{Stamp, Surgery, SurgeryReport};
pub use tree_access::{TreeAccessInstantiation, TreeAccessRule, TreeAccessSite};
pub use values::{Address, Assumption, MemoryLayout, ValueFacts};
pub use values_only::{apply_values_only, IndexStoreSite, ValuesOnlyRule};

mod address_bounds;
mod constant_proofs;
mod cursor_mask;
pub mod origin_delta;
pub(crate) mod origin_apply;
mod origin_metadata;
pub mod shared_route;

#[cfg(test)]
mod tests_conditional_window;

#[cfg(test)]
mod tests_cross_round_bank;
#[cfg(all(test, feature = "cpsat"))]
mod tests_semantic_splat;
#[cfg(feature = "cpsat")]
pub(crate) mod semantic_splat;
