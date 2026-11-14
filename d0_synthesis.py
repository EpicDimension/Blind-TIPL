"""Exact witnesses and budgeted shortest words for unconditional L0 D0.

Programs use fixed matrix coordinates. ``pid`` is in the unlimited canonical
language and ``indexmap[i]`` places its canonical variable i in those coordinates.
The universal constructor permits auxiliaries; shortest() fixes the dimension.
Neither routine claims to enumerate every shortest word or every encoding.
"""

from dataclasses import dataclass
from itertools import combinations
from operator import index

try:
    from .pid import encode
except ImportError:
    from pid import encode


@dataclass(frozen=True, slots=True)
class Synthesis:
    program: tuple | None
    pid: int | None
    indexmap: tuple
    complete: bool
    length: int | None
    reason: str | None
    states: int
    dimension: int
    auxiliaries: int = 0


def _nonnegative(value, name):
    value = index(value)
    if value < 0:
        raise ValueError(name + " must be nonnegative")
    return value


def _matrix(matrix):
    rows = tuple(tuple(_nonnegative(x, "matrix entry") for x in row)
                 for row in matrix)
    if not rows or any(len(row) != len(rows) for row in rows):
        raise ValueError("matrix must be nonempty and square")
    return rows


def _budget(value, name, minimum=0):
    if value is None:
        return None
    value = _nonnegative(value, name)
    if value < minimum:
        raise ValueError(name + " must be >= " + str(minimum))
    return value


def _result(program, *, dimension, states=0, auxiliaries=0):
    program = tuple(program)
    pid, placement = (encode(program, index_to_name=True) if program else (None, ()))
    return Synthesis(program, pid, placement, True, len(program), None,
                     states, dimension, auxiliaries)


def synthesize(matrix, *, max_instructions=100000):
    """Construct diag(M, 0_(n+1)) using n input banks and one scratch.

    Auxiliary inputs may initially be arbitrary: the word first erases them.
    All auxiliary outputs are zero. This is a constructive existence witness,
    not a claim of minimum variables or instructions. A budget failure has no
    program, complete=False, and reports the required witness length.
    """
    rows = _matrix(matrix)
    cap = _budget(max_instructions, "max_instructions")
    n = len(rows)
    length = 3*n + 1 + 2*sum(map(sum, rows))
    if cap is not None and length > cap:
        return Synthesis(None, None, (), False, length, "instruction limit",
                         0, 2*n + 1, n + 1)
    scratch = 2*n
    word = [((a,), (), ()) for a in range(n, 2*n + 1)]
    word.extend(((i,), (), (n+i,)) for i in range(n))
    for i in range(n):
        bank = n+i
        for j in range(n):
            for _ in range(rows[j][i]):
                word.append(((bank,), (), (j, scratch)))
                word.append(((scratch,), (), (bank,)))
        word.append(((bank,), (), ()))
    return _result(word, dimension=2*n+1, auxiliaries=n+1)


def _edges(state, n):
    for source in range(n):
        begin = source*n
        row = state[begin:begin+n]
        if not any(row):
            continue  # An identity step cannot shorten a witness.
        others = tuple(i for i in range(n) if i != source)
        for count in range(min(2, n-1)+1):
            for targets in combinations(others, count):
                following = list(state)
                following[begin:begin+n] = (0,)*n
                for target in targets:
                    start = target*n
                    for j, cell in enumerate(row):
                        following[start+j] += cell
                yield tuple(following), ((source,), (), targets)


def shortest(matrix, *, max_states=100000, max_instructions=None):
    """Find one shortest word on exactly the fixed coordinates of M.

    BFS is exact and keeps one shortest predecessor per state. On success,
    complete=True certifies the length and returns one witness. With no word,
    complete=True means impossibility was proved; a reached budget always
    yields complete=False. Coefficients are unbounded Python integers, including
    intermediate garbage. No coefficient-based pruning is assumed.

    max_states=None removes that budget; together with no instruction budget
    this may fail to terminate on an unreachable matrix. The default is finite.
    An empty word realizes the identity and has pid=None.
    """
    rows = _matrix(matrix)
    state_cap = _budget(max_states, "max_states", 1)
    depth_cap = _budget(max_instructions, "max_instructions")
    n = len(rows)
    target = tuple(cell for row in rows for cell in row)
    identity = tuple(int(i == j) for i in range(n) for j in range(n))
    if target == identity:
        return _result((), dimension=n, states=1)
    if all(any(row) for row in rows):
        # Every nonempty word ends with its last source row zero.
        return Synthesis(None, None, (), True, None, "last source must be zero",
                         1, n)
    parents, frontier, depth = {identity: None}, [identity], 0
    while frontier:
        if depth_cap is not None and depth >= depth_cap:
            return Synthesis(None, None, (), False, None, "instruction limit",
                             len(parents), n)
        depth += 1
        following = []
        for state in frontier:
            for successor, instruction in _edges(state, n):
                if successor in parents:
                    continue
                if state_cap is not None and len(parents) >= state_cap:
                    return Synthesis(None, None, (), False, None, "state limit",
                                     len(parents), n)
                parents[successor] = state, instruction
                if successor == target:
                    word, cursor = [], successor
                    while parents[cursor] is not None:
                        cursor, instruction = parents[cursor]
                        word.append(instruction)
                    word.reverse()
                    return _result(word, dimension=n, states=len(parents))
                following.append(successor)
        frontier = following
    return Synthesis(None, None, (), True, None, "state graph exhausted",
                     len(parents), n)


__all__ = ["Synthesis", "synthesize", "shortest"]
