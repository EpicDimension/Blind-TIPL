"""Input-independent numeric summaries for the existing exact D0 engines."""

from d0_small_power import (_AGGREGATE_BITS, _INTEGER_BITS, MATRIX_CELLS,
                            NumericLimitExceeded, check_product_bits)


class _Scatter:
    """Unit column map; merging columns add rather than overwrite values."""
    __slots__ = ("destination", "squares", "powers")

    def __init__(self, destination):
        self.destination = destination
        self.squares, self.powers = [destination], {}

    def power(self, steps):
        known = self.powers.get(steps)
        if known is not None:
            return known
        remaining, bit, result = steps, 0, None
        while remaining:
            if bit == len(self.squares):
                previous = self.squares[-1]
                self.squares.append(tuple(previous[j] if j >= 0 else -1 for j in previous))
            if remaining & 1:
                jump = self.squares[bit]
                result = jump if result is None else tuple(jump[j] if j >= 0 else -1 for j in result)
            bit, remaining = bit+1, remaining >> 1
        self.powers[steps] = result
        return result

    def apply(self, values, steps):
        output = [0]*len(values)
        limit = _INTEGER_BITS.get()
        for target, value in zip(self.power(steps), values):
            if target >= 0:
                output[target] += value
                if limit and output[target].bit_length() > limit:
                    raise NumericLimitExceeded()
        return tuple(output)

    def snapshot(self):
        return 1, self.destination, tuple(self.squares), tuple(sorted(self.powers.items()))


def scatter_destination(matrix):
    if matrix.size < 8 or matrix.maximum > 1:
        return None
    # Checking columns, rather than rows, allows several sources to merge.
    import numpy as np
    if np.any(np.count_nonzero(matrix.array, axis=0) > 1):
        return None
    rows, columns = np.nonzero(matrix.array)
    destination = [-1]*matrix.size
    for row, column in zip(rows, columns):
        destination[int(column)] = int(row)
    return tuple(destination)


def scatter(matrix):
    destination = scatter_destination(matrix)
    return False if destination is None else _Scatter(destination)


def validate_scatter(matrix, record):
    """Validate index compositions without matrix powers or input evaluation."""
    if (not isinstance(record, tuple) or len(record) != 4
            or type(record[0]) is not int or record[0] != 1
            or matrix.size < 8 or len(matrix.live) == matrix.size):
        raise ValueError('invalid scatter summary')
    _, destination, squares, powers = record
    actual = scatter_destination(matrix)
    if destination is None:
        if actual is not None or squares != () or powers != ():
            raise ValueError('invalid rejected scatter summary')
        return False
    n = matrix.size
    def mapping(value):
        return (isinstance(value, tuple) and len(value) == n
                and all(type(j) is int and -1 <= j < n for j in value))
    if (not mapping(destination) or destination != actual or not isinstance(squares, tuple)
            or not squares or not isinstance(powers, tuple)):
        raise ValueError('scatter summary differs from matrix')
    previous = destination
    for bit, jump in enumerate(squares):
        if (not mapping(jump) or jump != (destination if not bit else
                tuple(previous[j] if j >= 0 else -1 for j in previous))):
            raise ValueError('invalid scatter square')
        previous = jump
    length, _ = transient_shape(matrix)
    known, previous = {}, 1
    for entry in powers:
        if (not isinstance(entry, tuple) or len(entry) != 2 or type(entry[0]) is not int
                or not previous < entry[0] < length or not mapping(entry[1])
                or entry[0].bit_length() > len(squares)):
            raise ValueError('invalid scatter exponent')
        steps, jump = entry
        result = None
        for bit in range(steps.bit_length()):
            if steps >> bit & 1:
                power = squares[bit]
                result = power if result is None else tuple(power[j] if j >= 0 else -1 for j in result)
        if jump != result:
            raise ValueError('invalid scatter power')
        known[steps], previous = jump, steps
    plan = _Scatter(destination)
    plan.squares, plan.powers = list(squares), known
    return plan


def row_dot(row, values):
    if not row:
        return 0
    limit = _INTEGER_BITS.get()
    if limit:
        total = 0
        for column, coefficient in row:
            value = values[column]
            check_product_bits(coefficient, value, limit)
            total += coefficient*value
            if total.bit_length() > limit:
                raise NumericLimitExceeded()
        return total
    if len(row) == 1:
        column, coefficient = row[0]
        return values[column] if coefficient == 1 else coefficient*values[column]
    if len(row) == 2:
        (a, c), (b, d) = row
        return c*values[a]+d*values[b]
    return sum(coefficient*values[column] for column, coefficient in row)


def sparse_rows(matrix):
    if matrix.scalar_rows is not None:
        return matrix.scalar_rows
    return tuple(tuple((j, int(c)) for j, c in enumerate(row) if c)
                 for row in matrix.array)


