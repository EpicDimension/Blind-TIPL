"""Exact integer clocks for a fixed, certified linear L0 word.

Matrices here may be signed.  They are never interned as positive D0 matrices.
All clock identities are structural; numeric dates and thresholds are queries.
"""
from dataclasses import dataclass
from d0_small_power import scalar_power
from math import gcd, comb


def dot(row, values):
    result = None
    for a, b in zip(row, values):
        if a:
            term = b if a == 1 else a*b
            result = term if result is None else result+term
    return 0 if result is None else result


def identity(n):
    return tuple(tuple(int(i == j) for j in range(n)) for i in range(n))


def rowmul(row, matrix):
    n = len(row)
    out = [0]*n
    for i, a in enumerate(row):
        if a:
            for j, b in enumerate(matrix[i]):
                if b:
                    out[j] += a*b
    return tuple(out)


def matmul(a, b):
    return tuple(rowmul(row, b) for row in a)


def matvec(matrix, values):
    return tuple(dot(row, values) for row in matrix)


def normalize(row):
    divisor = gcd(*row)
    return tuple(x//divisor for x in row) if divisor > 1 else tuple(row)


def power_apply(matrix, count, values, modulus=None):
    """Binary exact application; modular arithmetic requires an external bound."""
    values = tuple(values)
    if modulus is None and count > 8:
        following = matvec(matrix, values)
        difference = tuple(b-a for a, b in zip(values, following))
        if not any(difference):
            return values
        after = matvec(matrix, difference)
        pivot = next(i for i, value in enumerate(difference) if value)
        factor, rem = divmod(after[pivot], difference[pivot])
        if not rem and factor >= 0 and all(y == factor*x for x, y in zip(difference, after)):
            total = scalar_sum(factor, count)
            return tuple(a+total*b for a, b in zip(values, difference))
        # An expansive matrix can have an unexcited expansive mode. Test the
        # actual finite-difference chain before constructing matrix powers:
        # (M-I)**(d+1)x=0 proves the whole orbit is a degree-d polynomial.
        differences = [values, difference]
        current = after
        current = tuple(a-b for a, b in zip(current, difference))
        for degree in range(1, min(len(matrix), 16)):
            if not any(current):
                result = [0]*len(values)
                for j, row in enumerate(differences):
                    weight = comb(count, j)
                    for i, value in enumerate(row):
                        result[i] += weight*value
                return tuple(result)
            differences.append(current)
            following = matvec(matrix, current)
            current = tuple(a-b for a, b in zip(following, current))
    if modulus is not None:
        values = tuple(v % modulus for v in values)
    while count:
        if count & 1:
            values = matvec(matrix, values)
            if modulus is not None:
                values = tuple(v % modulus for v in values)
        count >>= 1
        if count:
            matrix = matmul(matrix, matrix)
            if modulus is not None:
                matrix = tuple(tuple(v % modulus for v in row) for row in matrix)
    return values


def scalar_sum(factor, count, modulus=None):
    """Exact S(k)=1+factor+...+factor**(k-1), optionally modulo m."""
    if count == 0 or modulus == 1:
        return 0
    if factor == 0:
        return 1
    if factor == 1:
        return count if modulus is None else count % modulus
    if modulus is None:
        power = scalar_power(factor, count)
        return (power-1)//(factor-1)
    if factor >= modulus:
        factor %= modulus
        if not factor:
            return 1
        if factor == 1:
            return count % modulus
    if count > 65536 and not modulus & (modulus-1):
        bits = modulus.bit_length()-1
        if factor & 1:
            # S(2^b)=0 modulo 2^b for every odd factor, by doubling.
            count %= modulus
            if not count:
                return 0
        else:
            valuation = (factor & -factor).bit_length()-1
            if count >= (bits+valuation-1)//valuation:
                # factor^count is zero; factor-1 is invertible modulo2^b.
                return -pow(factor-1, -1, modulus) % modulus
    # Division is exact even when r == 0 and factor == 2: Python -1//1=-1.
    r = pow(factor, count, modulus*(factor-1))
    return ((r-1)//(factor-1)) % modulus


def sum_index(factor, target, horizon):
    """Least k<=horizon with S(k)>=target; None if there is no such k."""
    if target <= 0:
        return 0
    if not horizon:
        return None
    if factor == 0:
        return 1 if target <= 1 else None
    if factor == 1:
        return target if target <= horizon else None
    bound = 1+(factor-1)*target
    power = factor.bit_length()-1
    if not factor & (factor-1):
        index = ((bound-1).bit_length()+power-1)//power
        return index if index <= horizon else None
    high = min(horizon, (bound.bit_length()+power-1)//power)
    if pow(factor, high) < bound:
        return None
    low = 0
    while low < high:
        middle = (low+high)//2
        if pow(factor, middle) >= bound:
            high = middle
        else:
            low = middle+1
    return low


def scalar_exit(value, drift, factor, positive, horizon):
    """First k in [0,horizon] where (a+d*S(k)>0) differs from positive."""
    if (value > 0) != positive:
        return 0
    if positive:
        if drift >= 0:
            return None
        target = (value-drift-1)//(-drift)
    else:
        if drift <= 0:
            return None
        target = (-value)//drift+1
    return sum_index(factor, target, horizon)


def scalar_zero(value, drift, factor, horizon):
    if value == 0:
        return 0
    if not drift or (value > 0) == (drift > 0):
        return None
    amount, rem = divmod(-value, drift)
    if rem or amount < 0:
        return None
    k = sum_index(factor, amount, horizon)
    return k if k is not None and scalar_sum(factor, k) == amount else None


@dataclass(frozen=True, slots=True)
class Clock:
    """f*M**(h+r+q*k) = bases[r] + drifts[r]*S_factor(k)."""
    warm: int
    period: int
    factor: int
    bases: tuple
    drifts: tuple

    def value(self, values, count, modulus=None, *, cap=None):
        if count < self.warm:
            raise ValueError('clock warm-up has not elapsed')
        k, r = divmod(count-self.warm, self.period)
        a, d = dot(self.bases[r], values), dot(self.drifts[r], values)
        if not d:
            return a if modulus is None else a % modulus
        if modulus is not None:
            return (a+d*scalar_sum(self.factor, k, modulus)) % modulus
        # S(k) includes factor**(k-1). A term larger than both the
        # allowance and the base by more than a bit cannot cancel into it.
        if (cap is not None and k and self.factor > 1 and
                (k-1)*(self.factor.bit_length()-1)+d.bit_length() > max(cap, a.bit_length())+1):
            return None
        return a+d*scalar_sum(self.factor, k)

    def first_exit(self, values, positive, horizon):
        best = None
        for r, (base, drift) in enumerate(zip(self.bases, self.drifts)):
            origin = self.warm+r
            if origin > horizon:
                break
            k = scalar_exit(dot(base, values), dot(drift, values), self.factor,
                            positive, (horizon-origin)//self.period)
            if k is not None:
                date = origin+self.period*k
                best = date if best is None else min(best, date)
        return best

    def first_zero(self, values, horizon):
        best = None
        for r, (base, drift) in enumerate(zip(self.bases, self.drifts)):
            origin = self.warm+r
            if origin > horizon:
                break
            k = scalar_zero(dot(base, values), dot(drift, values), self.factor,
                            (horizon-origin)//self.period)
            if k is not None:
                date = origin+self.period*k
                best = date if best is None else min(best, date)
        return best


def certify(matrix, reader, periods=(1, 2, 3, 4, 6, 8, 12), max_bits=2048):
    """Prove a scalar clock, or decline. No input values enter this function."""
    n = len(matrix)
    if not any(reader):
        zero = (0,)*n
        return Clock(0, 1, 0, (zero,), (zero,))
    # A budget decline is sticky in the caller's shared structural cache.
    rows = [tuple(reader)]

    def extend(needed):
        while len(rows) <= needed:
            row = rowmul(rows[-1], matrix)
            if any(abs(x).bit_length() > max_bits for x in row):
                return False
            rows.append(row)
        return True
    for h in (0, n):
        for q in periods:
            if not extend(h+2*q):
                return None
            b = tuple(y-x for x, y in zip(rows[h], rows[h+q]))
            c = tuple(y-x for x, y in zip(rows[h+q], rows[h+2*q]))
            if not any(b):
                if any(c):
                    continue
                factor = 0
            else:
                j = next(i for i, x in enumerate(b) if x)
                factor, rem = divmod(c[j], b[j])
                if rem or factor < 0 or any(y != factor*x for x, y in zip(b, c)):
                    continue
            bases = tuple(rows[h+r] for r in range(q))
            drifts = tuple(tuple(y-x for x, y in zip(rows[h+r], rows[h+r+q]))
                           for r in range(q))
            # The identity commutes with M, hence every r inherits it.
            return Clock(h, q, factor, bases, drifts)
    return None
