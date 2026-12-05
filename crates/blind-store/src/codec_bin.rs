use blind_bigint::Nat;
use blind_core::d0::{
    MaskKey, MatrixHash, NatMatrix, SupportGraph, SupportHash, SupportMatrix, SupportNode,
};
use blind_core::hierarchy::summary::ChildSummary;
use blind_ir::{
    CompactOp, IrHash, L0Topology, PortSignature, RegionIr, RegionItem, ResourceLoopKind,
};
use rustc_hash::FxHashMap;
use std::sync::Arc;

#[derive(Debug)]
pub struct BinWriter {
    pub buf: Vec<u8>,
}

impl Default for BinWriter {
    fn default() -> Self {
        Self::new()
    }
}

impl BinWriter {
    #[must_use]
    pub fn new() -> Self {
        Self { buf: Vec::new() }
    }

    pub fn write_u8(&mut self, v: u8) {
        self.buf.push(v);
    }

    pub fn write_uleb(&mut self, mut v: u64) {
        loop {
            let mut b = (v & 0x7f) as u8;
            v >>= 7;
            if v != 0 {
                b |= 0x80;
            }
            self.buf.push(b);
            if v == 0 {
                break;
            }
        }
    }

    pub fn write_bytes(&mut self, bytes: &[u8]) {
        self.write_uleb(bytes.len() as u64);
        self.buf.extend_from_slice(bytes);
    }

    pub fn write_nat(&mut self, n: &Nat) {
        let le = n.to_le_bytes();
        self.write_bytes(&le);
    }
}

pub struct BinReader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> BinReader<'a> {
    #[must_use]
    pub const fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    pub fn read_u8(&mut self) -> Result<u8, String> {
        if self.pos >= self.data.len() {
            return Err("unexpected EOF".into());
        }
        let b = self.data[self.pos];
        self.pos += 1;
        Ok(b)
    }

    pub fn read_uleb(&mut self) -> Result<u64, String> {
        let mut out = 0u64;
        let mut shift = 0u32;
        loop {
            let b = self.read_u8()?;
            if shift >= 64 {
                return Err("ULEB128 overflow".into());
            }
            out |= u64::from(b & 0x7f) << shift;
            if (b & 0x80) == 0 {
                return Ok(out);
            }
            shift += 7;
        }
    }

    pub fn read_exact(&mut self, len: usize) -> Result<&'a [u8], String> {
        if self.pos + len > self.data.len() {
            return Err("unexpected EOF".into());
        }
        let s = &self.data[self.pos..self.pos + len];
        self.pos += len;
        Ok(s)
    }

    pub fn read_bytes(&mut self) -> Result<&'a [u8], String> {
        let len = self.read_uleb()? as usize;
        self.read_exact(len)
    }

    pub fn read_nat(&mut self) -> Result<Nat, String> {
        let b = self.read_bytes()?;
        Ok(Nat::from_le_bytes(b))
    }
}

/// Encode `NatMatrix` choosing compact codec:
/// 0=zero, 1=identity, 2=binary(0/1), 3=u64 dense, 4=sparse(idx+Nat), 5=bigint dense.
pub fn encode_matrix(m: &NatMatrix) -> (u8, Vec<u8>) {
    if m.is_zero() {
        return (0, Vec::new());
    }
    if m.is_identity() {
        return (1, Vec::new());
    }
    let nnz = m.data.iter().filter(|v| !v.is_zero()).count();
    let total = m.data.len();

    let mut w = BinWriter::new();
    if m.data.iter().all(|v| v.is_zero() || v.is_one()) {
        // Bitset codec
        let nbytes = total.div_ceil(8);
        let mut bits = vec![0u8; nbytes];
        for (i, v) in m.data.iter().enumerate() {
            if v.is_one() {
                bits[i / 8] |= 1 << (i % 8);
            }
        }
        return (2, bits);
    }

    if nnz * 4 < total {
        // Sparse gap-encoded
        w.write_uleb(nnz as u64);
        let mut prev = 0usize;
        for (i, v) in m.data.iter().enumerate() {
            if !v.is_zero() {
                w.write_uleb((i - prev) as u64);
                prev = i;
                w.write_nat(v);
            }
        }
        return (4, w.buf);
    }

    if m.data.iter().all(|v| v.to_u64().is_some()) {
        for v in &m.data {
            w.write_uleb(v.to_u64().unwrap());
        }
        return (3, w.buf);
    }

    for v in &m.data {
        w.write_nat(v);
    }
    (5, w.buf)
}

