"""Transactional D0/component/nonrenewable snapshots shared with C++."""

from collections import OrderedDict
from itertools import chain, islice
from pathlib import Path
import sqlite3
from sys import exc_info, getsizeof
from time import monotonic

import d0_binary as binary
from d0_sqlite_selection import (_GUARD_IMAGE_MIN, _SelectedTree, _query_ids,
                                 checked_object, object_columns, prepare_plan_owner_index)


_META = {"format": "pid-d0-sqlite-v1", "enumeration": "pid-tree-v1"}
_DDL = (
    "CREATE TABLE d0_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE d0_objects(id INTEGER PRIMARY KEY,kind INTEGER NOT NULL,hash BLOB NOT NULL,data BLOB NOT NULL)",
    "CREATE INDEX d0_object_hash ON d0_objects(kind,hash)",
    "CREATE TABLE d0_entries(owner INTEGER NOT NULL,slot INTEGER NOT NULL,key BLOB NOT NULL,value BLOB NOT NULL,PRIMARY KEY(owner,slot,key)) WITHOUT ROWID",
    "CREATE TABLE d0_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID",
)
_GUARD_DDL = "CREATE TABLE IF NOT EXISTS d0_guard_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID"
_COMPONENT_DDL = "CREATE TABLE IF NOT EXISTS l0_programs(key BLOB PRIMARY KEY,value INTEGER NOT NULL) WITHOUT ROWID"
_RUNTIME_DDL = "CREATE TABLE IF NOT EXISTS l0_runtime(key TEXT PRIMARY KEY,value BLOB NOT NULL) WITHOUT ROWID"
_READER_PREFIX = 'reader:v1:'
_GUARD_IMAGE_BYTES = 256 << 10
_PROOF_IMAGE_MIN = 4096
_PROOF_IMAGE_BLOB_BYTES = 512 << 10
_PROOF_IMAGE_BYTES = 3 << 20
_MEMORY_CACHE = object()


class _GuardImages:
    """Bounded exact images for one writer or a pending transaction."""
    __slots__ = ('items', 'size')

    def __init__(self):
        self.items = OrderedDict()
        self.size = 0

    def put(self, flow, owner, blob, refs, bounds, tables):
        if len(blob) < _GUARD_IMAGE_MIN:
            return
        weight = getsizeof(blob)+getsizeof(refs)+160+sum(map(getsizeof, refs.values()))
        # Rows and facts are immutable and already owned by this flow's pool.
        weight += getsizeof(bounds)+sum(map(getsizeof, bounds))+getsizeof(tables)+sum(map(getsizeof, tables))
        if weight > _GUARD_IMAGE_BYTES:
            return
        self._remember(flow, (owner, blob, refs, bounds, tables, weight))

    def _remember(self, flow, image):
        weight = image[-1]
        prior = self.items.pop(flow, None)
        if prior is not None:
            self.size -= prior[-1]
        while self.size+weight > _GUARD_IMAGE_BYTES:
            _, prior = self.items.popitem(last=False)
            self.size -= prior[-1]
        self.items[flow] = image
        self.size += weight

    def matching(self, flow, owner, blob, refs):
        known = self.items.get(flow)
        if (known is not None and known[0] == owner and known[1] == blob and
                all(refs.get(matrix) == mid for matrix, mid in known[2].items())):
            return known

    def update(self, staged):
        for flow, image in staged.items.items():
            self._remember(flow, image)


def _guard_blob(snapshot, fact_values, known):
    """Emit slot 80 with the same IDs and tuple encoding as tree_pack."""
    write = binary._write_trees
    out = bytearray(b'\x03\x0b')
    write(out, [snapshot[1], snapshot[0]])
    bounds = [len(out)]
    prior = None if known is None else memoryview(known[1])
    for index, (table, values) in enumerate(zip(snapshot[2:4], (snapshot[2], fact_values))):
        old = () if known is None else known[4][index]
        n = len(old)
        if n and n <= len(values) and all(a is b for a, b in zip(old, values)):
            start, end = known[3][index:index+2]
            if n == len(values):
                out.extend(prior[start:end])
            else:
                out.append(3)
                out.extend(binary.uint(len(values)))
                out.extend(prior[start+1+len(binary.uint(n)):end])
                write(out, list(reversed(table[n:])))
        else:
            write(out, [table])
        bounds.append(len(out))
    write(out, list(reversed(snapshot[4:])))
    return bytes(out), tuple(bounds)


class _WriteImages:
    """Images owned by one database session and published only after commit."""
    __slots__ = ('database', 'guards', 'proof')

    def __init__(self):
        self.database = self.proof = None
        self.guards = _GuardImages()

    def publish(self, database, guards=None, proof=None, *, proof_written=False):
        if self.database != database:
            self.database, self.proof = database, None
            self.guards = _GuardImages()
        if guards is not None:
            self.guards.update(guards)
        if proof_written:
            self.proof = proof

    def reuse_proofs(self, profile, blob, base, tail):
        if profile is None or blob is None or not _PROOF_IMAGE_MIN <= len(blob) <= _PROOF_IMAGE_BLOB_BYTES:
            self.proof = None
            return
        if self.proof is not None and self.proof[1] is blob and self.proof[2].base is base:
            return
        from l0_words import _ProofIndex
        index = _ProofIndex.from_base(base)
        image = (profile, blob, index, tail)
        self.proof = image if _proof_image_weight(*image) <= _PROOF_IMAGE_BYTES else None

    @property
    def retained_bytes(self):
        return self.retained_bytes_with()

    def retained_bytes_with(self, base=None, shared=()):
        size = self.guards.size
        if self.proof is not None:
            size += _proof_image_weight(*self.proof)
            owner = self.proof[2].base
            if owner is not None and owner is not base and owner not in shared:
                from d0_journal import runtime_bytes
                size += runtime_bytes(owner)
        return size


def _proof_image_weight(profile, blob, index, tail=None):
    return (index.measured_weight()+getsizeof(profile)+getsizeof(blob)+128+
            (0 if tail is None else tail.retained_bytes()))


def _write_l0_runtime(connection, ledger, counters, *, start=None, known=None, remember=False,
                      ensure_table=None):
    (connection.execute if ensure_table is None else ensure_table)(_RUNTIME_DDL)
    previous = dict(connection.execute("SELECT key,value FROM l0_runtime WHERE key IN ('ledger','proofs')"))
    old_profile, old_proofs = previous.get('ledger'), previous.get('proofs')
    profile = (1, ledger.max_nodes, ledger.max_bytes)
    if old_profile is not None:
        old = binary.tree_unpack(_blob(old_profile))
        if not isinstance(old, tuple) or len(old) != 3 or old[0] != 1:
            raise ValueError('invalid L0 ledger profile')
        profile = (1, max(old[1], profile[1]), max(old[2], profile[2]))
    profile_blob = binary.tree_pack(profile)
    if known is not None and known[0] == profile_blob:
        profile_blob = known[0]
    if start == ledger.proof_count and old_proofs is not None and old_profile == profile_blob:
        return known if known is not None and known[:2] == (profile_blob, old_proofs) else None
    proofs = ledger.snapshot(start=start if old_proofs is not None else None)
    image = tail = proof_blob = None
    if old_proofs is not None:
        matching = known is not None and known[:2] == (old_profile, old_proofs)
        if matching or remember and _PROOF_IMAGE_MIN <= len(old_proofs) <= _PROOF_IMAGE_BLOB_BYTES:
            from l0_words import _ProofIndex
            before = known[2] if matching else _ProofIndex(binary.tree_unpack(_blob(old_proofs)))
            tail = known[3] if matching else None
            additions = [] if tail is not None else None
            image = before.merge(proofs, profile[2], owned=not matching, additions=additions)
            if tail is not None:
                if not additions and profile_blob == old_profile:
                    proof_blob = known[1]
                else:
                    appended = tail.append(known[1], *profile[1:], additions)
                    if appended is not None:
                        proof_blob, tail = appended
            if proof_blob is None:
                proofs = image.snapshot(*profile[1:])
        else:
            from l0_words import merge_proof_snapshots
            proofs = merge_proof_snapshots(binary.tree_unpack(_blob(old_proofs)), proofs, profile)
    elif proofs[1:3] != profile[1:3]:
        proofs = (proofs[0], *profile[1:3], *proofs[3:])
    if proof_blob is None:
        tail = None
        if remember and len(proofs[-1]) >= 64:
            from l0_proof_tail import AppendImage, pack
            proof_blob, sections = pack(proofs)
            if _PROOF_IMAGE_MIN <= len(proof_blob) <= _PROOF_IMAGE_BLOB_BYTES:
                rows, matrices, _, records = proofs[3:]
                mid, rid, bits, _ = records[-1]
                tail = AppendImage((tuple(rows[i] for i in matrices[mid]), rows[rid], bits), sections)
        else:
            proof_blob = binary.tree_pack(proofs)
    for key, value in (('ledger', profile_blob), ('proofs', proof_blob)):
        if previous.get(key) != value:
            connection.execute('INSERT OR REPLACE INTO l0_runtime VALUES(?,?)', (key, value))
            counters['written_bytes'] += len(key)+len(value)
    if remember and _PROOF_IMAGE_MIN <= len(proof_blob) <= _PROOF_IMAGE_BLOB_BYTES:
        if image is None:
            from l0_words import _ProofIndex
            image = _ProofIndex(proofs)
        result = profile_blob, proof_blob, image, tail
        if _proof_image_weight(*result) <= _PROOF_IMAGE_BYTES:
            return result
    return None


def _split_l0_reader(snapshot):
    if snapshot[0] != 7:
        return snapshot, ()
    # Keep the last canonical version without a reader selector in slot 140.
    phase, _, _, quadratic, geometric = snapshot[6]
    version = 6 if phase or quadratic or geometric else 5 if snapshot[5][0] else 4
    return (version, *snapshot[1:version+1]), snapshot[7]


def _unpack_l0_reader(blob):
    from l0_generic import _validate_next_recipe

    return _validate_next_recipe(binary.tree_unpack(_blob(blob)))

def _write_l0_reader(connection, owner, plan, live, recipe, counters):
    key = f'{_READER_PREFIX}{owner}'
    row = connection.execute('SELECT value FROM l0_runtime WHERE key=?', (key,)).fetchone()
    prior = _unpack_l0_reader(row[0]) if row is not None else ()
    winner = min(prior, recipe) if prior else recipe
    if winner != live:
        from l0_generic import GenericPlan

        stage, depth, kind = winner
        check = GenericPlan(plan.program, plan.width, limits=plan.limits)
        if check.prepare_next(stage, depth) != kind:
            raise ValueError('uncertified SQLite L0 reader selector')
    if winner != prior:
        value = binary.tree_pack(winner)
        connection.execute('INSERT OR REPLACE INTO l0_runtime VALUES(?,?)', (key, value))
        counters['written_bytes'] += len(key)+len(value)


def _attach_l0_reader(snapshot, blob):
    from l0_generic import _next_recipe, _version3

    snapshot = _version3(snapshot)
    recipe = _unpack_l0_reader(blob)
    legacy = _next_recipe(snapshot)
    if legacy and legacy <= recipe:
        return snapshot
    if snapshot[0] == 4:
        snapshot = (*snapshot, (0,))
    if snapshot[0] <= 5:
        snapshot = (*snapshot, (0, 0, (), 0, 0))
    return (7, *snapshot[1:7], recipe)

def _merge_activity(previous, current):
    left, right = binary.tree_unpack(previous), binary.tree_unpack(current)
    if any(not isinstance(item, tuple) or len(item) != 3 or item[0] != 1 for item in (left, right)):
        raise ValueError('invalid activity snapshot')
    cycles, supplies = {}, {}
    for snapshot in (left, right):
        for mask, bits in snapshot[1]:
            if mask in cycles and cycles[mask] != bits:
                raise ValueError('conflicting cycle activity')
            cycles[mask] = bits
        for mask, variable, step, pc in snapshot[2]:
            key = mask, variable
            if key in supplies and supplies[key] != (step, pc):
                raise ValueError('conflicting last activity')
            supplies[key] = step, pc
    return binary.tree_pack((1, tuple(sorted(cycles.items())),
                             tuple((mask, var, step, pc) for (mask, var), (step, pc) in sorted(supplies.items()))))


def _restore_resource_tail(plan, record, recipes, slot=104):
    """Prove a saved D0 subrecipe against the original instruction cuts."""
    if not isinstance(record, tuple) or len(record) != 3 or record[0] != 1:
        raise ValueError("invalid zero-potential tail")
    _, rid, mapping = record
    rows = plan._tail_rows() if slot == 104 else plan._calendar_rows()
    expected_mapping = tuple(sorted({v for row in rows for role in row for v in role}))
    if mapping != expected_mapping or (rid is None) != (not rows):
        raise ValueError("invalid zero-potential tail coordinates")
    recipe = None if rid is None else recipes.get(rid)
    if rid is not None:
        if (recipe is None or recipe.width != len(mapping) or not recipe.complete or
                any(part.word.deltas or part.word.calls for part in recipe.parts)):
            raise ValueError("zero-potential tail requires a complete D0 recipe")
        owners = {mapping[part.local_to_global[v]]: i
                  for i, part in enumerate(recipe.parts) for v in part.word.owned}
        expected = [[] for _ in recipe.parts]
        for row in rows:
            owner = owners.get(row[0][0])
            if owner is None:
                raise ValueError("zero-potential tail misses an instruction")
            expected[owner].append(row)
        for part, wanted in zip(recipe.parts, expected):
            coordinates = tuple(mapping[v] for v in part.local_to_global)
            actual = tuple(tuple(tuple(sorted(coordinates[v] for v in role)) for role in row)
                           for row in part.word.program)
            if actual != tuple(wanted):
                raise ValueError("zero-potential tail differs from its original word")
            from components import _normalize
            normalized, canonical = _normalize(tuple((0, row) for row in wanted))
            if (coordinates != canonical or part.word.program != tuple(row for _, row in normalized) or
                    part.word.kind != (5 if any(row[1] for row in wanted) else 6)):
                raise ValueError("noncanonical resource D0 subrecipe")
            # A saved part must be one maximal component, rather than an
            # arbitrary merge of independent rows with a different cache key.
            parent = {coordinates[v]: coordinates[v] for v in part.word.owned}
            def find(variable):
                while parent[variable] != variable:
                    parent[variable] = parent[parent[variable]]
                    variable = parent[variable]
                return variable
            for row in wanted:
                touched = tuple(v for role in row for v in role if v in parent)
                first = find(touched[0])
                for variable in touched[1:]:
                    parent[find(variable)] = first
            if len({find(variable) for variable in parent}) != 1:
                raise ValueError("disconnected resource D0 subrecipe")
    if slot == 104:
        plan._tail = recipe, mapping
    else:
        plan._calendar = recipe, mapping


