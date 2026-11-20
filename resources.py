"""Finite-supply certificates and exact debit blocks over ordinary matrices.

Only support edges and exact operators are durable. Fuel thresholds, capped
arithmetic and signs of numeric differences always belong to the query.
"""
from dataclasses import dataclass
from collections.abc import Sequence
from itertools import chain, islice
from math import comb, factorial, isqrt, lcm, log

from finite_delta import closure
from nonrenewable import _mask
from d0 import _EMPTY_MATRIX_CACHE, _Masks, np
from d0_guarded import _add
from d0_small_power import (_INTEGER_BITS, NumericLimitExceeded, binomial_exceeds_bits,
                            bounded_binomial, bounded_product, check_integer_bits,
                            check_state_bits, checked_power)


def eligible(program, finite=None):
    finite = frozenset(closure(program) if finite is None else finite)
    bad = {v for pc, (_, _, targets) in enumerate(program) if pc not in finite for v in targets}
    return all(any(v not in bad for v in sources)
               for sources, _, _ in program if len(sources) == 2)


def _profile(program, width):
    finite = frozenset(closure(program))
    bad = {v for pc, (_, _, targets) in enumerate(program) if pc not in finite for v in targets}
    resources = set()
    for sources, _, _ in program:
        if len(sources) == 2 and not resources.intersection(sources):
            available = set(sources)-bad
            if not available:
                raise ValueError('delta lacks a certified finite source')
            resources.add(min(available))
    # Quantitative fuel depends only on numeric ancestors of the selected
    # reserves. Read-only guards and unrelated finite outputs contribute bits,
    # not mass; a huge guard must not inflate every capped arithmetic operand.
    predecessors = {}
    for sources, _, targets in program:
        for target in targets:
            predecessors.setdefault(target, []).append(sources)
    needed, pending = set(resources), list(resources)
    for target in pending:
        for sources in predecessors.get(target, ()):
            for source in sources:
                if source not in needed:
                    needed.add(source)
                    pending.append(source)
    successors = {v: set() for v in needed}
    rows = {v: [] for v in needed}
    for sources, _, targets in program:
        following = tuple(t for t in targets if t in needed)
        for source in sources:
            if source in needed:
                rows[source].append(following)
                successors[source].update(following)
    parents = {v: [] for v in needed}
    for source, targets in successors.items():
        for target in targets:
            parents[target].append(source)
    remaining = {v: len(targets) for v, targets in successors.items()}
    pending = [v for v, count in remaining.items() if not count]
    weights = [0]*width
    for variable in pending:
        weights[variable] = max(1, max((sum(weights[t] for t in targets)
                                       for targets in rows[variable]), default=0))
        for parent in parents[variable]:
            remaining[parent] -= 1
            if not remaining[parent]:
                pending.append(parent)
    if len(pending) != len(needed):
        raise ValueError('cyclic finite-supply certificate')
    return tuple(sorted(resources)), tuple(weights)


def _sparse(row):
    return tuple((i, value) for i, value in enumerate(row) if value)


def _debit(row, values, limit=0):
    if not row:
        return 0
    if len(row) == 1:
        j, c = row[0]
        if c == 1 and not limit:
            return values[j]
        return bounded_product(c, values[j], limit) if limit else c*values[j]
    if not limit:
        return sum(c*values[j] for j, c in row)
    result = sum(bounded_product(c, values[j], limit) for j, c in row)
    if result.bit_length() > limit:
        raise NumericLimitExceeded()
    return result


def _power_cap(base, exponent, cap):
    if not exponent:
        return 1
    if base < 2:
        return base
    if base >= cap or exponent*(base.bit_length()-1) >= cap.bit_length():
        return cap
    return min(pow(base, exponent), cap)


def _ceil_log(base, target):
    if target <= 1:
        return 0
    if base >= target:
        return 1
    if not base & (base-1):
        return ((target-1).bit_length()+base.bit_length()-2)//(base.bit_length()-1)
    low, high = 0, (target.bit_length()+base.bit_length()-2)//(base.bit_length()-1)
    if target.bit_length() >= 128:
        # A logarithm proposes a point; the two adjacent powers certify it.
        guess = max(1, min(high, int(log(target)/log(base))))
        power = pow(base, guess)
        if power < target:
            if power*base >= target:
                return guess+1
            low = guess+1
        else:
            if power//base < target:
                return guess
            high = guess-1
    while low+1 < high:
        middle = (low+high)//2
        if pow(base, middle) >= target:
            high = middle
        else:
            low = middle
    return high


