"""Independent program parts with shared immutable guards.

A call is one atom at its caller's clock.  Inspecting its body never evaluates
the call or identifies body passes with caller passes.  Strict nonrenewable
deltas have a separate event evaluator.  All syntax keeps the PID language.
"""
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from itertools import count, repeat
from sys import getsizeof
from threading import local as thread_local
from time import perf_counter_ns

from d0 import _natural, _vector, Evaluation
from d0_small_power import (_AGGREGATE_BITS, _INTEGER_BITS, LIMIT_ERROR, NumericLimitExceeded,
                            check_state_bits, numeric_budget)
from l0_projection import bounded_date, closed_mask, mask_code
from pid import Limits, _decode_flat, _flat, _integer, _materialized_events
from reductions import inactive_entry, learn_return_quotient, recognize_mode, return_quotient


_FUSED_MEMO_BYTES = getsizeof((0, 0, 0, 0))
_FUSED_CACHE_BYTES = 64*1024
_FUSED_EXTRA_SLOTS = 6


class Pending(ValueError):
    """The requested result requires a delta or call evaluator."""


def _variable_role(role):
    if type(role) is tuple:
        for v in role:
            if type(v) is not int or v < 0:
                break
        else:
            return role
    return tuple(_natural(v, 'variable') for v in role)


def _event_row(row, header=False):
    row = tuple(row)
    if len(row) != 3:
        raise ValueError('invalid instruction shape')
    source, guards, targets = map(_variable_role, row)
    limit = 1 if header else 2
    if not 1 <= len(source) <= limit or len(guards) > limit or len(targets) > limit:
        raise ValueError('invalid instruction shape')
    flat = source+guards+targets
    if len(flat) != len(set(flat)):
        raise ValueError('instruction roles must be disjoint')
    if source is row[0] and guards is row[1] and targets is row[2]:
        return row
    return source, guards, targets


def _metadata(program, kind, width):
    """Validate the word and derive only immutable structural metadata."""
    written, mentioned, deltas, calls, depth, spans = set(), set(), 0, 0, 0, []
    if kind != 8:
        program = tuple(_event_row(row) for row in program)
        for source, guards, targets in program:
            written.update(source+targets)
            mentioned.update(source+guards+targets)
            deltas += len(source) == 2
        expected = 5 if not deltas and any(row[1] for row in program) else 6
        if kind != expected:
            raise ValueError('word kind contradicts its instructions')
    else:
        output, stack, blocked = [], [], set()
        root_nonempty = False
        for item in program:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError('invalid call event')
            tag, row = item
            if type(tag) is not int or tag not in (0, 1, 2):
                raise ValueError('invalid call event tag')
            if tag == 2:
                if row is not None or not stack or not stack[-1][2]:
                    raise ValueError('invalid return or empty child')
                start, controls, _ = stack.pop()
                blocked.difference_update(controls)
                output.append((2, None))
                if not stack:
                    spans.append((start, len(output)))
                continue
            row = _event_row(row, tag == 1)
            flat = sum(row, ())
            if blocked.intersection(flat):
                raise ValueError('descendant accesses an ancestor control')
            mentioned.update(flat)
            written.update(row[0]+row[2])
            if stack:
                stack[-1][2] = True
            else:
                root_nonempty = True
            output.append((tag, row))
            if tag == 1:
                calls += 1
                controls = row[0]+row[2]
                stack.append([len(output)-1, controls, False])
                blocked.update(controls)
                depth = max(depth, len(stack))
            else:
                deltas += len(row[0]) == 2
        if stack or not root_nonempty or not calls:
            raise ValueError('unbalanced or call-free tree word')
        program = tuple(output)
    if not program or len(mentioned) != width or max(mentioned, default=-1) >= width:
        raise ValueError('word variables must fill its width')
    owned = tuple(sorted(written))
    return program, owned, tuple(sorted(mentioned-written)), deltas, calls, tuple(spans), depth


def _decoded_metadata(program, kind, width):
    """Derive structure from private decoder rows and their normalized subsets."""
    written, spans = set(), []
    deltas = calls = level = depth = start = 0
    if kind == 8:
        for pc, (tag, row) in enumerate(program):
            if tag == 2:
                level -= 1
                if not level:
                    spans.append((start, pc+1))
                continue
            sources, _, targets = row
            written.update(sources+targets)
            if tag == 1:
                if not level:
                    start = pc
                level += 1
                depth = max(depth, level)
                calls += 1
            else:
                deltas += len(sources) == 2
    else:
        for sources, _, targets in program:
            written.update(sources+targets)
            deltas += len(sources) == 2
    if len(written) == width:
        return program, tuple(range(width)), (), deltas, calls, tuple(spans), depth
    return (program, tuple(sorted(written)), tuple(v for v in range(width) if v not in written),
            deltas, calls, tuple(spans), depth)


def _d0_walk(code, mask, steps, bit, projection=-1):
    checkpoint, period, edge = mask & projection, 1, 1
    passes = count(1) if steps is None else range(1, steps+1)
    for at in passes:
        for required, source, targets in code:
            if mask & required == required:
                mask = (mask ^ source) | targets
        if not mask & bit:
            return 'FOUND', at, mask
        key = mask & projection
        if key == checkpoint:
            return 'NEVER', at, mask
        if at == edge:
            checkpoint = key
            period <<= 1
            edge += period
    return None, steps, mask


