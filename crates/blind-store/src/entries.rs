use blind_core::d0::{GuardFlowPlan, LeafMatrix, MaskKey, NatMatrix, SupportGraph, SupportHash};
use blind_core::StopResult;
use blind_ir::{CompactOp, IrHash};
use rusqlite::{params, OptionalExtension, Transaction};
use rustc_hash::{FxHashMap, FxHashSet};
use std::sync::Arc;

use crate::codec_bin::{
    decode_first_zero_key, decode_leaf_matrix, decode_mask, decode_orbit_node, decode_stop_result,
    decode_support, encode_first_zero_key, encode_leaf_matrix, encode_mask, encode_orbit_node,
    encode_stop_result, encode_support_matrix, read_encoded_mat, read_mask, read_ops,
    write_encoded_mat, write_mask, write_ops, BinReader, BinWriter,
};
use crate::{unix_now, DiskStore, StoreError};

/// `d0_entries.slot` for individual `SupportGraph` orbit nodes (`mask -> SupportNode`).
pub const SLOT_SUPPORT_ORBIT: i64 = 5;
/// `d0_entries.slot` for cached `first_zero` facts (`(mask, stop_var) -> StopResult`).
pub const SLOT_FIRST_ZERO: i64 = 6;
/// `d0_entries.slot` for `LeafMatrix` ROBDD / `GuardFlowPlan` snapshots.
pub const SLOT_LEAF_OR_GUARD: i64 = 80;

const ENTRY_KEY_LEAF_MATRIX: &[u8] = b"leaf_matrix";
const ENTRY_KEY_GUARD_FLOW: &[u8] = b"guard_flow";

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DeltaSaveStats {
    pub total_rows: usize,
    pub d0_entry_rows: usize,
    pub written_bytes: usize,
}

#[derive(Default)]
pub(crate) struct EntryTracker {
    known_supports: FxHashSet<SupportHash>,
    known_orbits: FxHashMap<SupportHash, FxHashSet<MaskKey>>,
    known_first_zero: FxHashMap<([u8; 16], MaskKey, usize), Vec<u8>>,
}

impl EntryTracker {
    pub(crate) fn clear(&mut self) {
        self.known_supports.clear();
        self.known_orbits.clear();
        self.known_first_zero.clear();
    }

    pub(crate) fn record_loaded_support(&mut self, sh: SupportHash, sg: &SupportGraph) {
        self.known_supports.insert(sh);
        let set = self.known_orbits.entry(sh).or_default();
        set.reserve(sg.nodes.len());
        for k in sg.nodes.keys() {
            set.insert(k.clone());
        }
    }
}

fn ensure_support_tracked(
    tx: &Transaction<'_>,
    now: i64,
    tracker: &mut EntryTracker,
    sh: SupportHash,
    sg: &SupportGraph,
    stats: &mut DeltaSaveStats,
) -> Result<(), StoreError> {
    if tracker.known_supports.contains(&sh) {
        return Ok(());
    }
    let existing_blob: Option<Vec<u8>> = tx
        .query_row(
            "SELECT orbits_blob FROM supports WHERE sup_hash = ?1",
            [sh.0.as_slice()],
            |r| r.get(0),
        )
        .optional()?;

    match existing_blob {
        None => {
            let blob = encode_support_matrix(&sg.matrix);
            tx.execute(
                "INSERT INTO supports (sup_hash, width, orbits_blob, updated_at)
                 VALUES (?1, ?2, ?3, ?4)",
                params![sh.0.as_slice(), sg.matrix.width as i64, blob, now],
            )?;
            stats.total_rows += 1;
            stats.written_bytes += blob.len();
            tracker.known_supports.insert(sh);
            tracker.known_orbits.entry(sh).or_default();
        }
        Some(blob) => {
            tracker.known_supports.insert(sh);
            let known = tracker.known_orbits.entry(sh).or_default();
            let mut stmt = tx.prepare_cached(
                "SELECT entry_key FROM d0_entries WHERE owner = ?1 AND slot = ?2",
            )?;
            let mut rows = stmt.query(params![sh.0.as_slice(), SLOT_SUPPORT_ORBIT])?;
            while let Some(row) = rows.next()? {
                let kb: Vec<u8> = row.get(0)?;
                let mask = decode_mask(&kb).map_err(StoreError::Decode)?;
                known.insert(mask);
            }
            // Seed any inline nodes present in legacy v3 `supports.orbits_blob`.
            let legacy = decode_support(sh, &blob).map_err(StoreError::Decode)?;
            for k in legacy.nodes.keys() {
                known.insert(k.clone());
            }
        }
    }
    Ok(())
}

