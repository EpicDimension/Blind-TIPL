//! Zero-`axiom`, zero-`sorry`, zero-Mathlib Lean 4 core proof compiler for hierarchical
//! (`depth >= 1`) `RegionIr` programs containing nested `CALL` loops.
//!
//! Each `CallNode` is compiled bottom-up in root coordinates into:
//! - `def stepBody_k (st : State) : State`
//! - `def runCall_k : Nat -> State -> State` (or guarded `Nat -> Nat -> State -> State × Nat`)
//! - `def stepCall_k (st : State) : State`
//!
//! Emits constructive inductive proofs (`omega`, `decide`, `induction`, `split`, `rw`) of
//! `theorem never_zero (t : Nat) : (runSteps t initState).x{sv} > 0`.

use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, RegionIr, RegionItem};
use core::fmt::Write;

use super::{
    and_omega, branch_updates, dedup_guards, emit_op_split_leaves, emit_runsteps_ind,
    fmt_struct_update, target_mults, OpBranch,
};
use crate::hierarchy::hier_prove::region_support_closure;
use crate::l0::periodic_orbit::PeriodicOrbitCert;
use crate::literal::eval_region_literal;
use crate::proof_cert::{ProofAxiom, ProofCertificate};

enum CompiledStep {
    Op {
        id: usize,
        op: CompactOp,
    },
    Call {
        id: usize,
        timer: usize,
        guard: Option<usize>,
        counter: Option<usize>,
        body: Vec<CompiledStep>,
    },
}

struct CompilerState {
    next_op: usize,
    next_call: usize,
}

impl CompilerState {
    fn compile_region(&mut self, region: &RegionIr, map: &[u32]) -> Vec<CompiledStep> {
        let mut out = Vec::new();
        for item in &region.items {
            match item {
                RegionItem::FlatBlock(ops) => {
                    for op in ops {
                        let id = self.next_op;
                        self.next_op += 1;
                        out.push(CompiledStep::Op {
                            id,
                            op: op.remap(map),
                        });
                    }
                }
                RegionItem::CallNode {
                    timer,
                    guard,
                    counter,
                    child,
                    local_to_parent,
                } => {
                    let sub_map: Vec<u32> =
                        local_to_parent.iter().map(|&pv| map[pv as usize]).collect();
                    let body = self.compile_region(child, &sub_map);
                    let id = self.next_call;
                    self.next_call += 1;
                    out.push(CompiledStep::Call {
                        id,
                        timer: map[*timer as usize] as usize,
                        guard: guard.map(|g| map[g as usize] as usize),
                        counter: counter.map(|c| map[c as usize] as usize),
                        body,
                    });
                }
            }
        }
        out
    }
}

fn step_fn_name(step: &CompiledStep) -> String {
    match step {
        CompiledStep::Op { id, .. } => format!("stepOp_{id}"),
        CompiledStep::Call { id, .. } => format!("stepCall_{id}"),
    }
}

fn compose_steps(steps: &[CompiledStep], init_expr: &str) -> String {
    steps
        .iter()
        .fold(init_expr.to_string(), |acc, stp| format!("{} ({acc})", step_fn_name(stp)))
}

fn emit_op_def(s: &mut String, width: usize, id: usize, op: &CompactOp) {
    let (guards, mults) = (dedup_guards(op), target_mults(op, width));
    let _ = writeln!(s, "def stepOp_{id} (st : State) : State :=");
    for (gi, &g) in guards.iter().enumerate() {
        let _ = writeln!(s, "{}if st.x{g} > 0 then", " ".repeat(2 + 2 * gi));
    }
    let ind = " ".repeat(2 + 2 * guards.len());
    if op.nsrc == 1 || op.sources[0] == op.sources[1] {
        let up = branch_updates("st", OpBranch::FireOne(op.sources[0] as usize), &mults);
        let _ = writeln!(s, "{ind}{}", fmt_struct_update("st", &up));
    } else {
        let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
        let le = fmt_struct_update("st", &branch_updates("st", OpBranch::FireDelta(a, b), &mults));
        let gt = fmt_struct_update("st", &branch_updates("st", OpBranch::FireDelta(b, a), &mults));
        let _ = writeln!(s, "{ind}if st.x{a} <= st.x{b} then\n{ind}  {le}\n{ind}else\n{ind}  {gt}");
    }
    for gi in (0..guards.len()).rev() {
        let _ = writeln!(s, "{}else st", " ".repeat(2 + 2 * gi));
    }
}

