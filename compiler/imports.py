"""Resolve and read source imports within the importing file's directory."""

from pathlib import Path, PureWindowsPath
from stat import S_ISREG

from .syntax import CompileError


def resolve_import(importer, token):
    """Return the checked physical path of a relative import."""
    text = token.text
    if len(text) < 2 or not (text.startswith('"') and text.endswith('"')):
        raise CompileError('expected a quoted import path, e.g. import "library/script.xd"', token)
    relative = text[1:-1].replace("\\", "/")
    if relative.startswith("/") or PureWindowsPath(relative).drive:
        raise CompileError("import paths must be relative to the importing file's directory", token)
    parts = [part for part in relative.split("/") if part and part != "."]
    if ".." in parts:
        raise CompileError("import paths cannot contain '..'; use a file in this directory or a subdirectory",
                           token)
    if not parts or relative.rsplit("/", 1)[-1] in ("", ".") or any(
        part.endswith((".", " ")) or PureWindowsPath(part).is_reserved() or
        any(ord(char) < 32 or char in '<>:"|?*' for char in part)
        for part in parts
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


def read_import(target, token):
    """Read a checked import target as UTF-8, accepting a leading BOM."""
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
