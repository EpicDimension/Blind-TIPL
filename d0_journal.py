"""Cache mutations for an interactive pool and its SQLite checkpoint."""

from collections import defaultdict
from functools import lru_cache
from sys import getsizeof
from types import FunctionType, MappingProxyType, MethodType, ModuleType


_CELL = 32
_ORDINARY_SUPPORT = object()
_EMPTY_MAP = MappingProxyType({})
_EMPTY_SET = frozenset()
_MISSING = object()


class _SharedIds:
    __slots__ = ('anchor', 'local')

    def __init__(self, anchor, local):
        self.anchor, self.local = anchor, local

    def __contains__(self, token):
        return token in self.local or token in self.anchor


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
            charge, excluded = _shared_proof_bytes(base, shared_proofs)
            size += charge+getsizeof(shared_proofs)-before
    return _retained_bytes(list(vars(pool).values()), {id(pool)}, size, excluded)


def _shared_proof_bytes(base, shared_proofs):
    local = {id(value) for value in (base, base.proofs, base.intern,
                                      base.max_nodes, base.max_bytes, base.bytes)}
    if base.anchor is None:
        local.update(map(id, base.intern.values()))
        charge, excluded = runtime_bytes(base), local
    else:
        anchor = shared_proofs.get(base.anchor)
        charge = 0
        if anchor is None:
            charge, anchor = _shared_proof_bytes(base.anchor, shared_proofs)
        local.update(map(id, base.intern._records.values()))
        excluded = _SharedIds(anchor, local)
        charge += getsizeof(excluded)+_retained_bytes([base], set(), 0, anchor)
    shared_proofs[base] = excluded
    return charge+getsizeof(local)+sum(map(getsizeof, local)), excluded


def runtime_bytes(value, shared=()):
    """Size a new runtime object without following already accounted owners."""
    return _retained_bytes([value], {id(owner) for owner in shared}, 0)


@lru_cache(maxsize=128)
def _retained_slots(cls):
    names = []
    for base in cls.__mro__:
        slots = getattr(base, '__slots__', ())
        names.extend(name for name in ((slots,) if isinstance(slots, str) else slots)
                     if name not in ('__dict__', '__weakref__'))
    return tuple(dict.fromkeys(names))


_RETAINED_IGNORE = (type, ModuleType, FunctionType, MethodType)
_RETAINED_SEQUENCE = (tuple, list, set, frozenset)
_RETAINED_SCALAR = (str, bytes, int)
_RETAINED_BUILTIN = {dict: 1, tuple: 2, list: 2, set: 2, frozenset: 2, str: 3, bytes: 3, int: 3}


def _retained_bytes(pending, seen, size, excluded=()):
    while pending:
        value = pending.pop()
        token = id(value)
        if token in seen or token in excluded or value is None:
            continue
        cls = type(value)
        if cls is bool or cls is int and -5 <= value <= 256:
            continue
        kind = _RETAINED_BUILTIN.get(cls, 0)
        if not kind and isinstance(value, _RETAINED_IGNORE):
            continue
        seen.add(token)
        size += getsizeof(value)
        if kind == 1 or not kind and isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif kind == 2 or not kind and isinstance(value, _RETAINED_SEQUENCE):
            pending.extend(value)
        elif not kind:
            if hasattr(value, 'dtype') and hasattr(value, 'base'):
                if value.base is not None:
                    pending.append(value.base)
                if value.dtype == object:
                    pending.extend(value.flat)
            elif not isinstance(value, _RETAINED_SCALAR):
                attributes = getattr(value, '__dict__', _MISSING)
                if attributes is not _MISSING:
                    pending.append(attributes)
                for slot in _retained_slots(cls):
                    child = getattr(value, slot, _MISSING)
                    if child is not _MISSING:
                        pending.append(child)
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
        self.objects = self.facts = self.bindings = self.children = _EMPTY_MAP
        self.products = self.generic_words = self.extension_words = self.activity_words = _EMPTY_SET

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
            if self.objects is _EMPTY_MAP:
                self.objects = defaultdict(set)
            self.objects[kind].add(item)

    def matrix(self, matrix):
        self.retained += _matrix_bytes(matrix)+_CELL
        if self.persist:
            if self.objects is _EMPTY_MAP:
                self.objects = defaultdict(set)
            self.objects[1].add(matrix)

    def fact(self, kind, owner, slot, key, owned=0):
        self.retained += owned
        if self.persist:
            if self.facts is _EMPTY_MAP:
                self.facts = defaultdict(set)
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
            if self.facts is _EMPTY_MAP:
                self.facts = defaultdict(set)
            self.facts[2, support].update((slot, key) for key in keys)

    def flow(self, flow, owned=0):
        self.fact(5, flow, 80, None, owned)

    def binding(self, table, key, value):
        self.retained += _CELL+getsizeof(key)+getsizeof(value)+_integer_bytes(key[0])
        if self.persist:
            if self.bindings is _EMPTY_MAP:
                self.bindings = defaultdict(dict)
            self.bindings[table][key] = value

    def child(self, word, index, mapping):
        self.retained += 2*56+_CELL+getsizeof(mapping)
        if self.persist:
            if self.children is _EMPTY_MAP:
                self.children = defaultdict(set)
            self.children[word].add(index)

    def generic(self, word, owned=0, *, persisted=True):
        self.retained += owned
        if self.persist and persisted:
            if self.generic_words is _EMPTY_SET:
                self.generic_words = set()
            self.generic_words.add(word)

    def extension(self, word, owned=0):
        self.retained += owned
        if self.persist:
            if self.extension_words is _EMPTY_SET:
                self.extension_words = set()
            self.extension_words.add(word)

    def activity(self, word, owned=0):
        self.retained += owned
        if self.persist:
            if self.activity_words is _EMPTY_SET:
                self.activity_words = set()
            self.activity_words.add(word)

    def product(self, left, right):
        self.retained += _CELL+56
        if self.persist:
            if self.products is _EMPTY_SET:
                self.products = set()
            self.products.add((left, right))