def _metadata(connection, create=False, *, accept_empty=False):
    names = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    if not names and create:
        for statement in _DDL:
            connection.execute(statement)
        connection.executemany("INSERT INTO d0_meta VALUES(?,?)", _META.items())
        return
    if not names and accept_empty:
        return names
    if not {"d0_meta", "d0_objects", "d0_entries", "d0_programs"} <= names:
        raise ValueError("not a D0 SQLite cache")
    values = dict(connection.execute("SELECT key,value FROM d0_meta"))
    if (values.get('enumeration') != _META['enumeration'] or
            values.get('format') not in (_META['format'], 'pid-d0-sqlite-v2', 'pid-d0-sqlite-v3')):
        raise ValueError("incompatible D0 cache metadata")
    return names


def _blob(value):
    if type(value) is not bytes:
        raise ValueError("expected a D0 cache BLOB")
    return value


def _read_uint(blob):
    reader = binary.Reader(_blob(blob))
    value = reader.u()
    reader.end()
    return value


def _read_natural(blob):
    reader = binary.Reader(_blob(blob))
    value = reader.n()
    reader.end()
    return value


def _matrix_blob(matrix):
    return (matrix.blob if hasattr(matrix, "blob") else
            binary.matrix_pack(tuple(tuple(map(int, row)) for row in matrix.array)))


def _support_blob(support):
    return binary.support_pack(support.columns)


def _program_key(pid, limits):
    values = (limits.max_depth, limits.max_deltas,
              limits.max_variables, limits.max_children)
    mask = sum(1 << i for i, value in enumerate(values) if value is not None)
    return binary.natural(pid)+binary.uint(mask)+b"".join(
        binary.uint(value) for value in values if value is not None)


def _read_program_key(key):
    from pid import Limits
    reader = binary.Reader(_blob(key))
    pid, mask = reader.n(), reader.u()
    if pid <= 0 or mask > 15:
        raise ValueError("invalid D0 program key")
    bounds = tuple(reader.u() if mask & (1 << i) else None for i in range(4))
    reader.end()
    return pid, Limits(*bounds)


def contains_program(path, pid, limits):
    """Check the exact PID namespace without hydrating a snapshot."""
    path = Path(path)
    try:
        path.stat()
    except FileNotFoundError:
        return False
    connection = sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, isolation_level=None)
    try:
        connection.execute('BEGIN')
        tables = _metadata(connection, accept_empty=True)
        if not tables:
            return False
        key = _program_key(pid, limits)
        return any(connection.execute(f'SELECT 1 FROM {table} WHERE key=?', (key,)).fetchone()
                   for table in ('l0_programs', 'd0_programs', 'd0_guard_programs') if table in tables)
    finally:
        connection.close()


class _RankDiagonalFactors(tuple):
    """Complete diagonal factors derived from a persisted rank-one scalar."""
    __slots__ = ()

    @classmethod
    def from_scalar(cls, matrix, scalar):
        if not matrix.diagonal or matrix.size < 3 or len(matrix.live) != 1 or scalar <= 0:
            raise ValueError("invalid D0 rank-one diagonal coefficient")
        factors = [0]*matrix.size
        factors[matrix.live[0]] = scalar*matrix.maximum
        return cls(factors)


