"""Exact readers for an affine term plus one geometric mode per residue."""

from dataclasses import dataclass

from l0_classify import Cone
from l0_clocks import matmul, rowmul, sum_index


@dataclass(frozen=True, slots=True)
class AffineGeometricClock:
    warm: int
    period: int
    factor: int
    bases: tuple
    drifts: tuple
    seconds: tuple


def _sign(value):
    return (value > 0)-(value < 0)


def _bisect(lo, hi, check):
    while lo < hi:
        middle = (lo+hi)//2
        if check(middle):
            hi = middle
        else:
            lo = middle+1
    return lo


def _affine(a, b, relation):
    if relation == 'STOP':
        if not b:
            return None
        date, rest = divmod(-a, b)
        return date if date > 0 and not rest else None
    if b >= 0:
        return None
    return (a+(relation == 'GE')-b-1)//-b


def _geometric(a, c, gain, relation, limit):
    drift = c*(gain-1)
    if relation == 'STOP':
        target, rest = divmod(-a, drift)
        if target <= 0 or rest:
            return None
    elif drift >= 0:
        return None
    else:
        target = (a+(relation == 'GE')-drift-1)//-drift
    horizon = target.bit_length()
    if limit is not None:
        horizon = min(horizon, limit-1)
    date = sum_index(gain, target, horizon)
    if date is not None and relation == 'STOP':
        exponent = (gain.bit_length()-1)*date
        power = pow(gain, date) if gain & (gain-1) else 1 << exponent
        if power != 1+(gain-1)*target:
            return None
    return date


def first(a, b, c, gain, relation, limit=None):
    """First failure of GE/GT/EQ, or first zero for STOP, below limit."""
    if limit is not None and limit <= 0:
        return None
    initial = a+c
    if relation == 'EQ':
        if initial:
            return 0
        if limit is not None and limit <= 1:
            return None
        following = b+c*(gain-1)
        if following:
            return 1
        return 2 if c and (limit is None or limit > 2) else None

    if relation == 'STOP':
        if not initial:
            return 0
    elif initial < 0 or initial == 0 and relation == 'GT':
        return 0

    if not c:
        date = _affine(a, b, relation)
        return date if date is not None and (limit is None or date < limit) else None
    if not b:
        return _geometric(initial, c, gain, relation, limit)

    growth = abs(c)
    direction = _sign(c)
    change = growth*(gain-1)
    changes_direction = _sign(b) != direction and abs(b) > change
    if not changes_direction and (direction == _sign(initial) if relation == 'STOP' else direction > 0):
        return None

    # After this bound the exponential dominates |a|+|b|*k, and
    # its first difference dominates |b|. Neither sign can change again.
    last = 2*(abs(a)+abs(b)+1).bit_length()+8
    if limit is not None:
        last = min(last, limit-1)
    if not last:
        return None

    factor_bits = gain.bit_length()
    exact_bits = not gain & (gain-1)
    growth_bits = growth.bit_length()

    def sign_at(k):
        linear = a+b*k
        if not linear or _sign(linear) == direction:
            return direction
        size = linear.bit_length()
        shift = (factor_bits-1)*k
        if growth_bits+shift > size:
            return direction
        if growth_bits+(shift if exact_bits else factor_bits*k) < size:
            return -direction
        # The lower bit bound keeps this product below twice the bit
        # length of the linear term when a precise comparison is needed.
        exponential = growth << shift if exact_bits else growth*pow(gain, k)
        return direction*_sign(exponential-abs(linear))

    turn = None
    if changes_direction:
        # |c|(g-1)g**k >= |b|, written as a threshold on the geometric sum.
        stride = change*(gain-1)
        target = (abs(b)-change+stride-1)//stride
        turn = sum_index(gain, target, last)

    start = 0
    sign = _sign(initial)
    for end in (turn, last) if turn and turn < last else (last,):
        following = sign_at(end)
        if relation == 'STOP':
            if following != sign:
                date = _bisect(start+1, end, lambda k: sign_at(k) != sign)
                if not sign_at(date):
                    return date
        elif following < 0 or following == 0 and relation == 'GT':
            threshold = int(relation == 'GT')
            return _bisect(start+1, end, lambda k: sign_at(k) < threshold)
        start, sign = end, following
    return None


