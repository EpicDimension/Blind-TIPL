"""All-input flat-control L0 executor with pre-certified tag calendars.

There is no per-input region admission. Original-PC policies and every cycle
reader are cooked once. Query-local calendars use constant-memory Brent when
their optional orbit buffer is zero. Numeric domains and finite-T guarantees
remain separate from the old ``Analysis.complete`` census.
"""
from collections import Counter
from dataclasses import dataclass

from d0_small_power import NumericLimitExceeded
from l0_bounds import check, classify
from l0_calendar import (BIG, Action, Word, abstract_pass, calendar, compile_policies,
                         infer_clock, prepare, recover_finites)
from l0_classify import ControlLimits, classify_control, project_control
from l0_clocks import Clock, certify, dot, identity, matmul, matvec, scalar_exit, scalar_sum, scalar_zero
from l0_generic import _natural
from l0_words import compile_leaf, validate


class FlatUnavailable(ValueError):
    """No complete flat/all-reader/numeric-domain certificate was admitted."""


def _selector(form):
    if all(value >= 0 for value in form):
        return sum(1 << i for i, value in enumerate(form) if value)
    if all(value <= 0 for value in form):
        return 0
    if len(form) <= 256:
        terms = [(i, value) for i, value in enumerate(form) if value]
        if len(terms) == 2 and {value for _, value in terms} == {-1, 1}:
            positive = next(i for i, value in terms if value == 1)
            negative = next(i for i, value in terms if value == -1)
            return -1-positive-(negative << 8)
    return form


@dataclass(frozen=True, slots=True)
class PreparedCycle:
    nodes: tuple
    policies: tuple
    word: Word
    stop_readers: tuple
    certificate: tuple
    outputs: tuple


@dataclass(frozen=True, slots=True)
class Policy:
    decisions: tuple


@dataclass(frozen=True, slots=True)
class FlatControl:
    """Retained policies after the complete cold proof has been checked."""
    profile: tuple
    program: tuple
    names: tuple
    regions: tuple

    @property
    def flat(self):
        return True

    @property
    def all_clocks(self):
        return True


def _prepare_cycle(program, width, regions, recipe, max_bits, proof_cache,
                   output_cache, clock_intern, row_intern, matrix_intern):
    policies = tuple(regions[node].decisions for node in recipe.nodes)*recipe.period
    word = compile_policies(program, width, policies, None)
    forms = list(word.forms)
    form_ids = {form: i for i, form in enumerate(forms)}
    readers = [[] for _ in range(width)]
    prefix = identity(width)
    for node in recipe.nodes*recipe.period:
        prefix = matmul(regions[node].matrix, prefix)
        for variable, row in enumerate(prefix):
            form = row+(0,)
            if form not in form_ids:
                form_ids[form] = len(forms)
                forms.append(form)
            readers[variable].append(form_ids[form])
    matrix = tuple(row_intern.setdefault(row, row) for row in word.matrix)
    matrix = matrix_intern.setdefault(matrix, matrix)
    forms = tuple(row_intern.setdefault(row, row) for row in forms)
    word = Word(matrix, forms, word.actions, word.stops, word.phases, width)
    proof = None
    for warm in (0, width+1):
        gains = []
        for form in forms:
            key = matrix, form, warm
            if key not in proof_cache:
                proof_cache[key] = infer_clock(form, matrix, warm)
            gains.append(proof_cache[key])
        if all(gain is not None for gain in gains):
            proof = warm, tuple(gains)
            break
    outputs = []
    for row in identity(width+1)[:width]:
        key = matrix, row
        if key not in output_cache:
            clock = certify(matrix, row, periods=(1,), max_bits=max_bits)
            output_cache[key] = clock_intern.setdefault(clock, clock)
        outputs.append(output_cache[key])
    outputs = tuple(outputs)
    if proof is None or any(output is None for output in outputs):
        raise FlatUnavailable('flat cycle did not reproduce its all-reader clocks')
    return PreparedCycle(recipe.nodes, policies, word,
                         tuple(tuple(row) for row in readers), proof, outputs)


