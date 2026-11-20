"""Cross-check matrix.html with the canonical codec and literal interpreter (requires Playwright)."""

import json
from itertools import permutations, product
from pathlib import Path
import subprocess
import unittest

from test_compiler_differential import literal_pass
from compiler import compile_tree
from pid import Call, decode, encode


ROOT = Path(__file__).resolve().parents[1]


def in_class(tree, *, delta, guards):
    if len(tree) != 1 or not isinstance(tree[0], Call) or tree[0].header != ((0,), (), ()):
        return False
    return all(not isinstance(row, Call) and (delta or len(row[0]) == 1) and (guards or not row[1])
               for row in tree[0].body)


def states_match(tree, width, slots, step):
    # A failed sample is a concrete counterexample, including a dirty auxiliary.
    for values in product((0, 1, 3), repeat=len(slots)):
        expected = values
        for turns in range(4):
            initial = [0] * width
            initial[0] = turns
            target = [0] * width
            for slot, value, result in zip(slots, values, expected):
                initial[slot], target[slot] = value, result
            if literal_pass(tree, initial) != tuple(target):
                return False
            expected = step(expected)
    return True


class MatrixGeneratorTests(unittest.TestCase):
    def check_generator(self, layers, expected_pid, step):
        run = subprocess.run(('node', str(ROOT / 'UTests' / 'matrix_browser.cjs')), cwd=ROOT,
                             input=json.dumps(layers), capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        answers = json.loads(run.stdout)
        self.assertTrue(answers[-1]['proved'])
        self.assertEqual(int(answers[-1]['pid']), expected_pid)
        delta = any(int(value) < 0 for layer in layers for row in layer['matrix'] for value in row)
        guards = len(layers) > 1
        size = len(layers[0]['matrix'])
        for answer in answers:
            pid = int(answer['pid'])
            tree = decode(pid)
            rank, variables = encode(tree)
            self.assertEqual(rank, pid)
            self.assertTrue(in_class(tree, delta=delta, guards=guards))
            names = answer['slots']
            self.assertEqual(len(names), len(variables))
            self.assertEqual(names[0], 'T')
            slots = tuple(names.index(f'x{i+1}') for i in range(size))
            self.assertTrue(all(name.startswith('$') for i, name in enumerate(names) if i and i not in slots))
            self.assertTrue(states_match(tree, len(names), slots, step), answer)

        # Independent bounded proof: refute every smaller canonical PID of this
        # class, for every distinct assignment of inputs to physical registers.
        for pid in range(1, expected_pid):
            tree = decode(pid)
            if in_class(tree, delta=delta, guards=guards):
                width = len(encode(tree)[1])
                for slots in permutations(range(1, width), size):
                    self.assertFalse(states_match(tree, width, slots, step), (pid, slots))

    def test_identity_and_smaller_program_outside_its_class(self):
        self.check_generator([{'matrix': [['1']]}], 151, lambda x: x)
        pid, slots = compile_tree('[T (aux,x1)]')
        self.assertEqual(pid, 41)
        tree = decode(pid)
        self.assertFalse(in_class(tree, delta=False, guards=False))
        self.assertTrue(states_match(tree, len(slots), (slots['x1'],), lambda x: x))

    def test_signed_difference(self):
        matrix = [['1', '-1'], ['-1', '1']]
        self.check_generator([{'matrix': matrix}], 41,
                             lambda x: (max(0, x[0] - x[1]), max(0, x[1] - x[0])))

    def test_unconditional_shift_clears_on_the_second_turn(self):
        matrix = [['0', '1'], ['0', '0']]
        expected, _ = compile_tree('[T (x1) (x2||x1)]')
        self.check_generator([{'matrix': matrix}], expected, lambda x: (x[1], 0))

    def test_conditional_clear(self):
        layers = [{'condition': 'x1', 'matrix': [['1', '0'], ['0', '0']]},
                  {'matrix': [['1', '0'], ['0', '1']]}]
        self.check_generator(layers, 63, lambda x: (x[0], 0) if x[0] else x)

    def test_identity_with_an_inactive_negative_layer_admits_two_sources(self):
        layers = [{'condition': 'false', 'matrix': [['-1']]}, {'matrix': [['1']]}]
        self.check_generator(layers, 41, lambda x: x)


if __name__ == '__main__':
    unittest.main()
