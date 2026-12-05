# `pid-tree-v1` Specification (Immutable)

`FORMAT_ID = "pid-tree-v1"`.

This specification defines the exact bijection between positive integers $\mathbb{N}^+$ and nonempty Blind syntax trees. **It is sacred and immutable**: optimizing implementations must preserve this numbering bit-for-bit.

---

## 1. Instruction Shapes and Limits

A program (and every `CALL` body) contains at least one instruction.

### Ordinary instructions (18 shapes)
An ordinary instruction is `(sources, guards, targets)` with sizes:
- `sources`: 1 or 2 variables (`s in {1, 2}`)
- `guards`: 0, 1, or 2 variables (`c in {0, 1, 2}`)
- `targets`: 0, 1, or 2 variables (`a in {0, 1, 2}`)

All variables within a single instruction's three roles are pairwise distinct.
Shape ordering is fixed:
```text
[(s, c, a) for a in 0..3 for c in 0..3 for s in (1, 2)]
```
Indices `0..17` correspond to these 18 ordinary shapes; `s == 2` (odd indices) are **deltas**.

### `CALL` instructions (4 shapes)
Indices `18..21` correspond to the 4 `CALL` header shapes `(timer, guard, counter)`:
```text
[(1, 0, 0), (1, 1, 0), (1, 0, 1), (1, 1, 1)]
```
Header variables are pairwise distinct. For all descendants inside the `CALL` body, ancestor `timer` and `counter` variables are **blocked** (inaccessible in any role), while ancestor `guard` variables remain accessible.

### Sublanguage `Limits`
A `Limits(max_depth, max_deltas, max_variables, max_children)` restricts the alphabet:
- `max_depth = 0` is `L0`; `max_depth = 1` is `L1`.
- `max_deltas = 0` is `D0`.
- `max_children = 1` is `H1`.
- `max_variables >= 1` (optional); all others `>= 0` (optional).
- `None` for all bounds is the **canonical unlimited space**.

Impossible instruction shapes are removed before consuming a digit, keeping relative order:
- Ordinary shape `(s, c, a)` requires `s + c + a <= capacity`, where `capacity = max_variables - blocked.len()`, and `deltas_used < max_deltas` if `s == 2`.
- `CALL` shape `(1, c, a)` requires `capacity >= 2 + a` (header + at least 1 accessible body variable), `depth < max_depth`, and `children_used < max_children`. (`CALL` does not consume delta budget.)

---

## 2. Cursor Consumption and Closing Rules

1. Start with `n = PID >= 1`. **Do not subtract 1 before the loop.**
2. At root, continue while `n > 0`: `n, choice = divmod(n - 1, K)`.
3. Inside a child body:
   - **First instruction of a child body** is mandatory and excludes `RETURN`: `n, choice = divmod(n, K)` (even when `n == 0`, selecting index `0`, the minimal ordinary instruction).
   - **Continuation inside a child body** continues while `n > 0`, includes `RETURN` as the **last** option (`K = alphabet.len() + 1`), and selects `n, choice = divmod(n - 1, K)`.
4. When `RETURN` is chosen (`choice == alphabet.len()`):
   - Pop one call frame (unblock its `timer` and `counter`), then execute **`n += 1` once per explicit `RETURN`**.
5. When `n == 0` after finishing an ordinary instruction or the last instruction of a child body, **all remaining open call levels close implicitly** with no `+1` and no extra instructions.

### Why closing is unique
With continuation radix $R = |\Sigma| + 1$:
$$n_{\text{prev}} = 1 + (R - 1) + R \cdot q = R \cdot (q + 1) \implies n_{\text{parent}} = q + 1 \ge 1.$$
An explicit `RETURN` therefore maps $n \mapsto n / R \ge 1$, forcing a positive continuation (another `RETURN` or an instruction). Exhaustion (`n == 0`) uniquely encodes closing the trailing branch.

---

## 3. Canonical Variable Selection

Variables are introduced globally by first appearance in order `sources -> guards -> targets`.
Within each role of size `r`, with `t` eligible unblocked existing variables and `available = t`, `fresh_budget = V - total_vars`:
- Without `max_variables`: choose existing variables in strictly ascending order; at each step `cursor, choice = divmod(cursor, available - start + 1)`. `choice == 0` assigns fresh variables `total, total + 1, ...` to all remaining positions in that role.
- With `max_variables = V`:
  - `can_fresh = (V - total) >= remaining`
  - `eligible_old = available - start - max(0, remaining - 1 - (V - total))`
  - `radix = eligible_old + can_fresh`
  - If `can_fresh` and `choice == 0`, fill remaining positions with fresh variables; else pick existing variable `start + choice - can_fresh`.

---

## 4. Reference Test Vectors (Unlimited Canonical Space)

Let `r(i) = ((i,), (), ())` and `C(i, body) = Call(r(i), body)`:

| PID | Canonical Tree |
|---:|---|
| `1` | `(r(0),)` |
| `19` | `(C(0, (r(1),)),)` |
| `415` | `(C(0, (C(1, (r(2),)),)),)` |
| `11151` | `(C(0, (r(1),)), r(2))` |
| `245319` | `(C(0, (C(1, (r(2),)), r(3))),)` |
| `5633207` | `(C(0, (C(1, (r(2),)),)), r(3))` |

- `translate(343, source=Limits(max_depth=0), target=None) == 507`
- `translate(507, source=None, target=Limits(max_depth=0)) == 343`
- Under `Limits(max_variables=1)`, PID `n` decodes to `n` repetitions of `r(0)`. `max_instructions` bounds materialization in $O(1)$ for `V1`.
