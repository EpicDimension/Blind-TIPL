use smallvec::SmallVec;

pub const FORMAT_ID: &str = "pid-tree-v1";
pub const DEFAULT_MAX_INSTRUCTIONS: usize = 100_000;

/// 18 ordinary shapes: [(s, c, a) for a in 0..3 for c in 0..3 for s in (1, 2)].
pub const ORDINARY_SHAPES: [(u8, u8, u8); 18] = [
    (1, 0, 0),
    (2, 0, 0),
    (1, 1, 0),
    (2, 1, 0),
    (1, 2, 0),
    (2, 2, 0),
    (1, 0, 1),
    (2, 0, 1),
    (1, 1, 1),
    (2, 1, 1),
    (1, 2, 1),
    (2, 2, 1),
    (1, 0, 2),
    (2, 0, 2),
    (1, 1, 2),
    (2, 1, 2),
    (1, 2, 2),
    (2, 2, 2),
];

/// 4 CALL header shapes: (timer, guard_opt, counter_opt).
pub const CALL_SHAPES: [(u8, u8, u8); 4] = [(1, 0, 0), (1, 1, 0), (1, 0, 1), (1, 1, 1)];

pub type Alphabet = SmallVec<[u8; 22]>;

#[inline]
#[must_use]
pub fn shape_of(sid: u8) -> (u8, u8, u8) {
    if sid < 18 {
        ORDINARY_SHAPES[sid as usize]
    } else {
        CALL_SHAPES[(sid - 18) as usize]
    }
}

#[inline]
#[must_use]
pub fn shape_id(is_call: bool, s: usize, c: usize, a: usize) -> Option<u8> {
    if is_call {
        CALL_SHAPES
            .iter()
            .position(|&(cs, cc, ca)| cs as usize == s && cc as usize == c && ca as usize == a)
            .map(|i| 18 + i as u8)
    } else {
        ORDINARY_SHAPES
            .iter()
            .position(|&(os, oc, oa)| os as usize == s && oc as usize == c && oa as usize == a)
            .map(|i| i as u8)
    }
}

#[must_use]
pub fn build_alphabet(capacity: Option<u64>, allow_deltas: bool, allow_calls: bool) -> Alphabet {
    let mut out = Alphabet::new();
    for (i, &(s, c, a)) in ORDINARY_SHAPES.iter().enumerate() {
        if !allow_deltas && s == 2 {
            continue;
        }
        let needed = (s + c + a) as u64;
        if capacity.is_none_or(|cap| needed <= cap) {
            out.push(i as u8);
        }
    }
    if allow_calls {
        for (i, &(_, _, a)) in CALL_SHAPES.iter().enumerate() {
            let needed = (2 + a) as u64;
            if capacity.is_none_or(|cap| cap >= needed) {
                out.push(18 + i as u8);
            }
        }
    }
    out
}
