use blind_codec::{CodecError, Node, Row};
use rustc_hash::FxHashMap;
use std::collections::BTreeSet;
use std::sync::Arc;

use crate::hash::{Hasher128, IrHash};
use crate::ir::{CompactOp, PortSignature, RegionIr, RegionItem};

fn sort_pair(slice: &[u32]) -> [u32; 2] {
    let mut arr = [0u32; 2];
    for (i, &v) in slice.iter().enumerate() {
        arr[i] = v;
    }
    if slice.len() == 2 && arr[0] > arr[1] {
        arr.swap(0, 1);
    }
    arr
}

fn canonical_op(row: &Row) -> CompactOp {
    let s = sort_pair(&row.sources);
    let g = sort_pair(&row.guards);
    let t = sort_pair(&row.targets);
    CompactOp {
        sources: s,
        guards: g,
        targets: t,
        nsrc: row.sources.len() as u8,
        nguard: row.guards.len() as u8,
        ntarget: row.targets.len() as u8,
    }
}

#[inline]
fn mask_to_vec(mut mask: u64) -> Vec<u32> {
    if mask == 0 {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(mask.count_ones() as usize);
    while mask != 0 {
        out.push(mask.trailing_zeros());
        mask &= mask - 1;
    }
    out
}

fn compute_ports(width: usize, items: &[RegionItem]) -> PortSignature {
    if width <= 64 {
        let (mut rm, mut cm, mut wm) = (0u64, 0u64, 0u64);
        for item in items {
            match item {
                RegionItem::FlatBlock(ops) => {
                    for op in ops {
                        for &v in op.src_slice() {
                            let b = 1u64 << v;
                            rm |= b;
                            cm |= b;
                            wm |= b;
                        }
                        for &v in op.guard_slice() {
                            rm |= 1u64 << v;
                        }
                        for &v in op.target_slice() {
                            wm |= 1u64 << v;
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
                    let tb = 1u64 << *timer;
                    rm |= tb;
                    cm |= tb;
                    wm |= tb;
                    if let Some(g) = *guard {
                        rm |= 1u64 << g;
                    }
                    if let Some(c) = *counter {
                        wm |= 1u64 << c;
                    }
                    if child.width <= 64 {
                        let mut m = child.ports.reads_mask;
                        while m != 0 {
                            let lv = m.trailing_zeros() as usize;
                            m &= m - 1;
                            rm |= 1u64 << local_to_parent[lv];
                        }
                        let mut m = child.ports.consumes_mask;
                        while m != 0 {
                            let lv = m.trailing_zeros() as usize;
                            m &= m - 1;
                            cm |= 1u64 << local_to_parent[lv];
                        }
                        let mut m = child.ports.writes_mask;
                        while m != 0 {
                            let lv = m.trailing_zeros() as usize;
                            m &= m - 1;
                            wm |= 1u64 << local_to_parent[lv];
                        }
                    } else {
                        for &lv in &child.ports.reads {
                            rm |= 1u64 << local_to_parent[lv as usize];
                        }
                        for &lv in &child.ports.consumes {
                            cm |= 1u64 << local_to_parent[lv as usize];
                        }
                        for &lv in &child.ports.writes {
                            wm |= 1u64 << local_to_parent[lv as usize];
                        }
                    }
                }
            }
        }
        let wom = wm & !rm;
        return PortSignature {
            reads: mask_to_vec(rm),
            consumes: mask_to_vec(cm),
            writes: mask_to_vec(wm),
            write_only: mask_to_vec(wom),
            reads_mask: rm,
            consumes_mask: cm,
            writes_mask: wm,
            write_only_mask: wom,
        };
    }

    let mut reads = vec![false; width];
    let mut consumes = vec![false; width];
    let mut writes = vec![false; width];

    for item in items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    for &v in op.src_slice() {
                        reads[v as usize] = true;
                        consumes[v as usize] = true;
                        writes[v as usize] = true;
                    }
                    for &v in op.guard_slice() {
                        reads[v as usize] = true;
                    }
                    for &v in op.target_slice() {
                        writes[v as usize] = true;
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
                reads[*timer as usize] = true;
                consumes[*timer as usize] = true;
                writes[*timer as usize] = true;
                if let Some(g) = *guard {
                    reads[g as usize] = true;
                }
                if let Some(c) = *counter {
                    writes[c as usize] = true;
                }
                for &lv in &child.ports.reads {
                    reads[local_to_parent[lv as usize] as usize] = true;
                }
                for &lv in &child.ports.consumes {
                    consumes[local_to_parent[lv as usize] as usize] = true;
                }
                for &lv in &child.ports.writes {
                    writes[local_to_parent[lv as usize] as usize] = true;
                }
            }
        }
    }

    let mut read_vec = Vec::new();
    let mut consume_vec = Vec::new();
    let mut write_vec = Vec::new();
    let mut write_only_vec = Vec::new();
    for v in 0..width {
        if reads[v] {
            read_vec.push(v as u32);
        }
        if consumes[v] {
            consume_vec.push(v as u32);
        }
        if writes[v] {
            write_vec.push(v as u32);
            if !reads[v] {
                write_only_vec.push(v as u32);
            }
        }
    }
    read_vec.shrink_to_fit();
    consume_vec.shrink_to_fit();
    write_vec.shrink_to_fit();
    write_only_vec.shrink_to_fit();
    PortSignature {
        reads: read_vec,
        consumes: consume_vec,
        writes: write_vec,
        write_only: write_only_vec,
        reads_mask: 0,
        consumes_mask: 0,
        writes_mask: 0,
        write_only_mask: 0,
    }
}

fn hash_region(width: usize, depth: usize, items: &[RegionItem]) -> IrHash {
    let mut h = Hasher128::new();
    h.write_u64(width as u64);
    h.write_u64(depth as u64);
    h.write_u64(items.len() as u64);
    for item in items {
        match item {
            RegionItem::FlatBlock(ops) => {
                h.write_u8(0);
                h.write_u64(ops.len() as u64);
                for op in ops {
                    h.write_u8(op.nsrc);
                    h.write_u8(op.nguard);
                    h.write_u8(op.ntarget);
                    for &v in op.src_slice() {
                        h.write_u32(v);
                    }
                    for &v in op.guard_slice() {
                        h.write_u32(v);
                    }
                    for &v in op.target_slice() {
                        h.write_u32(v);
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
                h.write_u8(1);
                h.write_u32(*timer);
                h.write_u8(u8::from(guard.is_some()));
                if let Some(g) = guard {
                    h.write_u32(*g);
                }
                h.write_u8(u8::from(counter.is_some()));
                if let Some(c) = counter {
                    h.write_u32(*c);
                }
                h.write_bytes(&child.ir_hash.0);
                h.write_u64(local_to_parent.len() as u64);
                for &p in local_to_parent {
                    h.write_u32(p);
                }
            }
        }
    }
    h.finish()
}

fn record_parent_var(
    v: u32,
    blocked: &BTreeSet<u32>,
    parent_map: &mut FxHashMap<u32, u32>,
    local_to_parent: &mut Vec<u32>,
) -> Result<(), CodecError> {
    if blocked.contains(&v) {
        return Err(CodecError::InvalidTree(
            "ancestor controls are inaccessible".to_string(),
        ));
    }
    if let std::collections::hash_map::Entry::Vacant(e) = parent_map.entry(v) {
        let idx = local_to_parent.len() as u32;
        e.insert(idx);
        local_to_parent.push(v);
    }
    Ok(())
}

fn collect_parent_vars_in_order(
    nodes: &[Node],
    blocked: &BTreeSet<u32>,
    parent_map: &mut FxHashMap<u32, u32>,
    local_to_parent: &mut Vec<u32>,
) -> Result<(), CodecError> {
    for node in nodes {
        match node {
            Node::Ordinary(row) => {
                row.validate_disjoint()?;
                for &v in row
                    .sources
                    .iter()
                    .chain(row.guards.iter())
                    .chain(row.targets.iter())
                {
                    record_parent_var(v, blocked, parent_map, local_to_parent)?;
                }
            }
            Node::Call { header, body } => {
                header.validate_disjoint()?;
                for &v in header
                    .sources
                    .iter()
                    .chain(header.guards.iter())
                    .chain(header.targets.iter())
                {
                    record_parent_var(v, blocked, parent_map, local_to_parent)?;
                }
                let mut child_blocked = blocked.clone();
                for &v in header.sources.iter().chain(header.targets.iter()) {
                    child_blocked.insert(v);
                }
                collect_parent_vars_in_order(body, &child_blocked, parent_map, local_to_parent)?;
            }
        }
    }
    Ok(())
}

fn remap_nodes_to_local(nodes: &[Node], map: &FxHashMap<u32, u32>) -> Vec<Node> {
    nodes
        .iter()
        .map(|node| match node {
            Node::Ordinary(row) => Node::Ordinary(Row {
                sources: row.sources.iter().map(|v| map[v]).collect(),
                guards: row.guards.iter().map(|v| map[v]).collect(),
                targets: row.targets.iter().map(|v| map[v]).collect(),
            }),
            Node::Call { header, body } => Node::Call {
                header: Row {
                    sources: header.sources.iter().map(|v| map[v]).collect(),
                    guards: header.guards.iter().map(|v| map[v]).collect(),
                    targets: header.targets.iter().map(|v| map[v]).collect(),
                },
                body: remap_nodes_to_local(body, map),
            },
        })
        .collect()
}

fn lower_normalized(nodes: &[Node]) -> Result<Arc<RegionIr>, CodecError> {
    if nodes.is_empty() {
        return Err(CodecError::InvalidTree("empty body".to_string()));
    }
    let mut max_var: u32 = 0;
    let is_flat_only = nodes.iter().all(|n| matches!(n, Node::Ordinary(_)));
    let mut items: Vec<RegionItem> = Vec::with_capacity(1);
    let mut current_flat: Vec<CompactOp> = if is_flat_only {
        Vec::with_capacity(nodes.len())
    } else {
        Vec::new()
    };
    let mut has_deltas = false;
    let mut has_guards = false;
    let mut has_calls = false;
    let mut max_child_depth = 0usize;

    for node in nodes {
        match node {
            Node::Ordinary(row) => {
                row.validate_disjoint()?;
                let op = canonical_op(row);
                for &v in op
                    .src_slice()
                    .iter()
                    .chain(op.guard_slice())
                    .chain(op.target_slice())
                {
                    max_var = max_var.max(v + 1);
                }
                has_deltas |= op.is_delta();
                has_guards |= op.nguard > 0;
                current_flat.push(op);
            }
            Node::Call { header, body } => {
                header.validate_disjoint()?;
                if !current_flat.is_empty() {
                    current_flat.shrink_to_fit();
                    items.push(RegionItem::FlatBlock(core::mem::take(&mut current_flat)));
                }
                has_calls = true;
                let timer = header.sources[0];
                let guard = header.guards.first().copied();
                let counter = header.targets.first().copied();
                max_var = max_var.max(timer + 1);
                if let Some(g) = guard {
                    has_guards = true;
                    max_var = max_var.max(g + 1);
                }
                if let Some(c) = counter {
                    max_var = max_var.max(c + 1);
                }

                // Collect parent-visible coordinates touched inside child body in first-appearance order,
                // then lower child body into its own local 0..child_width space!
                let mut blocked = BTreeSet::new();
                blocked.insert(timer);
                if let Some(c) = counter {
                    blocked.insert(c);
                }
                let mut local_map = FxHashMap::default();
                let mut local_to_parent = Vec::new();
                collect_parent_vars_in_order(body, &blocked, &mut local_map, &mut local_to_parent)?;
                for &pv in &local_to_parent {
                    max_var = max_var.max(pv + 1);
                }
                let local_body = remap_nodes_to_local(body, &local_map);
                let child = lower_normalized(&local_body)?;
                has_deltas |= child.has_deltas;
                has_guards |= child.has_guards;
                max_child_depth = max_child_depth.max(child.depth + 1);
                local_to_parent.shrink_to_fit();

                items.push(RegionItem::CallNode {
                    timer,
                    guard,
                    counter,
                    child,
                    local_to_parent,
                });
            }
        }
    }
    if !current_flat.is_empty() {
        current_flat.shrink_to_fit();
        items.push(RegionItem::FlatBlock(current_flat));
    }
    items.shrink_to_fit();

    let width = max_var as usize;
    let depth = max_child_depth;
    let ports = compute_ports(width, &items);
    let ir_hash = hash_region(width, depth, &items);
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

/// Zero-allocation fast check whether `nodes` already uses canonical `0..width` variable labels
/// (`width <= 64`) with valid disjoint roles and no blocked ancestor-control accesses.
fn check_canonical_identity_u64(nodes: &[Node], blocked: u64, next_var: &mut u32) -> Option<bool> {
    for node in nodes {
        match node {
            Node::Ordinary(row) => {
                let mut row_mask = 0u64;
                for &v in row
                    .sources
                    .iter()
                    .chain(row.guards.iter())
                    .chain(row.targets.iter())
                {
                    if v >= 64 {
                        return None;
                    }
                    let bit = 1u64 << v;
                    if (row_mask & bit) != 0 || (blocked & bit) != 0 {
                        return None;
                    }
                    row_mask |= bit;
                    if v > *next_var {
                        return Some(false);
                    }
                    if v == *next_var {
                        *next_var += 1;
                    }
                }
            }
            Node::Call { header, body } => {
                let mut row_mask = 0u64;
                let mut child_blocked = blocked;
                for &v in header
                    .sources
                    .iter()
                    .chain(header.guards.iter())
                    .chain(header.targets.iter())
                {
                    if v >= 64 {
                        return None;
                    }
                    let bit = 1u64 << v;
                    if (row_mask & bit) != 0 || (blocked & bit) != 0 {
                        return None;
                    }
                    row_mask |= bit;
                    if v > *next_var {
                        return Some(false);
                    }
                    if v == *next_var {
                        *next_var += 1;
                    }
                }
                for &v in header.sources.iter().chain(header.targets.iter()) {
                    child_blocked |= 1u64 << v;
                }
                if !check_canonical_identity_u64(body, child_blocked, next_var)? {
                    return Some(false);
                }
            }
        }
    }
    Some(true)
}

/// Lower a decoded AST into a canonical `RegionIr`.
pub fn lower_tree(nodes: &[Node]) -> Result<Arc<RegionIr>, CodecError> {
    let mut next_var = 0u32;
    if check_canonical_identity_u64(nodes, 0, &mut next_var) == Some(true) {
        return lower_normalized(nodes);
    }
    let mut map = FxHashMap::default();
    let mut order = Vec::new();
    collect_parent_vars_in_order(nodes, &BTreeSet::new(), &mut map, &mut order)?;
    let is_identity = order.iter().enumerate().all(|(i, &v)| v as usize == i);
    if is_identity {
        lower_normalized(nodes)
    } else {
        let normalized = remap_nodes_to_local(nodes, &map);
        lower_normalized(&normalized)
    }
}

/// Wrap a normalized flat instruction slice into a canonical `RegionIr`.
#[must_use]
pub fn region_from_flat_ops(mut ops: Vec<CompactOp>, width: usize) -> Arc<RegionIr> {
    ops.shrink_to_fit();
    let has_deltas = ops.iter().any(CompactOp::is_delta);
    let has_guards = ops.iter().any(|op| op.nguard > 0);
    let items = vec![RegionItem::FlatBlock(ops)];
    let ports = compute_ports(width, &items);
    let ir_hash = hash_region(width, 0, &items);
    Arc::new(RegionIr {
        ir_hash,
        width,
        depth: 0,
        has_deltas,
        has_guards,
        has_calls: false,
        items,
        ports,
    })
}
