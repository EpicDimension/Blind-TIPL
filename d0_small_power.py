"""Exact polynomial powers for shared nonnegative matrices.

The owner keeps materialized powers in its existing cache. The general plan
retains a characteristic reduction, shared low powers, and a scalar ladder.
"""
from operator import index
from math import comb, gcd
from contextvars import ContextVar
from contextlib import contextmanager


_UNIPOTENT = {n: tuple((-1)**(n-i+1)*comb(n, i) for i in range(n))
               for n in range(1, 17)}
_MPZ = None
_INTEGER_BITS = ContextVar('integer_bits', default=0)
CONSOLE_BITS = 1 << 20
MATRIX_CELLS = 1 << 20
MATRIX_BITS = 1 << 28
_AGGREGATE_BITS = ContextVar('aggregate_bits', default=MATRIX_BITS)
LIMIT_ERROR = 'La evaluacion supera el limite numerico de la consola.'


class NumericLimitExceeded(RuntimeError):
    def __init__(self, message=LIMIT_ERROR):
        super().__init__(message)


@contextmanager
def numeric_budget(bits, *, aggregate_bits=None):
    """Bound materialized integers within this evaluation. Zero is unlimited."""
    bits = index(bits)
    if bits < 0:
        raise ValueError('numeric budget must be nonnegative')
    if aggregate_bits is not None:
        aggregate_bits = index(aggregate_bits)
        if aggregate_bits < 1:
            raise ValueError('aggregate budget must be positive')
    aggregate_token = None if aggregate_bits is None else _AGGREGATE_BITS.set(aggregate_bits)
    token = _INTEGER_BITS.set(bits)
    try:
        yield
    finally:
        _INTEGER_BITS.reset(token)
        if aggregate_token is not None:
            _AGGREGATE_BITS.reset(aggregate_token)


def check_output_bits(values, bits):
    """Enforce the aggregate bit limit before decimal formatting."""
    if bits:
        for value in values:
            bits -= value.bit_length() or 1
            if bits < 0:
                raise NumericLimitExceeded()


def check_integer_bits(value):
    limit = _INTEGER_BITS.get()
    if limit and value.bit_length() > limit:
        raise NumericLimitExceeded()
    return value


def check_state_bits(values):
    limit = _INTEGER_BITS.get()
    if limit:
        remaining = _AGGREGATE_BITS.get()
        for value in values:
            bits = value.bit_length() or 1
            if bits > limit or bits > remaining:
                raise NumericLimitExceeded()
            remaining -= bits
    return values


def check_integer_row(values):
    limit = _INTEGER_BITS.get()
    if limit and any(value.bit_length() > limit for value in values):
        raise NumericLimitExceeded()
    return values


def check_matrix_size(width):
    if _INTEGER_BITS.get() and width*width > min(MATRIX_CELLS, _AGGREGATE_BITS.get()):
        raise NumericLimitExceeded()


def check_matrix_bits(rows, limit, *, maximum=None):
    remaining = _AGGREGATE_BITS.get()
    for row in rows:
        for value in row:
            bits = int(value).bit_length()
            remaining -= bits or 1
            if (maximum is None and bits > limit) or remaining < 0:
                raise NumericLimitExceeded()
    if maximum is not None and maximum.bit_length() > limit:
        raise NumericLimitExceeded()


def check_product_bits(left, right, limit):
    """Reject an oversized nonzero product using its exact bit lower bound."""
    if left and right and left.bit_length()+right.bit_length()-1 > limit:
        raise NumericLimitExceeded()


def bounded_product(left, right, limit):
    if limit:
        check_product_bits(left, right, limit)
    result = left*right
    if limit and result.bit_length() > limit:
        raise NumericLimitExceeded()
    return result


