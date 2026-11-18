"""First-zero readers reuse long resident support cycles without a partial proof."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool
from d0_journal import Journal
from pid import encode
from test_d0_guarded import L0D0, canonical_cycle, literal, mask_of, orbit, remap
from test_d0_sqlite import Native


def fixture(holes=((0,),)*3, *, lengths=(7, 11, 13), wide=False):
    readers, guard, scratch = 3, 3, 4
    rows = [((i,), (), ()) for i in range(readers)]
    values = [1]*(scratch+1+sum(lengths))
    values[scratch] = 0
    start = scratch+1
    for ring, (length, empty) in enumerate(zip(lengths, holes)):
        for position in empty:
            values[start+position] = 0
        rows.append(((start,), (guard,), (scratch,)))
        for i in range(1, length):
            targets = (start+i-1, i-1) if i <= readers else (start+i-1,)
            if not ring and i == readers+1:
                targets += (0,)  # This observer never receives all zeroes.
            rows.append(((start+i,), (), targets))
        rows.append(((scratch,), (), (start+length-1,)))
        start += length
    if wide:
        # The extra coordinates share a scratch and stay positive on the
        # cycle, without changing the observer dates.
        bridge = start
        values.append(0)
        rows.extend((((guard,), (), (bridge,)), ((bridge,), (), (guard,))))
        for target in range(bridge+1, 65):
            rows.extend((((target,), (guard,), (bridge,)), ((bridge,), (), (target,))))
            values.append(1)
    pid, labels = encode(rows, limits=L0D0)
    return pid, remap(values, labels), tuple(labels[i] for i in range(readers))


def prepare(pool, *, holes=None):
    pid, values, readers = fixture() if holes is None else fixture(holes)
    prepared = pool.cook(pid, limits=L0D0)
    states, prefix = orbit(prepared.flow.program, mask_of(values))
    return prepared, values, readers, states[prefix:]


def state_for(mask, width):
    return tuple(int(bool(mask & (1 << i))) for i in range(width))


def first_zero(states, phase, variable):
    return next((i for i in range(len(states))
                 if not (states[(phase+i) % len(states)] & (1 << variable))), None)


def bounded_queries(date):
    if date is None:
        return ((0, 'UP_TO', 0), (1 << 96, 'NEVER', 0))
    if date == 0:
        return ((0, 'FOUND', 0), (1 << 96, 'FOUND', 0))
    return ((date-1, 'UP_TO', date-1), (date, 'FOUND', date),
            (date+1, 'FOUND', date), (1 << 96, 'FOUND', date))


class ResidentCycleZeroTests(unittest.TestCase):
    def test_multiple_readers_and_phases(self):
        pool = Pool()
        prepared, values, readers, cycle = prepare(pool)
        support = prepared.flow
        self.assertEqual(len(cycle), 1001)
        prepared.trajectory(mask_of(values))
        for variable in readers:
            for phase in range(0, len(cycle), 3):
                self.assertEqual(prepared.first_zero(cycle[phase], variable),
                                 first_zero(cycle, phase, variable), (phase, variable))
        self.assertEqual(len(support._cycle_zeros.rows), 3)
        self.assertLessEqual(pool._cycle_zero_bytes, 32 << 10)
        self.assertIsNone(prepared.first_zero(cycle[-3], readers[0]))

    def test_short_date_and_budget_decline_keep_normal_proof(self):
        pool = Pool()
        prepared, values, readers, cycle = prepare(pool)
        support = prepared.flow
        prepared.trajectory(mask_of(values))
        stop = readers[1]
        zero = next(i for i, mask in enumerate(cycle) if not mask & (1 << stop))
        early = cycle[zero-1]
        self.assertEqual(prepared.first_zero(early, stop), 1)
        self.assertEqual(support.zeros[early, stop], 1)
        self.assertIsNone(support._cycle_zeros)
        pool._cycle_zero_bytes = 32 << 10
        never = readers[0]
        self.assertIsNone(prepared.first_zero(cycle[0], never))
        self.assertIn((cycle[0], never), support.zeros)
        self.assertIsNone(support._cycle_zeros)

    def test_alternating_wide_cycles_and_transient_prefix(self):
        holes = ((3, 4, 6), (5, 6, 8), (7, 9, 11))
        pid, entry, readers = fixture(holes, wide=True)
        other_pid, other_entry, _ = fixture(wide=True)
        self.assertEqual(pid, other_pid)
        pool = Pool()
        prepared = pool.cook(pid, limits=L0D0)
        analysis = pool.analyze(pid, limits=L0D0)
        self.assertIs(analysis.parts[0].word.prepare().support, prepared.support)
        program = prepared.flow.program
        starts = tuple(map(mask_of, (entry, other_entry)))
        cycles = [canonical_cycle(*orbit(program, mask))[0] for mask in starts]
        self.assertEqual([len(cycle) for cycle in cycles], [1001, 1001])
        self.assertTrue(set(cycles[0]).isdisjoint(cycles[1]))
        self.assertGreater(min(mask.bit_length() for cycle in cycles for mask in cycle), 64)
        # The literal support has zeros at and around limb boundaries.
        self.assertEqual(first_zero(cycles[0], 31, readers[2]), 1)
        self.assertEqual(first_zero(cycles[0], 63, readers[1]), 0)

        def query(cycle, phase, variable):
            return cycle[phase], variable, first_zero(cycle, phase, variable)

        # Prime both rows for each observer far from a zero, then reuse them
        # in varying order, including reads that wrap to the next period.
        queries = []
        for variable in readers:
            for cycle in cycles:
                for phase in range(len(cycle)):
                    probe = query(cycle, phase, variable)
                    if probe[2] is None or probe[2] > 64:
                        queries.append(probe)
                        break
        queries += [query(cycle, phase, variable) for phase in (31, 32, 33, 62, 63, 64, 65, -1)
                    for variable in readers for cycle in cycles]
        # Changing an observer's initial positivity leaves the rings
        # untouched. The resulting transient must count its extra pass.
        variable = readers[1]
        prefix = cycles[0][63] | (1 << variable)
        states, split = orbit(program, prefix)
        self.assertEqual((split, states[1]), (1, cycles[0][64]))
        date = next(i for i, mask in enumerate(states) if not mask & (1 << variable))
        prefix_query = prefix, variable, date
        prefix_values = tuple(i+1 if prefix & (1 << i) else 0 for i in range(prepared.width))
        prefix_state = literal(program, prefix_values, date)
        for mask in (*starts, prefix):
            prepared.trajectory(mask)
        before = pool.stats()['successor_computations']
        for mask, variable, date in queries:
            self.assertEqual(prepared.first_zero(mask, variable), date)
        self.assertFalse(prepared.flow.zeros)
        for mask, variable, date in (*queries, prefix_query):
            values = state_for(mask, prepared.width)
            for horizon, status, step in bounded_queries(date):
                answer = analysis.first_zero_until(values, horizon, variable)
                self.assertEqual((answer.status, answer.steps), (status, step), (mask, variable, horizon))
        _, variable, date = prefix_query
        result = prepared.evaluate(prefix_values, 1 << 96, stop_variable=variable)
        self.assertEqual((result.values, result.steps, result.first_zero, result.terminated),
                         (prefix_state, date, date, True))
        self.assertEqual(pool.stats()['successor_computations'], before)

        with Native('--in-process') as native:
            handle = native.request(f'cook {pid} 0 0 - -')['id']
            identifier = native.request(f'analyze {pid} 0 0 - -')['id']
            for mask in (*starts, prefix):
                native.request(f'trajectory {handle} {mask}')
                native.request(f'maskl0 {identifier} {mask} {1 << 96}')
            before = native.request('stats')['successor_computations']
            for mask, variable, date in (*queries, prefix_query):
                self.assertEqual(native.request(f'firstzero {handle} {mask} {variable}')['step'], date)
                values = state_for(mask, prepared.width)
                payload = ' '.join(map(str, (len(values), *values)))
                for horizon, status, step in bounded_queries(date):
                    answer = native.request(f'firstzerountil {identifier} {horizon} {variable} {payload}')
                    self.assertEqual(answer, {'status': status, 'steps': step}, (mask, variable, horizon))
            _, variable, date = prefix_query
            payload = ' '.join(map(str, (len(prefix_values), *prefix_values)))
            result = native.request(f'evaluate {handle} {1 << 96} {variable} {payload}')
            self.assertEqual(result, {'values': list(prefix_state), 'steps': date, 'first_zero': date,
                                      'terminated': True})
            self.assertEqual(native.request('stats')['successor_computations'], before)

    def test_long_cycle_scans_empty_words_after_reopen(self):
        pid, entry, readers = fixture(((0,), (0,), (0, 11, 12)), lengths=(17, 19, 23))
        pool = Pool()
        prepared = pool.cook(pid, limits=L0D0)
        program = prepared.flow.program
        initial = mask_of(entry)
        cycle, _ = canonical_cycle(*orbit(program, initial))
        stop = readers[1]
        self.assertEqual(len(cycle), 7429)
        zeros = tuple(phase for phase, mask in enumerate(cycle) if not mask & (1 << stop))
        self.assertEqual(zeros, (3551, 7104, 7427))
        # Prime the row before testing interior phases beyond word 63 and a wrap.
        phases = (0, 4095, 4096, 4097, 7103, 7104, 7105, 7426, 7427, 7428)
        queries = [(cycle[phase], first_zero(cycle, phase, stop)) for phase in phases]
        prepared.trajectory(initial)
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix='phase-zero-', dir=build) as directory:
            path = Path(directory)/'long-cycle.sqlite'
            pool.save(path)
            with Native('--in-process') as native:
                native.request(f'loadselectedlearned 1 {pid} 0 0 - - {path}')
                handle = native.request(f'cook {pid} 0 0 - -')['id']
                before = native.request('stats')['successor_computations']
                for mask, date in queries:
                    self.assertEqual(native.request(f'firstzero {handle} {mask} {stop}')['step'], date)
                mask, date = queries[phases.index(7426)]
                values = state_for(mask, prepared.width)
                payload = ' '.join(map(str, (len(values), *values)))
                result = native.request(f'evaluate {handle} {1 << 96} {stop} {payload}')
                self.assertEqual(result, {'values': list(literal(program, values, date)),
                                          'steps': date, 'first_zero': date, 'terminated': True})
                self.assertEqual(native.request('stats')['successor_computations'], before)

    def test_python_gmp_python_full_and_selected_reuse_resident_cycles(self):
        pool = Pool()
        prepared, _, readers, cycle = prepare(pool, holes=((0,), (0,), (0, 5)))
        pid = prepared.pid
        support = prepared.flow
        # A cold query learns a closed legacy chain. The other readers only
        # use derived facts once the cycle already exists.
        observed = readers[1]
        self.assertEqual(prepared.first_zero(cycle[0], observed), first_zero(cycle, 0, observed))
        before = support.zeros.copy()
        self.assertTrue(before)
        start = next(i for i in range(len(cycle)) if first_zero(cycle, i, readers[2]) == 99)
        stop = readers[2]
        self.assertEqual(sum(not (mask & (1 << stop)) for mask in cycle), 2)
        mask = cycle[start]
        journal = pool._journal = Journal(True)
        self.assertEqual(prepared.first_zero(mask, stop), 99)
        self.assertGreater(journal.retained, 0)
        self.assertFalse(journal)
        pool._journal = None
        self.assertEqual(support.zeros, before)
        values = state_for(mask, prepared.width)
        expected = literal(prepared.flow.program, values, 99)
        analysis = pool.analyze(pid, limits=L0D0)
        self.assertIs(analysis.parts[0].word.prepare().support, support)
        build = Path(__file__).resolve().parents[1]/'build'
        build.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix='phase-zero-', dir=build) as directory:
            for selected in (False, True):
                with self.subTest(selected=selected):
                    path = Path(directory)/f'guarded-{selected}.sqlite'
                    request = f'loadselectedlearned 1 {pid} 0 0 - -' if selected else 'load'
                    pool.save(path)
                    with Native('--in-process') as native:
                        native.request(f'{request} {path}')
                        handle = native.request(f'cook {pid} 0 0 - -')['id']
                        identifier = native.request(f'analyze {pid} 0 0 - -')['id']
                        operations = native.request('stats')['successor_computations']
                        self.assertIsNone(native.request(f'firstzero {handle} {mask} {readers[0]}')['step'])
                        self.assertEqual(native.request(f'firstzero {handle} {mask} {stop}')['step'], 99)
                        tail = ' '.join(map(str, (len(values), *values)))
                        for horizon, status, step in bounded_queries(99):
                            bounded = native.request(f'firstzerountil {identifier} {horizon} {stop} {tail}')
                            self.assertEqual(bounded, {'status': status, 'steps': step})
                        exact = native.request(f'evaluate {handle} 100 {stop} {tail}')
                        self.assertEqual((tuple(exact['values']), exact['steps'], exact['first_zero'],
                                          exact['terminated']), (expected, 99, 99, True))
                        self.assertEqual(native.request('stats')['successor_computations'], operations)
                        native.request(f'save {path}')
                    programs = [(pid, L0D0)] if selected else None
                    reloaded = Pool().load(path, programs=programs)
                    restored = reloaded.cook(pid, limits=L0D0)
                    analysis = reloaded.analyze(pid, limits=L0D0)
                    operations = reloaded.stats()['successor_computations']
                    self.assertEqual(restored.flow.zeros, before)
                    self.assertEqual(restored.first_zero(mask, stop), 99)
                    for horizon, status, step in bounded_queries(99):
                        bounded = analysis.first_zero_until(values, horizon, stop)
                        self.assertEqual((bounded.status, bounded.steps), (status, step))
                    self.assertEqual(restored.evaluate(values, 100, stop_variable=stop).values, expected)
                    self.assertEqual(restored.flow.zeros, before)
                    self.assertEqual(reloaded.stats()['successor_computations'], operations)


if __name__ == '__main__':
    unittest.main()