pub fn decode_matrix(
    rows: usize,
    cols: usize,
    codec: u8,
    data: &[u8],
) -> Result<NatMatrix, String> {
    let total = rows * cols;
    let vals = match codec {
        0 => vec![Nat::ZERO; total],
        1 => {
            if rows != cols {
                return Err("identity matrix must be square".into());
            }
            return Ok(NatMatrix::identity(rows));
        }
        2 => {
            let mut v = vec![Nat::ZERO; total];
            for (i, slot) in v.iter_mut().enumerate() {
                let byte = *data.get(i / 8).ok_or("truncated bitset matrix")?;
                if ((byte >> (i % 8)) & 1) == 1 {
                    *slot = Nat::ONE;
                }
            }
            v
        }
        3 => {
            let mut r = BinReader::new(data);
            let mut v = Vec::with_capacity(total);
            for _ in 0..total {
                v.push(Nat::from_u64(r.read_uleb()?));
            }
            v
        }
        4 => {
            let mut r = BinReader::new(data);
            let nnz = r.read_uleb()? as usize;
            let mut v = vec![Nat::ZERO; total];
            let mut idx = 0usize;
            for _ in 0..nnz {
                idx += r.read_uleb()? as usize;
                let val = r.read_nat()?;
                if idx >= total {
                    return Err("sparse matrix index out of bounds".into());
                }
                v[idx] = val;
            }
            v
        }
        5 => {
            let mut r = BinReader::new(data);
            let mut v = Vec::with_capacity(total);
            for _ in 0..total {
                v.push(r.read_nat()?);
            }
            v
        }
        other => return Err(format!("unknown matrix codec {other}")),
    };
    Ok(NatMatrix::from_dense(rows, cols, vals))
}

fn write_mask(w: &mut BinWriter, m: &MaskKey) {
    w.write_uleb(m.words.len() as u64);
    for &word in &m.words {
        w.write_uleb(word);
    }
}

fn read_mask(r: &mut BinReader<'_>) -> Result<MaskKey, String> {
    let len = r.read_uleb()? as usize;
    let mut words = smallvec::SmallVec::with_capacity(len);
    for _ in 0..len {
        words.push(r.read_uleb()?);
    }
    Ok(MaskKey { words })
}

pub fn encode_support(sg: &SupportGraph) -> Vec<u8> {
    let mut w = BinWriter::new();
    w.write_uleb(sg.matrix.width as u64);
    for mask in &sg.matrix.cols_reach {
        write_mask(&mut w, mask);
    }
    w.write_uleb(sg.cycles.len() as u64);
    for cyc in &sg.cycles {
        w.write_uleb(cyc.len() as u64);
        for m in cyc {
            write_mask(&mut w, m);
        }
    }
    w.write_uleb(sg.nodes.len() as u64);
    for (k, node) in &sg.nodes {
        write_mask(&mut w, k);
        write_mask(&mut w, &node.next);
        w.write_uleb(node.dist_to_cycle as u64);
        w.write_uleb(node.cycle_id as u64);
        w.write_uleb(node.cycle_offset as u64);
    }
    w.buf
}

pub fn decode_support(expected_hash: SupportHash, data: &[u8]) -> Result<SupportGraph, String> {
    let mut r = BinReader::new(data);
    let width = r.read_uleb()? as usize;
    let mut cols_reach = Vec::with_capacity(width);
    for _ in 0..width {
        cols_reach.push(read_mask(&mut r)?);
    }
    let smat = SupportMatrix {
        width,
        cols_reach,
        hash: expected_hash,
    };
    let num_cycles = r.read_uleb()? as usize;
    let mut cycles = Vec::with_capacity(num_cycles);
    for _ in 0..num_cycles {
        let clen = r.read_uleb()? as usize;
        let mut cyc = Vec::with_capacity(clen);
        for _ in 0..clen {
            cyc.push(read_mask(&mut r)?);
        }
        cycles.push(cyc);
    }
    let num_nodes = r.read_uleb()? as usize;
    let mut nodes = FxHashMap::default();
    nodes.reserve(num_nodes);
    for _ in 0..num_nodes {
        let key = read_mask(&mut r)?;
        let next = read_mask(&mut r)?;
        let dist_to_cycle = r.read_uleb()? as usize;
        let cycle_id = r.read_uleb()? as usize;
        let cycle_offset = r.read_uleb()? as usize;
        nodes.insert(
            key,
            SupportNode {
                next,
                dist_to_cycle,
                cycle_id,
                cycle_offset,
            },
        );
    }
    Ok(SupportGraph {
        matrix: smat,
        nodes,
        cycles,
    })
}