def _compact_metadata(plan):
    # Temporary tables only. Numeric rows and Boolean choices need separate
    # namespaces: (1, 0) and (True, False) compare equal in Python.
    rows, matrices, policies, actions, clocks = {}, {}, {}, {}, {}
    guards, comparisons, promotions, guard_groups = {}, {}, {}, {}

    def row(value):
        return rows.setdefault(value, value)

    def matrix(value):
        value = tuple(map(row, value))
        return matrices.setdefault(value, value)

    def policy(value):
        return policies.setdefault(value, bytes(value))

    def action(value):
        gs = tuple(guards.setdefault(item, item) for item in value.guards)
        gs = guard_groups.setdefault(gs, gs)
        comp = comparisons.setdefault(value.comparison, value.comparison)
        ps = tuple(map(row, value.promotions))
        ps = promotions.setdefault(ps, ps)
        value = Action(value.phase, value.pc, row(value.sources), row(value.targets),
                       gs, value.enabled, comp, ps)
        return actions.setdefault(value, value)

    def clock(value):
        value = Clock(value.warm, value.period, value.factor,
                      matrix(value.bases), matrix(value.drifts))
        return clocks.setdefault(value, value)

    control = plan.control
    plan.control = FlatControl(control.profile, control.program, control.names,
                               tuple(Policy(policy(region.decisions)) for region in control.regions))
    cycles = []
    for cycle in plan.cycles:
        word = cycle.word
        word = Word(matrix(word.matrix), matrix(word.forms), tuple(map(action, word.actions)),
                    word.stops, word.phases, word.width)
        cycles.append(PreparedCycle(row(cycle.nodes), tuple(map(policy, cycle.policies)), word,
                                    matrix(cycle.stop_readers),
                                    (cycle.certificate[0], row(cycle.certificate[1])),
                                    tuple(map(clock, cycle.outputs))))
    plan.cycles = tuple(cycles)


