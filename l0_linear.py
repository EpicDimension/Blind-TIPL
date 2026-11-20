"""Exact flat L0 control when all cycle readers are constant or affine."""

from dataclasses import dataclass, replace
from math import isqrt
from sys import getsizeof

from d0_small_power import (CONSOLE_BITS, NumericLimitExceeded, _INTEGER_BITS, bounded_product,
                            check_state_bits, numeric_budget)
from l0_affine_geometric import AffineGeometricClock, certify as affine_geometric, early as early_affine_geometric
from l0_affine_geometric import first as affine_geometric_first
from l0_affine_geometric import power_in_bits
from l0_classify import (ControlLimits, _Deferred, _Work, _cycle,
                         classify_control, graph_class, project_control)
from l0_clocks import Clock, dot, identity, matmul, matvec, power_apply, rowmul, scalar_sum
from l0_dominant import first as dominant_first, infer as dominant_factor
from l0_dominant import stop_absent as dominant_stop_absent
from l0_extended import (ABSENT_EVENT, algebra_certificate, algebra_date, algebra_power, early_geometric,
                         fast_legacy, geometric_first, invariant_faces)
from l0_flat import _selector
from l0_words import compile_leaf, validate


class LinearUnavailable(ValueError):
    """No all-input linear calendar was proved within the control profile."""


class _OutputBudget(Exception):
    """The optional recipe declines its own materialization allowance."""


def _output_budget(cap, strict):
    if strict and cap and cap == _INTEGER_BITS.get():
        raise NumericLimitExceeded()
    raise _OutputBudget


def _materialization_cap(cap, strict):
    quota = _INTEGER_BITS.get() if strict else 0
    if quota:
        return quota if cap is None else min(quota, cap)
    return cap


def _checked_output(output, cap, strict):
    if strict:
        check_state_bits(output)
    if cap is not None and any(value.bit_length() > cap for value in output):
        raise _OutputBudget
    return output


def _quotient_limit(a, divisor, cap):
    # |numerator| < divisor * 2**cap when the exact output fits cap.
    return max(a.bit_length(), divisor.bit_length()+cap)+1


def _bounded_term(a, b, limit, cap, strict):
    try:
        return bounded_product(a, b, limit)
    except NumericLimitExceeded:
        _output_budget(cap, strict)


def _polynomial_value(base, drift, second, count, pairs, cap, strict):
    if cap is None:
        return base+count*drift+pairs*second
    if not second:
        return base+_bounded_term(count, drift, _quotient_limit(base, 1, cap), cap, strict)

    # 2*(value-base) = count*(2*drift + (count-1)*second). Since count >= 1,
    # a fitting value bounds both the product and the signed sum inside it.
    limit = _quotient_limit(2*base, 2, cap)
    twice_drift = 2*drift
    inner_limit = max(twice_drift.bit_length(), limit)+1
    inner = twice_drift+_bounded_term(count-1, second, inner_limit, cap, strict)
    return base+_bounded_term(count, inner, limit, cap, strict)//2


def _affine_quotient(a, b, c, factor, count, divisor, cap, powers, strict=True):
    if cap is not None and not c:
        numerator = a+_bounded_term(b, count, _quotient_limit(a, divisor, cap), cap, strict)
    else:
        numerator = a+b*count
    if c:
        limit = _quotient_limit(numerator, divisor, cap) if cap is not None else 0
        bits = limit-c.bit_length()+1 if limit else 0
        if limit and bits < 1:
            _output_budget(cap, strict)
        power = powers.get(factor)
        if power is None:
            power = power_in_bits(factor, count, bits)
            if power is None:
                _output_budget(cap, strict)
            powers[factor] = power
        numerator += _bounded_term(c, power, limit, cap, strict) if limit else c*power
    value = numerator//divisor
    if cap is not None and value.bit_length() > cap:
        _output_budget(cap, strict)
    return value


@dataclass(frozen=True, slots=True)
class _Polynomial:
    warm: int
    period: int
    bases: tuple
    drifts: tuple
    seconds: tuple


