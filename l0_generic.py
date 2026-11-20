"""Total finite-horizon L0 evaluator with bounded shared lazy acceleration.

This route does not change ``Analysis.complete`` or legacy unbounded APIs.
Every jump has an original-PC proof; a budget decline uses the same exact
kernel.  A bounded negative answer is explicitly distinct from NEVER.
"""
from dataclasses import dataclass
from functools import partial
from operator import index
from collections import Counter
from sys import getsizeof

from d0_small_power import (CONSOLE_BITS, _INTEGER_BITS, NumericLimitExceeded,
                            bounded_product, check_state_bits, numeric_budget)
from l0_clocks import dot, identity, matvec, matmul, power_apply
from l0_dynamic import _TRACE_HORIZON, _ray_pivot, _ray_scale
from l0_words import Ledger, Limits, Store, validate

_CORE_BOUND_THRESHOLD = 1 << 4095
_LINEAR_MIN_REMAINING = 1 << 15
_NEXT_STAGES = 6
_NEXT_MASK = (1 << _NEXT_STAGES)-1
_PHASE_BEFORE_DATE_RECIPE = 1 << 14
_PHASE_PROVED = 4
_PHASE_RETRY = 16
_PHASE_SHORT_CYCLE = 64
_PHASE_EARLY_RETRY = 256
_PHASE_DATE_PROBE_FAILED = 1024
_STOP_PREFIX_TRIED = object()
_EMPTY_STATS = dict(literal_passes=0, jumped_passes=0, regions=0, proofs=0,
                    hits=0, declined=0, cycle_jumps=0)


@dataclass(frozen=True, slots=True)
class Zero:
    status: str
    steps: int
    certificate: object
    stats: dict


@dataclass(frozen=True, slots=True)
class Result:
    values: tuple
    steps: int
    first_zero: object
    status: str
    stats: dict

    @property
    def terminated(self):
        return self.first_zero is not None


def _probe_stats(stats, *, calendar=False):
    """Report a discarded trajectory without crediting accepted passes."""
    found = {key: value for key, value in stats.items()
             if value and (key.startswith('probe_') or
                           calendar and (key.startswith('calendar_') or key in ('hits', 'proofs', 'declined')))}
    for key in ('literal_passes', 'jumped_passes'):
        amount = stats.get(key, 0)
        if amount:
            probe = 'probe_'+key
            found[probe] = found.get(probe, 0)+amount
    return found


def _merge_stats(first, second, *, retain_zeros=False):
    stats = dict(first)
    for key, count in second.items():
        if count or not retain_zeros:
            stats[key] = stats.get(key, 0)+count
    if retain_zeros:
        return stats
    return {key: count for key, count in stats.items() if count > 0}


def _natural(value, name):
    if type(value) is int:
        if value < 0:
            raise ValueError(name+' must be a natural integer')
        return value
    if isinstance(value, bool) or type(value).__name__ in ('bool_', 'bool'):
        raise ValueError(name+' must be a natural integer')
    try:
        value = index(value)
    except TypeError as exc:
        raise ValueError(name+' must be a natural integer') from exc
    if value < 0:
        raise ValueError(name+' must be a natural integer')
    return value


def one_pass(program, x):
    """Validated tuple kernel; one pass always finishes before STOP is read."""
    acted = False
    limit = _INTEGER_BITS.get()
    for sources, guards, targets in program:
        if guards and (not x[guards[0]] or len(guards) == 2 and not x[guards[1]]):
            continue
        a = sources[0]
        amount = x[a]
        if not amount:
            continue
        if len(sources) == 2:
            b = sources[1]
            other = x[b]
            if other < amount:
                if not other:
                    continue
                x[a] = amount-other
                x[b] = 0
                amount = other
            else:
                x[a] = 0
                x[b] = other-amount
        else:
            x[a] = 0
        acted = True
        if targets:
            x[targets[0]] += amount
            if len(targets) == 2:
                x[targets[1]] += amount
            if limit and (x[targets[0]].bit_length() > limit or
                          len(targets) == 2 and x[targets[1]].bit_length() > limit):
                raise NumericLimitExceeded()
    return acted


def _apply_short(program, values, horizon):
    """A bounded state-only replay of the original tape, without a plan."""
    x = list(values)
    if not one_pass(program, x):
        return values
    checkpoint = list(values)
    power = period = 1
    for at in range(1, horizon):
        if x == checkpoint:
            for _ in range((horizon-at) % period):
                one_pass(program, x)
            break
        if period == power:
            checkpoint = x.copy()
            power <<= 1
            period = 0
        if not one_pass(program, x):
            break
        period += 1
    return tuple(x)


def _advance_exterior(state, checkpoint, outside, repetitions):
    limit = _INTEGER_BITS.get()
    for v in outside:
        gain = state[v]-checkpoint[v]
        state[v] += bounded_product(repetitions, gain, limit)
        if limit and state[v].bit_length() > limit:
            raise NumericLimitExceeded()


def _date_pass(program, state, outside):
    if not _INTEGER_BITS.get():
        return one_pass(program, state)
    # Only positivity of never-consumed destinations can affect a reader.
    # Keep exact consumed values and avoid accumulating unused exterior mass.
    for v in outside:
        state[v] = int(bool(state[v]))
    with numeric_budget(0):
        acted = one_pass(program, state)
    for v in outside:
        state[v] = int(bool(state[v]))
    return acted


def _lower_diagonal(program, width, variables=None):
    """Boolean backward readers proving output[v] >= input[v] for all inputs.

    Columns hold all readers in parallel. Conditional moves take the lower
    envelope of enabled/disabled cases. A delta splits at most its two target
    coefficients between the old bank coefficients; clipping to 0/1 is sound.
    Failure is inconclusive and never changes coverage or bounded execution.
    """
    columns = [1 << variable for variable in range(width)]
    for sources, guards, targets in reversed(program):
        x = columns[targets[0]] if targets else 0
        y = columns[targets[1]] if len(targets) == 2 else 0
        a = sources[0]
        if len(sources) == 1:
            columns[a] = columns[a] & (x | y) if guards else x | y
        else:
            b = sources[1]
            old_a, old_b = columns[a], columns[b]
            two, one, priority_b = x & y, x ^ y, 1 << b
            columns[a] = old_a & (two | one & (~old_b | ~priority_b))
            columns[b] = old_b & (two | one & (~old_a | priority_b))
    variables = range(width) if variables is None else variables
    return sum(1 << variable for variable in variables
               if columns[variable] >> variable & 1)


def _core_states(fuel, weights):
    """Exact existing min(box, simplex), avoiding a proved larger huge bound."""
    from math import comb, factorial
    count = len(weights)
    fact, weighted = factorial(count), 1
    for weight in weights:
        weighted *= weight
        if weighted >= 2*fact:
            break
    # prod(1+a/H) <= 1/(1-sum(a)/H). Both tests below therefore
    # compare the exact bounds without constructing their larger member.
    if 2*weighted <= fact and fuel >= count*(count+1):
        return comb(fuel+count, count)
    states = 1
    for weight in weights:
        states *= fuel//weight+1
    if weighted >= 2*fact and fuel >= 2*sum(weights):
        return states
    return min(states, comb(fuel+count, count))


def _slice_key(sliced, values):
    core, exterior, _ = sliced
    # BIG is positive outside, but never an exact numerical core coordinate.
    mask = 0
    for v in reversed(exterior):
        mask = mask << 1 | (values[v] != 0)
    return tuple(map(values.__getitem__, core)), mask


def _slice_date(program, values, stop, sliced, kind):
    """Finite quotient under a verified potential positive on the slice."""
    coremask = sliced[2]
    x = [value if coremask >> i & 1 else int(value != 0) for i, value in enumerate(values)]
    checkpoint = x.copy()
    at, period, power = 0, 0, 1
    while True:
        for sources, guards, targets in program:
            if guards and (not x[guards[0]] or len(guards) == 2 and not x[guards[1]]):
                continue
            amount = x[sources[0]]
            if len(sources) == 2:
                amount = min(amount, x[sources[1]])
            if not amount:
                continue
            for source in sources:
                x[source] -= amount
            for target in targets:
                if coremask >> target & 1:
                    x[target] += amount
                else:
                    x[target] = 1
        at += 1
        if not x[stop]:
            return Zero('FOUND', at, kind, {'literal_passes': at})
        if x == checkpoint:
            return Zero('NEVER', at, kind, {'literal_passes': at, 'slice_proofs': 1})
        period += 1
        if period == power:
            checkpoint, period, power = x.copy(), 0, power*2


def _bounded_affine_power(matrix, count, values, cap=CONSOLE_BITS):
    """Try an exact power within the caller's materialization allowance."""
    def fits(row):
        return all(v.bit_length() <= cap for v in row)

    if not fits(values):
        return None
    if not count:
        return values
    if not all(map(fits, matrix)):
        return None
    following = matvec(matrix, values)
    if not fits(following):
        return None
    difference = tuple(b-a for a, b in zip(values, following))
    if not any(difference):
        return values
    if matvec(matrix, difference) == difference:
        # Fixed increment on this orbit, even when an unused source makes a
        # generic duplication bound exponential in T.
        if count.bit_length()+max(v.bit_length() for v in difference)-1 > cap:
            return None
        result = tuple(a+count*b for a, b in zip(values, difference))
        return result if fits(result) else None
    while count:
        if count & 1:
            values = matvec(matrix, values)
            if not fits(values):
                return None
        count >>= 1
        if count:
            matrix = matmul(matrix, matrix)
            if not all(map(fits, matrix)):
                return None
    return values


def _clipped_positive_power(matrix, count, values, cap):
    """Use None as an overflow value in the nonnegative semiring."""
    def clipped(value):
        return value if value.bit_length() <= cap else None

    def product(row, columns):
        total = 0
        for a, b in zip(row, columns):
            if a == 0 or b == 0:
                continue
            if a is None or b is None or a.bit_length()+b.bit_length()-1 > cap:
                return None
            total += a*b
            if total.bit_length() > cap:
                return None
        return total

    matrix = tuple(tuple(map(clipped, row)) for row in matrix)
    values = tuple(map(clipped, values))
    while count:
        if count & 1:
            values = tuple(product(row, values) for row in matrix)
        count >>= 1
        if count:
            columns = tuple(zip(*matrix))
            squared = tuple(tuple(product(row, column) for column in columns) for row in matrix)
            if squared == matrix:
                return tuple(product(row, values) for row in matrix)
            matrix = squared
    return values


def _replay_cap():
    return _INTEGER_BITS.get() or CONSOLE_BITS


def _replay_slice(program, values, period, repetitions, limits, sliced):
    """The repeated exact slice proves the same original-PC policies forever."""
    width = len(values)
    if (width > 16 or width**2 > limits.cells or
            period*width**2*(width+len(program)) > limits.work):
        return None
    from l0_words import compile_leaf
    matrix, current = identity(width), values
    try:
        for _ in range(period):
            leaf = compile_leaf(program, width, values=current, limits=limits)
            matrix = matmul(leaf.matrix, matrix)
            if any(abs(v).bit_length() > limits.coefficient_bits for row in matrix for v in row):
                return None
            current = matvec(leaf.matrix, current)
    except OverflowError:
        return None
    core, exterior, _ = sliced
    active = tuple(v for v in exterior if values[v])
    # The core is fixed at block boundaries. Its contribution is a constant;
    # zero exterior coordinates stay zero there. The remaining D0 operator
    # is nonnegative and every input is positive, so unexcited signed core
    # modes cannot inflate the temporary powers.
    affine = tuple(tuple(matrix[i][j] for j in active)+
                   (sum(matrix[i][j]*values[j] for j in core),) for i in active)
    if any(value < 0 for row in affine for value in row):
        return None
    out = list(values)
    transformed = _bounded_affine_power((*affine, (0,)*len(active)+(1,)), repetitions,
                                         tuple(values[v] for v in active)+(1,),
                                         _replay_cap())
    if transformed is None:
        return None
    for v, value in zip(active, transformed):
        out[v] = value
    return out


class _GuardBranches:
    __slots__ = ('variables', 'cuts', 'plans', 'bytes', 'budget')

    @classmethod
    def find(cls, program):
        written = {v for sources, _, targets in program for v in sources+targets}
        flags, cuts = {}, {}
        for pc, (_, guards, _) in enumerate(program):
            fixed = tuple(v for v in guards if v not in written)
            if fixed:
                cuts[pc] = tuple(v for v in guards if v in written)
                for v in fixed:
                    flags[v] = flags.get(v, 0) | 1 << pc
        if not flags:
            return None
        return cls(tuple(sorted(flags.items())), cuts)

    def __init__(self, variables, cuts):
        self.variables, self.cuts = variables, cuts
        self.plans = {}
        self.bytes = _retained_size(self)

    def reserve(self, parent, size):
        if (self.bytes+size > parent.limits.bytes or len(self.plans) >= parent.limits.nodes or
                not self.budget.reserve(1, size)):
            return False
        self.bytes += size
        parent._record(size, persisted=False)
        return True

    def get(self, parent, values, cook):
        disabled = 0
        for v, cuts in self.variables:
            if not values[v]:
                disabled |= cuts
        known = self.plans.get(disabled)
        if known is not None:
            return known
        if not cook:
            return None
        if not self.reserve(parent, 64+getsizeof(disabled)):
            return None
        self.plans[disabled] = refused = (0, None)
        plan_size = 368+16*len(parent.program)
        if self.bytes+plan_size > parent.limits.bytes:
            return refused
        ledger = self.budget
        budget = ledger.stage()
        if not budget.reserve(1, plan_size):
            return refused
        reduced = tuple((row[0], self.cuts[pc], row[2]) if pc in self.cuts else row
                        for pc, row in enumerate(parent.program) if not disabled >> pc & 1)
        child = GenericPlan(reduced, parent.width, pool=parent.pool, ledger=budget, limits=parent.limits)
        child._guards = False
        if not any(len(sources) == 2 for sources, _, _ in reduced):
            kind = 1
        else:
            control = child._control_attempt(share_history=True)
            if child.prepare_linear(_control=control) or child.prepare_extended(kind=2, _control=control):
                kind = 1
            elif kind := child.prepare_next(_control=control):
                kind = 3 if kind == 3 else 1
            elif child.prepare_extended(kind=3, _control=control):
                kind = 3
            elif kind := child.prepare_composed_face(_control=control):
                kind = 3 if kind == 3 else 1
        if not kind:
            return refused
        added = budget.bytes-ledger.bytes
        added += ledger.commit_stage(budget)
        child._ledger = ledger
        parent._record(added, persisted=False)
        child._word, child._runtime_only = parent._word, True
        self.bytes += plan_size
        known = kind, child
        self.plans[disabled] = known
        return known


