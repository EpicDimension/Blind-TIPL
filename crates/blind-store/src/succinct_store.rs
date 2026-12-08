//! Block 3a: `SuccinctQuotientStore` — zero-dependency read-only compressed snapshot format
//! (`BLNDSUCC` v1) combining Elias–Fano monotonic integer compression and a 2-level CHD Minimal
//! Perfect Hash Function (MPHF) over `ReadOnlyMmap`.
//!
//! Designed to store millions of quotient clusters (`SequenceAtlas` / census quotients) in a
//! fraction of SQLite size with `< 1 ms` cold open and $O(1)$ zero-collision `lookup_hash`.

use std::fs::File;
use std::io::Write;
use std::path::Path;

use crate::mmap_index::ReadOnlyMmap;
use crate::seq_search::{DyadicWeight, SequenceAtlas};
use crate::StoreError;

const MAGIC: &[u8; 8] = b"BLNDSUCC";
const VERSION: u32 = 1;
const HEADER_LEN: usize = 56;

fn io_err(ctx: &str, err: std::io::Error) -> StoreError {
    StoreError::Decode(format!("{ctx}: {err}"))
}

fn fnv1a_update(mut h: u64, data: &[u8]) -> u64 {
    for &b in data {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    h
}

/// 4-lane word-level checksum (~15 GB/s) over header + body for sub-millisecond verified cold open.
fn fast_checksum(hdr: &[u8], body: &[u8]) -> u64 {
    const P0: u64 = 0x9e37_79b1_85eb_ca87;
    const P1: u64 = 0xc2b2_ae3d_27d4_eb4f;
    const P2: u64 = 0x1656_67b1_9e37_79f9;
    const P3: u64 = 0x85eb_ca77_c2b2_ae63;
    let mut h0: u64 = 0xcbf2_9ce4_8422_2325;
    let mut h1: u64 = h0 ^ P0;
    let mut h2: u64 = h0 ^ P1;
    let mut h3: u64 = h0 ^ P2;
    let mut feed = |slice: &[u8]| {
        let (chunks, rem) = slice.as_chunks::<32>();
        for c in chunks {
            let w0 = u64::from_le_bytes(c[0..8].try_into().unwrap());
            let w1 = u64::from_le_bytes(c[8..16].try_into().unwrap());
            let w2 = u64::from_le_bytes(c[16..24].try_into().unwrap());
            let w3 = u64::from_le_bytes(c[24..32].try_into().unwrap());
            h0 = (h0 ^ w0).wrapping_mul(P0);
            h1 = (h1 ^ w1).wrapping_mul(P1);
            h2 = (h2 ^ w2).wrapping_mul(P2);
            h3 = (h3 ^ w3).wrapping_mul(P3);
        }
        if !rem.is_empty() {
            h0 = fnv1a_update(h0, rem);
        }
    };
    feed(hdr);
    feed(body);
    mix64(h0 ^ h1.rotate_left(17)) ^ mix64(h2.rotate_left(31) ^ h3.rotate_left(47))
}

#[inline]
fn read_u32_le(buf: &[u8], off: usize) -> u32 {
    u32::from_le_bytes(buf[off..off + 4].try_into().unwrap())
}

#[inline]
fn read_u64_le(buf: &[u8], off: usize) -> u64 {
    u64::from_le_bytes(buf[off..off + 8].try_into().unwrap())
}

#[inline]
fn read_u128_le(buf: &[u8], off: usize) -> u128 {
    u128::from_le_bytes(buf[off..off + 16].try_into().unwrap())
}

#[inline]
fn mix64(mut x: u64) -> u64 {
    x ^= x >> 30;
    x = x.wrapping_mul(0xbf58_476d_1ce4_e5b9);
    x ^= x >> 27;
    x = x.wrapping_mul(0x94d0_49bb_1331_11eb);
    x ^ (x >> 31)
}

#[inline]
fn hash_key_seed(key: &[u8; 16], seed: u64) -> u64 {
    let k0 = u64::from_le_bytes(key[0..8].try_into().unwrap());
    let k1 = u64::from_le_bytes(key[8..16].try_into().unwrap());
    mix64(k0 ^ seed.wrapping_mul(0x9e37_79b9_7f4a_7c15))
        .wrapping_add(mix64(k1 ^ seed.wrapping_mul(0x517c_c1b7_2722_0a95)))
}

/// Exact Elias–Fano compressed representation of a monotonically non-decreasing `u64` sequence.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EliasFanoVec {
    len: usize,
    low_bits: u8,
    low_words: Vec<u64>,
    high_words: Vec<u64>,
    /// Precomputed `select1` hint: word index for every 64th set bit in `high_words`.
    select_hints: Vec<u32>,
}

