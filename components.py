"""Independent program parts with shared immutable guards.

A call is one atom at its caller's clock.  Inspecting its body never evaluates
the call or identifies body passes with caller passes.  Strict nonrenewable
deltas have a separate event evaluator.  All syntax keeps the PID language.
"""
from collections import deque
from dataclasses import dataclass
from threading import local as thread_local
from time import perf_counter_ns

from d0 import _natural, _vector, Evaluation
from l0_projection import bounded_date, closed_mask, mask_code
from pid import Limits, _decode_flat, _events, _flat, _integer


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
    if not program or mentioned != set(range(width)):
        raise ValueError('word variables must fill its width')
    owned = tuple(sorted(written))
    return program, owned, tuple(sorted(mentioned-written)), deltas, calls, tuple(spans), depth


def _d0_walk(code, mask, steps, bit, projection=-1):
    checkpoint, period, edge = mask & projection, 1, 1
    for at in range(1, steps+1):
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
                 '_strategy', '_reduction', '_hierarchy', '_phase_tried', '_mask_code')

    def __init__(self, pool, kind, width, program, prepared=None):
        width = _natural(width, 'width')
        if kind not in (5, 6, 8) or not width:
            raise ValueError('invalid component word kind/width')
        values = _metadata(program, kind, width)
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
        self._hierarchy = None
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
                flow = pool._retain_flow(Flow(pool, self.program, width, len(pool._guard_flows)),
                                         self.program)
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

    def _d0_date(self, mask, steps, variable):
        """Follow full-pass support with a constant-space cycle search."""
        from l0_generic import Zero

        bit = 1 << variable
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
            plan = plans[self] = GenericPlan(self.program, self.width, pool=self.pool, ledger=ledger)
            plan.bind_word(self)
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


