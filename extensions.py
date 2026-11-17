"""Additional certified L0 plans, entered only after the old fast classifiers.

A prefix tail is equivalent only on its reached domain. Its original Word and
clock are always retained; no regional equivalence changes PID enumeration.
"""
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PrefixSpec:
    certificate: object
    recipe: object
    mapping: tuple


def classify(pool, program, width, finite=None):
    from coexistence import _recognize_word
    certificate = _recognize_word(program, width)
    if certificate is not None:
        tail = certificate.select(program)
        mapping = tuple(sorted({v for row in tail for role in row for v in role}))
        recipe = None
        if tail:
            from components import _split
            positions = {v: i for i, v in enumerate(mapping)}
            events = tuple((0, tuple(tuple(positions[v] for v in role) for role in row)) for row in tail)
            recipe = _split(pool, events, len(mapping))
        if recipe is None or recipe.complete:
            return 'prefix', PrefixSpec(certificate, recipe, mapping)
    from pair_phases import recognition
    certificate = recognition(program, width, finite)
    if certificate is not None:
        return 'pair', certificate
    from finite_returns import recognition
    certificate = recognition(program, width)
    return ('return', certificate) if certificate is not None else (None, None)


class PrefixPlan:
    __slots__ = ('word', 'spec')

    def __init__(self, word, certificate):
        self.word, self.spec = word, certificate

    def _apply(self, values, steps):
        from l0_generic import one_pass

        if not steps:
            return values
        state = list(values)
        for _ in range(min(steps, self.spec.certificate.steps)):
            if not one_pass(self.word.program, state):
                return tuple(state)
        remaining = steps-self.spec.certificate.steps
        if remaining <= 0 or self.spec.recipe is None:
            return tuple(state)
        applied = self.spec.recipe._apply_known(tuple(state[v] for v in self.spec.mapping), remaining)
        for v, value in zip(self.spec.mapping, applied):
            state[v] = value
        return tuple(state)

    def _first_zero(self, values, variable):
        if not values[variable]:
            return 0
        from l0_generic import one_pass

        state = list(values)
        for step in range(self.spec.certificate.steps):
            if not one_pass(self.word.program, state):
                return None
            if not state[variable]:
                return step+1
        if self.spec.recipe is None or variable not in self.spec.mapping:
            return None
        from components import Analysis
        first = Analysis(self.word.pool, self.spec.recipe)._first_zero(
            tuple(state[v] for v in self.spec.mapping), self.spec.mapping.index(variable))
        return None if first is None else self.spec.certificate.steps+first

    def snapshot(self):
        return self.spec.certificate.snapshot()


def get_plan(word):
    plans = getattr(word.pool, '_extension_plans', None)
    if plans is None:
        plans = word.pool._extension_plans = {}
    known = plans.get(word)
    if known is None:
        if word._strategy == 'prefix':
            known = PrefixPlan(word, word._reduction)
        elif word._strategy == 'pair':
            from pair_phases import Plan
            known = Plan(word, word._reduction)
        elif word._strategy == 'return':
            from finite_returns import Plan
            known = Plan(word, word._reduction, owner=word)
        else:
            raise ValueError('word has no extension certificate')
        plans[word] = known
        if (journal := word.pool._journal) is not None:
            from d0_journal import runtime_bytes

            journal.extension(word, 32+runtime_bytes(known, (word, word._reduction)))
    return known


def identity(plan, word_id, recipe_id):
    tag = {'prefix': 1, 'pair': 2, 'return': 3}[plan.word._strategy]
    if tag == 1:
        spec = plan.spec
        record = (1, spec.certificate.steps, spec.certificate.keep,
                  None if spec.recipe is None else recipe_id(spec.recipe), spec.mapping)
    else:
        record = plan.snapshot()
    return 1, word_id(plan.word), tag, record


def restore_identity(word, tag, record, recipes):
    expected = {'prefix': 1, 'pair': 2, 'return': 3}.get(word._strategy)
    if expected != tag:
        raise ValueError('extension family differs from its source certificate')
    plan = get_plan(word)
    if tag == 1:
        if not isinstance(record, tuple) or len(record) != 5 or record[0] != 1:
            raise ValueError('invalid reached-tail descriptor')
        _, steps, keep, rid, mapping = record
        spec = plan.spec
        if (steps != spec.certificate.steps or keep != spec.certificate.keep or mapping != spec.mapping or
                (rid is None) != (spec.recipe is None)):
            raise ValueError('reached-tail certificate differs from source')
        if rid is not None and (rid not in recipes or recipes[rid] is not spec.recipe):
            raise ValueError('reached-tail recipe differs from original cuts')
    elif record != plan.snapshot():
        raise ValueError('extension certificate differs from its source')
    return plan


def pair_records(plan, operator_id):
    for (mode, active), phase in plan.phases.items():
        for mask, edge in phase.edges.items():
            yield 110, (mode, active, mask), (edge.next, edge.barrier, operator_id(edge.op))
        for states, operator in phase.blocks.items():
            if isinstance(states, int):
                continue  # An empty shadow has no persistent pair block.
            yield 111, (mode, active, tuple(states)), operator_id(operator)


def restore_pair_records(plan, records, operators):
    from pair_phases import Phase
    for slot in (110, 111):
        for key, value in records.get(slot, {}).items():
            if not isinstance(key, tuple) or len(key) != 3:
                raise ValueError('invalid pair phase key')
            mode, active, at = key
            if (not isinstance(mode, tuple) or len(mode) != len(plan.spec.pairs) or
                    any(type(s) is not int or s not in (-1, 0, 1) for s in mode) or
                    type(active) is not int or active < 0 or active.bit_length() > len(plan.spec.resources)):
                raise ValueError('invalid pair mode')
            phase = plan.phases.get((mode, active))
            if phase is None:
                phase = plan.phases[mode, active] = Phase(plan, mode, active)
            if slot == 110:
                if (type(at) is not int or at < 0 or at.bit_length() > plan.word.width or
                        not isinstance(value, tuple) or len(value) != 3):
                    raise ValueError('invalid pair edge')
                following, barrier, oid = value
                if oid not in operators:
                    raise ValueError('missing pair operator')
                expected = phase._edge(at)
                if expected.next != following or expected.barrier != barrier or expected.op is not operators[oid]:
                    raise ValueError('pair edge differs from original PC operations')
            else:
                if (not isinstance(at, tuple) or not at or
                        any(type(mask) is not int or mask < 0 or mask.bit_length() > plan.word.width for mask in at) or
                        value not in operators):
                    raise ValueError('invalid pair block')
                # Check each block in exactly the order recorded by its masks.
                for a, b in zip(at, at[1:]):
                    edge = phase.edges.get(a)
                    if edge is None or edge.barrier is not None or edge.next != b:
                        raise ValueError('disconnected pair block')
                if phase._block(0, at) is not operators[value]:
                    raise ValueError('pair block differs from exact composition')
