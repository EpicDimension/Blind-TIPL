"""Potential topology remains distinct from execution and solver coverage."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from l0_topology import describe_topology


class TopologyTests(unittest.TestCase):
    def test_external_cycle_and_delta_closed_return_are_distinct(self):
        external = (((3, 4), (), (5,)), ((0,), (), (1,)),
                    ((1,), (), (2,)), ((2,), (), (3, 6)), ((6,), (), (2,)))
        returned = (((3, 4), (), (1,)), ((0,), (), (1,)),
                    ((1,), (), (2,)), ((2,), (), (3,)), ((6,), (), (2,)))
        self.assertEqual(describe_topology(external, 7)['d1_banks'], ('E', 'N'))
        self.assertEqual(describe_topology(returned, 7)['d1_banks'], ('N', 'R'))

    def test_two_deltas_can_close_one_return_group(self):
        rows = (((0, 1), (), (2,)), ((2, 3), (), (0,)))
        result = describe_topology(rows, 4)
        self.assertIsNone(result['d1_banks'])
        self.assertEqual(result['delta_return_groups'], ((0, 1),))
        self.assertEqual(result['delta_writes'], ((0, (0, 1, 2)), (1, (0, 2, 3))))

    def test_guard_classes_keep_consumption_separate(self):
        rows = (((0, 1), (4,), (2,)), ((2,), (3,), (0, 5)),
                ((6,), (5,), (3,)))
        result = describe_topology(rows, 7)
        self.assertEqual(result['immutable_guards'], (4,))
        self.assertEqual(result['monotone_guards'], (3, 5))
        self.assertEqual(result['mutable_guards'], ())

    def test_empty_word_is_D0(self):
        self.assertEqual(describe_topology((), 0)['broad'], 'D0')


if __name__ == '__main__':
    unittest.main()
