"""Validate a script and all its imports before evaluating any expression."""

from dataclasses import dataclass, field
from pathlib import Path

from pid import DEFAULT_MAX_INSTRUCTIONS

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
    merged_exports: set = field(default_factory=set)
    shared_programs: bool = False

    def writable_programs(self):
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


def _statement_boundary(tokens):
    following, previous = tokens.peek(), tokens.previous
    if (following.text and following.line == previous.line and
            following.column == previous.column + len(previous.text)):
        raise CompileError("expected whitespace between script statements", following)


def _import_programs(scope, programs, token):
    # The library cache retains every export table throughout validation. Once
    # visible, a program name cannot subsequently be assigned to a global.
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


_SOURCE_CHARS_PER_STATEMENT = 128


def _work_limit(evaluator):
    limit = getattr(evaluator, "max_instructions", None)
    # A smaller analysis budget still allows reusing an already prepared PID.
    return None if limit is None else max(DEFAULT_MAX_INSTRUCTIONS, limit)


def _source_character_limit(work_limit):
    return None if work_limit is None else work_limit * _SOURCE_CHARS_PER_STATEMENT


def _validate(source, path, *, work_limit=None):
    source_name = str(path) if path is not None else "<stdin>"
    remaining_chars = _source_character_limit(work_limit)
    if remaining_chars is not None:
        remaining_chars -= len(source)
        if remaining_chars < 0:
            raise CompileError("expanded script source character limit exceeded", Token("", 1, 1, source_name))
    remaining_statements = work_limit
    stack = [_Source(Tokens(source, source_name), path, 0)]
    active = {path} if path is not None else set()
    libraries = {}
    definitions, expressions = {}, []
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
                raise CompileError(f"duplicate program {name.text!r} (first at {earlier.location})", name)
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


def _execute(expressions, evaluator, optimize):
    from .backends import EvaluationError

    globals_by_scope = {}
    check_input = getattr(evaluator, "_check_compiled_input", None)
    work_limit = _work_limit(evaluator)
    for expression in expressions:
        values = globals_by_scope.setdefault(expression.scope, {})
        try:
            try:
                program = compile_parsed_expression(expression.actions, optimize=optimize, all_outputs=True,
                                                    globals=values, _check_input=check_input,
                                                    _work_limit=work_limit, _execution_only=True)
            except (CompileError, EvaluationError):
                raise
            except (ValueError, RuntimeError) as error:
                raise CompileError(str(error), expression.start) from error
            result = program.evaluate(evaluator)
        except EvaluationError as error:
            error._at_source(expression.start)
            raise
        if expression.target is None:
            yield result
        else:
            values[expression.target] = result


def run_script(source, evaluator, *, optimize=True, path=None):
    """Validate immediately and return an iterator over the printed results."""
    path = Path(path).resolve() if path is not None else None
    return _execute(_validate(source, path, work_limit=_work_limit(evaluator)), evaluator, optimize)