def _coefficient_role(matrix, values):
    if isinstance(values, int):
        return 0, (values,)
    if isinstance(values, _RankDiagonalFactors):
        return 0, (values[matrix.live[0]]//matrix.maximum,)
    values = tuple(values)
    return (1 if matrix.diagonal else len(values)), values


def _read_coefficients(blob, width=None):
    reader = binary.Reader(_blob(blob))
    role = reader.u()
    if role > 3:
        raise ValueError("unknown D0 coefficient role")
    expected = width if role == 1 else role or 1
    values = binary.read_vector(reader, expected)
    reader.end()
    return role, values


def _merge_coefficients(matrix, previous, incoming):
    """Keep diagonal knowledge even when backends choose different recipes."""
    old_role, old = _read_coefficients(previous)
    role, new = _read_coefficients(incoming)
    if old_role == role:
        if len(old) != len(new):
            raise ValueError("incompatible cached D0 coefficient lengths")
        if role != 1:
            if old != new:
                raise ValueError("conflicting D0 polynomial coefficients")
            return previous
    elif matrix.diagonal:
        def diagonal(kind, values):
            if kind == 0 and len(values) == 1 and values[0] is not None:
                return values if matrix.size == 1 else _RankDiagonalFactors.from_scalar(matrix, values[0])
            if kind == 1 and len(values) == matrix.size:
                return values
            if kind == matrix.size == 2 and None not in values:
                return tuple(values[0]*int(matrix.array[i, i])+values[1]
                             for i in range(matrix.size))
            if kind == matrix.size == 3 and None not in values:
                return tuple(values[0]+values[1]*int(matrix.array[i, i])+
                             values[2]*int(matrix.array[i, i])**2 for i in range(matrix.size))
            raise ValueError("incompatible D0 diagonal coefficient recipe")
        old, new = diagonal(old_role, old), diagonal(role, new)
    elif matrix.rank_factor is not None:
        def factor(kind, values):
            if kind == 0 and len(values) == 1 and values[0] is not None:
                return values[0]
            if kind == 3 and len(values) == matrix.size == 3 and values[0] == 0 and None not in values:
                return values[1]+values[2]*matrix.rank_factor
            raise ValueError("incompatible D0 rank-one coefficient recipe")
        if factor(old_role, old) != factor(role, new):
            raise ValueError("conflicting D0 rank-one coefficient")
        return previous
    else:
        raise ValueError("incompatible cached D0 coefficient roles")
    merged = []
    for known, learned in zip(old, new):
        if known is not None and learned is not None and known != learned:
            raise ValueError("conflicting D0 diagonal coefficient")
        merged.append(known if learned is None else learned)
    if role == 0 and matrix.size > 1:
        # Both representations agree. GMP can reuse the complete native scalar.
        return incoming
    if tuple(merged) == old:
        return previous
    return binary.uint(1)+binary.vector(merged)


def _merge_children(previous, incoming):
    records = {}
    for blob in (previous, incoming):
        tree = binary.tree_unpack(blob)
        if not isinstance(tree, tuple) or len(tree) != 2 or tree[0] != 1:
            raise ValueError("invalid child analysis snapshot")
        for index, recipe, mapping in tree[1]:
            value = recipe, mapping
            if index in records and records[index] != value:
                raise ValueError("conflicting child analysis")
            records[index] = value
    return binary.tree_pack((1, tuple((i, *v) for i, v in sorted(records.items()))))


def _merge_event(previous, incoming):
    """An exact first hit supersedes a compatible partial successor."""
    old, new = binary.tree_unpack(previous), binary.tree_unpack(incoming)
    for value in (old, new):
        if (not isinstance(value, tuple) or not value or
                type(value[0]) is not int or value[0] not in (0, 1, 2) or
                len(value) != (1, 3, 2)[value[0]] or
                any(type(v) is not int or v < 0 for v in value[1:])):
            raise ValueError("invalid nonrenewable event knowledge")
    if old == new:
        return previous
    if old[0] == 2 and new[0] != 2:
        if new[0] == 1 and not new[1]:
            raise ValueError("a partial successor contradicts an immediate event")
        return incoming
    if new[0] == 2 and old[0] != 2:
        if old[0] == 1 and not old[1]:
            raise ValueError("an immediate event contradicts a partial successor")
        return previous
    raise ValueError("conflicting nonrenewable event knowledge")


def _merge_transient(previous, incoming):
    """A numeric prefix adds to its input-independent support descriptor."""
    old, new = binary.tree_unpack(previous), binary.tree_unpack(incoming)
    if any(not isinstance(v, tuple) or len(v) != 5 or v[0] != 1
           for v in (old, new)) or old[:3] != new[:3]:
        raise ValueError("conflicting D0 transient descriptor")
    if old == new:
        return previous
    if old[3:] == (None, None):
        return incoming
    if new[3:] == (None, None):
        return previous
    raise ValueError("conflicting D0 transient prefix")


def _merge_scatter(previous, incoming):
    old, new = binary.tree_unpack(previous), binary.tree_unpack(incoming)
    if (any(not isinstance(v, tuple) or len(v) != 4 or v[0] != 1 for v in (old, new))
            or old[:2] != new[:2]):
        raise ValueError("conflicting D0 scatter descriptor")
    if old == new:
        return previous
    if old[1] is None:
        raise ValueError("conflicting rejected D0 scatter descriptor")
    a, b = old[2], new[2]
    if a[:len(b)] != b[:len(a)]:
        raise ValueError("conflicting D0 scatter squares")
    powers = dict(old[3])
    for steps, mapping in new[3]:
        if steps in powers and powers[steps] != mapping:
            raise ValueError("conflicting D0 scatter powers")
        powers[steps] = mapping
    return binary.tree_pack((1, old[1], a if len(a) >= len(b) else b,
                             tuple(sorted(powers.items()))))


_EVENT_FIELDS = {
    9: {83: 'hits', 84: 'observations'},
    10: {85: 'hits', 86: 'observations', 87: 'links', 88: 'prefixes',
         89: 'supplies', 91: 'fusions', 94: 'zeros'},
    11: {95: 'hits', 97: 'observations', 96: 'projections', 98: 'endpoints'},
}


def _event_identity(plan, word_id, recipe_id):
    record = (1, word_id(plan.word),
              None if plan.background is None else recipe_id(plan.background), plan.mapping)
    return binary.tree_pack(record if plan._storage_kind == 9 else record+(plan.finite,))


def _event_key(key):
    return binary.natural(key) if type(key) is int else binary.tree_pack(key)


def _event_value(slot, value, matrix_id, projected_id):
    if slot == 88:
        steps, terminal, matrix = value
        value = steps, terminal, matrix_id(matrix)
    elif slot == 91 and value is not None:
        blocks, predecessor = value
        value = (1, tuple((part, local, active, matrix_id(matrix))
                          for part, local, active, matrix in blocks), predecessor)
    elif slot == 96:
        return binary.uint(projected_id(value))
    elif slot == 98:
        return binary.natural(value)
    return binary.tree_pack(value)


def _reduction_identity(plan, word_id):
    return binary.tree_pack((1, word_id(plan.word), plan.spec.dead, plan.spec.pairs))


def _resource_identity(plan, word_id):
    return binary.tree_pack((1, word_id(plan.word), plan.resources, plan.weights))


def _operator_identity(operator, matrix_id):
    return binary.tree_pack((1, matrix_id(operator.m), operator.b))


def _subrecipe_value(record, recipe_id):
    recipe, mapping = record
    return binary.tree_pack((1, None if recipe is None else recipe_id(recipe), mapping))


def _resource_edge_value(edge, operator_id):
    return binary.tree_pack((1, edge.next, 0 if edge.barrier is None else edge.barrier+1,
                             operator_id(edge.op)))


def _extension_identity(plan, word_id, recipe_id):
    from extensions import identity

    return binary.tree_pack(identity(plan, word_id, recipe_id))


def _extension_entries(connection, plan, owner, operator_id, entry):
    if plan.word._strategy == 'pair':
        from extensions import pair_records

        records = pair_records(plan, operator_id)
    elif plan.word._strategy == 'return':
        from finite_returns import merge_topology, records as return_records

        def load_topology():
            rows = connection.execute("SELECT slot,key,value FROM d0_entries "
                                      "WHERE owner=? AND slot IN (123,124)", (owner,))
            for slot, key, value in rows:
                yield slot, binary.tree_unpack(_blob(key)), binary.tree_unpack(_blob(value))

        records = merge_topology(return_records(plan, operator_id), load_topology)
    else:
        return
    for slot, key, value in records:
        entry(owner, slot, binary.tree_pack(key), binary.tree_pack(value))


def _activity_identity(word, word_id):
    return binary.tree_pack((1, word_id(word)))


def _small_power_value(plan, matrix_id, representative):
    snapshot = plan.snapshot(matrix_id)
    if not representative and snapshot[3]:
        snapshot = snapshot[:3]+(snapshot[3][:1],)
    return binary.tree_pack(snapshot)


def _write_journal(connection, pool, journal, object_id, entry, guard_entry, generic_entry,
                   bind, matrix_by_sql, counters, ensure_table):
    """Encode only pending facts and the objects referenced by those facts."""
    identifiers = {}

    def object_for(kind, value, encode):
        token = kind, value
        if token not in identifiers:
            identifiers[token] = object_id(kind, encode(value))
        return identifiers[token]

    def matrix_id(matrix):
        identifier = object_for(1, matrix, _matrix_blob)
        matrix_by_sql[identifier] = matrix
        return identifier

    def support_id(support):
        return object_for(2, support, _support_blob)

    def prepared_id(program):
        return object_for(3, program, lambda p:
                          binary.uint(p.width)+binary.uint(len(p.active))+
                          b''.join(map(binary.uint, p.active))+
                          binary.uint(matrix_id(p.kernel))+binary.uint(support_id(p.support)))

    def flow_id(flow):
        return object_for(5, flow, lambda f: binary.tree_pack(f.object_identity))

    def word_id(word):
        return (flow_id(word.prepared.flow) if word.kind == 5 else
                object_for(word.kind, word, lambda w: binary.tree_pack(w.object_identity)))

    def recipe_id(recipe):
        return object_for(7, recipe, lambda r: binary.tree_pack((1, r.width, tuple(
            (word_id(p.word), p.local_to_global) for p in r.parts))))

    def cycle_id(support, cycle):
        return object_for(4, (support, id(cycle)), lambda _:
                          binary.uint(support_id(support))+binary.uint(len(cycle.states))+
                          b''.join(map(binary.natural, cycle.states)))

    def event_id(plan):
        return object_for(plan._storage_kind, plan, lambda value: _event_identity(value, word_id, recipe_id))

    def projected_id(operator):
        return object_for(12, operator, lambda op: binary.tree_pack((1, op.width, op.rows)))

    def reduction_id(plan):
        return object_for(13, plan, lambda p: _reduction_identity(p, word_id))

    def resource_id(plan):
        return object_for(14, plan, lambda p: _resource_identity(p, word_id))

    def operator_id(operator):
        return object_for(15, operator, lambda op: _operator_identity(op, matrix_id))

    def fact(owner, slot, key, value):
        counters['facts_visited'] += 1
        entry(owner, slot, key, value)

    def matrix_fact(matrix, slot, key):
        owner = matrix_id(matrix)
        if slot == 1:
            result = matrix if key == 1 else matrix.powers[key]
            fact(owner, slot, binary.natural(key), binary.uint(matrix_id(result)))
        elif slot == 2:
            fact(owner, slot, binary.uint(key), binary.uint(matrix_id(matrix.squares[key])))
        elif slot == 3:
            role, values = _coefficient_role(matrix, matrix.coefficients[key])
            fact(owner, slot, binary.natural(key), binary.uint(role)+binary.vector(values))
        elif slot == 8:
            fact(owner, slot, b'', binary.uint(matrix_id(matrix.live_kernel)))
        elif slot == 32:
            indices, result = matrix.projections[key]
            fact(owner, slot, binary.natural(key), binary.uint(len(indices))+
                 b''.join(map(binary.uint, indices))+binary.uint(matrix_id(result)))
        elif slot == 90:
            length, indices, kernel, rows = matrix.transient
            fact(owner, slot, b'', binary.tree_pack(
                 (1, length, indices, None if kernel is None else matrix_id(kernel), rows)))
        elif slot == 99:
            if matrix.scatter is not None and len(matrix.live) < matrix.size:
                record = ((1, None, (), ()) if matrix.scatter is False else matrix.scatter.snapshot())
                fact(owner, slot, b'', binary.tree_pack(record))
        else:
            raise AssertionError('unknown matrix journal slot')

    new_matrices = journal.objects.get(1, ())
    for matrix in new_matrices:
        matrix_fact(matrix, 1, 1)
        matrix_fact(matrix, 2, 0)
    for support in journal.objects.get(2, ()):
        support_id(support)
    for program in journal.objects.get(3, ()):
        prepared_id(program)
    for recipe in journal.objects.get(7, ()):
        recipe_id(recipe)
    for kind in (9, 10, 11):
        for plan in journal.objects.get(kind, ()):
            event_id(plan)
    for operator in journal.objects.get(12, ()):
        projected_id(operator)
    for kind, identify in ((13, reduction_id), (14, resource_id), (15, operator_id)):
        for owner in journal.objects.get(kind, ()):
            identify(owner)
    for kind in (6, 8):
        for word in journal.objects.get(kind, ()):
            owner = word_id(word)
            if kind == 6 and word.prepared is not None:
                fact(owner, 81, b'', binary.uint(prepared_id(word.prepared)))
    legacy_ladders, small_ladders = set(), {}
    for (kind, owner), changes in journal.facts.items():
        if kind == 1:
            for slot, key in changes:
                if slot == 4:
                    legacy_ladders.add(owner)
                elif slot == 141:
                    small_ladders[owner] = small_ladders.get(owner, False) or key == 1
                elif owner not in new_matrices or (slot, key) not in ((1, 1), (2, 0)):
                    matrix_fact(owner, slot, key)
        elif kind == 2:
            identifier = support_id(owner)
            for slot, key in changes:
                if slot == 5:
                    node = owner.nodes[key]
                    fact(identifier, slot, binary.natural(key), binary.natural(node.successor)+
                         binary.uint(node.distance)+binary.uint(cycle_id(owner, node.cycle))+
                         binary.uint(node.phase))
                else:
                    mask, variable = key
                    steps = owner.zeros[key]
                    fact(identifier, slot, binary.uint(variable)+binary.natural(mask),
                         b'\0' if steps is None else b'\1'+binary.natural(steps))
        elif kind == 5:
            continue  # Guarded facts share one snapshot below.
        elif kind == 6:
            if owner not in journal.objects.get(6, ()):
                fact(word_id(owner), 81, b'', binary.uint(prepared_id(owner.prepared)))
        elif kind in (9, 10, 11):
            identifier = event_id(owner)
            for slot, key in changes:
                value = getattr(owner, _EVENT_FIELDS[kind][slot])[key]
                fact(identifier, slot, _event_key(key), _event_value(slot, value, matrix_id, projected_id))
        elif kind == 13:
            identifier = reduction_id(owner)
            for slot, key in changes:
                fact(identifier, slot, binary.tree_pack(key), _subrecipe_value(owner.modes[key], recipe_id))
        elif kind == 14:
            identifier = resource_id(owner)
            for slot, key in changes:
                if slot == 101:
                    fact(identifier, slot, binary.tree_pack(owner._edge_wire_key(key)),
                         _resource_edge_value(owner.edges[key], operator_id))
                elif slot == 103:
                    fact(identifier, slot, binary.tree_pack(owner._block_wire_key(key)),
                         binary.uint(operator_id(owner.blocks[key])))
                else:
                    record = owner._tail if slot == 104 else owner._calendar
                    fact(identifier, slot, b'', _subrecipe_value(record, recipe_id))
        elif kind == 15:
            identifier = operator_id(owner)
            for slot, key in changes:
                fact(identifier, slot, binary.uint(key), binary.uint(operator_id(owner.squares[key])))
        else:
            raise AssertionError('unknown checkpoint journal owner')
    if new_matrices or legacy_ladders or small_ladders:
        from d0_small_power import ladder_updates

        legacy, small = ladder_updates(pool, new_matrices, legacy_ladders, small_ladders)
        for matrix, ladder in legacy.items():
            identifier = matrix_id(matrix)
            for bit, values in enumerate(ladder):
                if matrix.size in (2, 3) and len(values) == matrix.size:
                    fact(identifier, 4, binary.uint(bit), binary.vector(values))
        for matrix, (plan, representative) in small.items():
            fact(matrix_id(matrix), 141, b'', _small_power_value(plan, matrix_id, representative))
    guarded = set(journal.objects.get(5, ()))
    guarded.update(owner for kind, owner in journal.facts if kind == 5)
    if guarded or journal.bindings.get('d0_guard_programs'):
        ensure_table(_GUARD_DDL)
    for flow in guarded:
        counters['facts_visited'] += 1
        guard_entry(flow_id(flow), flow, matrix_id)
    for left, right in journal.products:
        result = pool._products[left.identity, right.identity]
        fact(matrix_id(left), 7, binary.uint(matrix_id(right)), binary.uint(matrix_id(result)))
    for word, indexes in journal.children.items():
        records = []
        for index in sorted(indexes):
            recipe, mapping = pool._child_plans[word, index]
            records.append((index, recipe_id(recipe), tuple(mapping)))
        fact(word_id(word), 82, b'', binary.tree_pack((1, tuple(records))))
    for word in journal.generic_words:
        counters['facts_visited'] += 1
        generic_entry(word_id(word), pool._l0_generic[word])
    for word in journal.extension_words:
        plan = pool._extension_plans[word]
        owner = object_for(16, plan, lambda p: _extension_identity(p, word_id, recipe_id))
        _extension_entries(connection, plan, owner, operator_id, fact)
    for word in journal.activity_words:
        owner = object_for(17, word, lambda w: _activity_identity(w, word_id))
        fact(owner, 112, b'', binary.tree_pack(pool._activities[word].snapshot()))
    for table, values in journal.bindings.items():
        if table == 'l0_programs':
            ensure_table(_COMPONENT_DDL)
            identifier = lambda analysis: recipe_id(analysis.recipe)
        elif table == 'd0_guard_programs':
            identifier = lambda program: flow_id(program.flow)
        else:
            identifier = prepared_id
        bind(table, ((_program_key(pid, limits), identifier(value))
                     for (pid, limits), value in values.items()))
    counters['objects_visited'] = len(identifiers)


def _database_identity(path):
    try:
        status = Path(path).stat()
    except FileNotFoundError:
        return None
    return status.st_dev, status.st_ino


def _wal_reset_fixed():
    version = sqlite3.sqlite_version_info
    return (version >= (3, 51, 3) or (3, 50, 7) <= version < (3, 51, 0) or
            (3, 44, 6) <= version < (3, 45, 0))


def _sqlite_busy(error):
    code = getattr(error, 'sqlite_errorcode', None)
    if code is None:
        # sqlite_errorcode was added in Python 3.11.
        return str(error).partition(':')[0] in ('database is locked', 'database table is locked',
                                                'database schema is locked')
    return (code & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _sqlite_write_denied(error):
    if isinstance(error, PermissionError):
        return True
    if not isinstance(error, sqlite3.Error):
        return False
    code = getattr(error, 'sqlite_errorcode', None)
    if code is None:
        return str(error).partition(':')[0] in ('attempt to write a readonly database',
                                                'access permission denied', 'not authorized')
    return (code & 0xff) in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_AUTH)


def _sqlite_checkpoint_blocked(error):
    if not isinstance(error, sqlite3.Error):
        return False
    code = getattr(error, 'sqlite_errorcode', None)
    if code is None:
        # Python 3.10 exposes the exception class, but a trigger's ABORT
        # message is chosen by the trigger. Retry at the next request.
        return isinstance(error, sqlite3.IntegrityError) or str(error) in (
            'database or disk is full', 'query aborted', 'abort due to ROLLBACK')
    return (code & 0xff) in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_ABORT) or code == sqlite3.SQLITE_CONSTRAINT_TRIGGER


class _SqliteRetryPending(sqlite3.OperationalError):
    """A previous SQLite lock still has an active retry interval."""


def _sqlite_cleanup(operation, primary, message, *args, **kwargs):
    try:
        operation(*args, **kwargs)
    except (sqlite3.Error, OSError) as cleanup:
        if primary is None:
            raise
        if hasattr(primary, 'add_note'):
            primary.add_note(f'{message}: {cleanup}')


def _rollback(connection, window, error):
    try:
        connection.rollback()
    except (sqlite3.Error, OSError) as cleanup:
        if window is not None:
            window._discard(connection)
        if error is None:
            raise
        if hasattr(error, 'add_note'):
            error.add_note(f'SQLite rollback failed: {cleanup}')


