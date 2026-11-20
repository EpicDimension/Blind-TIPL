"""Read the SQLite dependency closure of a batch of program bindings."""

import d0_binary as binary
from d0_binary import Reader, natural, support_pack, tree_fields, tree_pack, tree_unpack


_BINDINGS = ('d0_programs', 'd0_guard_programs', 'l0_programs')
_STRUCTURE = (3, 5, 6, 7, 8)
_WORD_PLANS = (9, 10, 11, 13, 14, 16, 17)
_PLAN_KINDS = '(9,10,11,13,14,16,17)'
_PLAN_INDEX = 'd0_learned_owner_v1'
_OBJECT_TREES = (7, 9, 10, 11, 13, 14, 15, 16, 17)
_ENTRY_TREES = {80: 5, 82: 8, 88: 10, 90: 1, 91: 10, 100: 13, 101: 14, 104: 14,
                105: 14, 110: 16, 111: 16, 120: 16, 121: 16, 129: 16, 141: 1}
_ENTRY_LINK_INDEX = {88: 2, 90: 3, 100: 1, 101: 3, 104: 1, 105: 1, 110: 2, 120: 1, 121: 1}
_GUARD_IMAGE_MIN = 4096
_ADDITIVE_WORD_BYTES = 64 << 10
_OWNER_LENGTH = 'unicode(substr(data,7,1))'
# The version-one plan header is a tuple tag, its one-byte arity, integer 1,
# then a positive SQLite word ID. Index just the ID's canonical natural.
# NULL keeps invalid or future headers visible to the original scanner.
_OWNER_KEY = (
    "CASE WHEN substr(data,1,1)=x'03' AND unicode(substr(data,2,1)) BETWEEN 2 AND 127"
    f" AND substr(data,3,4)=x'01010101' AND {_OWNER_LENGTH} BETWEEN 1 AND 8"
    f" AND length(data)>=7+{_OWNER_LENGTH} AND substr(data,7+{_OWNER_LENGTH},1)>x'00'"
    f" AND ({_OWNER_LENGTH}<8 OR substr(data,15,1)<x'80')"
    f" THEN substr(data,7,1+{_OWNER_LENGTH}) END"
)


class _SelectedTree:
    __slots__ = ('value', 'image')

    def __init__(self, value, image=None):
        self.value = value
        self.image = image


def object_columns(max_bytes=None):
    """Keep foreign objects addressable without transferring their opaque blobs."""
    known = 'kind BETWEEN 1 AND 17'
    if max_bytes is None:
        return f'id,kind,CASE WHEN {known} THEN hash END,CASE WHEN {known} THEN data END'
    typed = "typeof(data)='blob'"
    fits = f'{typed} AND length(data)<={int(max_bytes)}'
    return (f"id,kind,CASE WHEN {known} AND typeof(hash)='blob' THEN hash END,"
            f'CASE WHEN {known} AND {fits} THEN data END,{typed}')


def _check_object_kind(identifier, kind):
    if type(identifier) is not int or identifier <= 0 or type(kind) is not int or kind <= 0:
        raise ValueError("invalid D0 cache object")


def checked_object(identifier, kind, digest, data):
    _check_object_kind(identifier, kind)
    if kind > 17:
        return kind, None
    if type(data) is not bytes:
        raise ValueError("expected a D0 cache BLOB")
    if type(digest) is not bytes or binary.fingerprint(data) != digest:
        raise ValueError("invalid D0 cache object hash")
    if kind == 5:
        from d0_guarded import checked_identity
        return kind, _SelectedTree(checked_identity(tree_unpack(data)))
    return kind, data


def _has_owner_index(connection):
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=? AND tbl_name='d0_objects'",
        (_PLAN_INDEX,)).fetchone() is not None


def prepare_plan_owner_index(connection):
    """Build the optional index in the caller's write transaction once it pays off."""
    if not _has_owner_index(connection) and connection.execute(
            f'SELECT 1 FROM d0_objects WHERE kind IN {_PLAN_KINDS} LIMIT 1 OFFSET 127').fetchone():
        connection.execute(f'CREATE INDEX IF NOT EXISTS {_PLAN_INDEX} ON d0_objects(({_OWNER_KEY}))'
                           f' WHERE kind IN {_PLAN_KINDS}')


def _query_ids(connection, ids, sql):
    ids = tuple(ids)
    for first in range(0, len(ids), 256):
        batch = ids[first:first+256]
        yield from connection.execute(sql.format(','.join('?' for _ in batch)), batch)


