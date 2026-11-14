"""Exact synthetic clocks and BIG-tag calendars for bounded total delta flow.

A finite coordinate is exact in 0..H. BIG means greater than the ghost remaining
flow, not necessarily greater than H after consumption. H is fixed per query.
Only finite values are recovered; modular digits never decide a guard or sign.
"""
from dataclasses import dataclass
from l0_clocks import dot, identity as ident, matvec, matmul, power_apply, normalize, certify, scalar_sum
BIG = None
PHASES = (1, 2, 3, 4, 6, 8, 12)

def plus(a,b): return tuple(x+y for x,y in zip(a,b))
def minus(a,b): return tuple(x-y for x,y in zip(a,b))

def sign(value):
    return (value > 0)-(value < 0)


@dataclass(frozen=True, slots=True)
class Action:
    phase: int
    pc: int
    sources: tuple
    targets: tuple
    guards: tuple  # (variable, reader, expected-positive)
    enabled: bool
    comparison: object  # (reader, expected-left)
    promotions: tuple  # (target, reader)


@dataclass(frozen=True, slots=True)
class Word:
    matrix: tuple
    forms: tuple
    actions: tuple
    stops: tuple
    phases: int
    width: int


def compile_policies(rows, width, policies, stop):
    """Build a reusable calendar word from exact original numeric PC policies.

    Policies use the binary decisions of ``l0_words.compile_leaf``. No initial
    BIG pattern, input digits or H occurs in the result. Repeating a control
    cycle q times converts its common period-q readers into period-one clocks.
    """
    basis = ident(width+1)
    state = list(basis)
    zero = (0,)*(width+1)
    forms, form_ids, actions, stops = [], {}, [], []

    def reader(form):
        if form not in form_ids:
            form_ids[form] = len(forms)
            forms.append(form)
        return form_ids[form]

    for phase, policy in enumerate(policies):
        supplied = iter(policy)

        def choose(form):
            if not any(form):
                return False
            try:
                choice = next(supplied)
            except StopIteration as exc:
                raise ValueError('truncated original L0 policy') from exc
            if type(choice) not in (int, bool) or choice not in (0, 1):
                raise ValueError('nonbinary original L0 policy')
            return bool(choice)

        # Decisions in each policy are relative to THAT phase's input. An
        # identically zero relative row can become nonzero when composed with
        # earlier phases only if the policy was invalid, which never happens.
        relative = list(ident(width+1))
        for pc, (sources, guards, targets) in enumerate(rows):
            if any(not any(relative[source]) for source in sources):
                actions.append(Action(phase, pc, sources, targets, (), False, None, ()))
                continue
            gs, enabled = [], True
            for guard in guards:
                positive = choose(relative[guard])
                gs.append((guard, reader(state[guard]), positive))
                if not positive:
                    enabled = False
                    break
            comparison, promotions = None, []
            if enabled:
                source = sources[0]
                if len(sources) == 2:
                    a, b = sources
                    right = choose(minus(relative[a], relative[b]))
                    comparison = reader(minus(state[a], state[b])), not right
                    source = b if right else a
                amount, local_amount = state[source], relative[source]
                for v in sources:
                    state[v] = minus(state[v], amount)
                    relative[v] = minus(relative[v], local_amount)
                for target in targets:
                    state[target] = plus(state[target], amount)
                    relative[target] = plus(relative[target], local_amount)
                    promotions.append((target, reader(minus(state[target], basis[-1]))))
            actions.append(Action(phase, pc, sources, targets, tuple(gs), enabled,
                                  comparison, tuple(promotions)))
        try:
            next(supplied)
        except StopIteration:
            pass
        else:
            raise ValueError('extra original L0 policy decisions')
        stops.append(reader(state[stop]) if stop is not None else None)
    canonical = {row: row for row in (*state, *forms)}
    return Word(tuple(canonical[row] for row in state), tuple(canonical[row] for row in forms),
                tuple(actions), tuple(stops), len(policies), width)


