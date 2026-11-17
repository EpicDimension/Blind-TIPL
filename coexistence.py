"""Structural rank-four support exclusions for a finite original prefix.

Only a failed component classifier should call this module.  Its result is a
recipe, not a replacement valid for arbitrary inputs: execute ``steps`` full
original passes before entering ``select(program)``.  Scratch exclusions are
discarded.  Numeric matrices and trajectories never enter this calculation.
"""
from dataclasses import dataclass
from operator import index

FORMAT = 1
_RANK = 4


def _natural(value):
    if isinstance(value, bool):
        raise ValueError('expected a nonnegative integer')
    value = index(value)
    if value < 0:
        raise ValueError('expected a nonnegative integer')
    return value


def _checked(program):
    program = tuple(program)
    for row in program:
        if (len(row) != 3 or len(row[0]) not in (1, 2) or
                len(row[1]) > 2 or len(row[2]) > 2):
            raise ValueError('expected L0 instructions')
        flat = tuple(v for role in row for v in role)
        if any(_natural(v) != v for v in flat) or len(set(flat)) != len(flat):
            raise ValueError('instruction roles must be disjoint natural indices')
    return program


@dataclass(frozen=True, slots=True)
class Prefix:
    steps: int
    keep: int

    def prunes(self, count):
        return self.keep != (1 << count)-1

    def select(self, program):
        return tuple(row for pc, row in enumerate(program) if self.keep >> pc & 1)

    def snapshot(self):
        return FORMAT, self.steps, self.keep


def _minimal(values):
    if type(values) is list and len(values) < 2:
        return tuple(values) if not values or values[0].bit_count() <= _RANK else ()
    result, shorter, rank = [], (), -1
    for value in sorted(set(values), key=lambda v: (v.bit_count(), v)):
        count = value.bit_count()
        if count > _RANK:
            break
        if count != rank:
            rank, shorter = count, tuple(result)
        for old in shorter:
            if value & old == old:
                break
        else:
            result.append(value)
    return tuple(result)


def _small_row(state, row):
    zeros, facts = state
    source, guard, target = row
    required, written = source | guard, source | target
    if zeros & required or any(required & bad == bad for bad in facts):
        return state
    following = zeros & ~target
    if not guard and source & (source-1) == 0:
        following |= source
    unchanged, inactive, active = [], [], []
    for bad in facts:
        stable = not bad & written
        if stable:
            unchanged.append(bad)
        elif not bad & following:
            inactive.append(bad)
        if not bad & target:
            reduced = bad & ~required
            if not reduced & following and not (stable and reduced == bad):
                active.append(reduced)
    bits = target & zeros
    while bits:
        bit = bits & -bits
        bits ^= bit
        inactive.append(bit)
    if not required & following:
        inactive.append(required)
    if not source & following:
        active.append(source)
    inactive, active = _minimal(inactive), _minimal(active)
    if len(active) > 16 and any(a.bit_count() == _RANK for a in inactive):
        indexed = set(active)
        for left in inactive:
            if left.bit_count() == _RANK:
                subset = left
                while subset and subset not in indexed:
                    subset = (subset-1) & left
                if subset or 0 in indexed:
                    unchanged.append(left)
            else:
                unchanged.extend(left | right for right in active
                                 if (left | right).bit_count() <= _RANK)
    else:
        unchanged.extend(a | b for a in inactive for b in active
                         if (a | b).bit_count() <= _RANK)
    return following, _minimal(unchanged)


def _subset(left, right):
    """Sorted clauses contain at most four *references* to variable indices."""
    return all(v in right for v in left)


def _compact_minimal(values):
    result, start, rank = [], 0, -1
    for value in sorted(set(values), key=lambda v: (len(v), v)):
        if len(value) > _RANK:
            continue
        if len(value) != rank:
            rank, start = len(value), len(result)
        if not any(_subset(old, value) for old in result[:start]):
            result.append(value)
    return tuple(result)


