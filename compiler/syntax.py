"""Shared lexer and source diagnostics for the three source forms."""

import re
from dataclasses import dataclass

from .decimal_io import is_decimal

BASE64_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$abcdefghijklmnopqrstuvwxyz_"
_NAME_CHARS = re.escape(BASE64_ALPHABET)
_NAME = re.compile(rf"[{_NAME_CHARS}]+")
_PROGRAM_NAME = re.compile(rf"\$[{_NAME_CHARS}]+")
_TOKEN = re.compile(rf'"[^"\r\n]*"|\#[^\r\n]*|[{_NAME_CHARS}]+|\r\n|[\r\n]|[^\S\r\n]+|.')


def is_name(text):
    return _NAME.fullmatch(text) is not None


def is_program_name(text):
    return _PROGRAM_NAME.fullmatch(text) is not None


@dataclass(frozen=True, slots=True)
class Token:
    text: str
    line: int
    column: int
    source_name: str | None = None

    @property
    def location(self):
        coordinates = f"{self.line}:{self.column}"
        return f"{self.source_name}:{coordinates}" if self.source_name is not None else coordinates


class CompileError(ValueError):
    def __init__(self, message, token):
        self.message = message
        self.line, self.column = token.line, token.column
        self.source_name = token.source_name
        super().__init__(f"{token.location}: {message}")


def _scan(source, source_name):
    line, column = 1, 1
    for match in _TOKEN.finditer(source):
        text = match[0]
        if text[0] in "\r\n":
            line, column = line + 1, 1
            continue
        if not text.startswith("#") and not text.isspace():
            yield Token(text, line, column, source_name)
        column += len(text)
    yield Token("", line, column, source_name)


class Tokens:
    def __init__(self, source, source_name=None):
        self._tokens = iter(_scan(source, source_name))
        self._pending = [next(self._tokens)]
        self.previous = None

    def peek(self, ahead=0):
        while len(self._pending) <= ahead and self._pending[-1].text:
            self._pending.append(next(self._tokens))
        return self._pending[min(ahead, len(self._pending) - 1)]

    def take(self):
        token = self.peek()
        if token.text:
            self.previous = token
            self._pending.pop(0)
            if not self._pending:
                self._pending.append(next(self._tokens))
        return token

    def accept(self, text):
        if self.peek().text == text:
            return self.take()
        return None

    def expect(self, text):
        token = self.accept(text)
        if token is None:
            expected = repr(text) if text else "end of input"
            raise CompileError(f"expected {expected}", self.peek())
        return token