pub(crate) fn write_support_rows_incremental<'a>(
    tx: &Transaction<'_>,
    now: i64,
    tracker: &mut EntryTracker,
    items: impl Iterator<Item = (&'a SupportHash, &'a SupportGraph)>,
) -> Result<DeltaSaveStats, StoreError> {
    let mut stats = DeltaSaveStats::default();
    for (&sh, sg) in items {
        ensure_support_tracked(tx, now, tracker, sh, sg, &mut stats)?;
        let known = tracker.known_orbits.entry(sh).or_default();
        let mut stmt = tx.prepare_cached(
            "INSERT INTO d0_entries (owner, slot, entry_key, value, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(owner, slot, entry_key) DO UPDATE SET
                 value = excluded.value,
                 updated_at = excluded.updated_at",
        )?;
        for (mask, node) in &sg.nodes {
            if known.contains(mask) {
                continue;
            }
            let key = encode_mask(mask);
            let val = encode_orbit_node(node);
            stmt.execute(params![
                sh.0.as_slice(),
                SLOT_SUPPORT_ORBIT,
                key.as_slice(),
                val.as_slice(),
                now
            ])?;
            stats.total_rows += 1;
            stats.d0_entry_rows += 1;
            stats.written_bytes += key.len() + val.len();
            known.insert(mask.clone());
        }
    }
    Ok(stats)
}

pub(crate) fn hydrate_support_with_entries(
    conn: &rusqlite::Connection,
    sh: SupportHash,
    orbits_blob: &[u8],
    tracker: &mut EntryTracker,
) -> Result<(SupportGraph, usize), StoreError> {
    let mut sg = decode_support(sh, orbits_blob).map_err(StoreError::Decode)?;
    let mut entry_count = 0usize;

    {
        let mut stmt = conn.prepare_cached(
            "SELECT entry_key, value FROM d0_entries WHERE owner = ?1 AND slot = ?2",
        )?;
        let mut rows = stmt.query(params![sh.0.as_slice(), SLOT_SUPPORT_ORBIT])?;
        while let Some(row) = rows.next()? {
            let kb: Vec<u8> = row.get(0)?;
            let vb: Vec<u8> = row.get(1)?;
            let mask = decode_mask(&kb).map_err(StoreError::Decode)?;
            let node = decode_orbit_node(&vb).map_err(StoreError::Decode)?;
            sg.nodes.insert(mask, node);
            entry_count += 1;
        }
    }

    reconstruct_support_cycles(&mut sg)?;
    tracker.record_loaded_support(sh, &sg);
    Ok((sg, entry_count))
}

fn reconstruct_support_cycles(sg: &mut SupportGraph) -> Result<(), StoreError> {
    if sg.nodes.is_empty() {
        return Ok(());
    }
    let mut by_cid: FxHashMap<usize, Vec<(usize, MaskKey)>> = FxHashMap::default();
    let mut max_cid = 0usize;
    let mut has_cycle_nodes = false;
    for (mask, node) in &sg.nodes {
        if node.dist_to_cycle == 0 {
            has_cycle_nodes = true;
            max_cid = max_cid.max(node.cycle_id);
            by_cid
                .entry(node.cycle_id)
                .or_default()
                .push((node.cycle_offset, mask.clone()));
        }
    }
    if has_cycle_nodes {
        if sg.cycles.len() <= max_cid {
            sg.cycles.resize_with(max_cid + 1, Vec::new);
        }
        for (cid, members) in by_cid {
            if !sg.cycles[cid].is_empty() {
                continue;
            }
            let max_off = members.iter().map(|(off, _)| *off).max().unwrap_or(0);
            let mut slots = vec![None; max_off + 1];
            for (off, mask) in members {
                if slots[off].is_some() {
                    return Err(StoreError::Decode(
                        "duplicate cycle_offset in d0_entries".into(),
                    ));
                }
                slots[off] = Some(mask);
            }
            let mut cyc = Vec::with_capacity(slots.len());
            for slot in slots {
                cyc.push(slot.ok_or_else(|| {
                    StoreError::Decode("incomplete support cycle in d0_entries".into())
                })?);
            }
            sg.cycles[cid] = cyc;
        }
    }
    for node in sg.nodes.values() {
        let Some(cyc) = sg.cycles.get(node.cycle_id) else {
            return Err(StoreError::Decode("invalid cycle_id in SupportNode".into()));
        };
        if node.cycle_offset >= cyc.len() {
            return Err(StoreError::Decode(
                "invalid cycle_offset in SupportNode".into(),
            ));
        }
    }
    Ok(())
}

