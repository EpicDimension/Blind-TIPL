"""Exact unconditional L0-D0 coverage of PID intervals, without scanning.

The dynamic program counts integer quotient intervals through the instruction
and operand grammar.  It constructs neither programs nor numerical matrices.
The only variable information needed is how many names already exist and how
many old names this instruction has consumed.  Bounds are propagated together,
so narrow intervals near large PIDs do not require two enormous prefix counts.
"""

from functools import cache

from pid import CALL_SHAPES, Limits, SHAPES, _integer


def _language(limits):
    maximum = limits.max_variables
    alphabet = [sid for sid, shape in enumerate(SHAPES)
                if (limits.max_deltas != 0 or shape[0] == 1)
                and (maximum is None or sum(shape) <= maximum)]
    if limits.max_depth != 0 and limits.max_children != 0:
        alphabet.extend(18 + sid for sid, shape in enumerate(CALL_SHAPES)
                        if maximum is None or maximum >= 2 + shape[2])
    accepted = tuple((choice, (shape[0], shape[2]))
                     for choice, sid in enumerate(alphabet)
                     if sid < 18
                     for shape in (SHAPES[sid],)
                     if shape[0] == 1 and shape[1] == 0)
    return len(alphabet), accepted


def count_unconditional(start=1, stop=2**32, limits=None):
    """Count exactly the accepted PIDs in ``[start, stop)``.

    ``covered`` and ``d0_unconditional`` are aliases.  ``other`` includes every
    PID containing a condition, delta or call.  Counts refer to the supplied
    namespace, not to the integers assigned after canonical translation.

    Caches live only for this query.  Work depends on quotient-grammar states,
    not interval length.  Exceptionally large endpoints can exceed Python's
    recursion limit; that raises ValueError, never an incomplete count.  V1 is
    handled directly, including arbitrary-size endpoints.
    """
    start = _integer(start, "start", 1)
    stop = _integer(stop, "stop", 1)
    if start > stop:
        raise ValueError("start must not exceed stop")
    limits = Limits() if limits is None else limits
    if not isinstance(limits, Limits):
        raise TypeError("limits must be Limits or None")
    radix, shapes = _language(limits)
    total = stop - start
    if not total or len(shapes) == radix:
        answer = total
        return dict(total=total, covered=answer, d0_unconditional=answer,
                    other=total-answer, dp_states=0, cache_hits=0,
                    alphabet_size=radix)
    maximum = limits.max_variables

    # Every state counts integers in the open/closed interval (low, high].
    # For residue c modulo r, its quotient interval is obtained by flooring
    # both (bound-c)/r.  This remains exact when the lower quotient is -1.
    @cache
    def instructions(low, high, introduced):
        if high <= 0 or low >= high:
            return 0
        low = max(low, 0)
        return sum(groups((low-choice-1)//radix, (high-choice-1)//radix,
                          sizes, introduced, introduced)
                   for choice, sizes in shapes if choice < high)

    @cache
    def groups(low, high, sizes, available, introduced):
        if high < 0 or low >= high:
            return 0
        low = max(low, -1)
        if not sizes:
            # Cursor zero ends this program; positive cursors start a new row.
            return int(low < 0) + instructions(low, high, introduced)
        return choose(low, high, sizes, available, introduced, 0, 0, sizes[0])

    @cache
    def choose(low, high, sizes, available, introduced, first, selected, left):
        if high < 0 or low >= high:
            return 0
        if not left:
            return groups(low, high, sizes[1:], available-selected, introduced)
        if maximum is None:
            if first == available:
                return groups(low, high, sizes[1:], available-selected,
                              introduced+left)
            operand_radix, can_fresh = available-first+1, True
        else:
            budget = maximum-introduced
            can_fresh = budget >= left
            operand_radix = (available-first-max(0, left-1-budget)
                             + int(can_fresh))
        answer = 0
        if can_fresh:
            answer = groups(low//operand_radix, high//operand_radix, sizes[1:],
                            available-selected, introduced+left)
        # A finite V can force an old name; then residue 0 is the first old
        # choice.  Otherwise residue 0 introduces all remaining role names.
        for choice in range(int(can_fresh), min(operand_radix, high+1)):
            answer += choose((low-choice)//operand_radix,
                             (high-choice)//operand_radix, sizes, available,
                             introduced, first+choice+int(not can_fresh),
                             selected+1, left-1)
        return answer

    functions = instructions, groups, choose
    try:
        answer = instructions(start-1, stop-1, 0)
        info = [function.cache_info() for function in functions]
        return dict(total=total, covered=answer, d0_unconditional=answer,
                    other=total-answer, dp_states=sum(i.misses for i in info),
                    cache_hits=sum(i.hits for i in info), alphabet_size=radix)
    except RecursionError as error:
        raise ValueError("PID bounds exceed the recursive counting depth") from error
    finally:
        for function in functions:
            function.cache_clear()


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=int, nargs="?", default=1)
    parser.add_argument("stop", type=int, nargs="?", default=2**32)
    parser.add_argument("--depth", type=int)
    parser.add_argument("--deltas", type=int)
    parser.add_argument("--variables", type=int)
    parser.add_argument("--children", type=int)
    arguments = parser.parse_args()
    print(json.dumps(count_unconditional(arguments.start, arguments.stop,
        Limits(arguments.depth, arguments.deltas, arguments.variables,
               arguments.children))))


__all__ = ["count_unconditional"]