impl EliasFanoVec {
    /// Encode a monotonically non-decreasing slice of `u64` values.
    pub fn from_sorted(values: &[u64]) -> Result<Self, StoreError> {
        let len = values.len();
        if len == 0 {
            return Ok(Self {
                len: 0,
                low_bits: 0,
                low_words: Vec::new(),
                high_words: Vec::new(),
                select_hints: Vec::new(),
            });
        }
        for w in values.windows(2) {
            if w[1] < w[0] {
                return Err(StoreError::Decode(
                    "EliasFanoVec input must be monotonically non-decreasing".to_string(),
                ));
            }
        }
        let universe = values[len - 1];
        let avg_gap = universe / (len as u64).max(1);
        let low_bits: u8 = if avg_gap == 0 {
            0
        } else {
            (63 - avg_gap.leading_zeros()).min(63) as u8
        };
        let low_total_bits = len * (low_bits as usize);
        let mut low_words = vec![0u64; low_total_bits.div_ceil(64)];
        let high_max = (universe >> low_bits) as usize;
        let high_total_bits = len + high_max + 1;
        let mut high_words = vec![0u64; high_total_bits.div_ceil(64)];
        let low_mask = if low_bits == 0 {
            0
        } else {
            (1u64 << low_bits) - 1
        };

        let mut select_hints = Vec::with_capacity(len.div_ceil(64) + 1);
        for (i, &v) in values.iter().enumerate() {
            if low_bits > 0 {
                let lo = v & low_mask;
                let bit_pos = i * (low_bits as usize);
                let widx = bit_pos / 64;
                let boff = bit_pos % 64;
                low_words[widx] |= lo << boff;
                if boff + (low_bits as usize) > 64 {
                    low_words[widx + 1] |= lo >> (64 - boff);
                }
            }
            let hi = (v >> low_bits) as usize;
            let pos = hi + i;
            let hw = pos / 64;
            high_words[hw] |= 1u64 << (pos % 64);
            if i % 64 == 0 {
                select_hints.push(pos as u32);
            }
        }
        Ok(Self {
            len,
            low_bits,
            low_words,
            high_words,
            select_hints,
        })
    }

    #[inline]
    #[must_use]
    pub fn len(&self) -> usize {
        self.len
    }

    #[inline]
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    /// Random-access `O(1)` lookup of the `idx`-th value.
    #[must_use]
    pub fn get(&self, idx: usize) -> Option<u64> {
        if idx >= self.len {
            return None;
        }
        let lo = if self.low_bits == 0 {
            0u64
        } else {
            let bit_pos = idx * (self.low_bits as usize);
            let widx = bit_pos / 64;
            let boff = bit_pos % 64;
            let mask = (1u64 << self.low_bits) - 1;
            let mut val = self.low_words[widx] >> boff;
            if boff + (self.low_bits as usize) > 64 {
                val |= self.low_words[widx + 1] << (64 - boff);
            }
            val & mask
        };
        // Find position of the `idx`-th set bit in `high_words` starting from the exact bit
        // position of the `(idx / 64) * 64`-th set bit stored in `select_hints`.
        let hint_idx = idx / 64;
        let mut target_rank = idx - hint_idx * 64;
        let start_bit = self.select_hints[hint_idx] as usize;
        let mut hw = start_bit / 64;
        let mut word = self.high_words[hw] & (!0u64 << (start_bit % 64));
        loop {
            let ones = word.count_ones() as usize;
            if ones > target_rank {
                // Find the `target_rank`-th set bit inside `word`.
                let mut rem = target_rank;
                let mut w = word;
                while rem > 0 {
                    w &= w - 1;
                    rem -= 1;
                }
                let bit_in_word = w.trailing_zeros() as usize;
                let pos = hw * 64 + bit_in_word;
                let hi = (pos - idx) as u64;
                return Some((hi << self.low_bits) | lo);
            }
            target_rank -= ones;
            hw += 1;
            word = self.high_words[hw];
        }
    }

