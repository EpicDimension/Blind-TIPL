"""Two positive affine maps with fixed delays; exact original-pass readers.

Only preparation uses normalized rational pairs. Curves contain integer
coefficients and one positive common denominator; root searches never perform
rational arithmetic. No input-dependent object is retained by the descriptor.
"""
from math import gcd
from sys import getsizeof
from d0_hot import row_dot
from d0_guarded import _add
from d0_small_power import check_state_bits
from finite_returns import _literal


def _ceildiv(a, b):
    return -(-a//b)


def _ceil_log(base, value):
    if value <= 1:
        return 0
    if base >= value:
        return 1
    if not base & (base-1):
        return ((value-1).bit_length()+base.bit_length()-2)//(base.bit_length()-1)
    lo = 0
    hi = (value.bit_length()+base.bit_length()-2)//(base.bit_length()-1)
    while lo < hi:
        mid = (lo+hi)//2
        if pow(base, mid) >= value:
            hi = mid
        else:
            lo = mid+1
    return lo


class _Powers:
    """Bounded scratch space for powers shared by a query's lag readers."""
    __slots__ = ('base', 'values', 'remaining')

    def __init__(self, base):
        self.base, self.values, self.remaining = base, {}, 32 * 1024

    def __call__(self, exponent):
        value = self.values.get(exponent)
        if value is None:
            value = pow(self.base, exponent)
            size = 64 + getsizeof(value) + getsizeof(exponent)
            if len(self.values) < 128 and size <= self.remaining:
                self.values[exponent] = value
                self.remaining -= size
        return value


def _affine(a, cost, value, count, powers=None):
    if a == 1:
        return value+count*cost
    power = pow(a, count) if powers is None else powers(count)
    return power*value+cost*((power-1)//(a-1))


class _Q:
    """Small preparation-only rational; hot curves are integer tuples."""
    __slots__ = ('n', 'd')
    def __init__(self, n=0, d=1):
        if isinstance(n, _Q):
            self.n, self.d = n.n, n.d
            return
        if d < 0:
            n, d = -n, -d
        g = gcd(n, d)
        self.n, self.d = n//g, d//g
    def __add__(self, other):
        other = _Q(other)
        return _Q(self.n*other.d+other.n*self.d, self.d*other.d)
    __radd__ = __add__
    def __neg__(self):
        return _Q(-self.n, self.d)
    def __sub__(self, other):
        return self+-_Q(other)
    def __rsub__(self, other):
        return _Q(other)+-self
    def __mul__(self, other):
        other = _Q(other)
        return _Q(self.n*other.n, self.d*other.d)
    __rmul__ = __mul__


def _pf(base, exponent):
    return _Q(pow(base, exponent)) if exponent >= 0 else _Q(1, pow(base, -exponent))


def _curve(coefficients):
    coefficients = tuple(_Q(c) for c in coefficients)
    denominator = 1
    for c in coefficients:
        denominator = denominator//gcd(denominator, c.d)*c.d
    nums = tuple(c.n*(denominator//c.d) for c in coefficients)
    common = gcd(denominator, gcd(gcd(nums[0], nums[1]), gcd(nums[2], nums[3])))
    return tuple(c//common for c in nums)+(denominator//common,)


_ZERO = (0, 0, 0, 0, 1)


def _value(c, m, r, z):
    # Inactive powers must not materialize exponential-size integers.
    return ((c[0]*pow(r, m) if c[0] else 0)+
            (c[1]*pow(z, m) if c[1] else 0)+c[2]*m+c[3])


def _difference(c, d):
    return tuple(c[i]*d[4]-d[i]*c[4] for i in range(4))+(c[4]*d[4],)


def _assert_curve(c, r, z):
    if r > 1:
        if c[2]:
            raise ArithmeticError('invalid exponential reader')
    elif c[0]:
        raise ArithmeticError('unit base must be folded into constant')


def _intervals(c, lo, hi, r, z):
    _assert_curve(c, r, z)
    if lo >= hi:
        return ((lo, hi),)
    derivative = (c[0]*(r-1), c[1]*(z-1), 0, c[2], c[4])
    a, b = _value(derivative, lo, r, z), _value(derivative, hi-1, r, z)
    if a == b or (a > 0 and b > 0) or (a < 0 and b < 0):
        return ((lo, hi),)
    left, right = lo, hi-1
    increasing = a < b
    while left <= right:
        mid = (left+right)//2
        v = _value(derivative, mid, r, z)
        if v == 0:
            # f(mid) == f(mid+1). Give each tied endpoint to its own
            # monotone span so crossings can also end the tie at mid+2.
            return ((lo, mid), (mid+1, hi))
        crossed = v > 0 if increasing else v < 0
        if crossed:
            right = mid-1
        else:
            left = mid+1
    return ((lo, left), (left, hi))


def _crossings(c, lo, hi, r, z):
    _assert_curve(c, r, z)
    events = set()
    if not any(c[:4]):
        return events
    if hi is None:
        if c[1]:
            raise ArithmeticError('an infinite reader has a second growth base')
        if r > 1 and c[0]:
            num, den = -c[3], c[0]
            if den < 0:
                num, den = -num, -den
            if num > 0:
                k = _ceil_log(r, _ceildiv(num, den))
                events.update((max(lo, k), max(lo, k+1)))
        elif r == 1 and c[2]:
            num, den = -c[3], c[2]
            if den < 0:
                num, den = -num, -den
            k = _ceildiv(num, den)
            events.update((max(lo, k), max(lo, k+1)))
        return events
    if hi <= lo:
        return events
    for left, right in _intervals(c, lo, hi-1, r, z):
        a, b = _value(c, left, r, z), _value(c, right, r, z)
        if a == 0:
            events.update((left, left+1))
        if b == 0:
            events.update((right, right+1))
        if a*b >= 0:
            continue
        increasing, l, u = a < 0, left, right
        while l < u:
            mid = (l+u)//2
            v = _value(c, mid, r, z)
            crossed = v >= 0 if increasing else v <= 0
            if crossed:
                u = mid
            else:
                l = mid+1
        events.update((l, l+1))
    return {m for m in events if lo <= m < hi}


def _first_root(c, lo, hi, r, z):
    _assert_curve(c, r, z)
    if not any(c[:4]):
        return lo
    if hi is None:
        if c[1]:
            raise ArithmeticError('infinite two-base reader')
        if r > 1:
            if not c[0]:
                return lo if not c[3] else None
            num, den = -c[3], c[0]
            if num % den or num//den <= 0:
                return None
            value = num//den
            k = _ceil_log(r, value)
            return k if k >= lo and pow(r, k) == value else None
        if not c[2]:
            return lo if not c[3] else None
        return -c[3]//c[2] if -c[3] % c[2] == 0 and -c[3]//c[2] >= lo else None
    for m in sorted({lo}|_crossings(c, lo, hi, r, z)):
        if _value(c, m, r, z) == 0:
            return m
    return None


def _envelope(candidates, start, r, z):
    """Associative balanced minimum; discarded curves never meet again."""
    profiles = [tuple((max(start, lo), hi, c) for lo, hi, c in pieces
                      if hi is None or hi > start) for pieces in candidates]
    while len(profiles) > 1:
        profiles = [_merge_profiles(profiles[i], profiles[i+1], r, z)
                    if i+1 < len(profiles) else profiles[i]
                    for i in range(0, len(profiles), 2)]
    return profiles[0]


def _ordered_profile(pieces):
    previous = 0
    for index, (lo, hi, _) in enumerate(pieces):
        if ((index and (previous is None or previous > lo)) or
                (hi is not None and hi <= lo)):
            return False
        previous = hi
    return True


def _profile_spans(left, right):
    """Visit the union of both endpoint streams without sorting."""
    a, b = iter(left), iter(right)
    first, second = next(a, None), next(b, None)
    if first is None and second is None:
        return
    lo = (second[0] if first is None else first[0] if second is None
          else min(first[0], second[0]))
    while first is not None or second is not None:
        if first is not None and first[1] == lo:
            first = next(a, None)
        if second is not None and second[1] == lo:
            second = next(b, None)
        a_active = first is not None and first[0] <= lo
        b_active = second is not None and second[0] <= lo
        a_end = None if first is None else first[1] if a_active else first[0]
        b_end = None if second is None else second[1] if b_active else second[0]
        hi = b_end if a_end is None else a_end if b_end is None else min(a_end, b_end)
        if a_active or b_active:
            yield lo, hi, first[2] if a_active else None, second[2] if b_active else None
        if hi is None:
            return
        lo = hi


def _unordered_profile_spans(left, right):
    coarse = sorted({v for pieces in (left, right) for lo, hi, _ in pieces
                     for v in (lo, hi) if v is not None})

    def active(pieces, m):
        return next((c for lo, hi, c in pieces if lo <= m and (hi is None or m < hi)), None)

    for index, lo in enumerate(coarse):
        hi = coarse[index+1] if index+1 < len(coarse) else None
        a, b = active(left, lo), active(right, lo)
        if a is not None or b is not None:
            yield lo, hi, a, b


def _merge_profiles(left, right, r, z):
    spans = (_profile_spans if _ordered_profile(left) and _ordered_profile(right)
             else _unordered_profile_spans)
    out = []
    for lo, hi, a, b in spans(left, right):
        events = (sorted({lo}|_crossings(_difference(a, b), lo, hi, r, z))
                  if a is not None and b is not None else [lo])
        for index, at in enumerate(events):
            end = events[index+1] if index+1 < len(events) else hi
            best = (b if a is None else a if b is None else
                    a if _value(a, at, r, z)*b[4] <= _value(b, at, r, z)*a[4] else b)
            if out and out[-1][1] == at and out[-1][2] == best:
                out[-1] = out[-1][0], end, best
            else:
                out.append((at, end, best))
    return tuple(out)


class _Model:
    __slots__ = ('p', 'q', 'a', 'b', 'A', 'B', 'g', 'pp', 'qq', 'inv', 'outer', 'R', 'Z')
    def __init__(self, p, q, a, b, A, B):
        g = gcd(p, q)
        if a == b == 1:
            prefer = A*q <= B*p
        elif a == 1:
            prefer = True
        elif b == 1:
            prefer = False
        else:
            r, z = pow(a, q//g), pow(b, p//g)
            prefer = r < z or r == z and A*(b-1) <= B*(a-1)
        if not prefer:
            p, q, a, b, A, B = q, p, b, a, B, A
        self.p, self.q, self.a, self.b, self.A, self.B = p, q, a, b, A, B
        self.g, self.pp, self.qq = g, p//g, q//g
        self.inv = pow(self.qq, -1, self.pp) if self.pp > 1 else 0
        self.outer = (a-1)*B <= (b-1)*A
        self.R, self.Z = pow(a, self.qq), pow(b, self.pp)

    def threshold(self, x):
        if not self.outer or self.R == self.Z:
            return 0
        a, b, A, B = self.a, self.b, self.A, self.B
        cn = (b-1)*x+B
        if a == 1:
            num, den = self.qq*A*(b-1), cn*(self.Z-1)
        else:
            dn = (b-1)*A-(a-1)*B
            num, den = dn*(self.R-1), (a-1)*cn*(self.Z-self.R)
        return _ceil_log(b, _ceildiv(num, den)) if den else -1

    def cost(self, n, x, threshold=None, powers=(None, None)):
        if n < 0 or n % self.g:
            return None
        p, q, a, b, A, B = self.p, self.q, self.a, self.b, self.A, self.B
        j = (n//self.g*self.inv) % self.pp if self.pp > 1 else 0
        if j > n//q:
            return None
        if self.outer and self.R < self.Z:
            residue = j
            maximum = residue+(n//q-residue)//self.pp*self.pp
            if threshold is None:
                threshold = self.threshold(x)
            if threshold < 0:
                j = maximum
            else:
                j += max(0, _ceildiv(threshold-j, self.pp))*self.pp
                j = min(j, maximum)
        i = (n-j*q)//p
        pa, pb = powers
        if self.outer:
            return _affine(a, A, _affine(b, B, x, j, pb), i, pa)
        return _affine(b, B, _affine(a, A, x, i, pa), j, pb)


class _Cumulant:
    __slots__ = ('model', 'prefix', 'H', 'period', 'seeds', 'profiles')
    def __init__(self, model, prefix):
        self.model, self.prefix = model, tuple(prefix)
        self.H = len(prefix)-1
        self.period = model.p*model.q//model.g
        seeds = []
        for delay, gain, cost in ((model.p, model.a, model.A), (model.q, model.b, model.B)):
            for s in range(self.H-delay+1, self.H+1):
                value = cost+gain*(prefix[s] if s >= 0 else 0)
                seeds.append((s+delay, value, model.threshold(value)))
        self.seeds, self.profiles = tuple(seeds), {}

    def at(self, t, powers=(None, None)):
        if t <= self.H:
            return self.prefix[t] if t >= 0 else 0
        model = self.model
        if not model.A or not model.B:
            return 0
        if self.profiles:
            m, r = divmod(t, self.period)
            if r in self.profiles:
                c = self.piece(r, m)
                num = _value(c, m, model.R, model.Z)
                if num % c[4]:
                    raise ArithmeticError('nonintegral cumulative reader')
                return num//c[4]
        best = None
        for offset, value, threshold in self.seeds:
            candidate = model.cost(t-offset, value, threshold, powers)
            if candidate is not None and (best is None or candidate < best):
                best = candidate
        if best is None:
            raise ArithmeticError('missing causal cumulative seed')
        return best

    def compile(self, phase):
        if phase in self.profiles:
            return self.profiles[phase]
        model = self.model
        p, q, a, b, A, B = model.p, model.q, model.a, model.b, model.A, model.B
        pp, qq, R, Z = model.pp, model.qq, model.R, model.Z
        start = max(0, _ceildiv(self.H+1-phase, self.period))
        if not A or not B:
            profile = ((start, None, _ZERO),)
            self.profiles[phase] = profile
            return profile
        candidates = []
        for offset, x, threshold in self.seeds:
            n0 = phase-offset
            if n0 % model.g:
                continue
            jr = n0//model.g*model.inv % pp if pp > 1 else 0
            i0 = (n0-jr*q)//p
            c, ir = divmod(i0, qq)
            available = max(0, -c)
            if a == b == 1:
                curve = _curve((0, 0, qq*A, x+jr*B+i0*A))
                candidates.append(((available, None, curve),))
                continue
            if not model.outer or R == Z:
                if model.outer:
                    C = _pf(a, i0)*(_affine(b, B, x, jr)+_Q(A, a-1))
                    D = _Q(-A, a-1)
                else:
                    bj = pow(b, jr)
                    C = bj*_pf(a, i0)*(x+_Q(A, a-1))
                    D = _Q(B*(bj-1), b-1)-_Q(bj*A, a-1)
                candidates.append(((available, None, _curve((C, 0, 0, D))),))
                continue
            kcap = max(0, _ceildiv(threshold-jr, pp))
            jcap, switch = jr+pp*kcap, kcap-c
            parts = []
            if available < switch:
                jbase = jr+pp*c
                if a == 1:
                    C = _pf(b, jbase)*(x+_Q(B, b-1))
                    D = _Q(ir*A)-_Q(B, b-1)
                else:
                    ai = pow(a, ir)
                    C = ai*_pf(b, jbase)*(x+_Q(B, b-1))
                    D = ai*(_Q(A, a-1)-_Q(B, b-1))-_Q(A, a-1)
                parts.append((available, switch, _curve((0, C, 0, D))))
            lo, ibase = max(available, switch), i0-qq*kcap
            gx = _affine(b, B, x, jcap)
            if a == 1:
                tail = _curve((0, 0, qq*A, gx+ibase*A))
            else:
                tail = _curve((_pf(a, ibase)*(gx+_Q(A, a-1)), 0, 0, _Q(-A, a-1)))
            parts.append((lo, None, tail))
            candidates.append(tuple(parts))
        profile = _envelope(candidates, start, R, Z)
        self.profiles[phase] = profile
        return profile

    def piece(self, phase, m):
        return next(c for lo, hi, c in self.profiles[phase] if lo <= m and (hi is None or m < hi))


def _ordinary(rows, width):
    matrix = [((i, 1),) for i in range(width)]
    for (source,), guards, targets in rows:
        if guards:
            raise ValueError('matrix requires a fixed unguarded face')
        amount = matrix[source]
        matrix[source] = ()
        for target in targets:
            matrix[target] = _add(matrix[target], amount)
    return tuple(matrix)


def _compose_row(row, matrix):
    if not row:
        return ()
    if len(row) == 1 and row[0][1] == 1:
        return matrix[row[0][0]]
    sums = {}
    for i, c in row:
        for j, d in matrix[i]:
            sums[j] = sums.get(j, 0)+c*d
    return tuple(sorted(sums.items()))


def _fixed_rows(matrix):
    power = tuple(((i, 1),) for i in range(len(matrix)))
    for steps in range(len(matrix)+1):
        following = tuple(_compose_row(row, power) for row in matrix)
        if following == power:
            return steps, power
        power = following
    raise ArithmeticError('ordinary face is not eventually idempotent')


def _projection_rows(rows):
    return tuple(row[0][0] if len(row) == 1 and row[0][1] == 1 else row
                 for row in rows)


def _project(rows, values):
    return tuple(values[row] if type(row) is int else row_dot(row, values) if row else 0
                 for row in rows)


def _dense_rows(rows, width):
    zero = (0,)*width
    result = []
    for row in rows:
        if type(row) is not int and not row:
            result.append(zero)
            continue
        values = list(zero)
        if type(row) is int:
            values[row] = 1
        else:
            for j, c in row:
                values[j] = c
        result.append(tuple(values))
    return tuple(result)


class Descriptor:
    __slots__ = ('spec', 'width', 'pre', 'rotated', 'parameters', 'banks', '_P', 'H', '_W', '_Bmat', 'depth', 'start',
                 '_positive_mask', '_positive_window')
    def __init__(self, spec):
        self.spec, self.width = spec, spec.width
        pc, banks, p, q, a, b = spec.data
        self.banks, self.parameters = banks, (p, q, a, b)
        rows, n = spec.program, spec.width
        self.pre, post = rows[:pc], rows[pc+1:]
        self.rotated = (rows[pc],)+post+self.pre
        ordinary = _ordinary(self.rotated[1:], n)
        self.H, projection = _fixed_rows(ordinary)
        self._P = _projection_rows(projection)
        self._Bmat = _projection_rows(_ordinary(post, n))
        advance = _projection_rows(ordinary)
        impulse = tuple(int(v in rows[pc][2])-int(v in rows[pc][0]) for v in range(n))
        packet = _project(advance, impulse)
        previous, readers = (0,)*n, []
        if pc:
            previous = _project(self._Bmat, impulse)
            readers.append(tuple((i, c) for i, c in enumerate(previous) if c))
        # The reader for a lag is the difference between consecutive impulse
        # responses, expressed at the original pass boundary.
        for age in range(self.H+1):
            current = _project(self._Bmat, packet) if pc else packet
            readers.append(tuple((i, c-old) for i, (old, c) in enumerate(zip(previous, current)) if c != old))
            if age != self.H:
                packet = _project(advance, packet)
            previous = current
        self._W, self.depth = tuple(readers), len(readers)-1
        self.start = self.H+self.depth+1
        # A forced positive delta emits a constant support bit and clears
        # both banks. This is a lower bound whenever the real flow is positive.
        # Its monotone affine support map reaches its least fixed point in at
        # most n strict increases. No numeric input belongs to this proof.
        bits, rounds = 0, 0
        while True:
            following = bits
            for sources, _, targets in rows:
                if len(sources) == 2:
                    following &= ~sum(1 << v for v in sources)
                    positive = True
                else:
                    positive = bool(following >> sources[0] & 1)
                    following &= ~(1 << sources[0])
                if positive:
                    following |= sum(1 << v for v in targets)
            if following == bits:
                break
            bits, rounds = following, rounds+1
        self._positive_mask = bits
        self._positive_window = max(p, q, rounds)

    @property
    def P(self):
        return _dense_rows(self._P, self.width)

    @property
    def W(self):
        return _dense_rows(self._W, self.width)

    @property
    def Bmat(self):
        return _dense_rows(self._Bmat, self.width)

    def _query(self, initial):
        cut = _literal(self.pre, initial)
        px = _project(self._P, cut)
        model = _Model(*self.parameters, px[self.banks[0]], px[self.banks[1]])
        prefix, x = [0], cut
        for _ in range(self.H):
            x, q, _ = _literal(self.rotated, x, (0,))
            prefix.append(prefix[-1]+q[0])
        return _Cumulant(model, prefix), (_project(self._Bmat, px) if self.pre else px)

    def apply(self, initial, steps):
        initial = check_state_bits(tuple(initial))
        if steps < self.start:
            state = initial
            for _ in range(steps):
                state = check_state_bits(_literal(self.spec.program, state))
            return state
        cumulative, constant = self._query(initial)
        values = list(constant)
        model = cumulative.model
        powers = (None, None)
        if len(cumulative.seeds) >= 12 and steps >= 128*max(model.p, model.q):
            powers = (_Powers(model.a) if model.a != 1 else None,
                      _Powers(model.b) if model.b != 1 else None)
        for j, reader in enumerate(self._W):
            if not reader:
                continue
            q = cumulative.at(steps-j, powers)
            if q:
                for i, c in reader:
                    values[i] += q if c == 1 else c*q
        if min(values, default=0) < 0:
            raise ArithmeticError('negative original-pass reader')
        return check_state_bits(tuple(values))

    def bounded_zero_probe(self, initial, horizon, variable):
        """A date or -1 from the positive prefix, None if the probe declines."""
        if not (self._positive_mask >> variable & 1) or horizon < self.start:
            return None
        rows = self.spec.program
        if (self.start * len(rows) > 2048 or initial.count(0) > len(initial)//2 or
                max(initial).bit_length() > 256):
            return None
        state, streak = initial, 0
        for elapsed in range(1, self.start+1):
            state, flow, _ = _literal(rows, state, (0,))
            if not state[variable]:
                return elapsed
            if max(state).bit_length() > 256:
                return None
            if flow[0]:
                streak += 1
            elif elapsed > self.start-self._positive_window:
                return None
            else:
                streak = 0
        return -1 if streak >= self._positive_window else None

    def first_zero(self, initial, variable):
        state = check_state_bits(tuple(initial))
        positive_reader = bool(self._positive_mask >> variable & 1)
        streak = 0
        for t in range(self.start):
            if not state[variable]:
                return t
            if positive_reader:
                state, q, _ = _literal(self.spec.program, state, (0,))
                streak = streak+1 if q[0] else 0
            else:
                state = _literal(self.spec.program, state)
        if not state[variable]:
            return self.start
        # After the external prefix, q_t >= min(a*q_(t-p), b*q_(t-q)).
        # Thus a positive lag window sustains all future flows. The same
        # preceding positive window already puts the real support above the
        # forced-flow fixed point, which remains positive forever.
        if positive_reader and streak >= self._positive_window:
            return None
        taps = [(j, c) for j, row in enumerate(self._W) for i, c in row if i == variable]
        if not taps:
            return None
        elapsed = self.start
        p, q, _, _ = self.parameters
        period = p*q//gcd(p, q)
        rows = self.spec.program
        if period >= 32 and max(state).bit_length() <= 4096:
            # A literal prefix often resolves short dates before the residue
            # envelopes. Bound both instruction work and numeric growth.
            budget = min(4096, 64*period, 131072//len(rows))
            for probe in range(budget):
                if positive_reader:
                    following, flow, _ = _literal(rows, state, (0,))
                    streak = streak+1 if flow[0] else 0
                else:
                    following = _literal(rows, state)
                elapsed += 1
                if not following[variable]:
                    return elapsed
                if following == state or positive_reader and streak >= self._positive_window:
                    return None
                state = following
                if probe & 31 == 31 and max(state).bit_length() > 4096:
                    break
        cumulative, constant = self._query(initial)
        model, period = cumulative.model, cumulative.period
        R, Z = model.R, model.Z
        taps = [(*divmod(age, period), weight) for age, weight in taps]
        adjacent_powers = [None, None]
        answer = None
        # Each residue's first eligible date bounds its earliest possible zero.
        for first in range(elapsed+1, elapsed+period+1):
            if answer is not None and first >= answer:
                break
            start, phase = divmod(first, period)
            events, shifts = {start}, []
            for periods, lag, weight in taps:
                r = phase-lag
                off = periods
                if r < 0:
                    r += period
                    off += 1
                factors = None
                if off < len(adjacent_powers):
                    factors = adjacent_powers[off]
                    if factors is None:
                        factors = adjacent_powers[off] = (_pf(R, -off), _pf(Z, -off))
                shifts.append((r, off, weight, factors))
                profile = cumulative.profiles.get(r)
                if profile is None:
                    profile = cumulative.compile(r)
                for lo, hi, c in profile:
                    if lo+off >= start:
                        events.add(lo+off)
                    if hi is not None and hi+off >= start:
                        events.add(hi+off)
            events = sorted(events)
            for index, lo in enumerate(events):
                hi = events[index+1] if index+1 < len(events) else None
                if answer is not None and phase+period*lo >= answer:
                    break
                coeff = [_Q(0), _Q(0), _Q(0), _Q(constant[variable])]
                for r, off, weight, factors in shifts:
                    c = cumulative.piece(r, lo-off)
                    if factors is None and (c[0] or c[1]):
                        factors = (_pf(R, -off), _pf(Z, -off))
                    if c[0]:
                        coeff[0] += weight*_Q(c[0], c[4])*factors[0]
                    if c[1]:
                        coeff[1] += weight*_Q(c[1], c[4])*factors[1]
                    if c[2]:
                        coeff[2] += weight*_Q(c[2], c[4])
                    shift_constant = c[3]-c[2]*off
                    if shift_constant:
                        coeff[3] += weight*_Q(shift_constant, c[4])
                curve = _curve(coeff)
                root = _first_root(curve, lo, hi, R, Z)
                if root is not None:
                    t = phase+period*root
                    answer = t if answer is None else min(answer, t)
        return answer


__all__ = ['Descriptor']