class SqliteWindow:
    """Keep separate read and write handles for a series of transactions."""

    __slots__ = ('path', '_identity', '_reader', '_connection', '_backoff',
                 '_wal_full', '_restore_delete', '_wal_path', '_batch_pids', '_wal_retry_pid')

    _BATCH_WAL_BYTES = 4 << 20

    def __init__(self, path, *, wal_full=False):
        """Opt into WAL only when every client uses a corrected SQLite."""
        self.path = Path(path).absolute()
        self._identity = self._reader = self._connection = None
        self._backoff = [None, None]
        self._wal_full = wal_full
        self._restore_delete = False
        self._wal_path = None
        self._batch_pids = self._wal_retry_pid = 0

    @staticmethod
    def wal_full_available():
        return _wal_reset_fixed()

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, error, _traceback):
        _sqlite_cleanup(self.close, error, 'SQLite window close failed')

    def close(self):
        handle, reader, identity = self._connection, self._reader, self._identity
        restore, self._restore_delete = self._restore_delete, False
        self._connection = self._reader = None
        self._wal_path = None
        self._batch_pids = self._wal_retry_pid = 0
        primary = None
        try:
            if reader is not None:
                reader.close()
        except BaseException as error:
            primary = error
            raise
        finally:
            if handle is not None or restore:
                _sqlite_cleanup(self._close_writer, primary, 'SQLite writer cleanup failed',
                                handle, restore, identity)

    def _close_writer(self, handle, restore, identity):
        primary = None
        try:
            if not restore or identity is None or _database_identity(self.path) != identity:
                return
            if handle is None:
                # A failed rollback can retire the writer while the window
                # still owns the WAL promotion. Never create a replacement.
                try:
                    handle = sqlite3.connect(self.path.as_uri()+'?mode=rw', uri=True,
                                             isolation_level=None, timeout=0)
                except (sqlite3.Error, OSError):
                    return
                if _database_identity(self.path) != identity:
                    return
            self._restore_journal(handle)
        except BaseException as error:
            primary = error
            raise
        finally:
            if handle is not None:
                _sqlite_cleanup(handle.close, primary, 'SQLite connection close failed')

    @staticmethod
    def _restore_journal(handle):
        try:
            handle.rollback()
            handle.execute('PRAGMA busy_timeout=0')
            if not handle.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]:
                # Another connection may take the lock after the drain.
                handle.execute('PRAGMA journal_mode=DELETE').fetchone()
        except sqlite3.OperationalError as error:
            if not _sqlite_busy(error):
                raise

    def retry_write(self):
        """Let an explicit save try immediately, keeping the next delay bounded."""
        pending = self._backoff[True]
        if pending is not None:
            self._backoff[True] = monotonic(), pending[1]

    def _clear_backoff(self, *, write):
        self._backoff[write] = None

    def _record_busy(self, *, write):
        previous = self._backoff[write]
        delay = 0.025 if previous is None else min(0.25, previous[1]*2)
        self._backoff[write] = monotonic()+delay, delay

    def _discard(self, handle):
        # release() closes the handle after the current operation.
        if handle is self._reader:
            self._reader = None
        elif handle is self._connection:
            self._connection = None

    def release(self, handle, *, write_denied=False):
        if write_denied and handle is self._connection:
            # SQLite can keep a read-only file handle after permissions change.
            self._connection = None
        if handle is not self._reader and handle is not self._connection:
            handle.close()

    def _check_transactions(self):
        if any(handle is not None and handle.in_transaction
               for handle in (self._reader, self._connection)):
            raise RuntimeError('SQLite cache connection already has a transaction')

    def finish_batch_pid(self, *, final=False):
        """Limit a reused handle after a completed PID, outside its transaction."""
        self._check_transactions()
        handle = self._connection
        self._batch_pids += 1
        wal = self._wal_path
        if handle is not None and wal is not None and self._batch_pids >= self._wal_retry_pid:
            try:
                over_budget = wal.stat().st_size >= self._BATCH_WAL_BYTES
            except OSError:
                over_budget = False
            if over_budget and _database_identity(self.path) == self._identity:
                timeout, = handle.execute('PRAGMA busy_timeout').fetchone()
                handle.execute('PRAGMA busy_timeout=0')
                try:
                    busy, _, _ = handle.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                finally:
                    handle.execute(f'PRAGMA busy_timeout={timeout}')
                if busy:
                    # A pinned reader can keep the log above budget. Keep the
                    # handle and delay the next attempt instead of reopening.
                    self._wal_retry_pid = self._batch_pids+16
        if final or self._batch_pids >= (64 if wal is not None else 32):
            self.close()

    def acquire(self, path, *, write):
        if Path(path).absolute() != self.path:
            raise ValueError('SQLite connection belongs to a different cache file')
        before = _database_identity(self.path)
        self._check_transactions()
        if self._identity != before:
            self.close()
            self._identity = before
            self._backoff[:] = None, None
        pending = self._backoff[write]
        if pending is not None and monotonic() < pending[0]:
            raise _SqliteRetryPending('database is locked')
        handle = self._connection if write else self._reader
        if handle is not None:
            return handle
        try:
            name = self.path if write else self.path.resolve().as_uri()+'?mode=ro'
            handle = sqlite3.connect(name, uri=not write, isolation_level=None, timeout=0)
            opened = _database_identity(self.path)
            if opened is None or before is not None and opened != before:
                raise RuntimeError('SQLite file changed during connection open')
            self._identity = opened
            journal, = handle.execute('PRAGMA journal_mode').fetchone()
            fixed = self.wal_full_available()
            # The operation still uses this handle, but closes it afterward
            # on a SQLite version affected by the concurrent WAL-reset race.
            if journal == 'wal' and not fixed:
                return handle
            if write and (journal == 'wal' or self._wal_full and journal == 'delete' and fixed):
                handle.execute('PRAGMA synchronous=FULL')
                if journal == 'delete':
                    self._restore_delete = handle.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
            if write and (journal == 'wal' or self._restore_delete):
                _, _, filename = handle.execute('PRAGMA database_list').fetchone()
                self._wal_path = Path(filename+'-wal')
        except BaseException as error:
            if handle is not None:
                _sqlite_cleanup(handle.close, error, 'SQLite connection close failed')
            if isinstance(error, sqlite3.OperationalError) and _sqlite_busy(error):
                self._record_busy(write=write)
            raise
        if write:
            self._connection = handle
        else:
            self._reader = handle
        return handle


_CacheConnection = SqliteWindow


def checkpoint_pending(pool):
    """Check a journaled resident pool for pending facts or new L0 proofs."""
    journal = pool._journal
    if journal:
        return True
    ledger = getattr(pool, '_l0_ledger', None)
    return ledger is not None and ledger.proof_count != journal.proofs_saved


def checkpoint(pool, path, *, force=False, connection=None, _images=None, _memory=None,
               _known_file=None):
    """Commit the journal and keep it intact after a failed write.

    A borrowed cache connection is kept open. Each call owns its transaction.
    """
    journal = pool._journal
    if journal is None:
        raise ValueError('interactive checkpoint requires a journal')
    before = (_MEMORY_CACHE if _memory is not None else
              (_database_identity(path) if _known_file is None else _known_file))
    force = force or (journal.database is not None and journal.database != before)
    if not force and not checkpoint_pending(pool):
        return dict(written_bytes=0, objects_visited=0, facts_visited=0, fallback=False)
    counters = save(pool, path, connection=connection, _journal=journal, _force=force,
                    _expected_file=before, _images=_images, _memory=_memory)
    journal.clear()
    return counters