def _series(coefficients, count, cap=None, *, date=False):
    limit = 0 if date or cap is not None else _INTEGER_BITS.get()
    if (limit or cap is not None) and any(c < 0 for c in coefficients):
        # Signed terms can cancel, so only the exact total decides.
        total = sum(c*comb(count, j+1) for j, c in enumerate(coefficients) if c and count > j)
        return min(total, cap) if cap is not None else check_integer_bits(total)
    total = 0
    for j, c in enumerate(coefficients):
        if c and count > j:
            if cap is not None:
                remaining = cap-total
                if c > 0 and (remaining <= c or binomial_exceeds_bits(
                        count, j+1, ((remaining-1)//c).bit_length())):
                    return cap
            elif limit and binomial_exceeds_bits(count, j+1, limit-c.bit_length()+1):
                raise NumericLimitExceeded()
            total += c*comb(count, j+1)
            if cap is not None:
                if total >= cap:
                    return cap
            elif limit and total.bit_length() > limit:
                raise NumericLimitExceeded()
    return total


def _ceil_root(number, degree):
    if degree == 1 or number < 2:
        return number
    if degree == 2:
        root = isqrt(number)
        return root+(root*root < number)
    root = 1 << ((number.bit_length()+degree-1)//degree)
    while True:
        following = ((degree-1)*root+number//pow(root, degree-1))//degree
        if following >= root:
            return root+(pow(root, degree) < number)
        root = following


def _crossing(recipe, row, values, remaining):
    """First cycle crossing from a proved scalar observer, using integers."""
    initial = _debit(row, values)
    if type(recipe) is int:
        if not initial:
            return None
        if initial >= remaining:
            return 1
        if not recipe:
            return None
        if recipe == 1:
            return (remaining+initial-1)//initial
        return _ceil_log(recipe, 1+(remaining*(recipe-1)+initial-1)//initial)
    coefficients = tuple(_debit(row, values) for row in recipe)
    while coefficients and not coefficients[-1]:
        coefficients = coefficients[:-1]
    if not coefficients:
        return None
    if len(coefficients) == 1:
        return (remaining+coefficients[0]-1)//coefficients[0]
    if len(coefficients) == 2:
        a, b = coefficients
        linear = 2*a-b
        count = max(0, (isqrt(linear*linear+8*b*remaining)-linear)//(2*b))
        return count+(_series(coefficients, count, remaining, date=True) < remaining)
    # Choose one positive term by its power-of-two bound, then take its exact root.
    best = None
    for j, c in enumerate(coefficients, 1):
        if c:
            needed = (remaining*factorial(j)+c-1)//c
            exponent = ((needed-1).bit_length()+j-1)//j
            upper = j-1+(1 << exponent)
            if best is None or upper < best[0]:
                best = upper, j, needed
    _, degree, needed = best
    count = degree-1+_ceil_root(needed, degree)
    # Discrete convexity keeps each Newton step at or above the first crossing.
    while True:
        total = _series(coefficients, count, date=True)
        slope = sum(c*comb(count-1, j) for j, c in enumerate(coefficients) if c and count > j)
        step = (total-remaining)//slope
        if not step:
            return count
        count -= step


def _first_geometric_crossing(gain, fuel, initial, debit):
    # For a residual r and first debit c, the threshold for gain**n is
    # 1 + ceil(r*(gain-1)/c). Only the smallest threshold matters.
    factor = gain-1
    threshold = min((((f-d)*factor-1)//c for f, d, c in zip(fuel, initial, debit) if f and c),
                    default=None)
    return None if threshold is None else _ceil_log(gain, threshold+2)


def _consumption(recipe, row, values, count, cap):
    if not count:
        return 0
    if type(recipe) is int:
        initial = _debit(row, values)
        if not initial:
            return 0
        if recipe == 1:
            amount = bounded_product(initial, count, _INTEGER_BITS.get()) if cap is None else initial*count
        elif not recipe:
            amount = initial
        elif count == 1:
            amount = initial
        else:
            if cap is None:
                limit = _INTEGER_BITS.get()
                # The last term alone bounds the nonnegative geometric sum.
                if limit and (count-1)*(recipe.bit_length()-1)+initial.bit_length() > limit:
                    raise NumericLimitExceeded()
                power = pow(recipe, count)
            else:
                power = _power_cap(recipe, count, (cap+initial-1)//initial*(recipe-1)+1)
            amount = initial*(power-1)//(recipe-1)
    else:
        amount = _series(tuple(_debit(row, values) for row in recipe), count, cap)
    return check_integer_bits(amount) if cap is None else min(amount, cap)


def _macro_apply(operator, known, values, count, cap):
    doubled, recipes = known
    loops, tail = divmod(count, 2)
    debit = tuple(_consumption(recipe, row, values, loops, cap)
                  for recipe, row in zip(recipes, doubled.b))
    values = doubled.state(values, loops, cap)
    if tail:
        values, extra = operator.dot(values)
        if cap is None:
            debit = tuple(a+b for a, b in zip(debit, extra))
        else:
            values = tuple(min(v, cap) for v in values)
            debit = tuple(min(cap, a+b) for a, b in zip(debit, extra))
    return values, debit


class _Functional:
    """Linear-size row-copy graph; numeric orbit sums belong to the query."""
    __slots__ = ('following', 'live', 'depth', 'phase', 'owner', 'cycles', 'order', 'height', 'period', 'jumps')

    def __init__(self, following, live):
        self.following, self.live = following, live
        n = len(following)
        depth, phase, owner = [-1]*n, [0]*n, [-1]*n
        cycles, order = [], []
        for start in live:
            if depth[start] >= 0:
                continue
            path, seen, current = [], {}, start
            while depth[current] < 0 and current not in seen:
                seen[current] = len(path)
                path.append(current)
                current = following[current]
            if current in seen:
                pivot = seen[current]
                cycle = tuple(path[pivot:])
                at = len(cycles)
                cycles.append(cycle)
                for position, variable in enumerate(cycle):
                    depth[variable], phase[variable], owner[variable] = 0, position, at
                path = path[:pivot]
            for variable in reversed(path):
                next_v = following[variable]
                depth[variable], phase[variable], owner[variable] = depth[next_v]+1, phase[next_v], owner[next_v]
                order.append(variable)
        self.depth, self.phase, self.owner = tuple(depth), tuple(phase), tuple(owner)
        self.cycles, self.order = tuple(cycles), tuple(order)
        self.height = max((depth[i] for i in live), default=0)
        self.period = lcm(*(len(cycle) for cycle in cycles))
        self.jumps = None

    def _index(self, variable, count):
        depth = self.depth[variable]
        if count >= depth:
            cycle = self.cycles[self.owner[variable]]
            return cycle[(self.phase[variable]+count-depth) % len(cycle)]
        if self.jumps is None:
            self.jumps = [self.following]
        bit = 0
        while count:
            if bit == len(self.jumps):
                previous = self.jumps[-1]
                self.jumps.append(tuple(previous[j] if j >= 0 else -1 for j in previous))
            if count & 1:
                variable = self.jumps[bit][variable]
            count >>= 1
            bit += 1
        return variable

    def state(self, values, count):
        output = [0]*len(values)
        for i in self.live:
            output[i] = values[self._index(i, count)]
        return tuple(output)

    def _sums(self, values):
        prefixes = []
        for cycle in self.cycles:
            prefix = [0]
            for i in cycle:
                prefix.append(prefix[-1]+values[i])
            prefixes.append(prefix)
        tails = [0]*len(values)
        for i in self.order:
            tails[i] = values[i]+tails[self.following[i]]
        return prefixes, tails

    def summed(self, values, count, columns=None, *, limit=0):
        prefixes, tails = self._sums(values)
        return self._summed(prefixes, tails, count, columns, limit=limit)

    def _summed(self, prefixes, tails, count, columns, *, limit=0):
        output = [0]*len(tails)
        for i in self.live if columns is None else columns:
            if self.depth[i] < 0:
                continue
            depth = self.depth[i]
            if count < depth:
                output[i] = tails[i]-tails[self._index(i, count)]
                continue
            prefix = prefixes[self.owner[i]]
            length, start = len(prefix)-1, self.phase[i]
            whole, tail = divmod(count-depth, length)
            end = start+tail
            extra = prefix[end]-prefix[start] if end <= length else prefix[-1]-prefix[start]+prefix[end-length]
            total = bounded_product(whole, prefix[-1], limit) if limit else whole*prefix[-1]
            output[i] = tails[i]+total+extra
        if limit and any(v.bit_length() > limit for v in output):
            raise NumericLimitExceeded()
        return tuple(output)

    def debit(self, values, rows, count, cap=None):
        limit = _INTEGER_BITS.get() if cap is None else 0
        columns = {j for row in rows for j, _ in row}
        summed = self.summed(values, count, columns, limit=limit)
        result = tuple(_debit(row, summed, limit) for row in rows)
        return result if cap is None else tuple(min(value, cap) for value in result)

    def crossing(self, values, rows, fuel, limit=None):
        prefixes, tails = self._sums(values)
        columns = {j for row in rows for j, _ in row}

        def debits(count):
            amounts = self._summed(prefixes, tails, count, columns)
            return tuple(_debit(row, amounts) for row in rows)

        def spent(count):
            return any(f and d >= f for f, d in zip(fuel, debits(count)))

        initial = debits(self.height)
        if any(f and d >= f for f, d in zip(fuel, initial)):
            low, high = 1, self.height
        else:
            masses = tuple(prefix[-1] for prefix in prefixes)
            bounds = []
            for f, debit, row in zip(fuel, initial, rows):
                if not f:
                    continue
                terms = tuple((c*masses[self.owner[j]], len(self.cycles[self.owner[j]]))
                              for j, c in row if self.owner[j] >= 0)
                cost = sum(mass*(self.period//length) for mass, length in terms)
                if not cost:
                    continue
                height = max(length for mass, length in terms if mass)
                average = (f-debit)*self.period//cost
                bounds.append((max(1, average-height+1), average+height+1))
            if not bounds:
                return None
            low = self.height+min(pair[0] for pair in bounds)
            high = self.height+min(pair[1] for pair in bounds)
        if limit is not None:
            if low > limit:
                return None
            high = min(high, limit)
            if not spent(high):
                return None
        while low < high:
            middle = (low+high)//2
            if spent(middle):
                high = middle
            else:
                low = middle+1
        return low


def _account(pool, value, shared=(), *, overhead=0):
    if (journal := pool._journal) is not None:
        from d0_journal import runtime_bytes
        journal.retained += overhead+runtime_bytes(value, shared)


class Operator:
    __slots__ = ('m', 'b', 'squares', '_stationary', '_observers', '_states', '_projections', '_matrix_rows')

    def __init__(self, m, b):
        self.m, self.b, self.squares = m, b, _EMPTY_MATRIX_CACHE
        self._stationary = self._observers = self._states = self._projections = None
        self._matrix_rows = None

    def rows(self):
        known = self.m.scalar_rows
        if known is not None:
            return known
        known = self._matrix_rows
        if known is None:
            if self.m.size <= 6:
                known = tuple(_sparse(row) for row in self.m.array.tolist())
            else:
                rows = [[] for _ in range(self.m.size)]
                for i, j in zip(*np.nonzero(self.m.array)):
                    rows[int(i)].append((int(j), int(self.m.array[i, j])))
                known = tuple(map(tuple, rows))
            self._matrix_rows = known
            _account(self.m.pool, known)
        return known

    def project(self, values):
        mask = _mask(values)
        if not mask:
            return (), self, values
        if self._projections is None:
            self._projections = {}
        known = self._projections.get(mask)
        if known is None:
            indices, matrix, selected = self.m.project(values)
            if matrix is self.m:
                known = (), self
            else:
                positions = {v: i for i, v in enumerate(indices)}
                rows = tuple(tuple((positions[j], c) for j, c in row if j in positions) for row in self.b)
                known = indices, get_operator(self.m.pool, matrix, rows)
            self._projections[mask] = known
            _account(self.m.pool, known, (known[1],), overhead=64)
        indices, operator = known
        return indices, operator, tuple(values[i] for i in indices) if indices else values

    def stationary(self, values):
        mask = _mask(values)
        if self._stationary is None:
            self._stationary = {}
        known = self._stationary.get(mask)
        if known is None:
            matrix = self.rows()
            checked = set() if len(self.b) > 1 else None
            known = True
            for row in self.b:
                if not row or checked is not None and row in checked:
                    continue
                if checked is not None:
                    checked.add(row)
                current = {}
                for k, c in row:
                    for j, d in matrix[k]:
                        if mask >> j & 1:
                            current[j] = current.get(j, 0)+c*d
                if current != {j: c for j, c in row if mask >> j & 1}:
                    known = False
                    break
            self._stationary[mask] = known
            _account(self.m.pool, known, overhead=64)
        return known

    def observers(self, values):
        mask = _mask(values)
        if self._observers is None:
            self._observers = {}
        known = self._observers.get(mask)
        if known is not None:
            return None if known is False else known
        live = tuple(j for j, value in enumerate(values) if value)
        matrix = self.rows()
        def multiply(row):
            result = {}
            for k, c in row:
                for j, d in matrix[k]:
                    if mask >> j & 1:
                        result[j] = result.get(j, 0)+c*d
            return result
        recipes = []
        proofs = {} if len(self.b) > 1 else None
        terms, budget = 0, max(128, 4*len(live))
        for source in self.b:
            if proofs is not None and source in proofs:
                recipes.append(proofs[source])
                continue
            row = tuple((j, c) for j, c in source if mask >> j & 1)
            if not row:
                recipes.append(1)
                if proofs is not None:
                    proofs[source] = 1
                continue
            following = multiply(row)
            j, c = row[0]
            q, remainder = divmod(following.get(j, 0), c)
            if not remainder and following == {j: q*c for j, c in row if q}:
                recipes.append(q)
                if proofs is not None:
                    proofs[source] = q
                continue
            rows, cursor = [row], row
            terms += len(row)
            # Bound retained proofs by their actual terms, including all
            # distinct debit rows. Sparse high degree is cheap; dense growth
            # returns to binary lifting before retaining quadratic metadata.
            for _ in range(len(live)):
                advance = multiply(cursor)
                for j, c in cursor:
                    advance[j] = advance.get(j, 0)-c
                if any(c < 0 for c in advance.values()):
                    self._observers[mask] = False
                    _account(self.m.pool, False, overhead=64)
                    return None
                cursor = tuple(sorted((j, c) for j, c in advance.items() if c))
                if not cursor:
                    recipes.append(tuple(rows))
                    if proofs is not None:
                        proofs[source] = recipes[-1]
                    break
                terms += len(cursor)
                if terms > budget:
                    self._observers[mask] = False
                    _account(self.m.pool, False, overhead=64)
                    return None
                rows.append(cursor)
            else:
                self._observers[mask] = False
                _account(self.m.pool, False, overhead=64)
                return None
        known = self._observers[mask] = tuple(recipes)
        _account(self.m.pool, known, overhead=64)
        return known

    def _state_profile(self, values):
        mask = _mask(values)
        if self._states is None:
            # State structure depends on M and the support, never on B.
            # Keep the local pointer so sharing adds no warm lookup.
            pool = self.m.pool
            profiles = getattr(pool, '_resource_state_profiles', None)
            if profiles is None:
                profiles = pool._resource_state_profiles = {}
            self._states = profiles.setdefault(self.m.identity, {})
        known = self._states.get(mask)
        if known is None:
            live = tuple(i for i, v in enumerate(values) if v)
            matrix = self.rows()
            if any(mask >> j & 1 for i, row in enumerate(matrix) if not mask >> i & 1 for j, _ in row):
                known = False
            else:
                selected = tuple(tuple((j, c) for j, c in matrix[i] if mask >> j & 1) for i in live)
                diagonal = tuple(next((c for j, c in row if j == i), 0) for i, row in zip(live, selected))
                edges = tuple((i, j, c) for i, row in zip(live, selected) for j, c in row if i != j)
                if not edges:
                    known = 0, live, diagonal
                else:
                    counts, following = dict.fromkeys(live, 0), [-1]*self.m.size
                    unit = True
                    for i, c in zip(live, diagonal):
                        if c:
                            counts[i] += 1
                            following[i] = i
                            unit &= c == 1
                    for i, j, c in edges:
                        counts[i] += 1
                        following[i] = j
                        unit &= c == 1
                    if unit and all(count == 1 for count in counts.values()):
                        known = 2, live, _Functional(tuple(following), live)
                    elif any(c != 1 for c in diagonal):
                        known = False
                    else:
                        following = {j: [] for j in live}
                        incoming = dict.fromkeys(live, 0)
                        for i, j, _ in edges:
                            following[j].append(i)
                            incoming[i] += 1
                        pending = [j for j in live if not incoming[j]]
                        for j in pending:
                            for i in following[j]:
                                incoming[i] -= 1
                                if not incoming[i]:
                                    pending.append(i)
                        known = (1, live, edges) if len(pending) == len(live) else False
            self._states[mask] = known
            _account(self.m.pool, known, overhead=64)
        return known

    def functional(self, values):
        known = self._state_profile(values)
        return known[2] if known is not False and known[0] == 2 else None

    def macro(self, values):
        """A proved two-cycle binomial kernel; failure is shared query metadata."""
        pool = self.m.pool
        cache = getattr(pool, '_resource_macros', None)
        if cache is None:
            cache = pool._resource_macros = {}
        key = self, _mask(values)
        known = cache.get(key)
        if known is None:
            doubled = self.square(1)
            state = doubled._state_profile(values)
            recipes = doubled.observers(values) if state is not False and state[0] == 1 else None
            known = cache[key] = False if recipes is None else (doubled, recipes)
            _account(pool, known, (doubled, recipes), overhead=96)
        return None if known is False else known

    def state(self, values, count, cap):
        """Exact diagonal, row-copy or finite binomial state on its support."""
        known = self._state_profile(values)
        if known is False:
            return None
        kind, live, data = known
        if kind == 2:
            result = data.state(values, count)
            return check_state_bits(result) if cap is None else tuple(min(v, cap) for v in result)
        result = [0]*len(values)
        limit = _INTEGER_BITS.get() if cap is None else 0
        if not kind:
            for i, base in zip(live, data):
                factor = checked_power(base, count) if cap is None else _power_cap(base, count, cap)
                value = bounded_product(values[i], factor, limit)
                result[i] = value if cap is None else min(value, cap)
            return check_state_bits(tuple(result)) if cap is None else tuple(result)
        for i in live:
            result[i] = values[i]
        term, choose = tuple(result), 1
        maximum = min(count, len(live)-1)
        monotone = count >= 2*maximum
        for degree in range(1, maximum+1):
            following = [0]*len(values)
            for i, j, c in data:
                value = following[i]+bounded_product(c, term[j], limit)
                if limit and value.bit_length() > limit:
                    raise NumericLimitExceeded()
                following[i] = value if cap is None else min(value, cap)
            term = tuple(following)
            if not any(term):
                break
            if limit:
                choose = bounded_binomial(count, degree, limit)
            elif cap is None or choose < cap or not monotone:
                choose = choose*(count-degree+1)//degree
                if cap is not None and monotone:
                    choose = min(choose, cap)
            for i in live:
                value = result[i]+bounded_product(choose, term[i], limit)
                if limit and value.bit_length() > limit:
                    raise NumericLimitExceeded()
                result[i] = value if cap is None else min(value, cap)
        return check_state_bits(tuple(result)) if cap is None else tuple(result)

    def after(self, previous):
        rows = []
        array = previous.m.array
        sparse = previous.m.scalar_rows
        memo = {} if len(self.b) >= 8 else None
        for left, right in zip(self.b, previous.b):
            if not left:
                rows.append(right)
                continue
            key = left, right
            if memo is not None and key in memo:
                rows.append(memo[key])
                continue
            result = dict(right)
            for k, coefficient in left:
                if sparse is None:
                    for j, value in enumerate(array[k]):
                        if value:
                            result[j] = result.get(j, 0)+coefficient*int(value)
                else:
                    for j, value in sparse[k]:
                        result[j] = result.get(j, 0)+coefficient*int(value)
            row = tuple(sorted(result.items()))
            if memo is not None:
                memo[key] = row
            rows.append(row)
        return get_operator(self.m.pool, self.m.product(previous.m), tuple(rows))

    def square(self, bit):
        if not bit:
            return self
        known = self.squares.get(bit)
        if known is None:
            if not self.squares:
                self.squares = {}
            missing, previous_bit = [], bit
            while previous_bit and previous_bit not in self.squares:
                missing.append(previous_bit)
                previous_bit -= 1
            known = self.squares[previous_bit] if previous_bit else self
            for current in reversed(missing):
                known = self.squares[current] = known.after(known)
                if (journal := self.m.pool._journal) is not None:
                    journal.fact(15, self, 102, current, 32)
        return known

    def dot(self, values):
        return self.m.dot(values), tuple(_debit(row, values) for row in self.b)


def get_operator(pool, m, b):
    if not isinstance(b, tuple):
        raise ValueError('invalid resource debit rows')
    for row in b:
        if not isinstance(row, tuple):
            raise ValueError('invalid resource debit row')
        column = -1
        for term in row:
            if (not isinstance(term, tuple) or len(term) != 2 or
                    type(term[0]) is not int or not column < term[0] < m.size or
                    type(term[1]) is not int or term[1] <= 0):
                raise ValueError('invalid resource debit coefficient')
            column = term[0]
    key = m.identity, b
    operator = pool._resource_ops.get(key)
    if operator is None:
        operator = pool._resource_ops[key] = Operator(m, b)
        if (journal := pool._journal) is not None:
            journal.add(15, operator, b.__sizeof__()+40*len(b))
    return operator


@dataclass(frozen=True, slots=True)
class Edge:
    next: int
    barrier: object
    op: Operator


@dataclass(slots=True, eq=False)
class _RouteCycle:
    states: tuple
    terminal: object = None
    view: object = None


@dataclass(slots=True, eq=False)
class _RouteCycleNode:
    cycle: _RouteCycle
    phase: int
    views: object = None
    distance = 0
    segment = ()
    offset = 0
    join = None


@dataclass(slots=True, eq=False)
class _RouteNode:
    distance: int
    cycle: _RouteCycle
    phase: int
    segment: tuple
    offset: int
    join: object
    views: object = None


class _MaskView(Sequence):
    """Hash-compatible tuple views; block keys retain shared masks, not copies."""
    __slots__ = ('length', '_hash')

    def __len__(self):
        return self.length

    def __hash__(self):
        known = self._hash
        if known is None:
            known = self._hash = hash(tuple(self))
        return known

    def __eq__(self, other):
        if self is other:
            return True
        if not isinstance(other, Sequence):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))


class _RouteSpan(_MaskView):
    __slots__ = ('node', 'start')

    def __init__(self, node, start, length):
        self.node, self.start, self.length, self._hash = node, start, length, None

    def __getitem__(self, position):
        if isinstance(position, slice):
            begin, end, step = position.indices(self.length)
            if step == 1:
                if begin == 0 and end == self.length:
                    return self
                return _RouteSpan(self.node, self.start+begin, max(0, end-begin))
            return tuple(self[i] for i in range(begin, end, step))
        if position < 0:
            position += self.length
        if not 0 <= position < self.length:
            raise IndexError(position)
        position += self.start
        node = self.node
        if position < node.distance:
            return _Masks(node, node.distance)[position]
        cycle = node.cycle.states
        return cycle[(node.phase+position-node.distance) % len(cycle)]

    def __iter__(self):
        node, start, end = self.node, self.start, self.start+self.length
        if start < node.distance:
            yield from islice(_Masks(node, node.distance), start, min(end, node.distance))
            start = node.distance
        cycle = node.cycle.states
        for i in range(start, end):
            yield cycle[(node.phase+i-node.distance) % len(cycle)]


class _WalkSpan(_MaskView):
    """Bounded queries share already-known edges without recording a false end."""
    __slots__ = ('plan', 'mask', 'start')

    def __init__(self, plan, mask, length, start=0):
        self.plan, self.mask = plan, mask
        self.start, self.length, self._hash = start, length, None

    def __iter__(self):
        mask = self.mask
        edges = self.plan.edges
        for _ in range(self.start):
            mask = edges[mask].next
        for _ in range(self.length):
            yield mask
            mask = edges[mask].next

    def __getitem__(self, position):
        if isinstance(position, slice):
            begin, end, step = position.indices(self.length)
            if step == 1:
                if begin == 0 and end == self.length:
                    return self
                return _WalkSpan(self.plan, self.mask,
                                 max(0, end-begin), self.start+begin)
            return tuple(self[i] for i in range(begin, end, step))
        if position < 0:
            position += self.length
        if not 0 <= position < self.length:
            raise IndexError(position)
        return next(islice(iter(self), position, position+1))


def _route_views(node):
    known = node.views
    if known is None:
        terminal = node.cycle.terminal
        distance = node.distance
        cycle = ()
        if terminal is None:
            distance += (-node.phase) % len(node.cycle.states)
            cycle = node.cycle.view
            if cycle is None:
                cycle = node.cycle.view = _RouteSpan(node, distance, len(node.cycle.states))
        prefix = _RouteSpan(node, 0, distance) if distance else ()
        known = node.views = prefix, cycle, terminal
    return known


def _capdot(row, values, cap):
    total = 0
    for j, c in row:
        total += c*values[j]
        if total >= cap:
            return cap
    return total


class _Capped:
    """Query-local semiring; never inserted in the exact operator pool."""
    __slots__ = ('m', 'b', 'cap', 'squares', '_unique', '_which')

    def __init__(self, operator, cap, rows=None):
        matrix = operator.rows()
        self.m = matrix if operator.m.maximum <= cap else tuple(
            tuple((j, min(c, cap)) for j, c in row) for row in matrix)
        self.b = tuple(tuple((j, min(c, cap)) for j, c in row)
                       for row in (operator.b if rows is None else rows))
        self.cap, self.squares = cap, {}
        self._unique = self._which = None
        if len(self.b) >= 8:
            unique, positions, which = [], {}, []
            for row in self.b:
                position = positions.get(row)
                if position is None:
                    position = positions[row] = len(unique)
                    unique.append(row)
                which.append(position)
            if len(unique) < len(self.b):
                self._unique, self._which = tuple(unique), tuple(which)

    def square(self, bit):
        if not bit:
            return self
        known = self.squares.get(bit)
        if known is None:
            missing, previous_bit = [], bit
            while previous_bit and previous_bit not in self.squares:
                missing.append(previous_bit)
                previous_bit -= 1
            previous = self.squares[previous_bit] if previous_bit else self
            for current in reversed(missing):
                known = object.__new__(_Capped)
                known.cap, known.squares = self.cap, {}
                known._unique = known._which = None
                def multiply(row):
                    result = {}
                    for k, c in row:
                        for j, d in previous.m[k]:
                            result[j] = min(self.cap, result.get(j, 0)+c*d)
                    return result
                known.m = tuple(tuple(sorted(multiply(row).items())) for row in previous.m)
                b = []
                for row in previous.b if previous._unique is None else previous._unique:
                    result = multiply(row)
                    for j, c in row:
                        result[j] = min(self.cap, result.get(j, 0)+c)
                    b.append(tuple(sorted(result.items())))
                if previous._unique is None:
                    known.b = tuple(b)
                else:
                    known._unique, known._which = tuple(b), previous._which
                    known.b = tuple(b[i] for i in previous._which)
                self.squares[current] = known
                previous = known
        return known

    def dot(self, values):
        debit = tuple(_capdot(row, values, self.cap)
                      for row in (self.b if self._unique is None else self._unique))
        if self._which is not None:
            debit = tuple(debit[i] for i in self._which)
        return tuple(_capdot(row, values, self.cap) for row in self.m), debit


def _lift_crossing(operator, values, fuel, limit, cap, capped):
    """First critical cycle with O(log k) accumulated state applications."""
    if limit == 0:
        return None
    _, operator, values = operator.project(values)
    key, rows = operator, None
    if len(operator.b) >= 8:
        grouped = {}
        for row, available in zip(operator.b, fuel):
            if row and available:
                grouped[row] = min(grouped.get(row, available), available)
        if not grouped:
            return None
        if len(grouped) < len(operator.b):
            rows, fuel = tuple(grouped), tuple(grouped.values())
            key = operator, rows
    bounded = capped.get(key)
    if bounded is None:
        bounded = capped[key] = _Capped(operator, cap, rows)
    _, first = bounded.dot(values)
    if any(f and d >= f for f, d in zip(fuel, first)):
        return 1
    if not any(f and d for f, d in zip(fuel, first)):
        return None
    bit = 1
    while limit is None or 1 << bit <= limit:
        _, debit = bounded.square(bit).dot(values)
        if any(f and d >= f for f, d in zip(fuel, debit)):
            break
        bit += 1
    elapsed, state = 0, values
    accumulated = (0,)*len(fuel)
    for current in range(bit, -1, -1):
        width = 1 << current
        if limit is not None and elapsed+width > limit:
            continue
        following, extra = bounded.square(current).dot(state)
        debit = tuple(min(cap, a+b) for a, b in zip(accumulated, extra))
        if not any(f and d >= f for f, d in zip(fuel, debit)):
            elapsed += width
            state, accumulated = following, debit
    return None if limit is not None and elapsed == limit else elapsed+1


class ResourcePlan:
    __slots__ = ('word', 'resources', 'weights', 'edges', 'blocks', '_rbits', '_rindex', '_routes',
                 '_cuts', '_consumed', '_identity_rows', '_tail', '_calendar', '_calendar_safe',
                 '_calendar_hits', '_ordinary_sources')

    def __init__(self, word):
        self.word = word
        self.resources, self.weights = _profile(word.program, word.width)
        self.edges, self.blocks, self._routes = {}, {}, {}
        self._rbits = sum(1 << v for v in self.resources)
        self._rindex = {v: i for i, v in enumerate(self.resources)}
        cuts = []
        self._consumed = 0
        self._ordinary_sources = 0
        for pc, (sources, guards, targets) in enumerate(word.program):
            required = sum(1 << v for v in sources+guards)
            self._consumed |= sum(1 << v for v in sources)
            if len(sources) == 1:
                self._ordinary_sources |= 1 << sources[0]
            reserves = tuple(self._rindex[v] for v in sources if v in self._rindex)
            barrier = (any(v in self._rindex for v in targets) or
                       len(sources) == 1 and reserves or len(reserves) == 2)
            source = -1 if barrier else next(v for v in sources if v not in self._rindex)
            cuts.append((pc, required, source, reserves[0] if reserves else -1,
                         targets, sum(1 << v for v in targets), bool(barrier)))
        self._cuts = tuple(cuts)
        self._identity_rows = None
        self._tail = None
        self._calendar = None
        self._calendar_hits = None
        self._calendar_safe = all(len(targets) <= 1 for sources, _, targets in word.program if len(sources) == 1)

    def _calendar_rows(self):
        return tuple(row for row in self.word.program if len(row[0]) == 1)

    def _wakes_current(self, mask):
        for _, required, source, _, _, target_bits, barrier in self._cuts:
            if mask & required != required:
                continue
            if barrier:
                return True
            mask = mask & ~(1 << source) | target_bits
        return False

    def _ordinary_calendar(self):
        known = self._calendar
        if known is None:
            from components import _split
            rows = self._calendar_rows()
            mapping = tuple(sorted({v for row in rows for role in row for v in role}))
            if rows:
                positions = {v: i for i, v in enumerate(mapping)}
                events = tuple((0, tuple(tuple(positions[v] for v in role) for role in row)) for row in rows)
                recipe = _split(self.word.pool, events, len(mapping))
            else:
                recipe = None
            known = self._calendar = recipe, mapping
            if (journal := self.word.pool._journal) is not None:
                journal.fact(14, self, 105, None, 56+mapping.__sizeof__())
        return known

    def _calendar_event(self, values, horizon=None):
        mask = _mask(values)
        if self._calendar_hits is None:
            self._calendar_hits = {}
        known = self._calendar_hits.get(mask)
        if known is not None:
            complete, delay = known
            if complete:
                return delay if horizon is None or delay is not None and delay < horizon else None
            if horizon is not None and horizon <= delay:
                return None
        recipe, mapping = self._ordinary_calendar()
        if recipe is None:
            self._calendar_hits[mask] = True, None
            _account(self.word.pool, self._calendar_hits[mask], overhead=64)
            return None
        from finite_d0 import get_plan
        earliest = None
        for part in recipe.parts:
            finite = get_plan(part.word)
            if finite is not None:
                local_mask = sum(1 << i for i, v in enumerate(part.local_to_global) if values[mapping[v]])
                hit = finite.first_event(local_mask, horizon)
                if hit is not None and (earliest is None or hit[0] < earliest):
                    earliest = hit[0]
                    if not earliest:
                        break
        self._calendar_hits[mask] = (True, earliest) if earliest is not None or horizon is None else (False, horizon)
        if known is None:
            _account(self.word.pool, self._calendar_hits[mask], overhead=64)
        return earliest

    def _calendar_apply(self, values, steps, cap=None):
        recipe, mapping = self._ordinary_calendar()
        if recipe is None or not steps:
            return values
        applied = recipe._apply_known(tuple(values[v] for v in mapping), steps)
        result = list(values)
        for v, value in zip(mapping, applied):
            result[v] = value if cap is None or self.weights[v] else min(value, cap)
        return tuple(result)

    def _calendar_zero(self, values, variable):
        recipe, mapping = self._ordinary_calendar()
        if recipe is None or variable not in mapping:
            return None
        from components import Analysis
        return Analysis(self.word.pool, recipe)._first_zero(
            tuple(values[v] for v in mapping), mapping.index(variable))

    def _tail_rows(self):
        return tuple(row for row in self.word.program
                     if not any(self.weights[v] for v in row[0]+row[1]))

    def _ordinary_tail(self):
        known = self._tail
        if known is None:
            # Zero weighted mass is absorbing: no selected reserve or any of
            # its numerical ancestors can become positive again.  Removing
            # their permanently inactive rows exposes independent D0 pieces,
            # including clocks formerly coupled by a possible refill guard.
            from components import _split
            rows = self._tail_rows()
            mapping = tuple(sorted({v for row in rows for role in row for v in role}))
            if rows:
                positions = {v: i for i, v in enumerate(mapping)}
                events = tuple((0, tuple(tuple(positions[v] for v in role) for role in row))
                               for row in rows)
                recipe = _split(self.word.pool, events, len(mapping))
            else:
                recipe = None
            known = self._tail = recipe, mapping
            if (journal := self.word.pool._journal) is not None:
                journal.fact(14, self, 104, None, 56+mapping.__sizeof__())
        return known

    def _tail_apply(self, values, steps):
        if not _mask(values) & self._ordinary_sources:
            return values
        if steps <= 2:
            for _ in range(steps):
                values = self._literal(values)
            return values
        if self._tail is None and len(self.word.program) <= 6:
            first = self._literal(values)
            if first == values or not _mask(first) & self._ordinary_sources:
                return first
        recipe, mapping = self._ordinary_tail()
        if recipe is None:
            return values
        applied = recipe._apply_known(tuple(values[v] for v in mapping), steps)
        result = list(values)
        for v, value in zip(mapping, applied):
            result[v] = value
        return tuple(result)

    def _tail_zero(self, values, variable):
        mask = _mask(values)
        if not mask & self._ordinary_sources:
            return None
        if self._tail is None and len(self.word.program) <= 6:
            following = mask
            for _, required, source, _, _, target_bits, _ in self._cuts:
                if following & required == required:
                    following = following & ~(1 << source) | target_bits
            if not following >> variable & 1:
                return 1
            if following == mask:
                return None
        recipe, mapping = self._ordinary_tail()
        if recipe is None or variable not in mapping:
            return None
        from components import Analysis
        return Analysis(self.word.pool, recipe)._first_zero(
            tuple(values[v] for v in mapping), mapping.index(variable))

    def _edge_facts(self, mask):
        n = self.word.width
        if self._identity_rows is None:
            self._identity_rows = tuple(((i, 1),) for i in range(n))
            _account(self.word.pool, self._identity_rows)
        rows = list(self._identity_rows)
        debits = [()]*len(self.resources)
        barrier = None
        for pc, required, source, resource, targets, target_bits, is_barrier in self._cuts:
            if mask & required != required:
                continue
            if is_barrier:
                barrier = pc
                break
            amount = rows[source]
            rows[source] = ()
            mask &= ~(1 << source)
            if resource >= 0:
                debits[resource] = _add(debits[resource], amount)
            for target in targets:
                rows[target] = _add(rows[target], amount)
            mask |= target_bits
        return mask, barrier, rows, tuple(debits)

    def _edge(self, mask):
        known = self.edges.get(mask)
        if known is not None:
            return known
        following, barrier, rows, debits = self._edge_facts(mask)
        n = self.word.width
        zero, dense = (0,)*n, []
        for row in rows:
            if not row:
                dense.append(zero)
            else:
                result = list(zero)
                for j, c in row:
                    result[j] = c
                dense.append(tuple(result))
        op = get_operator(self.word.pool, self.word.pool._matrix(tuple(dense)), debits)
        return self._store_edge(mask, following, barrier, op)

    def _store_edge(self, mask, following, barrier, op):
        edge = self.edges[mask] = Edge(following, barrier, op)
        if (journal := self.word.pool._journal) is not None:
            journal.fact(14, self, 101, mask, 32+edge.__sizeof__())
        return edge

    def _restore_edge(self, mask, following, barrier, op):
        if self.word.width < 32:
            edge = self._edge(mask)
            if edge.next == following and edge.barrier == barrier and edge.op is op:
                return
        else:
            end, cut, rows, debits = self._edge_facts(mask)
            matrix = op.m.array
            # The nonzero count rules out extra coefficients in the saved matrix.
            if (end == following and cut == barrier and debits == op.b and
                    sum(map(len, rows)) == np.count_nonzero(matrix) and
                    all(int(matrix[i, j]) == value
                        for i, row in enumerate(rows) for j, value in row)):
                self._store_edge(mask, following, barrier, op)
                return
        raise ValueError('resource edge differs from original cuts')

    def _route(self, mask, limit=None, stop=None, probe=None, cap=None):
        known = self._routes.get(mask)
        if known is not None:
            return _route_views(known)
        states, seen = [], {}
        current = mask
        if probe is not None:
            fuel = tuple(probe[v] for v in self.resources)
            debit = (0,)*len(self.resources)
        join = None
        while True:
            join = self._routes.get(current)
            if join is not None:
                break
            if current in seen:
                pivot = seen[current]
                cyclic = tuple(states[pivot:])
                rotation = cyclic.index(min(cyclic))
                cycle = _RouteCycle(cyclic[rotation:]+cyclic[:rotation])
                for phase, state in enumerate(cycle.states):
                    self._routes[state] = _RouteCycleNode(cycle, phase)
                _account(self.word.pool, cycle, overhead=len(cycle.states)*80)
                states = states[:pivot]
                join = self._routes[current]
                break
            if ((limit is not None and len(states) == limit) or
                    stop is not None and not current >> stop & 1):
                # Query horizon / observed zero, not a durable barrier fact.
                # Reuse edges instead of retaining a new array for each limit.
                return _WalkSpan(self, mask, len(states)), (), current
            edge = self._edge(current)
            if edge.barrier is not None:
                cycle = _RouteCycle((current,), current)
                join = self._routes[current] = _RouteCycleNode(cycle, 0)
                _account(self.word.pool, cycle, overhead=80)
                break
            if probe is not None:
                following, extra = edge.op.dot(probe)
                debit = tuple(min(cap, a+b) for a, b in zip(debit, extra))
                if any(f and d >= f for f, d in zip(fuel, debit)):
                    # A numeric threshold is private to this query. Retain
                    # the exact edge, but never a false support barrier.
                    return _WalkSpan(self, mask, len(states)), (), current
                probe = tuple(min(v, cap) for v in following)
            seen[current] = len(states)
            states.append(current)
            current = edge.next
        segment = tuple(states)
        following = join
        for i in range(len(states)-1, -1, -1):
            state = states[i]
            following = self._routes[state] = _RouteNode(
                following.distance+1, join.cycle, join.phase, segment, i, join)
        if states:
            _account(self.word.pool, segment, overhead=len(states)*96)
        return _route_views(self._routes[mask])

    def _block(self, active, states):
        # The first mask determines the phase of a nonempty block. Only
        # empty blocks need a phase key to retain their SQLite identity.
        key = states if states else active
        known = self.blocks.get(key)
        if known is None:
            if states:
                masks = iter(states)
                known = self._edge(next(masks)).op
                for mask in masks:
                    known = self._edge(mask).op.after(known)
            else:
                known = get_operator(self.word.pool, self.word.pool._identity(self.word.width),
                                     ((),)*len(self.resources))
            self.blocks[key] = known
            self._record_block(key)
        return known

    def _record_block(self, key):
        if (journal := self.word.pool._journal) is not None:
            journal.fact(14, self, 103, key, 56)

    def _edge_wire_key(self, mask):
        return mask & self._rbits, mask

    def _block_wire_key(self, key):
        if isinstance(key, int):
            return key, ()
        masks = tuple(key)
        return masks[0] & self._rbits, masks

    def _without_reserves(self, values):
        result = list(values)
        for variable in self.resources:
            result[variable] = 0
        return tuple(result)

    def _shadow(self, active, route, values, steps, cap=None, capped=None):
        prefix, cycle, _ = route
        debits = (0,)*len(self.resources)
        limit = _INTEGER_BITS.get() if cap is None else 0
        preserved = None
        def strip_reserves():
            nonlocal values, preserved
            if preserved is None and active.bit_count() >= 32:
                preserved = tuple(values[v] for v in self.resources)
                values = self._without_reserves(values)
        def apply(operator, count=1):
            nonlocal values, debits
            if count == 1:
                values, extra = operator.dot(values)
                if cap is None:
                    debits = tuple(a+b for a, b in zip(debits, extra))
                else:
                    values = tuple(min(v, cap) for v in values)
                    debits = tuple(min(cap, a+b) for a, b in zip(debits, extra))
                return
            recipes = operator.observers(values)
            if recipes is not None:
                following = operator.state(values, count, cap)
                if following is not None:
                    extra = tuple(_consumption(recipe, row, values, count, cap)
                                  for recipe, row in zip(recipes, operator.b))
                    values = following
                    debits = tuple(a+b if cap is None else min(cap, a+b)
                                   for a, b in zip(debits, extra))
                    return
            functional = operator.functional(values)
            if functional is not None:
                extra = functional.debit(values, operator.b, count, cap)
                values = functional.state(values, count)
                debits = tuple(a+b if cap is None else min(cap, a+b)
                               for a, b in zip(debits, extra))
                return
            # These coordinates are isolated identities in every safe shadow
            # block, and no debit reads them. Removing many active reserves
            # from the numeric power leaves its exact, durable edge unchanged.
            large_fuel = any(v.bit_length() >= 128 for v in preserved) if preserved is not None else any(
                values[v].bit_length() >= 128 for v in self.resources)
            strip_reserves()
            indices, operator, selected = operator.project(values)
            macro = operator.macro(selected) if count >= 128 and large_fuel else None
            if macro is not None:
                selected, extra = _macro_apply(operator, macro, selected, count, cap)
                debits = tuple(a+b if cap is None else min(cap, a+b) for a, b in zip(debits, extra))
            else:
                if cap is not None:
                    original = operator
                    operator = capped.get(original)
                    if operator is None:
                        operator = capped[original] = _Capped(original, cap)
                bit = 0
                while count:
                    if count & 1:
                        selected, extra = operator.square(bit).dot(selected)
                        debits = tuple(a+b if cap is None else min(cap, a+b) for a, b in zip(debits, extra))
                    count >>= 1
                    bit += 1
            if indices:
                result = [0]*len(values)
                for i, value in zip(indices, selected):
                    result[i] = value
                values = tuple(result)
            else:
                values = selected
        first = min(steps, len(prefix))
        if first:
            apply(self._block(active, prefix[:first]))
        steps -= first
        if steps:
            loops, tail = divmod(steps, len(cycle))
            if loops:
                operator = self._block(active, cycle)
                debit = tuple(_debit(row, values, limit) for row in operator.b)
                # Cycle support is invariant. A zero debit remains zero; a
                # stationary debit is an exact quotient, including huge T.
                stationary = not any(debit) or operator.stationary(values)
                if stationary:
                    if cap is None:
                        values = operator.m.apply(values, loops)
                        if limit:
                            debits = tuple(check_integer_bits(a+bounded_product(loops, b, limit))
                                           for a, b in zip(debits, debit))
                        else:
                            debits = tuple(a+loops*b for a, b in zip(debits, debit))
                    else:
                        first = tuple(min(v, cap) for v in operator.m.dot(values))
                        if first != values:
                            if loops == 1:
                                values = first
                            else:
                                state = operator.state(values, loops, cap)
                                if state is not None:
                                    values = state
                                else:
                                    strip_reserves()
                                    indices, projected, selected = operator.project(values)
                                    bounded = capped.get(projected)
                                    if bounded is None:
                                        bounded = capped[projected] = _Capped(projected, cap)
                                    remaining, bit = loops, 0
                                    while remaining:
                                        if remaining & 1:
                                            selected, _ = bounded.square(bit).dot(selected)
                                        remaining >>= 1
                                        bit += 1
                                    if indices:
                                        state = [0]*len(values)
                                        for i, value in zip(indices, selected):
                                            state[i] = value
                                        values = tuple(state)
                                    else:
                                        values = selected
                        debits = tuple(min(cap, a+loops*b) for a, b in zip(debits, debit))
                else:
                    apply(operator, loops)
            if tail:
                apply(self._block(active, cycle[:tail]))
        if preserved is not None:
            restored = list(values)
            for variable, value in zip(self.resources, preserved):
                restored[variable] = value
            values = tuple(restored)
        return values, debits

    def _event(self, active, route, values, limit, cap, capped):
        prefix, cycle, barrier = route
        fuel = tuple(values[v] for v in self.resources)
        def spent(count):
            _, debit = self._shadow(active, route, values, count, cap, capped)
            return any(f and d >= f for f, d in zip(fuel, debit))
        if limit is not None and limit <= len(prefix):
            high = limit
            if not high or not spent(high):
                return None
            low = 1
            while low < high:
                middle = (low+high)//2
                if spent(middle):
                    high = middle
                else:
                    low = middle+1
            return low
        if barrier is not None:
            high = len(prefix)
            if limit is not None:
                high = min(high, limit)
            if not high or not spent(high):
                return len(prefix)+1 if limit is None or len(prefix) < limit else None
        else:
            # Once the finite prefix is passed, an invariant cycle debit
            # reduces the large quotient to integer division. Only its final
            # (short) cycle needs a search for the precise instruction pass.
            state, initial = self._shadow(active, route, values, len(prefix), cap, capped)
            if not any(f and d >= f for f, d in zip(fuel, initial)):
                operator = self._block(active, cycle)
                debit = tuple(_debit(row, state) for row in operator.b)
                if not any(debit):
                    return None
                loops = None
                if operator.stationary(state):
                    loops = min((f-d+c-1)//c for f, d, c in zip(fuel, initial, debit) if f and c)
                else:
                    recipes = operator.observers(state)
                    if recipes is not None:
                        if (len(recipes) >= 4 and type(gain := recipes[0]) is int and gain > 1
                                and recipes.count(gain) == len(recipes)):
                            loops = _first_geometric_crossing(gain, fuel, initial, debit)
                            if loops is None:
                                return None
                        else:
                            crossings = [_crossing(recipe, row, state, f-d)
                                         for f, d, recipe, row in zip(fuel, initial, recipes, operator.b) if f]
                            crossings = [count for count in crossings if count is not None]
                            if not crossings:
                                return None
                            loops = min(crossings)
                if loops is None:
                    maximum = None if limit is None else max(0, (limit-len(prefix)+len(cycle)-1)//len(cycle))
                    remaining = tuple(f-d if f else 0 for f, d in zip(fuel, initial))
                    functional = operator.functional(state)
                    if functional is None and active.bit_count() >= 32:
                        state = self._without_reserves(state)
                    macro = None
                    if (functional is None and (maximum is None or maximum >= 128) and
                            all(f.bit_length() >= 128 for f, d in zip(remaining, debit) if f and d)):
                        _, kernel, selected = operator.project(state)
                        macro = kernel.macro(selected)
                    if macro is not None:
                        doubled, recipes = macro
                        if maximum is not None:
                            upper = (maximum+1)//2
                            debit = tuple(_consumption(recipe, row, selected, upper, cap)
                                          for recipe, row in zip(recipes, doubled.b))
                            if not any(f and d >= f for f, d in zip(remaining, debit)):
                                return None
                        crossings = [_crossing(recipe, row, selected, f)
                                     for f, recipe, row in zip(remaining, recipes, doubled.b) if f]
                        crossings = [count for count in crossings if count is not None]
                        if not crossings:
                            return None
                        loops = 2*min(crossings)
                        _, debit = _macro_apply(kernel, macro, selected, loops-1, cap)
                        loops -= any(f and d >= f for f, d in zip(remaining, debit))
                        if maximum is not None and loops > maximum:
                            return None
                    else:
                        loops = (functional.crossing(state, operator.b, remaining, maximum) if functional is not None else
                                 _lift_crossing(operator, state, remaining, maximum, cap, capped))
                    if loops is None:
                        return None
                low = len(prefix)+(loops-1)*len(cycle)+1
                high = len(prefix)+loops*len(cycle)
                # The complete cycle already crosses. Test a truncated cycle.
                if limit is not None and high > limit:
                    if low > limit or not spent(limit):
                        return None
                    high = limit
                while low < high:
                    middle = (low+high)//2
                    if spent(middle):
                        high = middle
                    else:
                        low = middle+1
                return low
            high = len(prefix) if limit is None else min(len(prefix), limit)
            if not high or not spent(high):
                return None
        low = 1
        while low < high:
            middle = (low+high)//2
            if spent(middle):
                high = middle
            else:
                low = middle+1
        return low

    def _literal(self, values, cap=None):
        result = list(values)
        limit = _INTEGER_BITS.get() if cap is None else 0
        for sources, guards, targets in self.word.program:
            if guards and (not result[guards[0]] or len(guards) == 2 and not result[guards[1]]):
                continue
            a = sources[0]
            amount = result[a]
            if not amount:
                continue
            if len(sources) == 2:
                b = sources[1]
                other = result[b]
                if other < amount:
                    if not other:
                        continue
                    result[a] = amount-other
                    result[b] = 0
                    amount = other
                else:
                    result[a] = 0
                    result[b] = other-amount
            else:
                result[a] = 0
            for target in targets:
                value = result[target]+amount
                if limit and value.bit_length() > limit:
                    raise NumericLimitExceeded()
                result[target] = min(value, cap) if cap is not None and not self.weights[target] else value
        return check_state_bits(tuple(result)) if cap is None else tuple(result)

    def _advance(self, active, route, values, steps, cap=None, capped=None):
        values, debit = self._shadow(active, route, values, steps, cap, capped)
        result = list(values)
        for v, amount in zip(self.resources, debit):
            result[v] -= amount
        values = tuple(result)
        return check_state_bits(values) if cap is None else values

    def _apply(self, values, steps):
        if steps <= 2:
            for _ in range(steps):
                values = self._literal(values)
            return values
        while steps:
            potential = sum(w*v for w, v in zip(self.weights, values))
            if not potential:
                return self._tail_apply(values, steps)
            mask = _mask(values)
            active = mask & self._rbits
            if not active:
                if self._calendar is None:
                    if steps <= 2 and len(self.word.program) <= 32:
                        for _ in range(steps):
                            values = self._literal(values)
                        return values
                    if self._wakes_current(mask):
                        values = self._literal(values)
                        steps -= 1
                        continue
                event = self._calendar_event(values, steps)
                safe = steps if event is None else event
                if safe:
                    values = self._calendar_apply(values, safe)
                    steps -= safe
                if event is None:
                    return values
                values = self._literal(values)
                steps -= 1
                continue
            cap, capped = potential+1, {}
            probe = tuple(min(v, cap) for v in values)
            route = self._route(mask, steps, probe=probe, cap=cap)
            event = self._event(active, route, probe, steps, cap, capped)
            safe = steps if event is None else event-1
            if safe:
                values = self._advance(active, route, values, safe)
                steps -= safe
            if event is None:
                return values
            values = self._literal(values)
            steps -= 1
        return values

    def bounded_zero_probe(self, values, horizon, variable):
        """A date or -1 within a short capped replay, None on decline."""
        rows = len(self.word.program)
        if rows > 32 or max(values).bit_length() > 256:
            return None
        potential = sum(w*v for w, v in zip(self.weights, values))
        cap = potential+1
        if cap.bit_length() > 256:
            return None
        # Weighted reserves stay exact. Unweighted values above the initial
        # potential cannot change a minimum or a guard by being clipped.
        state = tuple(v if w else min(v, cap) for v, w in zip(values, self.weights))
        for elapsed in range(1, min(horizon, 12, 96//rows)+1):
            following = self._literal(state, cap)
            if not following[variable]:
                return elapsed
            if following == state:
                return -1
            state = following
        return None

    def _first_zero(self, values, variable):
        elapsed = 0
        if values[variable] and not self._consumed >> variable & 1:
            return None
        if values[variable]:
            potential = sum(w*v for w, v in zip(self.weights, values))
            if not potential:
                return self._tail_zero(values, variable)
            # The first literal boundary is cheaper than cooking a large
            # unrelated support orbit, and detects a critical first-pass zero.
            cap = potential+1
            values = tuple(v if w else min(v, cap) for v, w in zip(values, self.weights))
            values = self._literal(values, cap)
            elapsed = 1
        while values[variable]:
            potential = sum(w*v for w, v in zip(self.weights, values))
            if not potential:
                first = self._tail_zero(values, variable)
                return None if first is None else elapsed+first
            cap, capped = potential+1, {}
            values = tuple(v if w else min(v, cap) for v, w in zip(values, self.weights))
            mask = _mask(values)
            active = mask & self._rbits
            if not active and self._calendar_safe:
                if self._calendar is None and self._wakes_current(mask):
                    values = self._literal(values, cap)
                    elapsed += 1
                    continue
                event = self._calendar_event(values)
                zero = self._calendar_zero(values, variable)
                if zero is not None and (event is None or zero <= event):
                    return elapsed+zero
                if event is None:
                    return None
                if event:
                    values = self._calendar_apply(values, event, cap)
                values = self._literal(values, cap)
                elapsed += event+1
                continue
            route = self._route(mask, stop=variable, probe=values, cap=cap)
            prefix, cycle, barrier = route
            masks = chain(prefix, cycle, () if barrier is None else (barrier,))
            zero = next((i for i, mask in enumerate(masks) if not mask >> variable & 1), None)
            event = self._event(active, route, values, zero, cap, capped)
            if event is None:
                return None if zero is None else elapsed+zero
            if event > 1:
                values = self._advance(active, route, values, event-1, cap, capped)
            values = self._literal(values, cap)
            elapsed += event
        return elapsed


def get_plan(word):
    plan = word.pool._resources.get(word)
    if plan is None:
        plan = word.pool._resources[word] = ResourcePlan(word)
        if (journal := word.pool._journal) is not None:
            journal.add(14, plan, 256+112*len(plan._cuts)+48*len(plan.resources))
    return plan


def restore_plan(word, resources, weights, edges, blocks):
    if word.kind != 6 or word._strategy != 'resource':
        raise ValueError('word has no finite-resource evaluator')
    plan = get_plan(word)
    if resources != plan.resources or weights != plan.weights:
        raise ValueError('incompatible finite-resource certificate')
    ceiling = 1 << word.width
    def valid(active, mask):
        return (type(active) is int and 0 <= active < ceiling and not active & ~plan._rbits
                and type(mask) is int and 0 <= mask < ceiling and mask & plan._rbits == active)
    def operator_valid(op):
        return op.m.size == word.width and len(op.b) == len(resources)
    for key, value in edges.items():
        if (not isinstance(key, tuple) or len(key) != 2 or not valid(*key) or
                not isinstance(value, tuple) or len(value) != 3):
            raise ValueError('invalid resource edge')
        following, barrier, op = value
        if (not valid(key[0], following) or barrier is not None and
                (type(barrier) is not int or not 0 <= barrier < len(word.program)) or not operator_valid(op)):
            raise ValueError('invalid resource edge target')
        # Verify the saved state and debit against the original instruction cuts
        # while preserving the operator's learned powers.
        plan._restore_edge(key[1], following, barrier, op)
    for key, op in blocks.items():
        if (not isinstance(key, tuple) or len(key) != 2 or not isinstance(key[1], tuple) or
                type(key[0]) is not int or key[0] < 0 or key[0] & ~plan._rbits or
                any(not valid(key[0], mask) for mask in key[1]) or not operator_valid(op)):
            raise ValueError('invalid resource block')
        previous = None
        for mask in key[1]:
            edge = plan.edges.get(mask)
            if edge is None or edge.barrier is not None or previous is not None and previous != mask:
                raise ValueError('resource block lacks exact linked edges')
            previous = edge.next
        if plan._block(*key) is not op:
            raise ValueError('resource block differs from exact composition')
    return plan