def transient_shape(matrix):
    rows = sparse_rows(matrix)
    pending = list(map(len, rows))
    following = [[] for _ in rows]
    depth = [0]*len(rows)
    for i, row in enumerate(rows):
        for j, _ in row:
            following[j].append(i)
    queue = [i for i, count in enumerate(pending) if not count]
    for i in queue:
        depth[i] = 1
    for j in queue:
        for i in following[j]:
            depth[i] = max(depth[i], depth[j]+1)
            pending[i] -= 1
            if not pending[i]:
                queue.append(i)
    return (max((depth[i] for i in queue), default=0),
            tuple(i for i, count in enumerate(pending) if count))


def _transient_prefix(matrix, length, indices):
    limit = _INTEGER_BITS.get()
    cells = matrix.size*len(indices)
    remaining = _AGGREGATE_BITS.get()-cells
    if limit and (cells > MATRIX_CELLS or remaining < 0):
        raise NumericLimitExceeded()
    rows = sparse_rows(matrix)
    prefix = []
    for i in indices:
        selected = {i: 1}
        for _ in range(length):
            output = {}
            for j, coefficient in selected.items():
                for column, value in rows[j]:
                    if limit:
                        check_product_bits(coefficient, value, limit)
                    total = output.get(column, 0)+coefficient*value
                    if limit and total.bit_length() > limit:
                        raise NumericLimitExceeded()
                    output[column] = total
            selected = output
        if limit:
            # The rectangle already charged one bit per cell, including zeros.
            remaining -= sum(value.bit_length()-1 for value in selected.values())
            if remaining < 0:
                raise NumericLimitExceeded()
        prefix.append(tuple(sorted(selected.items())))
    return tuple(prefix)


def transient(matrix, steps):
    """A^k restricted to surviving rows, followed by its permanent kernel.

    Deleting a zero row makes its column permanently unavailable one pass
    later.  The queue computes every deletion and its last possible pass once.
    A short query learns no numeric prefix beyond its own horizon.
    """
    known = matrix.transient
    if known is None:
        length, indices = transient_shape(matrix)
        known = matrix.transient = length, indices, None, None if indices else ()
        matrix._learn(90, owned=80+8*len(indices))
    length, indices, kernel, prefix = known
    if steps < length or not length:
        return None
    if prefix is None:
        if not indices:
            known = matrix.transient = length, (), None, ()
            matrix._learn(90)
        else:
            try:
                prefix = _transient_prefix(matrix, length, indices)
            except NumericLimitExceeded:
                # The profile is optional. Evaluate the actual input instead
                # of rejecting it for the size of inactive coefficients.
                return None
            kernel = matrix.pool._matrix(tuple(tuple(int(matrix.array[i, j]) for j in indices)
                                               for i in indices))
            if kernel.size >= 17:
                kernel._prepare_permutation()
            known = matrix.transient = length, indices, kernel, prefix
            matrix._learn(90, owned=40+sum(40+56*len(row) for row in prefix))
    return known


def validate_transient(matrix, data):
    if not isinstance(data, tuple) or len(data) != 4:
        raise ValueError('invalid transient summary')
    length, indices, kernel, rows = data
    if (type(length) is not int or length < 1 or not isinstance(indices, tuple) or
            any(type(i) is not int for i in indices) or
            (length, indices) != transient_shape(matrix)):
        raise ValueError('transient deletion profile differs from matrix')
    if rows is None:
        if kernel is not None or not indices:
            raise ValueError('invalid partial transient summary')
        return data
    if not isinstance(rows, tuple) or len(rows) != len(indices):
        raise ValueError('transient prefix has wrong height')
    if not indices:
        if kernel is not None or rows:
            raise ValueError('empty transient summary has a numeric prefix')
        return data
    if (getattr(kernel, 'pool', None) is not matrix.pool or
            kernel.size != len(indices) or any(int(kernel.array[i, j]) != int(matrix.array[a, b])
                for i, a in enumerate(indices) for j, b in enumerate(indices))):
        raise ValueError('transient kernel differs from permanent block')
    for row in rows:
        if not isinstance(row, tuple) or not row:
            raise ValueError('invalid sparse transient prefix row')
        previous = -1
        for entry in row:
            if (not isinstance(entry, tuple) or len(entry) != 2 or
                    any(type(v) is not int for v in entry) or
                    not previous < entry[0] < matrix.size or entry[1] <= 0):
                raise ValueError('invalid sparse transient prefix coefficient')
            previous = entry[0]
    return data