def save(pool, path, *, connection=None, _journal=None, _force=False, _expected_file=None, _images=None,
         _memory=None):
    """Merge an explicit snapshot, committing all objects and facts atomically."""
    borrowed = connection
    window = borrowed if _memory is None else None
    if _memory is not None:
        borrowed = connection = _memory
    elif borrowed is not None:
        connection = borrowed.acquire(path, write=True)
    if connection is None:
        borrowed = None
        connection = sqlite3.connect(path, isolation_level=None)
    counters = dict(inserted_objects=0, written_entries=0, written_programs=0, written_bytes=0)
    if _journal is not None:
        counters.update(objects_visited=0, facts_visited=0, fallback=_force or _journal.full)
    write_denied = False
    primary = None
    try:
        opened = None
        if _memory is not None:
            opened = _MEMORY_CACHE
        elif _journal is not None or borrowed is not None or _images is not None:
            opened = _database_identity(path)
            if (opened is None or (_expected_file is not None and opened != _expected_file) or
                    borrowed is not None and opened != borrowed._identity):
                raise RuntimeError('SQLite file changed during checkpoint')

        def verify_file():
            if opened is not None and _memory is None and _database_identity(path) != opened:
                raise RuntimeError('SQLite file changed during checkpoint')

        connection.execute("BEGIN IMMEDIATE")
        verify_file()
        schema = None if _memory is None else _memory.d0_write_schema
        if schema is None:
            _metadata(connection, create=True)
            schema = frozenset()
        ensure_table = connection.execute
        if _memory is not None:
            # Only the private RAM writer owns this schema. Publish its
            # confirmed tables after SQLite commits the same transaction.
            def ensure_table(statement):
                nonlocal schema
                if statement not in schema:
                    connection.execute(statement)
                    schema = schema | {statement}

        extensions = getattr(pool, '_extension_plans', {})
        activities = getattr(pool, '_activities', {})
        generic = getattr(pool, '_l0_generic', {})
        ledger = getattr(pool, '_l0_ledger', None) if generic else None
        same_image_database = _images is not None and opened == _images.database
        guards = _images.guards if same_image_database else None
        proof = _images.proof if same_image_database else None
        staged_guards = _GuardImages() if _images is not None else None
        pending_guards = {}
        runtime_written = False
        reader_table_ready = False
        pending_readers = {}
        small_powers = getattr(pool, '_small_powers', {})
        if generic or small_powers:
            connection.execute("UPDATE d0_meta SET value='pid-d0-sqlite-v3' WHERE key='format' "
                               "AND value<>'pid-d0-sqlite-v3'")
        elif extensions or activities:
            connection.execute("UPDATE d0_meta SET value='pid-d0-sqlite-v2' WHERE key='format' AND value='pid-d0-sqlite-v1'")

        first_writes = (set() if connection.execute('SELECT 1 FROM d0_entries LIMIT 1').fetchone() is None
                        else None)

        def object_id(kind, data):
            if _journal is not None:
                counters['objects_visited'] += 1
            digest = binary.fingerprint(data)
            for identifier, previous in connection.execute(
                    "SELECT id,data FROM d0_objects WHERE kind=? AND hash=?", (kind, digest)):
                if _blob(previous) == data:  # A hash is only an index.
                    return identifier
            identifier = connection.execute(
                "INSERT INTO d0_objects(kind,hash,data) VALUES(?,?,?)",
                (kind, digest, data)).lastrowid
            counters["inserted_objects"] += 1
            counters['written_bytes'] += len(digest)+len(data)
            return identifier

        def merged(owner, slot, value, previous, known_guard=None):
            nonlocal reader_table_ready
            if slot == 80:
                flow, snapshot, refs, fact_values = pending_guards.pop(owner)
                if fact_values is None:
                    source, bounds = binary.tree_pack(snapshot), None
                else:
                    source, bounds = _guard_blob(snapshot, fact_values, known_guard)
                if previous is not None and previous != source and known_guard is None:
                    from d0_guarded import merge_snapshots
                    value = binary.tree_pack(merge_snapshots(binary.tree_unpack(previous), snapshot))
                    if value != source:
                        return value
                if bounds is not None:
                    staged_guards.put(flow, owner, source, refs, bounds, (snapshot[2], tuple(fact_values)))
                return source
            if slot == 140:
                plan, live = pending_readers.pop(owner)
                recipe = live
                if previous is not None and previous != value:
                    from l0_generic import merge_snapshots
                    snapshot, legacy = _split_l0_reader(merge_snapshots(
                        binary.tree_unpack(previous), binary.tree_unpack(value)))
                    value = binary.tree_pack(snapshot)
                    if legacy:
                        recipe = min(recipe, legacy) if recipe else legacy
                if recipe:
                    if not runtime_written and not reader_table_ready:
                        ensure_table(_RUNTIME_DDL)
                        reader_table_ready = True
                    _write_l0_reader(connection, owner, plan, live, recipe, counters)
                return value
            if previous is not None:
                if previous == value:
                    return previous
                if slot == 3:
                    value = _merge_coefficients(matrix_by_sql[owner], previous, value)
                elif slot == 82:
                    value = _merge_children(previous, value)
                elif slot in (83, 85, 95):
                    value = _merge_event(previous, value)
                elif slot == 90:
                    value = _merge_transient(previous, value)
                elif slot == 99:
                    value = _merge_scatter(previous, value)
                elif slot == 112:
                    value = _merge_activity(previous, value)
                elif slot == 141:
                    from d0_small_power import merge_snapshots, numeric_budget
                    # Validate persisted square identities at their original precision.
                    with numeric_budget(0):
                        value = binary.tree_pack(merge_snapshots(
                            binary.tree_unpack(previous), binary.tree_unpack(value)))
                if previous != value and slot not in (3, 80, 82, 83, 85, 90, 95, 99, 112, 141):
                    raise ValueError("conflicting D0 cache knowledge")
            return value

        pending_owner, pending_entries, pending_bytes = None, [], 0

        def flush_entries():
            nonlocal pending_bytes, first_writes
            if not pending_entries:
                return
            owner = pending_owner
            known_guard = None
            if first_writes is not None and owner not in first_writes:
                first_writes.add(owner)
                if len(first_writes) == 4096:
                    first_writes = None
                old = {}
            elif len(pending_entries) == 1:
                slot, key, _ = pending_entries[0]
                row = connection.execute("SELECT value FROM d0_entries WHERE owner=? AND slot=? AND key=?",
                                         (owner, slot, key)).fetchone()
                if row is None:
                    old = {}
                else:
                    previous = _blob(row[0])
                    if slot == 80 and guards is not None:
                        flow, _, refs, _ = pending_guards[owner]
                        known_guard = guards.matching(flow, owner, previous, refs)
                        if known_guard is not None:
                            previous = known_guard[1]
                    old = {(slot, key): previous}
                    del row
            else:
                wanted = dict.fromkeys((slot, key) for slot, key, _ in pending_entries)
                placeholders = ','.join(['(?,?)']*len(wanted))
                args = (*[v for key in wanted for v in key], owner)
                old = {(slot, key): _blob(value) for slot, key, value in connection.execute(
                    f'WITH wanted(slot,key) AS (VALUES {placeholders}) '
                    'SELECT e.slot,e.key,e.value FROM wanted CROSS JOIN d0_entries e '
                    'WHERE e.owner=? AND e.slot=wanted.slot AND e.key=wanted.key', args)}
            changes = {}
            for slot, key, value in pending_entries:
                index = slot, key
                previous = changes.get(index, old.get(index))
                value = merged(owner, slot, value, previous, known_guard)
                if value != previous:
                    changes[index] = value
            if changes:
                connection.executemany("INSERT OR REPLACE INTO d0_entries VALUES(?,?,?,?)",
                                       ((owner, slot, key, value) for (slot, key), value in changes.items()))
                counters['written_entries'] += len(changes)
                counters['written_bytes'] += sum(len(key)+len(value) for (_, key), value in changes.items())
            pending_entries.clear()
            pending_bytes = 0

        def entry(owner, slot, key, value):
            nonlocal pending_owner, pending_bytes
            size = len(key)+len(value)
            if (owner != pending_owner or len(pending_entries) == 256 or pending_bytes+size > 1 << 20):
                flush_entries()
            pending_owner = owner
            pending_entries.append((slot, key, value))
            pending_bytes += size
            if _journal is not None and counters['fallback']:
                counters['facts_visited'] += 1

        def guard_entry(owner, flow, matrix_id):
            nonlocal pending_owner, pending_bytes
            # Bound the lifetime of the deferred tree and keep preceding
            # entries visible before looking up the prior image.
            flush_entries()
            refs = {}

            def remember_matrix(matrix):
                if matrix not in refs:
                    refs[matrix] = matrix_id(matrix)
                return refs[matrix]

            fact_values = [] if staged_guards is not None else None
            snapshot = flow.snapshot(remember_matrix if staged_guards is not None else matrix_id,
                                     fact_values=fact_values)
            pending_guards[owner] = flow, snapshot, refs, fact_values
            # Give the pending batch its normal byte limit until this guard
            # is encoded against the slot value read by flush_entries.
            pending_owner, pending_bytes = owner, 1 << 20
            pending_entries.append((80, b'', None))
            if _journal is not None and counters['fallback']:
                counters['facts_visited'] += 1

        def generic_entry(owner, plan):
            snapshot, recipe = _split_l0_reader(plan.export())
            pending_readers[owner] = plan, recipe
            entry(owner, 140, b'', binary.tree_pack(snapshot))

        def bind(table, records):
            records = iter(records)
            while batch := tuple(islice(records, 256)):
                keys = tuple(key for key, _ in batch)
                query = ','.join('?' for _ in keys)
                previous = dict(connection.execute(
                    f'SELECT key,value FROM {table} WHERE key IN ({query})', keys))
                changes = []
                for key, identifier in batch:
                    if key not in previous:
                        changes.append((key, identifier))
                    elif previous[key] != identifier:
                        raise ValueError('conflicting PID binding')
                if changes:
                    connection.executemany(f'INSERT INTO {table} VALUES(?,?)', changes)
                    counters['written_programs'] += len(changes)
                    counters['written_bytes'] += sum(len(key) for key, _ in changes)

        def commit():
            if counters['written_bytes']:
                prepare_plan_owner_index(connection)
            verify_file()
            connection.commit()
            if _memory is not None:
                _memory.d0_write_schema = schema
            if opened is not None:
                verify_file()
            if window is not None:
                window._clear_backoff(write=True)
            if _images is not None:
                _images.publish(opened, staged_guards, proof, proof_written=runtime_written)
            if _journal is not None:
                _journal.database = opened
                if runtime_written:
                    _journal.proofs_saved = ledger.proof_count
                    _journal.runtime_saved = True

        if _journal is not None and not counters['fallback']:
            matrix_by_sql = {}
            if ledger is not None and (not _journal.runtime_saved or ledger.proof_count != _journal.proofs_saved):
                proof = _write_l0_runtime(connection, ledger, counters, start=_journal.proofs_saved,
                                          known=proof, remember=_images is not None, ensure_table=ensure_table)
                runtime_written = True
            _write_journal(connection, pool, _journal, object_id, entry, guard_entry, generic_entry,
                           bind, matrix_by_sql, counters, ensure_table)
            flush_entries()
            commit()
            return counters

        matrix_ids = {}
        def matrix_id(matrix):
            token = id(matrix)
            if token not in matrix_ids:
                matrix_ids[token] = object_id(1, _matrix_blob(matrix))
            return matrix_ids[token]
        guard_ids = {}
        if pool._guard_flows:
            ensure_table(_GUARD_DDL)
        for flow in pool._guard_flows.values():
            identifier = object_id(5, binary.tree_pack(flow.object_identity))
            guard_ids[id(flow)] = identifier
            guard_entry(identifier, flow, matrix_id)
        matrices = tuple(pool._matrices.values())
        from d0_small_power import legacy_representatives, legacy_saved_ladder
        legacy_context = legacy_representatives(pool)
        small_representatives = {}
        for matrix in matrices:
            matrix_id(matrix)
            small = small_powers.get(matrix.identity)
            if small is not None and len(small.modulus) > 1:
                known = small_representatives.get(small.modulus)
                if known is None or matrix.blob < known:
                    small_representatives[small.modulus] = matrix.blob
        matrix_by_sql = {matrix_ids[id(matrix)]: matrix for matrix in matrices}
        identities = {matrix.identity: matrix_ids[id(matrix)] for matrix in matrices}
        supports = tuple(pool._supports.values())
        support_ids = {id(support): object_id(2, _support_blob(support)) for support in supports}
        for matrix in matrices:
            owner = matrix_ids[id(matrix)]
            if 1 not in matrix.powers:
                entry(owner, 1, binary.natural(1), binary.uint(owner))
            for steps, result in matrix.powers.items():
                entry(owner, 1, binary.natural(steps), binary.uint(matrix_ids[id(result)]))
            for bit, result in enumerate(matrix.squares):
                entry(owner, 2, binary.uint(bit), binary.uint(matrix_ids[id(result)]))
            for steps, values in matrix.coefficients.items():
                role, values = _coefficient_role(matrix, values)
                entry(owner, 3, binary.natural(steps), binary.uint(role)+binary.vector(values))
            for bit, values in enumerate(legacy_saved_ladder(matrix, legacy_context)):
                if matrix.size in (2, 3) and len(values) == matrix.size:
                    entry(owner, 4, binary.uint(bit), binary.vector(values))
            small = small_powers.get(matrix.identity)
            if small is not None:
                # Scalar squares depend only on the polynomial. The other
                # owners retain their bases; LOAD reunites the shared table.
                representative = (len(small.modulus) <= 1 or matrix.blob == small_representatives[small.modulus])
                entry(owner, 141, b'', _small_power_value(small, matrix_id, representative))
            if matrix.live_kernel is not None:
                entry(owner, 8, b"", binary.uint(matrix_ids[id(matrix.live_kernel)]))
            if matrix.transient is not None:
                length, indices, kernel, rows = matrix.transient
                entry(owner, 90, b"", binary.tree_pack((1, length, indices,
                      None if kernel is None else matrix_id(kernel), rows)))
            if matrix.scatter is not None and len(matrix.live) < matrix.size:
                record = ((1, None, (), ()) if matrix.scatter is False
                          else matrix.scatter.snapshot())
                entry(owner, 99, b"", binary.tree_pack(record))
            for mask, (indices, result) in matrix.projections.items():
                entry(owner, 32, binary.natural(mask), binary.uint(len(indices))+
                      b"".join(map(binary.uint, indices))+binary.uint(matrix_ids[id(result)]))
        for (left, right), result in pool._products.items():
            entry(identities[left], 7, binary.uint(identities[right]),
                  binary.uint(matrix_ids[id(result)]))
        for (owner, mask), reached in pool._native_reaches.items():
            entry(identities[owner], 64, binary.natural(mask), binary.natural(reached))
        for (owner, mask), (indices, result) in pool._native_plans.items():
            entry(identities[owner], 65, binary.natural(mask), binary.uint(len(indices))+
                  b"".join(map(binary.uint, indices))+binary.uint(matrix_ids[id(result)]))
        for support in supports:
            owner = support_ids[id(support)]
            cycles = {}
            for mask, node in support.nodes.items():
                token = id(node.cycle)
                if token not in cycles:
                    states = node.cycle.states
                    cycles[token] = object_id(4, binary.uint(owner)+binary.uint(len(states))+
                                              b"".join(map(binary.natural, states)))
                entry(owner, 5, binary.natural(mask), binary.natural(node.successor)+
                      binary.uint(node.distance)+binary.uint(cycles[token])+binary.uint(node.phase))
            for (mask, variable), steps in support.zeros.items():
                entry(owner, 6, binary.uint(variable)+binary.natural(mask),
                      b"\0" if steps is None else b"\1"+binary.natural(steps))
        prepared_ids = {}
        def prepared_id(program):
            data = (binary.uint(program.width)+binary.uint(len(program.active))+
                b"".join(map(binary.uint, program.active))+
                binary.uint(matrix_ids[id(program.kernel)])+binary.uint(support_ids[id(program.support)]))
            if data not in prepared_ids:
                prepared_ids[data] = object_id(3, data)
            return prepared_ids[data]
        for program in pool._prepared.values():
            prepared_id(program)
        bind('d0_programs', ((_program_key(pid, limits), prepared_id(program))
             for (pid, limits), program in pool._programs.items() if not hasattr(program, 'flow')))
        bind('d0_guard_programs', ((_program_key(pid, limits), guard_ids[id(program.flow)])
             for (pid, limits), program in pool._programs.items() if hasattr(program, 'flow')))
        # Structural recipes reference the same numeric/guarded owners above.
        # Saving never prepares a pending word or expands a child.
        word_ids = {}
        for word in pool._words.values():
            identifier = (guard_ids[id(word.prepared.flow)] if word.kind == 5 else
                          object_id(word.kind, binary.tree_pack(word.object_identity)))
            word_ids[word] = identifier
            if word.kind == 6 and word.prepared is not None:
                entry(identifier, 81, b"", binary.uint(prepared_id(word.prepared)))
        if generic:
            if ledger is not None:
                proof = _write_l0_runtime(connection, ledger, counters, known=proof,
                                          remember=_images is not None, ensure_table=ensure_table)
                runtime_written = True
            for word, plan in generic.items():
                generic_entry(word_ids[word], plan)
        recipe_ids = {}
        for recipe in pool._recipes.values():
            data = (1, recipe.width, tuple((word_ids[p.word], p.local_to_global)
                                          for p in recipe.parts))
            recipe_ids[recipe] = object_id(7, binary.tree_pack(data))
        children = {}
        for (word, index), (recipe, mapping) in pool._child_plans.items():
            children.setdefault(word, []).append((index, recipe_ids[recipe], tuple(mapping)))
        for word, records in children.items():
            entry(word_ids[word], 82, b"", binary.tree_pack((1, tuple(sorted(records)))))
        projected_ids = {}
        for kind, plans in ((9, pool._nonrenewable), (10, pool._finite), (11, pool._finite_delta)):
            if kind == 11:
                for operator in pool._finite_delta_ops.values():
                    projected_ids[operator] = object_id(12, binary.tree_pack(
                        (1, operator.width, operator.rows)))
            fields = _EVENT_FIELDS[kind]
            for plan in plans.values():
                owner = object_id(kind, _event_identity(plan, word_ids.__getitem__, recipe_ids.__getitem__))
                for slot, attribute in fields.items():
                    for key, value in getattr(plan, attribute).items():
                        entry(owner, slot, _event_key(key),
                              _event_value(slot, value, matrix_id, projected_ids.__getitem__))
        for plan in pool._reductions.values():
            owner = object_id(13, _reduction_identity(plan, word_ids.__getitem__))
            for mode, record in plan.modes.items():
                entry(owner, 100, binary.tree_pack(mode), _subrecipe_value(record, recipe_ids.__getitem__))
        resource_ids = {operator: object_id(15, _operator_identity(operator, matrix_id))
                        for operator in pool._resource_ops.values()}
        for operator, owner in resource_ids.items():
            for bit, square in operator.squares.items():
                if bit:
                    entry(owner, 102, binary.uint(bit), binary.uint(resource_ids[square]))
        for plan in pool._resources.values():
            owner = object_id(14, _resource_identity(plan, word_ids.__getitem__))
            for key, edge in plan.edges.items():
                entry(owner, 101, binary.tree_pack(plan._edge_wire_key(key)),
                      _resource_edge_value(edge, resource_ids.__getitem__))
            for key, operator in plan.blocks.items():
                entry(owner, 103, binary.tree_pack(plan._block_wire_key(key)),
                      binary.uint(resource_ids[operator]))
            for slot, record in ((104, plan._tail), (105, getattr(plan, '_calendar', None))):
                if record is not None:
                    entry(owner, slot, b"", _subrecipe_value(record, recipe_ids.__getitem__))
        for plan in extensions.values():
            owner = object_id(16, _extension_identity(plan, word_ids.__getitem__, recipe_ids.__getitem__))
            _extension_entries(connection, plan, owner, resource_ids.__getitem__, entry)
        for word, activity in activities.items():
            owner = object_id(17, _activity_identity(word, word_ids.__getitem__))
            entry(owner, 112, b'', binary.tree_pack(activity.snapshot()))
        if pool._analyses:
            ensure_table(_COMPONENT_DDL)
        bind('l0_programs', ((_program_key(pid, limits), recipe_ids[analysis.recipe])
             for (pid, limits), analysis in pool._analyses.items()))
        flush_entries()
        if _journal is not None:
            commit()
            return counters
        for name, table in (("objects", "d0_objects"), ("entries", "d0_entries"),
                            ("programs", "d0_programs")):
            counters[name] = connection.execute("SELECT count(*) FROM "+table).fetchone()[0]
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='d0_guard_programs'").fetchone():
            counters["programs"] += connection.execute("SELECT count(*) FROM d0_guard_programs").fetchone()[0]
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='l0_programs'").fetchone():
            counters["programs"] += connection.execute("SELECT count(*) FROM l0_programs").fetchone()[0]
        commit()
        return counters
    except BaseException as error:
        primary = error
        write_denied = _sqlite_write_denied(error)
        _rollback(connection, window, error)
        if window is not None and isinstance(error, sqlite3.OperationalError) and _sqlite_busy(error):
            window._record_busy(write=True)
        raise
    finally:
        if window is not None:
            _sqlite_cleanup(window.release, primary, 'SQLite connection close failed',
                            connection, write_denied=write_denied)
        elif borrowed is None:
            _sqlite_cleanup(connection.close, primary, 'SQLite connection close failed')


class _ResidentProofs:
    """The latest validated proof image for a console session."""
    __slots__ = ('key', 'base', 'tail')

    def __init__(self):
        self.key = self.base = self.tail = None

    @property
    def retained_bytes(self):
        from sys import getsizeof
        if self.key is None:
            return 0
        return (getsizeof(self.key)+sum(getsizeof(blob) for blob in self.key[1:] if blob is not None)+
                (0 if self.tail is None else self.tail.retained_bytes()))

    def retained_bytes_with(self, images, shared=()):
        size = self.retained_bytes + images.retained_bytes_with(self.base, shared)
        if self.key is not None and images.proof is not None:
            size -= sum(getsizeof(blob) for blob, image in zip(self.key[1:], images.proof)
                        if blob is not None and blob is image)
            if self.tail is not None and self.tail is images.proof[3]:
                size -= self.tail.retained_bytes()
        return size


def load_resident(path, request, *, _proof_cache=None, connection=None, _images=None, _memory=None):
    """Find a console PID and hydrate its closure from the same read snapshot."""
    return load(path, programs=(request,), _accept_empty=True, _proof_cache=_proof_cache,
                connection=connection, _images=_images, _memory=_memory)


