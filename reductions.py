"""Exact cut-zero removal and synchronized-pair quotients of flat words.

Certificates concern the original instruction cuts.  Numeric differences are
query data; only their three-way signs select durable, shared derived recipes.
"""
from bisect import bisect_left
from dataclasses import dataclass
from sys import getsizeof

from d0_small_power import _INTEGER_BITS


def inactive(program):
    """PCs inactive for every input, starting each pass with no zero facts."""
    zeros, dead = set(), []
    for pc, (sources, guards, targets) in enumerate(program):
        if zeros.intersection(sources) or zeros.intersection(guards):
            dead.append(pc)
            continue
        # This row may execute with a positive amount.  The only unconditional
        # new zero is the source of an unguarded ordinary instruction.
        zeros.difference_update(targets)
        if len(sources) == 1 and not guards:
            zeros.add(sources[0])
    return tuple(dead)


def inactive_entry(program, values):
    """Prove a fixed point when no original row can act at this entry."""
    for sources, guards, _ in program:
        if not values[sources[0]] or (len(sources) == 2 and not values[sources[1]]):
            continue
        if not guards or (values[guards[0]] and (len(guards) == 1 or values[guards[1]])):
            return False
    return True


def synchronized(program, width):
    """Disjoint consumed pairs with identical nonempty source/target incidence."""
    consumers, producers = [[] for _ in range(width)], [[] for _ in range(width)]
    for pc, (sources, _, targets) in enumerate(program):
        for v in sources:
            consumers[v].append(pc)
        for v in targets:
            producers[v].append(pc)
    groups, result = {}, []
    for v in range(width):
        if not consumers[v]:
            continue
        key = tuple(consumers[v]), tuple(producers[v])
        first = groups.get(key)
        if first is None:
            groups[key] = v
        else:
            # Arity two plus equal nonempty consumption signatures proves
            # that every consumption is precisely this pair.
            result.append((first, v))
    return tuple(sorted(result))


def numeric_supported(program):
    """The mode-independent finite-source certificate; guards are irrelevant."""
    if not any(len(row[0]) == 2 for row in program):
        return True
    from finite_delta import closure
    finite = frozenset(closure(program))
    bad = {v for pc, (_, _, targets) in enumerate(program) if pc not in finite for v in targets}
    return all(any(v not in bad for v in sources)
               for sources, _, _ in program if len(sources) == 2)


@dataclass(frozen=True, slots=True)
class Spec:
    dead: tuple
    pairs: tuple
    mapping: tuple | range
    width: int
    supported: bool


def spec(program, width):
    dead = inactive(program)
    blocked = frozenset(dead)
    live = tuple(row for pc, row in enumerate(program) if pc not in blocked)
    pairs = synchronized(live, width)
    if not dead and not pairs:
        return None
    if not pairs:
        return Spec(dead, pairs, range(width), width, numeric_supported(live))
    partner = {b: a for a, b in pairs}
    coordinates = tuple(v for v in range(width) if v not in partner)
    index = {v: i for i, v in enumerate(coordinates)}
    mapping = tuple(index[partner.get(v, v)] for v in range(width))
    projected = tuple(tuple(tuple(sorted({mapping[v] for v in role})) for role in row)
                      for row in live)
    return Spec(dead, pairs, mapping, len(coordinates), numeric_supported(projected))


