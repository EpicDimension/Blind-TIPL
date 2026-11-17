"""Bounded, binary lazy compilation of original L0 PCs.

The durable data are decisions in the original word, never executable SQL
payloads.  Every loaded leaf is reconstructed from those decisions.  Numeric
values, horizons and concrete trajectories do not belong to the shared cache.
"""
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import chain
from sys import getsizeof
from l0_clocks import identity, matvec, dot, normalize, certify, Clock, rowmul


_PROOF_FORM_BITS = 1 << 20
_EMPTY_DICT_BYTES = getsizeof({})


def validate(program, width):
    if type(width) is not int or width < 0:
        raise ValueError('invalid L0 width')
    result = []
    for row in program:
        if len(row) != 3:
            raise ValueError('invalid L0 instruction')
        sources, guards, targets = (tuple(role) for role in row)
        variables = sources+guards+targets
        if (len(sources) not in (1, 2) or len(guards) > 2 or len(targets) > 2 or
                len(variables) != len(set(variables)) or
                any(type(v) is not int or not 0 <= v < width for v in variables)):
            raise ValueError('invalid L0 instruction roles')
        result.append(row if type(row) is tuple and all(type(role) is tuple for role in row)
                      else (sources, guards, targets))
    return program if type(program) is tuple and all(a is b for a, b in zip(program, result)) else tuple(result)


@dataclass(frozen=True, slots=True)
class Limits:
    nodes: int = 512
    bytes: int = 65536
    cells: int = 4096
    coefficient_bits: int = 2048
    work: int = 65536
    cycle_states: int = 256

    def __post_init__(self):
        if any(type(x) is not int or x < 0 for x in self.tuple()):
            raise ValueError('invalid L0 cache budget')

    def tuple(self):
        return (self.nodes, self.bytes, self.cells, self.coefficient_bits,
                self.work, self.cycle_states)


