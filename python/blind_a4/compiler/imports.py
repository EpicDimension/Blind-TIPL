"""Resolve and read source imports strictly within the importing file's directory."""

import ntpath
from pathlib import Path
from stat import S_ISREG

from .syntax import CompileError, Token

_DEVICE_NAMES = frozenset(
    ("CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$")
    + tuple(prefix + number for prefix in ("COM", "LPT") for number in "123456789\u00b9\u00b2\u00b3")
)


def _legacy_windows_reserved(name: str) -> bool:
    return (
        name.endswith((".", " "))
        or any(ord(char) < 32 or char in '<>:"|?*' for char in name)
        or name.partition(".")[0].rstrip(" ").upper() in _DEVICE_NAMES
    )


def _windows_reserved(name: str) -> bool:
    isreserved = getattr(ntpath, "isreserved", None)
    if isreserved is None:
        return _legacy_windows_reserved(name)
    return isreserved("./" + name)


def resolve_import(importer: Path | None, token: Token) -> Path:
    text = token.text
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        raise CompileError('expected a quoted import path, e.g. import "library/script.xd"', token)
    relative = text[1:-1].replace("\\", "/")
    if relative.startswith("/") or ntpath.splitdrive(relative)[0]:
        raise CompileError("import paths must be relative to the importing file's directory", token)
    parts = [part for part in relative.split("/") if part and part != "."]
    if ".." in parts:
        raise CompileError(
            "import paths cannot contain '..'; use a file in this directory or a subdirectory",
            token,
        )
    if (
        not parts
        or relative.rsplit("/", 1)[-1] in ("", ".")
        or any(map(_windows_reserved, parts))
    ):
        raise CompileError(f"invalid import file path {text}", token)
    if importer is None:
        raise CompileError("imports require a script file; pass its path instead of stdin", token)

    try:
        directory = Path(importer).resolve().parent
        target = directory
        for part in parts:
            target = (target / part).resolve()
            if not target.is_relative_to(directory):
                raise CompileError("import path leaves the importing file's directory through a link", token)
    except CompileError:
        raise
    except (OSError, RuntimeError, ValueError) as error:
        raise CompileError(f"cannot resolve import {text}", token) from error
    return target


def read_import(target: Path, token: Token) -> str:
    try:
        if not S_ISREG(target.stat().st_mode):
            raise CompileError(f"import path {token.text} must name a regular file", token)
        return target.read_text(encoding="utf-8-sig")
    except FileNotFoundError as error:
        raise CompileError(f"import file {token.text} does not exist", token) from error
    except UnicodeError as error:
        raise CompileError(f"import file {token.text} must be UTF-8", token) from error
    except OSError as error:
        raise CompileError(f"cannot read import file {token.text}", token) from error
