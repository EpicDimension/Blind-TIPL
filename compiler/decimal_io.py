"""Exact decimal conversion without changing Python's process-wide limit."""

_CHUNK_DIGITS = 9
_CHUNK_BASE = 10**_CHUNK_DIGITS


def is_decimal(text):
    return text.isascii() and text.isdecimal()


def parse_decimal(text):
    if not is_decimal(text):
        raise ValueError("expected a nonnegative decimal integer")
    try:
        return int(text)
    except ValueError:  # Python's limit on decimal conversions.
        value = 0
        for start in range(0, len(text), _CHUNK_DIGITS):
            chunk = text[start:start + _CHUNK_DIGITS]
            value = value * 10**len(chunk) + int(chunk)
        return value


def format_decimal(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    try:
        return str(value)
    except ValueError:
        chunks = []
        while value >= _CHUNK_BASE:
            value, chunk = divmod(value, _CHUNK_BASE)
            chunks.append(f"{chunk:0{_CHUNK_DIGITS}d}")
        return str(value) + "".join(reversed(chunks))