def apply_transient(matrix, values, steps, plan):
    length, indices, kernel, rows = plan
    if not indices:
        return (0,)*matrix.size
    selected = tuple(row_dot(row, values) for row in rows)
    if steps > length:
        selected = kernel.apply(selected, steps-length)
    output = [0]*matrix.size
    for i, value in zip(indices, selected):
        output[i] = value
    return tuple(output)


def permutation_paths(predecessor):
    """Disjoint cycles and paths to zero, each coordinate stored only once."""
    incoming = [0]*len(predecessor)
    for source in predecessor:
        if source >= 0:
            incoming[source] += 1
            if incoming[source] > 1:
                return None
    seen, groups = set(), []
    starts = [i for i, count in enumerate(incoming) if not count]
    starts.extend(i for i, count in enumerate(incoming) if count)
    for start in starts:
        if start in seen:
            continue
        path, current = [], start
        while current >= 0 and current not in seen:
            seen.add(current)
            path.append(current)
            current = predecessor[current]
        # With <=1 incoming edge, a path cannot join an older component.
        cyclic = current == start
        if current >= 0 and not cyclic:
            return None
        groups.append((tuple(path), cyclic))
    return tuple(groups)


def shared_paths(pool, predecessor):
    """Intern derived cycles and their row map across phases and programs."""
    cache = pool._gather_paths
    known = None if cache is None else cache.get(predecessor)
    if known is None:
        paths = permutation_paths(predecessor)
        if paths is None:
            return None
        if cache is None:
            cache = pool._gather_paths = {}
        known = predecessor, paths
        cache[predecessor] = known
    return known


def apply_paths(paths, values, steps, rows=None, width=None):
    """Apply disjoint unit cycles and paths with one remainder per cycle."""
    output = [0]*(len(values) if width is None else width)
    for path, cyclic in paths:
        length = len(path)
        if cyclic:
            offset = steps % length
            cut = length-offset
            for position in range(cut):
                source = path[position+offset]
                output[path[position]] = values[source] if rows is None else row_dot(rows[source], values)
            for position in range(cut, length):
                source = path[position-cut]
                output[path[position]] = values[source] if rows is None else row_dot(rows[source], values)
        elif steps < length:
            for position in range(length-steps):
                source = path[position+steps]
                output[path[position]] = values[source] if rows is None else row_dot(rows[source], values)
    return tuple(output)


class Permutation:
    __slots__ = ('paths',)

    def __init__(self, paths):
        self.paths = paths

    def apply(self, values, steps):
        return apply_paths(self.paths, values, steps)

    def first_zero(self, mask, variable):
        for path, _ in self.paths:
            try:
                position = path.index(variable)
            except ValueError:
                continue
            for elapsed in range(len(path)):
                if not mask & (1 << path[(position+elapsed) % len(path)]):
                    return elapsed
            return None
        raise ValueError('variable outside permutation')


def fusion(plan, mask):
    """Certify a unit partial permutation on the reachable background support."""
    if mask in plan.fusions:
        return plan.fusions[mask]
    predecessor = [i if mask & (1 << i) else -1 for i in range(plan.width)]
    entries = []
    if plan.background is not None:
        for owner, part in enumerate(plan.background.parts):
            prepared = part.prepare()
            original_mask = plan._local_mask(mask, part)
            if hasattr(prepared, 'flow'):
                flow = prepared.flow
                if not flow._invariant(flow.resolve(original_mask)):
                    plan._remember_fact(plan.fusions, 91, mask, None)
                    return None
                matrix = flow._matrix_for(original_mask)
                coordinates = tuple(range(part.word.width))
            else:
                matrix, coordinates = prepared.kernel, prepared.active
            local_mask = sum(1 << i for i, v in enumerate(coordinates) if original_mask & (1 << v))
            rows = sparse_rows(matrix)
            reachable = local_mask
            outgoing = [[] for _ in rows]
            for i, row in enumerate(rows):
                for j, _ in row:
                    outgoing[j].append(i)
            queue = [i for i in range(matrix.size) if reachable & (1 << i)]
            for j in queue:
                for i in outgoing[j]:
                    if not reachable & (1 << i):
                        reachable |= 1 << i
                        queue.append(i)
            active = tuple(i for i in range(matrix.size) if reachable & (1 << i))
            inverse = {v: i for i, v in enumerate(coordinates)}
            global_coordinates = tuple(plan.mapping[part.local_to_global[v]] for v in coordinates)
            for i in part.word.owned:
                index = inverse.get(i)
                row = (() if index is None else tuple((j, c) for j, c in rows[index]
                                                     if reachable & (1 << j)))
                if len(row) > 1 or row and row[0][1] != 1:
                    plan._remember_fact(plan.fusions, 91, mask, None)
                    return None
                predecessor[plan.mapping[part.local_to_global[i]]] = global_coordinates[row[0][0]] if row else -1
            entries.append((owner, local_mask, active, matrix))
    predecessor = tuple(predecessor)
    shared = shared_paths(plan.word.pool, predecessor)
    if shared is None:
        plan._remember_fact(plan.fusions, 91, mask, None)
        return None
    predecessor, paths = shared
    known = tuple(entries), predecessor
    plan._remember_fact(plan.fusions, 91, mask, known)
    plan._fusion_paths[mask] = paths
    return known