impl DiskStore {
    /// Persist a single `first_zero` fact (`slot=6`) incrementally if new or changed.
    pub fn put_first_zero_fact(
        &mut self,
        owner: &[u8; 16],
        mask: &MaskKey,
        stop_var: usize,
        result: &StopResult,
    ) -> Result<DeltaSaveStats, StoreError> {
        let val = encode_stop_result(result);
        let cache_key = (*owner, mask.clone(), stop_var);
        let key = encode_first_zero_key(mask, stop_var);

        if let Some(prev) = self.tracker.get_mut().known_first_zero.get(&cache_key) {
            if prev == &val {
                return Ok(DeltaSaveStats::default());
            }
        } else {
            let disk_val: Option<Vec<u8>> = self
                .conn
                .query_row(
                    "SELECT value FROM d0_entries WHERE owner = ?1 AND slot = ?2 AND entry_key = ?3",
                    params![owner.as_slice(), SLOT_FIRST_ZERO, key.as_slice()],
                    |r| r.get(0),
                )
                .optional()?;
            if let Some(existing) = disk_val {
                let identical = existing == val;
                self.tracker
                    .get_mut()
                    .known_first_zero
                    .insert(cache_key.clone(), existing);
                if identical {
                    return Ok(DeltaSaveStats::default());
                }
            }
        }

        let now = unix_now();
        self.conn.execute(
            "INSERT INTO d0_entries (owner, slot, entry_key, value, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(owner, slot, entry_key) DO UPDATE SET
                 value = excluded.value,
                 updated_at = excluded.updated_at",
            params![
                owner.as_slice(),
                SLOT_FIRST_ZERO,
                key.as_slice(),
                val.as_slice(),
                now
            ],
        )?;
        self.tracker
            .get_mut()
            .known_first_zero
            .insert(cache_key, val.clone());
        Ok(DeltaSaveStats {
            total_rows: 1,
            d0_entry_rows: 1,
            written_bytes: key.len() + val.len(),
        })
    }

    /// Look up a persisted `first_zero` fact (`slot=6`).
    pub fn get_first_zero_fact(
        &self,
        owner: &[u8; 16],
        mask: &MaskKey,
        stop_var: usize,
    ) -> Result<Option<StopResult>, StoreError> {
        let key = encode_first_zero_key(mask, stop_var);
        let val: Option<Vec<u8>> = self
            .conn
            .query_row(
                "SELECT value FROM d0_entries WHERE owner = ?1 AND slot = ?2 AND entry_key = ?3",
                params![owner.as_slice(), SLOT_FIRST_ZERO, key.as_slice()],
                |r| r.get(0),
            )
            .optional()?;
        match val {
            Some(vb) => Ok(Some(decode_stop_result(&vb).map_err(StoreError::Decode)?)),
            None => Ok(None),
        }
    }

    /// Load all persisted `first_zero` facts (`slot=6`) for `owner`.
    pub fn load_first_zero_facts(
        &self,
        owner: &[u8; 16],
    ) -> Result<Vec<(MaskKey, usize, StopResult)>, StoreError> {
        let mut stmt = self
            .conn
            .prepare("SELECT entry_key, value FROM d0_entries WHERE owner = ?1 AND slot = ?2")?;
        let mut rows = stmt.query(params![owner.as_slice(), SLOT_FIRST_ZERO])?;
        let mut out = Vec::new();
        while let Some(row) = rows.next()? {
            let kb: Vec<u8> = row.get(0)?;
            let vb: Vec<u8> = row.get(1)?;
            let (mask, sv) = decode_first_zero_key(&kb).map_err(StoreError::Decode)?;
            let res = decode_stop_result(&vb).map_err(StoreError::Decode)?;
            out.push((mask, sv, res));
        }
        Ok(out)
    }