class GenericPlan:
    dynamic = True

    __slots__ = ('program', 'width', 'pool', 'limits', '_store', 'consumed',
                 'outside', '_flags', '_certificate', '_classified',
                 'calls', 'literal_passes', 'jumped_passes', '_calendar', '_ledger', '_flat', '_slice',
                 '_linear', '_linear_tried', '_phase', '_phase_tried',
                 '_quadratic', '_geometric', '_extended_tried', '_next', '_next_tried', '_phase_seen', '_ray_hint',
                 '_word', '_guards', '_runtime_only', '_face', '_four', '_late',
                 '_long_state', '_date_sampled', '_date_prefer', '_emission_date', '_stop_prefix',
                 '_prepared_sizes')

    def __init__(self, program, width, *, pool=None, ledger=None, limits=None):
        self._init(validate(program, width), width, pool, ledger, limits)

    @classmethod
    def _from_word(cls, word, ledger):
        plan = cls.__new__(cls)
        plan._init(word.program, word.width, word.pool, ledger, None)
        plan.bind_word(word)
        return plan

    def _init(self, program, width, pool, ledger, limits):
        self.program = program
        self.width, self.pool = width, pool
        self.limits = limits or Limits()
        self._store = None
        self._ledger, self._calendar = ledger, None
        self._flat = self._linear = None
        self._prepared_sizes = None
        self._linear_tried = 0
        self._phase = self._quadratic = self._geometric = None
        self._phase_tried = self._extended_tried = 0
        self._next, self._next_tried = None, 0
        self._phase_seen = 0
        self._ray_hint = None
        self._long_state = self._date_sampled = self._date_prefer = 0
        self._emission_date = None
        self._stop_prefix = None
        self._word = None
        self._guards = None
        self._runtime_only = False
        self._face = self._four = None
        self._late = None
        self._slice = None
        self.consumed = tuple(sorted({v for sources, _, _ in self.program for v in sources}))
        selected = set(self.consumed)
        self.outside = tuple(sorted({v for _, _, targets in self.program for v in targets}-selected))
        self._flags = tuple(sorted({v for _, guards, _ in self.program for v in guards}-selected))
        self._certificate = None
        # bit0: classified; bit1: lower readers ready; bits2+: proved readers.
        # Ordinary/small queries keep the original singleton bool. Huge global
        # queries allocate only one integer, not a slot or per-input cache.
        self._classified = False
        self.calls = self.literal_passes = self.jumped_passes = 0

    @property
    def store(self):
        if self._store is None:
            self._store = Store(self.program, self.width, self.limits, self._ledger)
            if self._word is not None:
                self._store.changed = self._record
                self._record(512, persisted=False)
        return self._store

    def bind_word(self, word):
        self._word = word
        for cache in (self._store, self._calendar, self._flat):
            if cache:
                cache.changed = self._record

    def _record(self, size=0, *, persisted=True):
        if self._word is not None and (journal := self.pool._journal) is not None:
            journal.generic(self._word, size, persisted=persisted and not self._runtime_only)

    def _remember_prepared_size(self, slot, value, size):
        # These calendars finish cooking before admission and query methods
        # retain no new nodes. Mutable FlatPlan/date caches use the graph walk.
        try:
            if self._prepared_sizes is None:
                self._prepared_sizes = {slot: (value, size)}
            else:
                self._prepared_sizes[slot] = value, size
        except MemoryError:
            # The proof is already admitted. Keep its persistence record and
            # measure the graph on demand if this optional cache cannot grow.
            if self._prepared_sizes is not None:
                self._prepared_sizes.pop(slot, None)

    def _prepared_size(self, slot, value):
        sizes = self._prepared_sizes
        known = None if sizes is None else sizes.get(slot)
        if known is not None:
            if known[0] is value:
                return known[1]
            # A replacement outside the cooking path has no accounting proof.
            del sizes[slot]
        return _retained_size(value, (self.program,))

    def _prepared_accounting_bytes(self):
        sizes = self._prepared_sizes
        if sizes is None:
            return 0
        for slot in tuple(sizes):
            if getattr(self, slot) is not sizes[slot][0]:
                del sizes[slot]
        # Calendar graphs are already counted in cache_bytes. Charge only
        # this bounded dictionary, its keys, records and measured integers.
        return getsizeof(sizes) + sum(getsizeof(slot) + getsizeof(record) + getsizeof(record[1])
                                      for slot, record in sizes.items())

    def _guard_branch(self, values, cook=True):
        known = self._guards
        if known is None and cook:
            limits = self.limits
            if (not limits.nodes or not limits.bytes or not limits.cells or not limits.work or
                    not any(len(sources) == 2 for sources, _, _ in self.program)):
                self._guards = False
                return None
            known = _GuardBranches.find(self.program)
            if known is None or known.bytes > limits.bytes:
                self._guards = False
                return None
            known.budget = self._ledger if self._ledger is not None else Ledger(limits.nodes, limits.bytes)
            if not known.budget.reserve(1, known.bytes):
                self._guards = False
                return None
            self._guards = known
            self._record(known.bytes, persisted=False)
        return known.get(self, values, cook) if known else None

    def prepare_guards(self, values):
        """Cook only the selected immutable-guard branch under the shared budget."""
        values, _, _ = self._input(values, 0, None)
        branch = self._guard_branch(values)
        return branch[0] if branch is not None else 0

    def _guard_date(self, child, values, horizon, stop):
        recipe = child._linear or child._quadratic or child._geometric or child._next or child._face
        result = (recipe.run_bounded(values, horizon, stop, _prove_never=True) if recipe else
                  child.run_bounded(values, horizon, stop))
        if result is None or result.status != 'UP_TO' or result.stats.get('future_stop'):
            return result
        # A closed calendar may answer only through T even if a cheap
        # original-pass repetition proves that this STOP is never reached.
        x, seen = list(values), {child._key(values)}
        try_dynamic = horizon <= 257 and child._phase_admitted(horizon)
        first = None
        for at in range(1, min(horizon, 4)+1):
            one_pass(child.program, x)
            key = child._key(x)
            if key in seen:
                stats = _merge_stats(result.stats, {'literal_passes': at})
                return Zero('NEVER', result.steps, 'core-cycle', stats)
            seen.add(key)
            if at == 1 and try_dynamic:
                first = tuple(x)
        if first is not None:
            from l0_dynamic import DynamicLimits, advance

            layout = child.consumed, child.outside, child._flags
            proof = advance(child.program, first, horizon-1, stop, date_only=True, layout=layout,
                            idle=10, max_period=4, max_degree=3,
                            limits=DynamicLimits(work=min(child.limits.work, 2048)))
            if proof.complete and proof.status == 'NEVER':
                stats = _merge_stats(result.stats, {'literal_passes': 4+proof.stats['literal_passes']})
                return Zero('NEVER', result.steps, 'dynamic-policy', stats)
        return result

    def _guard_run(self, values, horizon, stop, dates, *, cook=False):
        branch = self._guard_branch(values, cook)
        if branch is None or not branch[0]:
            return None
        kind, child = branch
        if dates:
            zero = self._guard_date(child, values, horizon, stop)
            if zero is None:
                return None
            return Result(values, zero.steps, zero.steps if zero.status == 'FOUND' else None,
                          zero.status, zero.stats)
        if kind == 1:
            return child.run(values, horizon, stop)
        if child._next and horizon >= _PHASE_BEFORE_DATE_RECIPE:
            return child._next.try_full(values, horizon, stop)
        return None

    def _after_emission(self, values, horizon, stop):
        tail = self._emission_date
        if tail is None:
            from l0_projection import FiniteEmissionDate

            tail = FiniteEmissionDate.find(self.program)
            if tail is not None:
                size = _retained_size(tail)+144  # one cached mask, reader and answer
                ledger = self._ledger
                if size > self.limits.bytes or ledger is not None and not ledger.reserve_date(size):
                    tail = None
                else:
                    self._record(size, persisted=False)
            self._emission_date = tail or False
        if tail:
            date = tail.date(values, stop)
            if date == 0:
                return Zero('NEVER', horizon+1, 'finite-emission', {'literal_passes': 1})
            if date is not None and date <= horizon:
                return Zero('FOUND', date+1, 'finite-emission', {'literal_passes': 1})
        return None

    def _prepare_local_calendar(self, slot, _control=None):
        known = getattr(self, slot)
        if known is not None:
            return known.kind if known else 0
        setattr(self, slot, False)
        limits = self.limits
        if (not self._admission() or self.width > 64 or not limits.nodes or not limits.bytes or
                not limits.cells or not limits.work or not any(len(s) == 2 for s, _, _ in self.program)):
            return 0
        from l0_linear import LinearUnavailable
        if slot == '_face':
            from l0_linear import cook_composed_face as cook
        else:
            from l0_history_four import cook_history_four as cook

        try:
            scratch = getattr(_control, 'scratch', None)
            if slot == '_face':
                prepared = cook(self.program, self.width, _scratch=scratch)
            else:
                report = None if _control is None else _control()
                prepared = cook(self.program, self.width, control=report, _scratch=scratch)
        except LinearUnavailable:
            return 0
        size = _retained_size(prepared, (self.program,))
        if not self._reserve_prepared(prepared.node_count, size):
            return 0
        setattr(self, slot, prepared)
        self._record(size, persisted=False)
        return prepared.kind

    def prepare_composed_face(self, *, _control=None):
        """Cook a calendar on a proved invariant face, local to this session."""
        return self._prepare_local_calendar('_face', _control)

    def prepare_history_four(self, *, _control=None):
        """Cook a calendar after exact fourth-policy refinement of branching SCCs."""
        return self._prepare_local_calendar('_four', _control)

    def prepare_late(self, *, _control=None):
        """Retain a bounded symbolic STOP recipe for this session."""
        if self._late is not None:
            return self._late.kind if self._late else 0
        limits = self.limits
        self._late = False
        if (self.width > 16 or len(self.program) > 32 or not limits.nodes or not limits.bytes or
                not limits.cells or not limits.work or not self._admission() or
                not any(len(s) == 2 for s, _, _ in self.program)):
            return 0
        from l0_late import cook
        from l0_linear import LinearUnavailable

        try:
            prepared = cook(self.program, self.width, control=None if _control is None else _control(),
                            scratch=getattr(_control, 'scratch', None))
        except LinearUnavailable:
            return 0
        size = _retained_size(prepared, (self.program,))
        nodes = prepared.plan.node_count
        if not self._reserve_prepared(nodes, size):
            return 0
        self._late = prepared
        self._remember_prepared_size('_late', prepared, size)
        self._record(size, persisted=False)
        return prepared.kind

    def _prepare_structural_suffix(self, _control=None):
        if self.prepare_composed_face(_control=_control):
            return self._face
        return self._four if self.prepare_history_four(_control=_control) else None

    def _structural_pending(self):
        return self._face is None or self._face is False and self._four is None

    def _counters(self):
        store = self._store
        return (0, 0, 0) if store is None else (store.proof_calls, store.hits, store.declined)

    def _admission(self):
        ledger = self._ledger
        return ledger is None or (ledger.nodes < ledger.max_nodes and ledger.bytes+128 <= ledger.max_bytes)

    def _reserve_prepared(self, nodes, size):
        ledger = self._ledger
        if ledger is not None:
            return ledger.reserve(nodes, size)
        return nodes <= self.limits.nodes and size <= self.limits.bytes

    def certificate(self):
        if not self._classified:
            from l0_bounds import classify
            self._certificate = classify(self.program, self.width, max_work=self.limits.work,
                                         max_bits=self.limits.coefficient_bits)
            self._classified = True
            self._record(0 if self._certificate is None else 128+8*len(self._certificate.weights))
        return self._certificate

    def prepare_flat(self, force=False, *, _control=None, _sample=None):
        """Cold all-input proof, retained only after shared ledger admission."""
        if self._flat is not None and not (force and self._flat is False):
            return self._flat is not False
        if self._flat is None:
            self._flat = False
            self._record()
        if not self._admission():
            return False
        cert = self.certificate()
        if cert is None:
            return False
        if _sample is not None and not force and self.width <= 16 and len(self.program) <= 32:
            from l0_classify import _branching_witness

            if _branching_witness(self.program, _sample):
                return False
        from l0_flat import FlatPlan, FlatUnavailable
        try:
            report = None
            if _control is not None:
                from l0_classify import ControlLimits
                if (self.width+1)**2 > ControlLimits().cells:
                    return False
                report = _control(True)
            prepared = FlatPlan(self.program, self.width, certificate=cert, control=report)
        except FlatUnavailable:
            return False
        nodes = len(prepared.nodes)+len(prepared.control.regions)+len(prepared.cycles)
        size = _retained_size(prepared, (self.program, self._certificate, self.limits))
        if not self._reserve_prepared(nodes, size):
            return False
        prepared.bind_ledger(self._ledger)
        if self._word is not None:
            prepared.changed = self._record
        self._flat = prepared
        self._record(size)
        return True

    def prepare_linear(self, force=False, *, depth=None, _control=None):
        """Admit an exact all-input linear calendar, once per structural Word."""
        if depth is not None and (type(depth) is not int or depth not in (1, 2)):
            raise ValueError('invalid linear control depth')
        if self._linear:
            return depth is None or depth == self._linear.depth
        attempted = 3 if depth is None else 1 << (depth-1)
        if self._linear_tried & attempted == attempted and not force:
            return False
        self._linear_tried |= attempted
        limits = self.limits
        if (not limits.nodes or not limits.bytes or not limits.cells or not limits.work or
                not self._admission() or not any(len(s) == 2 for s, _, _ in self.program)):
            return False
        from l0_linear import LinearFlatPlan, LinearUnavailable
        try:
            prepared = LinearFlatPlan(self.program, self.width, depth=depth,
                                      control=None if _control is None else _control(),
                                      _scratch=getattr(_control, 'scratch', None))
        except LinearUnavailable:
            return False
        size = _retained_size(prepared, (self.program,))
        if not self._reserve_prepared(prepared.node_count, size):
            return False
        self._linear = prepared
        self._remember_prepared_size('_linear', prepared, size)
        self._record(size)
        return True

    def _control_attempt(self, *, share_history=False):
        from l0_classify import classify_control

        report = None

        def get(reject_nonflat=False):
            nonlocal report
            if report is not None:
                return report
            following = classify_control(self.program, self.width, _reject_nonflat=reject_nonflat)
            # A partial witness is sufficient only for rejecting Flat.
            if following.reason != 'CONTROL_NONFLAT_WITNESS':
                report = following
            return following

        if share_history:
            from l0_linear import _HistoryScratch
            get.scratch = _HistoryScratch()
        return get

    def _prepare_accelerator(self, allow_linear, date_only=False, *, _control=None, _sample=None):
        control = (self._control_attempt() if _control is None else _control) if allow_linear else None
        if self._flat is None and self.prepare_flat(_control=control, _sample=_sample):
            return self._flat
        if allow_linear:
            cert = self._certificate
            if self._flat or cert is not None and cert.global_bound:
                return None
            if (not date_only or self._linear is None) and self._linear_tried != 3 and self.prepare_linear(_control=control):
                return self._linear
            if (not date_only or not (self._quadratic or self._geometric)) and self.prepare_extended(
                    kind=None if date_only else 2, _control=control):
                return self._quadratic or self._geometric
        return None

    def prepare_phase(self, kind, *, stored=None):
        """Admit a strict (1) or projected weak (2) original-PC potential."""
        if type(kind) is not int or kind not in (1, 2):
            raise ValueError('invalid L0 phase proof kind')
        if self._phase is not None and self._phase.kind == kind:
            return True
        # A strict proof subsumes the weak global decision route.
        if self._phase is not None and self._phase.kind == 1:
            return False
        flag = 1 << (kind-1)
        limits = self.limits
        if (self._phase_tried & flag or not self._admission() or not limits.nodes or
                not limits.bytes or not limits.cells or not limits.work):
            return False
        self._phase_tried |= flag
        from l0_phase import phase_proof
        proof = phase_proof(self.program, self.width, kind, work=limits.work, stored=stored)
        if proof is None:
            return False
        size = _retained_size(proof, (self.program,))
        if not self._reserve_prepared(int(self._phase is None), size):
            return False
        self._phase = proof
        self._remember_prepared_size('_phase', proof, size)
        self._record(size)
        return True

    def prepare_extended(self, depth=None, kind=None, *, _control=None):
        """Admit a quadratic state (2) or terminal geometric date (3) plan."""
        if depth is not None and (type(depth) is not int or depth not in (1, 2)):
            raise ValueError('invalid extended L0 control depth')
        if kind is not None and (type(kind) is not int or kind not in (2, 3)):
            raise ValueError('invalid extended L0 control kind')
        choices = (2, 3) if kind is None else (kind,)
        missing, attempts = [], 0
        for variant in choices:
            current = self._quadratic if variant == 2 else self._geometric
            if current is not None:
                if depth is None or current.depth == depth:
                    return True
                continue
            mask = (3 if depth is None else 1 << (depth-1)) << (2*(variant-2))
            if self._extended_tried & mask != mask:
                missing.append(variant)
                attempts |= mask
        limits = self.limits
        if (not missing or not self._admission() or not limits.nodes or not limits.bytes or
                not limits.cells or not limits.work or not any(len(s) == 2 for s, _, _ in self.program)):
            return False
        self._extended_tried |= attempts
        from l0_linear import LinearFlatPlan, LinearUnavailable
        try:
            plan = LinearFlatPlan(self.program, self.width, depth=depth,
                                  kind=missing[0] if len(missing) == 1 else None,
                                  control=None if _control is None else _control(),
                                  _scratch=getattr(_control, 'scratch', None))
        except LinearUnavailable:
            return False
        size = _retained_size(plan, (self.program,))
        if not self._reserve_prepared(plan.node_count, size):
            return False
        if plan.kind == 2:
            self._quadratic = plan
            self._remember_prepared_size('_quadratic', plan, size)
        else:
            self._geometric = plan
            self._remember_prepared_size('_geometric', plan, size)
        self._record(size)
        return True

    @property
    def next_stage(self):
        return self._next.stage if self._next else 0

    @property
    def next_depth(self):
        return self._next.depth if self._next else 0

    def prepare_next(self, stage=0, depth=0, *, _control=None):
        """Admit one shared recipe in priority order, or recheck a specified recipe."""
        if (type(stage) is not int or not 0 <= stage <= _NEXT_STAGES or
                type(depth) is not int or not 0 <= depth <= 3):
            raise ValueError('invalid L0 next stage or depth')
        if self._next:
            return self._next.kind if ((not stage or stage == self._next.stage) and
                                       (not depth or depth == self._next.depth)) else 0
        mask = 1 << (stage-1) if stage else _NEXT_MASK
        limits = self.limits
        if (self._next_tried & mask == mask or not self._admission() or
                self.width > 64 or not limits.nodes or not limits.bytes or not limits.cells or not limits.work or
                not any(len(s) == 2 for s, _, _ in self.program)):
            return 0
        from l0_linear import cook_next, LinearUnavailable
        choices = (stage,) if stage or not self._next_tried else tuple(
            index for index in range(1, _NEXT_STAGES+1) if not self._next_tried >> (index-1) & 1)
        for choice in choices:
            if not depth:
                self._next_tried |= 1 << (choice-1) if choice else _NEXT_MASK
            try:
                report = None if _control is None or choice == 2 else _control()
                plan = cook_next(self.program, self.width, choice, depth=depth or None, control=report,
                                 _scratch=getattr(_control, 'scratch', None))
            except LinearUnavailable:
                continue
            size = _retained_size(plan, (self.program,))
            if not self._reserve_prepared(plan.node_count, size):
                continue
            self._next = plan
            self._remember_prepared_size('_next', plan, size)
            self._record(size)
            return plan.kind
        return 0

    def _next_run(self, values, horizon, stop, dates):
        plan = self._next
        if dates:
            zero = plan.run_bounded(values, horizon, stop)
            if zero is None:
                return None
            return Result(values, zero.steps, zero.steps if zero.status == 'FOUND' else None,
                          zero.status, zero.stats)
        if not plan.date_only:
            return plan.run(values, horizon, stop)
        return plan.try_full(values, horizon, stop)

    def _phase_answer(self, values, horizon, stop, full=False):
        """Run the mandatory original prefix and start a proved suffix."""
        proof = self._phase
        prefix = proof.prefix if horizon is None else min(proof.prefix, horizon)
        x = list(values)
        label = 'phase-strict' if proof.kind == 1 else 'phase-weak'
        for at in range(1, prefix+1):
            one_pass(self.program, x)
            if stop is not None and not x[stop]:
                stats = {'literal_passes': at}
                return (Result(tuple(x), at, at, 'FOUND', stats) if full else
                        Zero('FOUND', at, label, stats))
        if horizon == prefix:
            stats = {'literal_passes': prefix}
            return (Result(tuple(x), prefix, None, 'UP_TO', stats) if full else
                    Zero('UP_TO', prefix, None, stats))
        x = tuple(x)
        if proof.kind == 2:
            assert horizon is None and not full
            sliced = (proof.core, (), proof.mask)
            answer = _slice_date(proof.live, x, stop, sliced, label)
        else:
            from l0_bounds import Certificate
            cert = Certificate('TOTAL_FLOW', proof.weights[0], 'phase')
            fuel = cert.initial(x)
            remaining = ((fuel+sum(not v for v in x)-sum(not x[v] for v in self.consumed)+1)
                         << len(self.consumed)) if horizon is None else horizon-prefix
            if full:
                answer, abstract, replay = self._run_abstract(
                    x, remaining, stop, cert, details=True, try_accelerator=False)
                if None not in abstract:
                    state = abstract
                elif replay is not None:
                    origin, matrices, threshold = replay
                    state = _replay_live(origin, abstract, matrices, threshold, cap=_replay_cap())
                    if state is None:
                        return None
                else:
                    return None
            else:
                answer = self._run_abstract(x, remaining, stop, cert, try_accelerator=False)
        status = 'NEVER' if horizon is None and answer.status == 'UP_TO' else answer.status
        at = answer.steps+prefix
        stats = dict(answer.stats)
        stats['literal_passes'] = stats.get('literal_passes', 0)+prefix
        return (Result(state, at, at if status == 'FOUND' else None, status, stats) if full else
                Zero(status, at, None if status == 'UP_TO' else label, stats))

    def _accelerator_pending(self, horizon, date_only=False):
        mask = 15 if date_only else 3
        return (self._flat is None or horizon >= _LINEAR_MIN_REMAINING and
                (self._linear_tried != 3 or self._extended_tried & mask != mask) and not self._flat and
                (self._certificate is None or not self._certificate.global_bound))

    def _accelerated_run(self, plan, values, horizon, stop, termination_only):
        if termination_only and stop is not None:
            zero = self._prepared_date(plan, values, horizon, stop)
            if zero is None:
                return None
            return Result(values, zero.steps, zero.steps if zero.status == 'FOUND' else None,
                          zero.status, zero.stats)
        return plan.run(values, horizon, stop)

    def _prepared_date(self, plan, values, horizon, stop):
        if plan is self._face or plan is self._four:
            return plan.run_bounded(values, horizon, stop, _prove_never=True)
        return plan.run_bounded(values, horizon, stop)

    def describe(self):
        cert = self.certificate()
        store = self._store
        linear = self._linear
        extended = self._quadratic or self._geometric
        upcoming = self._next
        late = self._late
        return dict(finite_T=True, global_cell=(cert.kind if cert is not None and cert.global_bound else
                                               'CLOSED_LINEAR' if linear else extended.acceleration if extended else
                                               'PHASE' if self._phase else upcoming.acceleration if upcoming else
                                               'late-geometric' if late and late.kind == 3 else 'DEFERRED'),
                    domain=None if cert is None else cert.kind+('' if cert.global_bound else '_T'),
                    certificate=None if cert is None else (cert.kind, cert.weights, cert.method),
                    acceleration=linear.acceleration if linear else self._quadratic.acceleration if self._quadratic else
                    'closed-flat-calendar' if self._flat else upcoming.acceleration if upcoming else 'lazy-local',
                    complete=False, accelerated_certificate=bool(self._flat or linear or self._quadratic or
                                                                upcoming and not upcoming.date_only),
                    flat_attempted=self._flat is not None, linear_attempted=bool(self._linear_tried),
                    linear_depth=linear.depth if linear else 0,
                    linear_cycles=len(linear.cycles) if linear else 0,
                    phase_kind=self._phase.kind if self._phase else 0,
                    quadratic_depth=self._quadratic.depth if self._quadratic else 0,
                    geometric_depth=self._geometric.depth if self._geometric else 0,
                    next_stage=self.next_stage, next_depth=self.next_depth,
                    next_kind=upcoming.kind if upcoming else 0,
                    late_kind=late.kind if late else 0,
                    program_bytes=getsizeof(self)+_retained_size((self.program, self.consumed, self.outside, self._flags,
                                                                self._certificate, self.limits, self._classified,
                                                                self._slice, self._stop_prefix)) +
                                  self._prepared_accounting_bytes(),
                    nodes=0 if store is None else len(store.nodes), leaves=0 if store is None else len(store.leaves),
                    cache_bytes=(0 if store is None else store.bytes)+(0 if self._calendar is None else self._calendar.bytes)+
                    (0 if not self._emission_date else _retained_size(self._emission_date))+
                    (0 if not self._flat else _retained_size(self._flat, (self.program, self._certificate,
                                                                          self.limits, self._ledger)))+
                    (0 if not linear else self._prepared_size('_linear', linear))+
                    sum(self._prepared_size(slot, plan) for slot, plan in (
                        ('_phase', self._phase), ('_quadratic', self._quadratic),
                        ('_geometric', self._geometric), ('_next', upcoming), ('_late', late)) if plan),
                    calendar_records=0 if self._calendar is None else len(self._calendar.records),
                    blocked=0 if store is None else len(store.blocked))

    def _input(self, values, horizon, stop):
        horizon = _natural(horizon, 'horizon')
        if type(values) is not tuple or not all(type(v) is int and v >= 0 for v in values):
            values = tuple(_natural(v, 'value') for v in values)
        if len(values) != self.width:
            raise ValueError('L0 input width mismatch')
        if stop is not None:
            stop = _natural(stop, 'termination variable')
            if stop >= self.width:
                raise ValueError('invalid termination variable')
        return values, horizon, stop

    def _key(self, values):
        # Outside variables are never sources and only accumulate. Their
        # positivity is all a future guard or zero test can observe.
        core = tuple(map(values.__getitem__, self.consumed))
        if not self._flags:
            return core
        mask = 0
        for v in reversed(self._flags):
            mask = mask << 1 | bool(values[v])
        return core, mask

    def _delta_slice(self):
        if self._slice is None:
            if self.width > 64 or len(self.program) > self.limits.work:
                self._slice = False
                return False
            core = {v for s, _, _ in self.program if len(s) == 2 for v in s}
            if not core or len(core) == len(self.consumed):
                self._slice = False
                return False
            parents = {}
            for source, _, targets in self.program:
                if len(source) == 1:
                    for v in targets:
                        parents.setdefault(v, []).append(source[0])
            pending = list(core)
            for v in pending:
                for source in parents.get(v, ()):
                    if source not in core:
                        core.add(source)
                        pending.append(source)
            if len(core) == len(self.consumed):
                self._slice = False
            else:
                exterior = {v for row in self.program for role in row for v in role}-core
                self._slice = tuple(sorted(core)), tuple(sorted(exterior)), sum(1 << v for v in core)
        return self._slice

    def _jump(self, leaf, values, horizon, stop, termination_only=False):
        clocks = self.store.clocks_for(leaf)
        if clocks is None:
            return None
        warm = leaf.warm
        if horizon <= max(2, 2*warm):
            return None
        current = values
        for j in range(warm):
            if any((dot(row, current) > 0) != expected for row, expected in leaf.predicates):
                return None
            current = matvec(leaf.matrix, current)
            if stop is not None and not current[stop]:
                return j+1, current, True
        count = horizon
        for clock, (_, positive) in zip(clocks, leaf.predicates):
            date = clock.first_exit(values, positive, count-1)
            if date is not None and date >= warm:
                count = date
                if count <= max(1, warm):
                    return None
        found = False
        if stop is not None:
            date = leaf.outputs[stop].first_zero(values, count)
            if date is not None and warm <= date <= count:
                count, found = date, True
        if count <= max(1, warm):
            return None
        if termination_only and stop is not None and (found or count == horizon):
            return count, None, found
        try:
            result = tuple(clock.value(values, count) for clock in leaf.outputs)
        except NumericLimitExceeded:
            if not termination_only:
                raise
            # No STOP proof yet. Continue from the unchanged input without
            # materializing the intermediate state of this optional jump.
            return None
        if any(v < 0 for v in result):
            raise AssertionError('negative value after certified L0 jump')
        return count, result, found

    def _calendar_candidate(self, abstract, threshold, stop, remaining, stats,
                            preferred=1, minimum=0):
        """First useful certified window, not merely the first certified word."""
        from l0_calendar import BIG, PHASES, Store, calendar, observed_phase
        store = self._calendar
        if store is None and not self._admission():
            return None
        synthetic = tuple(0 if v is BIG else v for v in abstract)+(threshold,)
        mask = sum(1 << i for i, v in enumerate(abstract) if v is BIG)
        context = mask, synthetic
        # In the numeric caller, a one-face attempt already failed. Only
        # cook a genuinely observed candidate, and reuse any existing proof.
        primary = () if minimum else (1,) if preferred == 1 else (preferred, 1)
        alternatives = tuple(p for p in PHASES if p not in primary)
        weak, seen = None, 0
        for i, p in enumerate((*primary, *alternatives, 0)):
            cooking = i < len(primary) or not p
            if not p:
                # A transient can have a one-word exit without any recurring
                # period. Don't fill the cache with every length at that cut.
                if (self.width > 16 or len(self.program) > 64 or not self._admission() or
                        stats.get('calendar_lookaheads', 0) >= 4 or store is not None and
                        (store.bytes+128 > self.limits.bytes or
                         len(store.nodes)+len(store.roots)+store.orbit_nodes >= self.limits.nodes)):
                    continue
                stats['calendar_lookaheads'] = stats.get('calendar_lookaheads', 0)+1
                p = observed_phase(self.program, abstract, threshold, alternatives)
                if p is None or seen >> p & 1:
                    continue
            words = remaining//p
            if words < 2:
                continue
            if store is None:
                if not cooking:
                    continue
                store = self._calendar = Store(self.program, self.width, self.limits, self._ledger)
                if self._word is not None:
                    store.changed = self._record
                    self._record(512)
            record = store.lookup(abstract, threshold, stop, p, prepare_missing=cooking, _context=context)
            if record is None:
                continue
            seen |= 1 << p
            if record.certificate is None:
                continue
            next_mask, terminal, cost = calendar(
                record.word, mask, synthetic, words, stop,
                orbit_buffer=self.limits.cycle_states, certificate=record.certificate,
                orbit_cache=lambda signs: store.orbit(record, signs))
            for name, value in cost.items():
                stats[name] = stats.get(name, 0)+value
            count = words if terminal is None else terminal[0]
            candidate = record, synthetic, next_mask, terminal, count
            # A PC policy exit on the first repetition is not a reason to
            # starve another period. A real STOP, however, is useful directly.
            stopped = terminal is not None and terminal[1][0] == 'stop'
            if stopped or (terminal is None or count >= 2) and count*p >= max(8, minimum):
                return candidate
            if weak is None:
                weak = candidate
        return weak if not minimum else None

    def _numeric_calendar(self, values, remaining, stop, stats, termination_only):
        """Try one certified macro at the current numeric boundary."""
        if self.width > 16 or not (self._calendar is not None or self._admission()):
            return None
        cert = self.certificate()
        if cert is None or cert.kind != 'TOTAL_FLOW':
            return None
        from l0_calendar import BIG, recover_finites
        threshold = cert.initial(values, remaining, self.program)
        abstract = tuple(BIG if v > threshold else v for v in values)
        candidate = self._calendar_candidate(abstract, threshold, stop, remaining,
                                             stats, minimum=16)
        if candidate is None:
            return None
        record, synthetic, mask, terminal, count = candidate
        word = record.word
        advanced = count*word.phases
        found = terminal is not None and terminal[1][0] == 'stop'
        tail = terminal[1][1]+1 if found else 0
        if termination_only and (found or advanced == remaining):
            following = None
        else:
            if count:
                # An actual full output can be large. Limit speculative exact
                # replay; rejecting this macro keeps the old numeric path.
                if mask and (sum(len(s) == 1 and len(t) == 2 for s, _, t in self.program)*advanced +
                             sum(values).bit_length() > 1 << 20):
                    return None
                recovery = Counter()
                following = recover_finites(word, synthetic, count, mask, threshold,
                                             recovery, record.outputs)
                for name, value in recovery.items():
                    stats[name] = stats.get(name, 0)+value
                if mask:
                    following = _replay_live(values, following, ((word.matrix, count, record.outputs),),
                                             threshold, cap=_replay_cap())
                    if following is None:
                        return None
            else:
                following = values
            if tail:
                following = list(following)
                for _ in range(tail):
                    one_pass(self.program, following)
                stats['literal_passes'] += tail
        stats['numeric_calendar_jumps'] = stats.get('numeric_calendar_jumps', 0)+1
        if word.phases > 1:
            stats['calendar_phase_jumps'] = stats.get('calendar_phase_jumps', 0)+1
        return advanced+tail, following, found, tail if following is not None else 0

    def _probe_phase(self, values, horizon, stop, dates, *, ray_only=False):
        from l0_dynamic import DynamicLimits, advance

        result = advance(self.program, values, horizon, stop, date_only=dates,
                         layout=(self.consumed, self.outside, self._flags),
                         limits=DynamicLimits(work=self.limits.work),
                         ray_hint=self._ray_hint, ray_only=ray_only)
        if result.complete and result.stats.get('dynamic_ray'):
            self._ray_hint = (result.stats['dynamic_ray_prefix'], result.stats['dynamic_ray_period'])
        elif horizon is None or horizon >= _PHASE_BEFORE_DATE_RECIPE:
            self._ray_hint = None
        if horizon is not None and horizon < _PHASE_BEFORE_DATE_RECIPE:
            flag = 2 if dates else 1
            stats = result.stats
            prior_retry = self._phase_seen & flag*(_PHASE_RETRY | _PHASE_EARLY_RETRY)
            self._phase_seen &= ~(flag*_PHASE_EARLY_RETRY)
            if result.complete and (stats['jumped_passes'] >= 8 or stats.get('dynamic_jumps') or
                                    stats.get('dynamic_cycles')):
                bits = _PHASE_PROVED
                literal = stats['literal_passes']
                if stats.get('dynamic_cycles') and not stats.get('dynamic_jumps') and literal <= 3:
                    bits |= _PHASE_SHORT_CYCLE
                if (horizon >= _TRACE_HORIZON and literal > 32 and stats.get('dynamic_jumps') and
                        stats['jumped_passes'] >= 32*literal):
                    bits |= _PHASE_EARLY_RETRY
                self._phase_seen = (self._phase_seen & ~(flag*_PHASE_SHORT_CYCLE)) | flag*bits
            elif prior_retry:
                self._phase_seen &= ~(flag*(_PHASE_PROVED | _PHASE_RETRY | _PHASE_SHORT_CYCLE))
        return result

    def _accept_phase(self, result):
        self.literal_passes += result.stats['literal_passes']
        self.jumped_passes += result.stats['jumped_passes']

    def _phase_admitted(self, horizon):
        return (self.dynamic and self.limits.work and self.width <= 64 and len(self.program) <= 256 and
                (horizon is None or horizon >= 64))

    def _retry_phase(self, horizon, flag):
        # A strongly amortized long trace earns a new bounded proof before
        # cooking another route. A prepared phase still has first refusal.
        return (self._phase_seen & flag*_PHASE_RETRY or
                horizon >= _TRACE_HORIZON and self._phase is None and
                self._phase_seen & flag*_PHASE_EARLY_RETRY)

    def _take_phase(self, horizon, dates):
        if not self._phase_admitted(horizon):
            return False
        if horizon is None or horizon >= _PHASE_BEFORE_DATE_RECIPE:
            return True
        flag = 2 if dates else 1
        if self._retry_phase(horizon, flag):
            return True
        if self._phase_seen & flag:
            return False
        self._phase_seen |= flag
        return True

    def _phase_static_cost(self, stats, flag):
        # A cold clock proof is paid once. Revisit an inferred recurrence only
        # after substantial literal work; a short direct cycle is cheap enough
        # to retry even when the alternative only incurs proof work.
        literal = stats.get('literal_passes', 0)
        if not stats.get('dynamic_completed') and (
                literal >= 64 or self._phase_seen & flag*_PHASE_SHORT_CYCLE and
                literal+8*stats.get('proofs', 0)+16*stats.get('calendar_lookaheads', 0) >= 32):
            self._phase_seen |= flag*_PHASE_RETRY

    def run(self, values, horizon, stop=None, _termination_only=False):
        values, horizon, stop = self._input(values, horizon, stop)
        self.calls += 1
        result = self._run(values, horizon, stop, _termination_only)
        if not _termination_only:
            check_state_bits(result.values)
        if self._phase_seen >= _PHASE_PROVED and 64 <= horizon < _PHASE_BEFORE_DATE_RECIPE:
            flag = 2 if _termination_only else 1
            if self._phase_seen & flag*_PHASE_PROVED and not self._phase_seen & flag*_PHASE_RETRY:
                self._phase_static_cost(result.stats, flag)
        return result

    def _probe_cycle(self, values, horizon, discarded=None):
        rows = self.program
        if self.width > 16 or not rows or len(rows) > 64 or horizon.bit_length() > 4096:
            return None
        budget = min(2112, min(32768, self.limits.work)//len(rows))
        if not budget or max(values).bit_length() > 512:
            return None
        from d0_small_power import _INTEGER_BITS

        limit = _INTEGER_BITS.get()
        # A row can increase an output by at most one bit. Bound the
        # accumulated exterior values before replaying the literal tail.
        if limit and 513 + horizon.bit_length() + budget*len(rows) > limit:
            return None
        state, anchor = list(values), values
        key = self._key(anchor)
        period, power = 0, 1
        for at in range(1, budget+1):
            one_pass(rows, state)
            if max(state).bit_length() > 512:
                break
            period += 1
            current = self._key(state)
            if current == key:
                repeats, tail = divmod(horizon-at, period)
                if at+tail > budget:
                    break
                # The consumed values repeat exactly. Exterior variables
                # only accumulate, and future guards see their positivity.
                _advance_exterior(state, anchor, self.outside, repeats)
                for _ in range(tail):
                    one_pass(rows, state)
                literal, skipped = at+tail, repeats*period
                stats = _EMPTY_STATS.copy()
                stats.update(literal_passes=literal, jumped_passes=skipped, cycle_jumps=1)
                return Result(tuple(state), horizon, None, 'UP_TO', stats)
            if period == power:
                # A consumed coordinate already beyond one limb that gains
                # another twelve bits merits the abstract evaluator first.
                if at <= 127 and any(state[v].bit_length() > max(64, anchor[v].bit_length()+12)
                                     for v in self.consumed):
                    break
                anchor, key = tuple(state), current
                period, power = 0, power*2
        # A declined probe has not advanced the caller's exact state.
        if discarded is not None:
            discarded['probe_literal_passes'] = at
        return None

    def _run(self, values, horizon, stop, _termination_only, *, probe=True, warm=0,
             cycle_probe=True):
        result = self._run_inner(values, horizon, stop, _termination_only,
                                 probe=probe, warm=warm, cycle_probe=cycle_probe)
        self.literal_passes += result.stats.get('literal_passes', 0)
        self.jumped_passes += result.stats.get('jumped_passes', 0)
        return result

    def _run_inner(self, values, horizon, stop, _termination_only, *, probe, warm, cycle_probe):
        if stop is not None and not values[stop]:
            return Result(values, 0, 0, 'FOUND', _EMPTY_STATS.copy())
        if horizon < 2:
            stats = _EMPTY_STATS.copy()
            if not horizon:
                return Result(values, 0, None, 'UP_TO', stats)
            x = list(values)
            acted = (_date_pass(self.program, x, self.outside) if _termination_only else
                     one_pass(self.program, x))
            stats['literal_passes'] = 1
            output = tuple(x) if acted else values
            if stop is None:
                return Result(output, 1, None, 'UP_TO', stats)
            if not output[stop]:
                return Result(output, 1, 1, 'FOUND', stats)
            status = 'NEVER' if not acted or self._key(output) == self._key(values) else 'UP_TO'
            return Result(output, 1, None, status, stats)
        if 4 <= horizon <= 32:
            if _termination_only and stop is not None:
                return self._run_short_date(values, horizon, stop)
            return self._run_short(values, horizon, stop, _termination_only)
        if self._linear and horizon >= 64:
            result = self._accelerated_run(self._linear, values, horizon, stop, _termination_only)
            if result is not None:
                return result
        if self._flat and horizon >= 64:
            result = self._accelerated_run(self._flat, values, horizon, stop, _termination_only)
            if result is not None:
                return result
        extended = self._quadratic or (self._geometric if _termination_only else None)
        if extended and horizon >= 64:
            result = self._accelerated_run(extended, values, horizon, stop, _termination_only)
            if result is not None:
                return result
        if horizon >= 64 and not self._next:
            result = self._guard_run(values, horizon, stop, _termination_only and stop is not None)
            if result is not None:
                return result
            local = self._face or self._four
            if local and (_termination_only or not local.date_only):
                result = self._accelerated_run(local, values, horizon, stop, _termination_only)
                if result is not None:
                    return result
        date_recipe_state = (self._next is not None and self._next.date_only and
                             not _termination_only and horizon >= _PHASE_BEFORE_DATE_RECIPE)
        # After an unproductive proof, offer the same word's calendar the
        # next state query first. A materialization refusal can still probe.
        prefer_probe = date_recipe_state and not (self._phase_seen & _PHASE_DATE_PROBE_FAILED)
        retry = self._retry_phase(horizon, 2 if _termination_only else 1)
        known_ray = self._ray_hint is not None and horizon >= _PHASE_BEFORE_DATE_RECIPE
        long_state = (probe and stop is None and not _termination_only and horizon >= _PHASE_BEFORE_DATE_RECIPE
                      and self._phase_admitted(horizon))
        state_trial = long_state and (self._long_state == 1 or not self._long_state and horizon >= 1 << 32)
        try_probe = (probe and (state_trial or prefer_probe or known_ray or retry and horizon < _PHASE_BEFORE_DATE_RECIPE or
                                self._next is None and self._store is None and
                                self._calendar is None and self._phase is None) and
                     self._take_phase(horizon, _termination_only))
        if self._next and horizon >= 64 and not (try_probe and date_recipe_state):
            result = self._next_run(values, horizon, stop, _termination_only)
            if result is not None:
                return result
            if not try_probe and probe and date_recipe_state:
                try_probe = self._take_phase(horizon, _termination_only)
        if stop is not None and not _termination_only and self._late and horizon >= 64:
            date = self._late.dates(values, horizon, stop)
            if date is not None:
                target = date.steps if date.status == 'FOUND' else horizon
                result = self._run_inner(values, target, None, False, probe=probe, warm=warm,
                                   cycle_probe=False)
                return Result(result.values, target, date.steps if date.status == 'FOUND' else None,
                              date.status, _merge_stats(result.stats, _probe_stats(date.stats)))
        stats = _EMPTY_STATS.copy()
        if try_probe:
            attempt = self._probe_phase(values, horizon, stop, _termination_only)
            if state_trial:
                trace = attempt.stats
                self._long_state = (1 if attempt.complete and
                                    (trace.get('dynamic_jumps') or trace.get('dynamic_cycles')) and
                                    trace['jumped_passes'] >= 32*(trace['literal_passes']+1) else 2)
            if date_recipe_state:
                useful = attempt.stats['jumped_passes'] >= max(64, 32*attempt.stats['literal_passes'])
                if attempt.complete or useful:
                    self._phase_seen &= ~_PHASE_DATE_PROBE_FAILED
                else:
                    self._phase_seen |= _PHASE_DATE_PROBE_FAILED
            if attempt.complete:
                stats.update(attempt.stats)
                stats['dynamic_completed'] = 1
                at = horizon if _termination_only and attempt.status == 'NEVER' else attempt.steps
                return Result(values if attempt.values is None else attempt.values, at,
                              at if attempt.status == 'FOUND' else None, attempt.status, stats)
            result = self._run_inner(attempt.values, horizon-attempt.steps, stop, _termination_only,
                               probe=False, warm=attempt.stats['literal_passes'], cycle_probe=cycle_probe)
            combined = dict(result.stats)
            for name, amount in attempt.stats.items():
                combined[name] = combined.get(name, 0)+amount
            status = 'NEVER' if attempt.status == 'NEVER' and result.status == 'UP_TO' else result.status
            return Result(result.values, result.steps+attempt.steps,
                          None if result.first_zero is None else result.first_zero+attempt.steps,
                          status, combined)
        calendar_tried = False
        if horizon.bit_length() > 14:
            cert = self.certificate()
            if cert is not None and cert.kind in ('TOTAL_FLOW', 'D0'):
                calendar_tried = True
                if _termination_only and stop is not None:
                    date = self._run_abstract(values, horizon, stop, cert, warm=warm)
                    return Result(values, date.steps, date.steps if date.status == 'FOUND' else None,
                                  date.status, _merge_stats(date.stats, stats, retain_zeros=True))
                if (cycle_probe and stop is None and not _termination_only and
                        horizon.bit_length() > 64 and cert.method in ('rate', 'ladder')):
                    cycle = self._probe_cycle(values, horizon, stats)
                    if cycle is not None:
                        return cycle
                answer, abstract, replay = self._run_abstract(values, horizon, stop, cert, details=True,
                                                              warm=warm)
                if None not in abstract:
                    if long_state and not self._long_state and answer.stats.get('literal_passes', 0) >= 128:
                        self._long_state = 1
                    found = answer.steps if answer.status == 'FOUND' else None
                    return Result(abstract, answer.steps, found, answer.status,
                                  _merge_stats(answer.stats, stats, retain_zeros=True))
                if replay is not None:
                    origin, matrices, threshold = replay
                    exact = _replay_live(origin, abstract, matrices, threshold, cap=_replay_cap())
                    if exact is not None:
                        if long_state and not self._long_state and answer.stats.get('literal_passes', 0) >= 128:
                            self._long_state = 1
                        found = answer.steps if answer.status == 'FOUND' else None
                        return Result(exact, answer.steps, found, answer.status,
                                      _merge_stats(answer.stats, stats, retain_zeros=True))
                stats.update(_merge_stats(stats, _probe_stats(answer.stats, calendar=True)))
        x, t = list(values), 0
        # Brent on the exact consumed core + exterior flags uses O(width)
        # memory, including when an exterior observer grows without bound.
        checkpoint = tuple(x)
        read_key, ray_flags, sliced = self._key, self._flags, None
        checkpoint_key = read_key(x)
        key = checkpoint_key
        ray_pivot = None
        witness = None
        witness_columns = self.consumed if horizon >= 256 else ()
        ray_enabled = _termination_only and stop is not None and horizon > 256
        power, period = (32 if ray_enabled else 1), 0
        cooldown = 0
        proofs, hits, declines = self._counters()
        try_accelerator = self._accelerator_pending(horizon, _termination_only)
        # A phase proof is a decision guarantee. On bounded requests, keep the
        # already-warm local paths until they have demonstrably failed.
        try_phase = horizon >= _LINEAR_MIN_REMAINING and (
            not self._phase_tried & 1 or self._phase is not None and self._phase.kind == 1)
        try_next = (not self._next and (self._next_tried != _NEXT_MASK or self._structural_pending()) and
                    horizon >= _LINEAR_MIN_REMAINING)
        try_late = _termination_only and stop is not None and self._late is None and horizon >= 1 << 32
        control = None
        try_guards = (not (self._next or self._face or self._four) and self._guards is not False and
                      horizon >= _LINEAR_MIN_REMAINING)

        def update_stats():
            after = self._counters()
            stats['proofs'] += after[0]-proofs
            stats['hits'] += after[1]-hits
            stats['declined'] += after[2]-declines

        def finish_tail(result):
            update_stats()
            found = None if result.first_zero is None else t+result.first_zero
            return Result(result.values, t+result.steps, found, result.status,
                          _merge_stats(stats, result.stats, retain_zeros=True))
        status = 'UP_TO'
        while t < horizon:
            remaining = horizon-t
            if try_accelerator and t+warm >= 32 and remaining >= 256:
                try_accelerator = False
                allow_linear = remaining >= _LINEAR_MIN_REMAINING
                if allow_linear and (try_next or try_late):
                    control = self._control_attempt(share_history=True)
                plan = self._prepare_accelerator(allow_linear, _termination_only, _control=control, _sample=values)
                if plan is not None:
                    result = self._accelerated_run(plan, tuple(x), remaining, stop, _termination_only)
                    if result is not None:
                        return finish_tail(result)
            if remaining >= 64 and not cooldown:
                leaf = self.store.lookup(x) if self._store is not None or self._admission() else None
                jumped, scalar_tail = None, 0
                if leaf is not None:
                    stats['regions'] += 1
                    jumped = self._jump(leaf, tuple(x), remaining, stop, _termination_only)
                # A repeated homogeneous core repeats every original PC. An
                # exact exterior mask is sufficient even for consumed D0
                # observers whose magnitudes do not scale with the core.
                if key is None and jumped is None and ray_enabled and period and t+warm >= 32 and remaining >= 256:
                    key = read_key(x)
                if (jumped is None and ray_enabled and t+warm >= 32 and remaining >= 256 and period and
                        (ray_pivot is not None or (ray_pivot := _ray_pivot(checkpoint_key, ray_flags)) >= 0) and
                        ray_pivot >= 0 and _ray_scale(key, checkpoint_key, ray_flags, ray_pivot)):
                    stats['ray_proofs'] = stats.get('ray_proofs', 0)+1
                    if sliced:
                        stats['slice_proofs'] = 1
                    stats['jumped_passes'] += remaining
                    update_stats()
                    return Result(tuple(x), horizon, None, 'NEVER', stats)
                if (jumped is None and not calendar_tried and remaining >= 256 and
                        stats['literal_passes']+warm >= 32):
                    calendar_tried = True
                    candidate = self._numeric_calendar(tuple(x), remaining, stop, stats, _termination_only)
                    if candidate is not None:
                        count, following, found, scalar_tail = candidate
                        jumped = count, following, found
                if (jumped is None and try_guards and remaining >= _LINEAR_MIN_REMAINING and
                        stats['literal_passes']+warm >= 32):
                    try_guards = False
                    result = self._guard_run(tuple(x), remaining, stop,
                                             _termination_only and stop is not None, cook=True)
                    if result is not None:
                        return finish_tail(result)
                if (jumped is None and try_phase and remaining >= _LINEAR_MIN_REMAINING and
                        stats['literal_passes']+warm >= 32):
                    try_phase = False
                    cert = self.certificate()
                    if (cert is None or not cert.global_bound) and self.prepare_phase(1):
                        phase_answer = self._phase_answer(tuple(x), remaining, stop, full=not _termination_only)
                        if phase_answer is not None:
                            if not _termination_only:
                                return finish_tail(phase_answer)
                            found = phase_answer.steps if phase_answer.status == 'FOUND' else None
                            return finish_tail(Result(tuple(x), phase_answer.steps, found,
                                                      phase_answer.status, phase_answer.stats))
                if (jumped is None and try_next and remaining >= _LINEAR_MIN_REMAINING and
                        stats['literal_passes']+warm >= 32):
                    try_next = False
                    cert = self.certificate()
                    if cert is None or not cert.global_bound:
                        if control is None:
                            control = self._control_attempt(share_history=True)
                        result = None
                        if self.prepare_next(_control=control):
                            result = self._next_run(tuple(x), remaining, stop, _termination_only)
                        if result is None and (local := self._prepare_structural_suffix(control)) is not None:
                            if _termination_only or not local.date_only:
                                result = self._accelerated_run(local, tuple(x), remaining, stop, _termination_only)
                        if result is not None:
                            return finish_tail(result)
                if jumped is None and try_late and stats['literal_passes']+warm >= 32:
                    try_late = False
                    if self.prepare_late(_control=control) and (date := self._late.dates(tuple(x), remaining, stop)) is not None:
                        return finish_tail(Result(values, date.steps, date.steps if date.status == 'FOUND' else None,
                                                  date.status, date.stats))
                if control is not None and not try_next and not try_late:
                    control = None
                if jumped is not None:
                    count, following, found = jumped
                    t += count
                    stats['jumped_passes'] += count-scalar_tail
                    if following is None or found:
                        update_stats()
                        return Result(tuple(x) if following is None else tuple(following), t,
                                      t if found else None, 'FOUND' if found else 'UP_TO', stats)
                    x = list(following)
                    # A new checkpoint must follow a macro jump: elapsed
                    # scalar transitions between checkpoints remain exact.
                    checkpoint, checkpoint_key = tuple(x), read_key(x)
                    key, ray_pivot = checkpoint_key, None
                    power, period = (32 if ray_enabled else 1), 0
                    continue
                if sliced is None and t+warm >= 32 and remaining >= 256 and (_termination_only or self.width <= 16):
                    sliced = self._delta_slice()
                    if sliced:
                        read_key = partial(_slice_key, sliced)
                        ray_flags, ray_pivot = sliced[1], None
                        witness, witness_columns = None, sliced[0]
                        checkpoint_key, key = read_key(checkpoint), read_key(x)
                cooldown = 32
            acted = (_date_pass(self.program, x, self.outside) if _termination_only else
                     one_pass(self.program, x))
            t += 1
            stats['literal_passes'] += 1
            cooldown = max(0, cooldown-1)
            if stop is not None and not x[stop]:
                update_stats()
                return Result(tuple(x), t, t, 'FOUND', stats)
            if not acted:
                stats['jumped_passes'] += horizon-t
                t = horizon
                status = 'NEVER' if stop is not None else 'UP_TO'
                break
            period += 1
            # One differing exact coordinate excludes a repeated state.
            if witness is not None and x[witness] != checkpoint[witness]:
                key = None
            else:
                key = read_key(x)
                if witness_columns and key != checkpoint_key:
                    witness = next((v for v in witness_columns if x[v] != checkpoint[v]), None)
            if key == checkpoint_key:
                repetitions = (horizon-t)//period
                if _termination_only and stop is not None:
                    if sliced:
                        stats['slice_proofs'] = 1
                    stats['jumped_passes'] += horizon-t
                    t, status = horizon, 'NEVER'
                    break
                if repetitions and sliced:
                    following = _replay_slice(self.program, tuple(x), period, repetitions, self.limits, sliced)
                    if following is None:
                        # The slice still proves the dates. Only quantitative
                        # replay was rejected by the temporary work profile.
                        sliced, read_key, ray_flags = False, self._key, self._flags
                        witness, witness_columns = None, self.consumed
                        key = read_key(x)
                    else:
                        x = list(following)
                        skipped = repetitions*period
                        t += skipped
                        stats['jumped_passes'] += skipped
                        stats['slice_jumps'] = stats.get('slice_jumps', 0)+1
                elif repetitions:
                    _advance_exterior(x, checkpoint, self.outside, repetitions)
                    skipped = repetitions*period
                    t += skipped
                    stats['jumped_passes'] += skipped
                    stats['cycle_jumps'] += 1
                if stop is not None:
                    status = 'NEVER'
                checkpoint, checkpoint_key = tuple(x), key
                ray_pivot = None
                power, period = (32 if ray_enabled else 1), 0
            elif period == power:
                checkpoint = tuple(x)
                key = checkpoint_key = read_key(x) if key is None else key
                ray_pivot = None
                power *= 2
                period = 0
        update_stats()
        if long_state and not self._long_state and stats['literal_passes'] >= 128:
            self._long_state = 1
        return Result(tuple(x), t, None, status, stats)

    def _run_short(self, values, horizon, stop, dates=False):
        # Same exact Brent quotient as the ordinary short fallback. Exterior
        # coordinates never decrease, and an equal flag sees the same reads.
        x, checkpoint = list(values), values
        key = self._key
        checkpoint_key = key(values)
        step, period, power = 0, 0, 1
        stats = _EMPTY_STATS.copy()
        status = 'UP_TO'
        while step < horizon:
            acted = _date_pass(self.program, x, self.outside) if dates else one_pass(self.program, x)
            step += 1
            stats['literal_passes'] += 1
            if stop is not None and not x[stop]:
                return Result(tuple(x), step, step, 'FOUND', stats)
            if not acted:
                stats['jumped_passes'] += horizon-step
                if stop is not None:
                    status = 'NEVER'
                break
            period += 1
            state = key(x)
            if state == checkpoint_key:
                if dates and stop is not None:
                    stats['jumped_passes'] += horizon-step
                    status = 'NEVER'
                    break
                repeats = (horizon-step)//period
                if repeats:
                    _advance_exterior(x, checkpoint, self.outside, repeats)
                    skipped = repeats*period
                    step += skipped
                    stats['jumped_passes'] += skipped
                    stats['cycle_jumps'] += 1
                if stop is not None:
                    status = 'NEVER'
                checkpoint, checkpoint_key = tuple(x), state
                power, period = 1, 0
            elif period == power:
                checkpoint, checkpoint_key = tuple(x), state
                power <<= 1
                period = 0
        return Result(tuple(x), horizon, None, status, stats)

    def _run_short_date(self, values, horizon, stop):
        # A changing consumed coordinate rules out a repeated quotient. Build
        # the exact keys only on a possible match, before claiming NEVER.
        x, checkpoint = list(values), values
        program, outside, key = self.program, self.outside, self._key
        witness = self.consumed[0] if self.consumed else stop
        checkpoint_key = None
        period, power = 0, 1
        stats = _EMPTY_STATS.copy()
        for step in range(1, horizon+1):
            acted = _date_pass(program, x, outside)
            if not x[stop]:
                stats['literal_passes'] = step
                return Result(tuple(x), step, step, 'FOUND', stats)
            if not acted:
                break
            period += 1
            candidate = None
            if x[witness] == checkpoint[witness]:
                candidate = key(x)
                if checkpoint_key is None:
                    checkpoint_key = key(checkpoint)
                if candidate == checkpoint_key:
                    break
            if period == power:
                checkpoint, checkpoint_key = tuple(x), candidate
                power <<= 1
                period = 0
        else:
            stats['literal_passes'] = horizon
            return Result(tuple(x), horizon, None, 'UP_TO', stats)
        stats['literal_passes'] = step
        stats['jumped_passes'] = horizon-step
        return Result(tuple(x), horizon, None, 'NEVER', stats)

    evaluate = run

    def _prepare_stop_prefix(self, stop):
        # Remember at most one reader. A later destination can refill STOP,
        # so a cut is valid only at or after its last write of any kind.
        rows = self.program
        for pc in range(len(rows)-1, -1, -1):
            sources, guards, targets = rows[pc]
            if stop in targets:
                break
            if stop in sources:
                if len(sources) == 1 and not guards:
                    known = stop, None, ()
                elif pc+2 < len(rows):
                    known = stop, rows[:pc+1], rows[pc+1:]
                else:
                    break
                size = getsizeof(known)
                if known[1]:
                    size += getsizeof(known[1])+getsizeof(known[2])
                ledger = self._ledger
                if size <= self.limits.bytes and (ledger is None or ledger.reserve_date(size)):
                    self._record(size, persisted=False)
                    self._stop_prefix = known
                    return known
                break
        self._stop_prefix = _STOP_PREFIX_TRIED
        return _STOP_PREFIX_TRIED

    def run_bounded(self, values, horizon, stop, *, _reuse_dynamic=False):
        values, horizon, stop = self._input(values, horizon, stop)
        if stop is None:
            raise ValueError('a termination variable is required')
        if not values[stop]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if stop not in self.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        if not horizon:
            return Zero('UP_TO', 0, None, {})
        if horizon >= 64:
            for plan in (self._linear, self._flat, self._quadratic or self._geometric, self._next):
                if plan and (answer := plan.run_bounded(values, horizon, stop)) is not None:
                    return answer
            branch = self._guard_branch(values, False)
            if branch is not None and branch[0]:
                if (answer := self._guard_date(branch[1], values, horizon, stop)) is not None:
                    return answer
            if local := self._face or self._four:
                if (answer := local.run_bounded(values, horizon, stop, _prove_never=True)) is not None:
                    return answer
            if self._late and (answer := self._late.dates(values, horizon, stop)) is not None:
                return answer
        if (horizon >= 1 << 32 and self._late is None and self._next_tried == _NEXT_MASK and
                not self._structural_pending() and self.prepare_late() and
                (answer := self._late.dates(values, horizon, stop)) is not None):
            return answer
        offset = warm = 0
        prefix_stats = None
        if horizon >= 64:
            prefix, suffix = self.program, ()
            # This is the original literal probe, after resident readers.
            # If it stays positive, complete the pass before any learning.
            known = self._stop_prefix
            if known is None and 2 <= len(prefix) <= 256:
                known = self._prepare_stop_prefix(stop)
            if known is not None and known is not _STOP_PREFIX_TRIED and known[0] == stop:
                _, prefix, suffix = known
                if prefix is None:
                    return Zero('FOUND', 1, 'original-pass', {'literal_passes': 1})
            following = list(values)
            _date_pass(prefix, following, self.outside)
            if not following[stop]:
                return Zero('FOUND', 1, 'original-pass', {'literal_passes': 1})
            if suffix:
                _date_pass(suffix, following, self.outside)
            if self._key(following) == self._key(values):
                return Zero('NEVER', 1, 'core-cycle', {'literal_passes': 1})
            # Every structural certificate applies to every initial state.
            # Start at the completed probe boundary instead of paying for the
            # same pass twice; scoped fuel bounds use this remaining horizon.
            values, horizon, offset = tuple(following), horizon-1, 1
            prefix_stats = {'literal_passes': 1}

        date_bit = 1 << stop if horizon+offset >= _PHASE_BEFORE_DATE_RECIPE and self.width <= 64 else 0
        trial = date_bit and (not self._date_sampled & date_bit or self._date_prefer & date_bit)
        usual_probe = (self._ray_hint is not None and horizon >= _PHASE_BEFORE_DATE_RECIPE or
                       self._retry_phase(horizon, 2) and horizon < _PHASE_BEFORE_DATE_RECIPE or
                       self._phase is None and self._store is None and self._calendar is None)
        if (usual_probe or trial) and self._take_phase(horizon, True):
            attempt = self._probe_phase(values, horizon, stop, True)
            if date_bit:
                trace = attempt.stats
                self._date_sampled |= date_bit
                if (attempt.complete and attempt.status != 'UP_TO' and trace['literal_passes'] <= 256 and
                        any(trace.get(key) for key in ('dynamic_jumps', 'dynamic_polynomial',
                                                      'dynamic_permanent', 'dynamic_cycles', 'dynamic_ray'))):
                    self._date_prefer |= date_bit
                else:
                    self._date_prefer &= ~date_bit
            complete = attempt.complete and (usual_probe or attempt.status != 'UP_TO')
            if complete or usual_probe:
                self._accept_phase(attempt)
                prefix_stats = _merge_stats(prefix_stats or {}, attempt.stats)
            else:
                prefix_stats = _merge_stats(prefix_stats or {}, _probe_stats(attempt.stats))
            if complete:
                if (_reuse_dynamic and attempt.status != 'UP_TO' and
                        self._phase_seen & 2*_PHASE_PROVED):
                    self._phase_seen |= 2*_PHASE_RETRY
                prefix_stats['dynamic_completed'] = 1
                at = horizon if attempt.status == 'NEVER' else attempt.steps
                return Zero(attempt.status, offset+at,
                            'dynamic-policy' if attempt.status != 'UP_TO' else None, prefix_stats)
            if usual_probe:
                offset += attempt.steps
                horizon -= attempt.steps
                values = attempt.values
                warm = prefix_stats.get('literal_passes', 0)

        if (offset == 1 and not warm and self._classified and self._emission_date is not False and
                not self._phase_seen & (2*_PHASE_PROVED) and horizon <= 2047 and self.width <= 64 and
                3 <= len(self.program) <= 32 and self.limits.work and self._calendar is not None):
            answer = self._after_emission(values, horizon, stop)
            if answer is not None:
                return Zero(answer.status, answer.steps, answer.certificate,
                            _merge_stats(answer.stats, {key: value for key, value in (prefix_stats or {}).items()
                                                        if key.startswith('probe_')}))

        def finish(result):
            if (self._phase_seen & 2*_PHASE_PROVED and not self._phase_seen & 2*_PHASE_RETRY and
                    64 <= horizon < _PHASE_BEFORE_DATE_RECIPE):
                self._phase_static_cost(result.stats, 2)
            if prefix_stats is None:
                return result
            stats = _merge_stats(result.stats, prefix_stats)
            if (offset == 1 and not warm and horizon >= 64 and self._phase_seen & (3*_PHASE_SHORT_CYCLE) and
                    result.status == 'UP_TO' and result.certificate == 'TOTAL_FLOW' and
                    not result.stats.get('literal_passes', 0)):
                # A cached total-flow jump may skip the original boundaries
                # that establish an already observed short numeric cycle.
                x, previous = list(values), self._key(values)
                check = 0
                for at in (2, 3):
                    _date_pass(self.program, x, self.outside)
                    check += 1
                    key = self._key(x)
                    if not x[stop] or key == previous:
                        discarded = _merge_stats(_probe_stats(result.stats), prefix_stats)
                        classified = _merge_stats(discarded, {'literal_passes': check})
                        return (Zero('FOUND', at, 'original-pass', classified) if not x[stop] else
                                Zero('NEVER', at, 'core-cycle', classified))
                    previous = key
                stats['probe_literal_passes'] = stats.get('probe_literal_passes', 0)+check
            return Zero(result.status, result.steps+offset, result.certificate, stats)

        if horizon < 64 and not self._classified:
            self.calls += 1
            result = self._run(values, horizon, stop, True, probe=False, warm=warm)
            return finish(Zero(result.status, result.first_zero if result.terminated else result.steps,
                               'core-cycle' if result.status == 'NEVER' else None, result.stats))
        cert = self.certificate()
        if cert is not None:
            return finish(self._run_abstract(values, horizon, stop, cert, warm=warm))
        self.calls += 1
        result = self._run(values, horizon, stop, True, probe=False, warm=warm)
        proof = ('slice' if result.stats.get('slice_proofs') else
                 'core-ray' if result.stats.get('ray_proofs') else 'core-cycle') if result.status == 'NEVER' else None
        return finish(Zero(result.status, result.first_zero if result.terminated else result.steps,
                           proof, result.stats))

    first_zero_until = run_bounded

    def first_zero_global(self, values, variable):
        """Exact global date/NEVER with a certified finite quotient, else None.

        This is a decision guarantee; the finite bound is not a speed bound.
        Finite-horizon rate and ladder certificates do not justify this API.
        """
        values, _, variable = self._input(values, 0, variable)
        if variable is None:
            raise ValueError('a termination variable is required')
        if not values[variable]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if variable not in self.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        extended = self._quadratic or self._geometric
        tried = []
        for plan in (self._linear, extended, self._next):
            if plan is not None:
                if (answer := plan.first_zero_global(values, variable)) is not None:
                    return answer
                tried.append(plan)
        branch = self._guard_branch(values, False)
        if branch is not None and branch[0]:
            child = branch[1]
            if (answer := child.first_zero_global(values, variable)) is not None:
                return answer
            tried.append(child)
        if local := self._face or self._four:
            if (answer := local.first_zero_global(values, variable)) is not None:
                return answer
            tried.append(local)
        if self._late and (answer := self._late.dates(values, None, variable)) is not None:
            return answer
        if self._late:
            tried.append(self._late)
        cert = self.certificate()
        if cert is None:
            return self._new_global(values, variable, tried)
        if not cert.global_bound:
            sliced = self._delta_slice()
            weights = cert.weights[0] if cert.method == 'ladder' else cert.weights
            if not sliced or any(not weights[v] for v in sliced[0]):
                return self._new_global(values, variable, tried)
            # The existing first potential is nonincreasing and positive on
            # every numerical coordinate. Outside it, all quantities have
            # the exact D0 Boolean transition, including nonmonotone masks.
            # The finite quotient need not be enumerated or sized in advance.
            return _slice_date(self.program, values, variable, sliced, 'CORE_BOUNDED')
        if self._classified > 3 and self._classified >> (variable+2) & 1:
            return Zero('NEVER', int(cert.kind == 'CORE_BOUNDED'), cert.kind,
                        {'literal_passes': 0})
        following = None
        if cert.kind == 'CORE_BOUNDED':
            following = list(values)
            one_pass(self.program, following)
            if not following[variable]:
                return Zero('FOUND', 1, cert.kind, {'literal_passes': 1})
            if self._key(following) == self._key(values):
                return Zero('NEVER', 1, cert.kind, {'literal_passes': 1})
        count = len(self.consumed)
        fuel = sum(cert.weights[v]*values[v] for v in self.consumed)
        large = self.width <= 64 and fuel.bit_length() > 128
        if large:
            if not self._classified & 2:
                self._classified = 3 | _lower_diagonal(self.program, self.width, self.consumed) << 2
            if self._classified >> (variable+2) & 1:
                passes = int(following is not None)
                return Zero('NEVER', passes, cert.kind, {'literal_passes': passes})
        outside_zero = (sum(value == 0 for value in values)-
                        sum(values[v] == 0 for v in self.consumed))
        if cert.kind == 'CORE_BOUNDED':
            from math import comb
            if large and fuel >= _CORE_BOUND_THRESHOLD and count >= 3:
                bound = (outside_zero+1)*_core_states(fuel, tuple(cert.weights[v] for v in self.consumed))
            else:
                states = 1
                for v in self.consumed:
                    states *= fuel//cert.weights[v]+1
                bound = (outside_zero+1)*min(states, comb(fuel+count, count))
        else:
            bound = (fuel+outside_zero+1) << count
        if following is None:
            result = self.run_bounded(values, bound, variable)
        else:
            result = self.run_bounded(tuple(following), bound-1, variable)
            stats = dict(result.stats)
            stats['literal_passes'] = stats.get('literal_passes', 0)+1
            result = Zero(result.status, result.steps+1, result.certificate, stats)
        return (Zero('NEVER', bound, cert.kind, result.stats)
                if result.status == 'UP_TO' else result)

    def _new_global(self, values, stop, tried=()):
        if self._phase is not None and self._phase.kind == 1:
            return self._phase_answer(values, None, stop)
        if self._phase_admitted(None) and self._phase is None and self._store is None:
            attempt = self._probe_phase(values, None, stop, True)
            if attempt.complete and attempt.status != 'UP_TO':
                self._accept_phase(attempt)
                return Zero(attempt.status, attempt.steps, 'dynamic-policy', attempt.stats)
            if attempt.values is None:
                answer = self._new_global_static(values, stop, tried)
                if answer is None:
                    return None
                return Zero(answer.status, answer.steps, answer.certificate,
                            _merge_stats(answer.stats, _probe_stats(attempt.stats)))
            answer = self._new_global_static(attempt.values, stop)
            if answer is None:
                return None
            self._accept_phase(attempt)
            return Zero(answer.status, attempt.steps+answer.steps, answer.certificate,
                        _merge_stats(attempt.stats, answer.stats))
        answer = self._new_global_static(values, stop, tried)
        if answer is None and len(self.program) <= 64 and self._phase_admitted(None):
            attempt = self._probe_phase(values, None, stop, True, ray_only=True)
            if attempt.complete and attempt.status != 'UP_TO':
                self._accept_phase(attempt)
                return Zero(attempt.status, attempt.steps, 'dynamic-policy', attempt.stats)
        return answer

    def _new_global_static(self, values, stop, tried=()):
        control = self._control_attempt(share_history=True)
        if self._linear not in tried and self.prepare_linear(_control=control):
            if (answer := self._linear.first_zero_global(values, stop)) is not None:
                return answer
        if self.prepare_phase(1):
            return self._phase_answer(values, None, stop)
        if (self._quadratic or self._geometric) not in tried and self.prepare_extended(_control=control):
            if (answer := (self._quadratic or self._geometric).first_zero_global(values, stop)) is not None:
                return answer
        if self.prepare_phase(2):
            return self._phase_answer(values, None, stop)
        if self._next not in tried and self.prepare_next(_control=control):
            if (answer := self._next.first_zero_global(values, stop)) is not None:
                return answer
        branch = self._guard_branch(values)
        if branch is not None and branch[0] and branch[1] not in tried:
            if (answer := branch[1].first_zero_global(values, stop)) is not None:
                return answer
        local = self._prepare_structural_suffix(control)
        if local is not None and local not in tried:
            if (answer := local.first_zero_global(values, stop)) is not None:
                return answer
        if self._late not in tried and self.prepare_late(_control=control):
            return self._late.dates(values, None, stop)
        return None

    def _run_abstract(self, values, horizon, stop, cert, details=False, *, try_accelerator=True, warm=0):
        from l0_calendar import BIG, abstract_pass, recover_finites, compile_word
        core = cert.kind == 'CORE_BOUNDED'
        threshold = cert.initial(values, horizon, self.program)
        consumed = frozenset(self.consumed) if core else None
        abstract = tuple((BIG if v not in consumed and value else value) if core else
                         BIG if value > threshold else value for v, value in enumerate(values))
        checkpoint, power, period = abstract, 1, 0
        at = 0
        stats = Counter()
        previous = ((0, 0, 0) if self._calendar is None else
                    (self._calendar.hits, self._calendar.proof_calls, self._calendar.declined))
        try_next = (try_accelerator and not self._next and (self._next_tried != _NEXT_MASK or self._structural_pending()) and
                    not cert.global_bound and horizon >= _LINEAR_MIN_REMAINING)
        try_guards = (try_accelerator and not (self._next or self._face or self._four) and self._guards is not False and
                      horizon >= _LINEAR_MIN_REMAINING)
        try_late = not details and self._late is None and horizon >= 1 << 32
        try_accelerator = try_accelerator and self._accelerator_pending(horizon, not details)
        control = None
        cooldown = 0
        preferred = 1
        sliced, checkpoint_slice = None, None
        track = details and self.width <= 16 and (self.width+1)**2 <= self.limits.cells
        recipes = [] if track else None
        origin = values if track and BIG in abstract else None
        checkpoint_recipe = 0

        def push(matrix, count, outputs=()):
            nonlocal recipes
            if recipes is None or not count:
                return
            if recipes and len(recipes) > checkpoint_recipe and recipes[-1][0] == matrix:
                old = recipes[-1]
                recipes[-1] = (matrix, old[1]+count, old[2] or outputs)
            elif len(recipes) < 128:
                recipes.append((matrix, count, outputs))
            else:
                recipes = None

        def track_transition(before):
            nonlocal origin
            if origin is None:
                if BIG not in abstract:
                    return False
                # Every coordinate of the preceding state is still exact.
                origin = before
            return True

        def scalar_recipe(before):
            if track_transition(before):
                word = compile_word(self.program, before, threshold, stop)
                push(word.matrix, 1)

        def prefix_stats(*, replay=False):
            prefix = _probe_stats(stats, calendar=True) if replay else dict(stats)
            if self._calendar is not None:
                for name, amount in zip(('hits', 'proofs', 'declined'),
                                        (self._calendar.hits-previous[0], self._calendar.proof_calls-previous[1],
                                         self._calendar.declined-previous[2])):
                    prefix[name] = prefix.get(name, 0)+amount
            return prefix

        def suffix_input():
            # The reader needs the concrete state when the abstraction has lost any magnitude.
            return (values, horizon, 0) if BIG in abstract else (abstract, horizon-at, at)

        def finish_tail(answer, offset, state=None, proof=None):
            qualified = _merge_stats(answer.stats, prefix_stats(replay=offset != at))
            result = Zero(answer.status, offset+answer.steps, proof, qualified)
            return (result, state, None) if details else result

        def finish(status, date, proof):
            result = Zero(status, date, proof, prefix_stats())
            if not details:
                return result
            replay = (origin, recipes, threshold) if origin is not None and recipes is not None else None
            return result, abstract, replay
        while at < horizon:
            remaining = horizon-at
            if try_accelerator and at+warm >= 32 and remaining >= 256:
                try_accelerator = False
                allow_linear = remaining >= _LINEAR_MIN_REMAINING
                if allow_linear and (try_next or try_late):
                    control = self._control_attempt(share_history=True)
                plan = self._prepare_accelerator(allow_linear, not details, _control=control, _sample=values)
                if plan is not None:
                    suffix_origin, tail, offset = suffix_input()
                    if details:
                        result = plan.run(suffix_origin, tail, stop)
                        if result is not None:
                            return finish_tail(result, offset, result.values)
                    elif (answer := self._prepared_date(plan, suffix_origin, tail, stop)) is not None:
                        return finish_tail(answer, offset, proof=answer.certificate)
            if try_next and stats['literal_passes'] >= 32 and remaining >= _LINEAR_MIN_REMAINING:
                try_next = False
                if control is None:
                    control = self._control_attempt(share_history=True)
                suffix_origin, tail, offset = suffix_input()
                if self.prepare_next(_control=control):
                    if details:
                        result = self._next_run(suffix_origin, tail, stop, False)
                        if result is not None:
                            return finish_tail(result, offset, result.values)
                    elif (answer := self._prepared_date(self._next, suffix_origin, tail, stop)) is not None:
                        return finish_tail(answer, offset, proof=answer.certificate)
                if (local := self._prepare_structural_suffix(control)) is not None:
                    if details and not local.date_only:
                        result = local.run(suffix_origin, tail, stop)
                        return finish_tail(result, offset, result.values)
                    if not details and (answer := self._prepared_date(local, suffix_origin, tail, stop)) is not None:
                        return finish_tail(answer, offset, proof=answer.certificate)
            if try_late and stats['literal_passes']+warm >= 32:
                try_late = False
                if self.prepare_late(_control=control):
                    suffix_origin, tail, offset = suffix_input()
                    answer = self._late.dates(suffix_origin, tail, stop)
                    if answer is not None:
                        return finish_tail(answer, offset, proof=answer.certificate)
            if control is not None and not try_next and not try_late:
                control = None
            # A scalar small query should not pay symbolic cooking. The core
            # route already discards every irrelevant exterior magnitude.
            if not core and remaining >= 64 and not cooldown and (self._calendar is not None or self._admission()):
                candidate = self._calendar_candidate(abstract, threshold, stop, remaining,
                                                     stats, preferred)
                if candidate is not None:
                    record, synthetic, mask, terminal, count = candidate
                    word = record.word
                    if not details:
                        if terminal is not None and terminal[1][0] == 'stop':
                            advanced = count*word.phases+terminal[1][1]+1
                            stats['jumped_passes'] += advanced
                            return finish('FOUND', at+advanced, cert.kind)
                        if terminal is None and count*word.phases == remaining:
                            stats['jumped_passes'] += remaining
                            return finish('UP_TO', horizon, cert.kind)
                    if count:
                        before = abstract
                        abstract = recover_finites(word, synthetic, count, mask, threshold,
                                                   stats, record.outputs)
                        advanced = count*word.phases
                        at += advanced
                        if recipes is not None and track_transition(before):
                            push(word.matrix, count, record.outputs)
                        stats['jumped_passes'] += advanced
                        if count >= 2:
                            preferred = word.phases
                            if preferred > 1:
                                stats['calendar_phase_jumps'] += 1
                        checkpoint, power, period = abstract, 1, 0
                        checkpoint_slice = None
                        checkpoint_recipe = 0 if recipes is None else len(recipes)
                    if terminal is None:
                        # A tail shorter than this word is processed freshly.
                        if at == horizon:
                            break
                        cooldown = 1
                        continue
                    # Replay complete critical phases using the actual policy;
                    # tag_step returned the mask at START of this word.
                    for _ in range(terminal[1][1]+1):
                        before = abstract
                        abstract = abstract_pass(self.program, abstract, threshold)
                        if recipes is not None:
                            scalar_recipe(before)
                        at += 1
                        stats['literal_passes'] += 1
                        if stop is not None and abstract[stop] == 0:
                            return finish('FOUND', at, cert.kind)
                    checkpoint, power, period = abstract, 1, 0
                    checkpoint_slice = None
                    checkpoint_recipe = 0 if recipes is None else len(recipes)
                    cooldown = 0 if count > 8 else 32
                    continue
                cooldown = 32
            if try_guards and remaining >= _LINEAR_MIN_REMAINING and stats['literal_passes']+warm >= 32:
                try_guards = False
                suffix_origin, tail, offset = suffix_input()
                result = self._guard_run(suffix_origin, tail, stop, not details, cook=True)
                if result is not None:
                    return finish_tail(result, offset, result.values)
            before = abstract
            abstract = abstract_pass(self.program, abstract, threshold, consumed)
            if recipes is not None:
                scalar_recipe(before)
            at += 1
            stats['literal_passes'] += 1
            cooldown = max(0, cooldown-1)
            if stop is not None and abstract[stop] == 0:
                return finish('FOUND', at, cert.kind)
            period += 1
            if not details and at+warm >= 32 and horizon-at >= 256:
                if sliced is None:
                    sliced = self._delta_slice()
                if sliced:
                    if checkpoint_slice is None:
                        checkpoint_slice = _slice_key(sliced, checkpoint)
                    current = _slice_key(sliced, abstract)
                    if all(v is not BIG for v in (*checkpoint_slice[0], *current[0])):
                        repeated = current == checkpoint_slice
                        if not repeated and at & 31 == 0:
                            pivot = _ray_pivot(checkpoint_slice, sliced[1])
                            repeated = pivot >= 0 and _ray_scale(current, checkpoint_slice, sliced[1], pivot)
                        if repeated:
                            stats['slice_proofs'] += 1
                            return finish('NEVER', at, cert.kind+'-slice')
            if abstract == checkpoint:
                # A repeated exact numeric core also proves an unbounded
                # cycle under a horizon-scoped threshold. Any remaining BIG
                # values are never consumed, so only their permanent positive
                # guard flags can affect this deterministic core.
                proved_cycle = (cert.global_bound or
                                all(abstract[v] is not BIG for v in self.consumed))
                if not details:
                    return finish('NEVER' if proved_cycle else 'UP_TO',
                                  at if proved_cycle else horizon, cert.kind+'-cycle')
                skipped = ((horizon-at)//period)*period
                if skipped and track and BIG not in abstract:
                    recipes, origin = [], None
                elif skipped and recipes is not None:
                    try:
                        product = identity(self.width+1)
                        for matrix, count, _ in recipes[checkpoint_recipe:]:
                            power_matrix = _small_matrix_power(matrix, count, self.limits)
                            product = matmul(power_matrix, product)
                            if any(abs(v).bit_length() > self.limits.coefficient_bits
                                   for row in product for v in row):
                                raise OverflowError
                        push(product, skipped//period)
                    except OverflowError:
                        recipes = None
                at += skipped
                stats['jumped_passes'] += skipped
                # Only exact finite final states are consumed by full-state
                # callers today. BIG survivors request the exact main kernel.
                checkpoint, power, period = abstract, 1, 0
                checkpoint_slice = None
                checkpoint_recipe = 0 if recipes is None else len(recipes)
                if at == horizon:
                    return finish('NEVER' if stop is not None and proved_cycle else 'UP_TO',
                                  at, cert.kind+'-cycle')
            if period == power:
                checkpoint, power, period = abstract, power*2, 0
                checkpoint_slice = None
                checkpoint_recipe = 0 if recipes is None else len(recipes)
        return finish('UP_TO', horizon, cert.kind)

    def export(self):
        if not self._classified:
            bounds = (0,)
        elif self._certificate is None:
            bounds = (1,)
        else:
            cert = self._certificate
            kind = 3 if cert.method == 'rate' else 4 if cert.method == 'ladder' else (
                'D0', 'TOTAL_FLOW', 'CORE_BOUNDED').index(cert.kind)
            bounds = (2, kind, cert.weights,
                      ('structural', 'OR', 'integer', 'rate', 'ladder').index(cert.method))
        calendar = (1, (), (), ()) if self._calendar is None else self._calendar.export()
        numeric = ((2, self.width, self.limits.tuple(), (), (), ())
                   if self._store is None else self._store.export())
        flat = (0,) if self._flat is None else (1,) if self._flat is False else (2, self._flat.export())
        if self._phase or self._quadratic or self._geometric or self._next:
            phase = ((self._phase.kind, self._phase.prefix, self._phase.weights)
                     if self._phase else (0, 0, ()))
            payload = (numeric, bounds, calendar, flat, (self._linear.depth if self._linear else 0,),
                       (*phase, self._quadratic.depth if self._quadratic else 0,
                        self._geometric.depth if self._geometric else 0))
            if self._next:
                return (7, *payload, (self.next_stage, self.next_depth, self._next.kind))
            return (6, *payload)
        if self._linear:
            return (5, numeric, bounds, calendar, flat, (self._linear.depth,))
        return (4, numeric, bounds, calendar, flat)

    def load(self, data):
        if ((self._store is not None and (self._store.root or self._store.nodes or self._store.leaves)) or
                self._calendar is not None or self._flat is not None or self._linear_tried or
                self._phase_tried or self._extended_tried or self._next or self._next_tried or
                self._guards or self._face or self._four or self._late):
            raise ValueError('L0 snapshot requires an empty plan')
        ledger = self._ledger
        staged = None if ledger is None else ledger.stage()
        prepared = type(self)(self.program, self.width, pool=self.pool,
                              ledger=staged, limits=self.limits)
        prepared._load(data)
        # Keep already charged runtime-only date readers across snapshot installation.
        prepared._stop_prefix = self._stop_prefix
        prepared._emission_date = self._emission_date
        if ledger is not None:
            delta = ledger.commit_stage(staged)
            if delta:
                self._record(delta, persisted=False)
            prepared._ledger = ledger
            if prepared._store is not None:
                prepared._store.ledger = ledger
                prepared._store.proofs = ledger.proofs
                prepared._store._intern = ledger._intern
            if prepared._calendar is not None:
                prepared._calendar.ledger = ledger
            if prepared._flat:
                prepared._flat._ledger = ledger
        for name in self.__slots__:
            setattr(self, name, getattr(prepared, name))
        return self

    def _load(self, data):
        if isinstance(data, (tuple, list)) and data and (len(data), data[0]) in (
                (4, 3), (5, 4), (6, 5), (7, 6), (8, 7)):
            self._load_numeric(data[1])
            bounds = data[2]
            if bounds == (0,):
                pass
            elif bounds == (1,):
                self._classified = True
            elif len(bounds) == 4 and bounds[0] == 2:
                from l0_bounds import Certificate, check
                if (type(bounds[1]) is not int or not 0 <= bounds[1] <= 4 or
                        type(bounds[3]) is not int or not 0 <= bounds[3] <= 4 or
                        (bounds[1] == 4 and (len(bounds[2]) != 2 or any(len(w) != self.width for w in bounds[2]))) or
                        (bounds[1] != 4 and len(bounds[2]) != self.width)):
                    raise ValueError('invalid persisted L0 domain')
                kind = ('D0', 'TOTAL_FLOW', 'CORE_BOUNDED', 'TOTAL_FLOW', 'TOTAL_FLOW')[bounds[1]]
                method = ('structural', 'OR', 'integer', 'rate', 'ladder')[bounds[3]]
                if (bounds[1] in (3, 4) and bounds[3] != bounds[1] or
                        bounds[1] not in (3, 4) and bounds[3] in (3, 4)):
                    raise ValueError('L0 domain and flow scope disagree')
                weights = tuple(map(tuple, bounds[2])) if bounds[1] == 4 else tuple(bounds[2])
                if (kind == 'D0' and (any(weights) or any(len(s) == 2 for s, _, _ in self.program)) or
                        kind != 'D0' and not check(self.program, weights, kind, method)):
                    raise ValueError('invalid persisted L0 potential')
                self._certificate, self._classified = Certificate(kind, weights, method), True
            else:
                raise ValueError('invalid persisted L0 analysis state')
            from l0_calendar import Store as CalendarStore
            if data[3] != (1, (), (), ()):
                self._calendar = CalendarStore(self.program, self.width, self.limits, self._ledger)
                self._calendar.restore(data[3])
            if data[0] >= 4:
                flat = data[4]
                if flat == (0,):
                    pass
                elif flat == (1,):
                    self._flat = False
                elif len(flat) == 2 and flat[0] == 2:
                    from l0_flat import FlatPlan
                    prepared = FlatPlan.restore(self.program, self.width, flat[1])
                    if prepared.certificate == self._certificate:
                        prepared.certificate = self._certificate
                    nodes = len(prepared.nodes)+len(prepared.control.regions)+len(prepared.cycles)
                    size = _retained_size(prepared, (self.program, self._certificate, self.limits))
                    if not self._reserve_prepared(nodes, size):
                        raise ValueError('flat L0 snapshot exceeds shared memory budget')
                    prepared.bind_ledger(self._ledger)
                    self._flat = prepared
                else:
                    raise ValueError('invalid flat L0 cache state')
            if data[0] >= 5:
                depth = _linear_depth(data)
                if depth and not self.prepare_linear(depth=depth):
                    raise ValueError('linear L0 proof no longer admitted within the profile')
            if data[0] >= 6:
                kind, prefix, weights, quadratic, geometric = _extensions(data)
                if kind and not self.prepare_phase(kind, stored=(prefix, weights)):
                    raise ValueError('invalid or unaffordable L0 phase proof')
                for variant, depth in ((2, quadratic), (3, geometric)):
                    if depth and not self.prepare_extended(depth, variant):
                        raise ValueError('extended L0 proof no longer admitted within the profile')
            if data[0] == 7:
                stage, depth, kind = _next_recipe(data)
                if self.prepare_next(stage, depth) != kind:
                    raise ValueError('L0 next proof no longer admitted within the profile')
        else:
            self._load_numeric(data)
        cert = self._certificate
        if (self.width <= 64 and cert is not None and cert.global_bound and
                cert.kind in ('TOTAL_FLOW', 'CORE_BOUNDED')):
            # Optional metadata is reconstructed from the checked Word and
            # potential, not trusted from the unchanged snapshot format.
            self._classified = 3 | _lower_diagonal(self.program, self.width, self.consumed) << 2
        return self

    def _load_numeric(self, data):
        if (len(data) == 6 and data[0] == 2 and data[1] == self.width and
                tuple(data[2]) == self.limits.tuple() and not data[3] and not data[4] and not data[5]):
            return
        self.store.restore(data)

    @classmethod
    def restore(cls, program, width, snapshot, *, pool=None, ledger=None):
        numeric = snapshot[1] if (len(snapshot), snapshot[0]) in (
            (4, 3), (5, 4), (6, 5), (7, 6), (8, 7)) else snapshot
        try:
            limits = Limits(*numeric[2])
        except (TypeError, IndexError) as exc:
            raise ValueError('invalid L0 snapshot profile') from exc
        return cls(program, width, pool=pool, ledger=ledger, limits=limits).load(snapshot)


Plan = GenericPlan


def _retained_size(value, exclude=()):
    """Conservative unique Python graph size, excluding code and class globals."""
    seen, total = set(), 0
    for charging, roots in ((False, exclude), (True, (value,))):
        todo = list(roots)
        while todo:
            item = todo.pop()
            at = id(item)
            if at in seen or callable(item):
                continue
            seen.add(at)
            if charging:
                total += getsizeof(item)
            if isinstance(item, dict):
                todo.extend(item.keys())
                todo.extend(item.values())
            elif isinstance(item, (tuple, list, set, frozenset)):
                todo.extend(item)
            else:
                slots = getattr(type(item), '__slots__', ())
                if isinstance(slots, str):
                    slots = (slots,)
                todo.extend(getattr(item, name) for name in slots if hasattr(item, name))
    return total


def _small_matrix_power(matrix, count, limits):
    result = identity(len(matrix))
    work = 0
    while count:
        work += len(matrix)**3
        if work > limits.work:
            raise OverflowError
        if count & 1:
            result = matmul(matrix, result)
            if any(abs(v).bit_length() > limits.coefficient_bits for row in result for v in row):
                raise OverflowError
        count >>= 1
        if count:
            matrix = matmul(matrix, matrix)
            if any(abs(v).bit_length() > limits.coefficient_bits for row in matrix for v in row):
                raise OverflowError
    return result


def _replay_live(initial, abstract, recipes, threshold, *, cap=None):
    """Reconstruct surviving BIG outputs after discarding dead ancestors.

    A single matrix pass or a scalar clock has known input readers. Only
    outputs that require matrix powering need the conservative support closure.
    """
    desired = tuple(i for i, value in enumerate(abstract) if value is None)
    slices = []
    for matrix, count, outputs in reversed(recipes):
        if count == 1:
            slices.append((desired, (), ()))
            desired = tuple(sorted({j for i in desired for j, coefficient in enumerate(matrix[i])
                                    if coefficient}))
            continue
        missing, inputs = [], set()
        for i in desired:
            clock = outputs[i] if outputs and i < len(outputs) else None
            if clock is None or count < clock.warm:
                missing.append(i)
                continue
            blocks, phase = divmod(count-clock.warm, clock.period)
            inputs.update(j for j, coefficient in enumerate(clock.bases[phase]) if coefficient)
            if blocks:
                inputs.update(j for j, coefficient in enumerate(clock.drifts[phase]) if coefficient)
        live = set(missing)
        todo = missing.copy()
        for target in todo:
            for source, value in enumerate(matrix[target]):
                if value and source not in live:
                    live.add(source)
                    todo.append(source)
        slices.append((desired, tuple(missing), tuple(sorted(live))))
        desired = tuple(sorted(live | inputs))
    current = (*initial, threshold)
    limit = _INTEGER_BITS.get()
    last = len(slices)-1
    for stage, ((matrix, count, outputs), (desired, missing, columns)) in enumerate(
            zip(recipes, reversed(slices))):
        stage_cap = cap if cap is not None else limit or None
        following = [0]*len(matrix)
        if count == 1:
            for i in desired:
                following[i] = dot(matrix[i], current)
        else:
            if missing:
                projected = tuple(tuple(matrix[i][j] for j in columns) for i in columns)
                inputs = tuple(current[v] for v in columns)
                positive_final = (stage == last and min(inputs, default=0) >= 0 and
                                  all(value >= 0 for row in projected for value in row))
                if positive_final and limit and (cap is None or limit <= cap):
                    values = _bounded_affine_power(projected, count, inputs, limit)
                    if values is None:
                        # An oversized matrix coefficient may have no live
                        # contribution. Only overflow in a needed final
                        # coordinate proves that the request itself fails.
                        values = _clipped_positive_power(projected, count, inputs, limit)
                        if any(values[columns.index(i)] is None for i in missing):
                            raise NumericLimitExceeded()
                elif stage_cap is not None:
                    values = _bounded_affine_power(projected, count, inputs, stage_cap)
                    if values is None:
                        return None
                else:
                    values = power_apply(projected, count, inputs)
                for i in missing:
                    following[i] = values[columns.index(i)]
            if len(missing) < len(desired):
                for i in desired:
                    if i not in missing:
                        value = outputs[i].value(current, count, cap=stage_cap)
                        if value is None:
                            return None
                        following[i] = value
        if stage_cap is not None and any(value.bit_length() > stage_cap for value in following):
            return None
        current = following
    result = tuple(current[i] if value is None else value for i, value in enumerate(abstract))
    if any(v < 0 for v in result):
        raise AssertionError('negative exact L0 replay output')
    return check_state_bits(result)


def _version3(data):
    if (len(data), data[0]) in ((7, 6), (8, 7)):
        _linear_depth(data)
        _extensions(data)
        _next_recipe(data)
        return data
    if len(data) == 6 and data[0] == 5:
        _linear_depth(data)
        return data
    if len(data) == 5 and data[0] == 4:
        return data
    if len(data) == 4 and data[0] == 3:
        return (4, *data[1:], (0,))
    if data[0] == 1 and len(data) == 5:
        data = (2, *data[1:], (0,)*len(data[3]))
    if data[0] != 2 or len(data) != 6:
        raise ValueError('unknown L0 snapshot version')
    return (4, data, (0,), (1, (), (), ()), (0,))


def _linear_depth(data):
    linear = data[5]
    if (not isinstance(linear, (tuple, list)) or len(linear) != 1 or
            type(linear[0]) is not int or linear[0] not in ((0, 1, 2) if data[0] >= 6 else (1, 2))):
        raise ValueError('invalid linear L0 cache state')
    return linear[0]


def _extensions(data):
    if data[0] < 6:
        return (0, 0, (), 0, 0)
    extension = data[6]
    if not isinstance(extension, (tuple, list)) or len(extension) != 5:
        raise ValueError('invalid L0 extended cache state')
    kind, prefix, weights, quadratic, geometric = extension
    if (any(type(v) is not int for v in (kind, prefix, quadratic, geometric)) or
            kind not in (0, 1, 2) or prefix < 0 or quadratic not in (0, 1, 2) or
            geometric not in (0, 1, 2) or type(weights) is not tuple or
            (not kind and (prefix or weights)) or (kind and not weights) or
            (data[0] == 6 and not (kind or quadratic or geometric))):
        raise ValueError('invalid L0 extended cache state')
    if any(type(row) is not tuple or any(type(w) is not int or not 0 <= w <= 16 for w in row)
           for row in weights):
        raise ValueError('invalid L0 phase weights')
    return tuple(extension)


def _next_recipe(data):
    return _validate_next_recipe(data[7]) if data[0] >= 7 else ()


def _validate_next_recipe(recipe):
    if (not isinstance(recipe, (tuple, list)) or len(recipe) != 3 or
            any(type(value) is not int for value in recipe)):
        raise ValueError('invalid L0 next cache state')
    stage, depth, kind = recipe
    if (not 1 <= stage <= _NEXT_STAGES or kind not in (1, 2, 3) or
            depth not in ((3,) if stage == 4 else (1, 2, 3) if stage >= 5 else (1, 2)) or
            stage in (1, 3, 5, 6) and kind != 3):
        raise ValueError('invalid L0 next cache recipe')
    return tuple(recipe)


def _remaining_blocks(blocks, leaves):
    """Subtract known leaves from negative prefixes, retaining all other holes."""
    leaves = set(leaves)
    prefixes = {leaf[:i] for leaf in leaves for i in range(len(leaf)+1)}
    out = set()
    for block in blocks:
        if any(block[:i] in leaves for i in range(len(block)+1)):
            continue
        todo = [block]
        while todo:
            prefix = todo.pop()
            if prefix in leaves:
                continue
            if prefix not in prefixes:
                out.add(prefix)
                continue
            todo.extend((prefix+(False,), prefix+(True,)))
    result = []
    for prefix in sorted(out, key=lambda x: (len(x), x)):
        if not any(prefix[:len(previous)] == previous for previous in result):
            result.append(prefix)
    return tuple(result)


def _calendar_flatten(data):
    if (len(data), data[0]) not in ((4, 1), (5, 2)):
        raise ValueError('invalid calendar snapshot')
    roots, nodes, records = data[1:4]
    out = {}
    identities = {}
    for key, root in roots:
        key = tuple(key)
        forms, leaves, blocked = {}, {}, set()
        todo = [(root, ())]
        seen = set()
        while todo:
            link, prefix = todo.pop()
            if link == 0:
                continue
            if link == -1:
                blocked.add(prefix)
            elif link < -1:
                if -link-2 >= len(records):
                    raise ValueError('invalid calendar leaf link')
                choices, proof = records[-link-2]
                leaves[prefix] = tuple(choices), int(proof)
                identities[-link-2] = key, prefix
            else:
                if link > len(nodes) or link in seen:
                    raise ValueError('cyclic calendar snapshot')
                seen.add(link)
                form, left, right = nodes[link-1]
                forms[prefix] = tuple(form)
                todo.extend(((left, prefix+(False,)), (right, prefix+(True,))))
        if key in out:
            raise ValueError('duplicate calendar context')
        out[key] = forms, leaves, blocked
    orbits = {}
    if data[0] == 2:
        for ident, signs, graph in data[4]:
            if ident not in identities:
                raise ValueError('unknown calendar orbit word')
            key, prefix = identities[ident]
            orbit_key = key, prefix, tuple(signs)
            if orbit_key in orbits:
                raise ValueError('duplicate calendar orbit')
            orbits[orbit_key] = graph
    return out, orbits


def _merge_calendars(left, right):
    contexts, orbits = _calendar_flatten(left)
    right_contexts, right_orbits = _calendar_flatten(right)
    from l0_orbits import merge_snapshots as merge_orbits
    for key, graph in right_orbits.items():
        orbits[key] = merge_orbits(orbits[key], graph) if key in orbits else graph
    for key, (forms, leaves, blocked) in right_contexts.items():
        if key not in contexts:
            contexts[key] = forms, leaves, blocked
            continue
        old_forms, old_leaves, old_blocks = contexts[key]
        for prefix, form in forms.items():
            if prefix in old_forms and old_forms[prefix] != form:
                raise ValueError('conflicting calendar decision forms')
            old_forms[prefix] = form
        for prefix, record in leaves.items():
            if prefix in old_leaves:
                previous = old_leaves[prefix]
                if previous[0] != record[0]:
                    raise ValueError('conflicting original calendar PCs')
                record = record[0], max(previous[1], record[1])
            old_leaves[prefix] = record
        old_blocks.update(blocked)
    roots, nodes, records, identities = [], [], [], {}
    for key, (forms, leaves, blocked) in sorted(contexts.items()):
        if any(prefix in forms for prefix in leaves):
            raise ValueError('calendar leaf conflicts with a branch')
        blocked = _remaining_blocks(blocked, leaves)
        links = {prefix: -1 for prefix in blocked}
        for prefix, record in sorted(leaves.items()):
            identities[key, prefix] = len(records)
            records.append(record)
            links[prefix] = -len(records)-1
        for prefix in sorted(forms, key=lambda x: (-len(x), x)):
            nodes.append((forms[prefix], links.get(prefix+(False,), 0), links.get(prefix+(True,), 0)))
            links[prefix] = len(nodes)
        roots.append((key, links.get((), 0)))
    epochs = tuple((identities[key, prefix], signs, graph)
                   for (key, prefix, signs), graph in sorted(orbits.items()))
    return (2, tuple(roots), tuple(nodes), tuple(records), epochs)


def merge_snapshots(left, right, program=None, width=None):
    """Lossless declarative union. Optional original word validates all proofs.

    A union that exceeds its admission profile is rejected, rather than
    silently dropping accepted knowledge. SQLite can then roll back atomically.
    """
    left, right = _version3(left), _version3(right)
    a, b = left[1], right[1]
    if a[1:3] != b[1:3]:
        raise ValueError('incompatible L0 snapshot profiles')
    leaves = {}
    for data in (a, b):
        if len(data[3]) != len(data[5]):
            raise ValueError('invalid L0 proof-state count')
        for choices, state in zip(data[3], data[5]):
            if (type(state) is not int or state not in (0, 1, 2) or
                    any(type(v) not in (int, bool) or v not in (0, 1) for v in choices)):
                raise ValueError('invalid merged L0 decision or proof state')
            choices = tuple(bool(v) for v in choices)
            previous = leaves.get(choices, 0)
            leaves[choices] = 1 if 1 in (state, previous) else max(state, previous)
    choices = tuple(sorted(leaves))
    if any(leaf[:i] in leaves for leaf in choices for i in range(len(leaf))):
        raise ValueError('L0 leaf is also a branch')
    blocked = _remaining_blocks((*a[4], *b[4]), choices)
    numeric = (2, a[1], a[2], choices, blocked, tuple(leaves[x] for x in choices))
    bounds = left[2]
    if bounds[0] in (0, 1):
        bounds = right[2] if right[2][0] >= bounds[0] else bounds
    elif right[2][0] == 2 and bounds != right[2]:
        other = right[2]
        if not bounds[1] or not other[1]:
            raise ValueError('conflicting D0 domain')
        bounds = min(bounds, other)
    flat = left[4]
    other = right[4]
    if flat[0] < other[0]:
        flat = other
    elif flat[0] == other[0] == 2 and flat != other:
        a_flat, b_flat = flat[1], other[1]
        if a_flat[0] not in (2, 3) or b_flat[0] not in (2, 3) or a_flat[1:3] != b_flat[1:3]:
            raise ValueError('incompatible flat L0 cache profiles')
        leaf_ids = tuple(sorted(set(a_flat[3]) | set(b_flat[3])))
        cycle_ids = tuple(sorted(set(a_flat[4]) | set(b_flat[4])))
        leaf_mask = (0 if a_flat[0] == 2 else a_flat[5]) | (0 if b_flat[0] == 2 else b_flat[5])
        cycle_mask = (0 if a_flat[0] == 2 else a_flat[6]) | (0 if b_flat[0] == 2 else b_flat[6])
        for at in leaf_ids:
            leaf_mask &= ~(1 << at)
        for at in cycle_ids:
            cycle_mask &= ~(1 << at)
        flat = (2, (3, a_flat[1], a_flat[2], leaf_ids, cycle_ids, leaf_mask, cycle_mask))
    a_linear = _linear_depth(left) if left[0] >= 5 else 0
    b_linear = _linear_depth(right) if right[0] >= 5 else 0
    if a_linear and b_linear and a_linear != b_linear:
        raise ValueError('conflicting linear L0 control depth')
    linear = a_linear or b_linear
    calendar = _merge_calendars(left[3], right[3])
    ext_l, ext_r = _extensions(left), _extensions(right)
    phase = min((ext[:3] for ext in (ext_l, ext_r) if ext[0]), default=(0, 0, ()))
    depths = []
    for a_depth, b_depth in zip(ext_l[3:], ext_r[3:]):
        if a_depth and b_depth and a_depth != b_depth:
            raise ValueError('conflicting extended L0 control depth')
        depths.append(a_depth or b_depth)
    recipe = min(filter(None, (_next_recipe(left), _next_recipe(right))), default=())
    if recipe:
        result = (7, numeric, bounds, calendar, flat, (linear,), (*phase, *depths), recipe)
    elif phase[0] or any(depths):
        result = (6, numeric, bounds, calendar, flat, (linear,), (*phase, *depths))
    else:
        result = (5, numeric, bounds, calendar, flat, (linear,)) if linear else (4, numeric, bounds, calendar, flat)
    if program is not None:
        GenericPlan.restore(program, a[1] if width is None else width, result, ledger=Ledger())
    else:
        prefixes = {leaf[:i] for leaf in choices for i in range(len(leaf))}
        if len(prefixes) > a[2][0]:
            raise ValueError('merged L0 snapshot exceeds node budget')
    return result