pub fn encode_region(region: &RegionIr) -> Vec<u8> {
    let mut w = BinWriter::new();
    write_region_rec(&mut w, region);
    w.buf
}

fn write_region_rec(w: &mut BinWriter, region: &RegionIr) {
    w.buf.extend_from_slice(&region.ir_hash.0);
    w.write_uleb(region.width as u64);
    w.write_uleb(region.depth as u64);
    w.write_u8(
        u8::from(region.has_deltas)
            | (u8::from(region.has_guards) << 1)
            | (u8::from(region.has_calls) << 2),
    );
    write_u32_vec(w, &region.ports.reads);
    write_u32_vec(w, &region.ports.consumes);
    write_u32_vec(w, &region.ports.writes);
    write_u32_vec(w, &region.ports.write_only);

    w.write_uleb(region.items.len() as u64);
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                w.write_u8(0);
                w.write_uleb(ops.len() as u64);
                for op in ops {
                    w.write_u8(op.nsrc);
                    w.write_u8(op.nguard);
                    w.write_u8(op.ntarget);
                    for &v in op.src_slice() {
                        w.write_uleb(v as u64);
                    }
                    for &v in op.guard_slice() {
                        w.write_uleb(v as u64);
                    }
                    for &v in op.target_slice() {
                        w.write_uleb(v as u64);
                    }
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                w.write_u8(1);
                w.write_uleb(*timer as u64);
                w.write_u8(u8::from(guard.is_some()));
                if let Some(g) = *guard {
                    w.write_uleb(g as u64);
                }
                w.write_u8(u8::from(counter.is_some()));
                if let Some(c) = *counter {
                    w.write_uleb(c as u64);
                }
                write_u32_vec(w, local_to_parent);
                write_region_rec(w, child);
            }
        }
    }
}

fn write_u32_vec(w: &mut BinWriter, slice: &[u32]) {
    w.write_uleb(slice.len() as u64);
    for &v in slice {
        w.write_uleb(v as u64);
    }
}

fn read_u32_vec(r: &mut BinReader<'_>) -> Result<Vec<u32>, String> {
    let n = r.read_uleb()? as usize;
    let mut v = Vec::with_capacity(n);
    for _ in 0..n {
        v.push(r.read_uleb()? as u32);
    }
    Ok(v)
}

pub fn decode_region(data: &[u8]) -> Result<Arc<RegionIr>, String> {
    let mut r = BinReader::new(data);
    read_region_rec(&mut r)
}