def compile_word(rows, values, threshold, stop, phases=1, *, choices=None, tests_out=None):
    """Compile from exact finite digits + BIG tags; never read a BIG value."""
    n = len(values)
    assert all(v is BIG or 0 <= v <= threshold for v in values)
    basis = ident(n+1)
    state = list(basis)
    forms = []
    at = {}
    actions = []
    stops = []
    real = list(values)
    synthetic = tuple(0 if v is BIG else v for v in values)+(threshold,)
    supplied = None if choices is None else iter(choices)
    tests = []
    zero = (0,)*(n+1)
    h = basis[-1]

    def test(form):
        form = normalize(form)
        if not any(form):
            return False
        if supplied is None:
            positive = dot(form, synthetic) > 0
        else:
            try:
                positive = next(supplied)
            except StopIteration as exc:
                raise ValueError('truncated BIG-word decision path') from exc
            if type(positive) not in (int, bool) or positive not in (0, 1):
                raise ValueError('invalid BIG-word decision')
            positive = bool(positive)
        tests.append((form, positive))
        return positive

    def reader(form):
        index = at.get(form)
        if index is None:
            index = len(forms)
            forms.append(form)
            at[form] = index
        return index

    for phase in range(phases):
        for pc, (sources, guards, targets) in enumerate(rows):
            if any(not any(state[source]) for source in sources):
                # The census policy omits a row whose quantity is proved
                # IDENTICALLY zero at this PC. A later change of its guard
                # is not a real transition to another original policy.
                actions.append(Action(phase, pc, tuple(sources), tuple(targets),
                                      (), False, None, ()))
                continue
            gs = []
            enabled = True
            for guard in guards:
                positive = real[guard] is BIG or test(state[guard])
                gs.append((guard, reader(state[guard]), positive))
                if not positive:
                    enabled = False
                    break
            comparison = None
            promotions = []
            if enabled:
                if len(sources) == 2:
                    a, b = sources
                    if real[a] is BIG and real[b] is BIG:
                        raise ValueError('invalid all-delta flow budget')
                    left = (real[b] is BIG if real[a] is BIG or real[b] is BIG
                            else not test(minus(state[a], state[b])))
                    comparison = (reader(minus(state[a], state[b])), left)
                    source = a if left else b
                else:
                    source = sources[0]
                amount = state[source]
                quantity = real[source]
                for v in sources:
                    state[v] = minus(state[v], amount)
                    if len(sources) == 1:
                        real[v] = 0
                    elif real[v] is not BIG:
                        real[v] -= quantity
                for target in targets:
                    state[target] = plus(state[target], amount)
                    if real[target] is BIG or quantity is BIG:
                        real[target] = BIG
                    else:
                        value = real[target]+quantity
                        real[target] = BIG if test(minus(state[target], h)) else value
                    promotions.append((target, reader(minus(state[target], h))))
            actions.append(Action(phase, pc, tuple(sources), tuple(targets),
                                  tuple(gs), enabled, comparison, tuple(promotions)))
        stops.append(reader(state[stop]) if stop is not None else None)
    if supplied is not None:
        try:
            next(supplied)
        except StopIteration:
            pass
        else:
            raise ValueError('extra BIG-word decisions')
    canonical = {row: row for row in (*state, *forms, *(form for form, _ in tests))}
    if tests_out is not None:
        tests_out.extend((canonical[form], choice) for form, choice in tests)
    return Word(tuple(canonical[row] for row in state), tuple(canonical[row] for row in forms),
                tuple(actions), tuple(stops), phases, n)


