"""Exact order-five dates for one irreducible growing factor."""

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from math import gcd, isqrt


_EVENTS = {'EQ': lambda x: x != 0, 'GE': lambda x: x < 0,
           'GT': lambda x: x <= 0, 'STOP': lambda x: x == 0}


def _count_inside(factor, radius):
    """Schur reduction, or None for a radius the strict comparisons cannot certify."""
    degree = len(factor)-1
    num, den = radius.as_integer_ratio()
    coefficients = tuple(c*num**(degree-j)*den**j for j, c in enumerate(factor))
    count, sign = 0, 1
    while degree:
        lead, constant = coefficients[0], coefficients[-1]
        if abs(lead) == abs(constant):
            return None
        if abs(lead) > abs(constant):
            count += sign
        else:
            count += sign*(degree-1)
            sign = -sign
        coefficients = tuple(lead*coefficients[i]-constant*coefficients[degree-i]
                             for i in range(degree))
        divisor = gcd(*coefficients)
        coefficients = tuple(c//divisor for c in coefficients)
        degree -= 1
    return count


def _interior_probe(factor, lower, upper):
    """Avoid the finitely many inconclusive radii when a midpoint lands on one."""
    width = upper-lower
    for fraction in (Fraction(1, 2), Fraction(1, 4), Fraction(3, 4),
                     Fraction(3, 8), Fraction(5, 8), Fraction(7, 16),
                     Fraction(9, 16), Fraction(15, 32), Fraction(17, 32),
                     Fraction(31, 64), Fraction(33, 64)):
        at = lower+width*fraction
        count = _count_inside(factor, at)
        if count is not None:
            return at, count
    return None


def _separate(factor, radius):
    """Exact radii and steps for a factor-two growth and modulus gap."""
    degree = len(factor)-1
    lower, upper = Fraction(1), Fraction(radius+1)
    for _ in range(32):
        probe = _interior_probe(factor, lower, upper)
        if probe is None:
            return None
        at, count = probe
        if count == degree-1:
            break
        if count == degree:
            upper = at
        else:
            lower = at
    else:
        return None
    other = dominant = at
    for _ in range(8):
        probe = _interior_probe(factor, lower, other)
        if probe is not None:
            at, count = probe
            if count == degree-1:
                other = at
            else:
                lower = at
        probe = _interior_probe(factor, dominant, upper)
        if probe is not None:
            at, count = probe
            if count == degree-1:
                dominant = at
            else:
                upper = at
    if not other < dominant:
        return None
    ratio = dominant/other
    steps = 1
    while dominant**steps < 2 or ratio**steps < 2:
        steps *= 2
        if steps > 64:
            return None
    at = -dominant
    sign = 0
    for coefficient in factor:
        sign = sign*at+coefficient
    negative = (sign > 0) == bool(degree & 1)
    return other, dominant, steps, negative


def _irreducible(factor):
    """Rule out every degree-one and degree-two integer factor."""
    size = abs(factor[-1])
    if not 1 <= size <= 65536:
        return False
    for candidate in range(1, isqrt(size)+1):
        if size % candidate:
            continue
        complement = size//candidate
        for magnitude in (candidate,) if candidate == complement else (candidate, complement):
            for value in (magnitude, -magnitude):
                result = 1
                for coefficient in factor[1:]:
                    result = result*value+coefficient
                if not result:
                    return False
        if len(factor) == 4:
            continue
        _, a, b, c, d = factor
        for q in (candidate, -candidate):
            s = d//q
            if q == s:
                discriminant = a*a-4*(b-2*q)
                if c == a*q and discriminant >= 0:
                    root = isqrt(discriminant)
                    if root*root == discriminant and not ((a+root)&1):
                        return False
            else:
                p, remainder = divmod(c-a*q, s-q)
                if not remainder and p*(a-p)+q+s == b:
                    return False
    return True


@dataclass(frozen=True, slots=True)
class OrderFive:
    factor: tuple
    recurrence: tuple
    radius: int
    separation: int
    negative: bool
    growth: int

    order = 5

    @property
    def period(self):
        return 6-len(self.factor)


@lru_cache(maxsize=128)
def certify(factor):
    """Prove an irreducible monic growing factor with a unique dominant real root."""
    if (len(factor) not in (4, 5) or factor[0] != 1 or any(abs(c) > 1 << 20 for c in factor[1:]) or
            not _irreducible(factor)):
        return None
    radius = 1+max(map(abs, factor[1:]))
    geometry = _separate(factor, radius)
    if geometry is None:
        return None
    _, _, separation, negative = geometry
    period = 6-len(factor)
    polynomial = [0]*6
    for j, coefficient in enumerate(reversed(factor)):
        polynomial[j+period] += coefficient
        polynomial[j] -= coefficient
    if max(factor[1:]) <= 0:
        growth = 1
    else:
        cumulative = 0
        for coefficient in factor[1:]:
            cumulative -= coefficient
            if cumulative < 1:
                growth = 0
                break
        else:
            growth = 2
    if growth == 0:
        carry = -1
        for coefficient in factor[1:]:
            carry = 2*carry-coefficient
            if carry < 0:
                break
        else:
            growth = 3
    return OrderFive(factor, tuple(-c for c in polynomial[:-1]), radius, separation, negative, growth)


def tail_cutoff(proof, seeds):
    """First index where the unique real mode strictly beats the rest."""
    degree = len(proof.factor)-1
    p, radius = proof.period, proof.radius
    delta_bits = max(abs(seeds[j+p]-seeds[j]).bit_length() for j in range(degree))
    if not delta_bits:
        return None

    # v_j=u_(j+p)-u_j has characteristic f. Its mode numerator at a root
    # is bounded by d² R^d max(abs(v_j)). D bounds |lambda^p-1|.
    root = radius.bit_length()
    gap = (2*radius).bit_length()
    numerator = 2*degree.bit_length()+degree*root+delta_bits
    divisor = p*root+1
    pairs = degree*(degree-1)//2

    # For the original growing part the mode denominator is
    # f'(lambda)*(lambda^p-1). The integer discriminant, resultant and
    # numerator norm give these upper and reciprocal lower bounds in bits.
    upper = numerator+(pairs-degree+1)*gap+(degree-1)*divisor
    inverse_lower = (degree-1)*(numerator+gap)+divisor
    secondary = upper+(degree-1).bit_length()
    periodic = 1+max(max(abs(value).bit_length() for value in seeds),
                     upper+degree.bit_length()+(p-1)*root)
    return proof.separation*(2+max(secondary, periodic)+inverse_lower)


def _normalize_twos(seeds):
    if not any(value.bit_length() >= 256 for value in seeds):
        return seeds
    if any(value & ((1 << 32)-1) for value in seeds):
        return seeds
    shift = min(((value & -value).bit_length()-1 for value in seeds if value), default=0)
    return tuple(value >> shift for value in seeds) if shift else seeds


def _moves_away(proof, seeds, rising):
    differences = zip(seeds, seeds[proof.period:])
    if proof.growth == 1:
        return all(b >= a if rising else b <= a for a, b in differences)
    if proof.growth >= 2:
        double = proof.growth == 3
        # The cooked recurrence preserves nonnegative differences whose
        # successive ratios are at least one, or two for the stronger cone.
        previous = 0
        for a, b in differences:
            following = b-a if rising else a-b
            if following < previous:
                return False
            previous = following << 1 if double else following
        return True
    return False


def _quick_no_stop(proof, seeds):
    if all(value & 1 for value in seeds):
        return True  # The recurrence coefficients sum to one.
    rising = seeds[0] > 0
    return all(value > 0 if rising else value < 0 for value in seeds) and _moves_away(proof, seeds, rising)


def stop_absent(proof, seeds):
    """Sufficient proof that this reader stays nonzero indefinitely."""
    return (all(seeds) and (_quick_no_stop(proof, seeds) or
            all(a == b for a, b in zip(seeds, seeds[proof.period:]))))


def first(proof, seeds, relation, limit=None):
    """Return the first event at k < limit, with None denoting no event."""
    assert len(seeds) == proof.order
    if limit is not None and limit <= 0:
        return None
    bad = _EVENTS[relation]
    initial = next((k for k, u in enumerate(seeds[:limit]) if bad(u)), None)
    if initial is not None:
        return initial
    if relation == 'EQ' or (limit is not None and limit <= proof.order):
        return None
    stop = relation == 'STOP'
    if _quick_no_stop(proof, seeds) if stop else _moves_away(proof, seeds, True):
        return None
    if limit is None or limit > 16:
        scaled = _normalize_twos(seeds)
        if scaled is not seeds and stop and _quick_no_stop(proof, scaled):
            return None
        seeds = scaled
    cutoff = tail_cutoff(proof, seeds)
    if cutoff is None:
        return None
    # A negative real root has two possible signs beyond the cutoff.
    count = cutoff+1+(proof.negative and relation != 'STOP')
    if limit is not None:
        count = min(count, limit)
    a, b, c, d, e = seeds
    ca, cb, cc, cd, ce = proof.recurrence
    checkpoint = 7 if proof.growth else -1
    for k in range(proof.order, count):
        a, b, c, d, e = b, c, d, e, ca*a+cb*b+cc*c+cd*d+ce*e
        if bad(e):
            return k
        if k == checkpoint:
            window = a, b, c, d, e
            if _quick_no_stop(proof, window) if stop else _moves_away(proof, window, True):
                return None
            checkpoint = 2*k+1
    return None


def _solve(columns):
    """Infer an integral relation, checking every coordinate."""
    n = len(columns[0])
    degree = len(columns)-1
    basis = [None]*degree
    left = degree
    for row in range(n):
        for col in range(n):
            rhs = [Fraction(m[row][col]) for m in columns]
            for j, pivot in enumerate(basis):
                if not rhs[j]:
                    continue
                if pivot is None:
                    factor = rhs[j]
                    basis[j] = tuple(v/factor for v in rhs[j:])
                    left -= 1
                    break
                factor = rhs[j]
                for k, v in enumerate(pivot, j):
                    rhs[k] -= factor*v
            else:
                if rhs[-1]:
                    return None
            if not left:
                break
        if not left:
            break
    if left:
        return None
    coefficients = [0]*degree
    for j in range(degree-1, -1, -1):
        *row, target = basis[j]
        value = target-sum(c*v for c, v in zip(row[1:], coefficients[j+1:]))
        if value.denominator != 1:
            return None
        coefficients[j] = value.numerator
    if any(values[-1] != sum(c*v for c, v in zip(coefficients, values))
           for rows in zip(*columns) for values in zip(*rows)):
        return None
    return 1, *(-c for c in reversed(coefficients))


def infer(matrix, *, work=None, bits=None):
    """Certify a single irreducible growing factor from M^n(M-I)."""
    from l0_clocks import identity, matmul

    n = len(matrix)
    if n < 3:
        return None
    if bits is None:
        bits = work.limits.clock_bits if work is not None else 2048

    def mul(a, b):
        if work is not None:
            work.charge(n**3)
            work.space(8*n*n, bits=bits)
        out = matmul(a, b)
        if any(abs(v).bit_length() > bits for row in out for v in row):
            raise OverflowError
        return out

    try:
        square = mul(matrix, matrix)
        warm = matrix if n & 1 else identity(n)
        power, k = square, n//2
        while k:
            if k & 1:
                warm = mul(power, warm)
            k >>= 1
            if k:
                power = mul(power, power)
        plus = mul(warm, matrix)
        difference = tuple(tuple(a-b for a, b in zip(x, y)) for x, y in zip(plus, warm))
        columns = [difference]
        for _ in range(3):
            columns.append(mul(matrix, columns[-1]))
    except OverflowError:
        return None
    if work is not None:
        work.charge(16*n*n)
    cubic = _solve(columns)
    if cubic is not None:
        return certify(cubic)
    if n < 4:
        return None
    try:
        columns.append(mul(matrix, columns[-1]))
    except OverflowError:
        return None
    if work is not None:
        work.charge(25*n*n)
    quartic = _solve(columns)
    if quartic is None:
        return None
    # Divide out a simple -1 mode when present. The checked quartic
    # identity then proves a cubic with a period-two background.
    _, a, b, c, d = quartic
    p = a-1
    q = b-p
    r = c-q
    if r == d:
        return certify((1, p, q, r))
    return certify(quartic)
