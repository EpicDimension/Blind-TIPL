"""Exact decimal conversion without changing Python's process-wide limit."""

import sys


def _chunk_digits():
    # Python 3.10 patch versions that expose this limit have the same getter
    # as 3.11. Conversions below the minimum limit keep using the builtins.
    getter = getattr(sys, 'get_int_max_str_digits', None)
    return min(4000, getter() or 4000) if getter is not None else 4000


def is_decimal(text):
    return text.isascii() and text.isdecimal()


def _natural(value):
    return type(value) is int and value >= 0


def parse_decimal(text):
    if not is_decimal(text):
        raise ValueError("expected a nonnegative decimal integer")
    try:
        return int(text)
    except ValueError:  # Python's limit on decimal conversions.
        width = _chunk_digits()

    text = text.lstrip("0")
    if not text:
        return 0
    # The right half's width is preserved even when it starts with zeros.
    powers = {}

    def read(start, end):
        size = end-start
        if size <= width:
            return int(text[start:end])
        right = (size//width//2 or 1)*width
        split = end-right
        power = powers.get(right)
        if power is None:
            powers[right] = power = 10**right
        return read(start, split)*power+read(split, end)

    return read(0, len(text))


def format_decimal(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    try:
        return str(value)
    except ValueError:
        width = _chunk_digits()

    # Find a power of the chunk base slightly larger than value, then use
    # those same powers to bisect the output. Omit the leading zero padding.
    powers = [10**width]
    while powers[-1] <= value:
        powers.append(powers[-1]*powers[-1])
    output = []

    def write(part, level, padded):
        if not level:
            digits = str(part)
            output.append(digits.zfill(width) if padded else digits)
            return
        left, right = divmod(part, powers[level-1])
        if left or padded:
            write(left, level-1, padded)
        write(right, level-1, bool(left or padded))

    write(value, len(powers)-1, False)
    return "".join(output)


def _supervised_decimal_io():
    """Use GMP for large decimals only inside the supervised console worker."""
    from functools import cache

    @cache
    def optional_mpz():
        try:
            from gmpy2 import mpz
        except ImportError:
            return None
        return mpz

    def parse(text):
        if len(text) >= 2048 and is_decimal(text):
            mpz = optional_mpz()
            if mpz is not None:
                return int(mpz(text, 10))
        return parse_decimal(text)

    def display(value):
        if type(value) is int and value.bit_length() >= 6144 and value >= 0:
            mpz = optional_mpz()
            if mpz is not None:
                return str(mpz(value))
        return format_decimal(value)

    return parse, display
