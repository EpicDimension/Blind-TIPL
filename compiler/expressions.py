"""Compile closed numeric expressions to a single PID program."""

from collections.abc import Mapping
from dataclasses import dataclass

from pid import _INSTRUCTION_BUDGET, _bounded_events, _tree_events

from .codec import encode, remap_tree
from .decimal_io import _natural, is_decimal, parse_decimal
from .programs import Program, _check_preparation, make_program
from .syntax import CompileError, Token, Tokens, is_name, is_program_name


@dataclass(slots=True)
class _PendingCall:
    program: Program
    name: Token
    arguments: int = 0


@dataclass(frozen=True, slots=True)
class _Invoke:
    program: Program
    output: int | None


@dataclass(frozen=True, slots=True)
class _Result:
    index: int


@dataclass(frozen=True, slots=True)
class _Global:
    name: str
    index: int


def _output_index(tokens, name, count):
    selector, output = name, None
    if tokens.accept(".") is not None:
        selector = tokens.take()
        if not is_decimal(selector.text):
            raise CompileError("expected a decimal output index after '.'", selector)
        output = parse_decimal(selector.text)
    if not count:
        raise CompileError(f"{name.text} has no outputs", name)
    if output is not None and output >= count:
        raise CompileError(f"output index outside the {count} outputs of {name.text}", selector)
    return output


def _close_call(call, tokens):
    program, name = call.program, call.name
    arity = len(program.parameters)
    if call.arguments != arity:
        raise CompileError(f"{name.text} expects {arity} arguments, got {call.arguments}", name)
    return _Invoke(program, _output_index(tokens, name, len(program.outputs)))


def read_expression(tokens: Tokens, programs: Mapping[str, Program],
                    globals: Mapping[str, int] | None = None):
    """Read and validate one expression, leaving the next token unread."""
    sizes = {} if globals is None else globals
    frames, actions = [], []
    while True:
        token = tokens.take()
        if is_decimal(token.text):
            actions.append(parse_decimal(token.text))
        elif is_program_name(token.text):
            if tokens.accept("(") is not None:
                program = programs.get(token.text)
                if program is None:
                    raise CompileError(f"unknown program {token.text}; define or import it before calling it", token)
                call = _PendingCall(program, token)
                if tokens.accept(")") is None:
                    frames.append(call)
                    continue
                actions.append(_close_call(call, tokens))
            else:
                count = sizes.get(token.text)
                if count is None:
                    if token.text in programs:
                        raise CompileError(f"program {token.text} requires parentheses", token)
                    raise CompileError(f"unknown global variable {token.text}", token)
                output = _output_index(tokens, token, count)
                actions.append(_Global(token.text, 0 if output is None else output))
        else:
            if is_name(token.text):
                raise CompileError("expected a program or global variable name starting with '$'", token)
            raise CompileError("expected a decimal literal, program call or global variable", token)

        while frames:
            call = frames[-1]
            call.arguments += 1
            if tokens.accept(",") is not None:
                break
            tokens.expect(")")
            frames.pop()
            actions.append(_close_call(call, tokens))
        else:
            return tuple(actions)


def expression_width(actions):
    last = actions[-1]
    return len(last.program.outputs) if isinstance(last, _Invoke) and last.output is None else 1


def _resolve_global(action, globals):
    value = globals[action.name][action.index]
    if not _natural(value):
        raise ValueError(f"global {action.name!r} must contain nonnegative integers")
    return value


def _finish_expression(name, tree, constants, outputs, check_input, execution_only, *, encoded=None):
    if check_input is not None or execution_only:
        # Check the size of the final tree before reporting an evaluator
        # quota, including when the script does not keep the canonical tree.
        limit = _INSTRUCTION_BUDGET.get()
        if limit is not None:
            for _ in _bounded_events(_tree_events(tree), limit):
                pass
    if check_input is not None:
        encoded = encode(tree) if encoded is None else encoded
        pid, indices = encoded
        check_input(len(indices), constants, pid=pid)
    return make_program(name, tree, constants=constants, outputs=outputs, encoded=encoded,
                        _execution_only=execution_only)