def _object_links(kind, data):
    reader = Reader(data)
    first = reader.u()
    if kind == 4:
        return (first,)
    for _ in range(reader.count(trailer=2, maximum=first)):
        reader.u()
    return reader.u(), reader.u()


def _tree_object_links(kind, record):
    if kind == 7:
        return tuple(part[0] for part in record[2])
    if kind in (9, 10, 11):
        return record[1:3]
    if kind == 16:
        _, word, family, proof = record
        return (word, proof[3]) if family == 1 else (word,)
    return (record[1],)


def _plan_owner(prefix):
    # Tree starts with the tuple, its version and the local Word ID.
    reader = Reader(prefix)
    if reader.u() != 3 or reader.u() < 2 or reader.u() != 1 or reader.n() != 1 or reader.u() != 1:
        raise ValueError('invalid selected D0 plan header')
    return reader.n()


def _entry_links(slot, key, value):
    if slot in (1, 2, 8, 81, 96, 102, 103):
        return (Reader(value).u(),)
    if slot == 7:
        return Reader(key).u(), Reader(value).u()
    if slot == 5:
        reader = Reader(value)
        reader.n()
        reader.u()
        return (reader.u(),)
    if slot in (32, 65):
        reader = Reader(value)
        for _ in range(reader.count(trailer=1)):
            reader.u()
        return (reader.u(),)
    return ()


def _tree_entry_links(slot, record):
    if slot == 80:
        return (*[state[5] for state in record[4]], *[product[2] for product in record[9]])
    if slot == 82:
        return tuple(child[1] for child in record[1])
    if slot == 91:
        return () if record is None else tuple(block[3] for block in record[1])
    if slot == 111:
        return (record,)
    if slot == 141:
        return record[2]  # Matrices of the small-power basis.
    return (record[_ENTRY_LINK_INDEX[slot]],)


def _additive_lane_ids(connection, kind, identity):
    # The optional prefetch uses the original Word to derive exact identities
    # for the independently saved lanes. The stored recipe stays disjoint.
    if type(identity) is not tuple or len(identity) != 3:
        return
    version, width, rows = identity
    if (version != 1 or type(rows) is not tuple or len(rows) < 2 or
            type(width) is not int or not 0 < width <= 6*len(rows)):
        return
    from components import _additive_lanes, _metadata

    if kind != 5:  # Guarded identities have already passed the same metadata check.
        rows = _metadata(rows, kind, width)[0]
    layout = _additive_lanes(rows, width)
    if layout is not None:
        for lane_kind, program, mapping in layout[0]:
            wire = tree_pack((1, len(mapping), program))
            for identifier, blob in connection.execute(
                    'SELECT id,data FROM d0_objects WHERE kind=? AND hash=?', (lane_kind, binary.fingerprint(wire))):
                if blob == wire:
                    yield identifier


class SelectionLimit(ValueError):
    """The optional recovery prefetch would exceed its raw row budget."""


