"""Independent finite functional-graph oracle for the shared tag calendar."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import random
import unittest

from l0_orbits import EpochGraph
from l0_words import Ledger


def oracle(edges, events, start, count):
    path, positions, current = [], {}, start
    while len(path) < count:
        if current in positions:
            first = positions[current]
            return path[first+(count-first) % (len(path)-first)], None
        if current in events:
            return current, (len(path), events[current])
        positions[current] = len(path)
        path.append(current)
        current = edges[current]
    return current, None


class OrbitTests(unittest.TestCase):
    def test_random_terminal_graphs_and_constant_memory_fallback(self):
        rng = random.Random(202610212155)
        for _ in range(600):
            n = rng.randrange(1, 33)
            edges = tuple(rng.randrange(n) for _ in range(n))
            events = {i: ('pc', i) for i in range(n) if rng.randrange(8) == 0}
            for buffer in (0, 1, 3, 100):
                graph = EpochGraph(lambda m: (edges[m], events.get(m)), buffer_limit=buffer)
                for _ in range(24):
                    start, count = rng.randrange(n), rng.randrange(201)
                    self.assertEqual(graph.run(start, count)[:2], oracle(edges, events, start, count))
                snapshot = graph.export()
                restored = EpochGraph(lambda m: (edges[m], events.get(m)), buffer_limit=buffer).restore(snapshot)
                for start in range(n):
                    count = (1 << 4096)+31337
                    self.assertEqual(restored.run(start, count)[:2], oracle(edges, events, start, count))

    def test_closed_tail_cycle_arrays_and_hot_queries_use_no_edges(self):
        n, first = 1200, 197
        edges = tuple(range(1, n))+(first,)
        graph = EpochGraph(lambda m: (edges[m], None), buffer_limit=3)
        target = (1 << 8192)+11
        self.assertEqual(graph.run(0, target)[:2], oracle(edges, {}, 0, target))
        self.assertEqual(len(graph.nodes), n)
        cycle = graph.nodes[first].route.cycle
        self.assertTrue(all(graph.nodes[i].route.cycle is cycle for i in range(n)))
        for start in (0, 1, 196, 197, 1000):
            answer = graph.run(start, target)
            self.assertEqual(answer[:2], oracle(edges, {}, start, target))
            self.assertEqual(answer[2], 0)

    def test_fixed_end_and_every_prefix_share_one_sequence_object(self):
        last = 500
        edges = tuple(range(1, last+1))+(last,)
        graph = EpochGraph(lambda mask: (edges[mask], None), buffer_limit=3)
        horizon = (1 << 8192)+11
        self.assertEqual(graph.run(0, horizon)[:2], (last, None))
        fixed = graph.nodes[last].route
        sequence = fixed.cycle
        self.assertEqual((tuple(sequence), sequence[0], sequence[:], len(sequence)),
                         ((last,), last, (last,), 1))
        for start, node in graph.nodes.items():
            self.assertIs(node.route.cycle, sequence)
            self.assertEqual((node.route.phase, node.route.terminal), (0, None))
            self.assertEqual(node.route.after(horizon), last)
        wire = graph.export()
        restored = EpochGraph(lambda mask: (edges[mask], None), buffer_limit=3).restore(wire)
        self.assertEqual(restored.export(), wire)
        self.assertEqual(restored.run(0, horizon), (last, None, 0))

    def test_open_prefix_roundtrip_and_later_completion(self):
        edges = (1, 2, 3, 4, 2)
        graph = EpochGraph(lambda m: (edges[m], None))
        self.assertEqual(graph.run(0, 2), (2, None, 2))
        self.assertFalse(any(node.route for node in graph.nodes.values()))
        snapshot = graph.export()
        self.assertEqual(snapshot[2], ())
        restored = EpochGraph(lambda m: (edges[m], None)).restore(snapshot)
        self.assertEqual(restored.run(0, 100)[:2], oracle(edges, {}, 0, 100))
        self.assertEqual(restored.run(0, 100)[2], 0)
        closed = EpochGraph(lambda m: (edges[m], None)).restore(restored.export())
        self.assertEqual(closed.run(0, 100)[2], 0)

    def test_terminal_is_at_start_of_critical_word(self):
        edges = (1, 2, 99)
        event = ('STOP', 3, 7)
        graph = EpochGraph(lambda m: (edges[m], event if m == 2 else None))
        self.assertEqual(graph.run(0, 2)[:2], (2, None))
        self.assertEqual(graph.run(0, 3)[:2], (2, (2, event)))
        self.assertEqual(graph.run(0, 10**100)[:2], (2, (2, event)))
        self.assertEqual(graph.run(2, 0)[:2], (2, None))
        restored = EpochGraph(lambda m: (edges[m], event if m == 2 else None)).restore(graph.export())
        self.assertEqual(restored.run(0, 3), (2, (2, event), 0))

    def test_zero_memory_and_large_masks(self):
        offset = 1 << 5000
        for nodes in (0, 4):
            ledger = Ledger(nodes=nodes, bytes=1024 if nodes else 0)
            graph = EpochGraph(lambda m: (offset+(m-offset+1) % 7, None), ledger=ledger,
                               max_nodes=nodes, buffer_limit=0)
            result = graph.run(offset, 10**100)
            self.assertEqual(result[:2], (offset+10**100 % 7, None))
            self.assertLessEqual(len(graph.nodes), nodes)
            self.assertLessEqual(ledger.bytes, ledger.max_bytes)

    def test_tampered_edges_and_fake_closed_prefix_are_rejected(self):
        transition = lambda m: (m+1, None)
        for data in ((1, ((0, 2, 0),), ()),
                     (1, ((0, 1, 1),), ()),
                     (1, ((0, 1, 0),), (0,)),
                     (1, ((0, 1, 0), (0, 1, 0)), ())):
            with self.assertRaises(ValueError):
                EpochGraph(transition).restore(data)

    def test_tight_budget_restores_roots_before_fragmenting_prefixes(self):
        edges = {12: 23, 13: 49, 23: 23, 28: 2, 33: 28, 37: 33, 38: 12}
        events = {13: ('pc', 13), 28: ('pc', 28)}
        transition = lambda mask: (edges[mask], events.get(mask))
        graph = EpochGraph(transition, ledger=Ledger(nodes=17, bytes=3000), buffer_limit=3)
        for start in (38, 37, 13):
            graph.run(start, 129)
        self.assertEqual(len(graph.nodes), 7)
        self.assertEqual(graph.bytes, 2973)
        snapshot = graph.export()
        restored = EpochGraph(transition, ledger=Ledger(nodes=17, bytes=3000), buffer_limit=3).restore(snapshot)
        self.assertEqual(restored.export(), snapshot)
        self.assertLessEqual(restored.bytes, graph.bytes)
        for start in graph.nodes:
            self.assertEqual(restored.run(start, 10**100)[:2], graph.run(start, 10**100)[:2])

    def test_restore_rejection_is_atomic_for_graph_and_shared_ledger(self):
        transition = lambda mask: ((mask+1) % 3, ('stop', 2) if mask == 2 else None)
        source = EpochGraph(transition)
        source.run(0, 129)
        snapshot = source.export()
        ledger = Ledger(nodes=17, bytes=3000)
        self.assertTrue(ledger.reserve(2, 100))
        destination = EpochGraph(transition, ledger=ledger)
        cases = ((1, snapshot[1][:-1]+((2, 99, 1),), snapshot[2]),
                 (1, snapshot[1], snapshot[2]+(99,)))
        for corrupted in cases:
            before = destination.export(), destination.bytes, ledger.nodes, ledger.bytes
            with self.assertRaises(ValueError):
                destination.restore(corrupted)
            self.assertEqual((destination.export(), destination.bytes, ledger.nodes, ledger.bytes), before)
        too_small = Ledger(nodes=17, bytes=100)
        rejected = EpochGraph(transition, ledger=too_small)
        with self.assertRaises(ValueError):
            rejected.restore(snapshot)
        self.assertEqual((too_small.nodes, too_small.bytes, rejected.bytes, rejected.export()),
                         (0, 0, 0, (1, (), ())))
        too_small.max_bytes = 3000
        rejected.restore(snapshot)
        self.assertEqual(rejected.export(), snapshot)

    def test_any_admitted_closed_subset_fits_the_same_shared_budget(self):
        rng = random.Random(202610220849)
        for trial in range(1000):
            n = rng.randrange(1, 65)
            edges = tuple(rng.randrange(n) for _ in range(n))
            events = {i: ('pc', i) for i in range(n) if rng.randrange(8) == 0}
            transition = lambda mask: (edges[mask], events.get(mask))
            buffer = (0, 1, 3, 100)[trial % 4]
            node_limit, byte_limit = rng.randrange(2, 33), rng.randrange(300, 9000)
            old_ledger = Ledger(nodes=node_limit, bytes=byte_limit)
            self.assertTrue(old_ledger.reserve(1, 100))
            source = EpochGraph(transition, ledger=old_ledger, buffer_limit=buffer)
            for _ in range(16):
                source.run(rng.randrange(n), rng.randrange(201))
            new_ledger = Ledger(nodes=node_limit, bytes=byte_limit)
            self.assertTrue(new_ledger.reserve(1, 100))
            copy = EpochGraph(transition, ledger=new_ledger, buffer_limit=buffer).restore(source.export())
            self.assertEqual(copy.export(), source.export(), trial)
            self.assertLessEqual(copy.bytes, source.bytes, trial)
            for mask in tuple(source.nodes):
                self.assertEqual(copy.run(mask, 4097)[:2], source.run(mask, 4097)[:2], (trial, mask))


if __name__ == '__main__':
    unittest.main()