def _preflight_lowering(actions, check_input):
    if check_input is None or _INSTRUCTION_BUDGET.get() is not None:
        return
    # Only coordinate allocation and initial literals are needed to prove an
    # unoptimized rejection. Avoid copying any expanded instruction bodies.
    width, constants, pending = 0, [], []
    for action in actions:
        if isinstance(action, int):
            pending.append(action)
            continue
        arity = len(action.program.parameters)
        arguments = pending[-arity:] if arity else ()
        if arity:
            del pending[-arity:]
        width += action.program.width - sum(argument is None for argument in arguments)
        constants.extend((0, value) for value in arguments if value)
        constants.extend(action.program.constants)
        pending.append(None)
    check_input(width, constants)


def compile_parsed_expression(actions, *, name="$result", optimize=True, all_outputs=False, globals=None,
                              _check_input=None, _work_limit=None, _execution_only=False):
    """Lower one validated expression to a PID and its ordered outputs."""
    if globals is not None:
        actions = tuple(_resolve_global(action, globals) if isinstance(action, _Global) else action
                        for action in actions)
    if isinstance(actions[-1], int):
        value = actions[0]
        if optimize:
            sources = (0, 1) if value else (0,)
            tree, constants = ((sources, (), ()),), ((0, value),) if value else ()
            outputs = (0,)
        else:
            constants = ((0, value),) if value else ()
            tree = (((0,), (), (1,)),)
            outputs = (1,)
        return _finish_expression(name, tree, constants, outputs, _check_input, _execution_only)

    if not optimize:
        _preflight_lowering(actions, _check_input)
    if _work_limit is not None:
        _check_preparation((action.program.tree for action in actions if isinstance(action, _Invoke)),
                           _work_limit)
    tree, constants, pending = [], [], []
    next_index = 0
    for position, action in enumerate(actions):
        if isinstance(action, int):
            pending.append(action)
            continue
        program = action.program
        arity = len(program.parameters)
        bindings = {}
        if arity:
            bindings = dict(zip(program.parameters, pending[-arity:]))
            del pending[-arity:]
        labels = {}
        for local in range(program.width):
            argument = bindings.get(local)
            if isinstance(argument, _Result):
                # This producer finished before its only consumer starts.
                labels[local] = argument.index
                continue
            labels[local] = next_index
            if argument:
                constants.append((next_index, argument))
            next_index += 1
        constants.extend((labels[local], value) for local, value in program.constants)
        tree.extend(remap_tree(program.tree, labels))
        selected = 0 if action.output is None else action.output
        result = labels[program.outputs[selected]]
        if position == len(actions) - 1:
            outputs = (tuple(labels[output] for output in program.outputs)
                       if all_outputs and action.output is None else (result,))
        else:
            pending.append(_Result(result))
    encoded = None
    if optimize:
        from .optimize import minimize

        tree, constants, outputs, encoded = minimize(tuple(tree), constants, outputs)
        constants = tuple(constants)
    return _finish_expression(name, tree, constants, outputs, _check_input, _execution_only, encoded=encoded)


def compile_expression(source: str, programs: Mapping[str, Program], *, name: str = "$result",
                       optimize: bool = True, globals: Mapping[str, tuple[int, ...]] | None = None,
                       all_outputs: bool = False) -> Program:
    """Expand calls and connect their selected results to consuming parameters."""
    tokens = Tokens(source)
    sizes = None if globals is None else {key: len(values) for key, values in globals.items()}
    actions = read_expression(tokens, programs, sizes)
    tokens.expect("")
    return compile_parsed_expression(actions, name=name, optimize=optimize, all_outputs=all_outputs,
                                     globals=globals)