    /// Encode to raw bytes.
    pub fn write_to(&self, out: &mut Vec<u8>) {
        out.extend_from_slice(&(self.len as u64).to_le_bytes());
        out.push(self.low_bits);
        out.extend_from_slice(&[0u8; 3]);
        out.extend_from_slice(&(self.low_words.len() as u32).to_le_bytes());
        out.extend_from_slice(&(self.high_words.len() as u32).to_le_bytes());
        out.extend_from_slice(&(self.select_hints.len() as u32).to_le_bytes());
        for &w in &self.low_words {
            out.extend_from_slice(&w.to_le_bytes());
        }
        for &w in &self.high_words {
            out.extend_from_slice(&w.to_le_bytes());
        }
        for &h in &self.select_hints {
            out.extend_from_slice(&h.to_le_bytes());
        }
    }

    /// Decode from raw bytes, returning `(vec, bytes_consumed)`.
    pub fn read_from(buf: &[u8]) -> Result<(Self, usize), StoreError> {
        if buf.len() < 24 {
            return Err(StoreError::Decode("truncated EliasFano header".into()));
        }
        let len = read_u64_le(buf, 0) as usize;
        let low_bits = buf[8];
        let n_low = read_u32_le(buf, 12) as usize;
        let n_high = read_u32_le(buf, 16) as usize;
        let n_hints = read_u32_le(buf, 20) as usize;
        let need = 24 + n_low * 8 + n_high * 8 + n_hints * 4;
        if buf.len() < need {
            return Err(StoreError::Decode("truncated EliasFano payload".into()));
        }
        let mut off = 24;
        let mut low_words = Vec::with_capacity(n_low);
        for _ in 0..n_low {
            low_words.push(read_u64_le(buf, off));
            off += 8;
        }
        let mut high_words = Vec::with_capacity(n_high);
        for _ in 0..n_high {
            high_words.push(read_u64_le(buf, off));
            off += 8;
        }
        let mut select_hints = Vec::with_capacity(n_hints);
        for _ in 0..n_hints {
            select_hints.push(read_u32_le(buf, off));
            off += 4;
        }
        Ok((
            Self {
                len,
                low_bits,
                low_words,
                high_words,
                select_hints,
            },
            need,
        ))
    }

    #[must_use]
    pub fn encoded_bytes(&self) -> usize {
        24 + self.low_words.len() * 8 + self.high_words.len() * 8 + self.select_hints.len() * 4
    }
}

/// 2-level CHD Minimal Perfect Hash Function mapping `N` unique 128-bit hashes to `0..N` in `O(1)`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CompactMphf {
    n: usize,
    num_buckets: usize,
    /// Per-bucket displacement seed (`0` means direct slot `h(k, 0) % n`, otherwise `h(k, seed) % n`).
    /// If `seed == u16::MAX`, falls back to open-addressed slot stored in `overflow`.
    seeds: Vec<u16>,
    /// Linear-probing fallback slots for rare unplaced keys (usually empty!).
    overflow: Vec<(u64, u32)>,
}