def _polynomial_first(a, b, c, relation):
    if not c:
        return _first(a, b, relation)
    if relation == 'EQ':
        return 0 if a else 1 if b else 2
    if relation == 'STOP':
        if not a:
            return 0
        linear = 2*b-c
        discriminant = linear*linear-8*a*c
        if discriminant < 0:
            return None
        root = isqrt(discriminant)
        if root*root != discriminant:
            return None
        candidates = (divmod(-linear-root, 2*c), divmod(-linear+root, 2*c))
        return min((k for k, rest in candidates if k >= 0 and not rest), default=None)
    if relation == 'GE':
        a += 1
    if a <= 0:
        return 0
    linear = 2*b-c
    discriminant = linear*linear-8*a*c
    if c > 0:
        if b >= 0 or discriminant < 0:
            return None
        k = (-linear-isqrt(discriminant)+2*c-1)//(2*c)
        return k if k >= 0 and a+b*k+c*k*(k-1)//2 <= 0 else None
    k = (linear+isqrt(discriminant))//(-2*c)
    return k+int(a+b*k+c*k*(k-1)//2 > 0)


def _quadratic_recipe(recipe, work):
    """Certify M**h (M**p-I)**3=0, then form all phase reader differences."""
    matrix = recipe.matrix
    n = len(matrix)
    forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
    powers = [identity(n), matrix]
    max_bits = work.limits.clock_bits

    def extend(count):
        while len(powers) <= count:
            work.charge(n**3)
            work.space((len(powers)+1)*n*n+len(forms)*n*3, bits=max_bits)
            following = matmul(matrix, powers[-1])
            if any(abs(v).bit_length() > max_bits for row in following for v in row):
                return False
            # A quadratic clock has only zero and root-of-unity eigenvalues.
            if abs(sum(following[i][i] for i in range(n))) > n:
                return False
            powers.append(following)
        return True

    for period in (1, 2, 3, 4, 6, 8, 12):
        warm = n
        if not extend(warm+3*period):
            break
        work.charge(n*n)
        blocks = [powers[warm+i*period] for i in range(4)]
        if any(d-3*c+3*b-a for rows in zip(*blocks) for a, b, c, d in zip(*rows)):
            continue
        clocks = []
        for form in forms:
            work.charge(3*period*n*n)
            work.space(len(powers)*n*n+(len(clocks)+1)*3*n*period, bits=max_bits)
            bases, drifts, seconds = [], [], []
            for r in range(period):
                a, b, c = (rowmul(form, powers[warm+r+k*period]) for k in range(3))
                bases.append(a)
                drifts.append(tuple(y-x for x, y in zip(a, b)))
                seconds.append(tuple(z-2*y+x for x, y, z in zip(a, b, c)))
            clocks.append(_Polynomial(warm, period, tuple(bases), tuple(drifts), tuple(seconds)))
        work.retained_bytes += len(forms)*period*n*3*48
        return replace(recipe, warm=warm, period=period, clocks=tuple(clocks), admitted=True)
    raise LinearUnavailable('cycle lacks quadratic readers')


def _first(base, drift, kind):
    if kind == 'STOP':
        if not base:
            return 0
        if drift:
            date, remainder = divmod(-base, drift)
            if date > 0 and not remainder:
                return date
        return None
    if kind == 'EQ':
        return 0 if base else 1 if drift else None
    if kind == 'GT':
        return 0 if base <= 0 else (base-drift-1)//-drift if drift < 0 else None
    return 0 if base < 0 else base//-drift+1 if drift < 0 else None


def _date(clock, state, kind, limit):
    best = None
    for phase, (base, drift) in enumerate(zip(clock.bases, clock.drifts)):
        offset = clock.warm+phase
        if limit is not None and offset >= limit:
            break
        if isinstance(clock, _Polynomial):
            date = _polynomial_first(dot(base, state), dot(drift, state),
                                     dot(clock.seconds[phase], state), kind)
        elif isinstance(clock, AffineGeometricClock):
            bound = None if limit is None else (limit-offset+clock.period-1)//clock.period
            date = affine_geometric_first(dot(base, state), dot(drift, state),
                                          dot(clock.seconds[phase], state), clock.factor, kind, bound)
        elif clock.factor > 1:
            date = geometric_first(dot(base, state), dot(drift, state), clock.factor, kind)
        else:
            date = _first(dot(base, state), dot(drift, state), kind)
            if date is not None and not clock.factor and date > 1:
                date = None
        if date is None:
            continue
        date = offset+clock.period*date
        if limit is None or date < limit:
            best = limit = date
    return best


def _bad(value, kind):
    if kind == 'GT':
        return value <= 0
    if kind == 'GE':
        return value < 0
    return value != 0


@dataclass(frozen=True, slots=True)
class _Cycle:
    phases: int
    matrix: tuple
    warm: int
    period: int
    conditions: tuple
    stops: tuple
    degree: int
    terminal: bool
    last_policy: int
    policies: tuple

    @classmethod
    def cook(cls, regions, recipe, rows, shared_clocks, stop_sequences, stop_pairs,
             degree=1, terminal=False, full=False):
        forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
        clocks = dict(zip(forms, recipe.clocks))

        def intern(row):
            return rows.setdefault(row, row)

        def read(row):
            raw = clocks[row]
            key = raw if degree == 2 or isinstance(raw, AffineGeometricClock) else id(raw)
            if key not in shared_clocks:
                bases = tuple(map(intern, raw.bases))
                drifts = tuple(intern(row) if any(row) else () for row in raw.drifts)
                if isinstance(raw, AffineGeometricClock):
                    seconds = tuple(intern(row) if any(row) else () for row in raw.seconds)
                    shared_clocks[key] = AffineGeometricClock(raw.warm, raw.period, raw.factor, bases, drifts, seconds)
                elif degree == 2:
                    seconds = tuple(intern(row) if any(row) else () for row in raw.seconds)
                    shared_clocks[key] = _Polynomial(raw.warm, raw.period, bases, drifts, seconds)
                else:
                    shared_clocks[key] = Clock(raw.warm, raw.period, raw.factor, bases, drifts)
            return shared_clocks[key]

        # A valid prefix of original policies preserves nonnegativity.
        # Nonnegative GE forms cannot be its first failing condition.
        warm = recipe.warm

        def stop_reader(row):
            first = intern(row) if warm else None
            clock = read(row)
            return stop_pairs.setdefault((id(first), id(clock)), (first, clock))

        conditions = tuple((intern(row) if warm else None, kind, read(row))
                           for row, kind in recipe.predicates
                           if not terminal and not (kind == 'GE' and all(v >= 0 for v in row) or
                                   kind == 'EQ' and not any(row)))
        prefix = identity(len(recipe.matrix))
        boundaries = []
        for node in recipe.nodes:
            prefix = matmul(regions[node].matrix, prefix)
            boundaries.append(tuple(map(stop_reader, prefix)))
        matrix = tuple(map(intern, recipe.matrix)) if warm else ()
        policies = tuple(regions[node].decisions for node in recipe.nodes) if full else ()
        stops = tuple(stop_sequences.setdefault(tuple(map(id, phases)), phases) for phases in zip(*boundaries))
        return cls(len(recipe.nodes), matrix, warm, recipe.period, conditions,
                   stops, degree, terminal, recipe.nodes[-1], policies)

    def window(self, state, stop, repetitions):
        """Return the first invalid repetition or STOP in a valid repetition."""
        phases = self.phases
        readers = () if stop is None else self.stops[stop]
        warm_state = state
        warm = self.warm if repetitions is None else min(repetitions, self.warm)
        for repeat in range(warm):
            if any(_bad(dot(row, warm_state), kind) for row, kind, _ in self.conditions):
                return repeat, None
            for phase, (row, _) in enumerate(readers, 1):
                if not dot(row, warm_state):
                    return repeat, repeat*phases+phase
            warm_state = matvec(self.matrix, warm_state)
        if repetitions is not None and repetitions <= warm:
            return repetitions, None

        valid = repetitions
        for _, kind, clock in self.conditions:
            date = _date(clock, state, kind, valid)
            if date is not None:
                valid = date
        stop_at = None
        for phase, (_, clock) in enumerate(readers, 1):
            date = _date(clock, state, 'STOP', valid)
            if date is not None:
                candidate = date*phases+phase
                if stop_at is None or candidate < stop_at:
                    stop_at = candidate
        return valid, stop_at

    def advance_core(self, state, count, cap=None, *, strict=True):
        cap = _materialization_cap(cap, strict)
        if count <= self.warm:
            for _ in range(count):
                state = matvec(self.matrix, state)
            output = state
        else:
            count, phase = divmod(count-1-self.warm, self.period)
            clock = self.stops[0][-1][1]
            if isinstance(clock, AffineGeometricClock):
                output = self._advance_affine_geometric(state, count, phase, cap, clock.factor, strict=strict)
            elif not count:
                output = tuple(dot(readers[-1][1].bases[phase], state) for readers in self.stops)
            elif self.degree == 2:
                pairs = count*(count-1)//2 if cap is None else 0
                output = tuple(_polynomial_value(dot(clock.bases[phase], state), dot(clock.drifts[phase], state),
                                                 dot(clock.seconds[phase], state), count, pairs, cap, strict)
                               for _, clock in (readers[-1] for readers in self.stops))
            elif self.degree == 1:
                output = tuple(_polynomial_value(dot(clock.bases[phase], state), dot(clock.drifts[phase], state),
                                                 0, count if clock.factor else 1, 0, cap, strict)
                               for _, clock in (readers[-1] for readers in self.stops))
            else:
                result, powers = [], {}
                for readers in self.stops:
                    clock = readers[-1][1]
                    base = dot(clock.bases[phase], state)
                    drift = dot(clock.drifts[phase], state)
                    if drift and clock.factor > 1 and cap is not None:
                        divisor = clock.factor-1
                        result.append(_affine_quotient(base*divisor-drift, 0, drift, clock.factor,
                                                       count, divisor, cap, powers, strict))
                    else:
                        result.append(base+drift*scalar_sum(clock.factor, count) if drift else base)
                output = tuple(result)
        return _checked_output(output, cap, strict)

    def _advance_affine_geometric(self, state, count, phase, cap, factor, *, strict=True):
        divisor = (factor-1)**2
        output, powers = [], {}
        for readers in self.stops:
            clock = readers[-1][1]
            a, b, c = (dot(forms[phase], state) for forms in (clock.bases, clock.drifts, clock.seconds))
            output.append(_affine_quotient(a, b, c, factor, count, divisor, cap, powers, strict))
        return tuple(output)

    def polynomial_state(self, state):
        return all(not any(dot(row, state) for row in
                           (clock.seconds if isinstance(clock, AffineGeometricClock) else clock.drifts))
                   for _, clock in (readers[-1] for readers in self.stops) if clock.factor > 1)

    def terminal_date(self, state, stop):
        """A simple sink follows this cycle forever. STOP readers are nonnegative."""
        readers = self.stops[stop]
        warm_state = state
        for repeat in range(self.warm):
            for phase, (row, _) in enumerate(readers, 1):
                if not dot(row, warm_state):
                    return repeat*self.phases+phase
            warm_state = matvec(self.matrix, warm_state)
        best = None
        for phase, (_, clock) in enumerate(readers, 1):
            if clock.factor > 1 and not isinstance(clock, AffineGeometricClock):
                # A negative nonzero drift would eventually give a negative
                # actual coordinate in this invariant sink. Only k=0 can be
                # the first zero in a geometric residue.
                repeat = min((clock.warm+r for r, row in enumerate(clock.bases)
                              if not dot(row, state)), default=None)
            else:
                repeat = _date(clock, state, 'STOP', None)
            if repeat is not None:
                date = repeat*self.phases+phase
                best = date if best is None else min(best, date)
        return best


@dataclass(frozen=True, slots=True)
class _Algebraic:
    matrix: tuple
    predicates: tuple
    stops: tuple
    parameters: tuple
    last_policy: int
    policies: tuple

    degree = 0
    terminal = False
    period = 2

    @property
    def warm(self):
        return len(self.matrix)

    @property
    def phases(self):
        return len(self.stops)

    @classmethod
    def cook(cls, regions, recipe, work, rows):
        parameters = algebra_certificate(recipe.matrix, work)
        if parameters is None:
            raise LinearUnavailable('cycle lacks an exact quadratic-root recurrence')

        def intern(row):
            return rows.setdefault(row, row)

        prefix, stops = identity(len(recipe.matrix)), []
        for node in recipe.nodes:
            prefix = matmul(regions[node].matrix, prefix)
            stops.append(tuple(map(intern, prefix)))
        matrix = tuple(map(intern, recipe.matrix))
        predicates = tuple((intern(row), relation) for row, relation in recipe.predicates)
        return cls(matrix, predicates, tuple(stops), parameters, recipe.nodes[-1],
                   tuple(regions[node].decisions for node in recipe.nodes))

    def _samples(self, state, count):
        output = [state]
        for _ in range(count):
            output.append(matvec(self.matrix, output[-1]))
        return output

    def window(self, state, stop, repetitions, *, prove_absence=False):
        warm = len(self.matrix)
        rows = () if stop is None else tuple(prefix[stop] for prefix in self.stops)
        values = self._samples(state, warm+5 if repetitions is None or repetitions > warm else repetitions-1)
        for k, x in enumerate(values[:warm]):
            if any(_bad(dot(row, x), relation) for row, relation in self.predicates):
                return k, None
            for phase, row in enumerate(rows, 1):
                if not dot(row, x):
                    return k, k*self.phases+phase
        if repetitions is not None and repetitions <= warm:
            return repetitions, None

        powers = [(0, 1)]
        absent = prove_absence

        def find(row, relation, limit):
            nonlocal absent
            first = None
            for at in (warm, warm+1):
                if limit is not None and at >= limit:
                    absent = False
                    break
                samples = tuple(dot(row, values[at+2*j]) for j in range(3))
                date = algebra_date(self.parameters, samples, relation,
                                     None if limit is None else (limit-at+1)//2, powers, prove_absence=absent)
                if date is ABSENT_EVENT:
                    continue
                absent = False
                if date is not None:
                    first = limit = at+2*date
            return first

        valid, stop_at = repetitions, None
        for row, relation in self.predicates:
            date = find(row, relation, valid)
            if date is not None:
                valid = date
        for phase, row in enumerate(rows, 1):
            date = find(row, 'STOP', valid)
            if date is not None:
                at = date*self.phases+phase
                if stop_at is None or at < stop_at:
                    stop_at = at
        return None if absent else valid, stop_at

    def advance_core(self, state, count, cap=None, *, strict=True):
        cap = _materialization_cap(cap, strict)
        warm = len(self.matrix)
        if count < warm+2:
            output = self._samples(state, count)[-1]
        else:
            start = warm+(count-warm)%2
            index = (count-start)//2
            values = self._samples(state, start+4)
            trace, product = self.parameters[:2]
            divisor = 1-trace+product
            result, powers = [], [(0, 1)]
            for a, b, c in zip(values[start], values[start+2], values[start+4]):
                constant = c-trace*b+product*a
                u, v = divisor*a-constant, divisor*b-constant
                if (u or v) and cap is not None and index*trace.bit_length() > cap:
                    # This bounds the work of the optional recurrence, not the exact result.
                    raise _OutputBudget
                result.append((algebra_power(index, u, v, trace, product, powers)+constant)//divisor)
            output = tuple(result)
        return _checked_output(output, cap, strict)

    def polynomial_state(self, state):
        values = self._samples(state, self.warm+5)
        # Two equal consecutive samples on each parity annihilate the
        # recurrence of differences, so both geometric modes are dormant.
        return all(values[k] == values[k+2] == values[k+4] for k in (self.warm, self.warm+1))


def _dominant_coefficients(proof, count):
    """Compute t**count modulo the verified degree-five recurrence."""
    order = proof.order

    def multiply(left, right):
        coefficients = [0]*(2*order-1)
        for i, a in enumerate(left):
            if a:
                for j, b in enumerate(right):
                    if b:
                        coefficients[i+j] += a*b
        for k in range(2*order-2, order-1, -1):
            if coefficients[k]:
                for j, value in enumerate(proof.recurrence):
                    coefficients[k-order+j] += value*coefficients[k]
        return coefficients[:order]

    answer, power = [1]+[0]*(order-1), [0, 1]+[0]*(order-2)
    while count:
        if count & 1:
            answer = multiply(answer, power)
        count >>= 1
        if count:
            power = multiply(power, power)
    return answer


@dataclass(frozen=True, slots=True)
class _Dominant:
    matrix: tuple
    predicates: tuple
    stops: tuple
    proof: object
    last_policy: int
    policies: tuple
    terminal: bool

    degree = 0
    @property
    def period(self):
        return self.proof.period

    @property
    def warm(self):
        return len(self.matrix)

    @property
    def phases(self):
        return len(self.stops)

    @classmethod
    def cook(cls, regions, recipe, proof, rows, sink):
        def intern(row):
            return rows.setdefault(row, row)

        prefix, stops = identity(len(recipe.matrix)), []
        for node in recipe.nodes:
            prefix = matmul(regions[node].matrix, prefix)
            stops.append(tuple(map(intern, prefix)))
        predicates = () if sink else tuple((intern(row), relation) for row, relation in recipe.predicates
                                           if relation != 'GE' or any(value < 0 for value in row))
        return cls(tuple(map(intern, recipe.matrix)), predicates, tuple(stops), proof, recipe.nodes[-1],
                   tuple(regions[node].decisions for node in recipe.nodes), sink)

    def _advance(self, state, steps):
        for _ in range(steps):
            state = matvec(self.matrix, state)
        return state

    def _samples(self, state):
        samples = [state]
        for _ in range(self.proof.order-1):
            samples.append(matvec(self.matrix, samples[-1]))
        return samples

    def window(self, state, stop, repetitions, prove_absence=False, prove_periodic=False):
        readers = () if stop is None else tuple(prefix[stop] for prefix in self.stops)
        warm = self.warm if repetitions is None else min(self.warm, repetitions)
        for repeat in range(warm):
            if any(_bad(dot(row, state), relation) for row, relation in self.predicates):
                return repeat, None
            for phase, row in enumerate(readers, 1):
                if not dot(row, state):
                    return repeat, repeat*self.phases+phase
            state = matvec(self.matrix, state)
        if (repetitions == warm and not prove_absence or not (self.predicates or readers)):
            return repetitions, None
        samples = self._samples(state)

        def date(row, relation, limit):
            if limit == warm:
                return None
            seeds = tuple(dot(row, sample) for sample in samples)
            answer = dominant_first(self.proof, seeds, relation, None if limit is None else limit-warm)
            return None if answer is None else warm+answer

        periodic = prove_periodic and samples[0] == samples[self.period]
        valid, stop_at = warm+self.period if periodic else repetitions, None
        for row, relation in self.predicates:
            if (failure := date(row, relation, valid)) is not None:
                valid = failure
        stop_limit, absent = valid, prove_absence
        for phase, row in enumerate(readers, 1):
            if stop_limit == warm and not absent:
                break
            seeds = tuple(dot(row, sample) for sample in samples)
            if prove_absence and dominant_stop_absent(self.proof, seeds):
                continue
            absent = False
            if stop_limit == warm:
                break
            answer = dominant_first(self.proof, seeds, 'STOP', None if stop_limit is None else stop_limit-warm)
            if answer is not None:
                stop_limit = warm+answer
                stop_at = stop_limit*self.phases+phase
        if absent or periodic and valid == warm+self.period and stop_at is None:
            return None, stop_at
        return valid, stop_at

    def terminal_date(self, state, stop, remaining):
        repetitions = None if remaining is None else (remaining+self.phases-1)//self.phases
        covers_warm = remaining is not None and remaining >= self.warm*self.phases
        valid, date = self.window(state, stop, repetitions, prove_absence=covers_warm)
        return date, valid is None

    def advance_core(self, state, count, cap=None, *, strict=True):
        cap = _materialization_cap(cap, strict)
        warm = min(self.warm, count)
        state = self._advance(state, warm)
        count -= warm
        if count < self.proof.order:
            output = self._advance(state, count)
            return _checked_output(output, cap, strict)
        samples = self._samples(state)
        if samples[0] == samples[self.period]:
            output = samples[count % self.period]
            return _checked_output(output, cap, strict)
        if cap is not None and count*self.proof.radius.bit_length() > cap:
            raise _OutputBudget
        coefficients = _dominant_coefficients(self.proof, count)
        output = tuple(dot(coefficients, column) for column in zip(*samples))
        return _checked_output(output, cap, strict)

    def polynomial_state(self, state):
        state = self._advance(state, self.warm)
        return self._advance(state, self.period) == state


def _trie(program, width, regions, initial=None):
    nodes, root = [], 0
    for i, region in enumerate(regions):
        leaf = (compile_leaf(program, width, decisions=region.decisions) if initial is None else
                compile_leaf(program, width, decisions=region.decisions, _initial=initial))
        if leaf.matrix != region.matrix:
            raise AssertionError('linear control policy differs from its region')
        link, parent, branch, prefix = root, None, None, 0
        while link > 0:
            node = nodes[link-1]
            form, positive = leaf.predicates[prefix]
            if node[0] != form:
                raise AssertionError('inconsistent linear control partition')
            branch = 2 if positive else 1
            parent, link = node, node[branch]
            prefix += 1
        if link < 0:
            raise AssertionError('duplicate linear control policy')
        end = -i-1
        for form, positive in reversed(leaf.predicates[prefix:]):
            nodes.append([form, 0, 0])
            nodes[-1][2 if positive else 1] = end
            end = len(nodes)
        if parent is None:
            root = end
        else:
            parent[branch] = end
    return tuple((_selector(form), left, right) for form, left, right in nodes), root


def _bits(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length()-1
        mask ^= low


def _extend(cone, other, matrix, pulled):
    def transform(row):
        if row not in pulled:
            pulled[row] = rowmul(row, matrix)
        return pulled[row]

    for row, strict in other.inequalities:
        cone = cone.inequality(transform(row), strict)
        if cone is None:
            return None
    for row in other.equalities:
        cone = cone.equality(transform(row))
        if cone is None:
            return None
    return cone


def _pair_graph(report, limits):
    regions, edges = report.regions, report.adjacency
    if sum(mask.bit_count() for mask in edges) > 1536:
        raise LinearUnavailable('linear history pair budget')
    pairs = tuple((i, j) for i, row in enumerate(edges) for j in _bits(row))
    ids = {pair: i for i, pair in enumerate(pairs)}
    adjacency = []
    work = _Work(limits)
    previous, pulled = -1, {}
    for i, j in pairs:
        first, second = regions[i], regions[j]
        if i != previous:
            previous, pulled = i, {}
        prefix = _extend(first.cone, second.cone, first.matrix, pulled)
        mask = 0
        if prefix is not None:
            matrix, triple = matmul(second.matrix, first.matrix), {}
            for k in _bits(edges[j]):
                cone = _extend(prefix, regions[k].cone, matrix, triple)
                # Keep inconclusive feasibility checks. An observed trace or
                # a pair of feasible edges cannot establish a triple edge.
                if cone is not None and work.feasible(cone) is not False:
                    mask |= 1 << ids[j, k]
        adjacency.append(mask)
    return pairs, tuple(adjacency)


def _triple_graph(regions, pairs, edges, limits):
    size = sum(mask.bit_count() for mask in edges)
    if size > 1536:
        raise LinearUnavailable('linear history triple budget')
    work = _Work(limits)
    work.retained_bytes = 64*size
    arcs = 0
    links = tuple(tuple(_bits(mask)) for mask in edges)
    offsets = []
    total = 0
    for outgoing in links:
        offsets.append(total)
        total += len(outgoing)
    triples, adjacency = [], []
    for (i, j), outgoing in zip(pairs, links):
        if not outgoing:
            continue
        first, second = regions[i], regions[j]
        middle = _extend(first.cone, second.cone, first.matrix, {})
        if middle is None:
            raise AssertionError('history pair contradicted during triple refinement')
        matrix = matmul(second.matrix, first.matrix)
        pulled = {}
        for q in outgoing:
            k = pairs[q][1]
            triples.append((i, j, k))
            cone = _extend(middle, regions[k].cone, matrix, pulled)
            if cone is None:
                raise AssertionError('history triple contradicted during refinement')
            product, following, mask = matmul(regions[k].matrix, matrix), {}, 0
            for offset, r in enumerate(links[q], offsets[q]):
                extended = _extend(cone, regions[pairs[r][1]].cone, product, following)
                if extended is not None and work.feasible(extended) is not False:
                    mask |= 1 << offset
                    arcs += 1
                    work.retained_bytes += 8
                    if arcs > 131072:
                        raise LinearUnavailable('linear history triple edge budget')
            adjacency.append(mask)
    return tuple(triples), tuple(adjacency)


class _HistoryScratch:
    """Share read-only control data for one admission attempt."""
    __slots__ = ('report', 'limits', 'pair', 'triple', 'pair_shape', 'triple_shape',
                 'face_specs', 'face_reports', 'bytes')

    def __init__(self):
        self.report = self.limits = self.pair = self.triple = None
        self.pair_shape = self.triple_shape = self.face_specs = None
        self.face_reports = {}
        self.bytes = 0

    def _reserve(self, amount, limits):
        if self.bytes+amount > limits.bytes//16:
            return False
        self.bytes += amount
        return True

    def _graph(self, slot, build, limits):
        graph = getattr(self, slot)
        if graph is None:
            try:
                graph = build()
            except (LinearUnavailable, _Deferred) as error:
                graph = str(error)
            size = (256 if isinstance(graph, str) else
                    80*len(graph[0])+sum(map(getsizeof, graph[1])))
            if self._reserve(size, limits):
                setattr(self, slot, graph)
        if isinstance(graph, str):
            raise LinearUnavailable(graph)
        return graph

    def graph(self, report, limits):
        if self.report is None:
            self.report, self.limits = report, limits
        if report is not self.report or limits != self.limits:
            try:
                return _pair_graph(report, limits)
            except _Deferred as error:
                raise LinearUnavailable(str(error)) from None
        return self._graph('pair', lambda: _pair_graph(report, limits), limits)

    def triples(self, report, limits, pair):
        if report is self.report and limits == self.limits and pair is self.pair:
            return self._graph('triple', lambda: _triple_graph(report.regions, *pair, limits), limits)
        return _triple_graph(report.regions, *pair, limits)

    def classify(self, graph):
        if graph is self.pair:
            slot = 'pair_shape'
        elif graph is self.triple:
            slot = 'triple_shape'
        else:
            return graph_class(graph[1])
        shape = getattr(self, slot)
        if shape is None:
            shape = graph_class(graph[1])
            if self._reserve(72*len(graph[0]), self.limits):
                setattr(self, slot, shape)
        return shape

    def faces(self, program, width, names, limits):
        known = self.face_specs
        if known is not None:
            return iter(known)
        source = _face_specs(program, width, names)

        def collect():
            # There are at most three projected faces and all columns are
            # references to the same basis rows. Keep lazy early success.
            specs = []
            for spec in source:
                specs.append(spec)
                yield spec
            if self._reserve(sum(128+8*len(initial)**2 for _, initial in specs), limits):
                self.face_specs = tuple(specs)

        return collect()

    def face(self, program, width, limits, initial):
        key = limits, initial
        report = self.face_reports.get(key)
        if report is None:
            report = classify_control(program, width, limits, _initial=initial)
            # Charge the full measured working-set bound conservatively. A
            # large face is still accepted by its usual independent budget.
            size = 512+report.work.get('peak_temp_bytes_bound', 0)
            if self._reserve(size, limits):
                self.face_reports[key] = report
        return report


def _history_recipes(report, limits, depth=2, graph=None, *, _scratch=None):
    if graph is None:
        graph = _pair_graph(report, limits) if _scratch is None else _scratch.graph(report, limits)
    histories, adjacency = graph
    _, _, cycles, branching = graph_class(adjacency) if _scratch is None else _scratch.classify(graph)
    if depth == 3:
        if not branching:
            raise LinearUnavailable('pair control is already flat')
        graph = (_triple_graph(report.regions, histories, adjacency, limits) if _scratch is None else
                 _scratch.triples(report, limits, graph))
        histories, adjacency = graph
        _, _, cycles, branching = graph_class(adjacency) if _scratch is None else _scratch.classify(graph)
    if branching:
        raise LinearUnavailable('linear history graph still branches')
    work = _Work(limits)
    count = len(report.regions)
    recipes = []
    for cycle in cycles:
        key = 0
        for region in histories[cycle[0]]:
            key = key*count+region
        recipe = _cycle(report.regions, tuple(histories[node][-1] for node in cycle), work)
        recipes.append((key, recipe, _sink(cycle, adjacency)))
    return tuple(recipes)


def _pair_recipes(report, limits, *, _scratch=None):
    return _history_recipes(report, limits, _scratch=_scratch)


def _sink(cycle, adjacency):
    members = sum(1 << v for v in cycle)
    return all(not adjacency[v] & ~members for v in cycle)


class LinearFlatPlan:
    """All-input finite state evaluation and unlimited first-zero decisions."""

    __slots__ = ('program', 'width', 'projected', 'names', 'local', 'consumed',
                 'nodes', 'root', 'cycles', 'depth', 'policy_count', 'kind', 'stage', 'prefix')

    def __init__(self, program, width, *, depth=None, control=None, limits=None, kind=1,
                 _stage=0, _initial=None, _prefix=0, _recipes=None, _composed=False, _scratch=None, _late=None):
        if depth is not None and (type(depth) is not int or depth not in (1, 2, 3, 4) or
                                  depth == 3 and _stage not in (4, 5, 6) and not _composed or
                                  depth == 4 and (_stage != 4 or not _composed)):
            raise ValueError('invalid linear control depth')
        self.program, self.width = validate(program, width), width
        self.stage, self.prefix = _stage, _prefix
        limits = limits or ControlLimits()
        report = control or classify_control(self.program, width, limits, _initial=_initial)
        if control is not None and (report.program, report.names) != project_control(self.program):
            raise LinearUnavailable('control report belongs to a different Word')
        if _recipes is not None:
            self.depth, recipes = depth, _recipes
        elif report.flat and depth in (None, 1):
            self.depth = 1
            recipes = tuple((recipe.nodes[0], recipe, _sink(recipe.nodes, report.adjacency))
                            for recipe in report.recipes)
        elif report.label == 'CLOSED_NONFLAT' and depth != 1:
            self.depth = 2
            try:
                recipes = _pair_recipes(report, limits, _scratch=_scratch)
            except _Deferred as error:
                raise LinearUnavailable(str(error)) from None
        else:
            raise LinearUnavailable('linear control graph is unavailable for this depth')
        self.projected, self.names = report.program, report.names
        self.local = {v: i for i, v in enumerate(self.names)}
        self.consumed = frozenset(v for sources, _, _ in self.program for v in sources)
        self.policy_count = len(report.regions)
        if kind is None and not _composed:
            kind = (3 if any(recipe.admitted and any(clock.factor > 1 for clock in recipe.clocks)
                             for _, recipe, _ in recipes) else
                    2 if not _stage or any(not recipe.admitted for _, recipe, _ in recipes) else 1)
        rows, clocks, stop_sequences, stop_pairs = {}, {}, {}, {}
        self.kind, self.cycles = kind, {}
        quadratic = geometric = crossing = algebra = affine = dominant = False
        work = _Work(limits) if kind != 1 else None
        geometry = _Work(limits) if _stage in (1, 3, 4, 5, 6) or _composed else None
        for anchor, recipe, sink in recipes:
            degree, terminal = 1, False
            if not recipe.admitted:
                if kind == 1:
                    raise LinearUnavailable('cycle lacks linear readers')
                try:
                    try:
                        if _stage in (3, 4, 5, 6) or _composed:
                            self.cycles[anchor] = _Algebraic.cook(report.regions, recipe, work, rows)
                            algebra = True
                            continue
                    except LinearUnavailable:
                        pass
                    if _stage in (5, 6):
                        proof = affine_geometric(recipe, work)
                        if proof is not None:
                            if not (sink or early_affine_geometric(recipe, proof, geometry)):
                                if _late is None:
                                    raise LinearUnavailable('affine geometric cycle has an uncertified exit')
                                _late.add(anchor)
                            warm, period, _, _, cycle_clocks = proof
                            learned = replace(recipe, warm=warm, period=period, clocks=cycle_clocks, admitted=True)
                            self.cycles[anchor] = _Cycle.cook(report.regions, learned, rows, clocks, stop_sequences,
                                                              stop_pairs, 0, sink, True)
                            affine = True
                            continue
                        if _stage == 6 and (proof := dominant_factor(recipe.matrix, work=work)) is not None:
                            self.cycles[anchor] = _Dominant.cook(report.regions, recipe, proof, rows, sink)
                            dominant = True
                            continue
                    recipe = _quadratic_recipe(recipe, work)
                except _Deferred as error:
                    raise LinearUnavailable(str(error)) from None
                degree = 2
                quadratic = True
            elif any(clock.factor > 1 for clock in recipe.clocks):
                if kind != 3 and not _composed:
                    raise LinearUnavailable('geometric cycle has an uncertified exit')
                try:
                    safe = (sink or (_stage in (3, 5, 6) or self.depth == 4) and fast_legacy(recipe) or
                            geometry is not None and early_geometric(recipe, report.regions, geometry))
                except _Deferred as error:
                    raise LinearUnavailable(str(error)) from None
                if not safe:
                    if _late is None:
                        raise LinearUnavailable('geometric cycle has an uncertified exit')
                    _late.add(anchor)
                crossing |= not sink
                terminal, degree, geometric = sink, 0, True
            self.cycles[anchor] = _Cycle.cook(report.regions, recipe, rows, clocks, stop_sequences, stop_pairs, degree,
                                              terminal, geometry is not None and degree == 0)
        if _composed:
            self.kind = 3 if geometric or algebra else 2 if quadratic else 1
        elif (_stage == 1 and not crossing or _stage == 3 and not algebra or _stage == 5 and not affine or
              _stage == 6 and not dominant or
              _stage not in (1, 3, 5, 6) and kind != 1 and not (geometric or algebra or kind == 2 and quadratic)):
            raise LinearUnavailable('no cycle requires the requested extension')
        if algebra or affine or dominant:
            self.kind = 3
        del rows, clocks, stop_sequences, stop_pairs
        self.nodes, self.root = _trie(self.projected, len(self.names), report.regions, _initial)

    @property
    def acceleration(self):
        if self.depth == 4:
            return 'history4'
        if self.stage:
            return ('', 'geometric-crossing', 'invariant-face', 'algebraic-reader', 'history3',
                    'affine-geometric-reader', 'dominant-root-reader')[self.stage]
        if self.kind == 2:
            return 'closed-quadratic' if self.depth == 1 else 'history2-quadratic'
        if self.kind == 3:
            return 'terminal-geometric'
        return 'closed-linear' if self.depth == 1 else 'history2-linear'

    @property
    def date_only(self):
        return self.kind == 3

    @property
    def node_count(self):
        return len(self.nodes)+self.policy_count+len(self.cycles)

    def _find(self, state):
        link, mask = self.root, None
        while link > 0:
            form, left, right = self.nodes[link-1]
            if type(form) is int:
                if form < 0:
                    indices = -form-1
                    positive = state[indices & 255] > state[indices >> 8]
                elif not form or not form & (form-1):
                    positive = bool(form and state[form.bit_length()-1])
                else:
                    if mask is None:
                        mask = sum(1 << i for i, value in enumerate(state) if value)
                    positive = bool(mask & form)
            else:
                positive = dot(form, state) > 0
            link = right if positive else left
        if not link:
            raise AssertionError('linear control entered an infeasible policy')
        return -link-1

    def _advance_full(self, cycle, state, count, stats):
        # Beyond warm+period, the projected coordinates are affine by
        # residue. The unread coordinates add these amounts, so their
        # successive differences are affine and the state is quadratic.
        from l0_generic import one_pass

        phases = cycle.phases
        start = min(count, cycle.warm+cycle.period)
        strides, tail = divmod(count-start, cycle.period)
        short = list(state)
        for _ in range((start+tail)*phases):
            one_pass(self.program, short)
        if cycle.degree == 2:
            samples = [tuple(short)]
            for _ in range(min(strides, 3)):
                for _ in range(cycle.period*phases):
                    one_pass(self.program, short)
                samples.append(tuple(short))
            if strides > 3:
                pairs = strides*(strides-1)//2
                triples = pairs*(strides-2)//3
                short = tuple(a+strides*(b-a)+pairs*(c-2*b+a)+triples*(d-3*c+3*b-a)
                              for a, b, c, d in zip(*samples))
            evaluated = (start+tail+min(strides, 3)*cycle.period)*phases
            stats['literal_passes'] += evaluated
            stats['jumped_passes'] += count*phases-evaluated
            return tuple(short)
        if strides:
            initial = tuple(short)
            for _ in range(cycle.period*phases):
                one_pass(self.program, short)
            if strides > 1:
                following = tuple(short)
                for _ in range(cycle.period*phases):
                    one_pass(self.program, short)
                if strides > 2:
                    pairs = strides*(strides-1)//2
                    short = tuple(a+strides*(b-a)+pairs*(c-2*b+a)
                                  for a, b, c in zip(initial, following, short))
        evaluated = (start+tail+min(strides, 2)*cycle.period)*phases
        stats['literal_passes'] += evaluated
        stats['jumped_passes'] += count*phases-evaluated
        return tuple(short)

    def _advance_growing(self, cycle, state, count, cap):
        from l0_generic import _bounded_affine_power

        matrix = identity(self.width)
        for policy in cycle.policies:
            leaf = compile_leaf(self.program, self.width, decisions=policy)
            matrix = matmul(leaf.matrix, matrix)
        cap = _materialization_cap(cap, True)
        if cap is None:
            return power_apply(matrix, count, state)
        output = _bounded_affine_power(matrix, count, state, cap)
        if output is None:
            raise _OutputBudget
        return check_state_bits(output)

    def _execute(self, state, horizon, stop, full, cap=None, previous=None, prove_never=False):
        from l0_generic import one_pass

        program = self.program if full else self.projected
        project = full and len(self.names) < self.width
        local_stop = self.local.get(stop) if full else stop
        seeded = previous is not None
        at, oldest = 0, -1
        earlier, previous = previous if seeded else (-1, -1)
        history = self.depth > 1
        stats = dict(literal_passes=0, jumped_passes=0, linear_cycles=0, linear_depth=self.depth)
        while horizon is None or at < horizon:
            core = tuple(state[v] for v in self.names) if project else state
            first = not at and not seeded
            node, cycle = -1, None
            if not first:
                node = self._find(core)
                if (self.depth < 3 or earlier >= 0) and (self.depth < 4 or oldest >= 0):
                    key = node if not history else previous*self.policy_count+node
                    if self.depth >= 3:
                        key += earlier*self.policy_count**2
                    if self.depth == 4:
                        key += oldest*self.policy_count**3
                    cycle = self.cycles.get(key)
            if cycle is not None:
                phases = cycle.phases
                remaining = None if horizon is None else horizon-at
                if cycle.terminal and not full:
                    if isinstance(cycle, _Dominant):
                        date, proved = cycle.terminal_date(core, local_stop, remaining)
                    else:
                        date, proved = cycle.terminal_date(core, local_stop), True
                    if date is None:
                        if proved:
                            return 'NEVER', at, state, stats
                        stats['jumped_passes'] += remaining
                        return 'UP_TO', horizon, state, stats
                    if remaining is not None and date > remaining:
                        if prove_never:
                            stats['future_stop'] = 1
                        return 'UP_TO', horizon, state, stats
                    stats['jumped_passes'] += date
                    return 'FOUND', at+date, state, stats
                if remaining is None or remaining >= phases or not full:
                    repetitions = (None if remaining is None else remaining//phases if full else
                                   (remaining+phases-1)//phases)
                    affine_date = (not full and self.stage >= 5 and cycle.degree == 1 and
                                   remaining is not None and remaining >= cycle.warm*phases)
                    witness = prove_never and repetitions is not None and repetitions >= cycle.warm+cycle.period
                    if witness and isinstance(cycle, _Algebraic):
                        valid, stop_at = cycle.window(core, local_stop, repetitions, prove_absence=True)
                    elif (not full and remaining is not None and isinstance(cycle, _Dominant) and
                            remaining >= (cycle.warm+cycle.period)*phases):
                        valid, stop_at = cycle.window(core, local_stop, repetitions, prove_periodic=True)
                    else:
                        uncut = witness and isinstance(cycle, _Cycle) and not isinstance(
                            cycle.stops[0][-1][1], AffineGeometricClock)
                        valid, stop_at = cycle.window(core, local_stop, None if affine_date or uncut else repetitions)
                    if stop_at is not None and not full:
                        if remaining is not None and stop_at > remaining:
                            if prove_never:
                                stats['future_stop'] = 1
                            stats['jumped_passes'] += remaining
                            return 'UP_TO', horizon, state, stats
                        stats['jumped_passes'] += stop_at
                        return 'FOUND', at+stop_at, state, stats
                    if not full and repetitions is not None and valid is not None and valid >= repetitions:
                        stats['linear_cycles'] += 1
                        stats['jumped_passes'] += remaining
                        return 'UP_TO', horizon, state, stats
                    if stop_at is None and valid is None:
                        if witness:
                            stats['jumped_passes'] += remaining
                            return 'NEVER', horizon, state, stats
                        return 'NEVER', at, state, stats
                    count = valid if stop_at is None else (stop_at-1)//phases
                    if count:
                        stats['linear_cycles'] += 1
                        if project and cycle.degree == 0:
                            if (cycle.policies and self.width <= 16 and (cap is None or
                                    count*(1+2*len(self.program)*phases) <= cap)):
                                state = self._advance_growing(cycle, state, count, cap)
                                stats['jumped_passes'] += count*phases
                            elif cycle.polynomial_state(core):
                                state = self._advance_full(cycle, state, count, stats)
                            else:
                                raise _OutputBudget
                        elif project:
                            state = self._advance_full(cycle, state, count, stats)
                        else:
                            # Literal date passes can already hold an integer
                            # wider than the quota. A jump may reuse that
                            # width, while new growth must remain bounded.
                            boundary_cap = (max(cap, max(map(int.bit_length, state), default=0))
                                            if not full and cap is not None else cap)
                            # A required polynomial plan can cross a wider state before
                            # the requested endpoint. Only its published state must fit.
                            strict = full and (cap is not None or self.date_only or at+count*phases == horizon)
                            state = cycle.advance_core(state, count, boundary_cap, strict=strict)
                            stats['jumped_passes'] += count*phases
                        at += count*phases
                        if at == horizon:
                            break
                        if history:
                            core = tuple(state[v] for v in self.names) if project else state
                            node = self._find(core)
                            previous = cycle.last_policy
            next_state = list(state)
            acted = one_pass(program, next_state)
            following = tuple(next_state)
            at += 1
            stats['literal_passes'] += 1
            if stop is not None and not next_state[stop]:
                return 'FOUND', at, following, stats
            if not acted or following == state:
                if horizon is None:
                    return 'NEVER', at, state, stats
                stats['jumped_passes'] += horizon-at
                return 'NEVER' if stop is not None else 'UP_TO', horizon, state, stats
            state = following
            if history:
                oldest, earlier, previous = earlier, previous, self._find(core) if first else node
        return 'UP_TO', at, state, stats

    def _input(self, values, horizon, stop):
        from l0_flat import _natural

        if not (type(values) is tuple and all(type(value) is int and value >= 0 for value in values)):
            values = tuple(_natural(v, 'value') for v in values)
        if len(values) != self.width:
            raise ValueError('L0 input width mismatch')
        if horizon is not None:
            horizon = _natural(horizon, 'horizon')
        if stop is not None:
            stop = _natural(stop, 'termination variable')
            if stop >= self.width:
                raise ValueError('invalid termination variable')
        return values, horizon, stop

    def _front(self, values, horizon, stop):
        from l0_generic import one_pass

        count = self.prefix if horizon is None else min(horizon, self.prefix)
        if not count:
            return values, 0, False
        following = list(values)
        for at in range(1, count+1):
            one_pass(self.program, following)
            if stop is not None and not following[stop]:
                return tuple(following), at, True
        return tuple(following), count, False

    def _short_full(self, values, horizon, stop, scalar=False):
        from l0_generic import Result, one_pass

        # Unread variables only accumulate. Repeating all source and guard
        # values repeats each pass and adds the same drift to observers.
        project = len(self.names) < self.width
        states = [values]
        keys = [tuple(map(values.__getitem__, self.names)) if project else values]
        state = list(values)
        for at in range(1, 4):
            one_pass(self.program, state)
            following = tuple(state)
            if stop is not None and not state[stop]:
                return Result(following, at, at, 'FOUND', {'literal_passes': at}), None, None
            key = tuple(map(state.__getitem__, self.names)) if project else following
            if key in keys:
                start = keys.index(key)
                repeats, tail = divmod(horizon-start, at-start)
                output = states[start+tail]
                if project:
                    output = tuple(a+repeats*(b-c) for a, b, c in zip(output, following, states[start]))
                stats = dict(literal_passes=at, jumped_passes=horizon-at,
                             linear_depth=self.depth, linear_short_cycles=1)
                return Result(output, horizon, None, 'NEVER' if stop is not None else 'UP_TO', stats), None, None
            keys.append(key)
            states.append(following)
        if scalar:
            for at in range(4, horizon+1):
                if not one_pass(self.program, state):
                    return Result(tuple(state), horizon, None, 'UP_TO',
                                  {'literal_passes': at, 'jumped_passes': horizon-at}), None, None
            return Result(tuple(state), horizon, None, 'UP_TO', {'literal_passes': horizon}), None, None
        previous = self._find(keys[-2]) if self.depth >= 2 else -1
        earlier = self._find(keys[-3]) if self.depth == 3 else -1
        return None, following, (earlier, previous)

    def _full(self, values, horizon, stop, cap):
        result = self._full_unchecked(values, horizon, stop, cap)
        check_state_bits(result.values)
        return result

    def _full_unchecked(self, values, horizon, stop, cap):
        from l0_generic import Result

        if horizon is None:
            raise ValueError('full L0 evaluation requires a finite horizon')
        values, horizon, stop = self._input(values, horizon, stop)
        if stop is not None and not values[stop]:
            return Result(values, 0, 0, 'FOUND', {})
        values, elapsed, found = self._front(values, horizon, stop)
        if found:
            return Result(values, elapsed, elapsed, 'FOUND', {'literal_passes': elapsed})
        previous = None
        scalar = (horizon == 64 and stop is None and self.date_only and self.stage >= 4 and not elapsed and
                  self.width <= 16 and len(self.program) <= 32 and all(value < 256 for value in values))
        if scalar or 64 <= horizon and (self.stage == 5 or self.stage == 1 and horizon <= 4096):
            short, values, previous = self._short_full(values, horizon, stop, scalar)
            if short is not None:
                return short
            elapsed += 3
        status, date, state, stats = self._execute(values, horizon-elapsed, stop, True, cap, previous)
        date += elapsed
        stats['literal_passes'] += elapsed
        return Result(state, date, date if status == 'FOUND' else None, status, stats)

    def run(self, values, horizon, stop=None):
        if self.date_only:
            raise ValueError('extended geometric plan only guarantees first zero')
        return self._full(values, horizon, stop, None)

    def try_full(self, values, horizon, stop=None):
        if not self.date_only:
            return self.run(values, horizon, stop)
        if self.stage not in (1, 3, 4, 5, 6):
            return None
        try:
            return self._full(values, horizon, stop, CONSOLE_BITS)
        except (_OutputBudget, NumericLimitExceeded):
            return None

    def _zero(self, values, horizon, stop, prove_never=False):
        # Keep symbolic comparisons exact. Only reconstruct a concrete
        # boundary between cycles within the materialization allowance.
        cap = _INTEGER_BITS.get() or CONSOLE_BITS
        try:
            with numeric_budget(0):
                return self._zero_unchecked(values, horizon, stop, cap, prove_never)
        except _OutputBudget:
            return None

    def _zero_unchecked(self, values, horizon, stop, cap, prove_never):
        from l0_generic import Zero

        values, horizon, stop = self._input(values, horizon, stop)
        if stop is None:
            raise ValueError('a termination variable is required')
        if not values[stop]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if stop not in self.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        if horizon == 0:
            return Zero('UP_TO', 0, None, {})
        values, elapsed, found = self._front(values, horizon, stop)
        if found:
            return Zero('FOUND', elapsed, self.acceleration, {'literal_passes': elapsed})
        state = tuple(values[v] for v in self.names)
        status, date, _, stats = self._execute(state, None if horizon is None else horizon-elapsed,
                                                self.local[stop], False, cap, prove_never=prove_never)
        stats['literal_passes'] += elapsed
        return Zero(status, date+elapsed, None if status == 'UP_TO' else self.acceleration, stats)

    def run_bounded(self, values, horizon, stop, *, _prove_never=False):
        if horizon is None:
            raise ValueError('bounded L0 decision requires a finite horizon')
        return self._zero(values, horizon, stop, _prove_never)

    def first_zero_global(self, values, stop):
        return self._zero(values, None, stop)


def _face_specs(program, width, names):
    basis, zero = identity(len(names)), (0,)*len(names)
    canonical = tuple(range(len(names)))
    for prefix, representatives in invariant_faces(program, width):
        selected = {}
        columns = tuple(-1 if representatives[v] < 0 else selected.setdefault(representatives[v], i)
                        for i, v in enumerate(names))
        if columns != canonical:
            yield prefix, tuple(zero if i < 0 else basis[i] for i in columns)


def cook_next(program, width, stage=0, *, depth=None, control=None, limits=None, _scratch=None):
    """Cook one extension, or take the first available in census order."""
    if type(stage) is not int or not 0 <= stage <= 6:
        raise ValueError('invalid L0 extension stage')
    if depth is not None and (type(depth) is not int or depth not in (1, 2, 3)):
        raise ValueError('invalid L0 extension depth')
    program = validate(program, width)
    limits = limits or ControlLimits()
    projected, names = project_control(program)
    if control is not None and (control.program, control.names) != (projected, names):
        raise LinearUnavailable('control report belongs to a different Word')
    report, graph, recipes, triples = control, None, None, None
    unflat = False
    last = 'no extended control proof'

    def pair_graph():
        nonlocal graph
        if graph is None:
            try:
                graph = _pair_graph(report, limits) if _scratch is None else _scratch.graph(report, limits)
            except (LinearUnavailable, _Deferred) as error:
                graph = str(error)
        if isinstance(graph, str):
            raise LinearUnavailable(graph)
        return graph

    classify = (lambda g: graph_class(g[1])) if _scratch is None else _scratch.classify
    for current in (stage,) if stage else (1, 2, 3, 4, 5, 6):
        try:
            if current == 2:
                if depth == 3:
                    raise LinearUnavailable('invariant faces use at most two policies')
                if (len(program)+width)**2 > limits.cells:
                    raise LinearUnavailable('invariant face cell budget')
                specs = (_face_specs(program, width, names) if _scratch is None else
                         _scratch.faces(program, width, names, limits))
                for prefix, initial in specs:
                    try:
                        face = None if _scratch is None else _scratch.face(program, width, limits, initial)
                        return LinearFlatPlan(program, width, depth=depth, limits=limits, kind=None,
                                              control=face, _stage=2, _initial=initial, _prefix=prefix)
                    except LinearUnavailable:
                        continue
                raise LinearUnavailable('no admissible invariant face')
            if report is None:
                report = classify_control(program, width, limits)
            use_triples = current == 4 or (current in (5, 6) and depth in (None, 3) and
                                           report.label == 'CLOSED_NONFLAT' and
                                           (depth == 3 or unflat or classify(pair_graph())[-1]))
            if use_triples:
                if depth not in (None, 3) or report.label != 'CLOSED_NONFLAT':
                    raise LinearUnavailable('control unavailable for history of three')
                selected_depth = 3
                if triples is None:
                    try:
                        triples = _history_recipes(report, limits, 3, pair_graph(), _scratch=_scratch)
                    except (LinearUnavailable, _Deferred) as error:
                        triples = str(error)
                if isinstance(triples, str):
                    raise LinearUnavailable(triples)
                selected_recipes, kind = triples, None if current == 4 else 3
            else:
                selected_depth = 1 if report.flat else 2
                if (depth not in (None, selected_depth) or not report.closed or unflat):
                    raise LinearUnavailable('control unavailable for extended readers')
                if recipes is None:
                    if report.flat:
                        recipes = tuple((recipe.nodes[0], recipe, _sink(recipe.nodes, report.adjacency))
                                        for recipe in report.recipes)
                    else:
                        try:
                            recipes = _history_recipes(report, limits, graph=pair_graph(), _scratch=_scratch)
                        except LinearUnavailable:
                            unflat = True
                            raise
                selected_recipes, kind = recipes, 3
            return LinearFlatPlan(program, width, depth=selected_depth, control=report, limits=limits,
                                  kind=kind, _stage=current, _recipes=selected_recipes)
        except (LinearUnavailable, _Deferred) as error:
            last = str(error)
    raise LinearUnavailable(last)


def cook_composed_face(program, width, limits=None, *, _scratch=None):
    """Combine a proved original-pass face with current calendar readers."""
    program = validate(program, width)
    limits = limits or ControlLimits()
    if (len(program)+width)**2 > limits.cells:
        raise LinearUnavailable('invariant face cell budget')
    _, names = project_control(program)
    specs = (_face_specs(program, width, names) if _scratch is None else
             _scratch.faces(program, width, names, limits))
    for prefix, initial in specs:
        report = (classify_control(program, width, limits, _initial=initial) if _scratch is None else
                  _scratch.face(program, width, limits, initial))
        if not report.closed:
            continue
        try:
            if report.flat:
                depth = 1
                recipes = tuple((recipe.nodes[0], recipe, _sink(recipe.nodes, report.adjacency))
                                for recipe in report.recipes)
            else:
                graph = _pair_graph(report, limits)
                depth = 3 if graph_class(graph[1])[-1] else 2
                recipes = _history_recipes(report, limits, depth, graph)
            return LinearFlatPlan(program, width, depth=depth, control=report, limits=limits, kind=None,
                                  _stage=2, _initial=initial, _prefix=prefix, _recipes=recipes, _composed=True)
        except (LinearUnavailable, _Deferred):
            continue
    raise LinearUnavailable('no admissible composed invariant face')