def tag_step(word, mask, signs, stop):
    """One whole word, or the first boundary STOP / original-PC mismatch."""
    for index, action in enumerate(word.actions):
        for variable, form, expected in action.guards:
            big = bool(mask >> variable & 1)
            if not big and signs[form] < 0:
                return mask, ('negative-finite-guard', action.phase, action.pc)
            actual = big or signs[form] > 0
            if actual != expected:
                return mask, ('policy-guard', action.phase, action.pc)
        if action.enabled:
            if len(action.sources) == 1:
                source = action.sources[0]
                amount_big = bool(mask >> source & 1)
                mask &= ~(1 << source)
            else:
                a, b = action.sources
                ba, bb = bool(mask >> a & 1), bool(mask >> b & 1)
                if ba and bb:
                    return mask, ('two-BIG-budget', action.phase, action.pc)
                form, expected_left = action.comparison
                actual_left = bb if ba or bb else signs[form] <= 0
                if actual_left != expected_left:
                    return mask, ('policy-min', action.phase, action.pc)
                amount_big = False
            for target, form in action.promotions:
                if amount_big or signs[form] > 0:
                    mask |= 1 << target
        next_phase = (index+1 == len(word.actions) or
                      word.actions[index+1].phase != action.phase)
        if next_phase:
            if stop is None:
                continue
            form = word.stops[action.phase]
            if not mask >> stop & 1:
                if signs[form] < 0:
                    return mask, ('negative-finite-stop', action.phase, action.pc)
                if signs[form] == 0:
                    return mask, ('stop', action.phase, action.pc)
    return mask, None


def infer_clock(form, matrix, power):
    row = form
    for _ in range(power):
        row = tuple(dot(row, col) for col in zip(*matrix))
        if any(abs(v).bit_length() > 2048 for v in row):
            return None
    following = tuple(dot(row, col) for col in zip(*matrix))
    difference = minus(following, row)
    if not any(difference):
        return 1
    after = tuple(dot(difference, col) for col in zip(*matrix))
    pivot = next(i for i, value in enumerate(difference) if value)
    gain, remainder = divmod(after[pivot], difference[pivot])
    if remainder or gain < 0:
        return None
    return gain if after == tuple(gain*v for v in difference) else None


def first_sum_at_least(gain, target):
    if target <= 0:
        return 0
    if gain == 1:
        return target
    assert gain >= 2
    threshold = (gain-1)*target+1
    power = gain.bit_length()-1
    if not gain & (gain-1):
        return ((threshold-1).bit_length()+power-1)//power
    # This upper exponent keeps every exact trial power below about twice
    # the input's bit length; capped multiplication/division is unnecessary.
    lo, hi = 0, (threshold.bit_length()+power-1)//power
    while lo < hi:
        middle = (lo+hi)//2
        if pow(gain, middle) >= threshold:
            hi = middle
        else:
            lo = middle+1
    return lo


def scalar_events(a, b, gain, length):
    """All sign changes of a+S_gain(k)b for 0<=k<length."""
    if length <= 1 or not b:
        return ()
    if gain == 0:
        return (1,) if sign(a) != sign(a+b) else ()
    if b < 0:
        a, b = -a, -b
    if a > 0:
        return ()
    if not a:
        return (1,)
    target = (-a+b-1)//b
    cross = first_sum_at_least(gain, target)
    if cross >= length:
        return ()
    total = cross if gain == 1 else (pow(gain, cross)-1)//(gain-1)
    value = a+total*b
    return (cross, cross+1) if not value and cross+1 < length else (cross,)


def scalar_sign(a, b, gain, index):
    if not index:
        return sign(a)
    if gain == 0:
        return sign(a+b)
    if gain == 1:
        return sign(a+index*b)
    # For huge index do not construct gain**index after its sign settled.
    if not b:
        return sign(a)
    if a*b >= 0:
        return sign(b)
    target = (abs(a)+abs(b)-1)//abs(b)
    cross = first_sum_at_least(gain, target)
    if index > cross:
        return sign(b)
    total = (pow(gain, index)-1)//(gain-1)
    return sign(a+total*b)


def brent_epoch(word, mask, signs, length, stop):
    """Constant-memory exact tag orbit; check markers at EVERY visited word.

    After a collision the already checked cycle contains no terminal. The
    endpoint needs only the remainder from the current mask, not the tail mu.
    """
    if not length:
        return mask, None, 0
    tortoise = mask
    before = mask
    mask, terminal = tag_step(word, mask, signs, stop)
    operations = 1
    if terminal is not None:
        return before, (0, terminal), operations
    at = 1
    power = period = 1
    while at < length:
        if tortoise == mask:
            remainder = (length-at) % period
            for _ in range(remainder):
                mask, terminal = tag_step(word, mask, signs, stop)
                operations += 1
                assert terminal is None  # This entire cycle was checked.
            return mask, None, operations
        if period == power:
            tortoise = mask
            power *= 2
            period = 0
        before = mask
        mask, terminal = tag_step(word, mask, signs, stop)
        operations += 1
        if terminal is not None:
            return before, (at, terminal), operations
        at += 1
        period += 1
    return mask, None, operations