def select(connection, keys, learned, *, tables=None, guard_image_bytes=0, max_bytes=None):
    """Return rows for the regular validator, with IDs local to the file."""
    if tables is None:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    bindings = {}
    for table in _BINDINGS:
        if table not in tables:
            continue
        if keys is None:
            bindings[table] = tuple(connection.execute(f'SELECT key,value FROM {table}'))
        else:
            bindings[table] = tuple(_query_ids(connection, keys, f'SELECT key,value FROM {table} WHERE key IN ({{}})'))
    pending = {identifier for rows in bindings.values() for _, identifier in rows}
    if keys is None:
        pending.update(identifier for identifier, in _query_ids(connection, _STRUCTURE,
                       'SELECT id FROM d0_objects WHERE kind IN ({})'))

    objects, entries = {}, []
    derived_lanes = set()
    reverse = None
    indexed = False
    projection, entry_data = object_columns(max_bytes), 'key,value'
    if max_bytes is not None:
        # Check individual sizes inside SQLite before copying a row to Python.
        bound = int(max_bytes)
        typed = "typeof(key)='blob' AND typeof(value)='blob'"
        fits = f'{typed} AND length(key)+length(value)<={bound}'
        # Only a BLOB omitted by the SQL projection exceeds the row budget.
        entry_data = f'CASE WHEN {fits} THEN key END,CASE WHEN {fits} THEN value END,{typed}'
    sql = f'SELECT owner,slot,{entry_data} FROM d0_entries WHERE owner IN ({{}})'
    if not learned:
        sql += ' AND slot IN (81,82)'
    while pending:
        batch, pending = pending, set()
        word_owners = []
        for object_row in _query_ids(connection, batch,
                 f'SELECT {projection} FROM d0_objects WHERE id IN ({{}})'):
            identifier, kind, digest, data = object_row[:4]
            if max_bytes is not None:
                _check_object_kind(identifier, kind)
                if kind > 17:
                    max_bytes -= 64
                else:
                    if not object_row[4]:
                        raise ValueError('expected a D0 cache BLOB')
                    if type(digest) is not bytes:
                        raise ValueError('invalid D0 cache object hash')
                    if data is None:
                        raise SelectionLimit
                    max_bytes -= len(data)+64
                if max_bytes < 0:
                    raise SelectionLimit
            stored = checked_object(identifier, kind, digest, data)
            if kind in _OBJECT_TREES:
                tree = tree_unpack(data)
                pending.update(_tree_object_links(kind, tree))
                stored = kind, _SelectedTree(tree)
            elif kind in (3, 4):
                pending.update(_object_links(kind, data))
            objects[identifier] = stored
            if learned and kind in (5, 6):
                word_owners.append(identifier)
                if identifier not in derived_lanes and len(data) <= _ADDITIVE_WORD_BYTES:
                    if kind == 5:
                        identity = objects[identifier][1].value
                    else:
                        identity = tree_unpack(data)
                        objects[identifier] = kind, _SelectedTree(identity)
                    for lane in _additive_lane_ids(connection, kind, identity):
                        derived_lanes.add(lane)
                        pending.add(lane)
        if word_owners:
            if reverse is None and not indexed:
                indexed = _has_owner_index(connection) and not connection.execute(
                    f'SELECT 1 FROM d0_objects WHERE kind IN {_PLAN_KINDS}'
                    f' AND ({_OWNER_KEY}) IS NULL LIMIT 1').fetchone()
                if not indexed:
                    reverse = {}
                    for target, blob in _query_ids(connection, _WORD_PLANS,
                              'SELECT id,substr(data,1,32) FROM d0_objects WHERE kind IN ({})'):
                        if type(blob) is not bytes:
                            raise ValueError('expected a D0 cache BLOB')
                        reverse.setdefault(_plan_owner(blob), []).append(target)
            if indexed:
                pending.update(target for target, in _query_ids(connection, map(natural, word_owners),
                    f'SELECT id FROM d0_objects WHERE kind IN {_PLAN_KINDS} AND ({_OWNER_KEY}) IN ({{}})'))
            else:
                for identifier in word_owners:
                    pending.update(reverse.get(identifier, ()))
        if not batch <= objects.keys():
            raise ValueError('missing selected D0 object')
        owners = (i for i in batch if objects[i][0] <= 17) if learned else (
            i for i in batch if objects[i][0] in (6, 8))
        for entry_row in _query_ids(connection, owners, sql):
            row = entry_row[:4]
            owner, slot, key, value = row
            if max_bytes is not None:
                if not entry_row[4]:
                    raise ValueError('expected a D0 cache BLOB')
                if key is None:
                    raise SelectionLimit
                max_bytes -= len(key)+len(value)+64
                if max_bytes < 0:
                    raise SelectionLimit
            kind = objects[owner][0]
            tree_owner = _ENTRY_TREES.get(slot)
            if tree_owner is not None and (slot != 129 or kind == tree_owner):
                if type(value) is not bytes:
                    raise ValueError('expected a D0 cache BLOB')
                image = None
                if slot == 80 and kind == tree_owner and _GUARD_IMAGE_MIN <= len(value) <= guard_image_bytes:
                    tree, ends = tree_fields(value, 11)
                    image = value, tuple(ends[2:5])
                    guard_image_bytes -= len(value)
                else:
                    tree = tree_unpack(value)
                if slot == 129:
                    # This older slot identifies its shared support by columns.
                    data = support_pack(tree)
                    pending.update(identifier for identifier, blob in connection.execute(
                        'SELECT id,data FROM d0_objects WHERE kind=2 AND hash=?', (binary.fingerprint(data),))
                                   if blob == data)
                else:
                    pending.update(_tree_entry_links(slot, tree))
                if kind == tree_owner:
                    row = owner, slot, key, _SelectedTree(tree, image)
            else:
                pending.update(_entry_links(slot, key, value))
            entries.append(row)
        pending.discard(None)
        if any(type(i) is not int or not 0 < i < 1 << 63 for i in pending):
            raise ValueError('invalid selected D0 reference')
        pending.difference_update(objects)
    return objects, entries, bindings, max_bytes
