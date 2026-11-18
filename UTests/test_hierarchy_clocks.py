"""Regression tests for rearmed calls and autonomous child clocks."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from dataclasses import dataclass
from tempfile import TemporaryFile
import json
import subprocess
import sys
import unittest

from d0 import Pool
from native_test_paths import BUILD, native_executable, test_subprocess_env
from lifetime import WorkerIOTimeout, ipc_deadline, reap_worker
from pid import Call, decode
from test_d0_sqlite import HERE, Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def move(source, target):
    return (source,), (), (target,)


def rearmed():
    # Each child debits one unit of the same fuel and restores its unit.
    debit = (((4, 5), (), (6, 7)), move(6, 5))
    return (Call(move(0, 1), debit), move(1, 0), move(7, 8),
            Call(move(2, 3), debit), move(3, 2))


SWAP = (move(5, 6), move(7, 5), move(6, 7))
ROTATE = (move(5, 6), move(7, 5), move(8, 7), move(6, 8))


def recharge(guard=None, *, counter=True, payload=SWAP):
    header = (2,), () if guard is None else (guard,), (4,) if counter else ()
    return (((0, 1), (), (2, 3)), Call(header, payload), move(3, 1))


def rearm(timer, counter, payload, guard=None):
    return (Call(((timer,), () if guard is None else (guard,), (counter,)), payload),
            move(counter, timer))


def second_recharge(guard=None, payload=SWAP):
    return (((9, 10), (), (11, 12)),
            Call(((11,), () if guard is None else (guard,), (13,)), payload), move(12, 10))


def small_cases():
    yield rearmed(), (
        (1, 0, 1, 0, 7, 1, 0, 0, 9),  # two pairs and a shared emission
        (2, 0, 1, 0, 9, 1, 0, 0, 9),  # first timer not one
        (1, 3, 1, 0, 9, 1, 0, 0, 9),  # restore collects existing credit
        (0, 0, 1, 0, 7, 1, 0, 0, 9),  # first child initially inactive
    )
    pairs = rearmed()
    yield (pairs[0], ((1,), (7,), (0,)), *pairs[2:]), ((1, 0, 1, 0, 0, 1, 0, 0, 9),)
    yield (*pairs, move(8, 1)), ((1, 0, 1, 0, 9, 1, 0, 0, 9),)
    # B, U, T, S, C, payload A, payload scratch, payload B, readonly guard.
    inputs = (
        (7, 2, 0, 0, 4, 9, 0, 0, 1),  # regular loads and partial cap
        (6, 2, 1, 0, 4, 9, 0, 0, 1),  # exact cap and delayed unit guard
        (9, 2, 3, 1, 4, 9, 0, 8, 1),  # initial credit and changed quantum
        (3, 0, 2, 2, 4, 9, 0, 0, 1),  # quantum starts after first restore
        (0, 0, 2, 2, 4, 9, 0, 0, 0),  # no budget, initial timer and scratch
        (9, 0, 2, 0, 4, 9, 0, 0, 0),  # zero quantum
        (3, 2, 2, 0, 4, 0, 0, 8, 0),  # internal or readonly guard inactive
    )
    for guard in (None, 0, 1, 3, 5, 8):
        yield recharge(guard), inputs
    yield recharge(counter=False), inputs[:3]
    yield recharge(payload=ROTATE), ((7, 2, 0, 0, 4, 9, 0, 0, 8),)
    yield recharge(payload=SWAP+(((0,), (), ()),)), inputs[:3]
    yield rearm(0, 1, ROTATE), (
        (2, 0, 0, 0, 0, 9, 0, 0, 0),
        (0, 3, 0, 0, 0, 9, 2, 5, 3),
        (5, 2, 0, 0, 0, 9, 0, 0, 0),
    )
    debit = (((4, 5), (), (6, 7)), move(6, 5))
    yield rearm(0, 1, debit)+rearm(2, 3, debit), (
        (1, 0, 1, 0, 11, 1, 0, 0),
        (2, 0, 3, 0, 23, 1, 0, 0),
        (1, 0, 1, 0, 7, 1, 0, 1),
    )  # Alternate the flattened unit and shared-clock recipes of one word.
    yield rearm(0, 1, SWAP)+rearm(2, 3, SWAP, 5), (
        (2, 0, 4, 0, 0, 9, 0, 0),
        (3, 2, 0, 4, 0, 9, 0, 0),
    )  # The second call observes a consumed guard; use the exact fallback.
    body = SWAP+(((8,), (), (14, 15)), move(15, 8))
    yield rearm(0, 1, body)+rearm(2, 3, body, 14), (
        (3, 0, 5, 1, 0, 9, 0, 2, 4, 0, 0, 0, 0, 0, 0, 0),
        (3, 0, 5, 1, 0, 9, 0, 2, 4, 0, 0, 0, 0, 0, 1, 0),
    )
    paired = ((7, 2, 2, 1, 4, 9, 0, 2, 3, 3, 2, 1, 2, 4),
              (7, 0, 2, 0, 4, 9, 0, 2, 3, 7, 2, 0, 0, 4),
              (2, 2, 2, 0, 4, 9, 0, 2, 3, 5, 1, 0, 0, 4))
    for first, second in ((None, None), (0, 10), (1, 9), (3, 12), (8, 8), (9, None)):
        yield recharge(first)+second_recharge(second), paired
    yield recharge()+rearm(11, 13, SWAP), paired
    yield rearm(0, 1, SWAP)+(move(5, 9),), (
        (3, 0, 0, 0, 0, 5, 0, 7, 0, 0),
        (0, 3, 0, 0, 0, 5, 0, 7, 0, 0),
        (3, 2, 0, 0, 0, 5, 4, 7, 0, 0),
    )


@dataclass(frozen=True)
class Query:
    horizon: int
    stop: int | None
    values: tuple | None = None
    date: int | None = None


def large_cases():
    n = (1 << 128) + 11
    huge = 1 << 192
    yield 'rearmed_order', rearmed(), (1, 0, 1, 0, 2*n, 1, 0, 0, 7), (
        Query(n-1, 4),
        Query(n, 4, date=n),
        Query(huge, 4, (1, 0, 1, 0, 0, 1, 0, 1, 6+2*n), n),
        Query(huge, None, (1, 0, 1, 0, 0, 1, 0, 0, 7+2*n)),
        Query(huge, 0),  # the restored timer is positive at every root boundary
        Query(huge, 1, date=0),
    )
    yield 'partial_cap', recharge(), (2*n+1, 2, 0, 0, 9, 13, 0, 0), (
        Query(n, 5),
        Query(n+1, 5, date=n+1),
        Query(huge, 5, (0, 2, 0, 0, 10+2*n, 0, 0, 13), n+1),
        Query(huge, 0, date=n+1),
    )
    yield 'even_cap', recharge(), (2*n, 2, 0, 0, 9, 13, 0, 0), (
        Query(huge, 5),  # odd child zeros remain invisible, including at the cap
        Query(huge, None, (0, 2, 0, 0, 9+2*n, 13, 0, 0)),
    )
    yield 'initial_credit_and_scratch', recharge(), (4*n+3, 2, 2, 2, 9, 13, 0, 0), (
        Query(huge, 2, (4*n+1, 4, 0, 0, 13, 13, 0, 0), 1),
        Query(huge, 3, date=1),
        Query(huge, 1),  # U is zero after loading but restored before sampling
        Query(n+1, 5),
        Query(huge, 5, (0, 4, 0, 0, 14+4*n, 0, 0, 13), n+2),
    )
    yield 'budget_guard_skips_final_credit', recharge(0), (2*n+1, 2, 2, 0, 9, 13, 0, 0), (
        Query(huge, 0, (0, 2, 1, 0, 11+2*n, 13, 0, 0), n+1),
        Query(huge, 5),
    )
    yield 'unit_guard_fires_after_exact_cap', recharge(1), (2*n, 2, 1, 0, 9, 13, 0, 0), (
        Query(n, 2),
        Query(huge, 2, (0, 2, 0, 0, 10+2*n, 0, 0, 13), n+1),
        Query(huge, 5, date=n+1),
    )
    yield 'scratch_guard_enables_first_credit', recharge(3), (0, 0, 2*n+1, 2, 9, 13, 0, 0), (
        Query(huge, 2, (0, 2, 0, 0, 10+2*n, 0, 0, 13), 1),
        Query(huge, 3, date=1),
    )
    yield 'internal_guard_ends_after_one_child_pass', recharge(5), (2*n+1, 2, 2, 0, 9, 13, 0, 0), (
        Query(huge, 5, (2*n-1, 2, 3, 0, 10, 0, 0, 13), 1),
        Query(huge, 2),
        Query(huge, 0, (0, 2, 2*n+2, 0, 10, 0, 0, 13), n+1),
    )
    blocked = (2*n+1, 2, 2, 0, 9, 13, 0, 0, 0)
    yield 'readonly_guard_blocks_payload', recharge(8), blocked, (
        Query(huge, None, (0, 2, 2*n+3, 0, 9, 13, 0, 0, 0)),
        Query(huge, 2),
    )
    inner = recharge()
    nested = (Call(((8,), (9,), (10,)), inner),)
    initial = (2*n+1, 2, 2, 0, 9, 13, 0, 0, huge, 0, 7)
    yield 'initially_blocked_nested_call', nested, initial, (Query(huge, None, initial),)
    growth = (((8,), (), (9, 10)), move(9, 8), move(10, 8))
    yield 'sampled_date_without_exponential_state', recharge(payload=SWAP+growth), (
        2*n+1, 2, 0, 0, 9, 13, 0, 0, 1, 0, 0,
    ), (Query(n, 5), Query(huge, 5, date=n+1))
    yield 'first_sample_after_unsampled_zero', recharge(payload=ROTATE), (
        4*n+1, 1, 1, 3, 9, 13, 0, 0, 7,
    ), (
        Query(2, 5),
        Query(huge, 5, (4*n-8, 4, 0, 0, 19, 0, 0, 7, 13), 3),
    )
    prefix = (((5,), (), ()), move(6, 5), ((7,), (), (8, 6)), move(8, 7))
    yield 'transient_zero_between_samples', recharge(payload=prefix), (
        2*n+1, 2, 0, 0, 9, 13, 0, 1, 0,
    ), (
        Query(huge, 5),
        Query(huge, None, (0, 2, 0, 0, 10+2*n, 1, 1, 1, 0)),
    )
    nested_input = (6*n+1, 2, 0, 0, 5, 13, 0, 0, 3*n+1, 3, 0, 0, 9)
    nested = (((8, 9), (), (10, 11)), Call(move(10, 12), recharge()), move(11, 9))
    nested_output = (0, 2, 0, 0, 6*n+6, 0, 0, 13, 0, 3, 0, 0, 3*n+10)
    yield 'nested_clock_with_odd_final_sample', nested, nested_input, (
        Query(n, 5),
        Query(huge, 5, nested_output, n+1),
        Query(huge, None, nested_output),
    )
    guarded = (nested[0], Call(move(10, 12), recharge(0)), nested[2])
    guarded_output = (0, 2, 1, 0, 6*n+5, 13, 0, 0, 0, 3, 0, 0, 3*n+10)
    yield 'nested_inner_budget_guard', guarded, nested_input, (
        Query(huge, 5),
        Query(huge, 0, guarded_output, n+1),
        Query(huge, None, guarded_output),
    )
    guarded_payload = (nested[0], Call(move(10, 12), recharge(5)), nested[2])
    first_root = (6*n-5, 2, 5, 0, 6, 0, 0, 13, 3*n-2, 3, 0, 0, 12)
    final_root = (0, 2, 6*n, 0, 6, 0, 0, 13, 0, 3, 0, 0, 3*n+10)
    yield 'nested_inner_payload_guard', guarded_payload, nested_input, (
        Query(0, 5),
        Query(huge, 5, first_root, 1),
        Query(huge, None, final_root),
    )
    yield 'fixed_big_stride', rearm(0, 1, SWAP), (2*n, 0, 0, 0, 0, 13, 0, 0), (
        Query(huge, None, (2*n, 0, 0, 0, 0, 13, 0, 0)),
        Query(huge, 5),  # Child zeros on odd ticks are never sampled.
    )
    yield 'fixed_initial_counter_credit', rearm(0, 1, ROTATE), (0, 3*n+1, 0, 0, 0, 13, 0, 0, 0), (
        Query(1, 5),
        Query(huge, 5, (3*n+1, 0, 0, 0, 0, 0, 0, 0, 13), 2),
        Query(huge, 1, (3*n+1, 0, 0, 0, 0, 13, 0, 0, 0), 1),
    )
    debit = (((4, 5), (), (6, 7)), move(6, 5))
    yield 'shared_unit_delta_uses_ordered_root_boundaries', rearm(0, 1, debit)+rearm(2, 3, debit), (
        1, 0, 1, 0, 2*n+1, 1, 0, 0,
    ), (Query(n, 4), Query(huge, 4, date=n+1), Query(huge, 4, (1, 0, 1, 0, 0, 1, 0, 2*n+1), n+1))
    initial = (n+3, 1, 0, 0, 4, 13, 0, 0, 0, 2*n, 2, 0, 0, 7)
    at_stop = (2, 1, 0, 0, n+5, 0, 0, 0, 13, 0, 2, 0, 0, 7+2*n)
    final = (0, 1, 0, 0, n+7, 13, 0, 0, 0, 0, 2, 0, 0, 7+2*n)
    yield 'shared_payload_first_visible_zero_at_cap_change', recharge(payload=ROTATE)+second_recharge(payload=ROTATE), initial, (
        Query(n, 5),
        Query(huge, 5, date=n+1),
        Query(huge, 5, at_stop, n+1),
        Query(huge, None, final),
    )
    odd = 2*n+1
    ordered = rearm(0, 1, SWAP)+(move(5, 9),)
    initial = (odd, 0, 0, 0, 0, 5, 0, 7, 0, 0)
    final = (odd, 0, 0, 0, 0, 0, 0, 0, 0, 12)
    yield 'ordered_clock_with_following_move', ordered, initial, (
        Query(huge, 7, date=2), Query(huge, 7, final, 2), Query(huge, None, final),
    )
    other = (move(7, 10), move(8, 7), move(10, 8))
    ordered = rearm(0, 1, SWAP)+rearm(2, 3, other)
    initial = (odd, 0, odd, 0, 0, 13, 0, 0, 0, 0, 0)
    after_first = (odd, 0, odd, 0, 0, 0, 0, 0, 13, 0, 0)
    yield 'ordered_noncommuting_child_clocks', ordered, initial, (
        Query(huge, 5, date=1), Query(huge, 5, after_first, 1), Query(3*n, None, initial),
    )

    quadratic = decode(282133150955474191295330031224169895565)
    amount = (1 << 96)+7
    for remainder in (0, 1):
        initial = (amount+remainder, amount, amount, 1, 0, 0)
        final = (0, remainder, amount+amount*(amount-1)//2, 1-remainder, 0, 0)
        date = 1 if remainder == 0 else None
        yield f'nested_quadratic_remainder_{remainder}', quadratic, initial, (
            Query(1, None, final), Query(1, 1, final, date), Query(1, 1, date=date),
        )


def python_query(plan, values, horizon, stop, state):
    if not state:
        out = plan.first_zero_until(values, horizon, stop)
        return {'status': out.status, 'steps': out.steps}
    if stop is None:
        return {'values': plan.apply(values, horizon)}
    out = plan.evaluate(values, horizon, stop_variable=stop)
    return {'values': out.values, 'steps': out.steps,
            'first_zero': out.first_zero, 'terminated': out.terminated}


def run_large_python(index):
    _, raw, values, queries = tuple(large_cases())[index]
    pid, _, values, names = fixture(raw, values)
    plan = Pool().analyze(pid)
    return [python_query(plan, values, q.horizon,
                         None if q.stop is None else names.index(q.stop), q.values is not None)
            for q in queries]


def run_large_python_batch(module, runner, count):
    command = (sys.executable, '-B', '-c',
               'import importlib, json, sys\n'
               'run = getattr(importlib.import_module(sys.argv[1]), sys.argv[2])\n'
               'for index in sys.argv[3:]:\n'
               '    print(json.dumps(run(int(index))), flush=True)\n',
               module, runner)
    results = []
    for offset in range(0, count, 8):
        end = min(offset+8, count)
        retry_one = False
        while len(results) < end:
            first = len(results)
            limit = first+1 if retry_one else end
            retry_one = False
            problem, timed_out = None, False
            try:
                run = subprocess.run((*command, *map(str, range(first, limit))), cwd=HERE,
                                     env=test_subprocess_env(), capture_output=True, timeout=15)
            except subprocess.TimeoutExpired as exc:
                stdout, stderr = exc.stdout or b'', exc.stderr or b''
                problem, timed_out = f'timed out after {exc.timeout}s', True
            except OSError as exc:
                stdout, stderr = b'', b''
                problem = str(exc)
            else:
                stdout, stderr = run.stdout, run.stderr
                if run.returncode:
                    problem = f'exited with status {run.returncode}'

            lines = stdout.splitlines()
            if lines and not stdout.endswith(b'\n'):
                lines.pop()
                problem = problem or 'unterminated reply'
            expected = limit-first
            if len(lines) != expected and problem is None:
                problem = f'got {len(lines)} complete replies for {expected} cases'
            if problem and len(lines) >= expected:
                # Report a failed exit or extra output even after the last reply.
                lines = lines[:expected-1]
                timed_out = False
            for index, line in enumerate(lines, first):
                try:
                    answer = json.loads(line)
                    if not isinstance(answer, list):
                        raise ValueError('expected a list of query results')
                except ValueError as exc:
                    answer = AssertionError(f'{module} case {index}: invalid reply: {exc}')
                results.append(answer)
            if problem:
                if timed_out and expected > 1:
                    # The pending case may have received only part of its time.
                    retry_one = True
                else:
                    details = stderr.decode(errors='replace')
                    results.append(AssertionError(f'{module} case {len(results)}: {problem}\n{details}'))

    def result(index):
        answer = results[index]
        if isinstance(answer, AssertionError):
            raise answer
        return answer

    return result


_NATIVE_TIMEOUT = 15


class _LargeNative:
    """Keep one calculation process for one test, with a deadline for each PID."""

    def __init__(self):
        self.process = None
        self.diagnostics = None
        self.pid = None

    def _start(self):
        executable = native_executable('d0', variable='D0_CPP_EXE')
        if not executable.is_file():
            raise unittest.SkipTest('compile the C++ engine first')
        BUILD.mkdir(exist_ok=True)
        self.diagnostics = TemporaryFile(dir=BUILD)
        try:
            self.process = subprocess.Popen(
                (str(executable), '--batch'), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.diagnostics, text=True, encoding='ascii', bufsize=1, cwd=HERE)
        except BaseException:
            self.diagnostics.close()
            self.diagnostics = None
            raise

    def _request(self, command):
        self.process.stdin.write(command + '\n')
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line.endswith('\n'):
            raise ValueError('native process stopped before a complete reply')
        answer = json.loads(line)
        if not isinstance(answer, dict) or 'error' in answer:
            raise ValueError(f'invalid native reply: {answer!r}')
        return answer

    def _diagnostic(self):
        self.diagnostics.seek(0)
        return self.diagnostics.read().decode('utf-8', errors='replace')

    def close(self, *, failed=False):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if failed:
                reap_worker(process, force=True)
                return f'native exit {process.returncode}\n' + self._diagnostic()
            try:
                # Drain the reader used for replies. On POSIX, communicate()
                # reads the fd directly and misses text already buffered here.
                with ipc_deadline(process, _NATIVE_TIMEOUT):
                    process.stdin.close()
                    with process.stdout as stdout:
                        output = stdout.read()
                    process.wait()
            except BaseException:
                reap_worker(process, force=True)
                raise
            if process.returncode or output:
                raise AssertionError(
                    f'PID {self.pid}: native exit {process.returncode}, trailing output {output!r}\n'
                    + self._diagnostic())
        finally:
            self.diagnostics.close()
            self.diagnostics = None

    def __call__(self, pid, values, names, queries):
        operation = 'analyze'
        self.pid = pid
        try:
            if self.process is None:
                self._start()
            self.diagnostics.seek(0)
            self.diagnostics.truncate()
            with ipc_deadline(self.process, _NATIVE_TIMEOUT):
                analysis = self._request(f'analyze {pid} - - - -')
                identifier = analysis.get('id')
                if type(identifier) is not int or identifier < 0:
                    raise ValueError(f'invalid analysis identifier: {analysis!r}')
                answers = []
                for index, query in enumerate(queries):
                    mode = ('firstzerountil' if query.values is None else
                            'applyl0' if query.stop is None else 'evaluatel0')
                    operation = f'query {index} ({mode})'
                    stop = () if query.stop is None else (names.index(query.stop),)
                    fields = mode, identifier, query.horizon, *stop, len(values), *values
                    answers.append(self._request(' '.join(map(str, fields))))
            return answers
        except (OSError, ValueError, WorkerIOTimeout) as error:
            detail = self.close(failed=True) or ''
            raise AssertionError(f'PID {pid}, {operation}: {error}\n{detail}') from error
        except BaseException:
            self.close(failed=True)
            raise


def large_native(pid, values, names, queries, *, test=None):
    # Standalone callers retain a fresh process. Only these calculation tests
    # opt into a process whose lifetime ends with the current TestCase.
    if test is None:
        native = _LargeNative()
        try:
            return native(pid, values, names, queries)
        finally:
            native.close()
    native = getattr(test, '_large_native', None)
    if native is None:
        native = test._large_native = _LargeNative()
        test.addCleanup(native.close)
    return native(pid, values, names, queries)


class HierarchyClockTests(unittest.TestCase):
    def assert_query(self, result, query, names):
        if query.values is None:
            if query.date is not None:
                self.assertEqual((result['status'], result['steps']), ('FOUND', query.date))
            else:
                self.assertIn(result['status'], ('NEVER', 'UP_TO'))
                if result['status'] == 'UP_TO':
                    self.assertEqual(result['steps'], query.horizon)
            return
        self.assertEqual(tuple(result['values']), tuple(query.values[v] for v in names))
        if query.stop is not None:
            self.assertEqual((result['steps'], result['first_zero'], result['terminated']),
                             (query.date if query.date is not None else query.horizon,
                              query.date, query.date is not None))

    def compare_small(self, native=None):
        pool = Pool()
        for raw, entries in small_cases():
            pid, tree, _, names = fixture(raw, entries[0])
            plan = pool.analyze(pid)
            identifier = None if native is None else native.request(f'analyze {pid} - - - -')['id']
            for entry in entries:
                values = tuple(entry[v] for v in names)
                for horizon in (0, 1, 2, 6, 11):
                    for stop in (None, *range(len(values))):
                        with self.subTest(pid=pid, entry=entry, horizon=horizon, stop=stop):
                            expected = literal_hierarchy(tree, values, horizon, stop)
                            if native is None:
                                actual = python_query(plan, values, horizon, stop, True)
                            else:
                                mode = 'applyl0' if stop is None else 'evaluatel0'
                                actual = native_query(native, mode, identifier, values, horizon, stop)
                            self.assertEqual(tuple(actual['values']), expected[0])
                            if stop is None:
                                continue
                            self.assertEqual((actual['steps'], actual['first_zero'], actual['terminated']), expected[1:])
                            date = (python_query(plan, values, horizon, stop, False) if native is None else
                                    native_query(native, 'firstzerountil', identifier, values, horizon, stop))
                            self.assert_query(date, Query(horizon, stop, date=expected[2]), names)

    def test_python_clocks_match_literal(self):
        self.compare_small()

    def test_native_clocks_match_literal(self):
        with Native() as native:
            self.compare_small(native)

    def test_python_large_clocks(self):
        cases = tuple(large_cases())
        result = run_large_python_batch('test_hierarchy_clocks', 'run_large_python', len(cases))
        for index, (name, raw, values, queries) in enumerate(cases):
            with self.subTest(case=name):
                _, _, _, names = fixture(raw, values)
                for answer, query in zip(result(index), queries, strict=True):
                    self.assert_query(answer, query, names)

    def test_native_large_clocks(self):
        for name, raw, values, queries in large_cases():
            with self.subTest(case=name):
                pid, _, values, names = fixture(raw, values)
                for result, query in zip(large_native(pid, values, names, queries, test=self), queries, strict=True):
                    self.assert_query(result, query, names)


if __name__ == '__main__':
    unittest.main()
