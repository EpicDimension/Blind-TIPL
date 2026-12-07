use std::sync::Arc;
use std::time::Instant;

use blind_bigint::Nat;
use blind_codec::{decode, encode, Limits, Node, Row};
use blind_core::census::run_census;
use blind_core::hierarchy::lift::{classify_hierarchy_kind, HierarchyClass};
use blind_core::Pool;
use blind_ir::{lower_tree, RegionIr, RegionItem};

fn r(src: &[u32], g: &[u32], dst: &[u32]) -> Node {
    Node::Ordinary(Row::new(src, g, dst))
}

fn mv(s: u32, d: u32) -> Node {
    r(&[s], &[], &[d])
}

fn cp2(s: u32, d1: u32, d2: u32) -> Node {
    r(&[s], &[], &[d1, d2])
}

fn call(t: u32, g: &[u32], cnt: &[u32], body: Vec<Node>) -> Node {
    Node::Call {
        header: Row::new([t].as_slice(), g, cnt),
        body,
    }
}

fn build_ir(nodes: &[Node]) -> (Arc<RegionIr>, Vec<u32>) {
    let (pid, order) = encode(nodes, &Limits::default()).unwrap();
    let ir = Pool::default()
        .analyze(&pid, &Limits::default(), None)
        .unwrap();
    (ir, order)
}

fn remap_nat(orig: &[Nat], order: &[u32]) -> Vec<Nat> {
    order.iter().map(|&o| orig[o as usize].clone()).collect()
}

fn pos(order: &[u32], orig_v: u32) -> usize {
    order.iter().position(|&o| o == orig_v).unwrap()
}

fn pow2(bits: u32) -> Nat {
    let mut v = Nat::ONE;
    let two = Nat::from_u64(2);
    for _ in 0..bits {
        v = v.mul_ref(&two);
    }
    v
}

fn clipped_guard_cut_nodes() -> Vec<Node> {
    let guard_debit = vec![r(&[2, 3], &[], &[4, 5]), mv(4, 3)];
    let stock_debit = vec![r(&[10, 11], &[], &[12, 13]), mv(12, 11)];
    vec![
        call(0, &[2], &[1], guard_debit),
        mv(1, 8),
        call(8, &[], &[9], stock_debit),
        cp2(5, 2, 0),
        cp2(14, 0, 15),
        mv(15, 14),
    ]
}

fn clipped_entry(n: &Nat, large_interior: bool) -> (Vec<Nat>, Nat) {
    let z = Nat::ZERO;
    let one = Nat::ONE;
    if large_interior {
        let entry = vec![
            n.add_u64(1),
            z.clone(),
            n.clone(),
            one.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            Nat::from_u64(7),
            n.mul_ref(n),
            one.clone(),
            z.clone(),
            Nat::from_u64(3),
            one,
            z,
        ];
        (entry, n.add_u64(17))
    } else {
        let entry = vec![
            n.clone(),
            z.clone(),
            Nat::from_u64(2),
            one.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            z.clone(),
            Nat::from_u64(7),
            n.clone(),
            one.clone(),
            z.clone(),
            Nat::from_u64(3),
            one,
            z,
        ];
        (entry, n.clone())
    }
}

#[test]
#[ignore]
fn diag_wave20_feedback_split_timings_and_census_probe() {
    let (ir, order) = build_ir(&clipped_guard_cut_nodes());
    let sv10 = pos(&order, 10);
    let n = pow2(96);

    for (label, large) in [
        ("fb_guard_cut_returns_partial", false),
        ("fb_large_interior_cut_replenish", true),
    ] {
        let (orig, steps) = clipped_entry(&n, large);
        let init = remap_nat(&orig, &order);
        let mut pool = Pool::default();
        let t0 = Instant::now();
        let res = pool.evaluate(&ir, &init, &steps, Some(sv10)).unwrap();
        let cold = t0.elapsed();
        assert!(res.terminated);
        let iters = 200u32;
        let t1 = Instant::now();
        for _ in 0..iters {
            let r = pool.evaluate(&ir, &init, &steps, Some(sv10)).unwrap();
            assert!(r.terminated);
        }
        let warm = t1.elapsed() / iters;
        println!("{label}: cold={cold:?}, warm={warm:?}");
    }

    // Probe GeneralHierarchical across 1..200k, 2^32..+50k, 2^62..+50k
    let limits = Limits::default();
    for (name, start, count) in [
        ("1..200k", Nat::ONE, 200_000u64),
        ("32b+50k", pow2(32), 50_000u64),
        ("62b+50k", pow2(62), 50_000u64),
    ] {
        let rep = run_census(&start, count, &limits, 20);
        println!("=== Census {name} ===");
        for hb in &rep.hierarchy_breakdown {
            println!("  {}: {} ({:.2}%)", hb.label, hb.count, hb.percentage);
        }
        // Detailed structural inspection of GeneralHierarchical PIDs
        let mut total_gen = 0u64;
        let mut flat_children_only = 0u64;
        let mut has_nested_calls = 0u64;
        let mut max_child_ops_hist = [0u64; 8];
        let mut num_calls_hist = [0u64; 6];
        let mut has_deltas_count = 0u64;
        let mut has_guards_count = 0u64;
        let mut samples = Vec::new();
        let mut p = start.clone();
        for _ in 0..count.min(50_000) {
            if let Ok(ir) = decode(&p, &limits, None).and_then(|nodes| lower_tree(&nodes)) {
                if ir.has_calls && classify_hierarchy_kind(&ir) == HierarchyClass::GeneralHierarchical {
                    total_gen += 1;
                    let mut n_calls = 0usize;
                    let mut max_ops = 0usize;
                    let mut all_flat = true;
                    for it in &ir.items {
                        if let RegionItem::CallNode { child, .. } = it {
                            n_calls += 1;
                            if let Some(ops) = child.flat_ops() {
                                max_ops = max_ops.max(ops.len());
                            } else {
                                all_flat = false;
                            }
                        }
                    }
                    if all_flat {
                        flat_children_only += 1;
                    } else {
                        has_nested_calls += 1;
                    }
                    if ir.has_deltas {
                        has_deltas_count += 1;
                    }
                    if ir.has_guards {
                        has_guards_count += 1;
                    }
                    max_child_ops_hist[max_ops.min(7)] += 1;
                    num_calls_hist[n_calls.min(5)] += 1;
                    if samples.len() < 12 {
                        samples.push((p.to_decimal_string(), ir));
                    }
                }
            }
            p = p.add_u64(1);
        }
        println!("  GenHier(first 50k): total={total_gen}, all_flat_children={flat_children_only}, nested={has_nested_calls}, deltas={has_deltas_count}, guards={has_guards_count}");
        println!("  num_calls_hist(0..5+): {num_calls_hist:?}");
        println!("  max_child_ops_hist(0..7+): {max_child_ops_hist:?}");
        for (pid_s, ir) in samples.iter().take(6) {
            println!("    PID {pid_s} (w={}, items={}): {:?}", ir.width, ir.items.len(), ir.items);
        }
    }
}
