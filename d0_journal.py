"""Cache mutations for an interactive pool and its SQLite checkpoint."""

from collections import defaultdict
from sys import getsizeof
from types import FunctionType, MethodType, ModuleType


_CELL = 32
_ORDINARY_SUPPORT = object()


def _integer_bytes(value):
    return getsizeof(value) if isinstance(value, int) and not -5 <= value <= 256 else 0


def _matrix_bytes(matrix):
    array = matrix.array
    backing = array
    while hasattr(backing, 'base') and backing.base is not None:
        backing = backing.base
    return (getsizeof(matrix) + getsizeof(matrix.blob) + getsizeof(array)
            + (getsizeof(backing) if backing is not array and backing is not matrix.blob else 0)
            + (sum(_integer_bytes(value) for value in array.flat) if array.dtype == object else 0)
            + getsizeof(matrix.live) + getsizeof(matrix.small)
            + (0 if matrix.scalar_rows is None else getsizeof(matrix.scalar_rows)
               + sum(getsizeof(row) + len(row)*56 for row in matrix.scalar_rows)))


def restored_bytes(pool, shared_proofs=None):
    """Estimate one newly hydrated pool, counting shared objects only once."""
    size = getsizeof(pool)+getsizeof(vars(pool))
    excluded = ()
    ledger = getattr(pool, '_l0_ledger', None)
    if shared_proofs is not None and ledger is not None and ledger.base is not None:
        base = ledger.base
        excluded = shared_proofs.get(base)
        if excluded is None:
            before = getsizeof(shared_proofs)
            excluded = {id(value) for value in (base, base.proofs, base.intern,
                                                 base.max_nodes, base.max_bytes, base.bytes)}
            excluded.update(map(id, base.intern.values()))
            shared_proofs[base] = excluded
            size += (runtime_bytes(base)+getsizeof(shared_proofs)-before+getsizeof(excluded)
                     +sum(map(getsizeof, excluded)))
    return _retained_bytes(list(vars(pool).values()), {id(pool)}, size, excluded)


def runtime_bytes(value, shared=()):
    """Size a new runtime object without following already accounted owners."""
    return _retained_bytes([value], {id(owner) for owner in shared}, 0)


def _retained_bytes(pending, seen, size, excluded=()):
    while pending:
        value = pending.pop()
        token = id(value)
        if (token in seen or token in excluded or value is None or isinstance(value, (type, ModuleType, FunctionType, MethodType))
                or type(value) is bool or type(value) is int and -5 <= value <= 256):
            continue
        seen.add(token)
        size += getsizeof(value)
        if isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, (tuple, list, set, frozenset)):
            pending.extend(value)
        elif hasattr(value, 'dtype') and hasattr(value, 'base'):
            if value.base is not None:
                pending.append(value.base)
            if value.dtype == object:
                pending.extend(value.flat)
        elif not isinstance(value, (str, bytes, int)):
            if hasattr(value, '__dict__'):
                pending.append(vars(value))
            for base in type(value).__mro__:
                slots = getattr(base, '__slots__', ())
                for slot in (slots,) if isinstance(slots, str) else slots:
                    if slot not in ('__dict__', '__weakref__') and hasattr(value, slot):
                        pending.append(getattr(value, slot))
    return size


class Journal:
    """Pending references only. The checkpoint packs their current values."""

    def __init__(self, persist):
        self.persist = persist
        self.retained = 0
        self.database = None
        self.proofs_saved = 0
        self.runtime_saved = False
        self.clear()

    def clear(self):
        self.full = False
        self.objects = defaultdict(set)
        self.facts = defaultdict(set)
        self.bindings = defaultdict(dict)
        self.children = defaultdict(set)
        self.products = set()
        self.generic_words = set()
        self.extension_words = set()
        self.activity_words = set()

    def __bool__(self):
        return self.full or bool(self.objects or self.facts or self.bindings or self.children or
                                 self.products or self.generic_words or self.extension_words or
                                 self.activity_words)

    def begin_measurement(self):
        return self.retained

    def end_measurement(self, before):
        return self.retained-before

    def fallback(self):
        """Request a full checkpoint independently of retained-byte accounting."""
        if self.persist:
            self.full = True

    def add(self, kind, item, owned=0):
        self.retained += getsizeof(item)+_CELL+owned
        if self.persist and kind is not None:
            self.objects[kind].add(item)

    def matrix(self, matrix):
        self.retained += _matrix_bytes(matrix)+_CELL
        if self.persist:
            self.objects[1].add(matrix)

    def fact(self, kind, owner, slot, key, owned=0):
        self.retained += owned
        if self.persist:
            self.facts[kind, owner].add((slot, key))

    def paths(self, support, path, cycle, prefix):
        self.retained += (sum(getsizeof(support.nodes[mask])+_CELL+_integer_bytes(mask) for mask in path)
                          + (0 if cycle is None else getsizeof(cycle)+getsizeof(cycle.states))
                          + (getsizeof(prefix) if prefix else 0))
        self._support_facts(support, 5, path)

    def zeros(self, support, path, variable):
        if not path:
            return
        self.retained += sum(_CELL+56+_integer_bytes(support.zeros[mask, variable]) for mask in path)
        self._support_facts(support, 6, ((mask, variable) for mask in path))

    def _support_facts(self, support, slot, keys):
        if not self.persist:
            return
        word = getattr(support, '_return_word', _ORDINARY_SUPPORT)
        if word is not _ORDINARY_SUPPORT:
            if word is not None:
                self.extension(word)
        elif hasattr(support, 'revision'):
            self.flow(support)
        else:
            self.facts[2, support].update((slot, key) for key in keys)

    def flow(self, flow, owned=0):
        self.retained += owned
        if self.persist:
            self.facts[5, flow].add((80, None))

    def binding(self, table, key, value):
        self.retained += _CELL+getsizeof(key)+getsizeof(value)+_integer_bytes(key[0])
        if self.persist:
            self.bindings[table][key] = value

    def child(self, word, index, mapping):
        self.retained += 2*56+_CELL+getsizeof(mapping)
        if self.persist:
            self.children[word].add(index)

    def generic(self, word, owned=0, *, persisted=True):
        self.retained += owned
        if self.persist and persisted:
            self.generic_words.add(word)

    def extension(self, word, owned=0):
        self.retained += owned
        if self.persist:
            self.extension_words.add(word)

    def activity(self, word, owned=0):
        self.retained += owned
        if self.persist:
            self.activity_words.add(word)

    def product(self, left, right):
        self.retained += _CELL+56
        if self.persist:
            self.products.add((left, right))
