use blind_bigint::Nat;
use blind_core::d0::{MatrixHash, SupportHash};
use blind_core::hierarchy::summary::ChildSummary;
use blind_core::pool::Limits;
use blind_core::Pool;
use blind_ir::{decompose_region, IrHash, RegionIr, RegionItem};
use rusqlite::{params, OptionalExtension};
use rustc_hash::FxHashSet;
use std::collections::VecDeque;

use crate::codec_bin::{decode_matrix, decode_region, decode_summary};
use crate::entries::hydrate_support_with_entries;
use crate::{encode_limits, read_hash16, DiskStore, StoreError};

/// Hydration counts produced by [`DiskStore::load_selected`].
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct LoadStats {
    pub requested_pids: usize,
    pub matched_pids: usize,
    pub ir_loaded: usize,
    pub summary_loaded: usize,
    pub d0_links_loaded: usize,
    pub matrix_loaded: usize,
    pub support_loaded: usize,
    pub entries_loaded: usize,
}

impl LoadStats {
    #[must_use]
    pub const fn total_loaded(&self) -> usize {
        self.matched_pids
            + self.ir_loaded
            + self.summary_loaded
            + self.d0_links_loaded
            + self.matrix_loaded
            + self.support_loaded
            + self.entries_loaded
    }
}

fn collect_ir_closure_targets(
    ir: &RegionIr,
    ir_queue: &mut VecDeque<IrHash>,
    visited_irs: &mut FxHashSet<IrHash>,
    sub_ir_queue: &mut VecDeque<IrHash>,
    visited_sub_irs: &mut FxHashSet<IrHash>,
) {
    if visited_sub_irs.insert(ir.ir_hash) {
        sub_ir_queue.push_back(ir.ir_hash);
    }

    let decomp = decompose_region(ir);
    if decomp.parts.len() > 1 || !decomp.write_only_sinks.is_empty() {
        for part in &decomp.parts {
            if visited_sub_irs.insert(part.region.ir_hash) {
                sub_ir_queue.push_back(part.region.ir_hash);
            }
        }
    }

    let mut stack: Vec<&RegionIr> = vec![ir];
    while let Some(cur) = stack.pop() {
        for item in &cur.items {
            if let RegionItem::CallNode { child, .. } = item {
                if visited_irs.insert(child.ir_hash) {
                    ir_queue.push_back(child.ir_hash);
                }
                if visited_sub_irs.insert(child.ir_hash) {
                    sub_ir_queue.push_back(child.ir_hash);
                }
                let child_decomp = decompose_region(child);
                if child_decomp.parts.len() > 1 || !child_decomp.write_only_sinks.is_empty() {
                    for part in &child_decomp.parts {
                        if visited_sub_irs.insert(part.region.ir_hash) {
                            sub_ir_queue.push_back(part.region.ir_hash);
                        }
                    }
                }
                stack.push(child);
            }
        }
    }
}

