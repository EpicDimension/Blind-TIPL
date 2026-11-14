"""Small exact row certificates for total delta flow and consumed cores.

Failure to find small weights means deferred analysis, never a mathematical
infeasibility claim.  All inequalities are checked again before admission.
"""
from dataclasses import dataclass
from collections import Counter, deque


@dataclass(frozen=True, slots=True)
class Certificate:
    kind: str
    weights: tuple
    method: str

    @property
    def global_bound(self):
        return self.method not in ('rate', 'ladder')

    def initial(self, values, horizon=None, program=None):
        if self.method == 'ladder':
            if horizon is None or program is None:
                raise ValueError('ladder flow requires a finite horizon and original PCs')
            w0, w1 = self.weights
            p0 = sum(w*v for w, v in zip(w0, values))
            p1 = sum(w*v for w, v in zip(w1, values))
            d = growth = before = 0
            for sources, _, targets in program:
                if len(sources) == 2:
                    d += 1
                    before += growth
                if sum(w1[v] for v in sources) < sum(w1[v] for v in targets):
                    growth += 1
            return d*horizon*p1+(d*growth*horizon*(horizon-1)//2+horizon*before)*p0
        potential = sum(w*v for w, v in zip(self.weights, values))
        if self.method == 'rate':
            if horizon is None or program is None:
                raise ValueError('rate flow requires a finite horizon and original PCs')
            return potential*horizon*sum(len(sources) == 2 for sources, _, _ in program)
        return potential


def check(program, weights, kind, method=None):
    if method == 'ladder':
        if len(weights) != 2 or len(weights[0]) != len(weights[1]):
            return False
        w0, w1 = weights
        if (not check(program, w0, 'TOTAL_FLOW', 'weak') or
                any(type(w) is not int or w < 0 for w in w1)):
            return False
        return all(sum(w1[v] for v in sources)-sum(w1[v] for v in targets)+sum(w0[v] for v in sources) >= 0
                   and (len(sources) != 2 or sum(w1[v] for v in sources) >= 1)
                   for sources, _, targets in program)
    if kind not in ('TOTAL_FLOW', 'CORE_BOUNDED') or any(type(w) is not int or w < 0 for w in weights):
        return False
    if any(v >= len(weights) for row in program for role in row for v in role):
        return False
    consumed = {v for sources, _, _ in program for v in sources}
    if kind == 'CORE_BOUNDED' and any(weights[v] < 1 for v in consumed):
        return False
    return all(sum(weights[v] for v in sources)-sum(weights[v] for v in targets)
               >= int(kind == 'TOTAL_FLOW' and method not in ('weak', 'rate') and len(sources) == 2)
               and (method != 'rate' or len(sources) != 2 or sum(weights[v] for v in sources) >= 1)
               for sources, _, targets in program)


def finite_supply(program, width, max_bits=2048):
    producers = [[] for _ in range(width)]
    consumers = [[] for _ in range(width)]
    for pc, (sources, _, targets) in enumerate(program):
        for v in targets:
            producers[v].append(pc)
        for v in sources:
            consumers[v].append(pc)
    vr = [0 if not pcs else None for pcs in producers]
    rr = [None]*len(program)
    fuel = [None]*len(program)
    remaining = [len(pcs) for pcs in producers]
    maximum = [0]*width
    pending = [v for v, rank in enumerate(vr) if rank == 0]
    for variable in pending:
        for pc in consumers[variable]:
            if rr[pc] is not None:
                continue
            rank = rr[pc] = vr[variable]+1
            fuel[pc] = variable
            for target in program[pc][2]:
                remaining[target] -= 1
                maximum[target] = max(maximum[target], rank)
                if not remaining[target]:
                    vr[target] = maximum[target]+1
                    pending.append(target)
    if any(rr[pc] is None for pc, (sources, _, _) in enumerate(program) if len(sources) == 2):
        return None
    consumed = {v for sources, _, _ in program for v in sources}
    # Backward obligations are much tighter than 3**rank. A chain needs
    # weights all one, rather than quadratic total bits in its length. A row
    # assigns its whole debit obligation to the first certified finite bank;
    # every finite target is strictly later in the admission order.
    weights = [0]*width
    for variable in reversed(pending):
        if variable not in consumed:
            continue
        amount = max((sum(weights[v] for v in program[pc][2])+int(len(program[pc][0]) == 2)
                      for pc in consumers[variable] if fuel[pc] == variable), default=0)
        if amount.bit_length() > max_bits:
            return None
        weights[variable] = amount
    weights = tuple(weights)
    if not check(program, weights, 'TOTAL_FLOW'):
        raise AssertionError('invalid finite-supply potential')
    return Certificate('TOTAL_FLOW', weights, 'OR')


def small_weights(program, width, kind, *, max_nodes=256, max_work=100000):
    consumed = sorted({v for sources, _, _ in program for v in sources})
    constraints = []
    for sources, _, targets in program:
        row = [0]*width
        for v in sources:
            row[v] += 1
        for v in targets:
            row[v] -= 1
        constraints.append((tuple(row), int(kind == 'TOTAL_FLOW' and len(sources) == 2)))
    dense = tuple(row for row, _ in constraints)
    rhs = tuple(minimum for _, minimum in constraints)
    lower = tuple(int(kind == 'CORE_BOUNDED' and v in consumed) for v in range(width))
    for bound in (1, 2, 4, 8):
        found = _search(dense, rhs, bound, lower, max_nodes, max_work)
        if found is not None:
            if not check(program, found, kind):
                raise AssertionError('invalid bounded integer potential')
            return Certificate(kind, found, 'integer')
    return None


def _search(rows, rhs, bound, lower, max_nodes=256, max_work=100000):
    """Sparse interval propagation with bounded DFS; identical columns share work."""
    m, width = len(rows), len(lower)
    columns = tuple(tuple(row[j] for row in rows) for j in range(width))
    groups = Counter(columns)
    unique = tuple(groups)
    n = len(unique)
    positive, negative = [[] for _ in range(m)], [[] for _ in range(m)]
    incident = [[] for _ in range(n)]
    for j, column in enumerate(unique):
        for pc, coefficient in enumerate(column):
            if coefficient:
                (positive if coefficient > 0 else negative)[pc].append(j)
                incident[j].append(pc)
    lows = [sum(low for col, low in zip(columns, lower) if col == column) for column in unique]
    highs = [groups[column]*bound if any(column) else 0 for column in unique]
    stack, nodes, work = [(lows, highs)], 0, 0
    while stack:
        nodes += 1
        if nodes > max_nodes:
            return None
        lo, hi = stack.pop()
        queue, queued = deque(range(m)), bytearray([1])*m
        bad = False
        while queue:
            pc = queue.popleft()
            queued[pc] = 0
            sources, targets = positive[pc], negative[pc]
            work += 1+len(sources)+len(targets)
            if work > max_work:
                return None
            maximum = sum(hi[j] for j in sources)-sum(lo[j] for j in targets)
            if maximum < rhs[pc]:
                bad = True
                break
            changed = []
            for j in sources:
                value = max(lo[j], rhs[pc]-maximum+hi[j])
                if value > hi[j]:
                    bad = True
                    break
                if value != lo[j]:
                    lo[j] = value
                    changed.append(j)
            if bad:
                break
            for j in targets:
                value = min(hi[j], maximum+lo[j]-rhs[pc])
                if value < lo[j]:
                    bad = True
                    break
                if value != hi[j]:
                    hi[j] = value
                    changed.append(j)
            if bad:
                break
            for j in changed:
                for other in incident[j]:
                    if not queued[other]:
                        queue.append(other)
                        queued[other] = 1
        if bad:
            continue
        pivot = None
        for pc, (sources, targets) in enumerate(zip(positive, negative)):
            work += 1+len(sources)+len(targets)
            if work > max_work:
                return None
            if sum(lo[j] for j in sources)-sum(lo[j] for j in targets) >= rhs[pc]:
                continue
            for j in sources:
                if lo[j] < hi[j] and (pivot is None or len(incident[j]) > len(incident[pivot]) or
                        len(incident[j]) == len(incident[pivot]) and hi[j]-lo[j] < hi[pivot]-lo[pivot]):
                    pivot = j
        if pivot is None:
            left, sums = Counter(columns), dict(zip(unique, lo))
            weights = []
            for column, minimum in zip(columns, lower):
                remaining_min = sum(v for c, v in zip(columns[len(weights)+1:], lower[len(weights)+1:])
                                    if c == column)
                value = min(bound, sums[column]-remaining_min)
                if value < minimum:
                    return None
                weights.append(value)
                sums[column] -= value
                left[column] -= 1
            return tuple(weights)
        if len(stack)+hi[pivot]-lo[pivot]+1 > max_nodes:
            return None
        for value in range(hi[pivot], lo[pivot]-1, -1):
            l, u = lo.copy(), hi.copy()
            l[pivot] = u[pivot] = value
            stack.append((l, u))
    return None


def finite_horizon(program, width, ladder=False):
    losses = []
    for sources, _, targets in program:
        loss = [0]*width
        for v in sources:
            loss[v] += 1
        for v in targets:
            loss[v] -= 1
        losses.append(tuple(loss))
    rows, rhs = [], []
    if ladder:
        rows.extend(tuple(loss)+(0,)*width for loss in losses)
        rhs.extend((0,)*len(losses))
        for (sources, _, _), loss in zip(program, losses):
            source_row = tuple(int(v in sources) for v in range(width))
            rows.append(source_row+loss)
            rhs.append(0)
    else:
        rows.extend(losses)
        rhs.extend((0,)*len(losses))
    for sources, _, _ in program:
        if len(sources) == 2:
            source_row = tuple(int(v in sources) for v in range(width))
            rows.append((0,)*width+source_row if ladder else source_row)
            rhs.append(1)
    size = width*(2 if ladder else 1)
    for bound in (1, 2, 4, 8):
        found = _search(tuple(rows), tuple(rhs), bound, (0,)*size)
        if found is not None:
            weights = (found[:width], found[width:]) if ladder else found
            method = 'ladder' if ladder else 'rate'
            if not check(program, weights, 'TOTAL_FLOW', method):
                raise AssertionError('invalid finite-horizon flow certificate')
            return Certificate('TOTAL_FLOW', weights, method)
    return None


def classify(program, width, *, max_work=65536, max_bits=2048):
    if not any(len(sources) == 2 for sources, _, _ in program):
        return Certificate('D0', (0,)*width, 'structural')
    found = finite_supply(program, width, max_bits)
    if found is not None:
        return found
    if width*max(1, len(program)) > max_work:
        return None
    # Strict implies finite total flow. Weak implies bounded consumed values,
    # with a bound independent of T even if delta flow continues forever.
    return (small_weights(program, width, 'TOTAL_FLOW') or
            small_weights(program, width, 'CORE_BOUNDED') or
            finite_horizon(program, width) or finite_horizon(program, width, True))
