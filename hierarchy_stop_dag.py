"""Bound the last effective root pass of a validated hierarchical word."""


def _mask(variables):
    mask = 0
    for variable in variables:
        mask |= 1 << variable
    return mask


def _root_atoms(events):
    atoms, stack = [], []
    consumed = produced = 0
    for tag, row in events:
        if tag == 1:
            stack.append((row, consumed, produced))
            consumed = produced = 0
            continue
        if tag == 2:
            (sources, guards, targets), parent_consumed, parent_produced = stack.pop()
            timer = 1 << sources[0]
            guard = _mask(guards)
            gates = timer | guard
            # A completed call exhausts its timer or leaves its guard at zero.
            resets = timer | (guard & consumed)
            outputs = _mask(targets) | produced
            sources = timer | consumed
            consumed = parent_consumed
            produced = parent_produced
        else:
            source, guard, targets = row
            sources = resets = _mask(source)
            gates = resets | _mask(guard)
            outputs = _mask(targets)
        if stack:
            consumed |= sources
            produced |= outputs
        else:
            atoms.append((gates, resets, outputs))
    return atoms


def _dependencies(atoms):
    writers = {}
    for index, (_, _, outputs) in enumerate(atoms):
        bit = 1 << index
        while outputs:
            variable = outputs & -outputs
            writers[variable] = writers.get(variable, 0) | bit
            outputs ^= variable
    arrival, recharge = [], []
    for index, (gates, resets, _) in enumerate(atoms):
        arriving = reloaded = 0
        while gates:
            variable = gates & -gates
            sources = writers.get(variable, 0)
            arriving |= sources
            if variable & resets:
                reloaded |= sources
            gates ^= variable
        own = ~(1 << index)
        arrival.append(arriving & own)
        recharge.append(reloaded & own)
    return arrival, recharge


def _schedule(dependencies, count_actions):
    last = [1] * len(dependencies)
    placed = result = 0
    ready = range(len(dependencies))
    while ready:
        waiting = []
        before = placed
        for i in ready:
            sources = dependencies[i]
            if sources & ~placed:
                waiting.append(i)
                continue
            bound = 1
            while sources:
                low = sources & -sources
                j = low.bit_length() - 1
                # A later producer cannot reactivate this atom in the same pass.
                bound = bound + last[j] if count_actions else max(bound, last[j] + (j > i))
                sources ^= low
            result = result + bound if count_actions else max(result, bound)
            if result > 4096:
                return None
            last[i] = bound
            placed |= 1 << i
        if before == placed:
            return None
        ready = waiting
    return result


def activation_bound(events):
    """Return a proven stability horizon or None within the structural profile."""
    atoms = _root_atoms(events)
    if len(atoms) > 64:
        return None
    arrival, recharge = _dependencies(atoms)
    for i, sources in enumerate(recharge):
        sources &= (1 << i) - 1
        while sources:
            low = sources & -sources
            if recharge[low.bit_length() - 1] >> i & 1:
                return None
            sources ^= low
    bound = _schedule(arrival, False)
    # In the recharge DAG the bound counts actions. A pass without actions
    # fixes the complete word, so the same bound limits its effective passes.
    return _schedule(recharge, True) if bound is None and arrival != recharge else bound
