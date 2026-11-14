"""Positive scalar recurrence profiles for a certified rank-one return clock.

Only the debit's ancestors are retained.  A = Q + v*l with Q a DAG proves
det(XI-A) = X**k-sum((l*Q**j*v)*X**(k-1-j)).  All query arithmetic is
nonnegative, including polynomial reduction, so clipping at fuel is exact.
No numeric cap, input, ladder or observation window survives a query.
"""


class Clock:
    __slots__ = ('indices', 'rows', 'observer', 'alpha', 'offset')

    @classmethod
    def recognize(cls, rows, observer, flow, min_order=4):
        """rows is sparse A; observer sparse b; row flow is the last q row.

        A failed structural certificate returns None and leaves the ordinary
        positive block evaluator authoritative.
        """
        n = len(rows)
        if not 0 <= flow < n or not observer or any(c < 0 for _, c in observer):
            return None
        indices = {j for j, c in observer if c}
        pending = list(indices)
        for i in pending:
            for j, c in rows[i]:
                if c and j not in indices:
                    indices.add(j)
                    pending.append(j)
        if flow not in indices:
            return None
        indices = tuple(sorted(indices))
        inverse = {v: i for i, v in enumerate(indices)}
        a = tuple(tuple((inverse[j], c) for j, c in rows[i] if c) for i in indices)
        if any(c < 0 for row in a for _, c in row):
            return None
        l = a[inverse[flow]]
        if not l:
            return None
        dense = tuple(dict(row) for row in a)
        ld = dict(l)
        v = tuple(min(row.get(j, 0)//c for j, c in l) for row in dense)
        q = tuple(tuple((j, c-v[i]*ld.get(j, 0)) for j, c in row.items()
                        if c-v[i]*ld.get(j, 0)) for i, row in enumerate(dense))
        # Q is nonnegative by construction; graph acyclicity certifies Q**k=0.
        degree = [len(row) for row in q]
        users = [[] for _ in q]
        for i, row in enumerate(q):
            for j, c in row:
                if c < 0:
                    return None
                users[j].append(i)
        pending = [i for i, d in enumerate(degree) if not d]
        for j in pending:
            for i in users[j]:
                degree[i] -= 1
                if not degree[i]:
                    pending.append(i)
        if len(pending) != len(q):
            return None
        r = dict(l)
        alpha = []
        for _ in q:
            alpha.append(sum(c*v[j] for j, c in r.items()))
            following = {}
            for i, c in r.items():
                for j, d in q[i]:
                    following[j] = following.get(j, 0)+c*d
            r = following
        while alpha and not alpha[-1]:
            alpha.pop()
        if len(alpha) < min_order:
            return None
        out = cls()
        out.indices, out.rows = indices, a
        out.observer = tuple((inverse[j], c) for j, c in observer if c)
        out.alpha, out.offset = tuple(alpha), len(q)-len(alpha)
        return out

    @classmethod
    def from_operator(cls, operator, flow, min_order=4):
        if len(operator.b) != 1:
            return None
        return cls.recognize(operator.rows(), operator.b[0], flow, min_order)

    def seeds(self, values, cap):
        x = tuple(min(cap, values[i]) for i in self.indices)
        out = []
        for _ in self.indices:
            out.append(min(cap, sum(c*x[j] for j, c in self.observer)))
            x = tuple(min(cap, sum(c*x[j] for j, c in row)) for row in self.rows)
        return tuple(out[:self.offset]), tuple(out[self.offset:])

    def debit(self, values, count, cap):
        if count <= 0:
            return 0
        prefix, seeds = self.seeds(values, cap)
        total = min(cap, sum(prefix[:count]))
        if count <= len(prefix) or total == cap:
            return total
        poly = _Polynomials(self.alpha, cap)
        _, s = poly.pair(count-len(prefix))
        return min(cap, total+sum(c*x for c, x in zip(s, seeds)))

    def first_crossing(self, values, fuel, limit=None):
        if fuel <= 0 or limit == 0:
            return None
        prefix, seeds = self.seeds(values, fuel)
        total = 0
        for i, x in enumerate(prefix, 1):
            if limit is not None and i > limit:
                return None
            total += x
            if total >= fuel:
                return i
        offset = len(prefix)
        fuel -= total
        if limit is not None:
            limit -= offset
            if limit <= 0:
                return None
        if not any(seeds):
            return None
        if sum(self.alpha) == 1:
            # The last coefficient is nonzero: this case is exactly periodic.
            period = len(seeds)
            turns, remain = divmod(fuel-1, sum(seeds))
            elapsed = turns*period
            for x in seeds:
                elapsed += 1
                remain -= x
                if remain < 0:
                    return offset+elapsed if limit is None or elapsed <= limit else None
        poly = _Polynomials(self.alpha, fuel)
        scalar = lambda a: min(fuel, sum(c*x for c, x in zip(a, seeds)))
        ladders = [(poly.x, poly.one)]
        while scalar(ladders[-1][1]) < fuel:
            if limit is not None and 1 << len(ladders) > limit:
                break
            p, s = ladders[-1]
            ladders.append((poly.mul(p, p), poly.plus(s, poly.mul(p, s))))
        elapsed, p, s = 0, poly.one, poly.zero
        for bit in range(len(ladders)-1, -1, -1):
            step = 1 << bit
            if limit is not None and elapsed+step > limit:
                continue
            power, summed = ladders[bit]
            candidate = poly.plus(s, poly.mul(p, summed))
            if scalar(candidate) < fuel:
                elapsed += step
                p, s = poly.mul(p, power), candidate
        return None if limit is not None and elapsed == limit else offset+elapsed+1


class _Polynomials:
    __slots__ = ('h', 'cap', 'red', 'one', 'zero', 'x')

    def __init__(self, alpha, cap):
        self.h, self.cap = len(alpha), cap
        self.red = tuple((i, min(cap, c)) for i, c in enumerate(reversed(alpha)) if c)
        self.one = (1,)+(0,)*(self.h-1)
        self.zero = (0,)*self.h
        self.x = (min(cap, alpha[0]),) if self.h == 1 else (0, 1)+(0,)*(self.h-2)

    def plus(self, a, b):
        cap = self.cap
        return tuple(min(cap, x+y) for x, y in zip(a, b))

    def mul(self, a, b):
        h, cap = self.h, self.cap
        out = [0]*(2*h-1)
        right = tuple((j, y) for j, y in enumerate(b) if y)
        for i, x in enumerate(a):
            if x:
                for j, y in right:
                    out[i+j] = min(cap, out[i+j]+x*y)
        for i in range(2*h-2, h-1, -1):
            x = out[i]
            if x:
                for j, y in self.red:
                    out[i-h+j] = min(cap, out[i-h+j]+x*y)
        return tuple(out[:h])

    def pair(self, count):
        p, s, q, t = self.one, self.zero, self.x, self.one
        while count:
            if count & 1:
                p, s = self.mul(p, q), self.plus(s, self.mul(p, t))
            count >>= 1
            if count:
                q, t = self.mul(q, q), self.plus(t, self.mul(q, t))
        return p, s