impl DiskStore {
    /// Hydrate ONLY the transitive dependency closure of `requests` into `pool`
    /// (`pid_index -> ir_programs -> d0_links + child_summaries -> matrices + supports + d0_entries`).
    pub fn load_selected(
        &self,
        pool: &mut Pool,
        requests: &[(Nat, Limits)],
    ) -> Result<LoadStats, StoreError> {
        let mut stats = LoadStats {
            requested_pids: requests.len(),
            ..LoadStats::default()
        };

        let mut ir_queue: VecDeque<IrHash> = VecDeque::new();
        let mut visited_irs: FxHashSet<IrHash> = FxHashSet::default();
        let mut sub_ir_queue: VecDeque<IrHash> = VecDeque::new();
        let mut visited_sub_irs: FxHashSet<IrHash> = FxHashSet::default();
        let mut mat_queue: VecDeque<MatrixHash> = VecDeque::new();
        let mut visited_mats: FxHashSet<MatrixHash> = FxHashSet::default();
        let mut sup_queue: VecDeque<SupportHash> = VecDeque::new();
        let mut visited_sups: FxHashSet<SupportHash> = FxHashSet::default();

        {
            let mut stmt_pid = self.conn.prepare_cached(
                "SELECT ir_hash FROM pid_index WHERE pid_dec = ?1 AND limits_key = ?2",
            )?;
            for (pid, limits) in requests {
                let pid_dec = pid.to_decimal_string();
                let limits_key = encode_limits(limits);
                let hb: Option<Vec<u8>> = stmt_pid
                    .query_row(params![pid_dec, limits_key.as_slice()], |r| r.get(0))
                    .optional()?;
                if let Some(hb) = hb {
                    let ih = IrHash(read_hash16(&hb, "ir hash")?);
                    pool.insert_loaded_pid_index(pid.clone(), *limits, ih);
                    stats.matched_pids += 1;
                    if visited_irs.insert(ih) {
                        ir_queue.push_back(ih);
                    }
                }
            }
        }

        while !ir_queue.is_empty() || !sub_ir_queue.is_empty() {
            while let Some(ih) = ir_queue.pop_front() {
                let blob: Option<Vec<u8>> = self
                    .conn
                    .prepare_cached("SELECT canonical_blob FROM ir_programs WHERE ir_hash = ?1")?
                    .query_row([ih.0.as_slice()], |r| r.get(0))
                    .optional()?;
                if let Some(blob) = blob {
                    let ir = decode_region(&blob).map_err(StoreError::Decode)?;
                    collect_ir_closure_targets(
                        &ir,
                        &mut ir_queue,
                        &mut visited_irs,
                        &mut sub_ir_queue,
                        &mut visited_sub_irs,
                    );
                    pool.insert_loaded_ir(ir);
                    stats.ir_loaded += 1;
                } else if visited_sub_irs.insert(ih) {
                    sub_ir_queue.push_back(ih);
                }
            }

            while let Some(sub_ih) = sub_ir_queue.pop_front() {
                let link: Option<(Vec<u8>, Vec<u8>)> = self
                    .conn
                    .prepare_cached("SELECT mat_hash, sup_hash FROM d0_links WHERE ir_hash = ?1")?
                    .query_row([sub_ih.0.as_slice()], |r| Ok((r.get(0)?, r.get(1)?)))
                    .optional()?;
                if let Some((mhb, shb)) = link {
                    let mh = MatrixHash(read_hash16(&mhb, "matrix hash")?);
                    let sh = SupportHash(read_hash16(&shb, "support hash")?);
                    pool.insert_loaded_d0_link(sub_ih, mh, sh);
                    stats.d0_links_loaded += 1;
                    if visited_mats.insert(mh) {
                        mat_queue.push_back(mh);
                    }
                    if visited_sups.insert(sh) {
                        sup_queue.push_back(sh);
                    }
                }

                let sum_row: Option<(i64, Vec<u8>)> = self
                    .conn
                    .prepare_cached("SELECT kind, payload FROM summaries WHERE ir_hash = ?1")?
                    .query_row([sub_ih.0.as_slice()], |r| Ok((r.get(0)?, r.get(1)?)))
                    .optional()?;
                if let Some((kind, payload)) = sum_row {
                    let summary =
                        decode_summary(kind as u8, &payload).map_err(StoreError::Decode)?;
                    if let ChildSummary::PureD0 {
                        mat_hash,
                        support_hash,
                        ..
                    } = &summary
                    {
                        if visited_mats.insert(*mat_hash) {
                            mat_queue.push_back(*mat_hash);
                        }
                        if visited_sups.insert(*support_hash) {
                            sup_queue.push_back(*support_hash);
                        }
                    }
                    pool.insert_loaded_summary(sub_ih, summary);
                    stats.summary_loaded += 1;
                }
            }
        }

        while let Some(mh) = mat_queue.pop_front() {
            let row: Option<(i64, i64, i64, Vec<u8>)> = self
                .conn
                .prepare_cached("SELECT rows, cols, codec, data FROM matrices WHERE mat_hash = ?1")?
                .query_row([mh.0.as_slice()], |r| {
                    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
                })
                .optional()?;
            if let Some((r, c, codec, data)) = row {
                let mat = decode_matrix(r as usize, c as usize, codec as u8, &data)
                    .map_err(StoreError::Decode)?;
                pool.insert_loaded_matrix(mat);
                stats.matrix_loaded += 1;
            }
            let min_pid: Option<String> = self
                .conn
                .prepare_cached(
                    "SELECT min_pid_dec FROM reverse_pids WHERE kind = 1 AND hash = ?1",
                )?
                .query_row([mh.0.as_slice()], |r| r.get(0))
                .optional()?;
            if let Some(pid_dec) = min_pid {
                let pid = Nat::from_decimal_str(&pid_dec).map_err(StoreError::Decode)?;
                pool.insert_loaded_reverse_pid(1, mh.0, pid);
            }
        }

        let mut tracker = self.tracker.borrow_mut();
        while let Some(sh) = sup_queue.pop_front() {
            let blob: Option<Vec<u8>> = self
                .conn
                .prepare_cached("SELECT orbits_blob FROM supports WHERE sup_hash = ?1")?
                .query_row([sh.0.as_slice()], |r| r.get(0))
                .optional()?;
            if let Some(blob) = blob {
                let (sg, entry_count) =
                    hydrate_support_with_entries(&self.conn, sh, &blob, &mut tracker)?;
                pool.insert_loaded_support(sg);
                stats.support_loaded += 1;
                stats.entries_loaded += entry_count;
            }
        }

        pool.enforce_budget();
        Ok(stats)
    }
}
