"""Validate and execute `.xd` scripts directly against the Rust `Pool`."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .expressions import compile_parsed_expression, expression_width, read_expression
from .imports import read_import, resolve_import
from .programs import read_program
from .syntax import CompileError, Token, Tokens, is_program_name


@dataclass(slots=True)
class _Source:
    tokens: Tokens
    path: Path | None
    scope: int
    imported_at: Token | None = None
    programs: dict = field(default_factory=dict)
    globals: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Expression:
    start: Token
    scope: int
    target: str | None
    actions: tuple


def _statement_boundary(tokens: Tokens) -> None:
    following, previous = tokens.peek(), tokens.previous
    if (
        following.text
        and previous is not None
        and following.line == previous.line
        and following.column == previous.column + len(previous.text)
    ):
        raise CompileError("expected whitespace between script statements", following)


def _import_programs(scope: _Source, programs: dict, token: Token) -> None:
    for name in programs:
        if name in scope.globals:
            raise CompileError(f"imported program {name!r} conflicts with a global", token)
    scope.programs.update(programs)


def _validate(source: str, path: Path | None) -> list[_Expression]:
    source_name = str(path) if path is not None else "<stdin>"
    stack = [_Source(Tokens(source, source_name), path, 0)]
    active = {path} if path is not None else set()
    libraries: dict = {}
    definitions: dict = {}
    expressions: list[_Expression] = []
    scopes = 1

    while stack:
        current = stack[-1]
        tokens = current.tokens
        start = tokens.peek()
        if not start.text:
            stack.pop()
            if stack:
                active.remove(current.path)
                if current.programs:
                    libraries[current.path] = current.programs
                    _import_programs(stack[-1], current.programs, current.imported_at)
            continue
        if start.text == "program":
            name, program = read_program(tokens)
            if name.text in definitions:
                earlier = definitions[name.text]
                raise CompileError(
                    f"duplicate program {name.text!r} (first at {earlier.location})", name
                )
            if name.text in current.globals:
                raise CompileError(f"program {name.text!r} conflicts with a global", name)
            definitions[name.text] = name
            current.programs[name.text] = program
        elif start.text == "import":
            tokens.take()
            location = tokens.take()
            imported = resolve_import(current.path, location)
            _statement_boundary(tokens)
            if imported in active:
                chain = " -> ".join(str(frame.path) for frame in stack)
                raise CompileError(f"import cycle: {chain} -> {imported}", location)
            programs = libraries.get(imported)
            if programs is not None:
                _import_programs(current, programs, start)
                continue
            text = read_import(imported, location)
            active.add(imported)
            stack.append(_Source(Tokens(text, str(imported)), imported, scopes, start))
            scopes += 1
            continue
        else:
            target = None
            if tokens.peek(1).text == "=":
                if not is_program_name(start.text):
                    raise CompileError("expected a global name starting with '$'", start)
                if start.text in current.programs:
                    raise CompileError(f"global {start.text!r} conflicts with a program", start)
                target = tokens.take().text
                tokens.take()
            actions = read_expression(tokens, current.programs, current.globals)
            if target is not None:
                current.globals[target] = expression_width(actions)
            expressions.append(_Expression(start, current.scope, target, actions))
        _statement_boundary(tokens)
    return expressions


def run_script(
    source: str,
    pool,
    *,
    optimize: bool = True,
    path: str | Path | None = None,
    max_instructions: int | None = None,
):
    resolved = Path(path).resolve() if path is not None else None
    expressions = _validate(source, resolved)

    def _iter():
        globals_by_scope: dict[int, dict[str, tuple[int, ...]]] = {}
        for expr in expressions:
            values = globals_by_scope.setdefault(expr.scope, {})
            try:
                program = compile_parsed_expression(
                    expr.actions,
                    optimize=optimize,
                    all_outputs=True,
                    globals=values,
                )
                result = program.evaluate(pool, max_instructions=max_instructions)
            except CompileError:
                raise
            except (ValueError, RuntimeError) as error:
                raise CompileError(str(error), expr.start) from error
            if expr.target is None:
                yield result
            else:
                values[expr.target] = result

    return _iter()
