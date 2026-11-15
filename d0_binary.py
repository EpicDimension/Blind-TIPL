"""Portable, canonical binary objects for the D0 RAM and SQLite caches."""
import numpy as np
from itertools import chain


# Decoding can expand a two-byte zero or identity payload into a dense matrix.
# This ceiling belongs to SQLite structure and is independent of numeric_budget.
CACHE_MATRIX_CELLS = 1 << 22


def uint(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def natural(value):
    size = (value.bit_length()+7)//8
    return uint(size)+value.to_bytes(size, "little")


def signed(value):
    return natural(2*value if value >= 0 else -2*value-1)


class Reader:
    __slots__ = ("data", "position")

    def __init__(self, data):
        self.data, self.position = data, 0

    def take(self, size):
        end = self.position+size
        if size < 0 or end > len(self.data):
            raise ValueError("truncated D0 cache object")
        out = self.data[self.position:end]
        self.position = end
        return out

    def u(self):
        data, position, size = self.data, self.position, len(self.data)
        if position >= size:
            raise ValueError("truncated D0 cache object")
        byte = data[position]
        position += 1
        if byte < 128:
            self.position = position
            return byte
        out, shift = byte & 127, 7
        while True:
            if position >= size:
                raise ValueError("truncated D0 cache object")
            byte = data[position]
            position += 1
            out |= (byte & 127) << shift
            if byte < 128:
                if not byte:
                    raise ValueError("noncanonical cache integer")
                self.position = position
                return out
            shift += 7

    def n(self):
        size = self.u()
        if not size:
            return 0
        position, end = self.position, self.position+size
        if end > len(self.data):
            raise ValueError("truncated D0 cache object")
        self.position = end
        if not self.data[end-1]:
            raise ValueError("noncanonical cache magnitude")
        return self.data[position] if size == 1 else int.from_bytes(self.data[position:end], "little")

    def s(self):
        value = self.n()
        return -(value//2)-1 if value & 1 else value//2

    def count(self, *, minimum=1, trailer=0, maximum=None):
        count = self.u()
        available = len(self.data)-self.position-trailer
        if count > available//minimum or maximum is not None and count > maximum:
            raise ValueError("invalid D0 cache count")
        return count

    def end(self):
        if self.position != len(self.data):
            raise ValueError("trailing D0 cache data")


def _matrix_array(array, n):
    """Same canonical choices as the scalar encoder, using integer kernels."""
    if array.dtype.kind == 'i' and int(array.min()) < 0:
        raise ValueError("invalid D0 cache matrix")
    prefix = uint(n)
    maximum = int(array.max())
    if not maximum:
        return prefix+b"\0"
    count = int(np.count_nonzero(array))
    if count == n and np.all(array.diagonal() == 1):
        return prefix+b"\1"
    if maximum == 1:
        code = 2
        payload = np.packbits(array, axis=None, bitorder="little").tobytes()
    else:
        code = next(code for code, bits in ((3, 8), (4, 16), (5, 32), (6, 64))
                    if maximum.bit_length() <= bits)
        payload = array.astype("<u"+str(1 << (code-3)), copy=False).tobytes()
    dense = prefix+bytes((code,))+payload
    possible = 3*count < len(payload)
    if possible and code >= 5 and 6*count >= len(payload):
        # Sparse terms contain a gap, a magnitude length and its bytes.
        # This lower bound avoids building a losing sparse candidate for
        # dense 32/64-bit matrices, without changing the chosen encoding.
        lower = 3*count
        for shift in range(8, maximum.bit_length(), 8):
            lower += int(np.count_nonzero(array >= 1 << shift))
            if lower >= len(payload):
                possible = False
                break
    if possible:
        flat, previous = array.ravel(), -1
        pieces = [prefix, b"\x08", uint(count)]
        for position in np.flatnonzero(flat):
            position = int(position)
            pieces.extend((uint(position-previous-1), natural(int(flat[position]))))
            previous = position
        sparse = b"".join(pieces)
        if len(sparse) < len(dense):
            return sparse
    return dense


def matrix_pack(rows):
    n = len(rows)
    if n >= 8:
        try:
            array = np.asarray(rows)
        except (ValueError, OverflowError):
            array = None
        # Float inference near the uint64 boundary and arbitrary precision
        # retain exact scalar conversion. Never round a matrix coefficient.
        if array is not None and array.shape == (n, n) and array.dtype.kind in 'iu':
            return _matrix_array(array, n)
    flat = tuple(map(int, chain.from_iterable(rows)))
    if len(flat) != n*n or any(len(row) != n for row in rows) or min(flat, default=0) < 0:
        raise ValueError("invalid D0 cache matrix")
    prefix = uint(n)
    maximum = max(flat, default=0)
    if not maximum:
        return prefix+b"\0"
    if all(v == (i//n == i % n) for i, v in enumerate(flat)):
        return prefix+b"\1"
    if maximum == 1:
        if n*n <= 64:
            bits = sum(v << i for i, v in enumerate(flat))
            payload = bits.to_bytes((n*n+7)//8, "little")
        else:
            payload = np.packbits(np.asarray(flat, dtype=np.uint8), bitorder="little").tobytes()
        dense = prefix+b"\2"+payload
    else:
        code = next((code for code, bits in ((3, 8), (4, 16), (5, 32), (6, 64))
                     if maximum.bit_length() <= bits), 7)
        if code == 3:
            payload = bytes(flat)
        elif code < 7:
            payload = np.asarray(flat, dtype="<u"+str(1 << (code-3))).tobytes()
        else:
            payload = b"".join(map(natural, flat))
        dense = prefix+uint(code)+payload
    if len(dense)-len(prefix)-1 <= 4:
        return dense  # Even one sparse entry needs at least four bytes.
    count = len(flat)-flat.count(0)
    if 3*count < len(dense)-len(prefix)-1:
        pieces, previous = [prefix, b"\x08", uint(count)], -1
        for i, value in enumerate(flat):
            if value:
                pieces.extend((uint(i-previous-1), natural(value)))
                previous = i
        sparse = b"".join(pieces)
        if len(sparse) < len(dense):
            return sparse
    return dense


def _cache_cells(width):
    if width and width > CACHE_MATRIX_CELLS//width:
        raise ValueError("D0 cache matrix dimensions exceed restore limit")
    return width*width


def _sparse_terms(reader, cells, *, binary=False):
    count, position = reader.count(minimum=3, maximum=cells), -1
    terms = []
    for _ in range(count):
        position += reader.u()+1
        value = reader.n()
        if position >= cells or not value or (binary and value != 1):
            raise ValueError("invalid sparse D0 cache position/value")
        terms.append((position, value))
    reader.end()
    return terms


def matrix_unpack(blob):
    # Up to 64 cells, every sparse gap and count takes one byte.
    if type(blob) is bytes and len(blob) >= 2 and blob[0] <= 8:
        n, code = blob[0], blob[1]
        if len(blob) == 2:
            if code == 0:
                return ((0,)*n,)*n
            if code == 1 and n:
                return tuple((0,)*i+(1,)+(0,)*(n-i-1) for i in range(n))
        if code == 2 and n and len(blob) == 2+(n*n+7)//8:
            bits = int.from_bytes(blob[2:], "little")
            if bits.bit_length() > n*n:
                raise ValueError("nonzero cache padding")
            # Diagonal cells are a geometric series with stride n+1.
            diagonal = ((1 << (n*(n+1)))-1)//((1 << (n+1))-1)
            if not bits or bits == diagonal or 1+3*bits.bit_count() < len(blob)-2:
                raise ValueError("noncanonical D0 matrix encoding")
            return tuple(tuple(bits >> j & 1 for j in range(i, i+n))
                         for i in range(0, n*n, n))
    reader = Reader(blob)
    n, code = reader.u(), reader.u()
    cells = _cache_cells(n)
    payload = len(blob)-reader.position
    reencode = True
    if code <= 1:
        reader.end()
        if code == 0:
            return ((0,)*n,)*n
        if not n:
            raise ValueError("noncanonical D0 matrix encoding")
        return tuple((0,)*i+(1,)+(0,)*(n-i-1) for i in range(n))
    elif code == 2:
        data = reader.take((cells+7)//8)
        if cells % 8 and data[-1] >> (cells % 8):
            raise ValueError("nonzero cache padding")
        flat = tuple((data[i//8] >> (i % 8)) & 1 for i in range(cells))
    elif 3 <= code <= 6:
        size = 1 << (code-3)
        array = np.frombuffer(reader.take(cells*size), dtype="<u"+str(size))
        flat = tuple(map(int, array))
        if cells <= 16:
            maximum, count = max(flat, default=0), cells-flat.count(0)
            # Here the sparse count, gaps and magnitude lengths fit one byte.
            sparse = 1+2*count+sum((value.bit_length()+7)//8 for value in flat if value)
            if sparse < payload:
                raise ValueError("noncanonical D0 matrix encoding")
            reencode = False
        else:
            maximum, count = int(array.max(initial=0)), int(np.count_nonzero(array))
            reencode = 1+3*count < payload
        if maximum < (2 if size == 1 else 1 << (4*size)):
            raise ValueError("noncanonical D0 matrix encoding")
    elif code == 7:
        if cells > len(blob)-reader.position:
            raise ValueError("truncated D0 cache magnitude matrix")
        flat = tuple(reader.n() for _ in range(cells))
    elif code == 8:
        terms = _sparse_terms(reader, cells)
        count = len(terms)
        maximum = max((value for _, value in terms), default=0)
        bits = maximum.bit_length()
        if not maximum or maximum == 1 and count == n and all(pos % (n+1) == 0 for pos, _ in terms):
            raise ValueError("noncanonical D0 matrix encoding")
        if bits == 1:
            dense = (cells+7)//8
        elif bits <= 64:
            dense = cells*next(size for size in (1, 2, 4, 8) if bits <= 8*size)
        else:
            lengths = ((value.bit_length()+7)//8 for _, value in terms)
            dense = cells-count+sum(size+len(uint(size)) for size in lengths)
        if payload >= dense:
            raise ValueError("noncanonical D0 matrix encoding")
        reencode = False
        flat = [0]*cells
        for position, value in terms:
            flat[position] = value
    else:
        raise ValueError("unknown D0 matrix encoding")
    reader.end()
    rows = tuple(tuple(flat[i*n:(i+1)*n]) for i in range(n))
    if reencode and matrix_pack(rows) != blob:
        raise ValueError("noncanonical D0 matrix encoding")
    return rows


def _support_positions(columns):
    n = len(columns)
    for j, column in enumerate(columns):
        while column:
            bit = column & -column
            yield (bit.bit_length()-1)*n+j
            column ^= bit


def support_pack(columns):
    """Encode bit columns as the canonical row-major binary matrix."""
    n = len(columns)
    if any(column < 0 or column.bit_length() > n for column in columns):
        raise ValueError("invalid D0 support column")
    prefix = uint(n)
    count = sum(map(int.bit_count, columns))
    if not count:
        return prefix+b"\0"
    if count == n and all(col == 1 << i for i, col in enumerate(columns)):
        return prefix+b"\1"
    dense_size = (n*n+7)//8
    if 3*count < dense_size:
        pieces, previous = [uint(count)], -1
        for position in sorted(_support_positions(columns)):
            pieces.extend((uint(position-previous-1), b"\1\1"))
            previous = position
        sparse = b"".join(pieces)
        if len(sparse) < dense_size:
            return prefix+b"\x08"+sparse
    if n < 8:
        mask = sum(1 << position for position in _support_positions(columns))
        dense = mask.to_bytes(dense_size, "little")
    else:
        stride = (n+7)//8
        raw = b"".join(c.to_bytes(stride, "little") for c in columns)
        packed = np.frombuffer(raw, dtype=np.uint8).reshape(n, stride)
        rows = np.unpackbits(packed, axis=1, count=n, bitorder="little").T
        dense = np.packbits(rows, axis=None, bitorder="little").tobytes()
    return prefix+b"\2"+dense


def support_unpack(blob):
    """Recover validated binary columns without materializing integer rows."""
    reader = Reader(blob)
    n, code = reader.u(), reader.u()
    cells = _cache_cells(n)
    payload = len(blob)-reader.position
    if code == 0:
        reader.end()
        return (0,)*n
    elif code == 1:
        reader.end()
        if not n:
            raise ValueError("noncanonical D0 support")
        return tuple(1 << i for i in range(n))
    elif code == 2:
        data = reader.take((cells+7)//8)
        if cells % 8 and data[-1] >> (cells % 8):
            raise ValueError("nonzero cache padding")
        if n < 8:
            columns = [0]*n
            mask = int.from_bytes(data, "little")
            while mask:
                bit = mask & -mask
                i, j = divmod(bit.bit_length()-1, n)
                columns[j] |= 1 << i
                mask ^= bit
            columns = tuple(columns)
        else:
            rows = np.unpackbits(np.frombuffer(data, dtype=np.uint8), count=cells,
                                 bitorder="little").reshape(n, n)
            packed = np.packbits(rows.T, axis=1, bitorder="little")
            columns = tuple(int.from_bytes(c, "little") for c in packed)
    elif code == 8:
        terms = _sparse_terms(reader, cells, binary=True)
        if (not terms or payload >= (cells+7)//8 or
                len(terms) == n and all(pos % (n+1) == 0 for pos, _ in terms)):
            raise ValueError("noncanonical D0 support")
        columns = [0]*n
        for position, _ in terms:
            i, j = divmod(position, n)
            columns[j] |= 1 << i
        columns = tuple(columns)
    else:
        raise ValueError("nonbinary D0 support")
    reader.end()
    if code == 2:
        count = sum(map(int.bit_count, columns))
        if not count or count == n and all(column == 1 << i for i, column in enumerate(columns)):
            raise ValueError("noncanonical D0 support")
        if 1+3*count < payload and support_pack(columns) != blob:
            raise ValueError("noncanonical D0 support")
    return columns


def vector(values):
    return uint(len(values))+b"".join(b"\0" if v is None else b"\1"+signed(v) for v in values)


def read_vector(reader, maximum=None):
    values = []
    for _ in range(reader.count(maximum=maximum)):
        present = reader.u()
        if present > 1:
            raise ValueError("invalid D0 coefficient flag")
        values.append(reader.s() if present else None)
    return tuple(values)


def tree_pack(value):
    """Declarative integers/tuples/None; iterative even for very deep DAGs."""
    out = bytearray()
    _write_trees(out, [value])
    return bytes(out)


def _write_trees(out, pending):
    append, extend = out.append, out.extend
    while pending:
        item = pending.pop()
        kind = type(item)
        if kind is int:
            if item >= 0:
                append(1)
            else:
                append(2)
                item = -item-1
            if not item:
                append(0)
            elif item < 256:
                append(1)
                append(item)
            elif item < 65536:
                append(2)
                append(item & 255)
                append(item >> 8)
            else:
                extend(natural(item))
        elif item is None:
            append(0)
        elif kind is not tuple and isinstance(item, int):
            append(1 if item >= 0 else 2)
            extend(natural(item if item >= 0 else -item-1))
        elif kind is tuple or isinstance(item, tuple):
            append(3)
            count = len(item)
            if count < 128:
                append(count)
            else:
                extend(uint(count))
            pending.extend(reversed(item))
        else:
            raise TypeError("a D0 tree contains only integers, tuples and None")


def tree_unpack(data):
    value, position = _read_tree(data, 0, len(data))
    if position != len(data):
        raise ValueError("trailing D0 cache data")
    return value


def tree_fields(data, count):
    """Decode a fixed top-level tuple and return the ends of its fields."""
    reader = Reader(data)
    if reader.u() != 3 or reader.u() != count:
        raise ValueError("invalid D0 tree tuple")
    position, length = reader.position, len(data)
    values, ends = [], [position]
    for _ in range(count):
        value, position = _read_tree(data, position, length)
        values.append(value)
        ends.append(position)
    if position != length:
        raise ValueError("trailing D0 cache data")
    return tuple(values), ends


def _read_tree(data, position, length, *, offsets=None):
    stack = []
    if offsets is not None:
        index, start, stride = offsets
        counter = 0
    while True:
        if offsets is not None and len(stack) == 1:
            if counter % stride == 0:
                index.append(position-start)
            counter += 1
        if position >= length:
            raise ValueError("truncated D0 tree")
        tag = data[position]
        position += 1
        if tag == 0:
            value = None
        elif tag > 3:
            raise ValueError("unknown D0 tree tag")
        else:
            # Lengths are usually one-byte ULEB; avoid a Reader allocation and
            # several tiny byte slices for every integer in a large snapshot.
            if position >= length:
                raise ValueError("truncated D0 tree")
            byte = data[position]
            position += 1
            count = byte & 127
            if byte >= 128:
                shift = 7
                while True:
                    if position >= length:
                        raise ValueError("truncated D0 tree")
                    byte = data[position]
                    position += 1
                    count |= (byte & 127) << shift
                    if byte < 128:
                        if not byte:
                            raise ValueError("noncanonical cache integer")
                        break
                    shift += 7
            if tag == 3:
                if count:
                    if count > length-position:
                        raise ValueError("truncated D0 tree tuple")
                    stack.append([count, []])
                    continue
                value = ()
            else:
                end = position+count
                if end > length:
                    raise ValueError("truncated D0 tree")
                if count:
                    if not data[end-1]:
                        raise ValueError("noncanonical cache magnitude")
                    value = data[position] if count == 1 else int.from_bytes(data[position:end], "little")
                else:
                    value = 0
                position = end
                if tag == 2:
                    value = -value-1
        while stack:
            frame = stack[-1]
            frame[1].append(value)
            frame[0] -= 1
            if frame[0]:
                break
            value = tuple(frame[1])
            stack.pop()
        else:
            return value, position


def fingerprint(data):
    value = 14695981039346656037
    for byte in data:
        value = ((value ^ byte)*1099511628211) & ((1 << 64)-1)
    return value.to_bytes(8, "little")