fn emit_step_defs(s: &mut String, width: usize, steps: &[CompiledStep]) {
    for step in steps {
        match step {
            CompiledStep::Op { id, op } => emit_op_def(s, width, *id, op),
            CompiledStep::Call {
                id,
                timer,
                guard,
                counter,
                body,
            } => {
                emit_step_defs(s, width, body);
                let body_expr = compose_steps(body, "st");
                let _ = writeln!(s, "\ndef stepBody_{id} (st : State) : State := {body_expr}\n");
                if let Some(gv) = *guard {
                    let _ = writeln!(
                        s,
                        "def runCall_{id} : Nat -> Nat -> State -> (State × Nat)\n\
                           | 0, done, st => (st, done)\n\
                           | n + 1, done, st =>\n\
                             if st.x{gv} > 0 then\n\
                               runCall_{id} n (done + 1) (stepBody_{id} st)\n\
                             else\n\
                               (st, done)\n"
                    );
                    let upd = match *counter {
                        Some(cv) => format!(
                            "{{ res.1 with x{timer} := res.1.x{timer} - res.2, x{cv} := res.1.x{cv} + res.2 }}"
                        ),
                        None => format!("{{ res.1 with x{timer} := res.1.x{timer} - res.2 }}"),
                    };
                    let _ = writeln!(
                        s,
                        "def stepCall_{id} (st : State) : State :=\n\
                           if st.x{timer} > 0 then\n\
                             if st.x{gv} > 0 then\n\
                               let res := runCall_{id} st.x{timer} 0 st\n\
                               {upd}\n\
                             else st\n\
                           else st\n"
                    );
                } else {
                    let _ = writeln!(
                        s,
                        "def runCall_{id} : Nat -> State -> State\n\
                           | 0, st => st\n\
                           | n + 1, st => runCall_{id} n (stepBody_{id} st)\n"
                    );
                    let upd = match *counter {
                        Some(cv) => format!(
                            "{{ st' with x{timer} := st'.x{timer} - st.x{timer}, x{cv} := st'.x{cv} + st.x{timer} }}"
                        ),
                        None => {
                            format!("{{ st' with x{timer} := st'.x{timer} - st.x{timer} }}")
                        }
                    };
                    let _ = writeln!(
                        s,
                        "def stepCall_{id} (st : State) : State :=\n\
                           if st.x{timer} > 0 then\n\
                             let st' := runCall_{id} st.x{timer} st\n\
                             {upd}\n\
                           else st\n"
                    );
                }
            }
        }
    }
}

fn emit_prefix_pos_defs(s: &mut String, sv: usize) {
    let _ = writeln!(
        s,
        "def checkPrefixPos : Nat -> State -> Bool\n\
           | 0, _ => true\n\
           | n + 1, st => if st.x{sv} > 0 then checkPrefixPos n (stepPass st) else false\n\n\
         theorem checkPrefixPos_sound (k : Nat) (st : State) (h : checkPrefixPos k st = true)\n\
             (t : Nat) (ht : t < k) : (runSteps t st).x{sv} > 0 := by\n\
           induction k generalizing st t with\n\
           | zero => omega\n\
           | succ m ih =>\n\
             simp only [checkPrefixPos] at h\n\
             split at h\n\
             · cases t with\n\
               | zero => assumption\n\
               | succ t' => exact ih (stepPass st) h t' (by omega)\n\
             · cases h\n"
    );
}

fn emit_prefix_pos(s: &mut String, sv: usize, p_expr: &str) {
    emit_prefix_pos_defs(s, sv);
    let _ = writeln!(
        s,
        "theorem prefix_pos (t : Nat) (ht : t < {p_expr}) : (runSteps t initState).x{sv} > 0 :=\n\
           checkPrefixPos_sound {p_expr} initState (by decide) t ht\n"
    );
}