class ReducedPlan:
    __slots__ = ('word', 'spec', 'modes', '_coordinates', '_partners', '_guarded', '_constant_mode')

    def __init__(self, word, certificate):
        self.word, self.spec, self.modes = word, certificate, {}
        pairs = certificate.pairs
        self._partners = dict(pairs)
        if not pairs:
            self._coordinates = certificate.mapping
            self._guarded, self._constant_mode = (), ()
            return
        seconds = {b for _, b in pairs}
        self._coordinates = tuple(v for v in range(word.width) if v not in seconds)
        dead = frozenset(certificate.dead)
        guards = {v for pc, (_, guard, _) in enumerate(word.program) if pc not in dead for v in guard}
        left = sum(1 << i for i, (a, _) in enumerate(pairs) if a in guards)
        right = sum(1 << i for i, (_, b) in enumerate(pairs) if b in guards)
        if 2*(left | right).bit_count() >= len(pairs):
            self._guarded = bytes((a in guards)+2*(b in guards) for a, b in pairs)
        else:
            self._guarded = left, right
        self._constant_mode = None if left or right else (0,)*len(pairs)

    def _mode_key(self, mode):
        if self._constant_mode is not None:
            return self._constant_mode
        guarded = self._guarded
        if type(guarded) is bytes:
            return tuple(sign if flags & (1 if sign > 0 else 2) else 0
                         for sign, flags in zip(mode, guarded))
        left, right = guarded
        canonical = [0]*len(mode)
        for i, sign in enumerate(mode):
            if sign and (left if sign > 0 else right) & (1 << i):
                canonical[i] = sign
        return tuple(canonical)

    def _mode(self, values):
        if self._constant_mode is not None:
            return self._constant_mode
        guarded, pairs = self._guarded, self.spec.pairs
        if type(guarded) is bytes:
            return tuple(1 if flags & 1 and values[a] > values[b]
                         else -1 if flags & 2 and values[a] < values[b] else 0
                         for (a, b), flags in zip(pairs, guarded))
        left, right = guarded
        observed = left | right
        mode = [0]*len(pairs)
        while observed:
            bit = observed & -observed
            i = bit.bit_length()-1
            a, b = pairs[i]
            if left & bit and values[a] > values[b]:
                mode[i] = 1
            elif right & bit and values[a] < values[b]:
                mode[i] = -1
            observed ^= bit
        return tuple(mode)

    def _rows(self, mode):
        positives = {a if sign > 0 else b for (a, b), sign in zip(self.spec.pairs, mode) if sign}
        dead, mapping = frozenset(self.spec.dead), self.spec.mapping
        return tuple((tuple(sorted({mapping[v] for v in sources})),
                      tuple(sorted({mapping[v] for v in guards if v not in positives})),
                      tuple(sorted({mapping[v] for v in targets})))
                     for pc, (sources, guards, targets) in enumerate(self.word.program) if pc not in dead)

    def _derived(self, mode):
        known = self.modes.get(mode)
        if known is not None:
            return known
        mode = self._mode_key(mode)
        known = self.modes.get(mode)
        if known is not None:
            return known
        known = self.modes[mode] = self._build(mode)
        _, mapping = known
        if (journal := self.word.pool._journal) is not None:
            journal.fact(13, self, 100, mode, 88+mode.__sizeof__()+mapping.__sizeof__())
        return known

    def _build(self, mode, *, recognize_return=False):
        from components import _split
        rows = self._rows(mode)
        mapping = tuple(sorted({v for row in rows for role in row for v in role}))
        if not rows:
            return None, ()
        positions = {v: i for i, v in enumerate(mapping)}
        projected = tuple(tuple(tuple(positions[v] for v in role) for role in row) for row in rows)
        if recognize_return:
            from finite_returns import recognition
            if recognition(projected, len(mapping)) is None:
                return None, ()
        recipe = _split(self.word.pool, tuple((0, row) for row in projected), len(mapping))
        if not recipe.complete:
            if recognize_return:
                return None, ()
            raise ValueError('invalid reduced certificate')
        return recipe, mapping

    def _project(self, values):
        if not self.spec.pairs:
            return values
        output = [values[v] for v in self._coordinates]
        for a, b in self.spec.pairs:
            output[self.spec.mapping[a]] = min(values[a], values[b])
        return tuple(output)

    def _apply(self, values, steps):
        if not steps:
            return values
        mode = self._mode(values)
        recipe, mapping = self._derived(mode)
        quotient = self._project(values)
        if recipe is not None:
            if len(mapping) == self.spec.width:
                quotient = recipe._apply_known(quotient, steps)
            else:
                result = recipe._apply_known(tuple(quotient[v] for v in mapping), steps)
                quotient = list(quotient)
                for v, value in zip(mapping, result):
                    quotient[v] = value
        if not self.spec.pairs:
            return tuple(quotient)
        output = [quotient[v] for v in self.spec.mapping]
        for a, b in self.spec.pairs:
            difference = values[a]-values[b]
            if difference > 0:
                output[a] += difference
            else:
                output[b] -= difference
        return tuple(output)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        target = self.spec.mapping[variable]
        representative = self._coordinates[target]
        partner = self._partners.get(variable) if representative == variable else representative
        if partner is not None and values[variable] > values[partner]:
            return None
        recipe, mapping = self._derived(self._mode(values))
        if recipe is None:
            return None
        position = target if len(mapping) == self.spec.width else bisect_left(mapping, target)
        if position == len(mapping) or mapping[position] != target:
            return None
        route = recipe._routes[position]
        if route is None:
            return None
        component, local = route
        part = recipe.parts[component]
        selected = (self._coordinates[mapping[v]] for v in part.local_to_global)
        partners = self._partners
        if part.family == 'D0':
            mask = 0
            for i, v in enumerate(selected):
                partner = partners.get(v)
                if values[v] and (partner is None or values[partner]):
                    mask |= 1 << i
            return part.prepare().first_zero(mask, local)
        quantities = tuple(min(values[v], values[partner]) if (partner := partners.get(v)) is not None
                           else values[v] for v in selected)
        return part.solver()._first_zero(quantities, local)


