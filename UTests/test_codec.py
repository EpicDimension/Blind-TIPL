"""Independent numbering checks. Run: python -B -m unittest -v test_codec.

Historical modules are optional, read-only comparison oracles. The literal
reference below builds operand choices explicitly rather than sharing helpers
with the implementation under test.
"""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

import importlib.util
from pathlib import Path
import random
import sys
import types
import unittest

from pid import Call, InstructionLimitError, Limits, decode, encode, instruction_budget, translate


SHAPES = tuple((s, c, a) for a in range(3)
               for c in range(3) for s in (1, 2))
HEADERS = ((1, 0, 0), (1, 1, 0), (1, 0, 1), (1, 1, 1))
U = lambda variable: ((variable,), (), ())


def tokens(program):
    """Compare deep syntax without relying on recursive Call.__eq__."""
    result, stack = [], [iter(program)]
    while stack:
        item = next(stack[-1], None)
        if item is None:
            result.append(("end",))
            stack.pop()
        elif isinstance(item, Call):
            result.append(("call", item.header))
            stack.append(iter(item.body))
        else:
            result.append(("ordinary", item))
    return result


def literal_decode(pid, limits=None):
    """Small slow decoder: enumerate viable choices over explicit old pools."""
    limits = limits or Limits()
    cursor, total, deltas, children = pid, 0, 0, 0
    blocked = set()
    # Statements, header, own controls.
    stack = [[[], None, ()]]

    def operands(shape):
        nonlocal cursor, total
        pool = [v for v in range(total) if v not in blocked]
        groups = []
        for count in shape:
            selected, start = [], 0
            while len(selected) < count:
                remaining = count - len(selected)
                budget = (remaining if limits.max_variables is None
                          else limits.max_variables - total)
                options = [None] if budget >= remaining else []
                options += [j for j in range(start, len(pool))
                            if len(pool) - j - 1 + budget >= remaining - 1]
                assert options, (shape, total, pool, limits)
                cursor, digit = divmod(cursor, len(options))
                position = options[digit]
                if position is None:
                    selected.extend(range(total, total + remaining))
                    total += remaining
                    break
                selected.append(pool[position])
                start = position + 1
            groups.append(tuple(selected))
            pool = [v for v in pool if v not in selected]
        return tuple(groups)

    while True:
        body, header, controls = stack[-1]
        depth = len(stack) - 1
        if cursor == 0 and (depth == 0 or body):
            while len(stack) > 1:
                body, header, controls = stack.pop()
                blocked.difference_update(controls)
                stack[-1][0].append(Call(header, tuple(body)))
            return tuple(stack[0][0])
        capacity = (6 if limits.max_variables is None
                    else limits.max_variables - len(blocked))
        kinds = [(False, shape) for shape in SHAPES
                 if sum(shape) <= capacity
                 and (shape[0] == 1 or limits.max_deltas is None
                      or deltas < limits.max_deltas)]
        if ((limits.max_depth is None or depth < limits.max_depth)
                and (limits.max_children is None
                     or children < limits.max_children)):
            kinds += [(True, shape) for shape in HEADERS
                      if capacity >= 2 + shape[2]]
        if depth and not body:
            cursor, opcode = divmod(cursor, len(kinds))
        else:
            cursor, opcode = divmod(cursor - 1,
                                    len(kinds) + int(depth > 0))
            if depth and opcode == len(kinds):
                stack.pop()
                blocked.difference_update(controls)
                stack[-1][0].append(Call(header, tuple(body)))
                cursor += 1
                continue
        is_call, shape = kinds[opcode]
        instruction = operands(shape)
        if is_call:
            own = instruction[0] + instruction[2]
            blocked.update(own)
            children += 1
            stack.append([[], instruction, own])
        else:
            deltas += shape[0] == 2
            body.append(instruction)


def historical_oracles():
    """Load only the three source files needed; never import their packages."""
    root = Path(__file__).resolve().parents[2]
    final_path = root / "Final_pid_system" / "codec.py"
    virtual_path = root / "Virtual_pid_system" / "L3"
    if not (final_path.is_file() and (virtual_path / "codec.py").is_file()):
        return None, None

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        final = load("_pid_test_historical_final", final_path)
        package_name = "_pid_test_historical_virtual"
        package = types.ModuleType(package_name)
        package.__path__ = [str(virtual_path)]
        sys.modules[package_name] = package
        load(package_name + ".model", virtual_path / "model.py")
        virtual = load(package_name + ".codec", virtual_path / "codec.py")
    finally:
        sys.dont_write_bytecode = previous
    return final, virtual


class CodecTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.final, cls.virtual = historical_oracles()

    def assert_program(self, actual, expected):
        self.assertEqual(tokens(actual), tokens(expected))

    def test_golden_l0_and_bounded_vectors(self):
        l0 = Limits(max_depth=0)
        for pid, shape in enumerate(SHAPES, 1):
            position, groups = 0, []
            for count in shape:
                groups.append(tuple(range(position, position + count)))
                position += count
            self.assertEqual(decode(pid, limits=l0), (tuple(groups),))
        self.assertEqual(decode(2, max_depth=0, max_deltas=0),
                         (((0,), (1,), ()),))
        self.assertEqual(decode(4, max_depth=0, max_variables=2),
                         (((0,), (), (1,)),))
        self.assertEqual(decode(4, max_depth=0, max_deltas=0,
                                max_variables=2), (U(0), U(1)))
        self.assertEqual(decode(19, max_depth=0), (U(0), U(1)))
        self.assertEqual(decode(343, max_depth=0), (U(0), U(0)))
        self.assertEqual(translate(19, source=l0), 23)
        self.assertEqual(translate(343, source=l0), 507)

    def test_golden_eof_and_return_cascade(self):
        for pid, header, fresh in (
                (19, ((0,), (), ()), 1),
                (20, ((0,), (1,), ()), 2),
                (21, ((0,), (), (1,)), 2),
                (22, ((0,), (1,), (2,)), 3)):
            self.assert_program(decode(pid), (Call(header, (U(fresh),)),))
        inner = Call(U(1), (U(2),))
        vectors = {
            415: (Call(U(0), (inner,)),),
            11151: (Call(U(0), (U(1),)), U(2)),
            245319: (Call(U(0), (inner, U(3))),),
            5633207: (Call(U(0), (inner,)), U(3)),
        }
        for pid, expected in vectors.items():
            with self.subTest(pid=pid):
                self.assert_program(decode(pid), expected)
                self.assertEqual(encode(expected)[0], pid)

    def test_final_compatibility(self):
        if self.final is None:
            self.skipTest("historical source files are unavailable")
        rng = random.Random(80421)
        samples = list(range(1, 4001))
        samples += [rng.getrandbits(bits) or 1
                    for bits in (64, 256, 1024, 4096) for _ in range(12)]
        for pid in samples:
            expected = self.final.decode(pid)
            self.assertEqual(decode(pid, max_depth=0), expected)
            self.assertEqual(encode(expected, max_depth=0)[0], pid)

    def test_virtual_bounded_l0_compatibility(self):
        if self.virtual is None:
            self.skipTest("historical source files are unavailable")
        rng = random.Random(1981)
        for maximum in (None, 1, 2, 3, 4, 6):
            for deltas in (None, 0, 1, 2):
                bounds = dict(max_depth=0, max_variables=maximum,
                              max_deltas=deltas)
                samples = list(range(1, 121))
                if maximum != 1:
                    samples += [rng.getrandbits(96) or 1 for _ in range(8)]
                for pid in samples:
                    expected = self.virtual.decode(pid, **bounds).statements
                    self.assertEqual(decode(pid, **bounds), expected,
                                     (bounds, pid))

    def test_literal_general_reference(self):
        namespaces = (
            Limits(), Limits(max_deltas=0), Limits(max_depth=1),
            Limits(max_depth=1, max_children=1, max_deltas=0),
            Limits(max_depth=2, max_children=2, max_variables=3),
            Limits(max_depth=2, max_deltas=1, max_variables=4),
            Limits(max_variables=2), Limits(max_variables=3),
            Limits(max_depth=0, max_variables=1),
        )
        rng = random.Random(7331)
        for limits in namespaces:
            samples = list(range(1, 351))
            if limits.max_variables != 1:
                samples += [rng.getrandbits(128) or 1 for _ in range(10)]
            for pid in samples:
                self.assert_program(decode(pid, limits=limits),
                                    literal_decode(pid, limits))

    def test_roundtrip_and_canonical_translation(self):
        namespaces = (
            Limits(), Limits(max_depth=0),
            Limits(max_depth=0, max_deltas=0),
            Limits(max_depth=0, max_deltas=2, max_variables=3),
            Limits(max_depth=1, max_children=1, max_deltas=0,
                   max_variables=3),
            Limits(max_depth=2, max_children=2, max_variables=5),
            Limits(max_depth=2, max_deltas=1, max_variables=3),
            Limits(max_variables=1), Limits(max_depth=1, max_variables=2),
        )
        for limits in namespaces:
            for pid in range(1, 201):
                program = decode(pid, limits=limits)
                self.assertEqual(encode(program, limits=limits)[0], pid)
                canonical = translate(pid, source=limits)
                self.assert_program(decode(canonical), program)
                self.assertEqual(translate(canonical, target=limits), pid)
                self.assertEqual(translate(pid, source=limits, target=limits),
                                 pid)

    def test_cross_namespace_translation(self):
        source = Limits(max_depth=1, max_deltas=0, max_variables=3,
                        max_children=1)
        target = Limits(max_depth=2, max_deltas=1, max_variables=4,
                        max_children=2)
        for pid in range(1, 401):
            result = translate(pid, source=source, target=target)
            self.assert_program(decode(result, limits=target),
                                decode(pid, limits=source))
            self.assertEqual(translate(result, source=target, target=source),
                             pid)

    def test_one_variable_and_effective_l0(self):
        for length in (1, 2, 3, 17, 128):
            program = (U(0),) * length
            self.assertEqual(decode(length, max_variables=1), program)
            self.assertEqual(encode(program, max_variables=1)[0], length)
        for pid in range(1, 501):
            self.assertEqual(decode(pid, max_children=0),
                             decode(pid, max_depth=0))
            self.assertEqual(decode(pid, max_children=0, max_deltas=0),
                             decode(pid, max_depth=0, max_deltas=0))

    def test_deep_1500_without_python_recursion(self):
        program = (U(1500),)
        for variable in reversed(range(1500)):
            program = (Call(U(variable), program),)
        pid = encode(program)[0]
        self.assert_program(decode(pid), program)
        bounded = Limits(max_depth=1500, max_children=1500,
                         max_variables=1501, max_deltas=0)
        translated = translate(pid, target=bounded)
        self.assert_program(decode(translated, limits=bounded), program)
        self.assertEqual(translate(translated, source=bounded), pid)

    def test_long_mixed_radix_pid_and_label_order(self):
        # Two first occurrences contribute 19 with place value 648. For each
        # later row there are 18 shapes and three operand choices (new, 0, 1).
        names = ((1 << 1024)+7, 3)
        for length in (8, 176, 354, 710, 1500):
            with self.subTest(length=length):
                choices = tuple((i ^ (i >> 3)) % 2 for i in range(length))
                value = 0
                for which in reversed(choices):
                    value = 1 + 18*(1 + which) + 54*value
                expected = 19 + 648*value
                program = tuple(U(name) for name in names) + tuple(U(names[k]) for k in choices)
                self.assertEqual(encode(program, max_depth=0, index_to_name=True), (expected, names))
                self.assertEqual(decode(expected, max_depth=0),
                                 (U(0), U(1)) + tuple(U(k) for k in choices))

    def test_final_label_normalization(self):
        program = (((8, 2), (), ()), ((8,), (), ()))
        pid, bindings = encode(program, max_depth=0)
        self.assertEqual(pid, 668)
        self.assertEqual(bindings, {2: 0, 8: 1})
        self.assertEqual(encode(program, max_depth=0,
                                index_to_name=True), (668, (2, 8)))
        self.assertEqual(decode(pid, max_depth=0),
                         (((0, 1), (), ()), ((1,), (), ())))

    def test_keyword_bounds_match_limits_object(self):
        bounds = dict(max_depth=1, max_children=1,
                      max_variables=3, max_deltas=0)
        limits = Limits(**bounds)
        for pid in range(1, 101):
            program = decode(pid, **bounds)
            self.assert_program(program, decode(pid, limits=limits))
            self.assertEqual(encode(program, **bounds),
                             encode(program, limits=limits))
        with self.assertRaises((TypeError, ValueError)):
            decode(1, limits=limits, max_depth=0)

    def test_limits_rejections_and_ancestor_scope(self):
        call = (Call(U(0), (U(1),)),)
        for limits in (Limits(max_depth=0), Limits(max_children=0),
                       Limits(max_variables=1)):
            with self.assertRaises(ValueError):
                encode(call, limits=limits)
            with self.assertRaises(ValueError):
                translate(encode(call)[0], target=limits)
        double_delta = (((0, 1), (), ()), ((0, 1), (), ()))
        with self.assertRaises(ValueError):
            encode(double_delta, max_deltas=1)
        encode(double_delta, max_deltas=2)
        guarded = (Call(((0,), (1,), (2,)), (U(1),)),)
        encode(guarded, max_variables=3)
        for control in (0, 2):
            with self.assertRaises(ValueError):
                encode((Call(((0,), (1,), (2,)), (U(control),)),))

    def test_decode_instruction_limit(self):
        cases = ((343, Limits(max_depth=0), 2),
                 (7, Limits(max_variables=1), 7),
                 (415, Limits(), 3),          # two implicit returns
                 (5633207, Limits(), 4))      # two explicit returns
        for pid, limits, count in cases:
            with self.subTest(pid=pid, limits=limits):
                self.assertEqual(decode(pid, limits=limits, max_instructions=count),
                                 decode(pid, limits=limits))
                with self.assertRaisesRegex(ValueError, "instruction limit exceeded"):
                    decode(pid, limits=limits, max_instructions=count - 1)
        with self.assertRaisesRegex(ValueError, "instruction limit exceeded"):
            decode(1 << 200, max_variables=1, max_instructions=100)
        with self.assertRaisesRegex(ValueError, "instruction limit exceeded"):
            decode(1, max_instructions=0)
        for limit, error in ((True, TypeError), (1.5, TypeError), (-1, ValueError)):
            with self.assertRaises(error):
                decode(1, max_instructions=limit)

    def test_materialization_budget_counts_calls_and_restores_scope(self):
        number = 5633207
        expected = decode(number)
        with instruction_budget(4):
            self.assertEqual(decode(number), expected)
            with self.assertRaises(InstructionLimitError):
                decode(number, max_instructions=3)
            with instruction_budget(3):
                with self.assertRaises(InstructionLimitError):
                    decode(number, max_instructions=5)
                with instruction_budget(None):
                    self.assertEqual(decode(number), expected)
                self.assertEqual(translate(number), number)
            self.assertEqual(decode(number), expected)
        self.assertEqual(decode(number), expected)

    def test_engine_materialization_budget_preserves_cached_programs(self):
        from d0 import Pool

        limits = Limits(max_variables=1)
        pool = Pool()
        cooked = pool.cook(5, limits)
        analyzed = pool.analyze(5, limits)
        with instruction_budget(2):
            for method, cached in ((pool.cook, cooked), (pool.analyze, analyzed)):
                self.assertIs(method(5, limits), cached)
                self.assertEqual(method(2, limits).width, 1)
                before = pool.stats()
                with self.assertRaises(InstructionLimitError):
                    method(1 << 200, limits)
                self.assertEqual(pool.stats(), before)
            flat = Limits(max_depth=0)
            flat_pid = encode((U(0), U(0), U(0)), limits=flat)[0]
            for method in (pool.cook, pool.analyze):
                before = pool.stats()
                with self.assertRaises(InstructionLimitError):
                    method(flat_pid, flat)
                self.assertEqual(pool.stats(), before)
            with self.assertRaises(InstructionLimitError):
                pool.analyze(415)
        self.assertEqual(pool.analyze(415).width, 3)

    def test_invalid_values_and_syntax(self):
        for pid in (0, -1, True, False, 1.0, "1"):
            with self.assertRaises((TypeError, ValueError)):
                decode(pid)
            with self.assertRaises((TypeError, ValueError)):
                translate(pid)
        for bounds in (dict(max_depth=-1), dict(max_deltas=-1),
                       dict(max_variables=0), dict(max_children=-1),
                       dict(max_depth=True), dict(max_variables=2.0)):
            with self.assertRaises((TypeError, ValueError)):
                Limits(**bounds)
        invalid = (
            (), (((), (), ()),), (((0, 1, 2), (), ()),),
            (((0,), (0,), ()),), (((0, 0), (), ()),),
            (((True,), (), ()),), (((-1,), (), ()),),
            (Call(U(0), ()),),
            (Call(((0, 1), (), ()), (U(2),)),),
            (Call(((0,), (1, 2), ()), (U(3),)),),
        )
        for program in invalid:
            with self.subTest(program=program):
                with self.assertRaises((TypeError, ValueError)):
                    encode(program)


if __name__ == "__main__":
    unittest.main()
