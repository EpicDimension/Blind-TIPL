"""Compare the direct D0 API with its exact pre-component Git revision.

The baseline and matching helpers are read from Git into memory.  Independent
module graphs execute unchanged source bytes without replacing ordinary module
names.  This measures warm apply/cook calls, not component analysis or setup.
"""
import sys
sys.dont_write_bytecode = True

import argparse
import ast
import builtins
from datetime import datetime, timezone
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import time
import types
import uuid

import numpy as np


HERE = Path(__file__).resolve().parent
BASELINE = '6d74153413eb01b54aff07d9670a2c8443d24554'
MODULES = ('pid', 'd0_binary', 'd0', 'd0_guarded', 'd0_sqlite', 'components', 'nonrenewable', 'finite_d0', 'd0_hot', 'finite_delta', 'resources', 'reductions')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_files():
    return {name: (HERE/(name+'.py')).read_bytes() for name in MODULES
            if (HERE/(name+'.py')).is_file()}


def source_hashes(sources):
    return {name+'.py': digest(data) for name, data in sources.items()}


def git(*arguments):
    return subprocess.check_output(['git', *arguments], cwd=HERE)


def baseline_sources(ref):
    commit = git('rev-parse', '--verify', '--end-of-options', ref+'^{commit}').decode().strip()
    present = set(git('ls-tree', '--name-only', commit).decode().splitlines())
    sources = {name: git('show', commit+':'+name+'.py') for name in MODULES
               if name+'.py' in present}
    if any(name not in sources for name in MODULES[:5]):
        raise ValueError('reference lacks a required D0/helper module')
    return commit, sources


class Isolated:
    """Route project imports locally, keeping class/module identities separate."""
    def __init__(self, sources, label):
        self.sources, self.modules = sources, {}
        self.name = '_direct_'+label+'_'+uuid.uuid4().hex
        package = types.ModuleType(self.name)
        package.__path__ = []
        sys.modules[self.name] = package
        self.builtin_import = builtins.__import__

    def importer(self, name, globals=None, locals=None, fromlist=(), level=0):
        if not level and name in MODULES:
            return self.load(name)
        return self.builtin_import(name, globals, locals, fromlist, level)

    def load(self, name):
        if name in self.modules:
            return self.modules[name]
        if name not in self.sources:
            raise ImportError('isolated revision lacks '+name)
        filename = self.name+'/'+name+'.py'
        module = types.ModuleType(self.name+'.'+name)
        module.__file__, module.__package__ = filename, self.name
        module.__builtins__ = dict(vars(builtins), __import__=self.importer)
        self.modules[name] = module
        sys.modules[module.__name__] = module
        exec(compile(self.sources[name], filename, 'exec'), module.__dict__)
        return module

    def close(self):
        for name in tuple(sys.modules):
            if name == self.name or name.startswith(self.name+'.'):
                del sys.modules[name]


def matrices(source):
    # Read the fixtures as literals, without executing benchmark_d0 or Final.
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and
                                               target.id == 'CASES' for target in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError('benchmark_d0.py lacks CASES')


def timed_apply(engine, inputs, loops):
    apply, cursor = engine.apply, 0
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            cursor = (cursor+1) % len(inputs)
            answer = apply(inputs[cursor], 101)
        ns = (time.perf_counter_ns()-start)/loops
    finally:
        if enabled:
            gc.enable()
    return ns, answer


def timed_cook(pool, pid, limits, loops):
    cook = pool.cook
    enabled = gc.isenabled()
    gc.disable()
    try:
        start = time.perf_counter_ns()
        for _ in range(loops):
            answer = cook(pid, limits)
        ns = (time.perf_counter_ns()-start)/loops
    finally:
        if enabled:
            gc.enable()
    return ns, answer


def paired(call, arguments, samples, expected):
    timings = [[], []]
    for sample in range(samples+2):
        for index in ((0, 1) if sample % 2 == 0 else (1, 0)):
            ns, answer = call(*arguments[index])
            assert expected(index, answer), 'unstable output'
            if sample >= 2:
                timings[index].append(ns)
    medians = list(map(statistics.median, timings))
    return dict(baseline_median_ns=medians[0], current_median_ns=medians[1],
                ratio=medians[1]/medians[0],
                samples_ns=dict(baseline=timings[0], current=timings[1]))