def _compact_row(state, row):
    zeros, facts = state
    source, guard, target = row
    required = tuple(sorted(source+guard))
    if any(zeros >> v & 1 for v in required) or any(_subset(f, required) for f in facts):
        return state
    following = zeros
    for v in target:
        following &= ~(1 << v)
    if not guard and len(source) == 1:
        following |= 1 << source[0]
    written = source+target
    unchanged, inactive, active = [], [], []
    for bad in facts:
        stable = not any(v in written for v in bad)
        if stable:
            unchanged.append(bad)
        elif not any(following >> v & 1 for v in bad):
            inactive.append(bad)
        if not any(v in target for v in bad):
            reduced = tuple(v for v in bad if v not in required)
            if not any(following >> v & 1 for v in reduced) and not (stable and reduced == bad):
                active.append(reduced)
    inactive.extend((v,) for v in target if zeros >> v & 1)
    if not any(following >> v & 1 for v in required):
        inactive.append(required)
    if not any(following >> v & 1 for v in source):
        active.append(source)
    inactive, active = _compact_minimal(inactive), _compact_minimal(active)
    indexed = set(active) if len(active) > 16 else None
    for left in inactive:
        if indexed is not None and len(left) == _RANK:
            if any(tuple(v for i, v in enumerate(left) if bits >> i & 1) in indexed
                   for bits in range(1 << _RANK)):
                unchanged.append(left)
        else:
            for right in active:
                value = tuple(sorted(set(left+right)))
                if len(value) <= _RANK:
                    unchanged.append(value)
    return following, _compact_minimal(unchanged)


def _cook_rows(rows, small):
    transfer = _small_row if small else _compact_row
    state, steps = (0, ()), 0
    while True:
        following = state
        for row in rows:
            following = transfer(following, row)
        if following == state:
            break
        state, steps = following, steps+1
    keep = 0
    for pc, row in enumerate(rows):
        if small:
            required = row[0] | row[1]
            permitted = not state[0] & required and not any(required & f == f for f in state[1])
        else:
            required = row[0]+row[1]
            permitted = not any(state[0] >> v & 1 for v in required) and not any(_subset(f, required) for f in state[1])
        if permitted:
            keep |= 1 << pc
        state = transfer(state, row)
    return Prefix(steps, keep)


def cook(program):
    """Return the deterministic rank-four prefix recipe for L0 ``program``.

    Variable indices are locally compressed; large indices do not allocate
    correspondingly large bitmasks.  For more than 128 distinct variables the
    relational clauses use sorted tuples of at most four compact indices.
    There is no family, clause-count or variable-count admission threshold.
    """
    program = _checked(program)
    variables = sorted({v for row in program for role in row for v in role})
    mapping = {v: i for i, v in enumerate(variables)}
    rows = tuple(tuple(tuple(sorted(mapping[v] for v in role)) for role in row)
                 for row in program)
    small = len(variables) <= 128
    if small:
        rows = tuple(tuple(sum(1 << v for v in role) for role in row) for row in rows)
    return _cook_rows(rows, small)


def recognize(program):
    """A pending-only classifier helper; None means no instruction was removed."""
    program = tuple(program)
    result = cook(program)
    return result if result.prunes(len(program)) else None


def _recognize_word(program, width):
    """Use the validated dense indices of an internal L0 word."""
    if width > 128:
        return recognize(program)
    rows = []
    for row in program:
        masks = []
        for role in row:
            if len(role) == 2:
                masks.append((1 << role[0]) | (1 << role[1]))
            else:
                masks.append(1 << role[0] if role else 0)
        rows.append(tuple(masks))
    result = _cook_rows(rows, True)
    return result if result.prunes(len(rows)) else None


def restore(program, snapshot):
    """Validate structural knowledge, without rebuilding numeric caches."""
    if (not isinstance(snapshot, tuple) or len(snapshot) != 3 or
            snapshot[0] != FORMAT or type(snapshot[0]) is not int):
        raise ValueError('unsupported coexistence recipe')
    expected = Prefix(_natural(snapshot[1]), _natural(snapshot[2]))
    if cook(program) != expected:
        raise ValueError('coexistence certificate differs from original program')
    return expected
