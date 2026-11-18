"""Validate a script and all its imports before evaluating any expression."""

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


def _statement_boundary(tokens):
    following, previous = tokens.peek(), tokens.previous
    if (following.text and following.line == previous.line and
            following.column == previous.column + len(previous.text)):
        raise CompileError("expected whitespace between script statements", following)


def _import_programs(scope, programs, token):
    for name in programs:
        if name in scope.globals:
            raise CompileError(f"imported program {name!r} conflicts with a global", token)
    scope.programs.update(programs)


def _validate(source, path):
    source_name = str(path) if path is not None else "<stdin>"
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
        if start.text == "program":
            name, program = read_program(tokens)
            if name.text in definitions:
                earlier = definitions[name.text]
                raise CompileError(f"duplicate program {name.text!r} (first at {earlier.location})", name)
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


def _execute(expressions, evaluator, optimize):
    from .backends import EvaluationError

    globals_by_scope = {}
    check_input = getattr(evaluator, "_check_compiled_input", None)
    for expression in expressions:
        values = globals_by_scope.setdefault(expression.scope, {})
        try:
            try:
                program = compile_parsed_expression(expression.actions, optimize=optimize, all_outputs=True,
                                                    globals=values, _check_input=check_input)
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
    return _execute(_validate(source, path), evaluator, optimize)