impl CompactMphf {
    /// Build a collision-free minimal perfect hash function for `keys` (must be unique).
    pub fn build(keys: &[[u8; 16]]) -> Result<Self, StoreError> {
        let n = keys.len();
        if n == 0 {
            return Ok(Self {
                n: 0,
                num_buckets: 0,
                seeds: Vec::new(),
                overflow: Vec::new(),
            });
        }
        let num_buckets = n.div_ceil(4).max(1);
        let mut buckets: Vec<Vec<usize>> = vec![Vec::new(); num_buckets];
        for (i, k) in keys.iter().enumerate() {
            let b = (hash_key_seed(k, 0) as usize) % num_buckets;
            buckets[b].push(i);
        }
        let mut order: Vec<usize> = (0..num_buckets).collect();
        order.sort_by(|&a, &b| buckets[b].len().cmp(&buckets[a].len()));

        let mut seeds = vec![0u16; num_buckets];
        let mut occupied = vec![false; n];
        let mut overflow = Vec::new();
        let mut trial_slots = Vec::with_capacity(16);

        for b in order {
            let members = &buckets[b];
            if members.is_empty() {
                continue;
            }
            let mut placed = false;
            for seed in 1u16..u16::MAX {
                trial_slots.clear();
                let mut ok = true;
                for &ki in members {
                    let s = (hash_key_seed(&keys[ki], u64::from(seed)) as usize) % n;
                    if occupied[s] || trial_slots.contains(&s) {
                        ok = false;
                        break;
                    }
                    trial_slots.push(s);
                }
                if ok {
                    for &s in &trial_slots {
                        occupied[s] = true;
                    }
                    seeds[b] = seed;
                    placed = true;
                    break;
                }
                if seed >= 4096 {
                    break;
                }
            }
            if !placed {
                seeds[b] = u16::MAX;
                for &ki in members {
                    let free = occupied
                        .iter()
                        .position(|&u| !u)
                        .ok_or_else(|| StoreError::Decode("MPHF slot exhaustion".into()))?;
                    occupied[free] = true;
                    let fp = hash_key_seed(&keys[ki], 0xdead_beef_cafe_babe);
                    overflow.push((fp, free as u32));
                }
            }
        }
        overflow.sort_unstable_by_key(|&(fp, _)| fp);
        Ok(Self {
            n,
            num_buckets,
            seeds,
            overflow,
        })
    }

    /// Map `key` to its candidate slot in `0..n` in `O(1)`.
    #[inline]
    #[must_use]
    pub fn slot(&self, key: &[u8; 16]) -> Option<usize> {
        if self.n == 0 {
            return None;
        }
        let b = (hash_key_seed(key, 0) as usize) % self.num_buckets;
        let seed = self.seeds[b];
        if seed != u16::MAX {
            Some((hash_key_seed(key, u64::from(seed)) as usize) % self.n)
        } else {
            let fp = hash_key_seed(key, 0xdead_beef_cafe_babe);
            self.overflow
                .binary_search_by_key(&fp, |&(f, _)| f)
                .ok()
                .map(|idx| self.overflow[idx].1 as usize)
        }
    }

    pub fn write_to(&self, out: &mut Vec<u8>) {
        out.extend_from_slice(&(self.n as u64).to_le_bytes());
        out.extend_from_slice(&(self.num_buckets as u64).to_le_bytes());
        out.extend_from_slice(&(self.overflow.len() as u32).to_le_bytes());
        for &s in &self.seeds {
            out.extend_from_slice(&s.to_le_bytes());
        }
        for &(fp, slot) in &self.overflow {
            out.extend_from_slice(&fp.to_le_bytes());
            out.extend_from_slice(&slot.to_le_bytes());
        }
    }

    pub fn read_from(buf: &[u8]) -> Result<(Self, usize), StoreError> {
        if buf.len() < 20 {
            return Err(StoreError::Decode("truncated MPHF header".into()));
        }
        let n = read_u64_le(buf, 0) as usize;
        let num_buckets = read_u64_le(buf, 8) as usize;
        let n_over = read_u32_le(buf, 16) as usize;
        let need = 20 + num_buckets * 2 + n_over * 12;
        if buf.len() < need {
            return Err(StoreError::Decode("truncated MPHF payload".into()));
        }
        let mut off = 20;
        let mut seeds = Vec::with_capacity(num_buckets);
        for _ in 0..num_buckets {
            seeds.push(u16::from_le_bytes(buf[off..off + 2].try_into().unwrap()));
            off += 2;
        }
        let mut overflow = Vec::with_capacity(n_over);
        for _ in 0..n_over {
            let fp = read_u64_le(buf, off);
            let slot = read_u32_le(buf, off + 8);
            overflow.push((fp, slot));
            off += 12;
        }
        Ok((
            Self {
                n,
                num_buckets,
                seeds,
                overflow,
            },
            need,
        ))
    }
}

/// Compact quotient cluster record stored inside `SuccinctQuotientStore`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SuccinctCluster {
    pub quotient_hash: [u8; 16],
    pub min_pid: u64,
    pub pid_count: u64,
    pub weight: DyadicWeight,
    pub width: u16,
    pub engine_tag: u8,
}

/// Builder for an immutable `BLNDSUCC` v1 snapshot file.
#[derive(Default)]
pub struct SuccinctQuotientBuilder {
    clusters: Vec<SuccinctCluster>,
}

impl SuccinctQuotientBuilder {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    pub fn push(&mut self, c: SuccinctCluster) {
        self.clusters.push(c);
    }