fn emit_step_inv_lemmas(
    s: &mut String,
    steps: &[CompiledStep],
    can_pos: &[bool],
    pred: &str,
    pfx: &str,
    n_clauses: usize,
) {
    let leaf = format!("simp only [{pred}] at *; {}", and_omega(n_clauses));
    for step in steps {
        match step {
            CompiledStep::Op { id, op } => {
                let _ = writeln!(
                    s,
                    "theorem {pfx}_stepOp_{id} (st : State) (h : {pred} st) : {pred} (stepOp_{id} st) := by\n\
                       unfold stepOp_{id}"
                );
                emit_op_split_leaves(s, op, None, 2, &leaf);
                let _ = writeln!(s);
            }
            CompiledStep::Call {
                id,
                timer,
                guard,
                body,
                ..
            } => {
                let reachable = can_pos[*timer] && guard.is_none_or(|g| can_pos[g]);
                if reachable {
                    emit_step_inv_lemmas(s, body, can_pos, pred, pfx, n_clauses);
                    let chain = body.iter().fold("h".to_string(), |acc, stp| {
                        format!("{pfx}_{} _ ({acc})", step_fn_name(stp))
                    });
                    let _ = writeln!(
                        s,
                        "theorem {pfx}_stepBody_{id} (st : State) (h : {pred} st) : {pred} (stepBody_{id} st) := by\n\
                           unfold stepBody_{id}\n\
                           exact {chain}\n"
                    );
                    if guard.is_some() {
                        let _ = writeln!(
                            s,
                            "theorem {pfx}_runCall_{id} (n done : Nat) (st : State) (h : {pred} st) :\n\
                                 {pred} (runCall_{id} n done st).1 := by\n\
                               induction n generalizing done st with\n\
                               | zero => exact h\n\
                               | succ m ih =>\n\
                                 simp only [runCall_{id}]\n\
                                 split\n\
                                 · exact ih (done + 1) (stepBody_{id} st) ({pfx}_stepBody_{id} st h)\n\
                                 · exact h\n"
                        );
                        let _ = writeln!(
                            s,
                            "theorem {pfx}_stepCall_{id} (st : State) (h : {pred} st) : {pred} (stepCall_{id} st) := by\n\
                               unfold stepCall_{id}\n\
                               split\n\
                               · split\n\
                                 · have hr := {pfx}_runCall_{id} st.x{timer} 0 st h\n\
                                   dsimp only\n\
                                   simp only [{pred}] at hr ⊢\n\
                                   {}\n\
                                 · exact h\n\
                               · exact h\n",
                            and_omega(n_clauses)
                        );
                    } else {
                        let _ = writeln!(
                            s,
                            "theorem {pfx}_runCall_{id} (n : Nat) (st : State) (h : {pred} st) :\n\
                                 {pred} (runCall_{id} n st) := by\n\
                               induction n generalizing st with\n\
                               | zero => exact h\n\
                               | succ m ih => exact ih (stepBody_{id} st) ({pfx}_stepBody_{id} st h)\n"
                        );
                        let _ = writeln!(
                            s,
                            "theorem {pfx}_stepCall_{id} (st : State) (h : {pred} st) : {pred} (stepCall_{id} st) := by\n\
                               unfold stepCall_{id}\n\
                               split\n\
                               · have hr := {pfx}_runCall_{id} st.x{timer} st h\n\
                                 dsimp only\n\
                                 simp only [{pred}] at hr ⊢\n\
                                 {}\n\
                               · exact h\n",
                            and_omega(n_clauses)
                        );
                    }
                } else if !can_pos[*timer] {
                    let _ = writeln!(
                        s,
                        "theorem {pfx}_stepCall_{id} (st : State) (h : {pred} st) : {pred} (stepCall_{id} st) := by\n\
                           unfold stepCall_{id}\n\
                           split\n\
                           · simp only [{pred}] at h; omega\n\
                           · exact h\n"
                    );
                } else {
                    // Guard is provably zero under `{pred}`.
                    let _ = writeln!(
                        s,
                        "theorem {pfx}_stepCall_{id} (st : State) (h : {pred} st) : {pred} (stepCall_{id} st) := by\n\
                           unfold stepCall_{id}\n\
                           split\n\
                           · split\n\
                             · simp only [{pred}] at h; omega\n\
                             · exact h\n\
                           · exact h\n"
                    );
                }
            }
        }
    }
}

fn step_region_n(region: &RegionIr, initial: &[Nat], count: usize) -> Vec<Nat> {
    if count == 0 {
        return initial.to_vec();
    }
    let bgt = BitBudget::default();
    eval_region_literal(region, initial, &Nat::from_u64(count as u64), None, &bgt)
        .map_or_else(|_| initial.to_vec(), |r| r.values)
}

