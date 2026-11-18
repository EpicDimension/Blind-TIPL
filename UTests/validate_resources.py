"""Seeded differential campaigns for new L0 finite-reserve coverage."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import random
from time import perf_counter

from d0 import Pool
from native_test_paths import INFORMATION
from pid import decode
from test_resources import L0, finite_certificate, first_zeros, literal, random_cases, prepared
from test_d0_sqlite import Native

HERE = Path(__file__).resolve().parents[1]


def run(count=10000, native=True):
    started = perf_counter()
    rng = random.Random(2026101908)
    arithmetic = stops = zeros = native_checks = newly_supported = 0
    shapes = {}
    context = Native() if native else None
    try:
        for index in range(count):
            number = rng.randrange(1, 1 << 32)
            pool = Pool()
            plan = pool.analyze(number, L0)
            if not plan.complete:
                continue
            program = decode(number, limits=L0)
            values = tuple(rng.randrange(5) for _ in range(plan.width))
            strategies = tuple(getattr(part.word, '_strategy', None) for part in plan.parts)
            for name in strategies:
                shapes[str(name)] = shapes.get(str(name), 0)+1
            newly_supported += any(name in ('resource', 'reduced') for name in strategies)
            count_steps = rng.randrange(1, 24)
            expected = literal(program, values, count_steps)
            observed = plan.apply(values, count_steps)
            assert observed == expected, (number, program, values, count_steps, observed, expected)
            arithmetic += 1
            admitted, _, _ = finite_certificate(program)
            # This exact finite-state oracle is independent of the event engine.
            # Pair words may contain a growing background and are tested by
            # their separate conservative fixtures plus bounded arithmetic here.
            if admitted and plan.width <= 9:
                expected_zeros = first_zeros(program, values)
                for variable, first in enumerate(expected_zeros):
                    assert plan.first_zero(values, variable) == first, (number, values, variable, first)
                    zeros += 1
                    event = plan.evaluate(values, count_steps, stop_variable=variable)
                    elapsed = count_steps if first is None else min(first, count_steps)
                    assert (event.values, event.steps, event.first_zero, event.terminated) == (
                        literal(program, values, elapsed), elapsed, first, first is not None and first <= count_steps)
                    stops += 1
            else:
                expected_zeros = None
            if context is not None and index % 7 == 0:
                description = context.request(f'analyze {number} 0 - - -')
                assert description['complete'], number
                text = f'{len(values)} '+ ' '.join(map(str, values))
                result = context.request(f"applyl0 {description['id']} {count_steps} {text}")
                assert tuple(result['values']) == expected, (number, values, result, expected)
                native_checks += 1
                if expected_zeros is not None:
                    for variable, first in enumerate(expected_zeros):
                        assert context.request(f"firstzeroknown {description['id']} {variable} {text}")['step'] == first, (number, variable)
                        native_checks += 1
        # Extra generated RF programs force shared fuel and finite refills,
        # rather than relying on their frequency among low mixed-radix PIDs.
        for raw, initial in random_cases(250, 2026101909):
            plan, program, values, _ = prepared(raw, initial)
            assert plan.complete
            expected = literal(program, values, 43)
            assert plan.apply(values, 43) == expected
            arithmetic += 1
            expected_zeros = first_zeros(program, values)
            assert tuple(plan.first_zero(values, i) for i in range(len(values))) == expected_zeros
            zeros += len(values)
    finally:
        if context is not None:
            context.__exit__(None, None, None)
    return dict(status='PASS', seed=2026101908, candidate_pids=count,
        literal_apply_checks=arithmetic, exact_first_zero_checks=zeros,
        boundary_termination_checks=stops, native_checks=native_checks,
        programs_using_new_strategy=newly_supported, part_strategies=shapes,
        seconds=perf_counter()-started, created_utc=datetime.now(timezone.utc).isoformat(),
        oracle='literal ordered instruction semantics; unbounded first-zero checks use independent globally capped finite-state oracle only when its RF certificate holds')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=10000)
    parser.add_argument('--python-only', action='store_true')
    args = parser.parse_args()
    result = run(args.count, not args.python_only)
    (INFORMATION/'resources_differential_validation.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))