class FlatPlan:
    """One structural word, complete graph, and fixed small arithmetic recipes."""
    __slots__ = ('program', 'width', 'control', 'certificate', 'projected', 'names',
                 'local', 'consumed', 'written', 'cycles', 'node_cycles', 'nodes',
                 'root', '_scalar_full', '_cycle_full', 'orbit_buffer', 'calls',
                 '_ledger', '_limits', '_cache_bytes', '_blocked_leaf', '_blocked_cycle', 'changed')

    def __init__(self, program, width, *, control=None, certificate=None,
                 limits=None, orbit_buffer=0, ledger=None):
        self.program = validate(program, width)
        self.width = width
        self._limits = limits or (ControlLimits(*control.profile) if control is not None else ControlLimits())
        self._ledger = ledger
        self.changed = None
        self._cache_bytes = 0
        if (width+1)**2 > self._limits.cells:
            raise FlatUnavailable('full-state matrix exceeds flat cell profile')
        self.projected, self.names = project_control(self.program)
        self.local = {v: i for i, v in enumerate(self.names)}
        self.control = control or classify_control(self.program, width, self._limits,
                                                   _reject_nonflat=True)
        if (self.control.program != self.projected or self.control.names != self.names or
                not self.control.flat or not self.control.all_clocks):
            raise FlatUnavailable('control graph is not closed, flat and fully clocked')
        max_phases = max((len(recipe.nodes)*recipe.period for recipe in self.control.recipes), default=1)
        n = width+1
        full_bits = 1+2*len(self.program)*max_phases
        full_temporary = 3*n*(80+8*n+n*(32+(full_bits+7)//8))
        if (full_temporary > self._limits.bytes or max_phases*n**3 > self._limits.work or
                n*n*(len(self.control.regions)+len(self.control.recipes)) > self._limits.cells):
            raise FlatUnavailable('full-state construction exceeds flat temporary profile')
        self.certificate = certificate or classify(self.program, width)
        cert = self.certificate
        if cert is None:
            raise FlatUnavailable('no bounded numeric domain')
        if cert.kind == 'D0':
            if any(len(source) == 2 for source, _, _ in self.program):
                raise FlatUnavailable('invalid D0 domain')
        elif not check(self.program, cert.weights, cert.kind, cert.method):
            raise FlatUnavailable('invalid numeric domain')
        self.consumed = frozenset(v for source, _, _ in self.projected for v in source)
        self.written = frozenset(v for source, _, target in self.program for v in source+target)
        self.orbit_buffer = _natural(orbit_buffer, 'orbit buffer')
        max_bits = self._limits.clock_bits
        proof_cache, output_cache, clock_intern, row_intern, matrix_intern = {}, {}, {}, {}, {}
        self.cycles = tuple(_prepare_cycle(self.projected, len(self.names),
                                          self.control.regions, recipe, max_bits,
                                          proof_cache, output_cache, clock_intern,
                                          row_intern, matrix_intern)
                            for recipe in self.control.recipes)
        self._blocked_leaf = bytearray((len(self.control.regions)+7)//8)
        self._blocked_cycle = bytearray((len(self.cycles)+7)//8)
        node_cycles = [None]*len(self.control.regions)
        for i, cycle in enumerate(self.cycles):
            for node in cycle.nodes:
                node_cycles[node] = i
        self.node_cycles = tuple(node_cycles)
        self.nodes, self.root = [], 0
        # A complete binary original-PC trie. It is independent of input values
        # and cannot acquire new faces or be blocked by an optional cache ledger.
        for leaf_id, region in enumerate(self.control.regions):
            leaf = compile_leaf(self.projected, len(self.names), decisions=region.decisions)
            if leaf.matrix != region.matrix:
                raise FlatUnavailable('original policy differs from region matrix')
            link, parent, branch, prefix = self.root, None, None, 0
            while link > 0:
                node = self.nodes[link-1]
                form, positive = leaf.predicates[prefix]
                if node[0] != form:
                    raise FlatUnavailable('inconsistent all-input binary partition')
                branch = 2 if positive else 1
                parent, link = node, node[branch]
                prefix += 1
            if link < 0:
                raise FlatUnavailable('duplicate all-input policy')
            end = -leaf_id-1
            for form, positive in reversed(leaf.predicates[prefix:]):
                self.nodes.append([form, 0, 0])
                self.nodes[-1][2 if positive else 1] = end
                end = len(self.nodes)
            if parent is None:
                self.root = end
            else:
                parent[branch] = end
        self._scalar_full, self._cycle_full = {}, {}
        self.nodes = tuple((_selector(form), left, right) for form, left, right in self.nodes)
        self.calls = 0
        self.control = FlatControl(self.control.profile, self.projected, self.names,
                                   tuple(Policy(region.decisions) for region in self.control.regions))

    def bind_ledger(self, ledger):
        """Bind after the caller admits this plan's already retained base."""
        if self._ledger is not None and self._ledger is not ledger:
            raise ValueError('flat plan already belongs to another ledger')
        self._ledger = ledger
        # Preserve the portable admission charge and snapshot budget. Sharing
        # happens after reservation, on both initial cooking and restoration.
        _compact_metadata(self)
        return self

    def describe(self):
        return dict(finite_T=True, global_cell=self.certificate.kind,
                    domain_method=self.certificate.method,
                    global_bound=self.certificate.global_bound,
                    closed=True, accelerated_certificate=True,
                    certificate_scope='all-inputs', acceleration='closed-flat-calendar',
                    regions=len(self.control.regions), cycles=len(self.cycles),
                    nodes=len(self.nodes), core_width=len(self.names))

    def _input(self, values, horizon, stop):
        if not (type(values) is tuple and all(type(value) is int and value >= 0 for value in values)):
            values = tuple(_natural(v, 'value') for v in values)
        horizon = _natural(horizon, 'horizon')
        if len(values) != self.width:
            raise ValueError('L0 input width mismatch')
        if stop is not None:
            stop = _natural(stop, 'termination variable')
            if stop >= self.width:
                raise ValueError('invalid termination variable')
        return values, horizon, stop

    def _find(self, abstract, threshold):
        witness = tuple(threshold+1 if value is BIG else value for value in abstract)
        link = self.root
        mask = None
        while link > 0:
            node = self.nodes[link-1]
            form = node[0]
            if type(form) is int:
                if form < 0:
                    indices = -form-1
                    positive = witness[indices & 255] > witness[indices >> 8]
                elif not form or not form & (form-1):
                    positive = bool(form and witness[form.bit_length()-1])
                else:
                    if mask is None:
                        mask = sum(1 << i for i, value in enumerate(witness) if value)
                    positive = bool(mask & form)
            else:
                positive = dot(form, witness) > 0
            link = node[2 if positive else 1]
        if link == 0:
            raise AssertionError('a real input entered an infeasible policy')
        return -link-1

    def _prefix(self, values, horizon, stop):
        # Short exits and exact fixed points should not pay for an abstract
        # threshold or calendar. Skip the numeric probe when it could touch a
        # huge exterior value which a bounded query only needs as a flag.
        if self.width > 16 or any(value.bit_length() > 16384 for value in values):
            return values, 0, None
        from l0_generic import one_pass
        state, previous = list(values), values
        limit = horizon if horizon <= 8 else min(8, max(1, 12//max(1, len(self.program))))
        for step in range(1, limit+1):
            try:
                acted = one_pass(self.program, state)
            except NumericLimitExceeded:
                # A speculative prefix may grow a value the calendar can
                # prove is dead at the requested exit. Hand it the last
                # complete exact pass, before the failed instruction.
                return previous, step-1, None
            following = tuple(state)
            if stop is not None and not state[stop]:
                return following, step, 'FOUND'
            if not acted or following == previous:
                return following, step, 'NEVER' if stop is not None else 'FIXED'
            previous = following
        return previous, limit, 'UP_TO' if horizon <= 8 else None

    def _full_matrix(self, policies):
        # Only the numeric operator is needed for replay. Constructing every
        # guard/promotion form for pure exterior observers would waste space.
        n = self.width+1
        result = None
        for policy in policies:
            leaf = compile_leaf(self.program, self.width, decisions=policy)
            lifted = tuple(row+(0,) for row in leaf.matrix)+((0,)*self.width+(1,),)
            result = lifted if result is None else matmul(lifted, result)
        return identity(n) if result is None else result

    @staticmethod
    def _entry_bytes(entry):
        # Tuples and integers only, with Clock slots. Identity sharing inside
        # this entry is counted once. Admission adds dict/key overhead below.
        import sys
        pending, seen, size = [entry], set(), 384
        while pending:
            value = pending.pop()
            if id(value) in seen:
                continue
            seen.add(id(value))
            size += sys.getsizeof(value)
            if isinstance(value, tuple):
                pending.extend(value)
            elif hasattr(type(value), '__slots__'):
                pending.extend(getattr(value, field) for field in type(value).__slots__)
        return size

    def _full_recipe(self, policies, key):
        if key[0] == 'cycle' and self.width == len(self.names):
            cycle = self.cycles[key[1]]
            return cycle.word.matrix, cycle.outputs
        cache = self._scalar_full if key[0] == 'leaf' else self._cycle_full
        blocked = self._blocked_leaf if key[0] == 'leaf' else self._blocked_cycle
        entry = cache.get(key)
        if entry is not None:
            return entry
        at = key[1]
        if blocked[at//8] >> (at % 8) & 1:
            return self._full_matrix(policies), ()
        n = self.width+1
        bits = 1+2*len(self.program)*len(policies)
        matrix_bytes = 128+n*(80+8*n+n*(32+(bits+7)//8))
        clock_bytes = n*(256+2*(80+8*n+n*(32+(self._limits.clock_bits+7)//8)))
        reservation = matrix_bytes+clock_bytes+512
        admitted = self._cache_bytes+reservation <= self._limits.bytes//2
        if admitted and self._ledger is not None:
            admitted = self._ledger.reserve(0, reservation)
        if not admitted:
            blocked[at//8] |= 1 << (at % 8)
            if self.changed is not None:
                self.changed()
            return self._full_matrix(policies), ()
        try:
            matrix = self._full_matrix(policies)
            outputs = (tuple(certify(matrix, row, periods=(1,), max_bits=self._limits.clock_bits)
                             for row in identity(n)[:self.width])
                       if self.width <= 16 and n**3 <= self._limits.work else ())
            entry = matrix, outputs
            actual = self._entry_bytes(entry)
            if actual > reservation:
                # The provisional bound must dominate the retained object.
                # Keep a sticky decline rather than exceed the global ledger.
                blocked[at//8] |= 1 << (at % 8)
                if self._ledger is not None:
                    self._ledger.bytes -= reservation
                if self.changed is not None:
                    self.changed()
                return matrix, ()
        except BaseException:
            if self._ledger is not None:
                self._ledger.bytes -= reservation
            raise
        if self._ledger is not None:
            self._ledger.bytes -= reservation-actual
        self._cache_bytes += actual
        cache[key] = entry
        if self.changed is not None:
            self.changed(actual)
        return entry

    def _direct_selected(self, values, horizon):
        # Every fixed-PC row has infinity norm at most2 per instruction.
        # The wider2-bit bound also bounds the signed replay intermediates.
        return (len(self.names) <= 6 and horizon <= 4096 and
                max((v.bit_length() for v in values), default=0)+
                2*len(self.program)*horizon+2 <= 65536)

    def _direct_execute(self, values, horizon, stop, details):
        from l0_generic import one_pass
        abstract = tuple(values[v] for v in self.names)
        local_stop = None if stop is None else self.local.get(stop)
        at, stats, recipes = 0, Counter(direct_execution=1), []
        status = 'NEVER' if stop is not None and local_stop is None else 'UP_TO'

        def push(policies, count, key):
            if not details or not count:
                return
            matrix, outputs = self._full_recipe(policies, key)
            if recipes and recipes[-1][0] == matrix:
                previous = recipes[-1]
                recipes[-1] = (matrix, previous[1]+count, previous[2])
            else:
                recipes.append((matrix, count, outputs))

        def scalar():
            nonlocal abstract, at
            node = self._find(abstract, 0)
            push((self.control.regions[node].decisions,), 1, ('leaf', node))
            state = list(abstract)
            one_pass(self.projected, state)
            abstract = tuple(state)
            at += 1
            stats['literal_passes'] += 1
            return local_stop is not None and abstract[local_stop] == 0

        while at < horizon:
            node = self._find(abstract, 0)
            cycle_id = self.node_cycles[node]
            prepared = None if cycle_id is None else self.cycles[cycle_id]
            if (prepared is None or node != prepared.nodes[0] or
                    horizon-at < prepared.word.phases):
                if scalar():
                    return 'FOUND', at, abstract, recipes, stats
                continue
            word = prepared.word
            warm, gains = prepared.certificate
            count = (horizon-at)//word.phases
            # Output clocks can have a longer transient than the PC clock proof.
            required = max((warm, *(clock.warm for clock in prepared.outputs[:word.width])))
            if count <= required:
                if scalar():
                    return 'FOUND', at, abstract, recipes, stats
                continue
            origin = abstract+(0,)
            initial, critical, warm_valid = origin, None, 0
            for k in range(required):
                for index, action in enumerate(word.actions):
                    if any((dot(word.forms[ident], initial) > 0) != positive
                           for variable, ident, positive in action.guards):
                        critical = action.phase
                        break
                    if action.comparison is not None:
                        ident, left = action.comparison
                        if (dot(word.forms[ident], initial) > 0) == left:
                            critical = action.phase
                            break
                    end_phase = index+1 == len(word.actions) or word.actions[index+1].phase != action.phase
                    if (end_phase and local_stop is not None and
                            not dot(word.forms[prepared.stop_readers[local_stop][action.phase]], initial)):
                        critical = action.phase
                        break
                if critical is not None:
                    break
                initial = matvec(word.matrix, initial)
                warm_valid += 1
            if critical is not None:
                if warm_valid:
                    at += warm_valid*word.phases
                    abstract = initial[:word.width]
                    push(prepared.policies, warm_valid, ('cycle', cycle_id))
                    stats['jumped_passes'] += warm_valid*word.phases
                for _ in range(critical+1):
                    if scalar():
                        return 'FOUND', at, abstract, recipes, stats
                continue
            # infer_clock's gains are valid from certificate.warm. Starting at
            # the larger required transient merely shifts base/drift numerically.
            following = matvec(word.matrix, initial)
            numeric = {}
            permanent = True
            def forever(a, d, gain, positive):
                if (a > 0) != positive:
                    return False
                return ((d >= 0 if positive else d <= 0) or
                        not gain and ((a+d > 0) == positive))
            def sequence(ident):
                if ident not in numeric:
                    a = dot(word.forms[ident], initial)
                    numeric[ident] = a, dot(word.forms[ident], following)-a
                return numeric[ident]
            for action in word.actions:
                for variable, ident, positive in action.guards:
                    a, d = sequence(ident)
                    permanent = permanent and forever(a, d, gains[ident], positive)
                    date = scalar_exit(a, d, gains[ident], positive, max(0, count-required-1))
                    if date is not None:
                        count = min(count, required+date)
                if action.comparison is not None:
                    ident, left = action.comparison
                    a, d = sequence(ident)
                    permanent = permanent and forever(a, d, gains[ident], not left)
                    date = scalar_exit(a, d, gains[ident], not left, max(0, count-required-1))
                    if date is not None:
                        count = min(count, required+date)
            stop_phase = None
            if local_stop is not None:
                for phase, ident in enumerate(prepared.stop_readers[local_stop]):
                    a, d = sequence(ident)
                    permanent = permanent and forever(a, d, gains[ident], True)
                    date = scalar_zero(a, d, gains[ident], max(0, count-required-1))
                    if date is not None and required+date < count:
                        # Earlier phases are checked first. A strict cutoff
                        # also rules out a tied guard or comparison exit.
                        count = required+date
                        stop_phase = phase
            if permanent and local_stop is not None and not details:
                # An unlimited positive-STOP proof needs no final numeric
                # coordinates; those may grow even though control is settled.
                stats['jumped_passes'] += horizon-at
                stats['direct_words'] += (horizon-at)//word.phases
                return 'NEVER', horizon, abstract, recipes, stats
            if not count:
                if scalar():
                    return 'FOUND', at, abstract, recipes, stats
                continue
            # All output clocks have period1 and are valid from required.
            # Their numeric bases/drifts are already the two states used by
            # the reader clocks, so no transformed output rows need dotting.
            remaining = count-required
            sums = {0: int(bool(remaining)), 1: remaining}
            following_values = []
            for variable, clock in enumerate(prepared.outputs[:word.width]):
                a = initial[variable]
                d = following[variable]-a
                if not d:
                    following_values.append(a)
                    continue
                if clock.factor not in sums:
                    sums[clock.factor] = scalar_sum(clock.factor, remaining)
                following_values.append(a+d*sums[clock.factor])
            abstract = tuple(following_values)
            if any(v < 0 for v in abstract):
                raise AssertionError('negative direct prepared state')
            advanced = count*word.phases
            stats['jumped_passes'] += advanced
            stats['direct_words'] += count
            if permanent and local_stop is not None:
                status = 'NEVER'
            at += advanced
            push(prepared.policies, count, ('cycle', cycle_id))
            if stop_phase is not None and self._find(abstract, 0) == node:
                for _ in range(stop_phase+1):
                    if scalar():
                        return 'FOUND', at, abstract, recipes, stats
        return status, at, abstract, recipes, stats

    def _execute(self, values, horizon, stop, details):
        if self._direct_selected(values, horizon):
            return self._direct_execute(values, horizon, stop, details)
        cert = self.certificate
        threshold = cert.initial(values, horizon, self.program)
        core = cert.kind == 'CORE_BOUNDED'
        abstract = tuple((BIG if i not in self.consumed and value else value)
                         if core else BIG if value > threshold else value
                         for i, value in enumerate(values[v] for v in self.names))
        local_stop = None if stop is None else self.local.get(stop)
        status = 'NEVER' if stop is not None and local_stop is None else 'UP_TO'
        at, stats, recipes = 0, Counter(), []

        def canonical(state):
            return tuple(BIG if i not in self.consumed and value else value
                         for i, value in enumerate(state)) if core else state

        def push(policies, count, key):
            if not details or not count:
                return
            matrix, outputs = self._full_recipe(policies, key)
            if recipes and recipes[-1][0] == matrix:
                previous = recipes[-1]
                recipes[-1] = (matrix, previous[1]+count, previous[2])
            else:
                recipes.append((matrix, count, outputs))

        def scalar():
            nonlocal abstract, at
            node = self._find(abstract, threshold)
            push((self.control.regions[node].decisions,), 1, ('leaf', node))
            abstract = canonical(abstract_pass(self.projected, abstract, threshold,
                                              self.consumed if core else None))
            at += 1
            stats['literal_passes'] += 1
            return local_stop is not None and abstract[local_stop] == 0

        while at < horizon:
            node = self._find(abstract, threshold)
            cycle_id = self.node_cycles[node]
            prepared = None if cycle_id is None else self.cycles[cycle_id]
            if (prepared is None or node != prepared.nodes[0] or
                    horizon-at < prepared.word.phases):
                if scalar():
                    return 'FOUND', at, abstract, recipes, stats
                continue
            base = prepared.word
            word = (base if local_stop is None else
                    Word(base.matrix, base.forms, base.actions,
                         prepared.stop_readers[local_stop], base.phases, base.width))
            before = abstract
            synthetic = tuple(0 if value is BIG else value for value in abstract)+(threshold,)
            mask = sum(1 << i for i, value in enumerate(abstract) if value is BIG)
            count = (horizon-at)//word.phases
            mask, terminal, cost = calendar(word, mask, synthetic, count, local_stop,
                                            orbit_buffer=self.orbit_buffer,
                                            certificate=prepared.certificate)
            stats.update(cost)
            valid = count if terminal is None else terminal[0]
            if valid:
                abstract = canonical(recover_finites(word, synthetic, valid, mask,
                                                     threshold, stats, prepared.outputs))
                at += valid*word.phases
                stats['jumped_passes'] += valid*word.phases
                push(prepared.policies, valid, ('cycle', cycle_id))
                # Repetition of an exact numeric source core is also an
                # unbounded proof under a horizon-scoped budget: any remaining
                # BIG value is never consumed, so its positive guard flag is
                # permanent. A BIG source still requires the global bound.
                if (terminal is None and before == abstract and local_stop is not None and
                        (cert.global_bound or
                         all(abstract[v] is not BIG for v in self.consumed))):
                    status = 'NEVER'
            if terminal is not None:
                stats['critical_words'] += 1
                # Calendar returns the START of the critical word. Finish each
                # original pass freshly, observing STOP after that full pass.
                for _ in range(terminal[1][1]+1):
                    if scalar():
                        return 'FOUND', at, abstract, recipes, stats
            elif at < horizon:
                # Only a tail shorter than one macro word remains.
                while at < horizon:
                    if scalar():
                        return 'FOUND', at, abstract, recipes, stats
        return status, at, abstract, recipes, stats

    def run_bounded(self, values, horizon, stop):
        from l0_generic import Zero
        values, horizon, stop = self._input(values, horizon, stop)
        self.calls += 1
        if not values[stop]:
            return Zero('FOUND', 0, 'initial-zero', {})
        if stop not in self.local or self.local[stop] not in self.consumed:
            return Zero('NEVER', 0, 'nonconsumed-positive', {})
        if not horizon:
            return Zero('UP_TO', 0, None, {})
        values, prefix, status = self._prefix(values, horizon, stop)
        if status is not None:
            date = prefix if status == 'FOUND' else horizon
            return Zero(status, date, 'exact-fixed-point' if status == 'NEVER' else None,
                        dict(literal_passes=prefix, jumped_passes=date-prefix))
        status, date, _, _, stats = self._execute(values, horizon-prefix, stop, False)
        stats['literal_passes'] += prefix
        return Zero(status, date+prefix, 'closed-flat-calendar' if status == 'NEVER' else None,
                    dict(stats))

    first_zero_until = run_bounded

    def run(self, values, horizon, stop=None):
        from l0_generic import Result, _replay_cap, _replay_live
        values, horizon, stop = self._input(values, horizon, stop)
        self.calls += 1
        if stop is not None and not values[stop]:
            return Result(values, 0, 0, 'FOUND', {})
        if not horizon:
            return Result(values, 0, None, 'UP_TO', {})
        values, prefix, status = self._prefix(values, horizon, stop)
        if status is not None:
            date = prefix if status == 'FOUND' else horizon
            return Result(values, date, date if status == 'FOUND' else None,
                          'UP_TO' if status == 'FIXED' else status,
                          dict(literal_passes=prefix, jumped_passes=date-prefix))
        horizon -= prefix
        status, date, abstract, recipes, stats = self._execute(values, horizon, stop, True)
        stats['literal_passes'] += prefix
        full = [BIG if v in self.written else values[v] for v in range(self.width)]
        for v, value in zip(self.names, abstract):
            full[v] = value
        if all(value is not BIG for value in full):
            result = tuple(full)
        else:
            threshold = (0 if stats.get('direct_execution') else
                         self.certificate.initial(values, horizon, self.program))
            result = _replay_live(values, tuple(full), recipes, threshold, cap=_replay_cap())
            if result is None:
                return None
        date += prefix
        return Result(result, date, date if status == 'FOUND' else None,
                      status, dict(stats))

    evaluate = run

    def export(self):
        # Load revalidates the all-input derivation before admitting the plan.
        return (3, self.control.profile, self.orbit_buffer,
                tuple(key[1] for key in self._scalar_full),
                tuple(key[1] for key in self._cycle_full),
                int.from_bytes(self._blocked_leaf, 'little'),
                int.from_bytes(self._blocked_cycle, 'little'))

    @classmethod
    def restore(cls, program, width, snapshot):
        if (not isinstance(snapshot, (tuple, list)) or not snapshot or snapshot[0] not in (1, 2, 3) or
                len(snapshot) != {1: 3, 2: 5, 3: 7}[snapshot[0]]):
            raise ValueError('invalid flat L0 snapshot')
        plan = cls(program, width, limits=ControlLimits(*snapshot[1]),
                   orbit_buffer=snapshot[2])
        if snapshot[0] >= 2:
            for ids, upper, kind in ((snapshot[3], len(plan.control.regions), 'leaf'),
                                     (snapshot[4], len(plan.cycles), 'cycle')):
                if not isinstance(ids, (tuple, list)) or any(type(v) is not int for v in ids):
                    raise ValueError('invalid flat L0 recipe indices')
                if len(ids) != len(set(ids)):
                    raise ValueError('duplicate flat L0 recipe')
                for at in ids:
                    if type(at) is not int or not 0 <= at < upper:
                        raise ValueError('invalid flat L0 recipe')
                    policies = ((plan.control.regions[at].decisions,) if kind == 'leaf' else
                                plan.cycles[at].policies)
                    plan._full_recipe(policies, (kind, at))
        if snapshot[0] == 3:
            for mask, upper, destination in ((snapshot[5], len(plan.control.regions), plan._blocked_leaf),
                                              (snapshot[6], len(plan.cycles), plan._blocked_cycle)):
                if type(mask) is not int or mask < 0 or mask.bit_length() > upper:
                    raise ValueError('invalid flat L0 declined recipe mask')
                destination[:] = mask.to_bytes(len(destination), 'little')
            if (any(snapshot[5] >> at & 1 for at in snapshot[3]) or
                    any(snapshot[6] >> at & 1 for at in snapshot[4])):
                raise ValueError('conflicting flat L0 recipe states')
        return plan


FlatExecutor = FlatPlan

__all__ = ['FlatPlan', 'FlatExecutor', 'FlatUnavailable']