fn emit_hier_support(
    s: &mut String,
    region: &RegionIr,
    root_steps: &[CompiledStep],
    initial: &[Nat],
    sv: usize,
    prefix_steps: usize,
) {
    let st_ref = step_region_n(region, initial, prefix_steps);
    let can_pos = region_support_closure(region, &st_ref);
    let zeros: Vec<usize> = (0..region.width).filter(|&v| !can_pos[v]).collect();
    let (pred, pfx, init_thm) = if prefix_steps > 0 {
        let _ = writeln!(s, "def lockStep : Nat := {prefix_steps}\n");
        emit_prefix_pos(s, sv, "lockStep");
        ("lockInv", "lockInv", "lock_init")
    } else {
        ("supportInv", "supportInv", "init_inv")
    };
    let mut cl = vec![format!("st.x{sv} > 0")];
    cl.extend(zeros.iter().map(|&v| format!("st.x{v} = 0")));
    let _ = writeln!(s, "def {pred} (st : State) : Prop :=\n  {}\n", cl.join(" ∧ "));
    if prefix_steps > 0 {
        let _ = writeln!(
            s,
            "theorem {init_thm} : {pred} (runSteps lockStep initState) := by\n\
               unfold {pred}\n\
               decide\n"
        );
    } else {
        let _ = writeln!(
            s,
            "theorem {init_thm} : {pred} initState := by\n\
               simp only [{pred}, initState]\n\
               {}\n",
            and_omega(cl.len())
        );
    }
    emit_step_inv_lemmas(s, root_steps, &can_pos, pred, pfx, cl.len());
    let pass_chain = root_steps.iter().fold("h".to_string(), |acc, stp| {
        format!("{pfx}_{} _ ({acc})", step_fn_name(stp))
    });
    let _ = writeln!(
        s,
        "theorem {pfx}_stepPass (st : State) (h : {pred} st) : {pred} (stepPass st) := by\n\
           unfold stepPass\n\
           exact {pass_chain}\n"
    );
    emit_runsteps_ind(s, pfx, pred);
    let _ = writeln!(
        s,
        "theorem {pfx}_implies_pos (st : State) (h : {pred} st) : st.x{sv} > 0 := by\n\
           simp only [{pred}] at h; omega\n"
    );
    if prefix_steps == 0 {
        let _ = writeln!(
            s,
            "theorem never_zero (t : Nat) : (runSteps t initState).x{sv} > 0 :=\n\
               {pfx}_implies_pos _ ({pfx}_runSteps t initState {init_thm})"
        );
    } else {
        let _ = writeln!(
            s,
            "theorem never_zero (t : Nat) : (runSteps t initState).x{sv} > 0 := by\n\
               by_cases h : t < lockStep\n\
               · exact prefix_pos t h\n\
               · have ht : t = lockStep + (t - lockStep) := by omega\n\
                 rw [ht, runSteps_add]\n\
                 exact {pfx}_implies_pos _ ({pfx}_runSteps (t - lockStep) (runSteps lockStep initState) {init_thm})"
        );
    }
}

fn emit_hier_periodic_orbit(
    s: &mut String,
    region: &RegionIr,
    initial: &[Nat],
    sv: usize,
    po: &PeriodicOrbitCert,
) {
    let (pfx, per) = (po.prefix_steps, po.period);
    let anchor_ref = if pfx == 0 {
        let _ = writeln!(s, "def orbitPeriod : Nat := {per}\n");
        emit_prefix_pos_defs(s, sv);
        "initState"
    } else {
        let anchor = step_region_n(region, initial, pfx);
        let flds: Vec<String> = (0..region.width)
            .map(|v| format!("x{v} := {}", anchor[v].to_decimal_string()))
            .collect();
        let _ = writeln!(
            s,
            "def prefixSteps : Nat := {pfx}\n\
             def orbitPeriod : Nat := {per}\n\
             def anchorState : State := {{ {} }}\n",
            flds.join(", ")
        );
        emit_prefix_pos(s, sv, "prefixSteps");
        let _ = writeln!(
            s,
            "theorem anchor_eq : runSteps prefixSteps initState = anchorState := by\n  decide\n"
        );
        "anchorState"
    };
    let _ = writeln!(
        s,
        "theorem anchor_cycle : runSteps orbitPeriod {anchor_ref} = {anchor_ref} := by\n  decide\n\n\
         theorem anchor_iter (q : Nat) : runSteps (orbitPeriod * q) {anchor_ref} = {anchor_ref} := by\n\
           induction q with\n\
           | zero =>\n\
             rw [Nat.mul_zero]; rfl\n\
           | succ m ih =>\n\
             rw [Nat.mul_succ, Nat.add_comm, runSteps_add, anchor_cycle]\n\
             exact ih\n\n\
         theorem cycle_pos (r : Nat) (hr : r < orbitPeriod) : (runSteps r {anchor_ref}).x{sv} > 0 :=\n\
           checkPrefixPos_sound orbitPeriod {anchor_ref} (by decide) r hr\n\n\
         theorem tail_pos (d : Nat) : (runSteps d {anchor_ref}).x{sv} > 0 := by\n\
           have hpos : 0 < orbitPeriod := by unfold orbitPeriod; omega\n\
           have hdiv : d = orbitPeriod * (d / orbitPeriod) + d % orbitPeriod := (Nat.div_add_mod d orbitPeriod).symm\n\
           rw [hdiv, runSteps_add, anchor_iter]\n\
           exact cycle_pos (d % orbitPeriod) (Nat.mod_lt d hpos)\n"
    );
    if pfx == 0 {
        let _ = writeln!(
            s,
            "theorem never_zero (t : Nat) : (runSteps t initState).x{sv} > 0 :=\n  tail_pos t"
        );
    } else {
        let _ = writeln!(
            s,
            "theorem never_zero (t : Nat) : (runSteps t initState).x{sv} > 0 := by\n\
               by_cases h : t < prefixSteps\n\
               · exact prefix_pos t h\n\
               · have ht : t = prefixSteps + (t - prefixSteps) := by omega\n\
                 rw [ht, runSteps_add, anchor_eq]\n\
                 exact tail_pos (t - prefixSteps)"
        );
    }
}