class Word:
    __slots__ = ('pool', 'kind', 'width', 'program', 'owned', 'parameters',
                 'deltas', 'calls', 'prepared', 'call_spans', 'depth', 'supported', '_finite_pcs',
                 '_strategy', '_reduction', '_hierarchy', '_hierarchy_short', '_phase_tried', '_mask_code')

    def __init__(self, pool, kind, width, program, prepared=None):
        width = _natural(width, 'width')
        if kind not in (5, 6, 8) or not width:
            raise ValueError('invalid component word kind/width')
        self._init(pool, kind, width, _metadata(program, kind, width), prepared)

    @classmethod
    def _from_decoder(cls, pool, kind, width, program, prepared):
        word = cls.__new__(cls)
        word._init(pool, kind, width, _decoded_metadata(program, kind, width), prepared,
                   decoded=True)
        return word

    def _init(self, pool, kind, width, values, prepared, *, decoded=False):
        self.pool, self.kind, self.width = pool, kind, width
        self.program, self.owned, self.parameters, self.deltas, self.calls, self.call_spans, self.depth = values
        flow = None
        if prepared is not None:
            if prepared.width != width or self.family != 'D0':
                raise ValueError('incompatible prepared component')
            if kind == 5:
                flow = getattr(prepared, 'flow', None)
                if flow is None or flow.width != width or flow.program != self.program:
                    raise ValueError('guarded component differs from its flow')
        self.program = (flow.program if flow is not None else
                        pool._syntax_program(self.program, hierarchy=kind == 8))
        from nonrenewable import eligible
        self.supported = not self.calls and (not self.deltas or eligible(self.program))
        self._strategy = ('pending' if self.calls else 'D0' if not self.deltas else
                          'nonrenewable' if self.supported else 'pending')
        self._reduction = None
        self._finite_pcs = None
        self._hierarchy = self._hierarchy_short = None
        self._phase_tried = False
        self._mask_code = None
        if not self.supported and not self.calls:
            from finite_delta import closure
            selected = closure(self.program)
            selected_set = frozenset(selected)
            self._finite_pcs = (selected if all(len(row[0]) != 2 or pc in selected_set
                                 for pc, row in enumerate(self.program)) else ())
            self.supported = bool(self._finite_pcs)
            if self.supported:
                self._strategy = 'finite'
        if not self.supported and not self.calls:
            from resources import eligible as finite_source
            if finite_source(self.program, selected):
                self.supported, self._strategy = True, 'resource'
            else:
                from reductions import spec
                reduced = spec(self.program, width)
                if reduced is not None and reduced.supported:
                    self._reduction = reduced
                    self.supported, self._strategy = True, 'reduced'
        if not self.supported and not self.calls:
            from extensions import classify
            strategy, certificate = classify(pool, self.program, width, selected)
            if strategy is not None:
                self._reduction = certificate
                self.supported, self._strategy = True, strategy
        self.prepared = prepared
        if kind == 5 and prepared is None:
            from d0_guarded import Flow, GuardedD0
            key = self.program, width
            flow = pool._guard_flows.get(key)
            if flow is None:
                make_flow = Flow._from_word if decoded else Flow
                flow = make_flow(pool, self.program, width, len(pool._guard_flows))
                pool._retain_flow(flow, self.program)
            self.prepared = GuardedD0(pool, flow)
            self.program = flow.program

    @property
    def object_identity(self):
        return 1, self.width, self.program

    @property
    def family(self):
        return 'call' if self.calls else 'delta' if self.deltas else 'D0'

    def prepare(self):
        if self.family != 'D0':
            raise Pending('component requires a '+self.family+' evaluator')
        if self.prepared is None:
            self.prepared = self.pool._cook_rows(self.program, self.width)
            if (journal := self.pool._journal) is not None:
                journal.fact(6, self, 81, None)
        return self.prepared

    def _d0_first_zero(self, mask, variable):
        if self.prepared is None:
            try:
                self.prepare()
            except NumericLimitExceeded:
                # A STOP date only needs Boolean support, even when the
                # numeric matrix of this word does not fit the state quota.
                bit = 1 << variable
                if not mask & bit:
                    return 0
                if self._mask_code is None:
                    self._mask_code = mask_code(self.program)
                _, code = self._mask_code
                status, at, _ = _d0_walk(code, mask, None, bit)
                return at if status == 'FOUND' else None
        return self.prepared.first_zero(mask, variable)

    def _d0_date(self, mask, steps, variable):
        """Follow full-pass support with a constant-space cycle search."""
        from l0_generic import Zero

        bit = 1 << variable
        if steps == 1 and self._mask_code is None and len(self.program) >= 8:
            # A single Boolean pass needs no retained packed copy. As in the
            # cached reader, an exact fixed support proves NEVER.
            following = mask
            consumed = False
            for (source,), guards, targets in self.program:
                consumed |= source == variable
                source_bit = 1 << source
                if (following & source_bit and
                        (not guards or following >> guards[0] & 1 and
                         (len(guards) == 1 or following >> guards[1] & 1))):
                    following ^= source_bit
                    for v in targets:
                        following |= 1 << v
            if not consumed:
                return Zero('NEVER', 0, 'nonconsumed-positive', {})
            if not following & bit:
                return Zero('FOUND', 1, 'D0-mask', {})
            return Zero('NEVER' if following == mask else 'UP_TO', 1, 'D0-mask', {})
        if self._mask_code is None:
            self._mask_code = mask_code(self.program)
        consumed, code = self._mask_code
        if not consumed & bit:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        budget = min(steps, max(1, 4096//len(code)))
        status, advanced, mask = _d0_walk(code, mask, budget, bit)
        if status is not None:
            return Zero(status, advanced, 'D0-mask', {})
        if advanced < steps and self.width*len(code) <= 16384:
            live = closed_mask(code, bit)
            if live.bit_count() < self.width:
                status, taken, mask = _d0_walk(code, mask, min(steps-advanced, budget), bit, live)
                advanced += taken
                if status is not None:
                    return Zero(status, advanced, 'D0-projected-mask', {})
        if advanced == steps:
            return Zero('UP_TO', steps, 'D0-mask', {})
        # Positive magnitudes are interchangeable for every subsequent D0
        # guard. Continue the exact accelerated solver from this support.
        values = tuple(int(bool(mask & (1 << v))) for v in range(self.width))
        result = self.generic().run_bounded(values, steps-advanced, variable)
        return Zero(result.status, result.steps+advanced, result.certificate, result.stats)

    @property
    def solvable(self):
        return self.supported

    def solver(self):
        if self.family == 'D0':
            return self.prepare()
        if not self.supported:
            raise Pending('component requires a '+self.family+' evaluator')
        if self._strategy in ('prefix', 'pair', 'return'):
            from extensions import get_plan
        elif self._strategy == 'reduced':
            from reductions import get_plan
        elif self._strategy == 'resource':
            from resources import get_plan
        elif self.finite_delta_pcs:
            from finite_delta import get_plan
        else:
            from nonrenewable import get_plan
        return get_plan(self)

    def generic(self):
        """Shared finite-T evaluator; availability does not imply acceleration."""
        if self.calls:
            raise Pending('generic evaluation requires a child-free component')
        plans = getattr(self.pool, '_l0_generic', None)
        if plans is None:
            plans = self.pool._l0_generic = {}
        plan = plans.get(self)
        if plan is None:
            from l0_generic import GenericPlan
            from l0_words import Ledger
            ledger = getattr(self.pool, '_l0_ledger', None)
            if ledger is None:
                ledger = self.pool._l0_ledger = Ledger()
            plan = plans[self] = GenericPlan._from_word(self, ledger)
            if (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes

                journal.generic(self, 32+runtime_bytes(plan, (self, self.program, self.pool, ledger)))
        return plan

    def compact_full(self, steps):
        """Avoid materializing a huge observer that a later pass erases.

        Ordinary short queries retain their existing dispatch. Only the rare
        large-horizon path inspects this structural possibility; no per-Word
        flag or per-input answer is retained.
        """
        if steps.bit_length() <= 32 or not self.deltas or self.calls:
            return None
        rows = self.program
        if (not any(len(s) == 1 and len(t) == 2 for s, _, t in rows) or
                not any(len(s) == 1 and not t for s, _, t in rows)):
            return None
        # A finite ordinary body cannot create an exponentially large dead
        # intermediate. Nor can a cycle with only one returning branch.
        # Avoid creating a second cooked plan for such already solved Words.
        reverse = {}
        for sources, _, targets in rows:
            if len(sources) == 1:
                for target in targets:
                    reverse.setdefault(target, []).append(sources[0])
        growing = False
        for sources, _, targets in rows:
            if len(sources) != 1 or len(targets) != 2:
                continue
            reached, pending = {sources[0]}, [sources[0]]
            while pending:
                for previous in reverse.get(pending.pop(), ()):
                    if previous not in reached:
                        reached.add(previous)
                        pending.append(previous)
            if all(target in reached for target in targets):
                growing = True
                break
        if not growing:
            return None
        plan = self.generic()
        cert = plan.certificate()
        return plan if cert is not None and cert.kind == 'TOTAL_FLOW' else None

    @property
    def finite_delta_pcs(self):
        return (self._finite_pcs or ()) if self.deltas else ()

    @property
    def finite_pcs(self):
        if self.family != 'D0':
            return ()
        if self._finite_pcs is None:
            from finite_d0 import closure
            self._finite_pcs = closure(self.program)
        return self._finite_pcs

    def supply_finite(self, variable):
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside component')
        if self.family != 'D0':
            return False
        plan = self.pool._finite.get(self)
        if plan is not None:
            return plan.supply_finite(variable)
        finite = frozenset(self.finite_pcs)
        return all(pc in finite for pc, row in enumerate(self.program) if variable in row[2])

    def last_supply(self, mask, variable):
        mask, variable = _natural(mask, 'mask'), _natural(variable, 'variable')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside component')
        plan = self.pool._finite.get(self)
        if plan is not None:
            return plan.last_supply(mask, variable)
        if not self.supply_finite(variable):
            raise Pending('variable has a producer outside the finite D0 closure')
        if not any(variable in row[2] for row in self.program):
            return 0, -1
        from finite_d0 import get_plan
        plan = get_plan(self)
        return (0, -1) if plan is None else plan.last_supply(mask, variable)

    def activity(self):
        """Optional exact internal observations over already populated D0 paths."""
        if self.family != 'D0':
            raise Pending('activity observations require a D0 component')
        cache = getattr(self.pool, '_activities', None)
        if cache is None:
            cache = self.pool._activities = {}
        known = cache.get(self)
        if known is None:
            from d0_activity import ActivityQueries
            known = cache[self] = ActivityQueries(self)
            if (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes

                journal.activity(self, 32+runtime_bytes(known, (self, known.graph)))
        return known


_PACKED_CHAIN_DEPTH = 8
_SPINE_EVENTS = 127
_SPINE_RUNS = 8


def _chain_syntax(program, width, *, decoded=False):
    depth, remainder = divmod(len(program), 2)
    if depth < _PACKED_CHAIN_DEPTH or not remainder:
        return None
    def tagged(item, tag):
        return isinstance(item, tuple) and len(item) == 2 and type(item[0]) is int and item[0] == tag
    if not tagged(program[0], 1) or not tagged(program[depth], 0):
        return None
    counters, coordinate = bytearray((depth+7)//8), 0
    for at in range(depth):
        start, end = program[at], program[-1-at]
        if not tagged(start, 1) or not tagged(end, 2) or end[1] is not None:
            return None
        sources, guards, targets = start[1] if decoded else _event_row(start[1], True)
        if sources != (coordinate,) or guards or targets not in ((), (coordinate+1,)):
            return None
        if targets:
            counters[at//8] |= 1 << (at%8)
        coordinate += 1+len(targets)
    leaf = program[depth][1] if decoded else _event_row(program[depth][1])
    for v in sum(leaf, ()):
        if v != coordinate:
            return None
        coordinate += 1
    if coordinate == width:
        return depth, int.from_bytes(counters, 'little'), tuple(map(len, leaf))
    return None


def _chain_program(syntax):
    depth, counters, leaf = syntax
    flags = counters.to_bytes((depth+7)//8, 'little')
    coordinate = 0
    for at in range(depth):
        counter = (coordinate+1,) if flags[at//8] >> (at%8) & 1 else ()
        yield 1, ((coordinate,), (), counter)
        coordinate += 1+len(counter)
    row = []
    for count in leaf:
        row.append(tuple(range(coordinate, coordinate+count)))
        coordinate += count
    yield 0, tuple(row)
    for _ in range(depth):
        yield 2, None


class _ChainWord(Word):
    """A canonical unary unguarded CALL chain, with a single leaf row."""
    __slots__ = ('syntax', 'identity')

    def __init__(self, pool, width, syntax):
        self.pool, self.kind, self.width, self.syntax = pool, 8, width, syntax
        self.depth = self.calls = syntax[0]
        source, guards, targets = syntax[2]
        self.deltas = int(source == 2)
        guard = width-guards-targets
        self.identity = tuple(range(width))
        self.parameters = self.identity[guard:guard+guards]
        self.owned = self.identity[:guard]+self.identity[guard+guards:] if guards else self.identity
        self.call_spans = ((0, 2*self.calls+1),)
        self.supported, self._strategy = False, 'pending'
        self.prepared = self._finite_pcs = self._reduction = self._hierarchy = self._hierarchy_short = self._mask_code = None
        self._phase_tried = False

    @property
    def program(self):
        try:
            return Word.program.__get__(self)
        except AttributeError:
            program = tuple(_chain_program(self.syntax))
            Word.program.__set__(self, program)
            return program

    @property
    def object_identity(self):
        try:
            program = Word.program.__get__(self)
        except AttributeError:
            program = tuple(_chain_program(self.syntax))
        return 1, self.width, program

    def body(self):
        depth, counters, leaf = self.syntax
        offset = 1+(counters & 1)
        return (depth-1, counters >> 1, leaf), range(offset, self.width)


class _SpineEvents:
    """A slice of an ancestor tape, in the canonical coordinates of a child."""
    __slots__ = ('tape', 'lo', 'hi', 'runs', 'fingerprint', 'header')

    def __init__(self, tape, lo, hi, runs, fingerprint, header):
        self.tape, self.lo, self.hi, self.runs = tape, lo, hi, runs
        self.fingerprint, self.header = fingerprint, header

    def __hash__(self):
        return self.fingerprint

    def __eq__(self, other):
        if isinstance(other, _SpineEvents):
            if (self.tape is other.tape and self.lo == other.lo and self.hi == other.hi and
                    self.runs == other.runs):
                return True
            if self.fingerprint != other.fingerprint or self.hi-self.lo != other.hi-other.lo:
                return False
            other = other.materialize()
        if isinstance(other, tuple):
            return len(other) == self.hi-self.lo and self.materialize() == other
        return NotImplemented

    def backing_coordinates(self):
        for run in self.runs:
            yield from run

    def materialize(self):
        local = {v: i for i, v in enumerate(self.backing_coordinates())}
        events = [(1, self.header)]
        for tag, row in self.tape[self.lo+1:self.hi]:
            if row is None:
                events.append((2, None))
                continue
            roles = []
            for role in row:
                if not role:
                    roles.append(())
                elif len(role) == 1:
                    roles.append((local[role[0]],))
                else:
                    a, b = local[role[0]], local[role[1]]
                    roles.append((a, b) if a < b else (b, a))
            events.append((tag, tuple(roles)))
        return tuple(events)

    def child(self, lo, hi, mapping, events, coordinates):
        return _spine_slice(self.tape, self.lo+lo, self.lo+hi,
                            (coordinates[v] for v in mapping), events)


def _spine_slice(tape, lo, hi, coordinates, events):
    runs = []
    first = previous = -2
    for v in coordinates:
        if v != previous+1:
            if first >= 0:
                runs.append(range(first, previous+1))
                if len(runs) == _SPINE_RUNS:
                    return None
            first = v
        previous = v
    runs.append(range(first, previous+1))
    return _SpineEvents(tape, lo, hi, tuple(runs), hash(events), events[0][1])


class _SpineWord(Word):
    __slots__ = ('_view',)

    def __init__(self, pool, width, metadata, view):
        # The ordinary metadata scan has already established that this is
        # exactly one complete root call with canonical, decoded roles.
        self.pool, self.kind, self.width, self._view = pool, 8, width, view
        _, self.owned, self.parameters, self.deltas, self.calls, self.call_spans, self.depth = metadata
        self.supported, self._strategy = False, 'pending'
        self.prepared = self._finite_pcs = self._reduction = self._hierarchy = self._hierarchy_short = self._mask_code = None
        self._phase_tried = False

    @property
    def program(self):
        try:
            return Word.program.__get__(self)
        except AttributeError:
            program = self._view.materialize()
            Word.program.__set__(self, program)
            if (journal := self.pool._journal) is not None:
                from d0_journal import runtime_bytes

                journal.retained += runtime_bytes(program)
            return program

    @property
    def object_identity(self):
        try:
            program = Word.program.__get__(self)
        except AttributeError:
            program = self._view.materialize()
        return 1, self.width, program


def _intern_spine(pool, width, metadata, view):
    key = 8, width, view
    word = pool._words.get(key)
    if word is None:
        word = pool._words[key] = _SpineWord(pool, width, metadata, view)
        if (journal := pool._journal) is not None:
            from d0_journal import runtime_bytes

            journal.add(8, word, runtime_bytes(view, (view.tape,)))
    return word


def _intern_chain(pool, width, syntax):
    key = 8, width, syntax
    known = pool._words.get(key)
    if known is None:
        known = pool._words[key] = _ChainWord(pool, width, syntax)
        if (journal := pool._journal) is not None:
            journal.add(8, known, syntax.__sizeof__())
    return known


def intern_word(pool, kind, width, program, prepared=None):
    return _intern_word(pool, kind, width, program, prepared)


def _intern_word(pool, kind, width, program, prepared=None, *, decoded=False, chain_checked=False):
    if kind == 8 and prepared is None and not chain_checked:
        if not decoded:
            width = _natural(width, 'width')
        syntax = _chain_syntax(program, width, decoded=decoded)
        if syntax is not None:
            return _intern_chain(pool, width, syntax)
    key = kind, width, program
    known = pool._words.get(key)
    if known is None:
        known = (Word._from_decoder(pool, kind, width, program, prepared) if decoded else
                 Word(pool, kind, width, program, prepared))
        pool._words[kind, width, known.program] = known
        if (journal := pool._journal) is not None:
            journal.add(kind if kind != 5 else None, known, known.program.__sizeof__())
    elif prepared is not None and known.prepared is None:
        if prepared.width != known.width or known.family != 'D0':
            raise ValueError('incompatible prepared component')
        known.prepared = prepared
        if (journal := pool._journal) is not None:
            journal.fact(kind, known, 81, None)
    return known


remember_word = intern_word


def remember_flat(pool, program, width, prepared):
    program = tuple(program)
    kind = 5 if any(row[1] for row in program) else 6
    return intern_word(pool, kind, width, program, prepared)


def _remember_decoded_flat(pool, program, width, prepared):
    kind = 5 if hasattr(prepared, 'flow') else 6
    return _intern_word(pool, kind, width, program, prepared, decoded=True)


@dataclass(frozen=True, slots=True)
class Part:
    word: Word
    local_to_global: tuple

    @property
    def owned(self):
        return tuple(self.local_to_global[i] for i in self.word.owned)

    @property
    def owned_local(self):
        return self.word.owned

    @property
    def parameters(self):
        return tuple(self.local_to_global[i] for i in self.word.parameters)

    @property
    def family(self):
        return self.word.family

    def prepare(self):
        return self.word.prepare()

    @property
    def supported(self):
        return self.word.supported

    def solver(self):
        return self.word.solver()


_OWNER_ZERO = tuple((0, i) for i in range(16))
_IDENTITY_ROUTES = tuple(_OWNER_ZERO[:width] for width in range(17))


@lru_cache(maxsize=128)
def _small_identity_routes(width, parameters):
    return tuple(None if i in parameters else _OWNER_ZERO[i] for i in range(width))


class _IdentityRoutes:
    __slots__ = ('width', 'parameters')

    def __init__(self, width, parameters):
        self.width, self.parameters = width, parameters

    def __getitem__(self, i):
        if not 0 <= i < self.width:
            raise IndexError(i)
        parameters = self.parameters
        at = bisect_left(parameters, i)
        return None if at < len(parameters) and parameters[at] == i else (0, i)

    def __len__(self):
        return self.width

    def __iter__(self):
        parameters = iter(self.parameters)
        following = next(parameters, self.width)
        for i in range(self.width):
            if i == following:
                yield None
                following = next(parameters, self.width)
            else:
                yield 0, i


class Recipe:
    __slots__ = ('width', 'parts', '_routes', 'parameters', 'complete', 'indices',
                 'known_indices', 'd0_complete', 'has_calls', '_identity', '_known_identity',
                 '_execution', '_repeated', '_flat_execution', '_additive')

    def __init__(self, width, parts, *, additive=()):
        self.width, self.parts = _natural(width, 'width'), tuple(parts)
        self._additive = additive
        self._flat_execution = False if additive else None
        if len(self.parts) == 1:
            part = self.parts[0]
            word, mapping = part.word, part.local_to_global
            if (type(word) in (Word, _ChainWord, _SpineWord) and word.width == self.width and
                    type(mapping) is tuple and len(mapping) == self.width and
                    (isinstance(word, _ChainWord) and mapping is word.identity or
                     all(type(v) is int and i == v for i, v in enumerate(mapping)))):
                self.parameters = word.parameters
                if self.width <= 16 and type(word) is Word:
                    # A small bounded index shares immutable route tuples
                    # across pools, including individually restored roots.
                    self._routes = (_small_identity_routes(self.width, self.parameters)
                                    if self.parameters else _IDENTITY_ROUTES[self.width])
                else:
                    self._routes = _IdentityRoutes(self.width, self.parameters)
                self.complete = self._known_identity = word.supported
                self.d0_complete = self._identity = word.family == 'D0'
                self.indices = mapping if self._identity else self.parameters
                self.known_indices = mapping if self._known_identity else self.parameters
                self.has_calls, self._execution, self._repeated = bool(word.calls), None, 0
                return
        # Each component map must account for at most its validated word width.
        if self.width > sum(part.word.width for part in self.parts):
            raise ValueError('missing coordinates or a shared parameter is written')
        routes, parameters, mentioned, previous = [None]*width, set(), set(), -1
        pending_d0, pending_known = (set(), set()) if additive else ((), ())
        for index, part in enumerate(self.parts):
            mapping = part.local_to_global
            if (not isinstance(mapping, tuple) or len(mapping) != part.word.width or
                    len(set(mapping)) != len(mapping)):
                raise ValueError('invalid component coordinate map')
            for v in mapping:
                if _natural(v, 'coordinate') >= width:
                    raise ValueError('component coordinate outside recipe')
            mentioned.update(mapping)
            parameters.update(part.parameters)
            first = min(v for v in part.owned if v not in additive) if additive else min(part.owned)
            if first <= previous:
                raise ValueError('components must be ordered by their least owned coordinate')
            previous = first
            for local in part.word.owned:
                global_v = mapping[local]
                if global_v in additive:
                    if part.family != 'D0':
                        pending_d0.add(global_v)
                    if not part.supported:
                        pending_known.add(global_v)
                    continue
                if routes[global_v] is not None:
                    raise ValueError('two components write the same variable')
                routes[global_v] = index, local
        if (not self.parts or len(mentioned) != width or
                any(routes[v] is not None for v in parameters)):
            raise ValueError('missing coordinates or a shared parameter is written')
        self._routes, self.parameters = tuple(routes), tuple(sorted(parameters))
        self.complete = all(part.supported for part in self.parts)
        self.d0_complete = all(part.family == 'D0' for part in self.parts)
        self.has_calls = any(part.word.calls for part in self.parts)
        self.indices = tuple(v for v, route in enumerate(routes)
                             if v not in pending_d0 and (route is None or self.parts[route[0]].family == 'D0'))
        self.known_indices = tuple(v for v, route in enumerate(routes)
                                   if v not in pending_known and (route is None or self.parts[route[0]].supported))
        self._identity = (self.d0_complete and len(self.parts) == 1 and
                          self.parts[0].local_to_global == tuple(range(width)))
        self._known_identity = (self.complete and len(self.parts) == 1 and
                               self.parts[0].local_to_global == tuple(range(width)))
        self._execution, self._repeated = None, 0

    def _runtime(self):
        """Keep the durable recipe and its original ordering for old readers."""
        plan = self._flat_execution
        if plan is None and not self.has_calls:
            self._flat_execution = plan = _additive_recipe(self) or False
            if plan and (journal := self.parts[0].word.pool._journal) is not None:
                from d0_journal import runtime_bytes

                journal.retained += runtime_bytes(plan, tuple(part.word for part in plan.parts))
        return plan or self

    def _gather(self, values, mapping):
        if self._additive:
            return tuple(0 if v in self._additive else values[v] for v in mapping)
        return tuple(map(values.__getitem__, mapping))

    def _scatter(self, part, result, output):
        additive = self._additive
        if additive:
            for local in part.word.owned:
                v = part.local_to_global[local]
                if v in additive:
                    output[v] += result[local]
                else:
                    output[v] = result[local]
        else:
            _scatter(part, result, output)

    @property
    def routes(self):
        routes = self._routes
        if isinstance(routes, _IdentityRoutes) and not isinstance(self.parts[0].word, _ChainWord):
            return tuple(routes)
        return routes

    def _prepare(self):
        """Derive execution groups from exact operators, never regional leaves."""
        entries, counts = [], {}
        for index, part in enumerate(self.parts):
            if part.family != 'D0':
                continue
            prepared = part.prepare()
            key = ((5, prepared.flow) if part.word.kind == 5 else
                   (6, prepared.width, prepared.active, prepared.kernel, prepared.support))
            counts[key] = counts.get(key, 0)+1
            entries.append((index, part.local_to_global, prepared, key))
        repeated = {key: index for index, key in enumerate(key for key in counts if counts[key] > 1)}
        self._execution = tuple((index, mapping, prepared, repeated.get(key, -1))
                                for index, mapping, prepared, key in entries)
        self._repeated = len(repeated)
        if entries and (journal := entries[0][2].pool._journal) is not None:
            journal.retained += 40+80*len(entries)

    def _apply(self, values, steps):
        if self._identity:
            return self.parts[0].prepare()._apply(values, steps)
        if self._additive and self.d0_complete and self._execution is not None:
            fused = self._apply_fused_d0(values, steps)
            if fused is not None:
                return fused
        output = list(values)
        self._write_d0(values, steps, output)
        return tuple(output) if self.d0_complete else tuple(map(output.__getitem__, self.indices))

    def _apply_fused_d0(self, values, steps):
        if self.width > 128 or not 1 < steps <= 65536 or _INTEGER_BITS.get():
            return None
        mask = sum(1 << v for v, value in enumerate(values) if value and v not in self._additive)
        memo = self._fused_d0
        if memo is None or memo[0] != steps or memo[1] != mask:
            previous = self._fused_d0_previous
            if previous is None or previous[0] != steps or previous[1] != mask:
                memo = self._find_fused(steps, mask)
                if memo is None:
                    self._remember_fused(steps, mask, 1, insert=True)
                    return None
            else:
                self._fused_d0, self._fused_d0_previous = previous, memo
                memo = previous
        rows = memo[2]
        if type(rows) is int:
            if rows < 4:
                self._remember_fused(steps, mask, rows+1)
                return None
            rows = self._fuse_d0(mask, steps) if mask.bit_count() <= 32 else None
            self._remember_fused(steps, mask, rows)
            rows = self._fused_d0[2]
        if rows is None:
            return None
        from d0_hot import row_dot

        return tuple(map(row_dot, rows, repeat(values)))

    def _find_fused(self, steps, mask):
        extra = self._fused_d0_extra
        if extra is not None:
            for index, memo in enumerate(extra):
                if memo[0] == steps and memo[1] == mask:
                    for at in range(index, 0, -1):
                        extra[at] = extra[at-1]
                    extra[0] = self._fused_d0_previous
                    self._fused_d0, self._fused_d0_previous = memo, self._fused_d0
                    return memo
        return None

    def _fused_bytes(self):
        size = self._fused_d0[3] if self._fused_d0 is not None else 0
        if self._fused_d0_previous is not None:
            size += self._fused_d0_previous[3]
        if (extra := self._fused_d0_extra) is not None:
            size += getsizeof(extra) + sum(memo[3] for memo in extra)
        return size

    def _remember_fused(self, steps, mask, rows, *, insert=False):
        size = _FUSED_MEMO_BYTES
        if steps > 256:
            size += getsizeof(steps)
        if mask > 256:
            size += getsizeof(mask)
        if type(rows) is tuple:
            from d0_journal import runtime_bytes

            row_bytes = runtime_bytes(rows)
            if size+row_bytes+getsizeof(size+row_bytes) <= _FUSED_CACHE_BYTES:
                size += row_bytes
            else:
                rows = None
        size += getsizeof(size) if size > 256 else 0
        journal = self.parts[0].word.pool._journal
        before = self._fused_bytes() if journal is not None else 0
        extra = self._fused_d0_extra
        if insert:
            prior = self._fused_d0_previous
            if prior is not None:
                if extra is None:
                    self._fused_d0_extra = extra = [prior]
                else:
                    if len(extra) == _FUSED_EXTRA_SLOTS:
                        extra.pop()
                    extra.insert(0, prior)
            self._fused_d0_previous = self._fused_d0
        self._fused_d0 = (steps, mask, rows, size)
        retained = self._fused_bytes()
        while extra and retained > _FUSED_CACHE_BYTES:
            extra.pop()
            if not extra:
                self._fused_d0_extra = None
            retained = self._fused_bytes()
        if retained > _FUSED_CACHE_BYTES and self._fused_d0_previous is not None:
            retained -= self._fused_d0_previous[3]
            self._fused_d0_previous = None
        if journal is not None:
            journal.retained += retained-before

    def _fuse_d0(self, mask, steps):
        # With fixed entry support, every lane is one linear operator. A
        # positive unit seed fixes the guards; increasing one coordinate by
        # one gives the corresponding column without making a dense matrix.
        seed = tuple(int(bool(mask & (1 << v))) for v in range(self.width))
        rows = [[] for _ in seed]
        for v in self.parameters:
            rows[v].append((v, 1))
        for v in self._additive:
            rows[v].append((v, 1))
        try:
            with numeric_budget(1024, aggregate_bits=1 << 18):
                for part in self.parts:
                    mapping, owned = part.local_to_global, part.word.owned
                    local = self._gather(seed, mapping)
                    positive = tuple(v for v in owned if local[v])
                    if not positive:
                        continue
                    prepared = part.prepare()
                    support = sum(1 << v for v, value in enumerate(local) if value)
                    base = prepared._apply(local, steps, support)
                    if len(positive) == 1:
                        source = mapping[positive[0]]
                        for v in owned:
                            if base[v]:
                                rows[mapping[v]].append((source, base[v]))
                    else:
                        varied = list(local)
                        for source in positive:
                            varied[source] = 2
                            changed = prepared._apply(tuple(varied), steps, support)
                            varied[source] = 1
                            for v in owned:
                                if coefficient := changed[v]-base[v]:
                                    rows[mapping[v]].append((mapping[source], coefficient))
        except RuntimeError as exc:
            if str(exc) != LIMIT_ERROR:
                raise
            return None
        if sum(map(len, rows)) > 256 or sum(c.bit_length() for row in rows for _, c in row) > 1 << 14:
            return None
        return tuple(map(tuple, rows))

    def _write_d0(self, values, steps, output):
        if self._execution is None:
            self._prepare()
        # Only genuinely repeated operators pay for an input dictionary.  Its
        # lifetime is this query; matrices/paths remain the durable knowledge.
        reused = [{} for _ in range(self._repeated)]
        get_value = values.__getitem__
        for index, mapping, prepared, group in self._execution:
            local = self._gather(values, mapping) if self._additive else tuple(map(get_value, mapping))
            if group < 0:
                result = prepared._apply(local, steps)
            else:
                result = reused[group].get(local)
                if result is None:
                    result = reused[group][local] = prepared._apply(local, steps)
            if self._additive:
                self._scatter(self.parts[index], result, output)
            else:
                for v in self.parts[index].word.owned:
                    output[mapping[v]] = result[v]

    def _apply_known(self, values, steps):
        if self.d0_complete:
            return self._apply(values, steps)
        if self._known_identity:
            return _execute_part(self.parts[0], values, steps)
        output = list(values)
        self._write_known(values, steps, output)
        return tuple(output) if self.complete else tuple(map(output.__getitem__, self.known_indices))

    def _write_known(self, values, steps, output):
        self._write_d0(values, steps, output)
        for part in self.parts:
            if part.family == 'D0' or not part.supported:
                continue
            local = self._gather(values, part.local_to_global)
            self._scatter(part, _execute_part(part, local, steps), output)

    def _apply_total(self, values, steps, evaluated=None, executor=None):
        if not steps:
            return values
        if self.complete and evaluated is None:
            return check_state_bits(self._apply_known(values, steps))
        work = (_hierarchy_work(self.parts, values, steps, evaluated, executor)
                if executor is not None and self.has_calls else None)
        output = list(values)
        self._write_known(values, steps, output)
        for index, part in enumerate(self.parts):
            if part.supported:
                continue
            if evaluated is not None and index == evaluated[0]:
                result = evaluated[1]
            elif work is not None and index in work[0]:
                inputs, jobs, costs = work
                if index in jobs:
                    continue
                key, entry = inputs[index]
                start = perf_counter_ns()
                result = _execute_part(part, entry, steps)
                _record_work(costs, key, perf_counter_ns()-start)
            else:
                local = self._gather(values, part.local_to_global)
                result = _execute_part(part, local, steps)
            self._scatter(part, result, output)
        if work is not None:
            inputs, jobs, costs = work
            for index, job in jobs.items():
                result, elapsed = job.result()
                _record_work(costs, inputs[index][0], elapsed)
                _scatter(self.parts[index], result, output)
        return check_state_bits(tuple(output))


class _AdditiveRecipe(Recipe):
    # Only recipes with shared sinks can learn these transient operators.
    __slots__ = ('_fused_d0', '_fused_d0_previous', '_fused_d0_extra')

    def __init__(self, width, parts, *, additive):
        super().__init__(width, parts, additive=additive)
        self._fused_d0 = self._fused_d0_previous = self._fused_d0_extra = None


def _scatter(part, result, output):
    for local in part.word.owned:
        output[part.local_to_global[local]] = result[local]


_PHASE_COLD_SOLVER = {'prefix': '_extension_plans', 'reduced': '_reductions', 'resource': '_resources'}


def _apply_one_pass(word, values):
    from l0_generic import one_pass

    state = list(values)
    return tuple(state) if one_pass(word.program, state) else values


def _bounded_specialized_zero(word, values, steps, variable):
    pool = word.pool
    if word._strategy == 'resource':
        plan = pool._resources.get(word)
    else:
        plans = getattr(pool, '_extension_plans', None)
        prepared = plans.get(word) if plans else None
        plan = prepared._mono if prepared is not None else None
    if plan is None:
        return None
    generic_plans = getattr(pool, '_l0_generic', None)
    generic = generic_plans.get(word) if generic_plans else None
    if generic is not None and (generic._linear or generic._flat or generic._quadratic or
                                generic._geometric or generic._next or generic._face or
                                generic._four or generic._late or generic._ray_hint):
        return None
    return plan.bounded_zero_probe(values, steps, variable)


def _run_pending(word, values, steps, stop=None):
    if steps < 256:
        return word.generic().run(values, steps, stop)
    if (plan := return_quotient(word)) is not None:
        from l0_generic import Result, one_pass

        if stop is not None and not values[stop]:
            return Result(values, 0, 0, 'FOUND', {})
        probe = list(values)
        for index in range(1, 5):
            entry = probe.copy()
            one_pass(word.program, probe)
            if stop is not None and not probe[stop]:
                return Result(tuple(probe), index, index, 'FOUND', {})
            if probe == entry:
                return Result(tuple(probe), steps, None, 'NEVER' if stop is not None else 'UP_TO', {})
        if recognize_mode(plan, values) is not None:
            date = plan._first_zero(values, stop) if stop is not None else None
            found = date is not None and date <= steps
            actual = date if found else steps
            status = 'FOUND' if found else 'NEVER' if stop is not None and date is None else 'UP_TO'
            return Result(plan._apply(values, actual), actual, date if found else None,
                          status, {})
    result = word.generic().run(values, steps, stop)
    stats = result.stats
    if stats.get('literal_passes', 0)+stats.get('probe_literal_passes', 0) >= 8:
        learn_return_quotient(word)
    return result


def _execute_part(part, values, steps):
    word = part.word
    if word.calls:
        from hierarchy import run_word

        return run_word(word, values, steps).values
    if not part.supported:
        if steps == 1:
            return _apply_one_pass(word, values)
        if 4 <= steps <= 32:
            from l0_generic import _apply_short

            return _apply_short(word.program, values, steps)
        return _run_pending(word, values, steps).values
    if steps == 1 and word._strategy in ('prefix', 'pair', 'return'):
        return _apply_one_pass(word, values)
    if steps >= 64 and not word._phase_tried and word.width <= 64 and len(word.program) <= 256:
        slot = _PHASE_COLD_SOLVER.get(word._strategy)
        if slot is not None and word not in getattr(word.pool, slot, ()):
            from l0_generic import GenericPlan

            if GenericPlan.dynamic:
                from l0_dynamic import advance

                # Only the first cold query takes this route. Subsequent
                # queries can reuse the specialized solver and its cache.
                word._phase_tried = True
                result = advance(word.program, values, steps)
                if result.complete:
                    return result.values
                values, steps = result.values, steps-result.steps
    compact = word.compact_full(steps) if steps.bit_length() > 32 and word.deltas else None
    return compact.run(values, steps).values if compact is not None else part.solver()._apply(values, steps)


def _hierarchy_work(parts, values, steps, evaluated, executor):
    pending = [(i, part) for i, part in enumerate(parts)
               if not part.supported and (evaluated is None or i != evaluated[0])]
    if len(pending) < 2:
        return None
    pool = pending[0][1].word.pool
    costs = getattr(pool, '_hierarchy_costs', None)
    if costs is None:
        costs = pool._hierarchy_costs = {}
    inputs, expensive = {}, []
    for i, part in pending:
        entry = tuple(map(values.__getitem__, part.local_to_global))
        mask = sum(1 << v for v, value in enumerate(entry) if value)
        key = part.word, steps.bit_length(), mask, max(entry).bit_length().bit_length()
        inputs[i] = key, entry
        estimate = costs.get(key, (0, 0))[1]
        if estimate >= 2_000_000:
            expensive.append((estimate, i, part))
    jobs = {}
    if len(expensive) > 1:
        expensive.sort(reverse=True)
        limits = _INTEGER_BITS.get(), _AGGREGATE_BITS.get()
        for _, i, part in expensive[1:]:
            word = part.word
            jobs[i] = executor.submit(_execute_isolated, word.kind, word.width, tuple(word.program),
                                      inputs[i][1], limits, steps)
    return inputs, jobs, costs


def _record_work(costs, key, elapsed):
    last = costs.get(key)
    if last is not None or len(costs) < 128:
        costs[key] = elapsed, min(elapsed, last[0]) if last is not None else 0


_worker = thread_local()


def _execute_isolated(kind, width, program, values, limits, steps):
    from d0 import Pool

    pool = getattr(_worker, 'pool', None)
    if pool is None:
        pool = _worker.pool = Pool()
    if len(pool._words) >= 128:
        syntax = _chain_syntax(program, width) if kind == 8 else None
        if (kind, width, program if syntax is None else syntax) not in pool._words:
            pool = Pool()
    word = intern_word(pool, kind, width, program)
    start = perf_counter_ns()
    part = Part(word, tuple(range(width)))
    numeric_limit, aggregate_limit = limits
    if numeric_limit:
        with numeric_budget(numeric_limit, aggregate_bits=aggregate_limit):
            result = _execute_part(part, values, steps)
    else:
        result = _execute_part(part, values, steps)
    return result, perf_counter_ns()-start


def intern_recipe(pool, width, parts):
    parts = tuple(part if isinstance(part, Part) else Part(part[0], tuple(part[1])) for part in parts)
    if len(parts) == 1 and isinstance(parts[0].word, _ChainWord):
        part = parts[0]
        mapping, identity = part.local_to_global, part.word.identity
        if (mapping is not identity and mapping == identity and
                all(type(v) is int for v in mapping)):
            parts = (Part(part.word, identity),)
    key = width, tuple((part.word, part.local_to_global) for part in parts)
    known = pool._recipes.get(key)
    if known is None:
        known = pool._recipes[key] = Recipe(width, parts)
        if (journal := pool._journal) is not None:
            routes = known._routes
            if isinstance(routes, _IdentityRoutes):
                route_bytes = getsizeof(routes)
            elif len(parts) == 1 and known.parameters is parts[0].word.parameters and width <= 16:
                route_bytes = 0  # Interned route atoms are shared by all pools.
            else:
                route_bytes = width*16
            journal.add(7, known, parts.__sizeof__()+len(parts)*112+route_bytes)
    return known


remember_recipe = intern_recipe


@dataclass(frozen=True, slots=True)
class Projection:
    indices: tuple
    values: tuple
    width: int
    steps: int

    @property
    def known_mask(self):
        return sum(1 << i for i in self.indices)

    @property
    def complete(self):
        return len(self.indices) == self.width


@dataclass(frozen=True, slots=True)
class ProjectionEvaluation:
    indices: tuple
    values: tuple
    width: int
    steps: int
    first_zero: object
    terminated: bool

    @property
    def known_mask(self):
        return sum(1 << i for i in self.indices)

    @property
    def complete(self):
        return len(self.indices) == self.width


@dataclass(frozen=True, slots=True)
class Child:
    """Body analysis uses BODY passes; its caller's repetition count is unknown."""
    analysis: object
    local_to_global: tuple
    header: tuple
    caller_width: int

    def project(self, values):
        values = _vector(values, self.caller_width)
        return tuple(values[i] for i in self.local_to_global)


class Analysis:
    __slots__ = ('pool', 'recipe', 'pid', 'limits')

    def __init__(self, pool, recipe, pid=None, limits=None):
        self.pool, self.recipe, self.pid, self.limits = pool, recipe, pid, limits

    @property
    def parts(self):
        return self.recipe.parts

    @property
    def width(self):
        return self.recipe.width

    @property
    def complete(self):
        return self.recipe._runtime().complete

    @property
    def available(self):
        """Exact finite-T evaluation, independently of the legacy solver census."""
        return True

    @property
    def routes(self):
        routes = self.recipe._routes
        return tuple(routes) if isinstance(routes, _IdentityRoutes) else routes

    @property
    def parameters(self):
        return self.recipe.parameters

    def apply_d0(self, values, steps=1):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps:
            return Projection(tuple(range(self.width)), values, self.width, 0)
        recipe = self.recipe._runtime()
        output = check_state_bits(recipe._apply(values, steps))
        return Projection(recipe.indices, output, self.width, steps)

    def apply(self, values, steps=1, *, executor=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps:
            return values
        recipe = self.recipe if steps == 1 else self.recipe._runtime()
        if recipe._identity:
            return check_state_bits(recipe._apply(values, steps))
        if recipe.complete:
            return check_state_bits(recipe._apply_known(values, steps))
        return recipe._apply_total(values, steps, executor=executor)

    def first_zero(self, values, variable):
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        return self._first_zero(values, variable)

    def _first_zero(self, values, variable, recipe=None):
        if not values[variable]:
            return 0
        recipe = self.recipe._runtime() if recipe is None else recipe
        route = recipe._routes[variable]
        if route is None:
            return None
        component, local = route
        part = recipe.parts[component]
        if not part.supported:
            raise Pending('first zero requires the pending component evaluator')
        if part.family != 'D0':
            return part.solver()._first_zero(recipe._gather(values, part.local_to_global), local)
        word = part.word
        prepared = word.prepared
        if prepared is None:
            if all(source[0] != local for source, _, _ in word.program):
                return None
        else:
            support = prepared.support
            inherent = (support.columns[local] & (1 << local) if support.columns else
                        support._never_zero(local))
            if inherent:
                return None
        mask = sum(1 << i for i, v in enumerate(part.local_to_global) if values[v] and v not in recipe._additive)
        return word._d0_first_zero(mask, local)

    def first_zero_global(self, values, variable):
        """FOUND/NEVER through a global proof; None means unavailable."""
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        from l0_generic import Zero
        if not values[variable]:
            return Zero('FOUND', 0, 'initial-zero', {})
        recipe = self.recipe._runtime()
        route = recipe._routes[variable]
        if route is None:
            proof = 'additive-positive' if variable in recipe._additive else 'immutable-positive'
            return Zero('NEVER', 0, proof, {})
        index, local = route
        part = recipe.parts[index]
        if part.supported:
            date = self._first_zero(values, variable, recipe)
            return Zero('NEVER', 0, 'known-component', {}) if date is None else Zero('FOUND', date, 'known-component', {})
        if part.word.calls:
            if part.word.deltas:
                return None
            from hierarchy import bounded_mass_root_zero, stabilized_root_zero
            from hierarchy_support import first_zero as first_support_zero

            projected = tuple(map(values.__getitem__, part.local_to_global))
            found = stabilized_root_zero(part.word, projected, local)
            if found is not None:
                return Zero('FOUND', 1, 'hierarchical', {}) if found else Zero('NEVER', 0, 'hierarchical', {})
            date = first_support_zero(part.word, projected, local)
            if date is not None:
                return (Zero('FOUND', date, 'hierarchical-support', {}) if date >= 0 else
                        Zero('NEVER', 0, 'hierarchical-support', {}))
            date = bounded_mass_root_zero(part.word, projected, local)
            if date is not None:
                return (Zero('FOUND', date, 'hierarchical-mass', {}) if date >= 0 else
                        Zero('NEVER', 0, 'hierarchical-mass', {}))
            return None
        projected = recipe._gather(values, part.local_to_global)
        if (quotient := return_quotient(part.word)) is not None:
            if recognize_mode(quotient, projected) is not None:
                date = quotient._first_zero(projected, local)
                if date is None:
                    return Zero('NEVER', 0, 'return-quotient', {})
                return Zero('FOUND', date, 'return-quotient', {})
            if inactive_entry(part.word.program, projected):
                return Zero('NEVER', 0, 'inactive-return-entry', {})
        return part.word.generic().first_zero_global(projected, local)

    def first_zero_until(self, values, steps, variable):
        """FOUND, UP_TO or a proved NEVER; never starts an unlimited search."""
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        if not values[variable]:
            from l0_generic import Zero
            return Zero('FOUND', 0, 'initial-zero', {})
        base = self.recipe
        recipe = base if steps == 1 and base.d0_complete else base._runtime()
        route = recipe._routes[variable]
        if route is not None and steps:
            index, local = route
            return self._part_first_zero_until(values, steps, recipe, recipe.parts[index], local)
        from l0_generic import Zero
        if route is None:
            proof = 'additive-positive' if variable in recipe._additive else 'immutable-positive'
            return Zero('NEVER', 0, proof, {})
        return Zero('UP_TO', 0, None, {})

    def _part_first_zero_until(self, values, steps, recipe, part, local):
        from l0_generic import Zero
        if part.family == 'D0':
            prepared = part.word.prepared
            support = None if prepared is None else prepared.support
            if support is not None:
                inherent = (support.columns[local] & (1 << local) if support.columns else
                            support._never_zero(local))
                if inherent:
                    return Zero('NEVER', 0, 'D0-support', {})
            mask = 0
            for i, v in enumerate(part.local_to_global):
                if values[v] and v not in recipe._additive:
                    mask |= 1 << i
            if support is not None:
                node = support.nodes.get(mask)
                if node is not None or support.zeros:
                    date = support._resident_first_zero(mask, local, node)
                    if date is None:
                        return Zero('NEVER', 0, 'D0-support', {})
                    if date is not support:
                        if date <= steps:
                            return Zero('FOUND', date, 'D0-support', {})
                        return Zero('UP_TO', steps, 'D0-support', {})
                if not support.columns and (steps > 1 or support._ancestors):
                    date = support._stop_bound(mask, local, future=steps > 1)
                    if date is None:
                        return Zero('NEVER', 0, 'D0-bounds', {})
                    if date is not support:
                        return Zero('FOUND', date, 'D0-bounds', {})
            return part.word._d0_date(mask, steps, local)
        projected = recipe._gather(values, part.local_to_global)
        if part.word.calls:
            from hierarchy import run_word

            result = run_word(part.word, projected, steps, local, dates=True)
            proof = 'hierarchical' if result.status == 'NEVER' else None
            return Zero(result.status, result.steps, proof, result.stats)
        word = part.word
        if steps >= 64 and word._strategy in ('resource', 'return'):
            proof = _bounded_specialized_zero(word, projected, steps, local)
            if proof is not None:
                if proof < 0:
                    return Zero('NEVER', steps, 'specialized-prefix', {})
                return Zero('FOUND', proof, 'specialized-prefix', {})
        if not part.supported and steps >= 256 and (quotient := return_quotient(word)) is not None:
            if recognize_mode(quotient, projected) is not None:
                date = quotient._first_zero(projected, local)
                if date is None:
                    return Zero('NEVER', 0, 'return-quotient', {})
                if date <= steps:
                    return Zero('FOUND', date, 'return-quotient', {})
                return Zero('UP_TO', steps, 'return-quotient', {})
            if inactive_entry(word.program, projected):
                return Zero('NEVER', 0, 'inactive-return-entry', {})
        if 8 <= word.width <= 64 and len(word.program) <= 256 and 64 <= steps <= 2048:
            return bounded_date(word, projected, steps, local)
        return word.generic().run_bounded(projected, steps, local)

    def supply_finite(self, variable):
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        route = self.recipe._routes[variable]
        return route is None or self.parts[route[0]].word.supply_finite(route[1])

    def last_supply(self, mask, variable):
        mask, variable = _natural(mask, 'mask'), _natural(variable, 'variable')
        if mask.bit_length() > self.width or variable >= self.width:
            raise ValueError('mask or variable outside recipe')
        route = self.recipe._routes[variable]
        if route is None:
            return 0, -1, -1
        component, local = route
        part = self.parts[component]
        projected = sum(1 << i for i, v in enumerate(part.local_to_global) if mask & (1 << v))
        step, pc = part.word.last_supply(projected, local)
        return (step, component, pc) if step else (0, -1, -1)

    def evaluate(self, values, steps=1, *, stop_variable=None, executor=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps and stop_variable is None:
            return Evaluation(values, 0, None, False)
        if steps == 1 and stop_variable is None:
            output = self.recipe._apply_total(values, 1, executor=executor)
            return Evaluation(output, 1, None, False)
        first = None
        if stop_variable is not None:
            stop_variable = _natural(stop_variable, 'variable')
            if stop_variable >= self.width:
                raise ValueError('variable outside recipe')
            if not values[stop_variable]:
                return Evaluation(values, 0, 0, True)
        recipe = self.recipe._runtime()
        if stop_variable is not None and steps == 1:
            route = recipe._routes[stop_variable]
            if route is not None:
                index, local = route
                part = recipe.parts[index]
                word = part.word
                if recipe._identity:
                    return word.prepare()._evaluate_one_pass(values, local)
                if not part.supported and not part.word.calls:
                    projected = recipe._gather(values, part.local_to_global)
                    result = _apply_one_pass(word, projected)
                    terminated = not result[local]
                    output = recipe._apply_total(values, steps, (index, result), executor)
                    return Evaluation(output, steps, 1 if terminated else None, terminated)
        if recipe.has_calls:
            if not steps:
                return Evaluation(values, 0, None, False)
            actual, evaluated = steps, None
            route = None if stop_variable is None else recipe._routes[stop_variable]
            if route is not None:
                index, local = route
                part = recipe.parts[index]
                if part.word.calls:
                    from hierarchy import run_word

                    projected = tuple(map(values.__getitem__, part.local_to_global))
                    result = run_word(part.word, projected, steps, local)
                    first, actual = result.first_zero, result.steps
                    evaluated = index, result.values
                else:
                    date = self._part_first_zero_until(values, steps, recipe, part, local)
                    if date.status == 'FOUND':
                        first = actual = date.steps
            result = recipe._apply_total(values, actual, evaluated, executor)
            return Evaluation(result, actual, first, first is not None)
        if not recipe.complete:
            if not steps:
                route = None if stop_variable is None else recipe._routes[stop_variable]
                if stop_variable is not None and (route is None or recipe.parts[route[0]].supported):
                    first = self._first_zero(values, stop_variable, recipe)
                return Evaluation(values, 0, first, False)
            evaluated = None
            if stop_variable is not None:
                route = recipe._routes[stop_variable]
                if route is not None and not recipe.parts[route[0]].supported:
                    index, local = route
                    part = recipe.parts[index]
                    projected = recipe._gather(values, part.local_to_global)
                    result = _run_pending(part.word, projected, steps, local)
                    actual = result.steps
                    first = actual if result.status == 'FOUND' else None
                    evaluated = index, result.values
                else:
                    first = self._first_zero(values, stop_variable, recipe)
                    actual = steps if first is None else min(steps, first)
            else:
                actual = steps
            return Evaluation(recipe._apply_total(values, actual, evaluated), actual, first,
                              stop_variable is not None and first is not None and first <= steps)
        if stop_variable is not None:
            first = self._first_zero(values, stop_variable, recipe)
        actual = steps if first is None else min(steps, first)
        output = check_state_bits(recipe._apply_known(values, actual)) if actual else values
        return Evaluation(output, actual, first,
                          stop_variable is not None and first is not None and first <= steps)

    def evaluate_known(self, values, steps=1, *, stop_variable=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if stop_variable is not None:
            stop_variable = _natural(stop_variable, 'variable')
            if stop_variable >= self.width:
                raise ValueError('variable outside recipe')
        recipe = self.recipe._runtime()
        first = None if stop_variable is None else self._first_zero(values, stop_variable, recipe)
        actual = steps if first is None else min(steps, first)
        if not actual:
            return ProjectionEvaluation(tuple(range(self.width)), values, self.width, 0,
                                        first, stop_variable is not None and first == 0)
        return ProjectionEvaluation(recipe.known_indices,
                                    check_state_bits(recipe._apply_known(values, actual)), self.width,
                                    actual, first, stop_variable is not None and
                                    first is not None and first <= steps)

    def mask_after(self, mask, steps):
        mask, steps = _natural(mask, 'mask'), _natural(steps, 'steps')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside recipe')
        if not steps:
            return mask
        recipe = self.recipe._runtime()
        if not recipe.d0_complete:
            raise Pending('global mask requires pending delta/call components')
        result = sum(1 << v for v in recipe.parameters if mask & (1 << v))
        result |= sum(1 << v for v in recipe._additive if mask & (1 << v))
        for part in recipe.parts:
            local = sum(1 << i for i, v in enumerate(part.local_to_global) if mask & (1 << v)
                        and v not in recipe._additive)
            following = part.prepare().mask_after(local, steps)
            result |= sum(1 << part.local_to_global[i] for i in part.word.owned if following & (1 << i))
        return result

    def child(self, part_index, call_index):
        part_index, call_index = _natural(part_index, 'part'), _natural(call_index, 'call')
        if part_index >= len(self.parts):
            raise ValueError('part outside recipe')
        part = self.parts[part_index]
        word = part.word
        if call_index >= len(word.call_spans):
            raise ValueError('direct call outside word')
        recipe, mapping = _child_link(word, call_index)
        start, _ = word.call_spans[call_index]
        if isinstance(word, _ChainWord):
            row = (0,), (), (1,) if word.syntax[1] & 1 else ()
        elif isinstance(word, _SpineWord):
            row = word._view.header
        else:
            row = word.program[start][1]
        caller_map = part.local_to_global
        if type(self.recipe._routes) is _IdentityRoutes:
            # Large single-part recipes already certified the caller map as identity.
            # A packed chain keeps its child map as a range internally.
            coordinates = mapping if type(mapping) is tuple else caller_map[mapping.start:mapping.stop]
            header = row
        else:
            coordinates = tuple(caller_map[v] for v in mapping)
            header = tuple(tuple(caller_map[v] for v in role) for role in row)
        return Child(Analysis(self.pool, recipe), coordinates, header, self.width)

    def prepare_children(self, max_links=128):
        """Prepare direct and descendant links in breadth-first order."""
        max_links = _natural(max_links, 'max_links')
        if not max_links:
            return 0
        pending, seen = deque(), set()

        def add(parts):
            for part in parts:
                if len(seen) >= max_links:
                    return
                word = part.word
                if word.calls and word not in seen:
                    pending.append(word)
                    seen.add(word)

        add(self.parts)
        visited = created = 0
        while pending:
            word = pending.popleft()
            for index in range(len(word.call_spans)):
                missing = (word, index) not in self.pool._child_plans
                recipe, _ = _child_link(word, index)
                created += missing
                visited += 1
                if visited == max_links:
                    return created
                add(recipe.parts)
        return created


_BODY_INDEX_LIMIT = 256
_BODY_INDEX_ROWS = 8192
_BODY_KEY_LIMIT = 256


def _body_key(events, width, flat):
    return width, tuple(row for _, row in events) if flat else events


def _remember_body(pool, key, recipe, flat):
    cache, rows = getattr(pool, '_child_bodies', (None, 0))
    length = len(key[1])
    if length > _BODY_KEY_LIMIT or rows+length > _BODY_INDEX_ROWS:
        return
    if cache is None:
        cache = {}
    elif len(cache) >= _BODY_INDEX_LIMIT or key in cache:
        return
    if flat and len(recipe.parts) == 1:
        # A single flat part can also own the immutable cache key.
        program = recipe.parts[0].word.program
        if program == key[1]:
            key = key[0], program
    cache[key] = recipe
    pool._child_bodies = cache, rows+length


def _body_recipe(pool, events, width, *, flat=False, decoded=False, view=None):
    flat = flat or all(tag == 0 for tag, _ in events)
    key = _body_key(events, width, flat)
    cache = getattr(pool, '_child_bodies', (None, 0))[0]
    if cache is not None and len(events) <= _BODY_KEY_LIMIT:
        known = cache.get(key)
        if known is not None:
            return known
    if view is not None:
        metadata = _decoded_metadata(events, 8, width)
        if metadata[5] == ((0, len(events)),) and _chain_syntax(events, width, decoded=True) is None:
            word = _intern_spine(pool, width, metadata, view)
            return intern_recipe(pool, width, (Part(word, tuple(range(width))),))
    recipe = (_split_flat(pool, key[1], width, decoded=decoded) if flat else
              _split(pool, events, width, canonical=True, decoded=decoded))
    _remember_body(pool, key, recipe, flat)
    return recipe


def remember_child_body(word, index, recipe, mapping, *, body=None):
    """Index a validated restored link when its embedding is canonical."""
    if isinstance(word, _ChainWord):
        return
    start, end = word.call_spans[index]
    length = end-start-2
    cache, retained = getattr(word.pool, '_child_bodies', (None, 0))
    if (length > _BODY_KEY_LIMIT or retained+length > _BODY_INDEX_ROWS or
            cache is not None and len(cache) >= _BODY_INDEX_LIMIT):
        return
    reverse = {parent: local for local, parent in enumerate(mapping)}
    events, introduced, flat = [], 0, True
    for tag, row in word.program[start+1:end-1] if body is None else body:
        if tag == 2:
            events.append((2, None))
            continue
        roles = []
        for role in row:
            pairs = sorted((reverse[parent], parent) for parent in role)
            previous = -1
            for local, parent in pairs:
                if local >= introduced:
                    if local != introduced or parent < previous:
                        return
                    introduced += 1
                    previous = parent
            roles.append(tuple(local for local, _ in pairs))
        events.append((tag, tuple(roles)))
        flat &= tag == 0
    if introduced == len(mapping):
        _remember_body(word.pool, _body_key(tuple(events), introduced, flat), recipe, flat)


def _child_link(word, index):
    key = word, index
    pool = word.pool
    found = pool._child_plans.get(key)
    if found is None:
        if isinstance(word, _ChainWord):
            syntax, mapping = word.body()
            width = len(mapping)
            if syntax[0] >= _PACKED_CHAIN_DEPTH:
                child = _intern_chain(pool, width, syntax)
                part = Part(child, child.identity)
                recipe = intern_recipe(pool, width, (part,))
            else:
                recipe = _body_recipe(pool, tuple(_chain_program(syntax)), width, decoded=True)
        else:
            start, end = word.call_spans[index]
            view = None
            if isinstance(word, _SpineWord):
                tape = word._view
                backing = tuple(tape.backing_coordinates())
                events, mapping = _normalize(tape.tape[tape.lo+start+1:tape.lo+end-1], backing)
                if len(events) >= _SPINE_EVENTS and events[0][0] == 1:
                    view = tape.child(start+1, end-1, mapping, events, backing)
            else:
                tape = word.program
                events, mapping = _normalize(tape[start+1:end-1])
                if len(events) >= _SPINE_EVENTS and events[0][0] == 1:
                    view = _spine_slice(tape, start+1, end-1, mapping, events)
            recipe = _body_recipe(pool, events, len(mapping), decoded=True, view=view)
        found = pool._child_plans[key] = recipe, mapping
        if (journal := pool._journal) is not None:
            journal.child(word, index, mapping)
    return found


def _normalize(events, backing=None):
    names, output = {}, []
    # A view orders fresh roles in the immediate parent's coordinates,
    # even if the ancestor tape introduced the same pair in reverse order.
    order = None if backing is None else {v: i for i, v in enumerate(backing)}
    for tag, row in events:
        if tag == 2:
            output.append((2, None))
            continue
        groups = []
        for role in row:
            if not role:
                groups.append(())
            elif len(role) == 1:
                v, = role
                local = names.get(v)
                if local is None:
                    names[v] = local = len(names)
                groups.append(role if order is None and v == local else (local,))
            elif len(role) == 2:
                a, b = role
                if (a > b if order is None else order[a] > order[b]):
                    a, b = b, a
                left, right = names.get(a), names.get(b)
                if left is None:
                    names[a] = left = len(names)
                if right is None:
                    names[b] = right = len(names)
                local = (left, right) if left < right else (right, left)
                groups.append(role if local == role else local)
            else:
                known = sorted(names[v] for v in role if v in names)
                fresh = sorted((v for v in role if v not in names),
                               key=None if order is None else order.__getitem__)
                for v in fresh:
                    names[v] = len(names)
                groups.append(tuple(known+[names[v] for v in fresh]))
        output.append((tag, tuple(groups)))
    return tuple(output), tuple(names if order is None else map(order.__getitem__, names))


def restore_spine_views(pool, words, recipes):
    """Compact validated saved children using the same parent coordinate maps."""
    # For every child, links from wider parents have already been processed.
    # The caller installs the replacement words and recipes before publishing
    # the pool or restoring learned evaluator state.
    candidates = [(word, index, recipe, mapping)
                  for (word, index), (recipe, mapping) in pool._child_plans.items()
                  if word.call_spans[index][1]-word.call_spans[index][0]-2 >= _SPINE_EVENTS]
    views = {}
    for word, index, recipe, mapping in sorted(candidates, key=lambda link: -link[0].width):
        start, end = word.call_spans[index]
        if len(recipe.parts) != 1:
            continue
        part, = recipe.parts
        child = part.word
        if (type(child) is not Word or child in views or
                child.call_spans != ((0, end-start-2),) or
                not isinstance(recipe._routes, _IdentityRoutes)):
            continue
        child_program = child.program
        # Validation proved set-wise equality at every role. Check order
        # too for the only roles whose wire could differ after projection.
        if any(len(role) == 2 and role[0] > role[1]
               for tag, row in child_program if tag == 0 for role in row):
            continue
        parent_view = views.get(word)
        if parent_view is None:
            view = _spine_slice(word.program, start+1, end-1, mapping, child_program)
        else:
            backing = tuple(parent_view.backing_coordinates())
            view = parent_view.child(start+1, end-1, mapping, child_program, backing)
        if view is not None:
            views[child] = view
    if not views:
        return
    replacements = {}
    for word, view in views.items():
        original = word.program
        # A saved object can be referenced by multiple recipes. Reuse its
        # identity and replace its backing only after every link was checked.
        key = 8, word.width, original
        del pool._words[key]
        metadata = None, word.owned, word.parameters, word.deltas, word.calls, word.call_spans, word.depth
        replacements[word] = _intern_spine(pool, word.width, metadata, view)
    for owner, word in words.items():
        words[owner] = replacements.get(word, word)
    updated = {}
    for owner, recipe in recipes.items():
        if not any(part.word in replacements for part in recipe.parts):
            continue
        if recipe not in updated:
            del pool._recipes[recipe.width, tuple((part.word, part.local_to_global) for part in recipe.parts)]
            updated[recipe] = intern_recipe(pool, recipe.width, tuple(
                Part(replacements.get(part.word, part.word), part.local_to_global)
                for part in recipe.parts))
        recipes[owner] = updated[recipe]
    pool._child_plans = {
        (replacements.get(word, word), index): (updated.get(recipe, recipe), mapping)
        for (word, index), (recipe, mapping) in pool._child_plans.items()}
    if (bodies := getattr(pool, '_child_bodies', None)) is not None:
        cache, _ = bodies
        for key, recipe in cache.items():
            cache[key] = updated.get(recipe, recipe)


def _atoms(events):
    """Temporary root atoms and recursive footprints, never retained by plans."""
    result, current, touched, written, depth, global_writes = [], [], set(), set(), 0, set()
    for tag, row in events:
        if tag == 2:
            if not depth or row is not None:
                raise ValueError('unbalanced return')
            current.append((2, None))
            depth -= 1
            if not depth:
                result.append((tuple(current), touched, written))
                current, touched, written = [], set(), set()
            continue
        if tag not in (0, 1):
            raise ValueError('invalid event tag')
        if not depth:
            current, touched, written = [], set(), set()
        current.append((tag, row))
        touched.update(sum(row, ()))
        written.update(row[0]+row[2])
        global_writes.update(row[0]+row[2])
        if tag == 1:
            depth += 1
        elif not depth:
            result.append((tuple(current), touched, written))
            current, touched, written = [], set(), set()
    if depth:
        raise ValueError('missing call return')
    return result, global_writes


def _partition(width, written, links):
    parent, rank = list(range(width)), bytearray(width)
    def find(v):
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v
    for first, touched in links:
        first = find(first)
        for v in touched:
            if v not in written:
                continue
            other = find(v)
            if other != first:
                if rank[first] < rank[other]:
                    first, other = other, first
                parent[other] = first
                if rank[first] == rank[other]:
                    rank[first] += 1
    return find


def _flat_part(pool, program, mapping, *, decoded=False):
    deltas = any(len(row[0]) == 2 for row in program)
    kind = 5 if not deltas and any(row[1] for row in program) else 6
    return Part(_intern_word(pool, kind, len(mapping), program, decoded=decoded), mapping)


def _additive_lanes(rows, width):
    """Partition a legacy flat word without treating write-only sinks as edges."""
    if len(rows) < 2:
        return None
    written, candidates = set(), set()
    for _, _, targets in rows:
        for target in targets:
            if target in written:
                candidates.add(target)
            written.add(target)
    if not candidates:
        return None
    sources_and_guards = {v for sources, guards, _ in rows for v in sources+guards}
    candidates.difference_update(sources_and_guards)
    if not candidates:
        return None
    # Sources always couple their row. A guard couples only if some row
    # writes it. A target couples only if some row reads or consumes it.
    written.update(source for sources, _, _ in rows for source in sources)
    find = _partition(width, written & sources_and_guards, ((s[0], s[1:]+g+t) for s, g, t in rows))
    buckets = {}
    for row in rows:
        buckets.setdefault(find(row[0][0]), []).append(row)
    if len(buckets) == 1:
        return None
    lanes, seen, shared = [], set(), set()
    for body in buckets.values():
        events, mapping = _normalize((0, row) for row in body)
        positions = candidates.intersection(mapping)
        shared.update(seen & positions)
        seen.update(positions)
        program = tuple(row for _, row in events)
        kind = 5 if all(len(s) == 1 for s, _, _ in program) and any(row[1] for row in program) else 6
        lanes.append((kind, program, mapping))
    return (tuple(lanes), frozenset(shared)) if shared else None


def _additive_recipe(recipe):
    parts, shared = [], set()
    for part in recipe.parts:
        word, mapping = part.word, part.local_to_global
        split = _additive_lanes(word.program, word.width)
        if split is not None:
            lanes, additive = split
            branches = tuple(Part(_intern_word(word.pool, kind, len(lane), body, decoded=True),
                                  tuple(mapping[v] for v in lane)) for kind, body, lane in lanes)
            if not part.supported or all(branch.supported for branch in branches):
                shared.update(mapping[v] for v in additive)
                parts.extend(branches)
                continue
        parts.append(part)
    if not shared:
        return None
    parts.sort(key=lambda part: min(v for v in part.owned if v not in shared))
    return _AdditiveRecipe(recipe.width, parts, additive=frozenset(shared))


def _split_flat(pool, rows, width, *, decoded=False):
    written = {v for sources, _, targets in rows for v in sources+targets}
    find = _partition(width, written, ((s[0], s[1:]+t+g) for s, g, t in rows))
    buckets = {}
    for row in rows:
        buckets.setdefault(find(row[0][0]), []).append(row)
    if len(buckets) == 1:
        return intern_recipe(pool, width, (_flat_part(pool, rows, tuple(range(width)),
                                                     decoded=decoded),))
    parts = []
    for body in buckets.values():
        local, mapping = _normalize((0, row) for row in body)
        parts.append(_flat_part(pool, tuple(row for _, row in local), mapping, decoded=decoded))
    parts.sort(key=lambda part: min(part.owned))
    return intern_recipe(pool, width, parts)


def _split(pool, events, width, *, canonical=False, decoded=False):
    syntax = _chain_syntax(events, width, decoded=decoded)
    if syntax is not None:
        word = _intern_chain(pool, width, syntax)
        part = Part(word, word.identity)
        return intern_recipe(pool, width, (part,))
    atoms, written = _atoms(events)
    if len(atoms) == 1:
        groups = (events,)
    else:
        find = _partition(width, written, ((min(writes), touched) for _, touched, writes in atoms))
        buckets = {}
        for atom, _, writes in atoms:
            buckets.setdefault(find(min(writes)), []).extend(atom)
        groups = buckets.values()
    parts = []
    for body in groups:
        identity = canonical and len(groups) == 1
        local, mapping = (events, tuple(range(width))) if identity else _normalize(body)
        calls = any(tag == 1 for tag, _ in local)
        if calls:
            word = _intern_word(pool, 8, len(mapping), local, decoded=decoded,
                                chain_checked=identity)
            parts.append(Part(word, mapping))
        else:
            program = tuple(row for _, row in local)
            parts.append(_flat_part(pool, program, mapping, decoded=decoded))
    parts.sort(key=lambda part: min(part.owned))
    return intern_recipe(pool, width, parts)


def analyze(pool, pid, limits=None):
    pid = _integer(pid, 'pid', 1)
    limits = Limits() if limits is None else limits
    if not isinstance(limits, Limits):
        raise TypeError('limits must be Limits or None')
    key = pid, limits
    known = pool._analyses.get(key)
    if known is not None:
        return known
    if _flat(limits):
        rows = _decode_flat(pid, limits)
        width = 1+max(v for row in rows for role in row for v in role)
        recipe = _split_flat(pool, rows, width, decoded=True)
        known = pool._analyses[key] = Analysis(pool, recipe, pid, limits)
        if (journal := pool._journal) is not None:
            journal.binding('l0_programs', key, known)
        return known
    events, depth, width = [], 0, 0
    for kind, row in _materialized_events(pid, limits):
        if kind == -1:
            depth -= 1
            events.append((2, None))
        else:
            events.append((kind, row))
            sources, guards, targets = row
            width = max(width, sources[-1]+1, guards[-1]+1 if guards else 0,
                        targets[-1]+1 if targets else 0)
            depth += kind == 1
    events.extend((2, None) for _ in range(depth))
    recipe = _split(pool, tuple(events), width, canonical=True, decoded=True)
    known = pool._analyses[key] = Analysis(pool, recipe, pid, limits)
    if (journal := pool._journal) is not None:
        journal.binding('l0_programs', key, known)
    return known


def validate_child_link(word, index, recipe, mapping, *, compact=False):
    """Check a saved body embedding by role incidence/order, without UF/cooking."""
    index = _natural(index, 'call')
    if word.kind != 8 or index >= len(word.call_spans):
        raise ValueError('invalid saved child index')
    if (not isinstance(mapping, tuple) or len(mapping) != recipe.width or
            len(set(mapping)) != len(mapping) or
            any(_natural(v, 'coordinate') >= word.width for v in mapping)):
        raise ValueError('invalid saved child map')
    if isinstance(word, _ChainWord):
        syntax, coordinates = word.body()
        if len(coordinates) != len(mapping) or any(a != b for a, b in zip(coordinates, mapping)):
            raise ValueError('saved child variables differ from its body')
        if len(recipe.parts) == 1:
            part = recipe.parts[0]
            if (isinstance(part.word, _ChainWord) and part.word.syntax == syntax and
                    all(v == i for i, v in enumerate(part.local_to_global))):
                return coordinates if compact else True
    start, end = word.call_spans[index]
    body = word.program[start+1:end-1]
    atoms, writes = _atoms(body)
    mentioned = {v for _, touched, _ in atoms for v in touched}
    if set(mapping) != mentioned:
        raise ValueError('saved child variables differ from its body')
    owners = {}
    for i, part in enumerate(recipe.parts):
        for local in part.word.owned:
            owners[mapping[part.local_to_global[local]]] = i
    projected = [[] for _ in recipe.parts]
    for atom, touched, atom_writes in atoms:
        owner = owners.get(min(atom_writes))
        if owner is None or any(owners.get(v) != owner for v in touched & writes):
            raise ValueError('saved child splits a dependent atom')
        projected[owner].extend(atom)
    def lift(events, coordinates):
        return tuple((tag, None if row is None else
                      tuple(tuple(sorted(coordinates[v] for v in role)) for role in row))
                     for tag, row in events)
    for part, expected in zip(recipe.parts, projected):
        events = part.word.program if part.word.kind == 8 else tuple((0, row) for row in part.word.program)
        coordinates = tuple(mapping[v] for v in part.local_to_global)
        if lift(events, coordinates) != lift(expected, tuple(range(word.width))):
            raise ValueError('saved child recipe contradicts its body')
    return mapping if compact else True


__all__ = ['Pending', 'Word', 'Part', 'Recipe', 'Projection', 'ProjectionEvaluation', 'Child', 'Analysis',
           'analyze', 'intern_word', 'intern_recipe', 'remember_flat', 'validate_child_link']
