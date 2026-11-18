"""Exact readers and invariant faces for the extended L0 calendars."""

from dataclasses import dataclass
from functools import lru_cache
from math import isqrt

from l0_calendar import first_sum_at_least
from l0_clocks import dot, identity, matmul, matvec, rowmul, scalar_sum


def geometric_first(base, drift, gain, relation):
    if relation == 'STOP':
        if not base:
            return 0
        if not drift:
            return None
        target, remainder = divmod(-base, drift)
        if target <= 0 or remainder:
            return None
        date = first_sum_at_least(gain, target)
        return date if scalar_sum(gain, date) == target else None
    if relation == 'EQ':
        return 0 if base else 1 if drift else None
    positive = base+int(relation == 'GE')
    if positive <= 0:
        return 0
    return first_sum_at_least(gain, (positive-drift-1)//-drift) if drift < 0 else None


def fast_legacy(recipe):
    forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
    clocks = dict(zip(forms, recipe.clocks))
    return all(clocks[row].factor != 1 or not any(map(any, clocks[row].drifts))
               for row, _ in recipe.predicates)


def early_geometric(recipe, regions, work):
    """Prove all affine inequalities survive or cross before a fast exit."""
    forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
    clocks = dict(zip(forms, recipe.clocks))
    tests = set()
    prefix = identity(len(recipe.matrix))
    for node in recipe.nodes:
        region = regions[node]
        for row, strict in region.cone.inequalities:
            if strict or any(v < 0 for v in row):
                tests.add((rowmul(row, prefix), strict))
        prefix = matmul(region.matrix, prefix)
    initial = regions[recipe.nodes[0]].cone
    survivors = no_fast = None

    def reachable(cone, base, drift, strict, threshold):
        cone = cone.inequality(base, strict)
        if cone is not None:
            cone = cone.inequality(tuple(-v for v in drift), True)
        if cone is not None and threshold:
            cone = cone.inequality(tuple(a+threshold*d for a, d in zip(base, drift)), strict)
        return cone is not None and work.feasible(cone) is not False

    for row, strict in sorted(tests):
        clock = clocks[row]
        if clock.factor != 1:
            continue
        for base, drift in zip(clock.bases, clock.drifts):
            if all(v >= 0 for v in drift) or not reachable(initial, base, drift, strict, 0):
                continue
            if survivors is None:
                survivors = initial
                matrix = identity(len(recipe.matrix))
                for _ in range(recipe.warm+recipe.period):
                    for form, relation in recipe.predicates:
                        pull = rowmul(form, matrix)
                        survivors = (survivors.equality(pull) if relation == 'EQ' else
                                     survivors.inequality(pull, relation == 'GT'))
                        if survivors is None:
                            return True
                    matrix = matmul(recipe.matrix, matrix)
            if not reachable(survivors, base, drift, strict, 16):
                continue
            if no_fast is None:
                no_fast = survivors
                for form, relation in recipe.predicates:
                    other = clocks[form]
                    for a, d in zip(other.bases, other.drifts):
                        if relation == 'EQ':
                            no_fast = no_fast.equality(d)
                        elif other.factor > 1:
                            no_fast = no_fast.inequality(d, False)
                        elif not other.factor:
                            no_fast = no_fast.inequality(tuple(x+y for x, y in zip(a, d)), relation == 'GT')
                        if no_fast is None:
                            return True
            if reachable(no_fast, base, drift, strict, 16):
                return False
    return True


def invariant_faces(program, width):
    """Yield only boundary facts implied by a prefix and reproduced thereafter."""
    from l0_phase import _cuts

    prefix, cuts = _cuts(program)
    zeros = cuts[0][0] if cuts else 0
    plain = tuple(-1 if zeros >> v & 1 else v for v in range(width))
    if zeros:
        yield prefix, plain
    size = width+len(program)
    zero = (0,)*size
    basis = identity(size)
    representatives = tuple(range(width))
    for prefix in range(width+1):
        vectors = [zero if v < 0 else basis[v] for v in representatives]

        def at_least(a, b):
            return all(x >= y for x, y in zip(a, b))

        for pc, (sources, guards, targets) in enumerate(program):
            if any(vectors[v] == zero for v in (*sources, *guards)):
                continue
            readers = tuple(vectors[v] for v in sources)
            enabled = all(any(at_least(vectors[v], row) for row in readers) for v in guards)
            amount = basis[width+pc]
            if enabled:
                if len(readers) == 1 or at_least(readers[1], readers[0]):
                    amount = readers[0]
                elif at_least(readers[0], readers[1]):
                    amount = readers[1]
            for v in sources:
                vectors[v] = tuple(x-y for x, y in zip(vectors[v], amount))
            for v in targets:
                vectors[v] = tuple(x+y for x, y in zip(vectors[v], amount))
        lookup = {zero: -1}
        following = tuple(lookup.setdefault(row, i) for i, row in enumerate(vectors))
        if following == representatives:
            zero_only = tuple(-1 if v < 0 else i for i, v in enumerate(following))
            if zero_only != plain:
                yield prefix, zero_only
            if following != zero_only:
                yield prefix, following
            return
        representatives = following


def _sign(value):
    return (value > 0)-(value < 0)


def _radical_sign(a, b, discriminant):
    if not a or not b or _sign(a) == _sign(b):
        return _sign(a or b)
    return _sign(a)*_sign(a*a-b*b*discriminant)


@lru_cache(maxsize=128)
def algebra_parameters(a, b):
    trace, product = a*a+2*b, b*b
    discriminant = trace*trace-4*product
    if discriminant <= 0:
        return None
    root = isqrt(discriminant)
    if root*root == discriminant or trace <= 0 or 1-trace+product == 0:
        return None
    # At this many steps the dominant root doubles, and its ratio to
    # the other root is at least two. Both tests are exact.
    u, v = 1, 0
    for separation in range(1, 65):
        u, v = trace*u+discriminant*v, u+trace*v
        if (_radical_sign(u-(1 << (separation+1)), v, discriminant) >= 0 and
                _radical_sign(-u, 3*v, discriminant) >= 0):
            return trace, product, discriminant, root+1, separation
    return None


def clear_algebra_cache():
    """Release the shared algebraic parameters."""
    algebra_parameters.cache_clear()


def algebra_certificate(matrix, work):
    """Infer and verify M^n (M^2-I)(M^2-aM-bI)=0 over the integers."""
    n = len(matrix)
    power = identity(n)
    for _ in range(n):
        work.charge(n**3)
        power = matmul(matrix, power)
        if any(abs(value).bit_length() > work.limits.clock_bits for row in power for value in row):
            return None
    work.charge(4*n**3)
    powers = [power]
    for _ in range(4):
        powers.append(matmul(matrix, powers[-1]))
    if any(abs(value).bit_length() > work.limits.clock_bits
           for block in powers for row in block for value in row):
        return None
    entries = tuple(tuple(v-u for left, right in zip(powers[i], powers[i+2])
                          for u, v in zip(left, right)) for i in range(3))
    x, y, z = entries
    pivot = next((i for i, value in enumerate(x) if value), None)
    if pivot is None:
        return None
    for i in range(n*n):
        determinant = y[i]*x[pivot]-y[pivot]*x[i]
        if not determinant:
            continue
        a, rest = divmod(z[i]*x[pivot]-z[pivot]*x[i], determinant)
        if rest or not 0 < abs(a) <= 8:
            return None
        b, rest = divmod(z[pivot]-a*y[pivot], x[pivot])
        if rest or not 0 < abs(b) <= 8:
            return None
        discriminant = a*a+4*b
        if discriminant <= 0 or isqrt(discriminant)**2 == discriminant:
            return None
        parameters = algebra_parameters(a, b)
        if parameters is not None and all(c == a*d+b*e for c, d, e in zip(z, y, x)):
            return parameters
        return None
    return None


def _pair_mul(x, y, trace, product):
    a, b = x
    c, d = y
    return a*c-product*b*d, a*d+b*c+trace*b*d


def algebra_power(k, u, v, trace, product, powers=None):
    if not (u or v):
        return 0
    row, index = (1, 0), 0
    if powers is None:
        powers = [(0, 1)]
    while k:
        if index == len(powers):
            powers.append(_pair_mul(powers[-1], powers[-1], trace, product))
        if k & 1:
            row = _pair_mul(row, powers[index], trace, product)
        k >>= 1
        index += 1
    return row[0]*u+row[1]*v


def _first_true(lo, hi, test):
    while lo < hi:
        middle = (lo+hi)//2
        if test(middle):
            hi = middle
        else:
            lo = middle+1
    return lo


ABSENT_EVENT = object()


def algebra_date(parameters, values, relation, limit, powers=None, *, prove_absence=False):
    """First failing test or STOP before limit on one parity of a reader."""
    if limit is not None and limit <= 0:
        return None
    u0, u1, u2 = values
    absent = ABSENT_EVENT if prove_absence else None
    if relation == 'EQ':
        if not (u0 or u1 or u2):
            return absent
        return next((i for i, u in enumerate(values[:limit]) if u), None)
    if relation == 'STOP':
        bad = lambda value: not value
    elif relation == 'GT':
        bad = lambda value: value <= 0
    else:
        bad = lambda value: value < 0
    if bad(u0):
        return 0
    if limit == 1:
        return None
    trace, product, disc, root, separation = parameters
    divisor = 1-trace+product
    constant = u2-trace*u1+product*u0
    w0, w1 = divisor*u0-constant, divisor*u1-constant
    if not (w0 or w1):
        return absent
    v0, v1 = u1-u0, u2-u1
    initial_slope = _sign(v0 or v1)
    final_slope = _radical_sign(2*v1-trace*v0, v0, disc)
    # Both roots are positive. The slope can change sign at most once.
    if initial_slope == final_slope == (_sign(u0) if relation == 'STOP' else 1):
        return absent
    # Nonzero radical coefficients have integer norm. Beyond this bound
    # the dominant term beats both the other root and the constant.
    scale = abs(2*w1-trace*w0)+root*abs(w0)
    bits = scale.bit_length()
    bound = separation*max(2*bits+2, bits+(4*root*abs(constant)+1).bit_length()+2)

    def value(k):
        return (algebra_power(k, w0, w1, trace, product, powers)+constant)//divisor

    corners = [0]
    if initial_slope != final_slope:
        scale = abs(2*v1-trace*v0)+root*abs(v0)
        turning_bound = separation*(2*scale.bit_length()+2)
        bound = max(bound, turning_bound)
        if limit is not None:
            turning_bound = min(turning_bound, limit-1)
        turns = lambda k: _sign(algebra_power(k, v0, v1, trace, product, powers)) != initial_slope
        if turns(turning_bound):
            corner = _first_true(int(not v0), turning_bound, turns)
            if corner:
                corners.append(corner)
    corners.append(bound if limit is None else min(bound, limit-1))
    left = u0
    for lo, hi in zip(corners, corners[1:]):
        right = value(hi)
        if bad(left):
            return lo
        if relation == 'STOP':
            polarity = _sign(left)
            if right*polarity <= 0:
                date = _first_true(lo+1, hi, lambda k: value(k)*polarity <= 0)
                if not value(date):
                    return date
        elif bad(right):
            return _first_true(lo+1, hi, lambda k: bad(value(k)))
        left = right
    return absent if limit is None or bound < limit else None