def run(args, output):
    ordinary = {name: sys.modules.get(name) for name in MODULES}
    commit, old_sources = baseline_sources(args.ref)
    current_sources = source_files()
    fixture_source = (HERE/'benchmark_d0.py').read_bytes()
    script_source = Path(__file__).read_bytes()
    baseline, current = Isolated(old_sources, 'baseline'), Isolated(current_sources, 'current')
    started = time.perf_counter()
    try:
        engines = [context.load('d0') for context in (baseline, current)]
        report = dict(status='RUNNING', date_utc=datetime.now(timezone.utc).isoformat(),
                      baseline_ref_requested=args.ref, baseline_commit=commit,
                      baseline_exact_git_source_match=True,
                      baseline_storage='git show into memory; no baseline files required or created',
                      baseline_source_sha256=source_hashes(old_sources),
                      current_source_sha256=source_hashes(current_sources),
                      script_sha256=digest(script_source),
                      cases_source_sha256=digest(fixture_source),
                      python=sys.version, numpy=np.__version__, platform=platform.platform(),
                      logical_cpus=os.cpu_count(), samples=args.samples, loops=args.loops,
                      warmup_rounds=2, horizon=101, varied_inputs=17,
                      gc_disabled_in_timing=True,
                      command=[sys.executable, 'benchmark_components_regression.py', '--ref', args.ref,
                               '--samples', str(args.samples), '--loops', str(args.loops),
                               '--output', str(output.relative_to(HERE))],
                      method='same process, paired alternating warm direct API calls; independent module graphs and matching helpers; no analysis API',
                      isolation='unchanged source bytes; project imports route to distinct UUID namespaces; ordinary sys.modules names preserved',
                      scope='warm from_matrix.apply and PID cook cache hits; excludes cold construction, decoding, persistence and native execution',
                      ratio_definition='current median / baseline median; >1 means slower current',
                      apply={}, cook_hits={})
        for name, matrix in matrices(fixture_source).items():
            handles = [engine.Pool().from_matrix(matrix) for engine in engines]
            inputs = tuple(tuple((j+1)*(i+1) for i in range(len(matrix))) for j in range(17))
            for values in inputs:
                assert handles[0].apply(values, 101) == handles[1].apply(values, 101)
            expected = handles[0].apply(inputs[args.loops % len(inputs)], 101)
            report['apply'][name] = paired(timed_apply,
                [(handle, inputs, args.loops) for handle in handles], args.samples,
                lambda _, answer: answer == expected)
            print('apply', name, round(report['apply'][name]['ratio'], 4), flush=True)
        for pid in range(1, 9):
            pools = [engine.Pool() for engine in engines]
            limits = [engine.Limits(max_depth=0, max_deltas=0) for engine in engines]
            handles = [pool.cook(pid, limit) for pool, limit in zip(pools, limits)]
            assert handles[0].width == handles[1].width
            values = tuple(range(1, handles[0].width+1))
            assert handles[0].apply(values, 101) == handles[1].apply(values, 101)
            report['cook_hits'][str(pid)] = paired(timed_cook,
                [(pool, pid, limit, args.loops) for pool, limit in zip(pools, limits)],
                args.samples, lambda index, answer: answer is handles[index])
        report['geomean_apply_ratio'] = math.exp(statistics.mean(
            math.log(value['ratio']) for value in report['apply'].values()))
        report['geomean_cook_hit_ratio'] = math.exp(statistics.mean(
            math.log(value['ratio']) for value in report['cook_hits'].values()))
        assert current_sources == source_files(), 'current Python sources changed during timings'
        assert fixture_source == (HERE/'benchmark_d0.py').read_bytes(), 'matrix fixtures changed during timings'
        assert script_source == Path(__file__).read_bytes(), 'benchmark script changed during timings'
        assert all(sys.modules.get(name) is value for name, value in ordinary.items()), 'ordinary imports changed'
        report['unchanged_sources_and_ordinary_modules'] = True
        report['loaded_modules'] = dict(baseline=tuple(baseline.modules), current=tuple(current.modules))
        report['elapsed_seconds'] = time.perf_counter()-started
        report['status'] = 'PASS'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
        print('ratios', report['geomean_apply_ratio'], report['geomean_cook_hit_ratio'],
              'seconds', report['elapsed_seconds'])
        return report
    finally:
        baseline.close()
        current.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ref', default=BASELINE)
    parser.add_argument('--samples', type=int, default=7)
    parser.add_argument('--loops', type=int, default=1000)
    parser.add_argument('--output', default='Information/components_uniform_regression.json')
    args = parser.parse_args()
    output = (HERE/args.output).resolve()
    if args.samples < 1 or args.loops < 1:
        parser.error('positive --samples and --loops required')
    if not output.is_relative_to(HERE):
        parser.error('--output must stay inside the repository')
    if not __debug__:
        parser.error('assertions required; do not use -O or -OO')
    run(args, output)


if __name__ == '__main__':
    main()