def epoch_orbit(word, mask, signs, length, stop, buffer_limit=None):
    seen = {}
    sequence = []
    while len(sequence) < length:
        if mask in seen:
            first = seen[mask]
            cycle = len(sequence)-first
            destination = first+(length-first) % cycle
            return sequence[destination], None, len(sequence)
        if buffer_limit is not None and len(sequence) >= buffer_limit:
            outmask, terminal, operations = brent_epoch(
                word, mask, signs, length-len(sequence), stop)
            if terminal is not None:
                offset, event = terminal
                terminal = (len(sequence)+offset, event)
            return outmask, terminal, len(sequence)+operations
        seen[mask] = len(sequence)
        sequence.append(mask)
        before = mask
        mask, terminal = tag_step(word, mask, signs, stop)
        if terminal is not None:
            return before, (len(sequence)-1, terminal), len(sequence)
    return mask, None, len(sequence)


def prepare(word):
    """One structural attempt, cached with successes and declines by the store."""
    for warm in (0, word.width+1):
        gains = tuple(infer_clock(form, word.matrix, warm) for form in word.forms)
        if all(value is not None for value in gains):
            return warm, gains
    return None


def calendar(word, mask, synthetic, length, stop, orbit_buffer=None, certificate=None, orbit_cache=None):
    """Maximal calendar; terminal mask is at START of its critical WORD.

    It is never a partially mutated PC mask. The caller checks t=0.
    """
    if not length:
        return mask, None, dict(warmup=0, epochs=0, boolean_steps=0)
    if certificate is None:
        certificate = prepare(word)
    if certificate is None:
        return None, None, dict(reason='no-structural-clock')
    warm, clocks = certificate
    count = min(warm, length)
    cost = dict(warmup=count, epochs=0, boolean_steps=0)
    for at in range(count):
        signs = tuple(sign(dot(form, synthetic)) for form in word.forms)
        before = mask
        mask, terminal = tag_step(word, mask, signs, stop)
        if terminal is not None:
            return before, (at, terminal), cost
        synthetic = matvec(word.matrix, synthetic)
    if count == length:
        return mask, None, cost
    following = matvec(word.matrix, synthetic)
    coeffs = tuple((dot(form, synthetic), dot(form, minus(following, synthetic)), gain)
                   for form, gain in zip(word.forms, clocks))
    remaining = length-count
    changes = {0, remaining}
    for a, b, gain in coeffs:
        changes.update(scalar_events(a, b, gain, remaining))
    boundaries = sorted(changes)
    for lo, hi in zip(boundaries, boundaries[1:]):
        signs = tuple(scalar_sign(a, b, gain, lo) for a, b, gain in coeffs)
        graph = None if orbit_cache is None else orbit_cache(signs)
        if graph is None:
            mask, terminal, operations = epoch_orbit(word, mask, signs, hi-lo, stop,
                                                     0 if orbit_cache is not None else orbit_buffer)
        else:
            mask, terminal, operations = graph.run(mask, hi-lo)
        cost['epochs'] += 1
        cost['boolean_steps'] += operations
        if terminal is not None:
            offset, terminal = terminal
            return mask, (count+lo+offset, terminal), cost
    return mask, None, cost


