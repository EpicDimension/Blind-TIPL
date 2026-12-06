"""Validate and execute `.xd` scripts directly against the Rust `Pool`."""

from __future__ import annotations

from dataclasses import dataclass, field
from operator import index as op_index
from pathlib import Path

from .. import DEFAULT_MAX_INSTRUCTIONS
from .expressions import (
    _Global,
    compile_parsed_expression,
    evaluate_parsed_expression,
    expression_width,
    read_expression,
)
from .imports import read_import, resolve_import
from .programs import _tree_instruction_count, read_program
from .syntax import CompileError, Token, Tokens, is_program_name

_SOURCE_CHARS_PER_STATEMENT = 128
_UNSET = object()


@dataclass(slots=True)
class _Source:
    tokens: Tokens
    path: Path | None
    scope: int
    imported_at: Token | None = None
    programs: dict = field(default_factory=dict)
    globals: dict = field(default_factory=dict)
    merged_exports: set = field(default_factory=set)
    shared_programs: bool = False

    def writable_programs(self) -> dict:
        if self.shared_programs:
            self.programs = self.programs.copy()
            self.shared_programs = False
        return self.programs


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
    if id(programs) in scope.merged_exports:
        return
    if scope.globals:
        for name in programs:
            if name in scope.globals:
                raise CompileError(f"imported program {name!r} conflicts with a global", token)
    if scope.programs:
        scope.writable_programs().update(programs)
    else:
        scope.programs = programs
        scope.shared_programs = True
    scope.merged_exports.add(id(programs))


def _resolve_limits(pool, max_instructions) -> tuple[int | None, int | None]:
    if max_instructions is _UNSET:
        limit = getattr(pool, "max_instructions", _UNSET)
        if limit is _UNSET:
            return DEFAULT_MAX_INSTRUCTIONS, None
        if limit is None:
            return None, None
        parsed = op_index(limit)
        if parsed < 0:
            raise ValueError("max_instructions must be >= 0")
        return max(DEFAULT_MAX_INSTRUCTIONS, parsed), parsed
    if max_instructions is None:
        return None, None
    if isinstance(max_instructions, bool):
        raise TypeError("max_instructions must be an integer")
    parsed = op_index(max_instructions)
    if parsed < 0:
        raise ValueError("max_instructions must be >= 0")
    return parsed, parsed


def _source_character_limit(work_limit: int | None) -> int | None:
    return None if work_limit is None else work_limit * _SOURCE_CHARS_PER_STATEMENT


def _validate(source: str, path: Path | None, *, work_limit: int | None = None) -> list[_Expression]:
    source_name = str(path) if path is not None else "<stdin>"
    remaining_chars = _source_character_limit(work_limit)
    if remaining_chars is not None:
        remaining_chars -= len(source)
        if remaining_chars < 0:
            raise CompileError(
                "expanded script source character limit exceeded",
                Token("", 1, 1, source_name),
            )
    remaining_statements = work_limit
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
        if remaining_statements is not None:
            if not remaining_statements:
                raise CompileError("expanded script statement limit exceeded", start)
            remaining_statements -= 1
        if start.text == "program":
            name, program = read_program(tokens, work_limit=work_limit)
            if name.text in definitions:
                earlier = definitions[name.text]
                raise CompileError(
                    f"duplicate program {name.text!r} (first at {earlier.location})", name
                )
            if name.text in current.globals:
                raise CompileError(f"program {name.text!r} conflicts with a global", name)
            definitions[name.text] = name
            current.writable_programs()[name.text] = program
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
            text = read_import(imported, location, remaining_characters=remaining_chars)
            if remaining_chars is not None:
                remaining_chars -= len(text)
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


def _preflight_lowering(
    actions: tuple,
    globals_map: dict[str, tuple[int, ...]],
    *,
    work_limit: int | None,
    token: Token,
) -> None:
    if work_limit is None:
        return
    width = 0
    instructions = 0
    pending: list[int | None] = []
    for action in actions:
        if isinstance(action, int):
            pending.append(action)
            continue
        if isinstance(action, _Global):
            pending.append(globals_map[action.name][action.index])
            continue
        program = action.program
        arity = len(program.parameters)
        arguments = pending[-arity:] if arity else ()
        if arity:
            del pending[-arity:]
        width += program.width - sum(argument is None for argument in arguments)
        instructions += _tree_instruction_count(program.tree)
        if instructions > work_limit or width > work_limit * 6:
            raise CompileError("expanded expression instruction limit exceeded", token)
        pending.append(None)


def run_script(
    source: str,
    pool,
    *,
    optimize: bool = True,
    path: str | Path | None = None,
    max_instructions: int | None = _UNSET,
):
    resolved = Path(path).resolve() if path is not None else None
    work_limit, eval_limit = _resolve_limits(pool, max_instructions)
    expressions = _validate(source, resolved, work_limit=work_limit)

    def _iter():
        globals_by_scope: dict[int, dict[str, tuple[int, ...]]] = {}
        for expr in expressions:
            values = globals_by_scope.setdefault(expr.scope, {})
            try:
                if optimize:
                    result = evaluate_parsed_expression(
                        expr.actions,
                        pool,
                        all_outputs=True,
                        globals=values,
                        max_instructions=eval_limit,
                    )
                else:
                    _preflight_lowering(
                        expr.actions,
                        values,
                        work_limit=work_limit,
                        token=expr.start,
                    )
                    program = compile_parsed_expression(
                        expr.actions,
                        optimize=False,
                        all_outputs=True,
                        globals=values,
                    )
                    result = program.evaluate(
                        pool,
                        max_instructions=eval_limit,
                        use_cache=False,
                    )
            except CompileError:
                raise
            except (ValueError, RuntimeError) as error:
                raise CompileError(str(error), expr.start) from error
            if expr.target is None:
                yield result
            else:
                values[expr.target] = result

    return _iter()
