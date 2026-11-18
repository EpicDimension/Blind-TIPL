"""Independent literal checks for constructive and minimum matrix witnesses."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))

from itertools import combinations, product
import random
import unittest

try:
    from .d0_synthesis import shortest, synthesize
    from .pid import decode
except ImportError:
    from d0_synthesis import shortest, synthesize
    from pid import decode


def literal(program, vector):
    values = list(vector)
    for sources, guards, targets in program:
        assert len(sources) == 1 and not guards
        source = sources[0]
        amount, values[source] = values[source], 0
        for target in targets:
            values[target] += amount
    return tuple(values)


def literal_matrix(program, n):
    columns = [literal(program, tuple(int(i == j) for i in range(n)))
               for j in range(n)]
    return tuple(tuple(columns[j][i] for j in range(n)) for i in range(n))


def placed_program(result):
    return tuple(tuple(tuple(result.indexmap[i] for i in group) for group in row)
                 for row in decode(result.pid)) if result.pid is not None else ()


class SynthesisTests(unittest.TestCase):
    def test_arbitrary_matrices_and_arbitrary_auxiliary_inputs(self):
        rng = random.Random(5739)
        for n in range(1, 5):
            for _ in range(12):
                matrix = tuple(tuple(rng.randrange(4) for _ in range(n))
                               for _ in range(n))
                result = synthesize(matrix)
                self.assertTrue(result.complete)
                self.assertEqual(result.dimension, 2*n+1)
                self.assertEqual(result.auxiliaries, n+1)
                self.assertEqual(result.length, 3*n+1+2*sum(map(sum, matrix)))
                values = tuple(rng.randrange(17) for _ in range(2*n+1))
                expected = tuple(sum(a*x for a, x in zip(row, values))
                                 for row in matrix) + (0,)*(n+1)
                self.assertEqual(literal(result.program, values), expected)
                self.assertEqual(literal(placed_program(result), values), expected)

    def test_full_embedded_matrix(self):
        matrix = ((2, 0), (3, 1))
        result = synthesize(matrix)
        expected = ((2, 0, 0, 0, 0), (3, 1, 0, 0, 0)) + ((0,)*5,)*3
        self.assertEqual(literal_matrix(result.program, 5), expected)

    def test_synthesis_budget_checked_before_large_word(self):
        result = synthesize(((10**100,),))
        self.assertFalse(result.complete)
        self.assertIsNone(result.program)
        self.assertEqual(result.reason, "instruction limit")
        self.assertEqual(result.length, 4+2*10**100)
        exact = synthesize(((2,),), max_instructions=8)
        self.assertTrue(exact.complete)
        self.assertEqual(len(exact.program), 8)

    def test_empty_word_and_last_source_proof(self):
        identity = shortest(((1, 0), (0, 1)), max_instructions=0, max_states=1)
        self.assertTrue(identity.complete)
        self.assertEqual(identity.length, 0)
        self.assertEqual(identity.program, ())
        self.assertIsNone(identity.pid)
        for matrix in (((2,),), ((0, 1), (1, 0)), ((1, 1), (1, 1))):
            result = shortest(matrix)
            self.assertTrue(result.complete)
            self.assertIsNone(result.program)
            self.assertEqual(result.reason, "last source must be zero")

    def test_all_small_two_coordinate_targets(self):
        # Enumerate literal words independently, including no-op instructions.
        primitives = [((s,), (), targets) for s in range(2)
                      for targets in ((), (1-s,))]
        first = {}
        for length in range(4):
            for word in product(primitives, repeat=length):
                first.setdefault(literal_matrix(word, 2), length)
        for matrix, length in first.items():
            result = shortest(matrix)
            self.assertTrue(result.complete)
            self.assertEqual(result.length, length)
            self.assertEqual(literal_matrix(result.program, 2), matrix)
            self.assertEqual(literal_matrix(placed_program(result), 2), matrix)

    def test_three_coordinate_minima_against_literal_words(self):
        primitives = []
        for source in range(3):
            others = [i for i in range(3) if i != source]
            for count in range(3):
                primitives.extend(((source,), (), targets)
                                  for targets in combinations(others, count))
        first = {}
        for length in range(3):
            for word in product(primitives, repeat=length):
                first.setdefault(literal_matrix(word, 3), length)
        # The whole complete depth-two reference has only a small state set.
        for matrix, length in first.items():
            result = shortest(matrix, max_states=10000, max_instructions=2)
            self.assertTrue(result.complete)
            self.assertEqual(result.length, length)
            self.assertEqual(literal_matrix(result.program, 3), matrix)

    def test_budgets_are_not_impossibility(self):
        target = ((0, 1), (0, 0))  # Clear x0, then transfer x1 -> x0.
        for kwargs, reason in ((dict(max_instructions=1), "instruction limit"),
                               (dict(max_states=1), "state limit")):
            result = shortest(target, **kwargs)
            self.assertFalse(result.complete)
            self.assertIsNone(result.program)
            self.assertEqual(result.reason, reason)
        complete = shortest(target, max_instructions=2)
        self.assertTrue(complete.complete)
        self.assertEqual(complete.length, 2)

    def test_validation(self):
        for operation in (shortest, synthesize):
            for matrix in ((), ((1, 2),), ((-1,),)):
                with self.assertRaises(ValueError):
                    operation(matrix)
            with self.assertRaises(TypeError):
                operation(((1.5,),))
            with self.assertRaises(ValueError):
                operation(((0,),), max_instructions=-1)
        with self.assertRaises(ValueError):
            shortest(((0,),), max_states=0)


if __name__ == "__main__":
    unittest.main()