def recover_finites(word, synthetic_initial, valid_words, mask, threshold, metrics=None, outputs=None):
    """No BIG residues needed: every final finite row annihilates initial BIG.

    Prefer already certifiable scalar coordinate readers. A shared geometric
    sum per gain replaces matrix exponentiation; otherwise use the old exact
    modular application. Neither route constructs a real BIG value.
    """
    finite = tuple(i for i in range(word.width) if not mask >> i & 1)
    if not finite:
        return (BIG,)*word.width
    if not valid_words:
        return tuple(BIG if mask >> i & 1 else synthetic_initial[i]
                     for i in range(word.width))
    modulus = 1 << threshold.bit_length()
    if outputs is not None and all(outputs[i] is not None and valid_words >= outputs[i].warm
                                   for i in finite):
        values, sums = {}, {}
        for i in finite:
            clock = outputs[i]
            k, r = divmod(valid_words-clock.warm, clock.period)
            a, d = dot(clock.bases[r], synthetic_initial), dot(clock.drifts[r], synthetic_initial)
            if not d:
                values[i] = a % modulus
                continue
            key = clock.factor, k
            if key not in sums:
                sums[key] = scalar_sum(clock.factor, k, modulus)
            values[i] = (a+d*sums[key]) % modulus
        if metrics is not None:
            metrics['scalar_recoveries'] += 1
        return tuple(BIG if mask >> i & 1 else values[i] for i in range(word.width))
    if metrics is not None:
        metrics['modular_matrix_recoveries'] += 1
    residues = power_apply(word.matrix, valid_words, synthetic_initial, modulus)
    return tuple(BIG if mask >> i & 1 else residues[i] for i in range(word.width))


@dataclass(slots=True)
class Record:
    word: object
    predicates: tuple
    certificate: object
    outputs: object
    stop: object = None
    ident: int = -1
    orbit_ident: int = -1