/// Export a self-contained, zero-`axiom`, zero-`sorry`, zero-Mathlib Lean 4 core proof module
/// for ANY `RegionIr` (flat L0/D0 or hierarchical `depth >= 1` `CALL` region).
#[must_use]
pub fn export_lean4_region_theorem(
    region: &RegionIr,
    initial: &[Nat],
    cert: &ProofCertificate,
) -> String {
    if let Some(ops) = region.flat_ops() {
        return super::export_lean4_theorem(ops, region.width, initial, cert);
    }
    let mut s = String::with_capacity(4096);
    let pid_label = cert.pid.as_deref().unwrap_or("custom");
    let sv = cert.stop_var;
    let _ = writeln!(
        s,
        "-- Auto-generated by Blind-A4 Hierarchical Lean 4 Core Proof Compiler (zero-float, zero-Mathlib)\n\
         -- PID: {pid_label} | width: {} | depth: {} | stop_var: {sv} | cert: {:?}\n\
         namespace BlindA4Cert\n\n\
         structure State where",
        region.width, region.depth, cert.axiom
    );
    for v in 0..region.width {
        let _ = writeln!(s, "  x{v} : Nat");
    }
    let init_f: Vec<String> = (0..region.width)
        .map(|v| {
            format!(
                "x{v} := {}",
                initial
                    .get(v)
                    .map_or_else(|| "0".into(), Nat::to_decimal_string)
            )
        })
        .collect();
    let _ = writeln!(
        s,
        "  deriving DecidableEq, Repr\n\ndef initState : State := {{ {} }}\n",
        init_f.join(", ")
    );

    let id_map: Vec<u32> = (0..region.width as u32).collect();
    let mut comp = CompilerState {
        next_op: 0,
        next_call: 0,
    };
    let root_steps = comp.compile_region(region, &id_map);
    emit_step_defs(&mut s, region.width, &root_steps);

    let pass_expr = compose_steps(&root_steps, "st");
    let _ = writeln!(
        s,
        "\ndef stepPass (st : State) : State := {pass_expr}\n\n\
         def runSteps : Nat -> State -> State\n\
           | 0, st => st\n\
           | n + 1, st => runSteps n (stepPass st)\n\n\
         theorem runSteps_succ (n : Nat) (st : State) :\n\
             runSteps (n + 1) st = stepPass (runSteps n st) := by\n\
           induction n generalizing st with\n\
           | zero => rfl\n\
           | succ k ih => exact ih (stepPass st)\n\n\
         theorem runSteps_add (a b : Nat) (st : State) :\n\
             runSteps (a + b) st = runSteps b (runSteps a st) := by\n\
           induction a generalizing st with\n\
           | zero =>\n\
             have h : 0 + b = b := by omega\n\
             rw [h]; rfl\n\
           | succ k ih =>\n\
             have h : k + 1 + b = (k + b) + 1 := by omega\n\
             rw [h]; exact ih (stepPass st)\n"
    );

    match &cert.axiom {
        ProofAxiom::NoReachableConsumer => {
            emit_hier_support(&mut s, region, &root_steps, initial, sv, 0);
        }
        ProofAxiom::RecurrentGuardLock { prefix_steps } => {
            emit_hier_support(&mut s, region, &root_steps, initial, sv, *prefix_steps);
        }
        ProofAxiom::PeriodicOrbit(po) => {
            emit_hier_periodic_orbit(&mut s, region, initial, sv, po);
        }
        _ => {}
    }

    let _ = writeln!(s, "\nend BlindA4Cert");
    s
}