def binomial_exceeds_bits(n, k, limit):
    """Prove C(n,k) needs more than limit bits, or leave the decision exact."""
    if k < 0 or k > n:
        return False
    k = min(k, n-k)
    if not k:
        return limit < 1
    # Every (n-i)/(k-i) in the product is at least n/k.
    log_lower = (n//k).bit_length()-1
    return k > (limit-1)//log_lower


def bounded_binomial(n, k, limit):
    if limit and binomial_exceeds_bits(n, k, limit):
        raise NumericLimitExceeded()
    result = comb(n, k)
    if limit and result.bit_length() > limit:
        raise NumericLimitExceeded()
    return result


def check_power_bits(base, count, limit):
    if limit and abs(base) > 1 and count > (limit-1)//(base.bit_length()-1):
        raise NumericLimitExceeded()


def optional_mpz():
    """Return the optional GMP integer type after the first large operation."""
    global _MPZ
    if _MPZ is None:
        try:
            from gmpy2 import mpz
        except ImportError:
            _MPZ = False
        else:
            _MPZ = mpz
    return _MPZ


def clear_gmp_cache():
    """Reset detection of the optional GMP integer type."""
    global _MPZ
    _MPZ = None


def dag_degree(owner):
    """Return (c,d) proving (A-cI)^d=0, or decline without a claim."""
    a, n = owner.array, owner.size
    root = int(a[0, 0])
    if any(a[i, i] != root for i in range(n)):
        return None
    pending = [sum(bool(a[i, j]) for j in range(n) if i != j) for i in range(n)]
    order, height = [i for i in range(n) if not pending[i]], [1]*n
    for j in order:
        for i in range(n):
            if i != j and a[i, j]:
                height[i] = max(height[i], height[j]+1)
                pending[i] -= 1
                if not pending[i]:
                    order.append(i)
    return (root, max(height)) if len(order) == n else None


def selected(owner, steps):
    """Cold dispatch; the existing owner cache serves repeated powers."""
    n, bits = owner.size, owner.maximum.bit_length()
    if 4 <= n <= 6:
        return steps >= 64 and (steps >= 1024 or bits > 8)
    if not 7 <= n <= 16 or steps < (4096 if bits <= 8 else 1024):
        return False
    if n >= 9 and steps < 16384:
        dag = dag_degree(owner)
        if dag is not None and dag[0] <= 1:
            return False
    return True


def scalar_power(base, count):
    """Exact integer power, avoiding multiplications for a power-of-two base."""
    limit = _INTEGER_BITS.get()
    if limit:
        check_power_bits(base, count, limit)
    if base > 1:
        if not base & (base-1):
            return 1 << ((base.bit_length()-1)*count)
        if count <= 0xffffffff and base.bit_length()*count >= 4096:
            mpz = optional_mpz()
            if mpz:
                value = mpz(base)**count
                if limit and value.bit_length() > limit:
                    raise NumericLimitExceeded()
                return int(value)
    value = pow(base, count)
    if limit and value.bit_length() > limit:
        raise NumericLimitExceeded()
    return value


def checked_power(base, count):
    """Keep built-in pow for solvers without a numeric budget."""
    return scalar_power(base, count) if _INTEGER_BITS.get() else pow(base, count)


def cubic_convolution(left, right=None):
    """Exact five-product convolution; ``None`` squares one signed cubic row.

    Evaluation at 0, 1, -1, 2 and infinity reconstructs all five coefficients.
    Each interpolation division is exact, including for negative coefficients.
    The caller keeps the cheaper unrolled kernel for small operands.
    """
    x, y, z = left
    if right is None:
        gmp = (type(x) is int and type(y) is int and type(z) is int and
               min(x.bit_length(), y.bit_length(), z.bit_length()) >= 1536 and optional_mpz())
        if gmp:
            x, y, z = gmp(x), gmp(y), gmp(z)
        first, fourth = x*x, z*z
        plus, minus, two = x+y+z, x-y+z, x+2*y+4*z
        plus, minus, two = plus*plus, minus*minus, two*two
    else:
        u, v, w = right
        gmp = (all(type(a) is int for a in (x, y, z, u, v, w)) and
               min(a.bit_length() for a in (x, y, z, u, v, w)) >= 1536 and optional_mpz())
        if gmp:
            x, y, z, u, v, w = map(gmp, (x, y, z, u, v, w))
        first, fourth = x*u, z*w
        plus = (x+y+z)*(u+v+w)
        minus = (x-y+z)*(u-v+w)
        two = (x+2*y+4*z)*(u+2*v+4*w)
    odd = (plus-minus)//2
    middle = (plus+minus)//2-first-fourth
    third = ((two-first-4*middle-16*fourth)//2-odd)//3
    result = first, odd-third, middle, third, fourth
    return tuple(map(int, result)) if gmp else result


def jordan3_coefficients(root, count, ladder):
    """Reduce t**count modulo (t-root)**3, preserving the legacy ladder.

    At exponent k, the exact row is root**(k-2) times
    (C(k-1,2)*root**2, k*(2-k)*root, C(k,2)).  A retained row
    therefore exposes the scalar power needed for one square per new bit.
    Small unseen exponents use the scalar directly without extending a bank.
    """
    if count < 2:
        if count < 0:
            raise ValueError("negative Jordan exponent")
        return (0, 1, 0) if count else (1, 0, 0)
    limit = _INTEGER_BITS.get()
    check_power_bits(root, count-2, limit)
    highest = count.bit_length()-1
    root_square = root*root
    if count < 4096 and len(ladder) <= highest:
        factor = scalar_power(root, count-2)
    else:
        if not ladder:
            ladder.append((0, 1, 0))
        while len(ladder) <= highest:
            if len(ladder) == 1:
                ladder.append((0, 0, 1))
                continue
            exponent = 1 << (len(ladder)-1)
            row = check_integer_row(ladder[-1]) if limit else ladder[-1]
            previous = row[2]//(exponent*(exponent-1)//2)
            factor = previous*previous*root_square
            exponent *= 2
            pairs = exponent*(exponent-1)//2
            row = ((1-exponent+pairs)*root_square*factor,
                   (exponent-2*pairs)*root*factor, pairs*factor)
            if limit:
                check_integer_row(row)
            ladder.append(row)
        if not count & (count-1):
            return check_integer_row(ladder[highest]) if limit else ladder[highest]
        exponent = 1 << highest
        factor = ladder[highest][2]//(exponent*(exponent-1)//2)
        remaining, bit = count-exponent, 0
        while remaining:
            if remaining & 1:
                if bit == 0:
                    factor *= root
                elif bit == 1:
                    factor *= root_square
                else:
                    exponent = 1 << bit
                    factor *= ladder[bit][0]//((exponent-1)*(exponent-2)//2)
            remaining >>= 1
            bit += 1
    pairs = count*(count-1)//2
    result = ((1-count+pairs)*root_square*factor,
              (count-2*pairs)*root*factor, pairs*factor)
    return check_integer_row(result) if limit else result


def legacy_profile(owner):
    """Characteristic coefficients, with the legacy pair/triple orientation."""
    if owner.size == 2:
        a, b, c, d = owner.small
        return 2, a+d, a*d-b*c
    if owner.polynomial is not None:
        return (3,)+owner.polynomial
    a, b, c, d, e, f, g, h, i = map(int, owner.array.flat)
    return (3, a+e+i, a*e+a*i+e*i-b*d-c*g-f*h,
            a*(e*i-f*h)-b*(d*i-f*g)+c*(d*h-e*g))


def _legacy_square(key, value):
    if key[0] == 2:
        _, trace, determinant = key
        p, q = value
        pp = p*p
        return pp*trace+2*p*q, q*q-pp*determinant
    _, trace, minors, determinant = key
    x, y, z = value
    if x.bit_length() > 4096 and y.bit_length() > 4096 and z.bit_length() > 4096:
        first, linear, middle, third, fourth = cubic_convolution(value)
    else:
        first, linear, middle, third, fourth = x*x, 2*x*y, 2*x*z+y*y, 2*y*z, z*z
    third += trace*fourth
    return (first+determinant*third, linear+determinant*fourth-minors*third,
            middle-minors*fourth+trace*third)


def validate_legacy_ladder(key, values, known=None):
    """Prove the full signed prefix and every new square before any mutation."""
    width = key[0]
    if (width not in (2, 3) or not values or
            any(not isinstance(row, tuple) or len(row) != width or
                any(type(v) is not int for v in row) for row in values) or
            values[0] != ((1, 0) if width == 2 else (0, 1, 0))):
        raise ValueError('invalid legacy coefficient ladder')
    common = 0 if known is None else min(len(values), len(known))
    if known is not None and tuple(values[:common]) != tuple(known[:common]):
        raise ValueError('inconsistent validated legacy coefficient prefix')
    for bit in range(max(1, common), len(values)):
        if _legacy_square(key, values[bit-1]) != values[bit]:
            raise ValueError('invalid legacy coefficient square')


def share_legacy(owner, key, steps):
    """Intern only an admitted large ladder, keeping all small misses local."""
    tables = getattr(owner.pool, '_legacy_ladders', None)
    known = None if tables is None else tables.get(key)
    if known is None and steps < 4096:
        return
    ladder = owner.coefficient_squares
    if known is ladder:
        return
    changed = known is None
    if known is None:
        if type(ladder) is tuple:
            ladder = list(ladder)
        if tables is None:
            tables = owner.pool._legacy_ladders = {}
        tables[key] = ladder
    else:
        common = min(len(known), len(ladder))
        if known[:common] != list(ladder[:common]):
            raise ValueError('incompatible legacy coefficient prefix')
        if len(ladder) > common:
            known.extend(ladder[common:])
            changed = True
        ladder = known
    owner.coefficient_squares = ladder
    if changed:
        owner._learn(4)


def _legacy_traces(tables):
    return tuple({key[1] for key in tables if key[0] == width} for width in (2, 3))


def _legacy_candidate(owner, tables, traces):
    width = owner.size
    if width not in (2, 3) or len(owner.coefficient_squares[0]) != width:
        return None
    # Most numeric result matrices have a huge trace and an unused base.
    # Reject those before multiplying their large coefficients for a profile.
    trace = (owner.small[0]+owner.small[3] if width == 2 else
             owner.polynomial[0] if owner.polynomial is not None else
             sum(int(owner.array[i, i]) for i in range(3)))
    if trace not in traces[width-2]:
        return None
    key = legacy_profile(owner)
    return key if key in tables else None


def restore_legacy_ladders(pool, records):
    """Restore trusted scalar banks without retaining trivial pair bases."""
    for owner, values in records:
        if len(values) == 1:
            key = (owner.size,)
            validate_legacy_ladder(key, values)
            owner.coefficient_squares = ((1, 0),) if owner.size == 2 else list(values)
            continue
        key = legacy_profile(owner)
        known = getattr(pool, '_legacy_ladders', {}).get(key)
        validate_legacy_ladder(key, values, known)
        owner.coefficient_squares = list(values)
        if owner.size == 3:
            owner.polynomial = key[1:]
        share_legacy(owner, key, 4096 if len(values) >= 13 else 0)
    tables = getattr(pool, '_legacy_ladders', None)
    if tables:
        traces = _legacy_traces(tables)
        for owner in pool._matrices.values():
            key = _legacy_candidate(owner, tables, traces)
            if key is not None:
                share_legacy(owner, key, 0)


def legacy_representatives(pool):
    """One stable representative per scalar bank, calculated once per SAVE."""
    tables = getattr(pool, '_legacy_ladders', {})
    if not tables:
        return tables, (), {}
    traces, representatives = _legacy_traces(tables), {}
    for owner in pool._matrices.values():
        key = _legacy_candidate(owner, tables, traces)
        if key is not None and (key not in representatives or owner.blob < representatives[key]):
            representatives[key] = owner.blob
    return tables, traces, representatives


def legacy_saved_ladder(owner, context):
    tables, traces, representatives = context
    if not tables:
        return owner.coefficient_squares
    key = _legacy_candidate(owner, tables, traces)
    if key is None:
        return owner.coefficient_squares
    bank = tables[key]
    return bank if owner.blob == representatives[key] else bank[:1]


def track_legacy_candidate(owner):
    """Keep the checkpoint's canonical representative current after a birth."""
    known = getattr(owner.pool, '_legacy_checkpoint_index', None)
    if known is None:
        return
    _, context = known
    tables, traces, representatives = context
    key = _legacy_candidate(owner, tables, traces)
    if key is not None and (key not in representatives or owner.blob < representatives[key]):
        representatives[key] = owner.blob


def _legacy_checkpoint_context(pool):
    tables = getattr(pool, '_legacy_ladders', None)
    if not tables:
        return {}, (), {}
    known = getattr(pool, '_legacy_checkpoint_index', None)
    if known is not None and known[0] == len(tables) and known[1][0] is tables:
        return known[1]
    # Opening a scalar bank can make any earlier matrix with this profile
    # its smallest representative. Between bank births, update on insertion.
    context = legacy_representatives(pool)
    pool._legacy_checkpoint_index = len(tables), context
    return context


def _track_small_representative(representatives, plan):
    owner = plan.basis[1]
    known = representatives.get(plan.modulus)
    if known is None or owner.blob < known.blob:
        representatives[plan.modulus] = owner


def ladder_updates(pool, born, legacy, small):
    """Resolve the existing slot-4/141 encodings for dirty scalar ladders."""
    owners = legacy.union(owner for owner in born if owner.size in (2, 3))
    rows, plans = {}, {}
    if owners:
        tables, traces, representatives = _legacy_checkpoint_context(pool)
        for owner in owners:
            key = _legacy_candidate(owner, tables, traces) if tables else None
            if key is None:
                if len(owner.coefficient_squares[0]) == owner.size:
                    rows[owner] = owner.coefficient_squares
                continue
            representative = pool._matrices[representatives[key]]
            bank = tables[key]
            rows[owner] = bank if owner is representative else bank[:1]
            if owner in legacy:
                rows[representative] = bank
    if small:
        registered = pool._small_powers
        representatives = getattr(pool, '_small_checkpoint_index', None)
        if representatives is None:
            representatives = pool._small_checkpoint_index = {}
            for plan in registered.values():
                if len(plan.modulus) > 1:
                    _track_small_representative(representatives, plan)
        for owner, growth in small.items():
            plan = registered[owner.identity]
            representative = owner if len(plan.modulus) == 1 else representatives[plan.modulus]
            plans[owner] = plan, owner is representative
            if growth and owner is not representative:
                plans[representative] = registered[representative.identity], True
    return rows, plans


def _learn_ladder(owner, slot, ladder, before, key=None):
    if len(ladder) > before and owner.pool._journal is not None:
        owned = sum(8+row.__sizeof__()+sum(value.__sizeof__() for value in row)
                    for row in ladder[before:])
        owner._learn(slot, key, owned)


def _natural(value):
    if isinstance(value, bool) or type(value).__name__ in ('bool', 'bool_'):
        raise ValueError('steps must be a natural integer')
    try:
        value = index(value)
    except TypeError as exc:
        raise ValueError('steps must be a natural integer') from exc
    if value < 0:
        raise ValueError('steps must be a natural integer')
    return value


def product_mod(left, right, modulus):
    """Multiply signed coefficient vectors modulo t^n=sum modulus[i]*t^i."""
    limit = _INTEGER_BITS.get()
    if limit:
        check_integer_row(left)
        check_integer_row(right)
        check_integer_row(modulus)
    n = len(modulus)
    square = left is right
    gmp = (isinstance(left, (tuple, list)) and isinstance(right, (tuple, list)) and left and right and
           max(left[0].bit_length(), left[-1].bit_length()) >= 1536 and
           max(right[0].bit_length(), right[-1].bit_length()) >= 1536 and optional_mpz())
    if gmp:
        left = tuple(map(gmp, left))
        right = left if square else tuple(map(gmp, right))
    result = [0]*(2*n-1)
    if square:
        for i, a in enumerate(left):
            if a:
                result[2*i] += a*a
                for j in range(i+1, n):
                    if right[j]:
                        term = a*right[j]
                        result[i+j] += term+term
    else:
        for i, a in enumerate(left):
            if a:
                for j, b in enumerate(right):
                    if b:
                        result[i+j] += a*b
    for i in range(2*n-2, n-1, -1):
        value = result[i]
        if value:
            if limit:
                check_integer_bits(value)
            for j, coefficient in enumerate(modulus):
                if coefficient:
                    result[i-n+j] += value*coefficient
    coefficients = tuple(map(int, result[:n])) if gmp else tuple(result[:n])
    return check_integer_row(coefficients) if limit else coefficients


def functional_power(owner, steps):
    """Power of a 0/1 matrix sending each input column to at most one output.

    Every source follows a tiny functional graph to a sink or cycle. Nothing
    is retained beyond the ordinary shared result matrix.
    """
    steps = _natural(steps)
    n = owner.size
    if not 4 <= n <= 16:
        return None
    destinations = [-1]*n
    for i, row in enumerate(owner.array):
        for j, value in enumerate(row):
            if value:
                if value != 1 or destinations[j] >= 0:
                    return None
                destinations[j] = i
    if not steps:
        return owner.pool._identity(n)
    result = [[0]*n for _ in range(n)]
    for source in range(n):
        positions, path, vertex = [-1]*n, [], source
        while vertex >= 0 and positions[vertex] < 0:
            positions[vertex] = len(path)
            path.append(vertex)
            vertex = destinations[vertex]
        if steps < len(path):
            target = path[steps]
        elif vertex < 0:
            continue
        else:
            start = positions[vertex]
            target = path[start+(steps-start) % (len(path)-start)]
        result[target][source] = 1
    return owner.pool._matrix(tuple(map(tuple, result)))


def _permutation_accumulator_power(owner, steps):
    """Rotate the permutation and sum full cycles and a suffix at each sink."""
    n = owner.size
    rows = [[] for _ in range(n)]
    for i, j in zip(*owner.array.nonzero()):
        rows[i].append(int(j))
    pred = {i: row[0] for i, row in enumerate(rows) if len(row) == 1}
    if set(pred.values()) != pred.keys():
        return None
    taps = {}
    for i, row in enumerate(rows):
        if i in pred:
            continue
        if i not in row:
            return None
        source = row[1] if row[0] == i else row[0]
        if source not in pred:
            return None
        taps[i] = source

    orbits = {}
    for i in pred:
        if i in orbits:
            continue
        cycle = [i]
        while (following := pred[cycle[-1]]) != i:
            cycle.append(following)
        period = len(cycle)
        repeated = cycle + cycle
        for offset, vertex in enumerate(cycle):
            orbits[vertex] = repeated, period, offset

    result = [[0]*n for _ in rows]
    for i, (cycle, period, offset) in orbits.items():
        result[i][cycle[offset+steps % period]] = 1
    for i, source in taps.items():
        row = result[i]
        row[i] = 1
        cycle, period, offset = orbits[source]
        turns, tail = divmod(steps, period)
        for j in cycle[offset:offset+period]:
            row[j] = turns
        for j in cycle[offset:offset+tail]:
            row[j] += 1
    return owner.pool._matrix(tuple(map(tuple, result)))


def weighted_functional_power(owner, steps):
    """Exact weighted column graph power, retaining no auxiliary plan."""
    steps = _natural(steps)
    n = owner.size
    if not 2 <= n <= 16:
        return None
    if n >= 4 and owner.maximum <= 1:
        if owner.row_sum_bound == 2 and len(owner.live) == n and steps >= 64:
            limit = _INTEGER_BITS.get()
            if not limit or (limit == CONSOLE_BITS and _AGGREGATE_BITS.get() == MATRIX_BITS
                             and steps.bit_length() <= 128):
                result = _permutation_accumulator_power(owner, steps)
                if result is not None:
                    return result
        return functional_power(owner, steps)
    destinations, weights = [-1]*n, [0]*n
    for i, row in enumerate(owner.array):
        for j, value in enumerate(row):
            if value:
                if destinations[j] >= 0:
                    return None
                destinations[j], weights[j] = i, int(value)
    if not steps:
        return owner.pool._identity(n)
    result, powers = [[0]*n for _ in range(n)], {}
    limit = _INTEGER_BITS.get()
    for source in range(n):
        positions, path, vertex = [-1]*n, [], source
        while vertex >= 0 and positions[vertex] < 0:
            positions[vertex] = len(path)
            path.append(vertex)
            vertex = destinations[vertex]
        factor = 1
        if steps < len(path):
            target = path[steps]
            for v in path[:steps]:
                factor = bounded_product(factor, weights[v], limit)
        elif vertex < 0:
            continue
        else:
            start = positions[vertex]
            period = len(path)-start
            quotient, phase = divmod(steps-start, period)
            gain = 1
            for v in path[start:]:
                gain = bounded_product(gain, weights[v], limit)
            # A tail has at most n-period vertices. One low cycle power
            # therefore serves every column; corrections have exponent <=n.
            base = max(0, steps-(n-period))//period
            key = gain, base
            if key not in powers:
                powers[key] = scalar_power(gain, base)
            factor = scalar_power(gain, quotient-base)
            for v in (*path[:start], *path[start:start+phase]):
                factor = bounded_product(factor, weights[v], limit)
            factor = powers[key] if factor == 1 else bounded_product(factor, powers[key], limit)
            target = path[start+phase]
        result[target][source] = factor
    return owner.pool._matrix(tuple(map(tuple, result)))


def _modulus(basis):
    """Newton/Faddeev identities, sharing A^0..A^(n-1) with the plan."""
    n = len(basis)
    traces = [sum(int(matrix.array[i, i]) for i in range(n))
              for matrix in basis[1:]]
    a, b = basis[1].array, basis[-1].array
    # Only the last trace is needed; do not materialize or retain A^n.
    traces.append(sum(int(a[i, j])*int(b[j, i])
                      for i in range(n) for j in range(n)))
    coefficients = [1]
    for k in range(1, n+1):
        value = -sum(coefficients[k-i]*traces[i-1] for i in range(1, k+1))
        value, remainder = divmod(value, k)
        if remainder:
            raise ValueError('invalid small-power trace identity')
        coefficients.append(value)
    return tuple(-value for value in reversed(coefficients[1:]))


def _basis(owner, degree):
    result = [owner.pool._identity(owner.size)]
    if degree > 1:
        result.append(owner)
        for _ in range(2, degree):
            result.append(result[-1].product(owner))
    return result


def _reduce(row, echelon, max_bits=16384):
    if max((abs(v).bit_length() for v in row), default=0) > max_bits:
        return None
    for pivot, previous in echelon:
        if not row[pivot]:
            continue
        a, b = previous[pivot], row[pivot]
        if max(a.bit_length(), abs(b).bit_length())+max(
                (abs(v).bit_length() for v in (*row, *previous)), default=0) > max_bits:
            return None
        row = [a*v-b*w for v, w in zip(row, previous)]
        divisor = gcd(*row)
        if divisor > 1:
            row = [v//divisor for v in row]
    return row


def _insert(row, echelon):
    pivot = next(i for i, v in enumerate(row) if v)
    if row[pivot] < 0:
        row = [-v for v in row]
    echelon.append((pivot, row))
    echelon.sort(key=lambda pair: pair[0])


def _rank(rows, shift, cap=3):
    echelon = []
    for i, values in enumerate(rows):
        row = _reduce([v-1 if shift and i == j else v for j, v in enumerate(values)], echelon)
        if row is None:
            return None
        if any(row):
            if len(echelon) == cap:
                return None
            _insert(row, echelon)
    return len(echelon)


def _annihilates(polynomial, basis):
    n = basis[0].size
    if any(sum(c*int(matrix.array[i, i]) for c, matrix in zip(polynomial, basis))
           for i in range(n)):
        return False
    return not any(sum(c*int(matrix.array[i, j]) for c, matrix in zip(polynomial, basis))
                   for i in range(n) for j in range(n) if i != j)


def _low_rank(owner):
    if owner.maximum.bit_length() > 16384:
        return None
    rows = tuple(tuple(map(int, row)) for row in owner.array)
    n = owner.size
    for shift in (0, 1):
        rank = _rank(rows, shift)
        if rank is None:
            continue
        basis = _basis(owner, rank+1)
        traces = [n]+[sum(int(matrix.array[i, i]) for i in range(n)) for matrix in basis[1:]]
        shifted = [sum(comb(k, j)*(-shift)**(k-j)*traces[j] for j in range(k+1))
                   for k in range(1, rank+1)]
        coefficients = [1]
        for k in range(1, rank+1):
            value = -sum(coefficients[k-i]*shifted[i-1] for i in range(1, k+1))
            value, remainder = divmod(value, k)
            if remainder:
                raise AssertionError('invalid low-rank Newton identity')
            coefficients.append(value)
        polynomial_b, degree = (0,)+tuple(reversed(coefficients)), rank+1
        polynomial = [sum(polynomial_b[k]*comb(k, j)*(-shift)**(k-j)
                          for k in range(j, degree+1)) for j in range(degree+1)]
        # Repeated zero/one modes need not occur in the minimal relation.
        for root in (0, 1):
            while degree > 1:
                quotient = [0]*degree
                quotient[-1] = 1
                for j in range(degree-2, -1, -1):
                    quotient[j] = polynomial[j+1]+root*quotient[j+1]
                if polynomial[0]+root*quotient[0] or not _annihilates(quotient, basis):
                    break
                polynomial, degree = quotient, degree-1
                basis.pop()
        return tuple(-v for v in polynomial[:-1]), tuple(basis)
    return None


def _relation_from_rows(echelon, basis, max_bits):
    degree = len(echelon)
    if [pivot for pivot, _ in echelon] != list(range(degree)):
        return None
    coefficients = [0]*len(basis)
    coefficients[degree] = 1
    for pivot, row in reversed(echelon):
        terms = tuple((a, b) for a, b in zip(row[pivot+1:], coefficients[pivot+1:]) if a and b)
        if (max((abs(a).bit_length()+abs(b).bit_length() for a, b in terms), default=0)
                + max(0, len(terms)-1).bit_length() > max_bits):
            return None
        value = -sum(a*b for a, b in terms)
        coefficients[pivot], remainder = divmod(value, row[pivot])
        if remainder:
            return None
    if not _annihilates(coefficients[:degree+1], basis[:degree+1]):
        return None
    return tuple(-v for v in coefficients[:degree]), tuple(basis[:degree])


def _scan_relation(basis, max_degree, max_bits, early):
    echelon, n = [], basis[0].size
    for i in range(n):
        for j in range(n):
            values = [int(matrix.array[i, j]) for matrix in basis]
            if not any(values):
                continue
            row = _reduce(values, echelon, max_bits)
            if row is None:
                return None
            if any(row):
                if len(echelon) == max_degree:
                    return None
                _insert(row, echelon)
                if early and len(echelon) > 1:
                    found = _relation_from_rows(echelon, basis, max_bits)
                    if found is not None:
                        return found
                    if len(echelon) == max_degree:
                        # Independent constraints uniquely fix a monic
                        # candidate; its failed full identity rules it out.
                        return None
    return _relation_from_rows(echelon, basis, max_bits)


def _short_relation(owner, max_degree=4, max_bits=16384):
    basis = [owner.pool._identity(owner.size), owner]
    # This sufficient bound puts every I..A4 coefficient below512 bits.
    # Thus the former full scan cannot hit a bit cap when a relation exists.
    incremental = 4*(owner.maximum.bit_length()+(owner.size-1).bit_length()) <= 512
    for degree in range(2, max_degree+1):
        if basis[-1].row_sum_bound.bit_length()+owner.maximum.bit_length() > max_bits:
            return None
        basis.append(basis[-1].product(owner))
        if incremental:
            found = _scan_relation(basis, degree, max_bits, True)
            if found is not None:
                return found
    if incremental:
        return None
    early = all(matrix.maximum.bit_length() <= 512 for matrix in basis)
    return _scan_relation(basis, max_degree, max_bits, early)


def _wide_basis(owner):
    dag = dag_degree(owner)
    if dag is not None:
        root, degree = dag
        return (tuple((-1)**(degree-i+1)*comb(degree, i)*root**(degree-i)
                      for i in range(degree)), tuple(_basis(owner, degree)))
    found = _low_rank(owner) or _short_relation(owner)
    if found is not None:
        return found
    basis = tuple(_basis(owner, owner.size))
    return _modulus(basis), basis


def share(plan):
    """Intern a registered, validated plan's scalar table; bases stay owned."""
    if len(plan.modulus) == 1:
        return plan
    pool = plan.basis[0].pool
    if getattr(pool, '_small_powers', {}).get(plan.basis[1].identity) is not plan:
        raise ValueError('sharing requires a registered small-power plan')
    table = getattr(pool, '_small_polynomials', None)
    if table is None:
        table = pool._small_polynomials = {}
    known = table.get(plan.modulus)
    if known is None:
        table[plan.modulus] = plan
    elif known is not plan:
        common = min(len(known.ladder), len(plan.ladder))
        if known.ladder[:common] != plan.ladder[:common]:
            raise ValueError('conflicting shared polynomial ladder')
        # Incoming tails have been validated by restore before registration.
        # Check compatibility before extending a list used by any other owner.
        before = len(known.ladder)
        if len(plan.ladder) > before:
            known.ladder.extend(plan.ladder[common:])
            plan.basis[1]._learn(141, 1)
        plan.modulus, plan.ladder = known.modulus, known.ladder
    representatives = getattr(pool, '_small_checkpoint_index', None)
    if representatives is not None:
        _track_small_representative(representatives, plan)
    return plan


def fibonacci_coefficients(modulus, steps, ladder, reverse_pair=False):
    """Fast Fibonacci/CRT squares, preserving either legacy pair orientation."""
    n = len(modulus)
    c = modulus[2]-1 if n == 3 else None
    if modulus != (1, 1) and not (n == 3 and modulus[0] == -c and modulus[1] == 1-c):
        return None
    if reverse_pair and n != 2:
        raise ValueError('reversed Fibonacci coefficients require a pair')
    limit = _INTEGER_BITS.get()
    if limit and steps >= 2*limit+2:  # F_n >= 2**floor((n-2)/2)
        raise NumericLimitExceeded()
    if steps < n:
        result = (0,)*steps+(1,)+(0,)*(n-steps-1)
        return result[::-1] if reverse_pair else result
    denominator = c*c-c-1 if n == 3 else None
    if 16384 <= steps <= 0xffffffff and optional_mpz():
        from gmpy2 import fib2

        def exact(count):
            following, previous = fib2(count)
            if n == 2:
                pair = int(previous), int(following)
                if limit:
                    check_integer_row(pair)
                return pair[::-1] if reverse_pair else pair
            power = scalar_power(c, count)
            gamma, remainder = divmod(power-previous-c*following, denominator)
            if remainder:
                raise AssertionError('invalid Fibonacci polynomial identity')
            row = int(previous-gamma), int(following-gamma), int(gamma)
            return check_integer_row(row) if limit else row

        depth = steps.bit_length()
        if all(row == exact(1 << bit) for bit, row in enumerate(ladder[:depth])):
            while len(ladder) < depth:
                ladder.append(exact(1 << len(ladder)))
            return ladder[depth-1] if not steps & (steps-1) else exact(steps)
    result, bit = None, 0
    while steps:
        if bit == len(ladder):
            if limit:
                check_integer_row(ladder[-1])
            if n == 2:
                g, f = ladder[-1]
                if reverse_pair:
                    g, f = f, g
            else:
                alpha, beta, gamma = ladder[-1]
                g, f = alpha+gamma, beta+gamma
            s, t = f*f, g*g
            previous, following = s+t, 3*s-2*t+(-2 if bit == 1 else 2)
            if n == 2:
                row = (following, previous) if reverse_pair else (previous, following)
            else:
                if c in (0, 1):
                    square = c
                elif c == -1:
                    square = 1
                else:
                    cp = alpha+c*beta+c*c*gamma
                    square = cp*cp
                gamma, remainder = divmod(square-previous-c*following, denominator)
                if remainder:
                    raise AssertionError('invalid Fibonacci polynomial identity')
                row = previous-gamma, following-gamma, gamma
            ladder.append(check_integer_row(row) if limit else row)
        if steps & 1:
            if limit:
                check_integer_row(ladder[bit])
            if result is None:
                result = ladder[bit]
            elif n == 2:
                u, v = result
                x, y = ladder[bit]
                if reverse_pair:
                    u, v, x, y = v, u, y, x
                ux, vy = u*x, v*y
                constant, linear = ux+vy, (u+v)*(x+y)-ux
                result = (linear, constant) if reverse_pair else (constant, linear)
            else:
                # CRT in Z[t]/((t-c)(t^2-t-1)): the Fibonacci factor
                # needs three products, and evaluation at c needs one.
                alpha, beta, gamma = result
                delta, epsilon, zeta = ladder[bit]
                g, f = alpha+gamma, beta+gamma
                h, k = delta+zeta, epsilon+zeta
                gh = g*h
                previous, following = gh+f*k, (g+f)*(h+k)-gh
                a = alpha+c*beta+c*c*gamma
                b = delta+c*epsilon+c*c*zeta
                gamma, remainder = divmod(a*b-previous-c*following, denominator)
                if remainder:
                    raise AssertionError('invalid Fibonacci polynomial product')
                result = previous-gamma, following-gamma, gamma
            if limit:
                check_integer_row(result)
        bit, steps = bit+1, steps >> 1
    return result


class Binomial:
    """Sparse nilpotent part of a matrix of the form I+N."""
    __slots__ = ('rows', 'degree')

    def __init__(self, rows, degree):
        self.rows, self.degree = rows, degree

    @classmethod
    def cook(cls, owner):
        array, width = owner.array, owner.size
        if any(array[i, i] != 1 for i in range(width)):
            return False
        if owner.scalar_rows is None:
            rows = tuple(tuple((j, int(c)) for j, c in enumerate(row) if j != i and c)
                         for i, row in enumerate(array))
        else:
            rows = tuple(tuple(pair for pair in row if pair[0] != i)
                         for i, row in enumerate(owner.scalar_rows))
        pending = list(map(len, rows))
        if sum(pending) > 8*width:
            return False
        outgoing = [[] for _ in rows]
        for i, row in enumerate(rows):
            for j, _ in row:
                outgoing[j].append(i)
        order = [i for i, count in enumerate(pending) if not count]
        height = [0]*width
        for j in order:
            next_height = height[j]+1
            for i in outgoing[j]:
                if next_height > height[i]:
                    height[i] = next_height
                pending[i] -= 1
                if not pending[i]:
                    order.append(i)
        if len(order) != width:
            return False
        degree = max(height)
        return cls(rows, degree) if degree else False

    def power(self, owner, steps):
        limit = _INTEGER_BITS.get()
        if limit and (self.degree*(steps.bit_length()+owner.row_sum_bound.bit_length()) +
                      self.degree.bit_length()+1 > limit):
            return None
        width = owner.size
        current = tuple(map(dict, self.rows))
        result = [[int(i == j) for j in range(width)] for i in range(width)]
        coefficient = steps
        degree = min(steps, self.degree)
        for k in range(1, degree+1):
            for out, row in zip(result, current):
                for j, value in row.items():
                    out[j] += coefficient*value
            if k == degree:
                break
            following = [{} for _ in self.rows]
            for out, row in zip(following, self.rows):
                for i, scale in row:
                    for j, value in current[i].items():
                        out[j] = out.get(j, 0)+scale*value
            current = following
            coefficient = coefficient*(steps-k)//(k+1)
        return owner.pool._matrix(tuple(map(tuple, result)))


def bounded_nonnegative_power(owner, steps):
    """Retry a signed compact power with bounded nonnegative coefficients."""
    n = owner.size
    check_matrix_size(n)
    if not steps:
        return owner.pool._identity(n)
    return owner.pool._matrix(_bounded_nonnegative_power(owner, steps, None))


def bounded_nonnegative_apply(owner, values, steps):
    """Apply an exact power while charging the resulting state."""
    result = _bounded_nonnegative_power(owner, steps, values)
    return check_state_bits(tuple(row[0] for row in result))


def _bounded_nonnegative_power(owner, steps, values):
    n = owner.size
    # Each other cell of the requested result costs at least one bit.
    cells = n*n if values is None else n
    limit = min(_INTEGER_BITS.get(), _AGGREGATE_BITS.get()-cells+1)
    matrix = tuple(tuple(map(int, row)) for row in owner.array)

    live = 0
    if values is None or all(values):
        # When every column contributes, a path that can extend forever
        # proves overflow even before reaching the requested exponent.
        outgoing = [sum(1 << i for i in range(n) if matrix[i][j]) for j in range(n)]
        live = (1 << n)-1
        while (following := sum(1 << j for j, edges in enumerate(outgoing) if edges & live)) != live:
            live = following

    def overflow(row):
        if live >> row & 1:
            raise NumericLimitExceeded()
        # Finite paths can disappear upon multiplication by a zero.
        return -1

    def product(left, right):
        result = [[0]*len(right[0]) for _ in range(n)]
        for i, row in enumerate(left):
            output = result[i]
            for a, incoming in zip(row, right):
                if not a:
                    continue
                for j, b in enumerate(incoming):
                    if not b or output[j] < 0:
                        continue
                    if a < 0 or b < 0 or a.bit_length()+b.bit_length()-1 > limit:
                        output[j] = overflow(i)
                    else:
                        value = output[j]+a*b
                        output[j] = value if value.bit_length() <= limit else overflow(i)
        return tuple(map(tuple, result))

    square = tuple(tuple(v if v.bit_length() <= limit else overflow(i) for v in row)
                   for i, row in enumerate(matrix))
    result = None if values is None else tuple((value,) for value in values)
    while steps:
        if steps & 1:
            result = square if result is None else product(square, result)
        steps >>= 1
        if steps:
            following = product(square, square)
            if following == square:
                result = square if result is None else product(square, result)
                break
            square = following
    if any(value < 0 for row in result for value in row):
        raise NumericLimitExceeded()
    return result


class Plan:
    __slots__ = ('modulus', 'basis', 'ladder')

    def __init__(self, owner):
        n = owner.size
        if not 4 <= n <= 16:
            raise ValueError('small-power plan requires width 4..16')
        if n <= 6:
            self.basis = tuple(_basis(owner, n))
            self.modulus = _modulus(self.basis)
        else:
            self.modulus, self.basis = _wide_basis(owner)
        degree = len(self.modulus)
        self.ladder = [(0, 1)+(0,)*(degree-2)] if degree > 1 else []

    def coefficients(self, steps):
        before = len(self.ladder)
        try:
            return self._coefficients(steps)
        finally:
            if len(self.ladder) > before:
                owner = self.basis[1]
                if getattr(owner.pool, '_small_powers', {}).get(owner.identity) is self:
                    _learn_ladder(owner, 141, self.ladder, before, 1)

    def _coefficients(self, steps):
        remaining = _natural(steps)
        n = len(self.modulus)
        if n == 1:
            return (scalar_power(self.modulus[0], remaining),)
        if not remaining:
            return (1,)+(0,)*(n-1)
        if remaining < n:
            return (0,)*remaining+(1,)+(0,)*(n-remaining-1)
        if n <= 3:
            result = fibonacci_coefficients(self.modulus, remaining, self.ladder)
            if result is not None:
                return result
        nonzero = tuple((i, value) for i, value in enumerate(self.modulus) if value)
        if not nonzero:
            return (0,)*n
        if len(nonzero) == 1 and nonzero[0][1] == 1:
            m = nonzero[0][0]
            reduced = m+(remaining-m) % (n-m)
            return (0,)*reduced+(1,)+(0,)*(n-reduced-1)
        limit = _INTEGER_BITS.get()
        unipotent = self.modulus == _UNIPOTENT[n]
        if unipotent and not limit:
            # t^T = sum_j binom(T,j) (t-1)^j modulo (t-1)^n.
            # This uses O(n) big-integer operations even for an enormous T.
            choose = [1]
            for j in range(1, n):
                choose.append(choose[-1]*(remaining-j+1)//j)
            return check_integer_row(tuple(sum((-1)**(j-i)*choose[j]*comb(j, i)
                                               for j in range(i, n)) for i in range(n)))
        root, remainder = divmod(self.modulus[-1], n)
        if unipotent or (not remainder and root > 1 and
                all(value == (-1)**(n-i+1)*comb(n, i)*root**(n-i)
                    for i, value in enumerate(self.modulus))):
            # Taylor reduction at the sole root c. Share c^(T-n+1) instead
            # of computing n powers or constructing a scalar square ladder.
            factor, coefficients = scalar_power(root, remaining-n+1), [0]*n
            for i in range(n-1, -1, -1):
                left = bounded_binomial(remaining, i, limit)
                right = bounded_binomial(remaining-i-1, n-1-i, limit)
                coefficient = bounded_product(bounded_product(factor, left, limit), right, limit)
                coefficients[i] = -coefficient if (n-1-i) & 1 else coefficient
                if i:
                    factor = bounded_product(factor, root, limit)
            return tuple(coefficients)
        result, bit = None, 0
        while remaining:
            if bit == len(self.ladder):
                previous = self.ladder[-1]
                self.ladder.append(product_mod(previous, previous, self.modulus))
            if remaining & 1:
                row = self.ladder[bit]
                if limit:
                    check_integer_row(row)
                result = row if result is None else product_mod(result, row, self.modulus)
            remaining >>= 1
            bit += 1
        return result

    def power(self, steps):
        steps = _natural(steps)
        if not steps:
            return self.basis[0]
        degree, n, pool = len(self.modulus), self.basis[0].size, self.basis[0].pool
        if degree == 2 and not self.modulus[0] and self.modulus[1] >= 0:
            factor = scalar_power(self.modulus[1], steps-1)
            if factor == 1:
                return self.basis[1]
            return pool._matrix(tuple(tuple(factor*int(v) for v in row)
                                      for row in self.basis[1].array))
        if (degree == 3 and not self.modulus[0] and self.modulus[1] <= 0 and
                self.modulus[2] == 1-self.modulus[1]):
            gain = -self.modulus[1]
            factor = steps-1 if gain == 1 else (scalar_power(gain, steps-1)-1)//(gain-1)
            if not factor:
                return self.basis[1]
            if factor == 1:
                return self.basis[2]
            a, b = self.basis[1].array, self.basis[2].array
            return pool._matrix(tuple(tuple(int(a[i, j])+factor*(int(b[i, j])-int(a[i, j]))
                                            for j in range(n)) for i in range(n)))
        coefficients = self.coefficients(steps)
        terms = tuple((weight, matrix) for weight, matrix in zip(coefficients, self.basis)
                      if weight)
        if len(terms) == 1 and terms[0][0] == 1:
            return terms[0][1]
        rows = [[0]*n for _ in range(n)]
        # Every existing 4..6 Matrix already has sparse Python scalar readers.
        # Reuse those; a second transposed tuple cache would duplicate n^3 refs.
        for weight, matrix in terms:
            if matrix.scalar_rows is not None:
                for i, row in enumerate(matrix.scalar_rows):
                    for j, value in row:
                        rows[i][j] += weight*value
            else:
                for i, row in enumerate(matrix.array):
                    for j, value in enumerate(row):
                        if value:
                            rows[i][j] += weight*int(value)
        if any(value < 0 for row in rows for value in row):
            raise AssertionError('negative Cayley--Hamilton materialization')
        return pool._matrix(tuple(map(tuple, rows)))

    def snapshot(self, encode_matrix):
        return (1 if self.basis[0].size <= 6 else 2, self.modulus,
                tuple(map(encode_matrix, self.basis)), tuple(self.ladder))

    @classmethod
    def restore(cls, owner, decode_matrix, data):
        return restore(owner, decode_matrix, data)


def _snapshot(data):
    if (not isinstance(data, tuple) or len(data) != 4 or type(data[0]) is not int or data[0] not in (1, 2) or
            not isinstance(data[1], tuple) or not 1 <= len(data[1]) <= 16 or
            (data[0] == 1 and len(data[1]) not in (4, 5, 6)) or
            any(type(v) is not int for v in data[1]) or not isinstance(data[2], tuple) or
            len(data[2]) != len(data[1]) or
            any(type(v) is not int or v < 0 for v in data[2]) or
            not isinstance(data[3], tuple)):
        raise ValueError('invalid small-power snapshot')
    n = len(data[1])
    if ((n == 1 and data[3]) or (n > 1 and not data[3]) or
            any(not isinstance(row, tuple) or len(row) != n or any(type(v) is not int for v in row)
                for row in data[3]) or
            (n > 1 and data[3][0] != (0, 1)+(0,)*(n-2))):
        raise ValueError('invalid small-power ladder')
    return data


def restore(owner, decode_matrix, data):
    version, modulus, identifiers, ladder = _snapshot(data)
    n = owner.size
    if ((version == 1 and (n != len(modulus) or n not in (4, 5, 6))) or
            (version == 2 and (not 7 <= n <= 16 or len(modulus) > n))):
        raise ValueError('small-power owner width mismatch')
    basis = tuple(map(decode_matrix, identifiers))
    if (any(matrix.size != n or matrix.pool is not owner.pool for matrix in basis) or
            not basis[0].is_identity or (len(basis) > 1 and basis[1] is not owner)):
        raise ValueError('invalid small-power basis owner')
    rows = [tuple(tuple(map(int, row)) for row in matrix.array) for matrix in basis]
    previous = rows[0]
    a = tuple(tuple(map(int, row)) for row in owner.array)
    for current in rows[1:]:
        expected = tuple(tuple(sum(a[i][k]*previous[k][j] for k in range(n))
                               for j in range(n)) for i in range(n))
        if current != expected:
            raise ValueError('invalid small-power basis identity')
        previous = current
    if version == 1 and _modulus(basis) != modulus:
        raise ValueError('invalid small-power characteristic polynomial')
    for i in range(n):
        for j in range(n):
            actual = sum(a[i][k]*previous[k][j] for k in range(n))
            if actual != sum(c*matrix[i][j] for c, matrix in zip(modulus, rows)):
                raise ValueError('invalid Cayley--Hamilton identity')
    # Previously registered owners already proved this scalar prefix. Compare
    # every value; only a longer incoming suffix needs new square identities.
    known = getattr(owner.pool, '_small_polynomials', {}).get(modulus)
    common = 0
    if known is not None:
        common = min(len(known.ladder), len(ladder))
        if tuple(known.ladder[:common]) != ladder[:common]:
            raise ValueError('conflicting verified polynomial prefix')
    for bit in range(max(1, common), len(ladder)):
        previous = ladder[bit-1]
        if product_mod(previous, previous, modulus) != ladder[bit]:
            raise ValueError('invalid small-power square identity')
    plan = object.__new__(Plan)
    plan.modulus, plan.basis, plan.ladder = modulus, basis, list(ladder)
    return plan


def merge_snapshots(left, right):
    left, right = _snapshot(left), _snapshot(right)
    if left[:3] != right[:3]:
        raise ValueError('incompatible small-power bases')
    common = min(len(left[3]), len(right[3]))
    if left[3][:common] != right[3][:common]:
        raise ValueError('conflicting small-power ladder')
    # The merge helper also serves SQLite's atomic save path. A corrupt old
    # suffix must fail here, before it can replace a valid in-memory prefix.
    longer = left if len(left[3]) >= len(right[3]) else right
    for previous, current in zip(longer[3], longer[3][1:]):
        if product_mod(previous, previous, longer[1]) != current:
            raise ValueError('invalid small-power square identity')
    return longer