def _proof_records(data, prior_forms=None, *, order=None):
    """Decode durable proof tables, without trusting their clock identities."""
    if (not isinstance(data, tuple) or len(data) not in (4, 7) or
            type(data[0]) is not int or data[0] not in (1, 2) or
            any(type(v) is not int or v < 0 for v in data[1:3]) or
            (len(data) == 4) != (data[0] == 1)):
        raise ValueError('invalid shared L0 proof snapshot')
    rows, matrices, clocks = {}, {}, {}
    lookup = None if prior_forms is None else prior_forms.get

    def row(values):
        if (not isinstance(values, tuple) or len(values) > 16 or
                any(type(v) is not int for v in values)):
            raise ValueError('invalid shared L0 clock row')
        if any(v.bit_length() > _PROOF_FORM_BITS for v in values):
            raise ValueError('L0 proof row exceeds bit profile')
        return rows.setdefault(values, values if lookup is None else lookup(values, values))

    def matrix(values):
        if not isinstance(values, tuple) or len(values) > 16:
            raise ValueError('invalid shared L0 clock matrix')
        values = tuple(row(values) for values in values)
        if any(len(values) != len(r) for r in values):
            raise ValueError('invalid shared L0 clock dimensions')
        return matrices.setdefault(values, values if lookup is None else lookup(values, values))

    def clock(encoded, n):
        if encoded == () and isinstance(encoded, tuple):
            return ()
        if not isinstance(encoded, tuple) or len(encoded) != 5:
            raise ValueError('invalid shared L0 clock')
        h, q, factor, bases, drifts = encoded
        if (type(h) is not int or h not in (0, n) or type(q) is not int or
                q not in (1, 2, 3, 4, 6, 8, 12) or type(factor) is not int or factor < 0 or
                not isinstance(bases, tuple) or not isinstance(drifts, tuple) or
                len(bases) != q or len(drifts) != q):
            raise ValueError('invalid shared L0 clock dimensions')
        bases, drifts = tuple(map(row, bases)), tuple(map(row, drifts))
        if any(len(r) != n for r in bases+drifts):
            raise ValueError('invalid shared L0 clock dimensions')
        encoded = h, q, factor, bases, drifts
        return clocks.setdefault(encoded, encoded)

    if data[0] == 1:
        source = data[3]
        if not isinstance(source, tuple):
            raise ValueError('invalid shared L0 proof records')
    else:
        raw_rows, raw_matrices, raw_clocks, raw_records = data[3:]
        if any(not isinstance(v, tuple) for v in data[3:]):
            raise ValueError('invalid shared L0 proof tables')
        forms = tuple(map(row, raw_rows))
        if len(set(forms)) != len(forms):
            raise ValueError('duplicate shared L0 clock row')
        used_rows, used_matrices, used_clocks = set(), set(), set()

        def ref(table, ident, used):
            if type(ident) is not int or not 0 <= ident < len(table):
                raise ValueError('invalid shared L0 proof reference')
            used.add(ident)
            return table[ident]

        ms = []
        for indices in raw_matrices:
            if not isinstance(indices, tuple) or len(indices) > 16:
                raise ValueError('invalid shared L0 matrix references')
            ms.append(matrix(tuple(ref(forms, i, used_rows) for i in indices)))
        ms = tuple(ms)
        if len(set(ms)) != len(ms):
            raise ValueError('duplicate shared L0 clock matrix')
        cs = []
        for encoded in raw_clocks:
            if not isinstance(encoded, tuple) or len(encoded) != 5:
                raise ValueError('invalid shared L0 clock references')
            h, q, factor, bases, drifts = encoded
            if not isinstance(bases, tuple) or not isinstance(drifts, tuple):
                raise ValueError('invalid shared L0 clock references')
            bases = tuple(ref(forms, i, used_rows) for i in bases)
            drifts = tuple(ref(forms, i, used_rows) for i in drifts)
            # Width is determined by the first base; q must remain nonzero.
            n = len(bases[0]) if bases else -1
            cs.append(clock((h, q, factor, bases, drifts), n))
        cs = tuple(cs)
        if len(set(cs)) != len(cs):
            raise ValueError('duplicate shared L0 clock')
        source = []
        previous = None
        next_form = next_matrix = 0
        next_clock = 1

        def see_row(i):
            nonlocal order, next_form
            if i > next_form:
                order = None
            elif i == next_form:
                next_form += 1

        for record in raw_records:
            if not isinstance(record, tuple) or len(record) != 4:
                raise ValueError('invalid shared L0 proof record')
            mid, rid, bits, cid = record
            if type(cid) is not int or not 0 <= cid <= len(cs):
                raise ValueError('invalid shared L0 clock reference')
            m, r = ref(ms, mid, used_matrices), ref(forms, rid, used_rows)
            source.append((m, r, bits, ref(cs, cid-1, used_clocks) if cid else ()))
            if order is not None:
                # The canonical writer assigns IDs on first use in sorted key order.
                key = m, r, bits
                if mid > next_matrix or cid > next_clock or type(bits) is not int or (
                        previous is not None and key <= previous):
                    order = None
                    continue
                if mid == next_matrix:
                    next_matrix += 1
                    for i in raw_matrices[mid]:
                        see_row(i)
                see_row(rid)
                if cid == next_clock:
                    next_clock += 1
                    for i in chain(*raw_clocks[cid-1][-2:]):
                        see_row(i)
                previous = key
        if order is not None and previous is not None:
            order.append(previous)
        if (len(used_rows) != len(forms) or len(used_matrices) != len(ms) or
                len(used_clocks) != len(cs)):
            raise ValueError('unused shared L0 proof table entry')
    records = {}
    for record in source:
        if not isinstance(record, tuple) or len(record) != 4:
            raise ValueError('invalid shared L0 proof record')
        m, r, bits, encoded = record
        if data[0] == 1:
            m, r = matrix(m), row(r)
        if type(bits) is not int or not 0 <= bits <= 1 << 20 or len(m) != len(r):
            raise ValueError('invalid shared L0 clock input')
        if data[0] == 1:
            encoded = clock(encoded, len(r))
        elif encoded and len(encoded[3][0]) != len(r):
            raise ValueError('invalid shared L0 clock dimensions')
        key = m, r, bits
        if key in records:
            raise ValueError('duplicate shared L0 proof')
        records[key] = encoded
    return data[1], data[2], records


def _pack_proofs(nodes, size, records):
    return _pack_proof_items(nodes, size, records.items())


def _proof_encoding(proof):
    return () if proof is None else (proof.warm, proof.period, proof.factor,
                                     proof.bases, proof.drifts)


def _pack_proof_items(nodes, size, items):
    forms, matrices, clocks = {}, {}, {}

    def form(row):
        if row not in forms:
            forms[row] = len(forms)
        return forms[row]

    result = []
    for (matrix, reader, bits), encoded in sorted(items):
        if matrix not in matrices:
            matrices[matrix] = len(matrices), tuple(map(form, matrix))
        rid, cid = form(reader), 0
        if encoded:
            if isinstance(encoded, Clock):
                encoded = _proof_encoding(encoded)
            if encoded not in clocks:
                h, q, factor, bases, drifts = encoded
                clocks[encoded] = (len(clocks)+1,
                                  (h, q, factor, tuple(map(form, bases)),
                                   tuple(map(form, drifts))))
            cid = clocks[encoded][0]
        result.append((matrices[matrix][0], rid, bits, cid))
    return (2, nodes, size, tuple(forms),
            tuple(indices for _, indices in matrices.values()),
            tuple(encoded for _, encoded in clocks.values()), tuple(result))


def normalize_proof_snapshot(data):
    """Canonical v2 tables; structural decoding does not certify identities."""
    nodes, size, records = _proof_records(data)
    return _pack_proofs(nodes, size, records)


def _proof_record_cost(key, encoded):
    return proof_cost(Clock(*encoded) if encoded else None, key[1])