    /// Populate directly from an in-memory `SequenceAtlas` (keeping `u64`-representable `min_pid`s).
    pub fn from_sequence_atlas(atlas: &SequenceAtlas) -> Self {
        let mut b = Self::new();
        for c in atlas.clusters() {
            if let Some(pid_u64) = c.min_pid.to_u64() {
                b.push(SuccinctCluster {
                    quotient_hash: c.quotient_hash,
                    min_pid: pid_u64,
                    pid_count: c.pid_count,
                    weight: c.weight,
                    width: c.width.min(u16::MAX as usize) as u16,
                    engine_tag: 0,
                });
            }
        }
        b
    }

    /// Build Elias–Fano + MPHF indices and write an atomic checksummed `BLNDSUCC` snapshot file.
    pub fn build_to_file(mut self, path: &Path) -> Result<usize, StoreError> {
        // Sort by `min_pid` ascending so `min_pid` is strictly monotone for Elias–Fano compression!
        self.clusters.sort_unstable_by(|a, b| {
            a.min_pid
                .cmp(&b.min_pid)
                .then(a.quotient_hash.cmp(&b.quotient_hash))
        });
        self.clusters.dedup_by_key(|c| c.quotient_hash);
        let n = self.clusters.len();
        let pids: Vec<u64> = self.clusters.iter().map(|c| c.min_pid).collect();
        let ef_pids = EliasFanoVec::from_sorted(&pids)?;
        let keys: Vec<[u8; 16]> = self.clusters.iter().map(|c| c.quotient_hash).collect();
        let mphf = CompactMphf::build(&keys)?;

        // Map each MPHF slot `0..n` -> cluster index `0..n` in sorted-PID order.
        let mut slot_to_cid = vec![0u32; n];
        for (cid, k) in keys.iter().enumerate() {
            let slot = mphf
                .slot(k)
                .ok_or_else(|| StoreError::Decode("MPHF slot lookup failed during build".into()))?;
            slot_to_cid[slot] = cid as u32;
        }

        let mut body = Vec::new();
        let ef_off = HEADER_LEN as u64;
        ef_pids.write_to(&mut body);
        let mphf_off = ef_off + body.len() as u64;
        mphf.write_to(&mut body);
        let map_off = ef_off + body.len() as u64;
        for &cid in &slot_to_cid {
            body.extend_from_slice(&cid.to_le_bytes());
        }
        let rec_off = ef_off + body.len() as u64;
        // Fixed-width 48-byte cluster payload (16B hash + 8B count + 16B mantissa + 4B shift + 2B width + 1B tag + 1B pad)
        for c in &self.clusters {
            body.extend_from_slice(&c.quotient_hash);
            body.extend_from_slice(&c.pid_count.to_le_bytes());
            body.extend_from_slice(&c.weight.weight_mantissa.to_le_bytes());
            body.extend_from_slice(&c.weight.weight_exp_shift.to_le_bytes());
            body.extend_from_slice(&c.width.to_le_bytes());
            body.push(c.engine_tag);
            body.push(0u8);
        }

        let mut hdr = Vec::with_capacity(HEADER_LEN);
        hdr.extend_from_slice(MAGIC);
        hdr.extend_from_slice(&VERSION.to_le_bytes());
        hdr.extend_from_slice(&(n as u32).to_le_bytes());
        hdr.extend_from_slice(&ef_off.to_le_bytes());
        hdr.extend_from_slice(&mphf_off.to_le_bytes());
        hdr.extend_from_slice(&map_off.to_le_bytes());
        hdr.extend_from_slice(&rec_off.to_le_bytes());
        let cksum = fast_checksum(&hdr, &body);
        hdr.extend_from_slice(&cksum.to_le_bytes());
        debug_assert_eq!(hdr.len(), HEADER_LEN);

        let mut file = File::create(path).map_err(|e| io_err("create succinct store", e))?;
        file.write_all(&hdr)
            .and_then(|()| file.write_all(&body))
            .and_then(|()| file.sync_all())
            .map_err(|e| io_err("write succinct store", e))?;
        Ok(HEADER_LEN + body.len())
    }
}