    /// Persist a canonical `LeafMatrix` ROBDD into `d0_entries` (`slot=80`).
    pub fn save_leaf_matrix(
        &mut self,
        ir_hash: &IrHash,
        lm: &LeafMatrix,
    ) -> Result<DeltaSaveStats, StoreError> {
        let val = encode_leaf_matrix(lm);
        self.upsert_slot80(ir_hash, ENTRY_KEY_LEAF_MATRIX, &val)
    }

    /// Load a persisted `LeafMatrix` ROBDD from `d0_entries` (`slot=80`).
    pub fn load_leaf_matrix(&self, ir_hash: &IrHash) -> Result<Option<LeafMatrix>, StoreError> {
        let Some(vb) = self.read_slot80(ir_hash, ENTRY_KEY_LEAF_MATRIX)? else {
            return Ok(None);
        };
        Ok(Some(decode_leaf_matrix(&vb).map_err(StoreError::Decode)?))
    }

    /// Persist a `GuardFlowPlan` snapshot into `d0_entries` (`slot=80`).
    pub fn save_guard_flow_snapshot(
        &mut self,
        ir_hash: &IrHash,
        plan: &GuardFlowPlan,
    ) -> Result<DeltaSaveStats, StoreError> {
        let snap = GuardFlowSnapshot::from_plan(plan);
        let val = encode_guard_flow_snapshot(&snap);
        self.upsert_slot80(ir_hash, ENTRY_KEY_GUARD_FLOW, &val)
    }

    /// Load a persisted `GuardFlowPlan` snapshot from `d0_entries` (`slot=80`).
    pub fn load_guard_flow_snapshot(
        &self,
        ir_hash: &IrHash,
    ) -> Result<Option<GuardFlowPlan>, StoreError> {
        let Some(vb) = self.read_slot80(ir_hash, ENTRY_KEY_GUARD_FLOW)? else {
            return Ok(None);
        };
        let snap = decode_guard_flow_snapshot(&vb).map_err(StoreError::Decode)?;
        Ok(Some(snap.into_plan()))
    }

    fn upsert_slot80(
        &mut self,
        ir_hash: &IrHash,
        entry_key: &[u8],
        val: &[u8],
    ) -> Result<DeltaSaveStats, StoreError> {
        let existing: Option<Vec<u8>> = self
            .conn
            .query_row(
                "SELECT value FROM d0_entries WHERE owner = ?1 AND slot = ?2 AND entry_key = ?3",
                params![ir_hash.0.as_slice(), SLOT_LEAF_OR_GUARD, entry_key],
                |r| r.get(0),
            )
            .optional()?;
        if existing.as_deref() == Some(val) {
            return Ok(DeltaSaveStats::default());
        }
        let now = unix_now();
        self.conn.execute(
            "INSERT INTO d0_entries (owner, slot, entry_key, value, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(owner, slot, entry_key) DO UPDATE SET
                 value = excluded.value,
                 updated_at = excluded.updated_at",
            params![
                ir_hash.0.as_slice(),
                SLOT_LEAF_OR_GUARD,
                entry_key,
                val,
                now
            ],
        )?;
        Ok(DeltaSaveStats {
            total_rows: 1,
            d0_entry_rows: 1,
            written_bytes: entry_key.len() + val.len(),
        })
    }

    fn read_slot80(
        &self,
        ir_hash: &IrHash,
        entry_key: &[u8],
    ) -> Result<Option<Vec<u8>>, StoreError> {
        let val: Option<Vec<u8>> = self
            .conn
            .query_row(
                "SELECT value FROM d0_entries WHERE owner = ?1 AND slot = ?2 AND entry_key = ?3",
                params![ir_hash.0.as_slice(), SLOT_LEAF_OR_GUARD, entry_key],
                |r| r.get(0),
            )
            .optional()?;
        Ok(val)
    }