fn read_region_rec(r: &mut BinReader<'_>) -> Result<Arc<RegionIr>, String> {
    let hb = r.read_exact(16)?;
    let mut ir_hash_bytes = [0u8; 16];
    ir_hash_bytes.copy_from_slice(hb);
    let ir_hash = IrHash(ir_hash_bytes);
    let width = r.read_uleb()? as usize;
    let depth = r.read_uleb()? as usize;
    let flags = r.read_u8()?;
    let has_deltas = (flags & 1) != 0;
    let has_guards = (flags & 2) != 0;
    let has_calls = (flags & 4) != 0;
    let ports = PortSignature {
        reads: read_u32_vec(r)?,
        consumes: read_u32_vec(r)?,
        writes: read_u32_vec(r)?,
        write_only: read_u32_vec(r)?,
    };

    let nitems = r.read_uleb()? as usize;
    let mut items = Vec::with_capacity(nitems);
    for _ in 0..nitems {
        let tag = r.read_u8()?;
        if tag == 0 {
            let nops = r.read_uleb()? as usize;
            let mut ops = Vec::with_capacity(nops);
            for _ in 0..nops {
                let nsrc = r.read_u8()?;
                let nguard = r.read_u8()?;
                let ntarget = r.read_u8()?;
                let mut s = [0u32; 2];
                let mut g = [0u32; 2];
                let mut t = [0u32; 2];
                for slot in s.iter_mut().take(nsrc as usize) {
                    *slot = r.read_uleb()? as u32;
                }
                for slot in g.iter_mut().take(nguard as usize) {
                    *slot = r.read_uleb()? as u32;
                }
                for slot in t.iter_mut().take(ntarget as usize) {
                    *slot = r.read_uleb()? as u32;
                }
                ops.push(CompactOp {
                    sources: s,
                    guards: g,
                    targets: t,
                    nsrc,
                    nguard,
                    ntarget,
                });
            }
            items.push(RegionItem::FlatBlock(ops));
        } else {
            let timer = r.read_uleb()? as u32;
            let guard = if r.read_u8()? != 0 {
                Some(r.read_uleb()? as u32)
            } else {
                None
            };
            let counter = if r.read_u8()? != 0 {
                Some(r.read_uleb()? as u32)
            } else {
                None
            };
            let local_to_parent = read_u32_vec(r)?;
            let child = read_region_rec(r)?;
            items.push(RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            });
        }
    }

    Ok(Arc::new(RegionIr {
        ir_hash,
        width,
        depth,
        has_deltas,
        has_guards,
        has_calls,
        items,
        ports,
    }))
}

pub fn encode_summary(summary: &ChildSummary) -> (u8, Vec<u8>) {
    let mut w = BinWriter::new();
    match summary {
        ChildSummary::PureD0 {
            mat_hash,
            support_hash,
            is_unipotent_order2,
        } => {
            w.buf.extend_from_slice(&mat_hash.0);
            w.buf.extend_from_slice(&support_hash.0);
            w.write_u8(u8::from(*is_unipotent_order2));
            (0, w.buf)
        }
        ChildSummary::General { topology } => {
            match topology {
                None => w.write_u8(0),
                Some(L0Topology::PureD0) => w.write_u8(1),
                Some(L0Topology::Nonrenewable) => w.write_u8(2),
                Some(L0Topology::FiniteSupply { finite_vars }) => {
                    w.write_u8(3);
                    write_u32_vec(&mut w, finite_vars);
                }
                Some(L0Topology::ResourceLoop {
                    kind,
                    finite_sources,
                }) => {
                    w.write_u8(4);
                    w.write_u8(match kind {
                        ResourceLoopKind::DeltaClosed => 0,
                        ResourceLoopKind::AutonomousD0 => 1,
                        ResourceLoopKind::Mixed => 2,
                    });
                    write_u32_vec(&mut w, finite_sources);
                }
                Some(L0Topology::GeneralL0) => w.write_u8(5),
            }
            (1, w.buf)
        }
    }
}

pub fn decode_summary(kind: u8, payload: &[u8]) -> Result<ChildSummary, String> {
    let mut r = BinReader::new(payload);
    if kind == 0 {
        let mut mh = [0u8; 16];
        mh.copy_from_slice(r.read_exact(16)?);
        let mut sh = [0u8; 16];
        sh.copy_from_slice(r.read_exact(16)?);
        let uni = r.read_u8()? != 0;
        Ok(ChildSummary::PureD0 {
            mat_hash: MatrixHash(mh),
            support_hash: SupportHash(sh),
            is_unipotent_order2: uni,
        })
    } else {
        let t = r.read_u8()?;
        let topo = match t {
            0 => None,
            1 => Some(L0Topology::PureD0),
            2 => Some(L0Topology::Nonrenewable),
            3 => Some(L0Topology::FiniteSupply {
                finite_vars: read_u32_vec(&mut r)?,
            }),
            4 => {
                let k = match r.read_u8()? {
                    0 => ResourceLoopKind::DeltaClosed,
                    1 => ResourceLoopKind::AutonomousD0,
                    _ => ResourceLoopKind::Mixed,
                };
                Some(L0Topology::ResourceLoop {
                    kind: k,
                    finite_sources: read_u32_vec(&mut r)?,
                })
            }
            _ => Some(L0Topology::GeneralL0),
        };
        Ok(ChildSummary::General { topology: topo })
    }
}