def validate_fusion(plan, mask, data):
    """Validate structural witnesses without resolving faces or making products."""
    if type(mask) is not int or mask < 0 or mask.bit_length() > plan.width:
        raise ValueError('invalid fused background mask')
    if data is None:
        return None
    if (not isinstance(data, tuple) or len(data) != 2 or
            not isinstance(data[0], tuple) or not isinstance(data[1], tuple)):
        raise ValueError('invalid fused background descriptor')
    entries, predecessor = data
    parts = () if plan.background is None else plan.background.parts
    if len(entries) != len(parts) or len(predecessor) != plan.width:
        raise ValueError('fused background descriptor has wrong width')
    expected = [i if mask & (1 << i) else -1 for i in range(plan.width)]
    for owner, (part, entry) in enumerate(zip(parts, entries)):
        if (not isinstance(entry, tuple) or len(entry) != 4 or type(entry[0]) is not int or
                entry[0] != owner or type(entry[1]) is not int or entry[1] < 0 or
                not isinstance(entry[2], tuple) or any(type(i) is not int for i in entry[2])):
            raise ValueError('invalid fused background part')
        _, local_mask, active, matrix = entry
        prepared = part.word.prepared
        if prepared is None:
            raise ValueError('fused background part has no prepared operator')
        original_mask = plan._local_mask(mask, part)
        if hasattr(prepared, 'flow'):
            flow = prepared.flow
            leaf = flow._resolved.get(original_mask)
            if leaf is None or leaf.certificate != 1 or leaf._matrix is not matrix:
                raise ValueError('fused background lacks an invariant matrix certificate')
            coordinates = tuple(range(part.word.width))
        else:
            if prepared.kernel is not matrix:
                raise ValueError('fused background matrix differs from operator')
            coordinates = prepared.active
        if (getattr(matrix, 'pool', None) is not plan.word.pool or
                local_mask != sum(1 << i for i, v in enumerate(coordinates) if original_mask & (1 << v)) or
                local_mask.bit_length() > matrix.size or
                active != tuple(sorted(set(active))) or any(i < 0 or i >= matrix.size for i in active)):
            raise ValueError('fused background coordinate profile differs')
        rows = sparse_rows(matrix)
        reachable = local_mask
        outgoing = [[] for _ in rows]
        for i, row in enumerate(rows):
            for j, _ in row:
                outgoing[j].append(i)
        queue = [i for i in range(matrix.size) if reachable & (1 << i)]
        for j in queue:
            for i in outgoing[j]:
                if not reachable & (1 << i):
                    reachable |= 1 << i
                    queue.append(i)
        if active != tuple(i for i in range(matrix.size) if reachable & (1 << i)):
            raise ValueError('fused background reachable support differs')
        inverse = {v: i for i, v in enumerate(coordinates)}
        globals_ = tuple(plan.mapping[part.local_to_global[v]] for v in coordinates)
        for i in part.word.owned:
            index = inverse.get(i)
            row = (() if index is None else tuple((j, c) for j, c in rows[index] if reachable & (1 << j)))
            if len(row) > 1 or row and row[0][1] != 1:
                raise ValueError('fused background is not a unit gather')
            expected[plan.mapping[part.local_to_global[i]]] = globals_[row[0][0]] if row else -1
    if any(type(i) is not int for i in predecessor) or predecessor != tuple(expected):
        raise ValueError('fused background predecessor map differs')
    shared = shared_paths(plan.word.pool, predecessor)
    if shared is None:
        raise ValueError('fused background is not a partial permutation')
    return entries, shared[0]


def apply_fused(plan, mask, values, steps, prefix=None):
    """B^steps P by selecting rows of P, with no exponent-specific operator."""
    if fusion(plan, mask) is None:
        return None
    paths = plan._fusion_paths.get(mask)
    if paths is None:
        _, paths = shared_paths(plan.word.pool, plan.fusions[mask][1])
        plan._fusion_paths[mask] = paths
    groups = paths
    rows = None
    if prefix is not None:
        rows = prefix.scalar_rows
        if rows is None:
            # Preserve NumPy's dense product route rather than replacing it
            # with many Python sums merely to remove a cheap permutation.
            return None
    return apply_paths(groups, values, steps, rows, plan.width)