    /// Count rows currently stored in `d0_entries` (optionally filtered by `slot`).
    pub fn d0_entry_count(&self, slot: Option<i64>) -> Result<usize, StoreError> {
        let count: i64 = match slot {
            Some(s) => self.conn.query_row(
                "SELECT COUNT(*) FROM d0_entries WHERE slot = ?1",
                [s],
                |r| r.get(0),
            )?,
            None => self
                .conn
                .query_row("SELECT COUNT(*) FROM d0_entries", [], |r| r.get(0))?,
        };
        Ok(count.max(0) as usize)
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GuardFlowSnapshot {
    pub width: usize,
    pub ops: Vec<CompactOp>,
    pub relevant_mask: MaskKey,
    pub faces: Vec<(MaskKey, NatMatrix)>,
    pub transitions: Vec<(MaskKey, MaskKey, NatMatrix)>,
    pub cycles: Vec<(MaskKey, usize, NatMatrix)>,
}

impl GuardFlowSnapshot {
    #[must_use]
    pub fn from_plan(plan: &GuardFlowPlan) -> Self {
        let mut faces: Vec<_> = plan
            .faces
            .iter()
            .map(|(k, v)| (k.clone(), (**v).clone()))
            .collect();
        faces.sort_by(|a, b| a.0.cmp(&b.0));
        let mut transitions: Vec<_> = plan
            .transitions
            .iter()
            .map(|(k, (nk, v))| (k.clone(), nk.clone(), (**v).clone()))
            .collect();
        transitions.sort_by(|a, b| a.0.cmp(&b.0));
        let mut cycles: Vec<_> = plan
            .cycles
            .iter()
            .map(|(k, (len, v))| (k.clone(), *len, (**v).clone()))
            .collect();
        cycles.sort_by(|a, b| a.0.cmp(&b.0));
        Self {
            width: plan.width,
            ops: plan.ops.clone(),
            relevant_mask: plan.relevant_mask.clone(),
            faces,
            transitions,
            cycles,
        }
    }

    #[must_use]
    pub fn into_plan(self) -> GuardFlowPlan {
        let mut plan = GuardFlowPlan::new(self.ops, self.width);
        plan.relevant_mask = self.relevant_mask;
        for (k, m) in self.faces {
            plan.faces.insert(k, Arc::new(m));
        }
        for (k, nk, m) in self.transitions {
            plan.transitions.insert(k, (nk, Arc::new(m)));
        }
        for (k, len, m) in self.cycles {
            plan.cycles.insert(k, (len, Arc::new(m)));
        }
        plan
    }
}

#[must_use]
pub fn encode_guard_flow_snapshot(snap: &GuardFlowSnapshot) -> Vec<u8> {
    let mut w = BinWriter::new();
    w.write_u8(1);
    w.write_uleb(snap.width as u64);
    write_ops(&mut w, &snap.ops);
    write_mask(&mut w, &snap.relevant_mask);
    w.write_uleb(snap.faces.len() as u64);
    for (k, m) in &snap.faces {
        write_mask(&mut w, k);
        write_encoded_mat(&mut w, m);
    }
    w.write_uleb(snap.transitions.len() as u64);
    for (k, nk, m) in &snap.transitions {
        write_mask(&mut w, k);
        write_mask(&mut w, nk);
        write_encoded_mat(&mut w, m);
    }
    w.write_uleb(snap.cycles.len() as u64);
    for (k, len, m) in &snap.cycles {
        write_mask(&mut w, k);
        w.write_uleb(*len as u64);
        write_encoded_mat(&mut w, m);
    }
    w.buf
}

pub fn decode_guard_flow_snapshot(data: &[u8]) -> Result<GuardFlowSnapshot, String> {
    let mut r = BinReader::new(data);
    if r.read_u8()? != 1 {
        return Err("expected GuardFlowSnapshot slot=80 tag 1".into());
    }
    let width = usize::try_from(r.read_uleb()?).map_err(|_| "width overflow".to_string())?;
    let ops = read_ops(&mut r)?;
    let relevant_mask = read_mask(&mut r)?;

    let nfaces = usize::try_from(r.read_uleb()?).map_err(|_| "faces len overflow".to_string())?;
    let mut faces = Vec::with_capacity(nfaces);
    for _ in 0..nfaces {
        faces.push((read_mask(&mut r)?, read_encoded_mat(&mut r, width)?));
    }

    let ntrans =
        usize::try_from(r.read_uleb()?).map_err(|_| "transitions len overflow".to_string())?;
    let mut transitions = Vec::with_capacity(ntrans);
    for _ in 0..ntrans {
        transitions.push((
            read_mask(&mut r)?,
            read_mask(&mut r)?,
            read_encoded_mat(&mut r, width)?,
        ));
    }

    let ncyc = usize::try_from(r.read_uleb()?).map_err(|_| "cycles len overflow".to_string())?;
    let mut cycles = Vec::with_capacity(ncyc);
    for _ in 0..ncyc {
        cycles.push((
            read_mask(&mut r)?,
            usize::try_from(r.read_uleb()?).map_err(|_| "cycle len overflow".to_string())?,
            read_encoded_mat(&mut r, width)?,
        ));
    }
    r.finish_eof()?;

    Ok(GuardFlowSnapshot {
        width,
        ops,
        relevant_mask,
        faces,
        transitions,
        cycles,
    })
}

#[cfg(test)]
mod tests {
    use blind_bigint::Nat;
    use blind_core::d0::NatMatrix;

    use crate::codec_bin::{decode_matrix, encode_matrix};

    #[test]
    fn canonical_matrix_codecs_0_to_8_roundtrip_and_strict_validation() {
        let zero = NatMatrix::zeros(3, 3);
        let id = NatMatrix::identity(3);
        let bitset = NatMatrix::from_dense(2, 2, vec![Nat::ONE, Nat::ONE, Nat::ZERO, Nat::ONE]);
        let u8_mat = NatMatrix::from_dense(
            2,
            2,
            vec![Nat::from_u64(2), Nat::from_u64(250), Nat::ONE, Nat::ZERO],
        );
        let u16_mat = NatMatrix::from_dense(
            2,
            2,
            vec![
                Nat::from_u64(300),
                Nat::from_u64(60_000),
                Nat::ONE,
                Nat::ZERO,
            ],
        );
        let u32_mat = NatMatrix::from_dense(
            2,
            2,
            vec![Nat::from_u64(70_000), Nat::from_u64(1), Nat::ONE, Nat::ZERO],
        );
        let u64_mat = NatMatrix::from_dense(
            2,
            2,
            vec![
                Nat::from_u64(5_000_000_000),
                Nat::from_u64(1),
                Nat::ONE,
                Nat::ZERO,
            ],
        );
        let big = Nat::from_decimal_str("123456789012345678901234567890").unwrap();
        let big_mat = NatMatrix::from_dense(2, 2, vec![big, Nat::from_u64(1), Nat::ONE, Nat::ZERO]);
        let mut sparse_vals = vec![Nat::ZERO; 64];
        sparse_vals[5] = Nat::from_u64(42);
        let sparse_mat = NatMatrix::from_dense(8, 8, sparse_vals);

        for (expected_codec, mat) in [
            (0u8, &zero),
            (1, &id),
            (2, &bitset),
            (3, &u8_mat),
            (4, &u16_mat),
            (5, &u32_mat),
            (6, &u64_mat),
            (7, &big_mat),
            (8, &sparse_mat),
        ] {
            let (codec, data) = encode_matrix(mat);
            assert_eq!(codec, expected_codec);
            assert_eq!(
                &decode_matrix(mat.rows, mat.cols, codec, &data).unwrap(),
                mat
            );
        }

        assert!(decode_matrix(2, 2, 0, &[0]).is_err());
        assert!(decode_matrix(0, 0, 1, &[]).is_err());
        assert!(decode_matrix(2, 2, 2, &[0b1111_0000]).is_err());
        assert!(decode_matrix(2, 2, 3, &[0, 1, 1, 0]).is_err());
        assert!(decode_matrix(2, 2, 4, &[2, 0, 0, 0, 0, 0, 0, 0]).is_err());
        assert!(decode_matrix(2, 2, 8, &[0]).is_err());
    }
}
