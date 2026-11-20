"""Validation shared by the gateway, clients and execution slots."""

import json
from hashlib import sha256
from pathlib import PurePosixPath

from compiler.imports import _windows_reserved
from compiler.syntax import _TOKEN


REQUEST_BYTES = 1 << 20
OUTPUT_BYTES = 8 << 20
RESULT_BYTES = 3 * OUTPUT_BYTES
RESULT_PAGE_LENGTH = 4096
MAX_RESULT_PAGE_LENGTH = 8192
RESULT_PAGE_BYTES = 256 << 10
MAX_FILES = 256
IDENTIFIER_LENGTH = 128
_TERMINAL = frozenset(("succeeded", "failed", "cancelled"))


def encode(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def identifier(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= IDENTIFIER_LENGTH
            or any(not char.isascii() or not (char.isalnum() or char in "._-") for char in value)):
        raise ValueError("invalid identifier")
    return value


def job_id_segment(value):
    value = identifier(value)
    if value in (".", ".."):
        raise ValueError("invalid identifier")
    return value


def secret_digest(secret):
    if (not isinstance(secret, str) or not 1 <= len(secret) <= 512
            or any(not 33 <= ord(char) <= 126 for char in secret)):
        raise ValueError("invalid bearer token")
    return sha256(secret.encode("ascii")).digest()


def bundle_path(name):
    if not isinstance(name, str) or not name or len(name) > 240 or "\\" in name:
        raise ValueError("bundle paths must be relative and use '/'")
    parts = name.split("/")
    if any(not part or part in (".", "..") or _windows_reserved(part) for part in parts):
        raise ValueError("invalid bundle path")
    return PurePosixPath(*parts)


def validate_bundle(payload):
    if not isinstance(payload, dict) or payload.keys() - {"entry", "files", "optimize"}:
        raise ValueError("expected a script bundle")
    entry, files = payload.get("entry"), payload.get("files")
    optimize = payload.get("optimize", True)
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or type(optimize) is not bool:
        raise ValueError("invalid bundle files or optimization flag")
    bundle_path(entry)
    if entry not in files:
        raise ValueError("entry is missing from the bundle")
    canonical = set()
    for name, source in files.items():
        key = bundle_path(name).as_posix().casefold()
        try:
            name.encode("utf-8")
        except UnicodeError as error:
            raise ValueError("bundle filenames must be UTF-8") from error
        if key in canonical or not isinstance(source, str):
            raise ValueError("duplicate filename or invalid source")
        canonical.add(key)
        try:
            source.encode("utf-8")
        except UnicodeError as error:
            raise ValueError("bundle sources must be UTF-8") from error
    if any(parent.as_posix() in canonical for name in canonical for parent in PurePosixPath(name).parents):
        raise ValueError("a bundle file cannot also be a directory")
    validated = {"entry": entry, "files": files, "optimize": optimize}
    if len(encode(validated)) > REQUEST_BYTES:
        raise ValueError("script bundle exceeds the request limit")
    return validated


def is_terminal(state):
    return state in _TERMINAL


def affinity_key(payload):
    """A scheduling hint. The compiler still interprets the original bundle."""
    digest = sha256(encode((payload["entry"], payload["optimize"])))
    for name, source in sorted(payload["files"].items()):
        digest.update(encode(name))
        definition = False
        braces = 0
        previous = ""
        for match in _TOKEN.finditer(source):
            token = match[0]
            if token.isspace() or token.startswith("#"):
                continue
            if token == "program" and not braces:
                definition = True
            elif definition and token == "{":
                braces += 1
            elif braces and token == "}":
                braces -= 1
                definition = bool(braces)
            elif not definition and previous != "." and token.isascii() and token.isdecimal():
                token = "\0"
            digest.update(token.encode("utf-8"))
            digest.update(b"\xff")
            previous = token
        digest.update(b"\xfe")
    return digest.digest()


def status(job):
    return {key: value for key, value in job.items() if key not in ("attempt", "worker", "payload", "result")}
