# `.xd` Textual Language (`XD_LANGUAGE.md`)

The `.xd` language is the human-readable frontend for `pid-tree-v1` (canonical unlimited space).

## 1. Tree Syntax
- Ordinary instruction: `(sources|guards|targets)` with 1–2 sources, 0–2 guards, 0–2 targets; trailing empty roles may be omitted.
  - `(x)` consumes `x`.
  - `(x|g)` consumes `x` if `g > 0`.
  - `(x||y)` transfers `x` to `y`.
  - `(x,y|g|z)` transfers `min(x,y)` from `x` and `y` to `z` if `g > 0`.
- `CALL` instruction: `[timer|guard|counter body...]` with optional guard and counter; trailing empty roles omitted.
- Comments begin with `#` to end of line.
- Identifier alphabet: `0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$abcdefghijklmnopqrstuvwxyz_`. Names are assigned 0-based coordinates by first appearance (`header` before `body`).

## 2. Named Programs & Expressions
```text
program $add(x, y) {
    0=[r]
    (x||r)
    (y||r)
}
```
- Program and global names start with `$` plus at least one alphabet character.
- `0=[...]` declares ordered outputs (must appear before constants if present).
- `<decimal>=[a, b]` initializes constants for variables in the tree.
- Expressions compose calls (`$add($dup(7).1, 9)`), literals, and globals (`$var.1`), lowering to a canonical PID executed for **one root pass** (`T = 1`).
- Scripts support `import "relative/path.xd"` strictly sandboxed to the importing file's directory (no `..`, no symlinks escaping directory, no reserved Windows device names).
