"""Named programs and their ordered inputs, initialization and results."""

from dataclasses import dataclass, field

from pid import _INSTRUCTION_BUDGET

from .codec import FORMAT_ID, _tree_lines, decode, encode, read_tree, remap_tree
from .decimal_io import format_decimal, is_decimal, parse_decimal
from .syntax import CompileError, Tokens, is_name, is_program_name


@dataclass(frozen=True, slots=True)
class Program:
    name: str
    pid: int
    tree: tuple = field(compare=False, repr=False)
    width: int
    parameters: tuple[int, ...]
    constants: tuple[tuple[int, int], ...]
    outputs: tuple[int, ...]

    def initial_values(self, args=()):
        args = tuple(args)
        if len(args) != len(self.parameters):
            raise ValueError(f"{self.name} expects {len(self.parameters)} arguments, got {len(args)}")
        values = [0] * self.width
        for index, value in self.constants:
            values[index] = value
        for index, value in zip(self.parameters, args):
            if type(value) is not int or value < 0:
                raise ValueError("program arguments must be nonnegative integers")
            values[index] = value
        return tuple(values)

    def evaluate(self, evaluator, args=()):
        initial = self.initial_values(args)
        if self.width >= 8 and type(self.outputs) is tuple and len(self.outputs) <= self.width//2:
            project = getattr(evaluator, '_apply_projected', None)
            if project is not None:
                return project(self.pid, initial, self.outputs)
        values = evaluator.apply(self.pid, initial)
        return tuple(values[index] for index in self.outputs)

    def to_dict(self):
        """A JSON-compatible artifact with exact decimal magnitudes."""
        return {
            "format": "pid-program-v1",
            "codec": FORMAT_ID,
            "name": self.name,
            "pid": format_decimal(self.pid),
            "width": self.width,
            "parameters": list(self.parameters),
            "constants": [[index, format_decimal(value)] for index, value in self.constants],
            "outputs": list(self.outputs),
        }


def make_program(name, tree, parameters=(), constants=(), outputs=(), *, encoded=None):
    if not is_program_name(name):
        raise ValueError("invalid program name")
    parameters, constants, outputs = tuple(parameters), tuple(constants), tuple(outputs)
    pid, indices = encode(tree) if encoded is None else encoded
    # The codec already assigned the canonical coordinates. An explicit decoding
    # budget still uses the existing limit check when a caller runs under one.
    canonical = decode(pid) if _INSTRUCTION_BUDGET.get() is not None else remap_tree(tree, indices, canonical=True)
    return Program(name, pid, canonical, len(indices),
                   tuple(indices[v] for v in parameters),
                   tuple(sorted((indices[v], value) for v, value in constants if value)),
                   tuple(indices[v] for v in outputs))


def _name_list(tokens, end):
    if tokens.accept(end) is not None:
        return []
    result = []
    while True:
        token = tokens.take()
        if not is_name(token.text):
            raise CompileError("expected a variable name", token)
        result.append(token)
        if tokens.accept(",") is None:
            tokens.expect(end)
            return result


def _unique(tokens, known, message):
    for token in tokens:
        if token.text in known:
            earlier = known[token.text]
            raise CompileError(f"{message} {token.text!r} (first at {earlier.location})",
                               token)
        known[token.text] = token


def read_program(tokens):
    tokens.expect("program")
    name = tokens.take()
    if not is_program_name(name.text):
        raise CompileError("expected a program name starting with '$'", name)
    tokens.expect("(")
    parameters = _name_list(tokens, ")")
    initialized = {}
    _unique(parameters, initialized, "duplicate parameter")
    tokens.expect("{")

    outputs, constants = None, []
    while is_decimal(tokens.peek().text):
        key = tokens.take()
        value = parse_decimal(key.text)
        tokens.expect("=")
        tokens.expect("[")
        group = _name_list(tokens, "]")
        if value == 0:
            if outputs is not None or constants:
                raise CompileError("outputs may be declared once, before positive constants", key)
            outputs = group
        else:
            if not group:
                raise CompileError("a positive constant needs at least one variable", key)
            _unique(group, initialized, "variable already has an initial value")
            constants.extend((variable, value) for variable in group)

    tree, labels = read_tree(tokens, "}")
    tokens.expect("}")

    def coordinate(token):
        if token.text not in labels:
            raise CompileError(f"variable {token.text!r} does not appear in the tree", token)
        return labels[token.text]

    return name, make_program(name.text, tree, map(coordinate, parameters),
                              ((coordinate(token), value) for token, value in constants),
                              map(coordinate, outputs or ()))


def compile_program(source):
    tokens = Tokens(source)
    _, program = read_program(tokens)
    tokens.expect("")
    return program


def compile_programs(source, *, source_name=None, allow_empty=False):
    tokens = Tokens(source, source_name)
    if not allow_empty and not tokens.peek().text:
        raise CompileError("expected a program definition", tokens.peek())
    programs = read_definitions(tokens)
    tokens.expect("")
    return programs


def read_definitions(tokens):
    programs, names = {}, {}
    while tokens.peek().text == "program":
        name, program = read_program(tokens)
        _unique((name,), names, "duplicate program")
        programs[name.text] = program
    return programs


def _index_list(indices):
    return ",".join(map(format_decimal, indices))


def format_program(program):
    """Format one named definition with canonical numeric variable names."""
    if isinstance(program, str):
        program = compile_program(program)
    lines = [f"program {program.name}({_index_list(program.parameters)}) {{"]
    if program.outputs:
        lines.append(f"\t0=[{_index_list(program.outputs)}]")
    groups = {}
    for index, value in program.constants:
        groups.setdefault(value, []).append(index)
    for value, indices in sorted(groups.items()):
        lines.append(f"\t{format_decimal(value)}=[{_index_list(indices)}]")
    lines.extend(_tree_lines(program.tree, indent=1))
    lines.append("}")
    return "\n".join(lines) + "\n"
