"""Read compiler output ranges from the existing canonical result JSON."""

from io import StringIO
import json
import re
from struct import Struct, pack


INDEX_THRESHOLD = 64 << 10
STRIDE = 4096
_STREAMS = ("stdout", "stderr")
_PLAIN_OUTPUT = bytes(value for value in range(32, 127) if value not in (34, 92)) + b"\n"
_VERSION = b"PRP1"
_HEADER = Struct("<4sII")
_OFFSET = Struct("<I")
_SURROGATE_PAIR = re.compile(r"[\ud800-\udbff][\udc00-\udfff]")
_encode_json = json.JSONEncoder(ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode


def json_object(value):
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return _encode_json(value)


def _canonical_text(text):
    # The JSON decoder combines adjacent surrogate escapes, even when the
    # input str used two code points explicitly. Index the decoded positions.
    if not text.isascii() and _SURROGATE_PAIR.search(text):
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
    return text


def encode_indexed_result(result):
    """Return the canonical JSON and, for large results, offsets into its streams."""
    if not isinstance(result, dict):
        raise ValueError("expected a JSON object")
    stdout, stderr = result.get("stdout"), result.get("stderr")
    if (not isinstance(stdout, str) or not isinstance(stderr, str)
            or len(stdout) + len(stderr) < INDEX_THRESHOLD):
        return json_object(result), None

    metadata = _encode_json({name: value for name, value in result.items() if name not in _STREAMS})
    if len(metadata) >= INDEX_THRESHOLD:
        return json_object(result), None
    stdout, stderr = _canonical_text(stdout), _canonical_text(stderr)
    streams = dict(zip(_STREAMS, (stdout, stderr)))
    offsets = {}
    encoded = StringIO()
    encoded.write("{")
    for index, name in enumerate(sorted(result)):
        if index:
            encoded.write(",")
        encoded.write(_encode_json(name))
        encoded.write(":")
        if name not in streams:
            encoded.write(_encode_json(result[name]))
            continue
        stream, positions = streams[name], []
        encoded.write('"')
        for char_index in range(0, len(stream), STRIDE):
            positions.append(encoded.tell())
            encoded.write(_encode_json(stream[char_index:char_index + STRIDE])[1:-1])
        positions.append(encoded.tell())
        encoded.write('"')
        offsets[name] = pack(f"<{len(positions)}I", *positions)
    encoded.write("}")
    index = _HEADER.pack(_VERSION, len(stdout), len(stderr))
    return encoded.getvalue(), index + offsets["stdout"] + offsets["stderr"] + metadata.encode("ascii")


def _matches(encoded, fragment, position):
    if isinstance(encoded, bytes):
        fragment = fragment.encode("ascii")
    return encoded.startswith(fragment, position)


def _plain_output_index(encoded, result):
    # The decoded strings only contain literal printable ASCII or newline.
    # Every noncanonical escape for those characters is longer than the
    # canonical byte sequence, so verify the raw closing quote at its offset.
    stdout, stderr = result.get("stdout"), result.get("stderr")
    if not isinstance(stdout, str) or not isinstance(stderr, str) or len(stdout) + len(stderr) < INDEX_THRESHOLD:
        return None
    if not stdout.isascii() or not stderr.isascii():
        return None
    metadata = _encode_json({name: value for name, value in result.items() if name not in _STREAMS}).encode("ascii")
    if len(metadata) >= INDEX_THRESHOLD or not encoded.isascii():
        return None

    offsets = {}
    position = 0
    for index, name in enumerate(sorted(result)):
        prefix = ("," if index else "{") + _encode_json(name) + ":"
        value = result[name]
        if name not in _STREAMS:
            prefix += _encode_json(value)
        else:
            prefix += '"'
        if not _matches(encoded, prefix, position):
            return None
        position += len(prefix)
        if name not in _STREAMS:
            continue
        if value.encode("ascii").translate(None, _PLAIN_OUTPUT):
            return None
        stream_start = position
        positions = []
        for at in range(0, len(value), STRIDE):
            positions.append(position)
            position += min(len(value) - at, STRIDE) + value.count("\n", at, at + STRIDE)
        positions.append(position)
        quote = b'"' if isinstance(encoded, bytes) else '"'
        if encoded.find(quote, stream_start, position + 1) != position:
            return None
        position += 1
        offsets[name] = pack(f"<{len(positions)}I", *positions)
    if not _matches(encoded, "}", position) or position + 1 != len(encoded):
        return None
    return _HEADER.pack(_VERSION, len(stdout), len(stderr)) + offsets["stdout"] + offsets["stderr"] + metadata


def index_existing_result(encoded, result):
    """Index validated native/legacy JSON while preserving exact persisted bytes."""
    if len(encoded) < INDEX_THRESHOLD:
        return None
    if isinstance(result, dict):
        index = _plain_output_index(encoded, result)
        if index is not None:
            return index
    canonical, index = encode_indexed_result(result)
    if index is not None and (canonical.encode("ascii") if isinstance(encoded, bytes) else canonical) == encoded:
        return index
    return None

def slice_result(result, stdout_offset, stderr_offset, limit):
    """Return a page of a result already in memory, leaving it intact."""
    if result is None:
        return None
    page = dict(result)
    for stream, start in zip(_STREAMS, (stdout_offset, stderr_offset)):
        text = result.get(stream)
        text = _canonical_text(text) if start is not None and isinstance(text, str) else ""
        end = None if start is None else start + limit
        page[stream] = "" if start is None else text[start:end]
        page[f"{stream}_next_offset"] = end if end is not None and end < len(text) else None
    return page


def _table_size(stream_length):
    # One starting offset per block, then the position after the last block.
    return ((stream_length + STRIDE - 1) // STRIDE + 1) * _OFFSET.size


def _stream_range(index, table, length, start, limit):
    if start is None or start >= length:
        return None
    end = min(start + limit, length)
    first, last = start // STRIDE, (end + STRIDE - 1) // STRIDE
    lower, = _OFFSET.unpack_from(index, table + first * _OFFSET.size)
    upper, = _OFFSET.unpack_from(index, table + last * _OFFSET.size)
    base = first * STRIDE
    span = min(last * STRIDE, length) - base
    if not span <= upper - lower <= span * 12:
        raise RuntimeError("invalid result page offsets")
    return (lower, upper), span, start - base, end - base, end if end < length else None


def _read_stream(section, fragment):
    if section is None:
        return "", None
    _, span, start, end, next_offset = section
    decoded = json.loads('"' + fragment + '"')
    if len(decoded) != span:
        raise RuntimeError("invalid result page text")
    return decoded[start:end], next_offset


def decode_result_page(index, read_range, stdout_offset, stderr_offset, limit):
    """Decode only the complete indexed blocks that intersect this page."""
    def read_ranges(ranges):
        return tuple(None if bounds is None else read_range(*bounds) for bounds in ranges)

    return decode_result_ranges(index, read_ranges, stdout_offset, stderr_offset, limit)


def decode_result_ranges(index, read_ranges, stdout_offset, stderr_offset, limit):
    """Allow the store to retrieve both requested fragments in one operation."""
    if len(index) < _HEADER.size:
        raise RuntimeError("invalid result page index")
    version, stdout_length, stderr_length = _HEADER.unpack_from(index)
    stderr_table = _HEADER.size + _table_size(stdout_length)
    metadata_start = stderr_table + _table_size(stderr_length)
    if version != _VERSION or metadata_start >= len(index):
        raise RuntimeError("invalid result page index")

    page = json.loads(index[metadata_start:])
    sections = (
        _stream_range(index, _HEADER.size, stdout_length, stdout_offset, limit),
        _stream_range(index, stderr_table, stderr_length, stderr_offset, limit),
    )
    ranges = tuple(None if section is None else section[0] for section in sections)
    fragments = read_ranges(ranges) if any(ranges) else (None, None)
    for stream, section, fragment in zip(_STREAMS, sections, fragments, strict=True):
        page[stream], page[f"{stream}_next_offset"] = _read_stream(section, fragment)
    return page