def _growth_factor(a, b, c, d):
    gain = None
    for rows in zip(a, b, c, d):
        for w, x, y, z in zip(*rows):
            first, second = y-2*x+w, z-2*y+x
            if not first:
                if second:
                    return None
                continue
            if gain is None:
                gain, rest = divmod(second, first)
                if rest or gain <= 1:
                    return None
            elif second != gain*first:
                return None
    return gain


def certify(recipe, work):
    """Prove M**n (M**q-I)**2 (M**q-gI) = 0 and retain exact readers."""
    matrix = recipe.matrix
    n = len(matrix)
    if not n:
        return None
    forms = tuple(dict.fromkeys(tuple(row for row, _ in recipe.predicates)+recipe.readers))
    max_bits = work.limits.clock_bits

    def following(power, retained):
        work.charge(n**3)
        work.space((retained+3)*n*n, bits=max_bits)
        block = matmul(power, matrix)
        return None if any(v.bit_length() > max_bits for row in block for v in row) else block

    power = matrix
    for _ in range(1, n):
        power = following(power, 0)
        if power is None:
            return None
    # Only the six powers after the nilpotent prefix can be used by a
    # residue, so the prefix itself can be computed with rolling storage.
    powers = [power]

    for period in (1, 2):
        while len(powers) <= 3*period:
            power = following(powers[-1], len(powers))
            if power is None:
                return None
            powers.append(power)
        work.charge(4*n*n)
        gain = _growth_factor(*(powers[j*period] for j in range(4)))
        if gain is None:
            continue
        shift = gain-1
        scale = shift*shift
        clocks = []
        for form in forms:
            work.charge(3*period*n*n)
            work.space((len(powers)+2)*n*n+(len(clocks)+1)*3*n*period, bits=max_bits)
            bases, drifts, seconds = [], [], []
            for r in range(period):
                u, v, w = (rowmul(form, powers[r+j*period]) for j in range(3))
                c = tuple(a-2*b+d for a, b, d in zip(u, v, w))
                a = tuple(scale*x-z for x, z in zip(u, c))
                b = tuple(scale*(y-x)-shift*z for x, y, z in zip(u, v, c))
                if any(value.bit_length() > max_bits for row in (a, b, c) for value in row):
                    return None
                bases.append(a)
                drifts.append(b)
                seconds.append(c)
            clocks.append(AffineGeometricClock(n, period, gain, tuple(bases),
                                               tuple(drifts), tuple(seconds)))
        work.retained_bytes += sum(128+sum(40+len(row)*8+
            sum(24+(v.bit_length()+7)//8 for v in row if v)
            for rows in (clock.bases, clock.drifts, clock.seconds) for row in rows)
            for clock in clocks)
        work.space()
        return n, period, gain, forms, tuple(clocks)
    return None


def _condition(cone, form, relation):
    return cone.equality(form) if relation == 'EQ' else cone.inequality(form, relation == 'GT')


def early(recipe, proof, work):
    """Prove every potentially late affine exit has a faster witness."""
    clocks = dict(zip(proof[3], proof[4]))
    ordered, equalities, dangers = [], [], []
    for form, relation in recipe.predicates:
        clock = clocks[form]
        for a, b, c in zip(clock.bases, clock.drifts, clock.seconds):
            if relation == 'EQ':
                equalities.extend((a, b, c))
            else:
                ordered.append(c)
                if any(v < 0 for v in b) and (relation == 'GT' or any(v < 0 for v in form)):
                    dangers.append((a, b, c, relation))
    if not dangers:
        return True
    cone = Cone(())
    for form, relation in recipe.predicates:
        cone = _condition(cone, form, relation)
        if cone is None:
            return True
    # A nontrivial equality fails in the first three samples. A negative
    # geometric coefficient forces failure in O(input bits) iterations.
    for form in equalities:
        cone = cone.equality(form)
        if cone is None:
            return True
    for form in ordered:
        cone = cone.inequality(form, False)
        if cone is None:
            return True
    for a, b, c, relation in dangers:
        late = cone.equality(c)
        if late is not None:
            late = late.inequality(tuple(-v for v in b), True)
        if late is not None:
            late = _condition(late, tuple(x+16*y for x, y in zip(a, b)), relation)
        if late is not None and work.feasible(late) is not False:
            return False
    return True
