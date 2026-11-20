"""Reversible positive-integer numbering of nonempty PID trees.

L0 preserves Final's mixed-radix language. Four call shapes follow its
eighteen ordinary shapes; RETURN is the last choice below the root.
There is no evaluator, numerical cache, or external dependency here.
"""
from bisect import bisect_left, insort
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from operator import index


SHAPES = tuple((s, c, a) for a in range(3) for c in range(3) for s in (1, 2))
CALL_SHAPES = ((1, 0, 0), (1, 1, 0), (1, 0, 1), (1, 1, 1))
_SHAPE_IDS = {shape: i for i, shape in enumerate(SHAPES)}
_CALL_IDS = {shape: 18 + i for i, shape in enumerate(CALL_SHAPES)}
FORMAT_ID = "pid-tree-v1"
DEFAULT_MAX_INSTRUCTIONS = 100_000
_INSTRUCTION_BUDGET = ContextVar("pid_instruction_budget", default=None)
_BLOCK_WEIGHT = 1 << 1023


class InstructionLimitError(ValueError):
    """A request would materialize more PID instructions than its budget."""

    def __init__(self):
        super().__init__("instruction limit exceeded")


def _integer(value, name, minimum=0):
    if isinstance(value, bool):
        raise TypeError(name + " must be an integer")
    value = index(value)
    if value < minimum:
        raise ValueError(name + " must be >= " + str(minimum))
    return value


@contextmanager
def instruction_budget(max_instructions=DEFAULT_MAX_INSTRUCTIONS):
    """Limit new PID materialization in the current context.

    None disables the budget. Each ordinary instruction and CALL counts once.
    """
    limit = None if max_instructions is None else _integer(max_instructions, "max_instructions")
    token = _INSTRUCTION_BUDGET.set(limit)
    try:
        yield
    finally:
        _INSTRUCTION_BUDGET.reset(token)


@dataclass(frozen=True, slots=True)
class Limits:
    max_depth: int | None = None
    max_deltas: int | None = None
    max_variables: int | None = None
    max_children: int | None = None

    def __post_init__(self):
        for name in ("max_depth", "max_deltas", "max_variables", "max_children"):
            value = getattr(self, name)
            if value is not None:
                value = _integer(value, name, 1 if name == "max_variables" else 0)
                object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True)
class Call:
    header: tuple
    body: tuple


_UNLIMITED = Limits()


def _limits(limits, max_depth, max_deltas, max_variables, max_children):
    bounds = (max_depth, max_deltas, max_variables, max_children)
    if limits is not None:
        if not isinstance(limits, Limits):
            raise TypeError("limits must be Limits or None")
        if any(value is not None for value in bounds):
            raise TypeError("use limits or individual bounds, not both")
        return limits
    return _UNLIMITED if all(v is None for v in bounds) else Limits(*bounds)


@lru_cache(maxsize=128)
def _alphabet(capacity, deltas, calls):
    ordinary = tuple(i for i, shape in enumerate(SHAPES)
                     if (deltas or shape[0] == 1)
                     and (capacity is None or sum(shape) <= capacity))
    if calls:
        ordinary += tuple(18 + i for i, shape in enumerate(CALL_SHAPES)
                          if capacity is None or capacity >= 2 + shape[2])
    return ordinary


def clear_alphabet_cache():
    """Release the shared tables used by the codec."""
    _alphabet.cache_clear()


def _select(rank, blocked, previous):
    for variable in previous:
        if variable - bisect_left(blocked, variable) > rank:
            break
        rank += 1
    low, high = 0, len(blocked)
    while low < high:
        middle = (low + high) // 2
        if blocked[middle] - middle <= rank:
            low = middle + 1
        else:
            high = middle
    return rank + low


def _read_roles(cursor, shape, total, blocked, maximum):
    available, previous, groups = total - len(blocked), [], []
    if maximum is None:
        for count in shape:
            old, start = [], 0
            for _ in range(count):
                if start == available:
                    break
                cursor, choice = divmod(cursor, available - start + 1)
                if choice == 0:
                    break
                start += choice
                variable = start - 1
                if blocked:
                    variable = _select(variable, blocked, previous)
                else:
                    for gap in previous:
                        if gap > variable:
                            break
                        variable += 1
                old.append(variable)
            fresh = count - len(old)
            groups.append(tuple(old) + tuple(range(total, total + fresh)))
            total += fresh
            available -= len(old)
            if old:
                previous.extend(old)
                previous.sort()
        return cursor, tuple(groups), total
    for count in shape:
        old, start, remaining, fresh = [], 0, count, 0
        while remaining:
            budget = maximum - total
            can_fresh = budget >= remaining
            last = available - start - max(0, remaining - 1 - budget)
            radix = last + can_fresh
            cursor, choice = divmod(cursor, radix)
            if can_fresh and choice == 0:
                fresh = remaining
                break
            start += choice + (not can_fresh)
            old.append(_select(start - 1, blocked, previous))
            remaining -= 1
        groups.append(tuple(old) + tuple(range(total, total + fresh)))
        total += fresh
        available -= len(old)
        if old:
            previous.extend(old)
            previous.sort()
    return cursor, tuple(groups), total