def word_cost(word, certificate, outputs):
    from l0_words import proof_cost
    rows = set((*word.matrix, *word.forms))
    size = 512+544*len(word.actions)
    size += sum(64+8*len(row)+sum(32+(abs(v).bit_length()+7)//8 for v in row if v) for row in rows)
    size += sum(proof_cost(proof, row) for proof, row in zip(outputs, ident(word.width+1)))
    if certificate is not None:
        size += 64+sum(32+(gain.bit_length()+7)//8 for gain in certificate[1])
    return size


def record_cost(record, include_word=True):
    word = record.word
    existing = set((*word.matrix, *word.forms))
    rows = {form for form, _ in record.predicates}-existing
    size = 128+128*len(record.predicates)
    size += sum(64+8*len(row)+sum(32+(abs(v).bit_length()+7)//8 for v in row if v) for row in rows)
    if include_word:
        size += word_cost(word, record.certificate, record.outputs)
    return size


def _canonical_predicates(word, predicates):
    rows = {row: row for row in (*word.matrix, *word.forms)}
    result = []
    for form, positive in predicates:
        result.append((rows.setdefault(form, form), positive))
    return tuple(result)


class _OrbitLedger:
    __slots__ = ('store',)

    def __init__(self, store):
        self.store = store

    def reserve(self, nodes, size):
        if not self.store._reserve(nodes, size):
            return False
        self.store.orbit_nodes += nodes
        return True


class Store:
    """Bounded binary PCs, separately keyed by domain, BIG pattern and STOP.

    Fixed H is an extra symbolic coordinate. Its digits never enter a key.
    Rejected leaves are retained, so different inputs cannot recertify them.
    """
    __slots__ = ('program', 'width', 'limits', 'ledger', 'roots', 'nodes',
                 'records', 'bytes', 'hits', 'misses', 'declined', 'proof_calls',
                 'orbits', 'orbit_nodes', '_words', '_orbit_ids', 'changed')

    def __init__(self, program, width, limits, ledger=None):
        self.program, self.width, self.limits, self.ledger = program, width, limits, ledger
        self.roots, self.nodes, self.records = {}, [], []
        self.bytes = self.hits = self.misses = self.declined = self.proof_calls = 0
        self.orbits, self.orbit_nodes = {}, 0
        self._words, self._orbit_ids = {}, {}
        self.changed = None

    def _reserve(self, nodes, size):
        if (len(self.nodes)+len(self.roots)+self.orbit_nodes+nodes > self.limits.nodes or
                self.bytes+size > self.limits.bytes or self.ledger is not None and
                not self.ledger.reserve(nodes, size)):
            return False
        self.bytes += size
        if self.changed is not None:
            self.changed(size)
        return True

    def lookup(self, values, threshold, stop, phases=1, *, prepare_missing=True, _context=None):
        if _context is None:
            mask = sum(1 << i for i, v in enumerate(values) if v is BIG)
            vector = tuple(0 if v is BIG else v for v in values)+(threshold,)
        else:
            mask, vector = _context
        key = mask, -1 if stop is None else stop, phases
        if key not in self.roots:
            if not prepare_missing:
                return None
            if not self._reserve(1, 128):
                self.declined += 1
                return None
            self.roots[key] = 0
        link, parent, branch, prefix = self.roots[key], None, None, 0
        while link > 0:
            node = self.nodes[link-1]
            branch = 2 if dot(node[0], vector) > 0 else 1
            parent, link = node, node[branch]
            prefix += 1
        if link == -1:
            self.declined += 1
            return None
        if link < -1:
            self.hits += 1
            return self.records[-link-2]
        if not prepare_missing:
            return None
        self.misses += 1
        tests = []
        shared = False
        if ((self.width+1)**2 > self.limits.cells or self.width > 16 or
                phases*len(self.program)*(self.width+1)**2 > self.limits.work):
            record = None
        else:
            word = compile_word(self.program, values, threshold, stop, phases, tests_out=tests)
            if any(abs(v).bit_length() > self.limits.coefficient_bits for row in word.matrix for v in row):
                record = None
            else:
                known = self._words.get(word)
                if known is not None:
                    word, proof, outputs = known
                    shared = True
                else:
                    self.proof_calls += 1
                    proof = prepare(word)
                    # Missing output clocks use the modular matrix fallback.
                    outputs = tuple(certify(word.matrix, row, periods=(1,),
                                            max_bits=self.limits.coefficient_bits)
                                    for row in ident(self.width+1)[:self.width]) if proof is not None else ()
                record = Record(word, _canonical_predicates(word, tests), proof, outputs, stop)
                tests = record.predicates
        if record is not None:
            new_orbit = (record.word, stop) not in self._orbit_ids
            size = record_cost(record, not shared)+128*new_orbit
            needed = len(tests)-prefix
            if needed < 0 or not self._reserve(needed, size+128*needed):
                record = None
        if record is None:
            end = -1
            self.declined += 1
            if self.changed is not None:
                self.changed()
        else:
            record.ident = len(self.records)
            record.orbit_ident = self._orbit_ids.setdefault((record.word, stop), record.ident)
            if not shared:
                self._words[record.word] = (record.word, record.certificate, record.outputs)
            self.records.append(record)
            end = -len(self.records)-1
            for form, positive in reversed(tests[prefix:]):
                self.nodes.append([form, 0, 0])
                self.nodes[-1][2 if positive else 1] = end
                end = len(self.nodes)
        if parent is None:
            self.roots[key] = end
        else:
            parent[branch] = end
        return record

    def export(self):
        # Original-PC choices, not synthetic matrix payloads. The prefix
        # topology and failure states are needed to preserve OPEN branches.
        records = tuple((tuple(expected for _, expected in record.predicates),
                         record.certificate is not None) for record in self.records)
        nodes = tuple((form, left, right) for form, left, right in self.nodes)
        orbits = tuple((ident, signs, graph.export()) for (ident, signs), graph in self.orbits.items())
        return (2, tuple((key, root) for key, root in self.roots.items()), nodes, records, orbits)

    def orbit(self, record, signs):
        from l0_orbits import EpochGraph
        signs = tuple(signs)
        key = record.orbit_ident, signs
        graph = self.orbits.get(key)
        if graph is None:
            if not self._reserve(0, 1024+8*len(signs)):
                return None
            def transition(mask):
                if type(mask) is not int or mask < 0 or mask.bit_length() > self.width:
                    raise ValueError('invalid BIG orbit mask')
                return tag_step(record.word, mask, signs, record.stop)
            graph = EpochGraph(transition, ledger=_OrbitLedger(self),
                               max_nodes=self.limits.nodes, buffer_limit=self.limits.cycle_states)
            self.orbits[key] = graph
        footprint = 192+2*((self.width+7)//8)
        graph.buffer_limit = min(graph.buffer_limit, max(0, self.limits.bytes-self.bytes)//footprint)
        return graph

    def restore(self, data):
        if (not isinstance(data, (tuple, list)) or (len(data), data[0]) not in ((4, 1), (5, 2)) or
                self.roots or self.nodes or self.records or len(data[1])+len(data[2]) > self.limits.nodes):
            raise ValueError('invalid BIG-word snapshot')
        raw_nodes, raw_records = data[2], data[3]
        restored = [None]*len(raw_records)
        seen_nodes, seen_leaves, node_paths, witnessed = set(), set(), {}, set()
        roots = {}
        record_bytes = 0
        for key, root in data[1]:
            key = tuple(key)
            if (len(key) != 3 or any(type(v) is not int for v in key) or
                    not 0 <= key[0] < 1 << self.width or not -1 <= key[1] < self.width or
                    key[2] not in (1, 2, 3, 4, 6, 8, 12) or key in roots):
                raise ValueError('invalid BIG-word context')
            roots[key] = root
            stack = [(root, ())]
            while stack:
                link, path = stack.pop()
                if type(link) is not int:
                    raise ValueError('invalid BIG-word link')
                if link in (0, -1):
                    continue
                if link > 0:
                    if link > len(raw_nodes) or link in seen_nodes:
                        raise ValueError('cyclic or aliased BIG-word node')
                    seen_nodes.add(link)
                    node_paths[link] = key, path
                    node = raw_nodes[link-1]
                    if len(node) != 3:
                        raise ValueError('invalid BIG-word node')
                    form = tuple(node[0])
                    if len(form) != self.width+1 or any(type(v) is not int for v in form):
                        raise ValueError('invalid BIG-word form')
                    stack.append((node[1], path+((form, False),)))
                    stack.append((node[2], path+((form, True),)))
                    continue
                at = -link-2
                if not 0 <= at < len(raw_records) or at in seen_leaves:
                    raise ValueError('invalid BIG-word leaf')
                seen_leaves.add(at)
                choices, has_proof = raw_records[at]
                if type(has_proof) not in (int, bool) or has_proof not in (0, 1):
                    raise ValueError('invalid BIG-word proof state')
                values = tuple(BIG if key[0] >> i & 1 else 0 for i in range(self.width))
                tests = []
                try:
                    word = compile_word(self.program, values, 0, None if key[1] == -1 else key[1], key[2],
                                        choices=choices, tests_out=tests)
                except (AssertionError, IndexError, TypeError) as exc:
                    raise ValueError('invalid original BIG-word decisions') from exc
                if tuple(tests) != path:
                    raise ValueError('BIG-word form does not come from original PCs')
                witnessed.update((key, path[:i]) for i in range(len(path)))
                shared = word in self._words
                known = self._words.get(word)
                if known is not None:
                    word, proof, outputs = known
                    if has_proof and proof is None:
                        raise ValueError('inconsistent BIG-word proof states')
                else:
                    proof = prepare(word) if has_proof else None
                    if has_proof and proof is None:
                        raise ValueError('invalid BIG-word clock certificate')
                    outputs = tuple(certify(word.matrix, row, periods=(1,),
                                            max_bits=self.limits.coefficient_bits)
                                    for row in ident(self.width+1)[:self.width]) if proof is not None else ()
                    self._words[word] = (word, proof, outputs)
                stop = None if key[1] == -1 else key[1]
                new_orbit = (word, stop) not in self._orbit_ids
                self._orbit_ids[word, stop] = min(at, self._orbit_ids.get((word, stop), at))
                restored[at] = Record(word, _canonical_predicates(word, tests), proof, outputs, stop, at)
                record_bytes += record_cost(restored[at], not shared)+128*new_orbit
                if record_bytes+128*(len(raw_nodes)+len(data[1])) > self.limits.bytes:
                    raise ValueError('BIG-word snapshot exceeds cache budget')
        if len(seen_nodes) != len(raw_nodes) or len(seen_leaves) != len(raw_records):
            raise ValueError('unreachable BIG-word records')
        if any(path not in witnessed for path in node_paths.values()):
            raise ValueError('BIG-word OPEN form lacks an original-PC witness')
        for record in restored:
            record.orbit_ident = self._orbit_ids[record.word, record.stop]
        size = 128*(len(raw_nodes)+len(roots))+record_bytes
        if not self._reserve(len(raw_nodes)+len(roots), size):
            raise ValueError('BIG-word snapshot exceeds cache budget')
        canonical_forms = {form: form for record in restored for form, _ in record.predicates}
        self.roots = roots
        self.nodes = [[canonical_forms[tuple(form)], left, right] for form, left, right in raw_nodes]
        self.records = restored
        if data[0] == 2:
            from l0_orbits import merge_snapshots as merge_graphs
            merged, original_keys = {}, set()
            for orbit_ident, signs, graph_data in data[4]:
                if (type(orbit_ident) is not int or not 0 <= orbit_ident < len(restored) or
                        len(signs) != len(restored[orbit_ident].word.forms) or
                        any(type(v) is not int or v not in (-1, 0, 1) for v in signs) or
                        (orbit_ident, tuple(signs)) in original_keys):
                    raise ValueError('invalid BIG orbit signature')
                original_keys.add((orbit_ident, tuple(signs)))
                key = restored[orbit_ident].orbit_ident, tuple(signs)
                merged[key] = merge_graphs(merged[key], graph_data) if key in merged else graph_data
            for (orbit_ident, signs), graph_data in merged.items():
                graph = self.orbit(restored[orbit_ident], signs)
                if graph is None:
                    raise ValueError('BIG orbit snapshot exceeds cache budget')
                graph.restore(graph_data)


def abstract_pass(program, values, threshold, consumed=None):
    """One exact-support pass; None is BIG or a nonconsumed positive flag."""
    x = list(values)
    for sources, guards, targets in program:
        if guards and (x[guards[0]] == 0 or len(guards) == 2 and x[guards[1]] == 0):
            continue
        a = sources[0]
        q = x[a]
        if len(sources) == 2:
            b = sources[1]
            other = x[b]
            if q is BIG:
                if other is BIG:
                    raise AssertionError('two BIG delta banks violate total-flow bound')
                q = other
                if not q:
                    continue
                x[b] = 0
            elif other is BIG:
                if not q:
                    continue
                x[a] = 0
            elif other < q:
                q = other
                if not q:
                    continue
                x[b] = 0
                x[a] -= q
            else:
                if not q:
                    continue
                x[a] = 0
                x[b] = other-q
        else:
            if q == 0:
                continue
            x[a] = 0
        for target in targets:
            if x[target] is BIG or q is BIG:
                x[target] = BIG
            else:
                value = x[target]+q
                if consumed is not None and target not in consumed:
                    x[target] = BIG if value else 0
                else:
                    x[target] = BIG if value > threshold else value
    return tuple(x)


def observed_phase(program, values, threshold, phases):
    """Order candidate lengths; this trace is never a jump certificate."""
    if not phases:
        return None
    x, history = list(values), []
    for step in range(1, 2*max(phases)+1):
        policy = 0
        for sources, guards, targets in program:
            decision = 1 if guards and x[guards[0]] == 0 else (
                2 if len(guards) == 2 and x[guards[1]] == 0 else 0)
            policy <<= 3
            if decision:
                policy |= decision
                continue
            a = sources[0]
            q = x[a]
            right = False
            if len(sources) == 2:
                b = sources[1]
                other = x[b]
                if q is BIG and other is BIG:
                    return None
                right = q is BIG or other is not BIG and other < q
                if right:
                    q = other
                if q:
                    if x[a] is not BIG:
                        x[a] -= q
                    if x[b] is not BIG:
                        x[b] -= q
            elif q != 0:
                x[a] = 0
            policy |= 3+right
            if q != 0:
                for target in targets:
                    value = x[target]
                    x[target] = (BIG if value is BIG or q is BIG or value+q > threshold
                                 else value+q)
        history.append(policy)
        phase = step//2
        if step == 2*phase and phase in phases and history[:phase] == history[phase:]:
            return phase
    return None