class _ProofIndex:
    """Validated structural records and cost for one exact SQLite image."""
    __slots__ = ('base', 'records', 'cost', 'weight')

    def __init__(self, snapshot):
        self.base = None
        _, _, self.records = _proof_records(snapshot)
        self.cost = sum(_proof_record_cost(key, value) for key, value in self.records.items())
        self.weight = None

    @classmethod
    def from_base(cls, base):
        # The resident ledger already owns the validated keys, clocks and cost.
        # Keep only the records written after that exact SQLite snapshot.
        index = cls.__new__(cls)
        index.base, index.records = base, {}
        index.cost, index.weight = base.bytes, getsizeof(index.records)
        return index

    def merge(self, snapshot, max_bytes, *, owned=False, additions=None):
        _, _, incoming = _proof_records(snapshot, None if self.base is None else self.base.intern)
        size = self.cost
        added = []
        for key, value in incoming.items():
            previous = self.records.get(key, _MISSING)
            if previous is _MISSING and self.base is not None:
                proof = self.base.proofs.get(key, _MISSING)
                if proof is not _MISSING:
                    previous = _proof_encoding(proof)
            if previous is _MISSING:
                added.append((key, value))
                size += _proof_record_cost(key, value)
            elif previous != value:
                raise ValueError('conflicting shared L0 clock proofs')
        if size > max_bytes:
            raise ValueError('shared L0 proof union exceeds memory budget')
        if additions is not None:
            additions.extend(added)
        if not added:
            return self
        if owned:
            self.records.update(added)
            self.cost, self.weight = size, None
            return self
        records = self.records.copy()
        records.update(added)
        result = self.__class__.__new__(self.__class__)
        result.base = self.base
        result.records, result.cost = records, size
        if self.weight is None:
            result.weight = None
        else:
            from d0_journal import runtime_bytes
            # Charge the new graph independently. Shared rows can only make
            # this overestimate, and the old dictionary storage is replaced.
            result.weight = (self.weight+runtime_bytes(added)+getsizeof(records)-getsizeof(self.records))
        return result

    def measured_weight(self):
        if self.weight is None:
            from d0_journal import runtime_bytes
            self.weight = runtime_bytes(self.records)
        return self.weight

    def snapshot(self, nodes, size):
        if self.base is None:
            return _pack_proofs(nodes, size, self.records)
        return _pack_proof_items(nodes, size, chain(self.base.proofs.items(), self.records.items()))


def merge_proof_snapshots(left, right, profile=None):
    """Lossless shared-proof union, keeping incompatible records explicit."""
    ln, lb, records = _proof_records(left)
    rn, rb, incoming = _proof_records(right)
    for key, encoded in incoming.items():
        if key in records and records[key] != encoded:
            raise ValueError('conflicting shared L0 clock proofs')
        records[key] = encoded
    if profile is None:
        nodes, size = max(ln, rn), max(lb, rb)
    else:
        if len(profile) == 3 and profile[0] == 1:
            profile = profile[1:]
        if len(profile) != 2 or any(type(v) is not int or v < 0 for v in profile):
            raise ValueError('invalid shared L0 proof profile')
        nodes, size = profile
    if sum(_proof_record_cost(key, value) for key, value in records.items()) > size:
        raise ValueError('shared L0 proof union exceeds memory budget')
    return _pack_proofs(nodes, size, records)


class _ProofMap(Mapping):
    """The private dictionary is owned by a validated immutable base."""
    __slots__ = ('_records',)

    def __init__(self, records):
        self._records = records

    def __getitem__(self, key):
        return self._records[key]

    def __iter__(self):
        return iter(self._records)

    def __len__(self):
        return len(self._records)

    def get(self, key, default=None):
        return self._records.get(key, default)

    def items(self):
        return self._records.items()

    def values(self):
        return self._records.values()


_MISSING = object()


class _ProofDeltaMap(_ProofMap):
    """One immutable, small set of additions over a full proof index."""
    __slots__ = ('anchor', '_anchor_get')

    def __init__(self, anchor, records):
        super().__init__(records)
        self.anchor = anchor
        self._anchor_get = anchor.get

    def __getitem__(self, key):
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def __iter__(self):
        return chain(self.anchor, self._records)

    def __len__(self):
        return len(self.anchor)+len(self._records)

    def get(self, key, default=None):
        value = self._anchor_get(key, _MISSING)
        return self._records.get(key, default) if value is _MISSING else value

    def items(self):
        return chain(self.anchor.items(), self._records.items())

    def values(self):
        return chain(self.anchor.values(), self._records.values())


class _ProofOverlay(Mapping):
    """Read through to an existing map; write only newly admitted facts."""
    __slots__ = ('base', 'local')

    def __init__(self, base):
        self.base = base
        self.local = {}

    def __getitem__(self, key):
        found = self.get(key, _MISSING)
        if found is _MISSING:
            raise KeyError(key)
        return found

    def __iter__(self):
        yield from self.base
        yield from self.local

    def __len__(self):
        return len(self.base)+len(self.local)

    def get(self, key, default=None):
        found = self.local.get(key, _MISSING)
        return self.base.get(key, default) if found is _MISSING else found

    def setdefault(self, key, value):
        found = self.get(key, _MISSING)
        if found is _MISSING:
            self.local[key] = value
            return value
        return found

    def items(self):
        yield from self.base.items()
        yield from self.local.items()


