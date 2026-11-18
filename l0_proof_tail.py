"""Splice canonical v2 proof tables without a second dictionary of IDs."""
from array import array
from bisect import bisect_right
from dataclasses import dataclass
from sys import getsizeof

from d0_binary import Reader, _read_tree, _write_trees, natural, tree_pack, tree_unpack, uint


_STRIDE = 32
_MAX_APPEND = 32


def read(data):
    """Read v2 with sparse table spans. Other valid wire uses ordinary decode."""
    if not data.startswith(b'\x03\x07\x01\x01\x02'):
        return tree_unpack(data), ()
    reader = Reader(data)
    reader.position = 5
    end = len(data)
    fields = [2]
    for _ in range(2):
        item, reader.position = _read_tree(data, reader.position, end)
        fields.append(item)
    bounds = []
    for table in range(4):
        start = reader.position
        if reader.u() != 3:
            raise ValueError('invalid shared L0 proof tables')
        count = reader.u()
        payload = reader.position
        offsets = array('I')
        capture = (offsets, payload, _STRIDE) if table != 3 else None
        value, reader.position = _read_tree(data, start, end, offsets=capture)
        fields.append(value)
        bounds.append((count, payload, reader.position, offsets))
    reader.end()
    return tuple(fields), tuple(bounds)


def pack(snapshot):
    """Record offsets while encoding the canonical writer's output."""
    out = bytearray(b'\x03\x07')
    _write_trees(out, list(reversed(snapshot[:3])))
    bounds = []
    for index, table in enumerate(snapshot[3:]):
        count = len(table)
        out.append(3)
        out.extend(uint(count))
        start = len(out)
        offsets = array('I')
        if index != 3:
            for first in range(0, count, _STRIDE):
                offsets.append(len(out)-start)
                _write_trees(out, list(reversed(table[first:first+_STRIDE])))
        else:
            _write_trees(out, list(reversed(table)))
        bounds.append((count, start, len(out), offsets))
    return bytes(out), tuple(bounds)


def _skip_entry(blob, pos):
    pending = 1
    while pending:
        tag = blob[pos]
        pos += 1
        pending -= 1
        if not tag:
            continue
        count = blob[pos]
        pos += 1
        if count >= 128:
            shift, count = 7, count & 127
            while True:
                byte = blob[pos]
                pos += 1
                count |= (byte & 127) << shift
                if byte < 128:
                    break
                shift += 7
        if tag == 3:
            pending += count
        else:
            pos += count
    return pos


def _table_id(blob, section, encoded):
    count, start, end, positions = section
    found = blob.find(encoded, start, end)
    for _ in range(8):
        if found < 0:
            return count
        # A byte match only counts if it is one complete table entry.
        bucket = bisect_right(positions, found-start)-1
        pos = start+positions[bucket]
        ident = bucket*_STRIDE
        while pos < found:
            pos = _skip_entry(blob, pos)
            ident += 1
        if pos == found and _skip_entry(blob, pos) == found+len(encoded):
            return ident
        found = blob.find(encoded, found+1, end)
    return None


class _AmbiguousEntry(Exception):
    pass


@dataclass(frozen=True, slots=True)
class AppendImage:
    last: tuple
    sections: tuple

    def retained_bytes(self):
        return (getsizeof(self)+getsizeof(self.last)+getsizeof(self.last[0])+getsizeof(self.sections)+
                sum(getsizeof(section)+getsizeof(section[-1])+sum(map(getsizeof,section[:-1]))
                    for section in self.sections))

    def append(self, blob, nodes, size, added):
        if not added or len(added) > _MAX_APPEND:
            return None
        items = sorted(added)
        if items[0][0] <= self.last:
            return None
        # Local encoded keys share the same namespace as old canonical spans.
        # Limit false matches inside integer payloads before using full repack.
        tails = [[], [], [], []]
        admitted = [{}, {}, {}]

        def intern(index, value):
            encoded = tree_pack(value)
            known = admitted[index]
            if encoded in known:
                return known[encoded]
            section = self.sections[index]
            ident = _table_id(blob, section, encoded)
            if ident is None:
                raise _AmbiguousEntry
            if ident == section[0]:
                tail = tails[index]
                ident += len(tail)
                tail.append(encoded)
            known[encoded] = ident
            return ident

        def row(values):
            return intern(0, values)

        try:
            for (m, r, bits), clock in items:
                mid = intern(1, tuple(map(row, m)))
                rid, cid = row(r), 0
                if clock:
                    h, q, factor, bases, drifts = clock
                    refs = h, q, factor, tuple(map(row, bases)), tuple(map(row, drifts))
                    cid = 1+intern(2, refs)
                tails[3].append(tree_pack((mid, rid, bits, cid)))
        except _AmbiguousEntry:
            return None
        header = b'\x03\x07\x01\x01\x02\x01'+natural(nodes)+b'\x01'+natural(size)
        view = memoryview(blob)
        pieces, sections = [header], []
        pos = len(header)
        for index, (section, tail) in enumerate(zip(self.sections, tails)):
            count, start, end, offsets = section
            header = b'\x03'+uint(count+len(tail))
            pos += len(header)
            pieces.extend((header, view[start:end], *tail))
            next_pos = pos+end-start
            if tail and index != 3:
                offsets = array('I', offsets)
                for i, entry in enumerate(tail, count):
                    if i % _STRIDE == 0:
                        offsets.append(next_pos-pos)
                    next_pos += len(entry)
            else:
                next_pos += sum(map(len, tail))
            sections.append((count+len(tail), pos, next_pos, offsets))
            pos = next_pos
        return b''.join(pieces), AppendImage(items[-1][0], tuple(sections))