def _flat(limits):
    return (limits.max_depth == 0 or limits.max_children == 0
            or limits.max_variables == 1)


def _materialization_limit(cursor, limits, requested):
    budget = _INSTRUCTION_BUDGET.get()
    if requested is not None and (budget is None or requested < budget):
        budget = requested
    if budget is not None:
        if not budget or (limits.max_variables == 1 and cursor > budget):
            raise InstructionLimitError()
        if limits.max_variables == 1:
            # There are exactly PID ordinary instructions in this space.
            return None
    return budget


def _decode_flat(cursor, limits, max_instructions=None):
    total, deltas, result = 0, 0, []
    maximum, delta_limit = limits.max_variables, limits.max_deltas
    budget = _materialization_limit(cursor, limits, max_instructions)
    alphabet = _alphabet(maximum, delta_limit != 0, False)
    while cursor:
        if budget is not None and len(result) == budget:
            raise InstructionLimitError()
        cursor, choice = divmod(cursor - 1, len(alphabet))
        sid = alphabet[choice]
        cursor, row, total = _read_roles(cursor, SHAPES[sid], total, (), maximum)
        result.append(row)
        if sid & 1:
            deltas += 1
            if deltas == delta_limit:
                alphabet = _alphabet(maximum, False, False)
    return tuple(result)


def _events(cursor, limits):
    """Yield ordinary (0), CALL (1), RETURN (-1); omit final EOF returns."""
    total = deltas = children = 0
    blocked, stack, first = [], [], False
    while cursor or first:
        capacity = None if limits.max_variables is None else limits.max_variables - len(blocked)
        calls = ((limits.max_depth is None or len(stack) < limits.max_depth)
                 and (limits.max_children is None or children < limits.max_children))
        alphabet = _alphabet(capacity, limits.max_deltas is None or deltas < limits.max_deltas, calls)
        radix = len(alphabet) + bool(stack and not first)
        cursor, choice = divmod(cursor - (not first), radix)
        if choice == len(alphabet):
            for variable in stack.pop():
                blocked.pop(bisect_left(blocked, variable))
            cursor += 1
            first = False
            yield -1, None
            continue
        sid = alphabet[choice]
        shape = SHAPES[sid] if sid < 18 else CALL_SHAPES[sid - 18]
        cursor, row, total = _read_roles(cursor, shape, total, blocked, limits.max_variables)
        if sid < 18:
            deltas += sid & 1
            first = False
            yield 0, row
        else:
            controls = row[0] + row[2]
            for variable in controls:
                insort(blocked, variable)
            stack.append(controls)
            children += 1
            first = True
            yield 1, row


def _bounded_events(events, max_instructions):
    for kind, row in events:
        if kind != -1:
            if not max_instructions:
                raise InstructionLimitError()
            max_instructions -= 1
        yield kind, row


def _materialized_events(cursor, limits, max_instructions=None):
    budget = _materialization_limit(cursor, limits, max_instructions)
    events = _events(cursor, limits)
    return events if budget is None else _bounded_events(events, budget)


def decode(pid, *, limits=None, max_depth=None, max_deltas=None,
           max_variables=None, max_children=None, max_instructions=None):
    """Return ordinary triples and Call nodes, optionally bounding their count.

    Each ordinary instruction and each Call counts once. Returns do not count.
    Raise ValueError when the decoded program exceeds max_instructions.
    """
    cursor = _integer(pid, "pid", 1)
    limits = _limits(limits, max_depth, max_deltas, max_variables, max_children)
    if max_instructions is not None:
        max_instructions = _integer(max_instructions, "max_instructions")
    if _flat(limits):
        return _decode_flat(cursor, limits, max_instructions)
    bodies, headers = [[]], []
    for kind, row in _materialized_events(cursor, limits, max_instructions):
        if kind == 0:
            bodies[-1].append(row)
        elif kind == 1:
            headers.append(row)
            bodies.append([])
        else:
            child = Call(headers.pop(), tuple(bodies.pop()))
            bodies[-1].append(child)
    while headers:
        child = Call(headers.pop(), tuple(bodies.pop()))
        bodies[-1].append(child)
    return tuple(bodies[0])


def _tree_events(program):
    stack, pending = [[iter(program), False]], 0
    while stack:
        try:
            node = next(stack[-1][0])
        except StopIteration:
            if not stack.pop()[1]:
                raise ValueError("each program body must be nonempty")
            if stack:
                pending += 1
            continue
        stack[-1][1] = True
        while pending:
            yield -1, None
            pending -= 1
        if isinstance(node, Call):
            yield 1, node.header
            stack.append([iter(node.body), False])
        else:
            yield 0, node