def _chain_syntax(program, width):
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
        sources, guards, targets = _event_row(start[1], True)
        if sources != (coordinate,) or guards or targets not in ((), (coordinate+1,)):
            return None
        if targets:
            counters[at//8] |= 1 << (at%8)
        coordinate += 1+len(targets)
    leaf = _event_row(program[depth][1])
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
        self.prepared = self._finite_pcs = self._reduction = self._hierarchy = self._mask_code = None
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


def _intern_chain(pool, width, syntax):
    key = 8, width, syntax
    known = pool._words.get(key)
    if known is None:
        known = pool._words[key] = _ChainWord(pool, width, syntax)
        if (journal := pool._journal) is not None:
            journal.add(8, known, syntax.__sizeof__())
    return known


def intern_word(pool, kind, width, program, prepared=None):
    if kind == 8 and prepared is None:
        width = _natural(width, 'width')
        syntax = _chain_syntax(program, width)
        if syntax is not None:
            return _intern_chain(pool, width, syntax)
    key = kind, width, program
    known = pool._words.get(key)
    if known is None:
        known = Word(pool, kind, width, program, prepared)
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


class _ChainRoutes:
    __slots__ = ('width', 'guards')

    def __init__(self, width, guards):
        self.width, self.guards = width, guards

    def __getitem__(self, i):
        if not 0 <= i < self.width:
            raise IndexError(i)
        return None if i in self.guards else (0, i)

    def __len__(self):
        return self.width


class Recipe:
    __slots__ = ('width', 'parts', 'routes', 'parameters', 'complete', 'indices',
                 'known_indices', 'd0_complete', 'has_calls', '_identity', '_known_identity',
                 '_execution', '_repeated')

    def __init__(self, width, parts):
        self.width, self.parts = _natural(width, 'width'), tuple(parts)
        if len(self.parts) == 1:
            part = self.parts[0]
            mapping = part.local_to_global
            if (isinstance(part.word, _ChainWord) and mapping is part.word.identity and
                    part.word.width == self.width):
                self.parameters = part.word.parameters
                self.routes = _ChainRoutes(self.width, self.parameters)
                self.indices = self.known_indices = self.parameters
                self.complete = self.d0_complete = self._identity = self._known_identity = False
                self.has_calls, self._execution, self._repeated = True, None, 0
                return
        routes, parameters, mentioned, previous = [None]*width, set(), set(), -1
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
            first = min(part.owned)
            if first <= previous:
                raise ValueError('components must be ordered by their least owned coordinate')
            previous = first
            for local in part.word.owned:
                global_v = mapping[local]
                if routes[global_v] is not None:
                    raise ValueError('two components write the same variable')
                routes[global_v] = index, local
        if (not self.parts or mentioned != set(range(width)) or
                any(routes[v] is not None for v in parameters)):
            raise ValueError('missing coordinates or a shared parameter is written')
        self.routes, self.parameters = tuple(routes), tuple(sorted(parameters))
        self.complete = all(part.supported for part in self.parts)
        self.d0_complete = all(part.family == 'D0' for part in self.parts)
        self.has_calls = any(part.word.calls for part in self.parts)
        self.indices = tuple(v for v, route in enumerate(routes)
                             if route is None or self.parts[route[0]].family == 'D0')
        self.known_indices = tuple(v for v, route in enumerate(routes)
                                   if route is None or self.parts[route[0]].supported)
        self._identity = (self.d0_complete and len(self.parts) == 1 and
                          self.parts[0].local_to_global == tuple(range(width)))
        self._known_identity = (self.complete and len(self.parts) == 1 and
                               self.parts[0].local_to_global == tuple(range(width)))
        self._execution, self._repeated = None, 0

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
        output = list(values)
        self._write_d0(values, steps, output)
        return tuple(output) if self.d0_complete else tuple(map(output.__getitem__, self.indices))

    def _write_d0(self, values, steps, output):
        if self._execution is None:
            self._prepare()
        # Only genuinely repeated operators pay for an input dictionary.  Its
        # lifetime is this query; matrices/paths remain the durable knowledge.
        reused = [{} for _ in range(self._repeated)]
        get_value = values.__getitem__
        for index, mapping, prepared, group in self._execution:
            local = tuple(map(get_value, mapping))
            if group < 0:
                result = prepared._apply(local, steps)
            else:
                result = reused[group].get(local)
                if result is None:
                    result = reused[group][local] = prepared._apply(local, steps)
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
        get_value = values.__getitem__
        for part in self.parts:
            if part.family == 'D0' or not part.supported:
                continue
            local = tuple(map(get_value, part.local_to_global))
            _scatter(part, _execute_part(part, local, steps), output)

    def _apply_total(self, values, steps, evaluated=None, executor=None):
        if not steps:
            return values
        if self.complete and evaluated is None:
            return self._apply_known(values, steps)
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
                local = tuple(values[v] for v in part.local_to_global)
                result = _execute_part(part, local, steps)
            _scatter(part, result, output)
        if work is not None:
            inputs, jobs, costs = work
            for index, job in jobs.items():
                result, elapsed = job.result()
                _record_work(costs, inputs[index][0], elapsed)
                _scatter(self.parts[index], result, output)
        return tuple(output)


def _scatter(part, result, output):
    for local in part.word.owned:
        output[part.local_to_global[local]] = result[local]


_PHASE_COLD_SOLVER = {'prefix': '_extension_plans', 'reduced': '_reductions', 'resource': '_resources'}


def _apply_one_pass(word, values):
    from l0_generic import one_pass

    state = list(values)
    return tuple(state) if one_pass(word.program, state) else values


def _execute_part(part, values, steps):
    word = part.word
    if word.calls:
        from hierarchy import run_word

        return run_word(word, values, steps).values
    if not part.supported:
        if steps == 1:
            return _apply_one_pass(word, values)
        return word.generic().run(values, steps).values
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
        for _, i, part in expensive[1:]:
            word = part.word
            jobs[i] = executor.submit(_execute_isolated, word.kind, word.width, tuple(word.program),
                                      inputs[i][1], steps)
    return inputs, jobs, costs


def _record_work(costs, key, elapsed):
    last = costs.get(key)
    if last is not None or len(costs) < 128:
        costs[key] = elapsed, min(elapsed, last[0]) if last is not None else 0


_worker = thread_local()


def _execute_isolated(kind, width, program, values, steps):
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
    result = _execute_part(Part(word, tuple(range(width))), values, steps)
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
            journal.add(7, known, parts.__sizeof__()+len(parts)*112+width*16)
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
        return self.recipe.complete

    @property
    def available(self):
        """Exact finite-T evaluation, independently of the legacy solver census."""
        return True

    @property
    def routes(self):
        routes = self.recipe.routes
        return tuple(routes) if isinstance(routes, _ChainRoutes) else routes

    @property
    def parameters(self):
        return self.recipe.parameters

    def apply_d0(self, values, steps=1):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if not steps:
            return Projection(tuple(range(self.width)), values, self.width, 0)
        return Projection(self.recipe.indices, self.recipe._apply(values, steps), self.width, steps)

    def apply(self, values, steps=1, *, executor=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if self.recipe._identity and steps:
            return self.recipe._apply(values, steps)
        if not steps:
            return values
        return (self.recipe._apply_known(values, steps) if self.complete else
                self.recipe._apply_total(values, steps, executor=executor))

    def first_zero(self, values, variable):
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        return self._first_zero(values, variable)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        route = self.recipe.routes[variable]
        if route is None:
            return None
        component, local = route
        part = self.parts[component]
        if not part.supported:
            raise Pending('first zero requires the pending component evaluator')
        if part.family != 'D0':
            return part.solver()._first_zero(tuple(values[v] for v in part.local_to_global), local)
        word = part.word
        prepared = word.prepared
        if prepared is None:
            if all(source[0] != local for source, _, _ in word.program):
                return None
            prepared = word.prepare()
        else:
            support = prepared.support
            inherent = (support.columns[local] & (1 << local) if support.columns else
                        support._never_zero(local))
            if inherent:
                return None
        mask = sum(1 << i for i, v in enumerate(part.local_to_global) if values[v])
        return prepared.first_zero(mask, local)

    def first_zero_global(self, values, variable):
        """FOUND/NEVER through a global proof; None means unavailable."""
        values, variable = _vector(values, self.width), _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        from l0_generic import Zero
        if not values[variable]:
            return Zero('FOUND', 0, 'initial-zero', {})
        route = self.recipe.routes[variable]
        if route is None:
            return Zero('NEVER', 0, 'immutable-positive', {})
        index, local = route
        part = self.parts[index]
        if part.supported:
            date = self._first_zero(values, variable)
            return Zero('NEVER', 0, 'known-component', {}) if date is None else Zero('FOUND', date, 'known-component', {})
        if part.word.calls:
            return None
        projected = tuple(map(values.__getitem__, part.local_to_global))
        return part.word.generic().first_zero_global(projected, local)

    def first_zero_until(self, values, steps, variable):
        """FOUND, UP_TO or a proved NEVER; never starts an unlimited search."""
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        from l0_generic import Zero
        if not values[variable]:
            return Zero('FOUND', 0, 'initial-zero', {})
        route = self.recipe.routes[variable]
        if route is None:
            return Zero('NEVER', 0, 'immutable-positive', {})
        if not steps:
            return Zero('UP_TO', 0, None, {})
        index, local = route
        part = self.parts[index]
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
                if values[v]:
                    mask |= 1 << i
            if support is not None:
                if mask in support.nodes or (mask, local) in support.zeros:
                    date = support.first_zero(mask, local)
                    if date is None:
                        return Zero('NEVER', 0, 'D0-support', {})
                    if date <= steps:
                        return Zero('FOUND', date, 'D0-support', {})
                    return Zero('UP_TO', steps, 'D0-support', {})
            return part.word._d0_date(mask, steps, local)
        projected = tuple(values[v] for v in part.local_to_global)
        if part.word.calls:
            from hierarchy import run_word

            result = run_word(part.word, projected, steps, local, dates=True)
            proof = 'hierarchical' if result.status == 'NEVER' else None
            return Zero(result.status, result.steps, proof, result.stats)
        word = part.word
        if 8 <= word.width <= 64 and len(word.program) <= 256 and 64 <= steps <= 2048:
            return bounded_date(word, projected, steps, local)
        return word.generic().run_bounded(projected, steps, local)

    def supply_finite(self, variable):
        variable = _natural(variable, 'variable')
        if variable >= self.width:
            raise ValueError('variable outside recipe')
        route = self.recipe.routes[variable]
        return route is None or self.parts[route[0]].word.supply_finite(route[1])

    def last_supply(self, mask, variable):
        mask, variable = _natural(mask, 'mask'), _natural(variable, 'variable')
        if mask.bit_length() > self.width or variable >= self.width:
            raise ValueError('mask or variable outside recipe')
        route = self.recipe.routes[variable]
        if route is None:
            return 0, -1, -1
        component, local = route
        part = self.parts[component]
        projected = sum(1 << i for i, v in enumerate(part.local_to_global) if mask & (1 << v))
        step, pc = part.word.last_supply(projected, local)
        return (step, component, pc) if step else (0, -1, -1)

    def evaluate(self, values, steps=1, *, stop_variable=None, executor=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        first = None
        if stop_variable is not None:
            stop_variable = _natural(stop_variable, 'variable')
            if stop_variable >= self.width:
                raise ValueError('variable outside recipe')
            if not values[stop_variable]:
                return Evaluation(values, 0, 0, True)
            if steps == 1:
                route = self.recipe.routes[stop_variable]
                if route is not None:
                    index, local = route
                    part = self.parts[index]
                    if not part.supported and not part.word.calls:
                        projected = tuple(map(values.__getitem__, part.local_to_global))
                        result = _apply_one_pass(part.word, projected)
                        terminated = not result[local]
                        output = self.recipe._apply_total(values, steps, (index, result), executor)
                        return Evaluation(output, steps, 1 if terminated else None, terminated)
        if self.recipe.has_calls:
            if not steps:
                return Evaluation(values, 0, None, False)
            actual, evaluated = steps, None
            route = None if stop_variable is None else self.recipe.routes[stop_variable]
            if route is not None:
                index, local = route
                part = self.parts[index]
                if part.word.calls:
                    from hierarchy import run_word

                    projected = tuple(map(values.__getitem__, part.local_to_global))
                    result = run_word(part.word, projected, steps, local)
                    first, actual = result.first_zero, result.steps
                    evaluated = index, result.values
                else:
                    date = self.first_zero_until(values, steps, stop_variable)
                    if date.status == 'FOUND':
                        first = actual = date.steps
            result = self.recipe._apply_total(values, actual, evaluated, executor)
            return Evaluation(result, actual, first, first is not None)
        if not self.complete:
            if not steps:
                route = None if stop_variable is None else self.recipe.routes[stop_variable]
                if stop_variable is not None and (route is None or self.parts[route[0]].supported):
                    first = self._first_zero(values, stop_variable)
                return Evaluation(values, 0, first, False)
            evaluated = None
            if stop_variable is not None:
                route = self.recipe.routes[stop_variable]
                if route is not None and not self.parts[route[0]].supported:
                    index, local = route
                    part = self.parts[index]
                    projected = tuple(values[v] for v in part.local_to_global)
                    result = part.word.generic().run(projected, steps, local)
                    actual = result.steps
                    first = actual if result.status == 'FOUND' else None
                    evaluated = index, result.values
                else:
                    first = self._first_zero(values, stop_variable)
                    actual = steps if first is None else min(steps, first)
            else:
                actual = steps
            return Evaluation(self.recipe._apply_total(values, actual, evaluated), actual, first,
                              stop_variable is not None and first is not None and first <= steps)
        if stop_variable is not None:
            first = self._first_zero(values, stop_variable)
        actual = steps if first is None else min(steps, first)
        return Evaluation(self.recipe._apply_known(values, actual) if actual else values, actual, first,
                          stop_variable is not None and first is not None and first <= steps)

    def evaluate_known(self, values, steps=1, *, stop_variable=None):
        values, steps = _vector(values, self.width), _natural(steps, 'steps')
        if stop_variable is not None:
            stop_variable = _natural(stop_variable, 'variable')
            if stop_variable >= self.width:
                raise ValueError('variable outside recipe')
        first = None if stop_variable is None else self._first_zero(values, stop_variable)
        actual = steps if first is None else min(steps, first)
        if not actual:
            return ProjectionEvaluation(tuple(range(self.width)), values, self.width, 0,
                                        first, stop_variable is not None and first == 0)
        return ProjectionEvaluation(self.recipe.known_indices,
                                    self.recipe._apply_known(values, actual), self.width,
                                    actual, first, stop_variable is not None and
                                    first is not None and first <= steps)

    def mask_after(self, mask, steps):
        mask, steps = _natural(mask, 'mask'), _natural(steps, 'steps')
        if mask.bit_length() > self.width:
            raise ValueError('mask outside recipe')
        if not steps:
            return mask
        if not self.recipe.d0_complete:
            raise Pending('global mask requires pending delta/call components')
        result = sum(1 << v for v in self.parameters if mask & (1 << v))
        for part in self.parts:
            local = sum(1 << i for i, v in enumerate(part.local_to_global) if mask & (1 << v))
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
        else:
            row = word.program[start][1]
        header = tuple(tuple(part.local_to_global[v] for v in role) for role in row)
        coordinates = tuple(part.local_to_global[v] for v in mapping)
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


def _body_recipe(pool, events, width, *, flat=False):
    flat = flat or all(tag == 0 for tag, _ in events)
    key = _body_key(events, width, flat)
    cache = getattr(pool, '_child_bodies', (None, 0))[0]
    if cache is not None and len(events) <= _BODY_KEY_LIMIT:
        known = cache.get(key)
        if known is not None:
            return known
    recipe = _split_flat(pool, key[1], width) if flat else _split(pool, events, width, canonical=True)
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
                recipe = _body_recipe(pool, tuple(_chain_program(syntax)), width)
        else:
            start, end = word.call_spans[index]
            events, mapping = _normalize(word.program[start+1:end-1])
            recipe = _body_recipe(pool, events, len(mapping))
        found = pool._child_plans[key] = recipe, mapping
        if (journal := pool._journal) is not None:
            journal.child(word, index, mapping)
    return found


def _normalize(events):
    names, output = {}, []
    for tag, row in events:
        if tag == 2:
            output.append((2, None))
            continue
        groups = []
        for role in row:
            known = sorted(names[v] for v in role if v in names)
            fresh = sorted(v for v in role if v not in names)
            for v in fresh:
                names[v] = len(names)
            groups.append(tuple(known+[names[v] for v in fresh]))
        output.append((tag, tuple(groups)))
    return tuple(output), tuple(names)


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


def _flat_part(pool, program, mapping):
    deltas = any(len(row[0]) == 2 for row in program)
    kind = 5 if not deltas and any(row[1] for row in program) else 6
    return Part(intern_word(pool, kind, len(mapping), program), mapping)


def _split_flat(pool, rows, width):
    written = {v for sources, _, targets in rows for v in sources+targets}
    find = _partition(width, written, ((s[0], s[1:]+t+g) for s, g, t in rows))
    buckets = {}
    for row in rows:
        buckets.setdefault(find(row[0][0]), []).append(row)
    if len(buckets) == 1:
        return intern_recipe(pool, width, (_flat_part(pool, rows, tuple(range(width))),))
    parts = []
    for body in buckets.values():
        local, mapping = _normalize((0, row) for row in body)
        parts.append(_flat_part(pool, tuple(row for _, row in local), mapping))
    parts.sort(key=lambda part: min(part.owned))
    return intern_recipe(pool, width, parts)


def _split(pool, events, width, *, canonical=False):
    syntax = _chain_syntax(events, width)
    if syntax is not None:
        word = _intern_chain(pool, width, syntax)
        part = Part(word, word.identity)
        return intern_recipe(pool, width, (part,))
    atoms, written = _atoms(events)
    if len(atoms) == 1:
        local, mapping = (events, tuple(range(width))) if canonical else _normalize(events)
        if local[0][0] == 1:
            part = Part(intern_word(pool, 8, len(mapping), local), mapping)
        else:
            part = _flat_part(pool, (local[0][1],), mapping)
        return intern_recipe(pool, width, (part,))
    find = _partition(width, written, ((min(writes), touched) for _, touched, writes in atoms))
    buckets = {}
    for atom, _, writes in atoms:
        buckets.setdefault(find(min(writes)), []).extend(atom)
    parts = []
    for body in buckets.values():
        local, mapping = _normalize(body)
        calls = any(tag == 1 for tag, _ in local)
        if calls:
            word = intern_word(pool, 8, len(mapping), local)
            parts.append(Part(word, mapping))
        else:
            program = tuple(row for _, row in local)
            parts.append(_flat_part(pool, program, mapping))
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
        recipe = _split_flat(pool, rows, width)
        known = pool._analyses[key] = Analysis(pool, recipe, pid, limits)
        if (journal := pool._journal) is not None:
            journal.binding('l0_programs', key, known)
        return known
    events, depth, width = [], 0, 0
    for kind, row in _events(pid, limits):
        if kind == -1:
            depth -= 1
            events.append((2, None))
        else:
            events.append((kind, row))
            width = max(width, 1+max(sum(row, ())))
            depth += kind == 1
    events.extend((2, None) for _ in range(depth))
    recipe = _split(pool, tuple(events), width)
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