def get_plan(word):
    known = word.pool._reductions.get(word)
    if known is None:
        certificate = word._reduction
        if certificate is None or not certificate.supported:
            raise ValueError('word has no supported reduction')
        known = word.pool._reductions[word] = ReducedPlan(word, certificate)
        if (journal := word.pool._journal) is not None:
            journal.add(13, known, 192+32*len(certificate.pairs))
    return known


def learn_return_quotient(word):
    """Consider reductions once the original evaluator has done enough work."""
    pool = word.pool
    if word.width > 64 or len(word.program) > 256 or _INTEGER_BITS.get():
        return
    cache = getattr(pool, '_return_quotients', None)
    journal = pool._journal
    if cache is None:
        cache = pool._return_quotients = {}
        if journal is not None:
            journal.retained += getsizeof(cache)
    if word not in cache:
        certificate = spec(word.program, word.width)
        room = getsizeof(cache)
        plan = cache[word] = None if certificate is None else ReducedPlan(word, certificate)
        if journal is not None:
            from d0_journal import runtime_bytes
            journal.retained += getsizeof(cache)-room+runtime_bytes(plan, (word,))


def return_quotient(word):
    """The accelerator is local to RAM; the original word stays pending."""
    cache = getattr(word.pool, '_return_quotients', None)
    return None if cache is None or _INTEGER_BITS.get() else cache.get(word)


def recognize_mode(plan, values):
    journal = plan.word.pool._journal
    mode = plan._mode(values)
    derived = plan.modes.get(mode)
    if derived is None:
        if len(plan.modes) >= 8:
            return None
        room = getsizeof(plan.modes)
        derived = plan.modes[mode] = plan._build(mode, recognize_return=True)
        if journal is not None:
            journal.retained += (getsizeof(plan.modes)-room+getsizeof(mode)
                                 +getsizeof(derived)+getsizeof(derived[1]))
    if derived[0] is not None:
        return plan


def restore_plan(word, dead, pairs, records, recipes):
    """Validate source-derived facts and links before restoring learned modes."""
    plan = get_plan(word)
    if dead != plan.spec.dead or pairs != plan.spec.pairs:
        raise ValueError('invalid reduction certificate')
    for mode, record in records.items():
        if (not isinstance(mode, tuple) or len(mode) != len(pairs) or
                any(type(v) is not int or v not in (-1, 0, 1) for v in mode) or
                not isinstance(record, tuple) or len(record) != 3 or record[0] != 1):
            raise ValueError('invalid reduction mode')
        _, rid, mapping = record
        rows = plan._rows(mode)
        expected_mapping = tuple(sorted({v for row in rows for role in row for v in role}))
        if mapping != expected_mapping or (rid is None) != (not rows):
            raise ValueError('invalid reduced coordinate map')
        recipe = None if rid is None else recipes[rid]
        if recipe is not None:
            if recipe.width != len(mapping) or not recipe.complete:
                raise ValueError('invalid reduced recipe')
            # Reassemble each original derived row through the saved parts.
            # Components may interleave, but their independent row orders must
            # remain exactly the projected original word's subsequences.
            owners = {mapping[p.local_to_global[v]]: i for i, p in enumerate(recipe.parts) for v in p.word.owned}
            expected = [[] for _ in recipe.parts]
            for row in rows:
                index = owners.get(row[0][0])
                if index is None:
                    raise ValueError('reduced recipe misses an instruction')
                expected[index].append(row)
            for part, wanted in zip(recipe.parts, expected):
                coords = tuple(mapping[v] for v in part.local_to_global)
                actual = tuple(tuple(tuple(sorted(coords[v] for v in role)) for role in row)
                               for row in part.word.program)
                if actual != tuple(wanted):
                    raise ValueError('reduced recipe contradicts original cuts')
        plan.modes[plan._mode_key(mode)] = recipe, mapping
    return plan