def _row(raw):
    groups = tuple(tuple(_integer(v, "variable") for v in group) for group in raw)
    if len(groups) != 3:
        raise ValueError("an instruction must have three roles")
    flattened = groups[0] + groups[1] + groups[2]
    if len(set(flattened)) != len(flattened):
        raise ValueError("instruction roles must be disjoint and unique")
    return groups


def _rank_roles(groups, labels, blocked, maximum):
    total, rank, weight = len(labels), 0, 1
    available, previous = total - len(blocked), []
    for group in groups:
        old = sorted(labels[v] for v in group if v in labels)
        fresh = sorted(v for v in group if v not in labels)
        if any(v in blocked for v in old):
            raise ValueError("ancestor controls are inaccessible")
        if maximum is not None and total + len(fresh) > maximum:
            raise ValueError("variable limit exceeded")
        start, remaining = 0, len(group)
        for variable in old:
            position = variable - bisect_left(blocked, variable) - bisect_left(previous, variable)
            can_fresh = maximum is None or maximum - total >= remaining
            last = available - start
            if maximum is not None:
                last -= max(0, remaining - 1 - (maximum - total))
            radix = last + can_fresh
            choice = position - start + can_fresh
            if not 0 <= choice < radix:
                raise ValueError("operand is outside the available alphabet")
            rank += choice * weight
            weight *= radix
            start = position + 1
            remaining -= 1
        if fresh:
            # The all-new option is zero; an exhausted old pool has radix one.
            radix = available - start + 1
            if maximum is not None:
                radix -= max(0, remaining - 1 - (maximum - total))
            weight *= radix
        for variable in fresh:
            labels[variable] = total
            total += 1
        available -= len(old)
        if old:
            previous.extend(old)
            previous.sort()
    return rank, weight


def _write(events, limits):
    result, weight, deltas, children = 0, 1, 0, 0
    labels, blocked, stack, first = {}, [], [], False
    blocks, block_count = None, 0
    for kind, raw in events:
        if weight >= _BLOCK_WEIGHT:
            # Each block represents prefix + scale * continuation. Combine
            # adjacent blocks of equal length (in blocks) like binary carries.
            if blocks is None:
                blocks = []
            block_count += 1
            count = block_count
            while count % 2 == 0:
                prefix, scale = blocks.pop()
                result = prefix + scale*result
                weight *= scale
                count //= 2
            blocks.append((result, weight))
            result, weight = 0, 1
        capacity = None if limits.max_variables is None else limits.max_variables - len(blocked)
        calls = ((limits.max_depth is None or len(stack) < limits.max_depth)
                 and (limits.max_children is None or children < limits.max_children))
        alphabet = _alphabet(capacity, limits.max_deltas is None or deltas < limits.max_deltas, calls)
        radix = len(alphabet) + bool(stack and not first)
        if kind == -1:
            # RETURN last: n = radix * continuation, so its affine digit is 0.
            weight *= radix
            for variable in stack.pop():
                blocked.pop(bisect_left(blocked, variable))
            first = False
            continue
        row = _row(raw)
        shape = tuple(map(len, row))
        sid = (_CALL_IDS if kind == 1 else _SHAPE_IDS).get(shape)
        if sid not in alphabet:
            raise ValueError("instruction is outside this sublanguage")
        result += (alphabet.index(sid) + (not first)) * weight
        weight *= radix
        digit, radix = _rank_roles(row, labels, blocked, limits.max_variables)
        result += digit * weight
        weight *= radix
        if kind == 1:
            controls = tuple(labels[v] for v in row[0] + row[2])
            for variable in controls:
                insort(blocked, variable)
            stack.append(controls)
            children += 1
            first = True
        else:
            deltas += sid & 1
            first = False
    while blocks:
        prefix, scale = blocks.pop()
        result = prefix + scale*result
    return result, labels


def encode(program, *, limits=None, max_depth=None, max_deltas=None,
           max_variables=None, max_children=None, index_to_name=False):
    """Return (PID, name->index), preserving Final's label normalization.

    With index_to_name=True, return (PID, tuple_of_original_names) instead.
    The PID identifies normalized syntax, not mathematical equivalence.
    """
    limits = _limits(limits, max_depth, max_deltas, max_variables, max_children)
    pid, labels = _write(_tree_events(program), limits)
    return pid, tuple(labels) if index_to_name else labels


def translate(pid, source=None, target=None):
    """Translate the same syntax between sublanguages without building its AST.

    Source and target are Limits or None. The default target is the unlimited
    canonical language. A target unable to represent the tree raises ValueError.
    """
    cursor = _integer(pid, "pid", 1)
    source = _limits(source, None, None, None, None)
    target = _limits(target, None, None, None, None)
    return _write(_events(cursor, source), target)[0]


__all__ = ["Call", "Limits", "decode", "encode", "translate", "FORMAT_ID"]
