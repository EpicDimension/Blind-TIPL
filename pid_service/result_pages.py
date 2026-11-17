"""Read compiler output ranges from the existing canonical result JSON."""

from io import StringIO
import json
import re
from struct import Struct, pack


INDEX_THRESHOLD = 64 << 10
STRIDE = 4096
_STREAMS = ("stdout", "stderr")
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


def _read_stream(index, read_range, table, length, start, limit):
    if start is None or start >= length:
        return "", None
    end = min(start + limit, length)
    first, last = start // STRIDE, (end + STRIDE - 1) // STRIDE
    lower, = _OFFSET.unpack_from(index, table + first * _OFFSET.size)
    upper, = _OFFSET.unpack_from(index, table + last * _OFFSET.size)
    base = first * STRIDE
    span = min(last * STRIDE, length) - base
    if not span <= upper - lower <= span * 12:
        raise RuntimeError("invalid result page offsets")
    decoded = json.loads('"' + read_range(lower, upper) + '"')
    if len(decoded) != span:
        raise RuntimeError("invalid result page text")
    return decoded[start - base:end - base], end if end < length else None


def decode_result_page(index, read_range, stdout_offset, stderr_offset, limit):
    """Decode only the complete indexed blocks that intersect this page."""
    if len(index) < _HEADER.size:
        raise RuntimeError("invalid result page index")
    version, stdout_length, stderr_length = _HEADER.unpack_from(index)
    stderr_table = _HEADER.size + _table_size(stdout_length)
    metadata_start = stderr_table + _table_size(stderr_length)
    if version != _VERSION or metadata_start >= len(index):
        raise RuntimeError("invalid result page index")

    page = json.loads(index[metadata_start:])
    page["stdout"], page["stdout_next_offset"] = _read_stream(
        index, read_range, _HEADER.size, stdout_length, stdout_offset, limit)
    page["stderr"], page["stderr_next_offset"] = _read_stream(
        index, read_range, stderr_table, stderr_length, stderr_offset, limit)
    return page