@dataclass(frozen=True, slots=True, eq=False)
class ProofBase:
    max_nodes: int
    max_bytes: int
    bytes: int
    proofs: _ProofMap
    intern: _ProofMap
    anchor: 'ProofBase | None' = None


class _RejectedClocks:
    """Exact, FIFO runtime misses. Durable proof records have their own budget."""

    __slots__ = ('entries', 'bytes', 'limit', '_owned')

    def __init__(self, positive_limit):
        self.entries = {}
        self.bytes = self._owned = 0
        self.limit = min(32 << 10, positive_limit//16)

    @property
    def retained_bytes(self):
        return self._owned+getsizeof(self.entries)-_EMPTY_DICT_BYTES

    def stage(self, target):
        target.entries = self.entries.copy()
        target.bytes, target._owned = self.bytes, self._owned

    def remember(self, key, *, owns_row=False):
        if key in self.entries:
            return 0
        matrix, row, _ = key
        # Charge the key, dict entry and all reachable forms conservatively,
        # even when a leaf or an intern table already owns some of them.
        size = (128+getsizeof(matrix)+getsizeof(key)+
                sum(getsizeof(form)+sum(map(getsizeof, form)) for form in (*matrix, row)))
        if size > self.limit:
            return 0
        before = self.retained_bytes
        while self.bytes+size > self.limit or len(self.entries) >= 32:
            oldest = next(iter(self.entries))
            evicted, owned = self.entries.pop(oldest)
            self.bytes -= evicted
            self._owned -= owned
        # Store already interns the matrix and predicate rows. A fresh unit
        # row can be owned here, but its small integer entries are shared.
        owned = getsizeof(key)+(getsizeof(row) if owns_row else 0)
        owned += getsizeof((size, owned))+getsizeof(size)+getsizeof(owned)
        self.entries[key] = size, owned
        self.bytes += size
        self._owned += owned
        return self.retained_bytes-before


class Ledger:
    """Optional knowledge admission shared by every plan; accepted data stay."""
    __slots__ = ('max_nodes', 'max_bytes', 'nodes', 'bytes', 'proofs', '_intern', 'base', '_staged',
                 '_new_proofs', 'date_cache_bytes', 'rejected_clocks')

    def __init__(self, nodes=65536, bytes=8 << 20):
        if type(nodes) is not int or type(bytes) is not int or min(nodes, bytes) < 0:
            raise ValueError('invalid L0 global cache budget')
        self.max_nodes, self.max_bytes = nodes, bytes
        self.nodes = self.bytes = 0
        self.date_cache_bytes = 0
        self.rejected_clocks = _RejectedClocks(bytes)
        self.proofs = {}
        self._intern = {}
        self.base = None
        self._staged = False
        self._new_proofs = []

    @classmethod
    def from_base(cls, base):
        ledger = cls(base.max_nodes, base.max_bytes)
        ledger.base, ledger.bytes = base, base.bytes
        ledger.proofs = _ProofOverlay(base.proofs)
        ledger._intern = _ProofOverlay(base.intern)
        return ledger

    @classmethod
    def validate_base(cls, nodes, size, data, previous=None, *, share=True, order=None):
        ledger = cls(nodes, size)
        if data is not None:
            if (share and previous is not None and len(previous.proofs) >= 256 and
                    (nodes, size) == (previous.max_nodes, previous.max_bytes)):
                decoded = _proof_records(data, previous.intern, order=order)
                if decoded[:2] != (nodes, size):
                    raise ValueError('incompatible shared L0 proof cache')
                extended = ledger._extend_base(decoded[2], previous)
                if extended is not None:
                    return extended
                ledger._restore_proof_records(decoded, previous)
            else:
                ledger.restore_snapshot(data, previous=previous, order=order)
        return ProofBase(nodes, size, ledger.bytes, _ProofMap(ledger.proofs), _ProofMap(ledger._intern))

    def _extend_base(self, records, previous):
        # An existing immutable anchor is safe only for exact supersets.
        # Use one flat delta regardless of the number of intermediate roots.
        if len(records) < len(previous.proofs) or len(records)-len(previous.proofs) > 32:
            return None
        additions = {}
        for key, encoded in records.items():
            known = previous.proofs.get(key, _MISSING)
            if known is _MISSING:
                additions[key] = encoded
            elif encoded != _proof_encoding(known):
                return None
        if len(records)-len(additions) != len(previous.proofs):
            return None
        if not additions:
            return previous
        anchor = previous.anchor or previous
        if len(records)-len(anchor.proofs) > 32:
            return None
        added_cost = sum(_proof_record_cost(key, value) for key, value in additions.items())
        total = previous.bytes+added_cost
        if total > self.max_bytes:
            raise ValueError('shared L0 proofs exceed memory budget')
        if total-anchor.bytes > 64 << 10:
            return None
        self._restore_proof_records((self.max_nodes, self.max_bytes, additions), previous)
        forms = {key: value for key, value in self._intern.items()
                 if previous.intern.get(key, _MISSING) is _MISSING}
        if previous.anchor is not None:
            forms = {**previous.intern._records, **forms}
            self.proofs = {**previous.proofs._records, **self.proofs}
        return ProofBase(self.max_nodes, self.max_bytes, total, _ProofDeltaMap(anchor.proofs, self.proofs),
                         _ProofDeltaMap(anchor.intern, forms), anchor)

    @property
    def local_proofs(self):
        return self.proofs.local if self.base is not None or self._staged else self.proofs

    @property
    def _local_intern(self):
        return self._intern.local if self.base is not None or self._staged else self._intern

    def stage(self):
        staged = Ledger(self.max_nodes, self.max_bytes)
        staged._staged = True
        staged.nodes, staged.bytes = self.nodes, self.bytes
        staged.base = self.base
        staged.proofs = _ProofOverlay(self.proofs)
        staged._intern = _ProofOverlay(self._intern)
        staged.date_cache_bytes = self.date_cache_bytes
        if self.rejected_clocks.entries:
            self.rejected_clocks.stage(staged.rejected_clocks)
        return staged

    def commit_stage(self, staged):
        self.local_proofs.update(staged.local_proofs)
        self._local_intern.update(staged._local_intern)
        self._new_proofs.extend(staged._new_proofs)
        self.nodes, self.bytes = staged.nodes, staged.bytes
        delta = staged.date_cache_bytes-self.date_cache_bytes
        delta += staged.rejected_clocks.retained_bytes-self.rejected_clocks.retained_bytes
        self.date_cache_bytes = staged.date_cache_bytes
        self.rejected_clocks = staged.rejected_clocks
        return delta

    def reserve_date(self, size):
        if size > min(self.max_bytes, 128 << 10)-self.date_cache_bytes:
            return False
        self.date_cache_bytes += size
        return True

    def admit_proof(self, key, proof):
        self.local_proofs[key] = proof
        self._new_proofs.append(key)

    @property
    def proof_count(self):
        return len(self._new_proofs)

    def reserve(self, nodes, size):
        if self.nodes+nodes > self.max_nodes or self.bytes+size > self.max_bytes:
            return False
        self.nodes += nodes
        self.bytes += size
        return True

    def snapshot(self, *, start=None):
        items = (self.proofs.items() if start is None else
                 ((key, self.local_proofs[key]) for key in self._new_proofs[start:]))
        return _pack_proofs(self.max_nodes, self.max_bytes,
                            {key: _proof_encoding(proof) for key, proof in items})

    def restore_snapshot(self, data, *, previous=None, order=None):
        if previous is not None and (self.max_nodes, self.max_bytes) != (previous.max_nodes, previous.max_bytes):
            previous = None
        prior_forms = None if previous is None else previous.intern
        return self._restore_proof_records(_proof_records(data, prior_forms, order=order), previous)

    def _restore_proof_records(self, decoded, previous):
        nodes, limit, records = decoded
        prior_forms = None if previous is None else previous.intern
        if ((nodes, limit) != (self.max_nodes, self.max_bytes) or self.base is not None or
                self._staged or self.nodes or self.bytes or self.proofs):
            raise ValueError('incompatible shared L0 proof cache')
        prepared, size = {}, 0
        shared_clocks = {}
        for key, encoded in records.items():
            matrix, reader, bits = key
            known = _MISSING if previous is None else previous.proofs.get(key, _MISSING)
            known_encoding = _MISSING if known is _MISSING else _proof_encoding(known)
            if encoded == known_encoding:
                proof = known
            elif not encoded:
                proof = certify(matrix, reader, max_bits=bits)
                if proof is not None:
                    # Older GMP versions required the full n+24 Krylov prefix
                    # to fit even when an earlier positive identity sufficed.
                    # Keep a historical miss as a miss so it can be saved back.
                    form = reader
                    for _ in range(len(reader)+24):
                        form = rowmul(form, matrix)
                        if any(v.bit_length() > bits for v in form):
                            proof = None
                            break
                    else:
                        raise ValueError('invalid negative L0 clock record')
            else:
                h, q, factor, bases, drifts = encoded
                row = reader
                for _ in range(h):
                    row = rowmul(row, matrix)
                if row != bases[0]:
                    raise ValueError('L0 clock does not match its matrix')
                # Verify the two recorded sequences separately, as in GMP.
                # A derived second-cycle base can be wider than a wire form.
                for i in range(1, q):
                    if rowmul(bases[i-1], matrix) != bases[i] or rowmul(drifts[i-1], matrix) != drifts[i]:
                        raise ValueError('L0 clock does not match its matrix')
                end = rowmul(bases[-1], matrix)
                if tuple(a-b for a, b in zip(end, bases[0])) != drifts[0]:
                    raise ValueError('L0 clock does not match its matrix')
                last = rowmul(drifts[-1], matrix)
                factor_bits = factor.bit_length()
                if any((x and factor_bits > y.bit_length()) or y != factor*x
                       for x, y in zip(drifts[0], last)):
                    raise ValueError('invalid structural L0 clock identity')
                proof = shared_clocks.setdefault(encoded, Clock(h, q, factor, bases, drifts))
            size += proof_cost(proof, reader)
            if size > limit:
                raise ValueError('shared L0 proofs exceed memory budget')
            prepared[key] = proof
        if not self.reserve(0, size):
            raise ValueError('shared L0 proofs exceed memory budget')
        canonical = self._intern.setdefault
        for (matrix, row, bits), proof in prepared.items():
            for form in matrix:
                canonical(form, form)
            canonical(matrix, matrix)
            canonical(row, row)
            self.proofs[matrix, row, bits] = _share_clock(proof, self._intern, prior_forms)
        return self


def _share_clock(proof, table, prior=None):
    if proof is None:
        return None
    known = table.get(proof)
    if known is not None:
        return known
    canonical = table.setdefault
    previous = None if prior is None else prior.get(proof)
    if previous is not None:
        for rows in (previous.bases, previous.drifts):
            for row in rows:
                canonical(row, row)
            canonical(rows, rows)
        return canonical(previous, previous)
    bases = tuple(canonical(row, row) for row in proof.bases)
    drifts = tuple(canonical(row, row) for row in proof.drifts)
    bases, drifts = canonical(bases, bases), canonical(drifts, drifts)
    proof = Clock(proof.warm, proof.period, proof.factor, bases, drifts)
    return canonical(proof, proof)


@dataclass(slots=True)
class Leaf:
    matrix: tuple
    predicates: tuple
    decisions: tuple
    clocks: object = None
    outputs: object = None
    warm: int = 0
    failure: object = None


def compile_leaf(program, width, values=None, decisions=None, limits=None, *, _initial=None):
    """Trace one input, or reconstruct a symbolic original-PC decision path."""
    state = list(identity(width) if _initial is None else _initial)
    zero = (0,)*width
    predicates, choices = [], []
    supplied = None if decisions is None else iter(decisions)

    def test(form):
        form = normalize(form)
        if not any(form):
            return False
        if supplied is None:
            positive = dot(form, values) > 0
        else:
            try:
                positive = next(supplied)
            except StopIteration as exc:
                raise ValueError('truncated L0 decision path') from exc
            if type(positive) not in (int, bool) or positive not in (0, 1):
                raise ValueError('non-binary L0 decision')
            positive = bool(positive)
        predicates.append((form, positive))
        choices.append(positive)
        return positive

    work = 0
    for sources, guards, targets in program:
        work += width*(len(sources)+len(targets)+len(guards)+1)
        if limits is not None and work > limits.work:
            raise OverflowError('L0 symbolic work budget')
        # A symbolic zero quantity is an identity, regardless of later guards.
        if any(not any(state[v]) for v in sources):
            continue
        enabled = True
        for guard in guards:
            if not test(state[guard]):
                enabled = False
                break
        if not enabled:
            continue
        source = sources[0]
        if len(sources) == 2:
            other = sources[1]
            if test(tuple(a-b for a, b in zip(state[source], state[other]))):
                source = other
        amount = state[source]
        for v in sources:
            state[v] = tuple(a-b for a, b in zip(state[v], amount))
            if limits is not None and any(abs(a).bit_length() > limits.coefficient_bits for a in state[v]):
                raise OverflowError('L0 coefficient budget')
        for v in targets:
            state[v] = tuple(a+b for a, b in zip(state[v], amount))
            if limits is not None and any(abs(a).bit_length() > limits.coefficient_bits for a in state[v]):
                raise OverflowError('L0 coefficient budget')
    if supplied is not None:
        try:
            next(supplied)
        except StopIteration:
            pass
        else:
            raise ValueError('extra L0 decisions')
    canonical = {row: row for row in (*state, *(form for form, _ in predicates))}
    return Leaf(tuple(canonical[row] for row in state),
                tuple((canonical[form], positive) for form, positive in predicates), tuple(choices))


def leaf_cost(leaf):
    # Conservative live Python memory, including tuple/int/dict overhead.
    forms = {form for form, _ in leaf.predicates}
    rows = forms | set(leaf.matrix)
    return (256+128*len(leaf.predicates)+24*len(leaf.decisions)+
            sum(64+8*len(row)+sum(32+(abs(v).bit_length()+7)//8 for v in row if v)
                for row in rows))


def proof_cost(proof, row):
    size = 128+8*len(row)+sum(32+(abs(v).bit_length()+7)//8 for v in row if v)
    if proof is not None:
        size += 128+sum(64+8*len(form)+sum(32+(abs(v).bit_length()+7)//8 for v in form if v)
                        for form in (*proof.bases, *proof.drifts))
    return size


class Store:
    """A single deterministic binary trie, with sticky missing-branch declines."""
    __slots__ = ('program', 'width', 'limits', 'ledger', 'nodes', 'leaves',
                 'root', 'bytes', 'hits', 'misses', 'declined',
                 'proof_calls', 'proof_hits', 'proofs', 'clock_work', '_proof_keys', '_intern',
                 '_rejected_clocks', 'changed')

    def __init__(self, program, width, limits=None, ledger=None):
        self.program, self.width = program, width
        self.limits = limits or Limits()
        self.ledger = ledger
        self.nodes, self.leaves = [], []
        self.root = 0
        self.bytes = self.hits = self.misses = self.declined = 0
        self.proof_calls = self.proof_hits = self.clock_work = 0
        self.proofs = {} if ledger is None else ledger.proofs
        self._proof_keys = set()
        self._intern = {} if ledger is None else ledger._intern
        self._rejected_clocks = _RejectedClocks(self.limits.bytes) if ledger is None else None
        self.changed = None

    def _share(self, leaf):
        # One table suffices: integer rows, matrices of rows, and (row,bool)
        # predicates have distinct shapes. Decisions stay booleans; interning
        # those would confuse (True,False) with the integer row (1,0).
        canonical = self._intern.setdefault
        matrix = tuple(canonical(row, row) for row in leaf.matrix)
        leaf.matrix = canonical(matrix, matrix)
        predicates = []
        for form, positive in leaf.predicates:
            form = canonical(form, form)
            pair = form, positive
            predicates.append(canonical(pair, pair))
        leaf.predicates = tuple(predicates)

    def _deny(self, parent, branch, prefix):
        # -1 is an explicitly declined prefix; leaves use -(id+2).
        if parent is None:
            self.root = -1
        else:
            parent[branch] = -1
        self.declined += 1
        if self.changed is not None:
            self.changed()

    @property
    def blocked(self):
        # The trie already contains every negative prefix as a -1 link. Do
        # not retain a second, potentially quadratic copy of those paths.
        out, todo = [], [(self.root, ())]
        while todo:
            link, prefix = todo.pop()
            if link == -1:
                out.append(prefix)
            elif link > 0:
                node = self.nodes[link-1]
                todo.extend(((node[1], prefix+(False,)), (node[2], prefix+(True,))))
        return tuple(out)

    def lookup(self, values):
        link, parent, branch, depth = self.root, None, None, 0
        while link > 0:
            node = self.nodes[link-1]
            branch = 2 if dot(node[0], values) > 0 else 1
            depth += 1
            parent, link = node, node[branch]
        if link == -1:
            self.declined += 1
            return None
        if link < -1:
            self.hits += 1
            return self.leaves[-link-2]
        self.misses += 1
        if (self.width*self.width > self.limits.cells or
                self.width*max(1, len(self.program)) > self.limits.work):
            self._deny(parent, branch, depth)
            return None
        try:
            leaf = compile_leaf(self.program, self.width, values, limits=self.limits)
        except OverflowError:
            self._deny(parent, branch, depth)
            return None
        if any(abs(v).bit_length() > self.limits.coefficient_bits
               for row in leaf.matrix for v in row):
            self._deny(parent, branch, depth)
            return None
        needed = len(leaf.predicates)-depth
        size = leaf_cost(leaf)+128*needed
        if (len(self.nodes)+needed > self.limits.nodes or self.bytes+size > self.limits.bytes or
                (self.ledger is not None and not self.ledger.reserve(needed, size))):
            self._deny(parent, branch, depth)
            return None
        self.bytes += size
        self._share(leaf)
        self.leaves.append(leaf)
        end = -len(self.leaves)-1
        # Append exactly the missing suffix. Earlier binary nodes are shared.
        for form, positive in reversed(leaf.predicates[depth:]):
            self.nodes.append([form, 0, 0])
            self.nodes[-1][2 if positive else 1] = end
            end = len(self.nodes)
        if parent is None:
            self.root = end
        else:
            parent[branch] = end
        if self.changed is not None:
            self.changed(size)
        return leaf

    @property
    def rejected_clocks(self):
        return self._rejected_clocks if self.ledger is None else self.ledger.rejected_clocks

    def clocks_for(self, leaf):
        if leaf.clocks is not None or leaf.failure is not None:
            return leaf.clocks
        # Clock construction is paid once per structural leaf, never per input.
        if self.width > 16 or self.width**3 > self.limits.work:
            leaf.failure = 'CLOCK_WORK_BUDGET'
            if self.changed is not None:
                self.changed()
            return None
        clocks, outputs = [], []
        rejected = self.rejected_clocks
        for row in tuple(form for form, _ in leaf.predicates)+identity(self.width):
            key = leaf.matrix, row, self.limits.coefficient_bits
            proof = self.proofs.get(key, _MISSING)
            new = proof is _MISSING
            if not new or key in rejected.entries:
                self.proof_hits += 1
                if new:
                    proof = None
            else:
                self.proof_calls += 1
                proof = certify(leaf.matrix, row, max_bits=self.limits.coefficient_bits)
                if proof is None:
                    shared = self._intern.get(row)
                    if shared is not None:
                        key = leaf.matrix, shared, self.limits.coefficient_bits
                    size = rejected.remember(key, owns_row=shared is None)
                    if size and self.changed is not None:
                        self.changed(size, persisted=False)
            if proof is None:
                leaf.failure = 'NO_SCALAR_CLOCK'
                if self.changed is not None:
                    self.changed()
                return None
            if new:
                size = proof_cost(proof, row)
                if self.bytes+size > self.limits.bytes or (self.ledger is not None and
                        not self.ledger.reserve(0, size)):
                    leaf.failure = 'CLOCK_BYTE_BUDGET'
                    if self.changed is not None:
                        self.changed()
                    return None
                row = self._intern.setdefault(row, row)
                key = leaf.matrix, row, self.limits.coefficient_bits
                proof = _share_clock(proof, self._intern)
                if self.ledger is None:
                    self.proofs[key] = proof
                else:
                    self.ledger.admit_proof(key, proof)
                if self.changed is not None:
                    self.changed(size)
            # Per-word admission is independent of which other word first
            # interned a shared proof, including after session restoration.
            if key not in self._proof_keys:
                size = proof_cost(proof, row)
                if self.bytes+size > self.limits.bytes:
                    leaf.failure = 'CLOCK_BYTE_BUDGET'
                    if self.changed is not None:
                        self.changed()
                    return None
                self.bytes += size
                self._proof_keys.add(key)
            if len(clocks) < len(leaf.predicates):
                clocks.append(proof)
            else:
                outputs.append(proof)
        leaf.clocks, leaf.outputs = tuple(clocks), tuple(outputs)
        leaf.warm = max((clock.warm for clock in (*clocks, *outputs)), default=0)
        if self.changed is not None:
            self.changed(96+8*(len(clocks)+len(outputs)))
        return leaf.clocks

    def export(self):
        states = tuple(1 if leaf.clocks is not None else 2 if leaf.failure is not None else 0
                       for leaf in self.leaves)
        return (2, self.width, self.limits.tuple(),
                tuple(leaf.decisions for leaf in self.leaves), tuple(self.blocked), states)

    def restore(self, data):
        """Validate all original-PC decisions; derived matrices are never trusted."""
        if (not isinstance(data, (tuple, list)) or
                (len(data), data[0]) not in ((5, 1), (6, 2)) or
                data[1] != self.width or tuple(data[2]) != self.limits.tuple()):
            raise ValueError('incompatible L0 cache snapshot')
        if self.nodes or self.leaves or self.blocked:
            raise ValueError('restore requires an empty L0 store')
        for choices in data[3]:
            try:
                leaf = compile_leaf(self.program, self.width, decisions=choices, limits=self.limits)
            except OverflowError as exc:
                raise ValueError('L0 snapshot exceeds symbolic budget') from exc
            # Insert directly from validated decisions; no numeric witness needed.
            link, parent, branch, prefix = self.root, None, None, 0
            while link > 0 and prefix < len(leaf.predicates):
                node = self.nodes[link-1]
                form, positive = leaf.predicates[prefix]
                if node[0] != form:
                    raise ValueError('inconsistent L0 decision tree')
                branch = 2 if positive else 1
                parent, link = node, node[branch]
                prefix += 1
            if link != 0:
                raise ValueError('duplicate or conflicting L0 leaf')
            needed = len(leaf.predicates)-prefix
            size = leaf_cost(leaf)+128*needed
            if (len(self.nodes)+needed > self.limits.nodes or self.bytes+size > self.limits.bytes or
                    self.ledger is not None and not self.ledger.reserve(needed, size)):
                raise ValueError('L0 snapshot exceeds cache budget')
            self.bytes += size
            self._share(leaf)
            self.leaves.append(leaf)
            end = -len(self.leaves)-1
            for form, positive in reversed(leaf.predicates[prefix:]):
                self.nodes.append([form, 0, 0])
                self.nodes[-1][2 if positive else 1] = end
                end = len(self.nodes)
            if parent is None:
                self.root = end
            else:
                parent[branch] = end
        for choices in data[4]:
            link, parent, branch = self.root, None, None
            for positive in choices:
                if type(positive) not in (int, bool) or positive not in (0, 1) or link <= 0:
                    raise ValueError('invalid declined L0 prefix')
                positive = bool(positive)
                node = self.nodes[link-1]
                branch = 2 if positive else 1
                parent, link = node, node[branch]
            if link != 0:
                raise ValueError('conflicting declined L0 prefix')
            self._deny(parent, branch, choices)
        if data[0] == 2:
            if len(data[5]) != len(self.leaves) or any(type(v) is not int or v not in (0, 1, 2)
                                                     for v in data[5]):
                raise ValueError('invalid L0 clock cache states')
            # Reconstruction is a load cost; it never depends on the next
            # input or horizon. A previous decline remains sticky.
            for leaf, state in zip(self.leaves, data[5]):
                if state == 1:
                    if self.clocks_for(leaf) is None:
                        raise ValueError('persisted L0 clock cannot be reconstructed')
                elif state == 2:
                    leaf.failure = 'PERSISTED_DECLINE'