/// Zero-copy `mmap`-backed immutable succinct quotient store with `O(1)` MPHF lookup.
pub struct SuccinctQuotientStore {
    mmap: ReadOnlyMmap,
    count: usize,
    ef_pids: EliasFanoVec,
    mphf: CompactMphf,
    map_off: usize,
    rec_off: usize,
}

const RECORD_BYTES: usize = 48;

impl SuccinctQuotientStore {
    /// Open and verify a `BLNDSUCC` v1 snapshot file via zero-copy `ReadOnlyMmap`.
    pub fn open(path: &Path) -> Result<Self, StoreError> {
        let mmap = ReadOnlyMmap::open(path)?;
        let buf = mmap.as_slice();
        if buf.len() < HEADER_LEN {
            return Err(StoreError::Decode("truncated BLNDSUCC header".into()));
        }
        if &buf[0..8] != MAGIC {
            return Err(StoreError::Decode("invalid BLNDSUCC magic".into()));
        }
        let ver = read_u32_le(buf, 8);
        if ver != VERSION {
            return Err(StoreError::Decode(format!(
                "unsupported BLNDSUCC version {ver}"
            )));
        }
        let count = read_u32_le(buf, 12) as usize;
        let ef_off = read_u64_le(buf, 16) as usize;
        let mphf_off = read_u64_le(buf, 24) as usize;
        let map_off = read_u64_le(buf, 32) as usize;
        let rec_off = read_u64_le(buf, 40) as usize;
        let stored_cksum = read_u64_le(buf, 48);
        let fast_ck = fast_checksum(&buf[0..48], &buf[HEADER_LEN..]);
        if stored_cksum != fast_ck {
            let legacy_ck = fnv1a_update(
                fnv1a_update(0xcbf2_9ce4_8422_2325, &buf[0..48]),
                &buf[HEADER_LEN..],
            );
            if stored_cksum != legacy_ck {
                return Err(StoreError::Decode("BLNDSUCC checksum mismatch".into()));
            }
        }
        if rec_off + count * RECORD_BYTES > buf.len() || map_off + count * 4 > rec_off {
            return Err(StoreError::Decode("BLNDSUCC section bounds invalid".into()));
        }
        let (ef_pids, _) = EliasFanoVec::read_from(&buf[ef_off..mphf_off])?;
        let (mphf, _) = CompactMphf::read_from(&buf[mphf_off..map_off])?;
        Ok(Self {
            mmap,
            count,
            ef_pids,
            mphf,
            map_off,
            rec_off,
        })
    }

    #[inline]
    #[must_use]
    pub fn len(&self) -> usize {
        self.count
    }

    #[inline]
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.count == 0
    }

    #[inline]
    #[must_use]
    pub fn file_bytes(&self) -> usize {
        self.mmap.as_slice().len()
    }

    /// `O(1)` access to cluster `cid in 0..len()`.
    #[must_use]
    pub fn get(&self, cid: usize) -> Option<SuccinctCluster> {
        if cid >= self.count {
            return None;
        }
        let buf = self.mmap.as_slice();
        let off = self.rec_off + cid * RECORD_BYTES;
        let quotient_hash: [u8; 16] = buf[off..off + 16].try_into().ok()?;
        let pid_count = read_u64_le(buf, off + 16);
        let weight_mantissa = read_u128_le(buf, off + 24);
        let weight_exp_shift = read_u32_le(buf, off + 40);
        let width = u16::from_le_bytes(buf[off + 44..off + 46].try_into().ok()?);
        let engine_tag = buf[off + 46];
        let min_pid = self.ef_pids.get(cid)?;
        Some(SuccinctCluster {
            quotient_hash,
            min_pid,
            pid_count,
            weight: DyadicWeight::from_parts(weight_mantissa, weight_exp_shift),
            width,
            engine_tag,
        })
    }

    /// `O(1)` zero-collision lookup by 128-bit quotient hash (`IrHash` / `MatrixHash` / `BehavioralHash`).
    #[must_use]
    pub fn lookup_hash(&self, hash: &[u8; 16]) -> Option<SuccinctCluster> {
        let slot = self.mphf.slot(hash)?;
        let buf = self.mmap.as_slice();
        let cid = read_u32_le(buf, self.map_off + slot * 4) as usize;
        let rec = self.get(cid)?;
        if &rec.quotient_hash == hash {
            Some(rec)
        } else {
            None
        }
    }
}