def load(path, *, programs=None, learned=True, _accept_empty=False, _proof_cache=None, connection=None,
         _images=None, _memory=None, _max_selected_bytes=None):
    """Read a consistent snapshot into a new pool; never calculate transitions."""
    if programs is None and _max_selected_bytes is not None:
        raise ValueError('selection byte budget requires programs')

    import d0
    from d0_small_power import _INTEGER_BITS
    from pid import Limits, _integer

    keys = None
    if programs is not None:
        keys = set()
        for request in programs:
            if isinstance(request, tuple):
                pid, limits = request
                if not isinstance(limits, Limits):
                    raise TypeError('selected program limits must be Limits')
            else:
                pid, limits = request, Limits()
            keys.add(_program_key(_integer(pid, 'pid', 1), limits))

    database_path = Path(path) if _memory is None else None
    status = None
    if _memory is None:
        if _accept_empty or connection is not None or _images is not None:
            try:
                status = database_path.stat()
            except FileNotFoundError:
                if _accept_empty:
                    return None
                raise
        elif not database_path.is_file():
            raise FileNotFoundError(database_path)
    borrowed = connection
    window = borrowed if _memory is None else None
    if _memory is not None:
        borrowed = connection = _memory
    elif borrowed is not None:
        connection = borrowed.acquire(database_path, write=False)
    if connection is None:
        borrowed = None
        connection = sqlite3.connect(database_path.resolve().as_uri()+"?mode=ro", uri=True, isolation_level=None)
    quota = _INTEGER_BITS.set(0)
    succeeded = False
    try:
        pending_proofs = None
        proof_key = proof_base = proof_tail = None
        pending_guards = _GuardImages() if _images is not None else None
        raw_guard_images = {}
        if _memory is None and borrowed is not None and (status.st_dev, status.st_ino) != borrowed._identity:
            raise RuntimeError('SQLite file changed during restore')
        connection.execute("BEGIN")
        tables = _metadata(connection, accept_empty=_accept_empty)
        if not tables:
            succeeded = True
            return None
        if keys is not None or not learned:
            from d0_sqlite_selection import select
            options = {'guard_image_bytes': _GUARD_IMAGE_BYTES} if pending_guards is not None else {}
            objects, selected_entries, selected_bindings, _max_selected_bytes = select(
                connection, keys, learned, tables=tables, max_bytes=_max_selected_bytes, **options)
            if _accept_empty and not any(selected_bindings.values()):
                succeeded = True
                return None
        else:
            selected_entries = selected_bindings = None
            objects = {owner: checked_object(owner, kind, digest, data)
                       for owner, kind, digest, data in
                       connection.execute(f"SELECT {object_columns()} FROM d0_objects")}

        def bindings(table):
            if selected_bindings is not None:
                return selected_bindings.get(table, ())
            return connection.execute(f'SELECT key,value FROM {table}')

        pool, matrices, supports, cycles, prepared = d0.Pool(), {}, {}, {}, {}

        def require(identifier, kind):
            if identifier not in objects or objects[identifier][0] != kind:
                raise ValueError("invalid D0 object reference")
            return identifier

        for identifier, (kind, data) in objects.items():
            if kind == 1:
                matrix = matrices[identifier] = pool._matrix_from_blob(data)
                if matrix.is_identity and hasattr(pool, "_identities"):
                    pool._identities[matrix.size] = matrix
            elif kind == 2:
                columns = binary.support_unpack(data)
                support = pool._supports.get(columns)
                if support is None:
                    support = pool._supports[columns] = d0.Support(pool, columns, len(pool._supports))
                supports[identifier] = support

        numeric_supports = {}
        for identifier, (kind, data) in objects.items():
            if kind not in (3, 4):
                continue
            reader = binary.Reader(data)
            if kind == 4:
                owner, count = require(reader.u(), 2), reader.count()
                states = tuple(reader.n() for _ in range(count))
                if (not states or len(set(states)) != count or min(states) != states[0] or
                        any(mask.bit_length() > supports[owner].width for mask in states)):
                    raise ValueError("invalid D0 cycle")
                cycles[identifier] = owner, d0._Cycle(states)
            else:
                width = reader.u()
                count = reader.count(trailer=2, maximum=width)
                active = tuple(reader.u() for _ in range(count))
                mid, sid = require(reader.u(), 1), require(reader.u(), 2)
                matrix, support = matrices[mid], supports[sid]
                if (matrix.size != count or support.width != width or
                        active != tuple(sorted(set(active))) or any(i >= width for i in active)):
                    raise ValueError("invalid D0 prepared dimensions")
                numeric = numeric_supports.get(mid)
                if numeric is None:
                    columns = d0._column_masks(matrix)
                    used = 0
                    for j, column in enumerate(columns):
                        if column:
                            used |= column | 1 << j
                    numeric = numeric_supports[mid] = columns, used.bit_count()
                columns, used = numeric
                if count == width:
                    actual = columns
                else:
                    actual = [0]*width
                    bits = tuple(1 << i for i in active)
                    for original, column in zip(active, columns):
                        expanded = 0
                        while column:
                            low = column & -column
                            expanded |= bits[low.bit_length()-1]
                            column ^= low
                        actual[original] = expanded
                    actual = tuple(actual)
                if actual != support.columns or used != count:
                    raise ValueError("inconsistent D0 prepared support")
                prepared[identifier] = width, active, mid, sid
            reader.end()
        numeric_supports.clear()

        node_records, square_records, coefficient_records, guard_records = {}, {}, {}, {}
        word_records, child_records, event_records, observation_records = {}, {}, {}, {}
        finite_records, finite_delta_records, reduction_records = {}, {}, {}
        resource_records, resource_power_records, extension_records, activity_records = {}, {}, {}, {}
        generic_records, small_power_records = {}, {}
        entry_rows = selected_entries
        if entry_rows is None:
            query = "SELECT owner,slot,key,value FROM d0_entries"
            if any(kind > 17 for kind, _ in objects.values()):
                query += " WHERE owner NOT IN (SELECT id FROM d0_objects WHERE kind>17)"
            entry_rows = connection.execute(query)

        def restore_tree(value):
            # Selection marks the tree descriptors it already decoded.
            # They still pass the same owner, reference and content checks.
            return value.value if type(value) is _SelectedTree else binary.tree_unpack(_blob(value))

        for owner, slot, key, value in entry_rows:
            if owner in objects and objects[owner][0] > 17:
                continue
            if slot == 141:
                if owner not in matrices or not 4 <= matrices[owner].size <= 16 or _blob(key):
                    raise ValueError('invalid small-power owner/key')
                small_power_records[owner] = restore_tree(value)
                continue
            if slot == 140:
                if owner not in objects or objects[owner][0] not in (5, 6) or _blob(key):
                    raise ValueError('invalid generic L0 owner/key')
                generic_records[owner] = binary.tree_unpack(_blob(value))
                continue
            if owner in objects and objects[owner][0] == 17:
                if slot != 112 or _blob(key):
                    raise ValueError('invalid D0 activity entry')
                activity_records[owner] = binary.tree_unpack(_blob(value))
                continue
            if owner in objects and objects[owner][0] == 16:
                if slot not in (110, 111, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129):
                    raise ValueError('invalid extension plan entry')
                extension_records.setdefault(owner, {}).setdefault(slot, {})[binary.tree_unpack(_blob(key))] = restore_tree(value)
                continue
            if owner in objects and objects[owner][0] == 14:
                if slot not in (101, 103, 104, 105):
                    raise ValueError("invalid resource plan entry")
                if slot in (104, 105):
                    if _blob(key):
                        raise ValueError("invalid zero-potential tail key")
                    resource_records.setdefault(owner, {})[slot] = restore_tree(value)
                    continue
                decoded = restore_tree(value) if slot == 101 else _read_uint(value)
                resource_records.setdefault(owner, {}).setdefault(slot, {})[binary.tree_unpack(_blob(key))] = decoded
                continue
            if owner in objects and objects[owner][0] == 15:
                if slot != 102:
                    raise ValueError("invalid resource operator entry")
                resource_power_records.setdefault(owner, {})[_read_uint(key)] = _read_uint(value)
                continue
            if owner in objects and objects[owner][0] == 13:
                if slot != 100:
                    raise ValueError("invalid reduction owner entry")
                reduction_records.setdefault(owner, {})[binary.tree_unpack(_blob(key))] = restore_tree(value)
                continue
            if owner in objects and objects[owner][0] == 11:
                if slot not in (95, 96, 97, 98):
                    raise ValueError("invalid finite delta owner entry")
                decoded_key = (_read_natural(key) if slot in (95, 96, 98)
                               else binary.tree_unpack(_blob(key)))
                decoded_value = (_read_uint(value) if slot == 96 else
                                 _read_natural(value) if slot == 98 else
                                 binary.tree_unpack(_blob(value)))
                finite_delta_records.setdefault(owner, {}).setdefault(slot, {})[decoded_key] = decoded_value
                continue
            if owner in objects and objects[owner][0] == 12:
                raise ValueError("projected operators have no entries")
            if owner in objects and objects[owner][0] == 10:
                if slot not in (85, 86, 87, 88, 89, 91, 94):
                    raise ValueError("invalid finite D0 owner entry")
                decoded_key = (_read_natural(key) if slot in (85, 87, 88, 91)
                               else binary.tree_unpack(_blob(key)))
                finite_records.setdefault(owner, {}).setdefault(slot, {})[decoded_key] = restore_tree(value)
                continue
            if owner in objects and objects[owner][0] == 9:
                if slot == 83:
                    event_records.setdefault(owner, {})[_read_natural(key)] = binary.tree_unpack(_blob(value))
                elif slot == 84:
                    observation_records.setdefault(owner, {})[binary.tree_unpack(_blob(key))] = binary.tree_unpack(_blob(value))
                else:
                    raise ValueError("invalid nonrenewable owner entry")
                continue
            if owner in objects and objects[owner][0] == 5:
                if slot != 80 or key or owner in guard_records:
                    raise ValueError("invalid guarded owner entry")
                guard_records[owner] = restore_tree(value)
                if type(value) is _SelectedTree and value.image is not None:
                    raw_guard_images[owner] = value.image
                continue
            if owner in objects and objects[owner][0] in (6, 7, 8):
                kind = objects[owner][0]
                if key or (kind, slot) not in ((6, 81), (8, 82)):
                    raise ValueError("invalid component owner entry")
                if slot == 81:
                    word_records[owner] = require(_read_uint(value), 3)
                else:
                    child_records[owner] = restore_tree(value)
                continue
            if owner in objects and objects[owner][0] > 4:
                continue  # Other caches may share the object/entry tables.
            require(owner, 2 if slot in (5, 6) else 1)
            key = _blob(key)
            matrix = matrices.get(owner)
            if slot == 90:
                from d0_hot import validate_transient
                record = restore_tree(value)
                if key or not isinstance(record, tuple) or len(record) != 5 or record[0] != 1:
                    raise ValueError("invalid D0 transient record")
                _, length, indices, mid, rows = record
                descriptor = (length, indices,
                              None if mid is None else matrices[require(mid, 1)], rows)
                validate_transient(matrix, descriptor)
                matrix.transient = descriptor
                if descriptor[2] is not None and descriptor[2].size >= 17:
                    descriptor[2]._prepare_permutation()
                continue
            value = _blob(value)
            if slot == 99:
                from d0_hot import validate_scatter
                if key:
                    raise ValueError("invalid D0 scatter key")
                matrix.scatter = validate_scatter(matrix, binary.tree_unpack(value))
                continue
            if slot == 64:
                mask, reached = _read_natural(key), _read_natural(value)
                if mask.bit_length() > matrix.size or reached.bit_length() > matrix.size or mask & ~reached:
                    raise ValueError("invalid native D0 reach plan")
                pool._native_reaches[matrix.identity, mask] = reached
                continue
            if slot == 65:
                mask, reader = _read_natural(key), binary.Reader(value)
                count = reader.count(trailer=1, maximum=matrix.size)
                indices = tuple(reader.u() for _ in range(count))
                result = matrices[require(reader.u(), 1)]
                reader.end()
                expected = tuple(i for i in range(matrix.size) if any(
                    matrix.array[i, j] for j in range(matrix.size) if mask & (1 << j)))
                if (indices != tuple(sorted(set(indices))) or any(i >= matrix.size for i in indices) or
                        mask.bit_length() > matrix.size or indices != expected or result.size != len(indices)):
                    raise ValueError("invalid native D0 projection")
                if any(int(result.array[i, j]) != int(matrix.array[a, b])
                       for i, a in enumerate(indices) for j, b in enumerate(indices)):
                    raise ValueError("inconsistent native D0 projection")
                pool._native_plans[matrix.identity, mask] = indices, result
                continue
            if slot in (1, 2, 7, 8):
                result = matrices[require(_read_uint(value), 1)]
                if slot == 8:
                    if key or result.size != len(matrix.live):
                        raise ValueError("invalid D0 live kernel")
                    indices = matrix.live
                    if any(int(result.array[i, j]) != int(matrix.array[a, b])
                           for i, a in enumerate(indices) for j, b in enumerate(indices)):
                        raise ValueError("inconsistent D0 live kernel")
                    matrix.live_kernel = result
                    if result.size >= 17:
                        result._prepare_permutation()
                else:
                    if result.size != matrix.size:
                        raise ValueError("invalid D0 matrix result shape")
                    if slot == 1:
                        steps = _read_natural(key)
                        if (steps == 0 and not result.is_identity or
                                steps == 1 and result is not matrix):
                            raise ValueError("invalid D0 base power")
                        if steps != 1:
                            if not matrix.powers:
                                matrix.powers = {1: matrix}
                            matrix.powers[steps] = result
                    elif slot == 2:
                        square_records.setdefault(owner, {})[_read_uint(key)] = result
                    else:
                        right = matrices[require(_read_uint(key), 1)]
                        if right.size != matrix.size:
                            raise ValueError("invalid D0 product shape")
                        pool._products[matrix.identity, right.identity] = result
            elif slot == 3:
                steps = _read_natural(key)
                role, values = _read_coefficients(value, matrix.size)
                if not matrix.coefficients:
                    matrix.coefficients = {}
                if role == 0:
                    if len(values) != 1 or values[0] is None or values[0] < 0:
                        raise ValueError("invalid D0 scalar coefficient")
                    if matrix.size == 1 or matrix.rank_factor is not None:
                        matrix.coefficients[steps] = values[0]
                    elif matrix.diagonal and steps:
                        matrix.coefficients[steps] = _RankDiagonalFactors.from_scalar(matrix, values[0])
                    else:
                        raise ValueError("invalid D0 scalar coefficient")
                elif role == 1:
                    if (not matrix.diagonal or len(values) != matrix.size or
                            any(v is not None and v < 0 for v in values)):
                        raise ValueError("invalid D0 diagonal coefficients")
                    if matrix.size == 1:
                        if values[0] is not None:
                            matrix.coefficients[steps] = values[0]
                    else:
                        matrix.coefficients[steps] = list(values)
                elif role in (2, 3):
                    if matrix.size != role or len(values) != role or None in values:
                        raise ValueError("invalid D0 polynomial coefficients")
                    if matrix.diagonal:
                        factors = [values[0]*int(matrix.array[i, i])+values[1] if role == 2 else
                                   values[0]+values[1]*int(matrix.array[i, i])+
                                   values[2]*int(matrix.array[i, i])**2 for i in range(role)]
                        if any(factor < 0 for factor in factors):
                            raise ValueError("negative D0 diagonal factor")
                        matrix.coefficients[steps] = factors
                    elif matrix.rank_factor is not None:
                        if steps:
                            if values[0]:
                                raise ValueError("invalid D0 rank-one polynomial constant")
                            factor = values[1]+values[2]*matrix.rank_factor
                            if factor < 0:
                                raise ValueError("negative D0 rank-one factor")
                            matrix.coefficients[steps] = factor
                    else:
                        matrix.coefficients[steps] = values
                else:
                    raise ValueError("unknown D0 coefficient role")
            elif slot == 4:
                reader = binary.Reader(value)
                values = binary.read_vector(reader, matrix.size)
                reader.end()
                if matrix.size not in (2, 3) or len(values) != matrix.size or None in values:
                    raise ValueError("invalid D0 coefficient square")
                coefficient_records.setdefault(owner, {})[_read_uint(key)] = values
            elif slot == 5:
                support = supports[owner]
                mask, reader = _read_natural(key), binary.Reader(value)
                successor, distance = reader.n(), reader.u()
                cid, phase = require(reader.u(), 4), reader.u()
                reader.end()
                cycle_owner, cycle = cycles[cid]
                if (cycle_owner != owner or phase >= len(cycle.states) or
                        mask.bit_length() > support.width or successor.bit_length() > support.width):
                    raise ValueError("invalid D0 node")
                node_records.setdefault(owner, {})[mask] = successor, distance, cycle, phase
            elif slot == 6:
                support = supports[owner]
                reader = binary.Reader(key)
                variable, mask = reader.u(), reader.n()
                reader.end()
                reader = binary.Reader(value)
                flag = reader.u()
                if flag not in (0, 1):
                    raise ValueError("invalid D0 first-zero flag")
                steps = reader.n() if flag else None
                reader.end()
                if variable >= support.width or mask.bit_length() > support.width:
                    raise ValueError("invalid D0 first-zero coordinates")
                if ((steps == 0) != (not bool(mask & (1 << variable))) or
                        steps is not None and steps.bit_length() > support.width):
                    raise ValueError("invalid D0 first-zero time")
                support.zeros[mask, variable] = steps
            elif slot == 32:
                mask, reader = _read_natural(key), binary.Reader(value)
                count = reader.count(trailer=1, maximum=matrix.size)
                indices = tuple(reader.u() for _ in range(count))
                result = matrices[require(reader.u(), 1)]
                reader.end()
                if (indices != tuple(sorted(set(indices))) or any(i >= matrix.size for i in indices) or
                        mask.bit_length() > matrix.size or result.size != count):
                    raise ValueError("invalid D0 projection")
                selected = sum(1 << i for i in indices)
                if mask & ~selected:
                    raise ValueError("invalid D0 projection")
                if any(int(result.array[i, j]) != int(matrix.array[a, b])
                       for i, a in enumerate(indices) for j, b in enumerate(indices)):
                    raise ValueError("inconsistent D0 projection matrix")
                if any(matrix.array[i, j] and not selected & (1 << i)
                       for j in indices for i in range(matrix.size)):
                    raise ValueError("D0 projection is not closed")
                if not matrix.projections:
                    matrix.projections = {}
                matrix.projections[mask] = indices, result
            else:
                raise ValueError("unknown D0 cache slot")

        for records, target in ((square_records, "squares"),
                                 (coefficient_records, "coefficient_squares")):
            for owner, items in records.items():
                if sorted(items) != list(range(len(items))):
                    raise ValueError("incomplete D0 binary ladder")
                values = [items[i] for i in range(len(items))]
                matrix = matrices[owner]
                if target == "squares" and values[0] is not matrix:
                    raise ValueError("invalid D0 square base")
                if target == "coefficient_squares" and values[0] != ((1, 0) if matrix.size == 2 else (0, 1, 0)):
                    raise ValueError("invalid D0 polynomial square base")
                setattr(matrix, target, values)

        if coefficient_records:
            from d0_small_power import restore_legacy_ladders
            restore_legacy_ladders(pool, ((matrices[owner], matrices[owner].coefficient_squares)
                                          for owner in coefficient_records))

        if small_power_records:
            from d0_small_power import restore, share
            pool._small_powers = {}
            for owner, record in small_power_records.items():
                matrix = matrices[owner]
                pool._small_powers[matrix.identity] = restore(
                    matrix, lambda identifier: matrices[require(identifier, 1)], record)
                share(pool._small_powers[matrix.identity])

        del entry_rows, selected_entries
        for owner, records in node_records.items():
            support = supports[owner]
            for mask, (successor, distance, cycle, phase) in records.items():
                expected, remaining = 0, mask
                while remaining:
                    low = remaining & -remaining
                    expected |= support.columns[low.bit_length()-1]
                    remaining -= low
                if successor != expected:
                    raise ValueError("D0 successor differs from support")
                if successor not in records:
                    raise ValueError("incomplete D0 successor graph")
                following = records[successor]
                if distance:
                    if following[1:] != (distance-1, cycle, phase):
                        raise ValueError("inconsistent D0 tail")
                elif (mask != cycle.states[phase] or successor != cycle.states[(phase+1) % len(cycle.states)] or
                      following[1:] != (0, cycle, (phase+1) % len(cycle.states))):
                    raise ValueError("inconsistent D0 cycle phase")
            for mask, (successor, distance, cycle, phase) in records.items():
                if not distance:
                    support.nodes[mask] = d0._CycleNode(successor, cycle, phase)
            # Walk each new chain once; every node in it shares one segment.
            for start in records:
                if start in support.nodes:
                    continue
                path, cursor = [], start
                while cursor not in support.nodes:
                    path.append(cursor)
                    cursor = records[cursor][0]
                segment, join = tuple(path), support.nodes[cursor]
                for offset in reversed(range(len(path))):
                    mask = path[offset]
                    successor, distance, cycle, phase = records[mask]
                    support.nodes[mask] = d0._Node(successor, distance, cycle, phase, segment, offset, join)

        # A structural NEVER and an initial zero need no node. Other writers
        # fill every positive suffix; its local recurrence certifies dates
        # without walking or rebuilding any trajectory.
        for support in pool._supports.values():
            for (mask, variable), steps in support.zeros.items():
                bit = 1 << variable
                if not mask & bit:
                    if steps != 0:
                        raise ValueError("invalid initial D0 first zero")
                    continue
                if steps is None and support.columns[variable] & bit:
                    continue
                node = support.nodes.get(mask)
                if node is None:
                    raise ValueError("D0 first zero lacks a support node")
                successor = node.successor
                if not successor & bit:
                    if steps != 1:
                        raise ValueError("inconsistent immediate D0 first zero")
                else:
                    key = successor, variable
                    if key not in support.zeros:
                        raise ValueError("incomplete D0 first-zero suffix")
                    following = support.zeros[key]
                    if ((steps is None) != (following is None) or
                            steps is not None and steps != following+1):
                        raise ValueError("inconsistent D0 first-zero time")

        prepared_objects = {}
        for identifier, (width, active, mid, sid) in prepared.items():
            kernel, support = matrices[mid], supports[sid]
            token = width, active, kernel.identity, support.identity
            prepared_objects[identifier] = pool._prepared.setdefault(
                token, d0.D0(pool, kernel, support, width, active))
        row_atoms = {}
        for owner, (kind, data) in objects.items():
            if kind != 5:
                continue
            from d0_guarded import Flow
            identity = data.value
            if owner not in guard_records:
                if learned:
                    raise ValueError("missing guarded snapshot")
                guard_records[owner] = (1, None, *((),)*9)
            image = raw_guard_images.get(owner)
            image_tables = [] if image is not None else None
            flow = Flow.restore(pool, identity, guard_records[owner],
                                lambda mid: matrices[require(mid, 1)], row_atoms=row_atoms,
                                image_tables=image_tables, _checked_identity=True)
            flow.identity = len(pool._guard_flows)
            pool._retain_flow(flow)
            objects[owner] = kind, flow
            if image is not None:
                blob, bounds = image
                snapshot = guard_records[owner]
                ids = {state[5] for state in snapshot[4] if state[5] is not None}
                ids.update(product[2] for product in snapshot[9])
                refs = {matrices[mid]: mid for mid in ids}
                if len(refs) == len(ids):
                    pending_guards.put(flow, owner, blob, refs, bounds, tuple(image_tables))
        for key, identifier in bindings('d0_programs'):
            require(identifier, 3)
            pid, limits = _read_program_key(key)
            width, active, mid, sid = prepared[identifier]
            if limits.max_variables is not None and width > limits.max_variables:
                raise ValueError("D0 program exceeds its variable limit")
            pool._programs[pid, limits] = d0.D0(pool, matrices[mid], supports[sid], width, active, pid)
        if 'd0_guard_programs' in tables:
            from d0_guarded import GuardedD0
            for key, identifier in bindings('d0_guard_programs'):
                require(identifier, 5)
                pid, limits = _read_program_key(key)
                flow = objects[identifier][1]
                if (pid, limits) in pool._programs or (limits.max_variables is not None and flow.width > limits.max_variables):
                    raise ValueError("invalid guarded PID binding")
                pool._programs[pid, limits] = GuardedD0(pool, flow, pid)
        has_components = 'l0_programs' in tables
        if has_components or any(kind in (5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17) for kind, _ in objects.values()):
            from components import (Analysis, Part, _ChainWord, remember_child_body,
                                    remember_word, remember_recipe, restore_spine_views,
                                    validate_child_link)
            from d0_guarded import GuardedD0
            words, recipes = {}, {}
            for owner, (kind, data) in objects.items():
                if kind == 5:
                    flow = data
                    words[owner] = remember_word(pool, 5, flow.width, flow.program,
                                                  GuardedD0(pool, flow))
                elif kind in (6, 8):
                    identity = restore_tree(data)
                    if (not isinstance(identity, tuple) or len(identity) != 3 or
                            identity[0] != 1):
                        raise ValueError("invalid component word identity")
                    word = remember_word(pool, kind, identity[1], identity[2])
                    if owner in word_records:
                        target = prepared_objects[word_records[owner]]
                        if word.family != "D0" or word.width != target.width:
                            raise ValueError("invalid prepared component link")
                        word.prepared = target
                    words[owner] = word
            for owner, (kind, data) in objects.items():
                if kind != 7:
                    continue
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 3 or
                        identity[0] != 1 or not isinstance(identity[2], tuple)):
                    raise ValueError("invalid component recipe")
                parts = []
                for wid, mapping in identity[2]:
                    if wid not in words:
                        raise ValueError("missing component word")
                    parts.append(Part(words[wid], mapping))
                recipes[owner] = remember_recipe(pool, identity[1], tuple(parts))
            validated_children = {}
            for owner, snapshot in child_records.items():
                if (not isinstance(snapshot, tuple) or len(snapshot) != 2 or
                        snapshot[0] != 1 or not isinstance(snapshot[1], tuple)):
                    raise ValueError("invalid child snapshot")
                seen = set()
                for index, rid, mapping in snapshot[1]:
                    if index in seen or rid not in recipes:
                        raise ValueError("invalid child recipe reference")
                    seen.add(index)
                    word, recipe = words[owner], recipes[rid]
                    body = token = None
                    if not isinstance(word, _ChainWord) and type(index) is int and 0 <= index < len(word.call_spans):
                        start, end = word.call_spans[index]
                        if end-start <= 1024:
                            body = word.program[start+1:end-1]
                            token = word.width, body, recipe, mapping
                    checked = validated_children.get(token)
                    if checked is None:
                        checked = validate_child_link(word, index, recipe, mapping, compact=True)
                        remember_child_body(word, index, recipe, checked, body=body)
                        if token is not None and len(validated_children) < 256:
                            validated_children[token] = checked
                    pool._child_plans[word, index] = recipe, checked
            restore_spine_views(pool, words, recipes)
            for owner, (kind, data) in objects.items():
                if kind != 9:
                    continue
                from nonrenewable import restore_plan
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 4 or
                        identity[0] != 1):
                    raise ValueError("invalid nonrenewable plan identity")
                _, wid, rid, mapping = identity
                require(wid, 6)
                if rid is not None:
                    require(rid, 7)
                restore_plan(pool, words[wid], None if rid is None else recipes[rid],
                             mapping, event_records.get(owner, {}),
                             observation_records.get(owner, {}))
            for owner, (kind, data) in objects.items():
                if kind != 10:
                    continue
                from finite_d0 import restore_plan
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 5 or
                        identity[0] != 1):
                    raise ValueError("invalid finite D0 plan identity")
                _, wid, rid, mapping, finite = identity
                if wid not in words or words[wid].family != 'D0':
                    raise ValueError("invalid finite D0 source word")
                if rid is not None:
                    require(rid, 7)
                records = finite_records.get(owner, {})
                prefixes = {}
                for mask, record in records.get(88, {}).items():
                    if not isinstance(record, tuple) or len(record) != 3:
                        raise ValueError("invalid finite D0 prefix")
                    steps, terminal, mid = record
                    prefixes[mask] = steps, terminal, matrices[require(mid, 1)]
                plan = restore_plan(pool, words[wid], None if rid is None else recipes[rid],
                                    mapping, finite, records.get(85, {}), records.get(86, {}),
                                    records.get(87, {}), prefixes, records.get(89, {}))
                if records.get(91):
                    from d0_hot import validate_fusion
                    for mask, record in records[91].items():
                        if record is None:
                            certificate = None
                        else:
                            if (not isinstance(record, tuple) or len(record) != 3 or
                                    record[0] != 1 or not isinstance(record[1], tuple)):
                                raise ValueError("invalid D0 fusion record")
                            blocks = []
                            for block in record[1]:
                                if not isinstance(block, tuple) or len(block) != 4:
                                    raise ValueError("invalid D0 fusion block")
                                part, local, active, mid = block
                                blocks.append((part, local, active, matrices[require(mid, 1)]))
                            certificate = tuple(blocks), record[2]
                        certificate = validate_fusion(plan, mask, certificate)
                        plan.fusions[mask] = certificate
                for key, steps in records.get(94, {}).items():
                    if (not isinstance(key, tuple) or len(key) != 2 or
                            any(type(v) is not int or v < 0 for v in key) or
                            key[0].bit_length() > plan.width or key[1] >= plan.width or
                            steps is not None and (type(steps) is not int or steps < 0) or
                            ((steps == 0) != (not bool(key[0] & (1 << key[1]))))):
                        raise ValueError("invalid finite D0 first zero")
                    plan.zeros[key] = steps
            projected = {}
            for owner, (kind, data) in objects.items():
                if kind != 12:
                    continue
                from finite_delta import get_operator
                identity = binary.tree_unpack(data)
                if (not isinstance(identity, tuple) or len(identity) != 3 or
                        identity[0] != 1):
                    raise ValueError("invalid projected operator identity")
                projected[owner] = get_operator(pool, identity[1], identity[2])
            for owner, (kind, data) in objects.items():
                if kind != 11:
                    continue
                from finite_delta import restore_plan
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 5 or
                        identity[0] != 1):
                    raise ValueError("invalid finite delta plan identity")
                _, wid, rid, mapping, finite = identity
                require(wid, 6)
                if rid is not None:
                    require(rid, 7)
                records = finite_delta_records.get(owner, {})
                projections = {mask: projected[require(oid, 12)]
                               for mask, oid in records.get(96, {}).items()}
                restore_plan(pool, words[wid], None if rid is None else recipes[rid],
                             mapping, finite, records.get(95, {}), records.get(97, {}),
                             projections, records.get(98, {}))
            for owner, (kind, data) in objects.items():
                if kind != 13:
                    continue
                from reductions import restore_plan
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 4 or
                        identity[0] != 1):
                    raise ValueError("invalid reduction plan identity")
                _, wid, dead, pairs = identity
                require(wid, 6)
                restore_plan(words[wid], dead, pairs, reduction_records.get(owner, {}), recipes)
            resource_operators = {}
            for owner, (kind, data) in objects.items():
                if kind != 15:
                    continue
                from resources import get_operator
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 3 or identity[0] != 1):
                    raise ValueError("invalid resource operator identity")
                _, mid, rows = identity
                resource_operators[owner] = get_operator(pool, matrices[require(mid, 1)], rows)
            for owner, powers in resource_power_records.items():
                operator = resource_operators[owner]
                if powers and max(powers) != len(powers):
                    raise ValueError("incomplete resource power chain")
                if powers and not operator.squares:
                    operator.squares = {}
                previous = operator
                for bit, other in sorted(powers.items()):
                    if bit < 1:
                        raise ValueError("invalid resource power index")
                    square = resource_operators[require(other, 15)]
                    if (square.m.size != operator.m.size or len(square.b) != len(operator.b)):
                        raise ValueError("incompatible resource power dimensions")
                    if previous.after(previous) is not square:
                        raise ValueError("resource square differs from exact composition")
                    operator.squares[bit] = square
                    previous = square
            for owner, (kind, data) in objects.items():
                if kind != 14:
                    continue
                from resources import restore_plan
                identity = restore_tree(data)
                if (not isinstance(identity, tuple) or len(identity) != 4 or identity[0] != 1):
                    raise ValueError("invalid resource plan identity")
                _, wid, reserves, weights = identity
                require(wid, 6)
                records, edges = resource_records.get(owner, {}), {}
                for key, value in records.get(101, {}).items():
                    if (not isinstance(value, tuple) or len(value) != 4 or value[0] != 1 or
                            type(value[2]) is not int or value[2] < 0):
                        raise ValueError("invalid resource edge record")
                    _, following, barrier, oid = value
                    edges[key] = following, None if not barrier else barrier-1, resource_operators[require(oid, 15)]
                blocks = {key: resource_operators[require(oid, 15)]
                          for key, oid in records.get(103, {}).items()}
                plan = restore_plan(words[wid], reserves, weights, edges, blocks)
                for slot in (104, 105):
                    if slot in records:
                        _restore_resource_tail(plan, records[slot], recipes, slot)
            for owner, (kind, data) in objects.items():
                if kind == 16:
                    from extensions import restore_identity, restore_pair_records
                    record = restore_tree(data)
                    if not isinstance(record, tuple) or len(record) != 4 or record[0] != 1:
                        raise ValueError('invalid extension identity')
                    _, wid, tag, certificate = record
                    require(wid, 6)
                    plan = restore_identity(words[wid], tag, certificate, recipes)
                    if tag == 2:
                        restore_pair_records(plan, extension_records.get(owner, {}), resource_operators)
                    elif tag == 3:
                        from finite_returns import restore_records
                        restore_records(plan, extension_records.get(owner, {}), resource_operators)
                    elif extension_records.get(owner):
                        raise ValueError('unexpected extension cache records')
                elif kind == 17:
                    from d0_activity import ActivityQueries
                    record = restore_tree(data)
                    if not isinstance(record, tuple) or len(record) != 2 or record[0] != 1 or owner not in activity_records:
                        raise ValueError('invalid activity identity')
                    _, wid = record
                    if wid not in words or words[wid].family != 'D0':
                        raise ValueError('activity requires an original D0 Word')
                    if not hasattr(pool, '_activities'):
                        pool._activities = {}
                    pool._activities[words[wid]] = ActivityQueries.restore(words[wid], activity_records[owner])
            if has_components:
                for key, owner in bindings('l0_programs'):
                    if owner not in recipes:
                        raise ValueError("missing component root recipe")
                    pid, limits = _read_program_key(key)
                    recipe = recipes[owner]
                    deltas = sum(p.word.deltas for p in recipe.parts)
                    calls = sum(p.word.calls for p in recipe.parts)
                    depth = max((p.word.depth for p in recipe.parts), default=0)
                    if (limits.max_variables is not None and recipe.width > limits.max_variables or
                            limits.max_deltas is not None and deltas > limits.max_deltas or
                            limits.max_children is not None and calls > limits.max_children or
                            limits.max_depth is not None and depth > limits.max_depth):
                        raise ValueError("component recipe exceeds source limits")
                    pool._analyses[pid, limits] = Analysis(pool, recipe, pid, limits)
        if generic_records:
            from l0_generic import GenericPlan
            from l0_words import Ledger
            proof_blob = profile_blob = None
            reader_records = {}
            if 'l0_runtime' in tables:
                if keys is None:
                    records = connection.execute(
                        "SELECT key,value FROM l0_runtime WHERE key IN ('ledger','proofs') OR (key>=? AND key<?)",
                        (_READER_PREFIX, 'reader:v1;'))
                else:
                    runtime_keys = chain(('ledger', 'proofs'), (f'{_READER_PREFIX}{i}' for i in generic_records))
                    typed = "typeof(value)='blob'"
                    value = ('value' if _max_selected_bytes is None else
                             f'CASE WHEN {typed} AND length(value)<={_max_selected_bytes} THEN value END,{typed}')
                    records = _query_ids(connection, runtime_keys,
                                        f'SELECT key,{value} FROM l0_runtime WHERE key IN ({{}})')
                try:
                    if _max_selected_bytes is None:
                        reader_records = dict(records)
                    else:
                        from d0_sqlite_selection import SelectionLimit

                        for runtime_key, value, is_blob in records:
                            if not is_blob:
                                raise ValueError('expected a D0 cache BLOB')
                            if value is None:
                                raise SelectionLimit
                            _max_selected_bytes -= len(value)+len(runtime_key)+64
                            if _max_selected_bytes < 0:
                                raise SelectionLimit
                            reader_records[runtime_key] = value
                except BaseException as error:
                    # The traceback can retain a partial query beyond the connection's lifetime.
                    _sqlite_cleanup(records.close, error, 'SQLite runtime query close failed')
                    raise
                if 'ledger' in reader_records:
                    profile_blob = _blob(reader_records.pop('ledger'))
                if 'proofs' in reader_records:
                    proof_blob = _blob(reader_records.pop('proofs'))
            identity = None if status is None else (status.st_dev, status.st_ino)
            proof_key = identity, profile_blob, proof_blob
            if _proof_cache is not None and _proof_cache.key == proof_key:
                proof_key, proof_base, proof_tail = _proof_cache.key, _proof_cache.base, _proof_cache.tail
                ledger = Ledger.from_base(proof_base)
            else:
                profile = (1, 65536, 8 << 20) if profile_blob is None else binary.tree_unpack(profile_blob)
                if (not isinstance(profile, tuple) or len(profile) != 3 or profile[0] != 1 or
                        any(type(v) is not int or v < 0 for v in profile[1:])):
                    raise ValueError('invalid generic L0 ledger')
                order = bounds = None
                if (_images is not None and _proof_cache is not None and proof_blob is not None and
                        _PROOF_IMAGE_MIN <= len(proof_blob) <= _PROOF_IMAGE_BLOB_BYTES):
                    from l0_proof_tail import read
                    snapshot, bounds = read(proof_blob)
                    order = [] if bounds else None
                else:
                    snapshot = None if proof_blob is None else binary.tree_unpack(proof_blob)
                if proof_blob is not None and snapshot is None:
                    raise ValueError('invalid shared L0 proof cache')
                if _proof_cache is None:
                    ledger = Ledger(profile[1], profile[2])
                    if snapshot is not None:
                        ledger.restore_snapshot(snapshot)
                else:
                    previous = (_proof_cache.base if identity is not None and _proof_cache.key is not None and
                                _proof_cache.key[0] == identity else None)
                    proof_base = Ledger.validate_base(profile[1], profile[2], snapshot, previous, order=order)
                    if order:
                        from l0_proof_tail import AppendImage
                        proof_tail = AppendImage(order[0], bounds)
                    pending_proofs = proof_key, proof_base, proof_tail
                    ledger = Ledger.from_base(proof_base)
            pool._l0_ledger = ledger
            pool._checkpoint_runtime = profile_blob is not None and proof_blob is not None
            pool._l0_generic = {}
            for owner, snapshot in generic_records.items():
                word = words.get(owner)
                if word is None or word.calls:
                    raise ValueError('missing generic L0 word')
                reader_key = f'{_READER_PREFIX}{owner}'
                if reader_key in reader_records:
                    snapshot = _attach_l0_reader(snapshot, reader_records[reader_key])
                plan = GenericPlan.restore(word.program, word.width, snapshot, pool=pool, ledger=ledger)
                plan.bind_word(word)
                pool._l0_generic[word] = plan
        connection.commit()
        if _memory is not None:
            pool._checkpoint_database = _MEMORY_CACHE
        elif status is not None:
            identity = status.st_dev, status.st_ino
            if _database_identity(database_path) != identity:
                raise RuntimeError('SQLite file changed during restore')
            pool._path = database_path
            pool._checkpoint_database = identity
            if pending_guards is not None:
                _images.publish(identity, pending_guards)
                if proof_base is not None:
                    _images.reuse_proofs(*proof_key[1:], proof_base, proof_tail)
        if pending_proofs is not None:
            _proof_cache.key, _proof_cache.base, _proof_cache.tail = pending_proofs
        succeeded = True
        return pool
    except sqlite3.Error as error:
        if isinstance(error, sqlite3.OperationalError) and _sqlite_busy(error):
            if window is not None:
                window._record_busy(write=False)
            raise
        raise ValueError("invalid D0 SQLite cache") from error
    except (TypeError, IndexError, KeyError, OverflowError) as error:
        raise ValueError("malformed component SQLite cache") from error
    finally:
        _INTEGER_BITS.reset(quota)
        primary = None if succeeded else exc_info()[1]
        if borrowed is None:
            _sqlite_cleanup(connection.close, primary, 'SQLite connection close failed')
        else:
            try:
                if connection.in_transaction:
                    _rollback(connection, window, primary)
                if succeeded and window is not None:
                    window._clear_backoff(write=False)
            except (sqlite3.Error, OSError) as cleanup:
                if window is not None:
                    window._discard(connection)
                if primary is None:
                    primary = cleanup
                    raise
                if hasattr(primary, 'add_note'):
                    primary.add_note(f'SQLite read cleanup failed: {cleanup}')
            finally:
                if window is not None:
                    _sqlite_cleanup(window.release, primary, 'SQLite connection close failed', connection)


def recover_recent(memory, pid, recent, limits):
    """Hydrate the requested root, sharing a bounded closure with recent roots."""
    if not memory.present:
        return None
    if recent:
        from d0_sqlite_selection import SelectionLimit

        keys = [(root, limits) for root in dict.fromkeys((pid, *recent))]
        if len(keys) > 1:
            try:
                return load(None, programs=keys, _accept_empty=True, _memory=memory,
                            _max_selected_bytes=256 << 10)
            except SelectionLimit:
                pass
    return load_resident(None, (pid, limits), _memory=memory)


__all__ = ["SqliteWindow", "save", "load"]
