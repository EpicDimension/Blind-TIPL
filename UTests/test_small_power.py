import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from math import comb, lcm
from random import Random
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from d0 import Pool
from d0_binary import tree_pack, tree_unpack
from d0_small_power import (Plan, product_mod, restore, merge_snapshots,
                            functional_power, weighted_functional_power, scalar_power, selected)
from l0_clocks import identity, matmul


def binary_power(matrix, count):
    result = identity(len(matrix))
    while count:
        if count & 1:
            result = matmul(result, matrix)
        count >>= 1
        if count:
            matrix = matmul(matrix, matrix)
    return result


def rows(matrix):
    return tuple(tuple(map(int, row)) for row in matrix.array)


class SmallPowerTests(unittest.TestCase):
    def test_wide_random_and_low_degree_relations(self):
        rng = Random(20261022141)
        for n in range(7, 17):
            samples = [tuple(tuple(rng.randrange(3) for _ in range(n)) for _ in range(n))
                       for _ in range(3)]
            for block in (((1, 1), (1, 0)), ((1, 1), (1, 1))):
                a = [[0]*n for _ in range(n)]
                for offset in range(0, n-1, 2):
                    for i in range(2):
                        for j in range(2):
                            a[offset+i][offset+j] = block[i][j]
                if n & 1:
                    a[-1][-1] = 1
                samples.append(tuple(map(tuple, a)))
            for sample, matrix in enumerate(samples):
                owner = Pool()._matrix(matrix)
                plan = Plan(owner)
                if sample >= 3:
                    self.assertLessEqual(len(plan.modulus), 3)
                for count in (0, 1, 2, 7, 64, 257):
                    self.assertEqual(rows(plan.power(count)), binary_power(matrix, count))
                snapshot = plan.snapshot(lambda m: m.identity)
                self.assertEqual(snapshot[0], 2)
                index = {m.identity: m for m in owner.pool._matrices.values()}
                loaded = restore(owner, index.__getitem__, tree_unpack(tree_pack(snapshot)))
                self.assertEqual(loaded.modulus, plan.modulus)
                self.assertEqual(rows(loaded.power(259)), binary_power(matrix, 259))

    def test_wide_permuted_nilpotent_and_huge_binomial_powers(self):
        rng = Random(20261022142)
        count = (1 << 8192)+31337
        for n in (7, 9, 12, 16):
            order = list(range(n))
            rng.shuffle(order)
            for root in (0, 1):
                matrix = [[root*int(i == j) for j in range(n)] for i in range(n)]
                for j in range(n-1):
                    matrix[order[j+1]][order[j]] = j+2
                matrix = tuple(map(tuple, matrix))
                owner = Pool()._matrix(matrix)
                plan = Plan(owner)
                self.assertEqual(len(plan.modulus), n)
                expected = [[0]*n for _ in range(n)]
                if root:
                    for j in range(n):
                        factor = 1
                        for i in range(j, n):
                            expected[order[i]][order[j]] = factor*comb(count, i-j)
                            factor *= i+2
                self.assertEqual(rows(plan.power(count)), tuple(map(tuple, expected)))
                self.assertEqual(len(plan.ladder), 1)

    def test_wide_scalar_snapshot_and_owner_validation(self):
        for root in (0, 1, 3):
            n = 7
            owner = Pool()._matrix(tuple(tuple(root*int(i == j) for j in range(n)) for i in range(n)))
            plan = Plan(owner)
            self.assertEqual(plan.modulus, (root,))
            self.assertEqual(plan.ladder, [])
            data = plan.snapshot(lambda matrix: matrix.identity)
            index = {m.identity: m for m in owner.pool._matrices.values()}
            loaded = restore(owner, index.__getitem__, data)
            self.assertEqual(rows(loaded.power(17)), binary_power(rows(owner), 17))
            self.assertEqual(merge_snapshots(data, data), data)
            for corrupt in ((2, (root+1,), data[2], ()),
                            (2, data[1], data[2], ((1,),)),
                            (1, data[1], data[2], ())):
                with self.assertRaises(ValueError):
                    restore(owner, index.__getitem__, corrupt)

    def test_wide_selector_and_sqlite_restore_without_recooking(self):
        for n in (8, 12):
            for weight in (1, 1 << 256):
                a = tuple(tuple(int(i == j)+(weight if j == i+1 else 0)
                                for j in range(n)) for i in range(n))
                owner = Pool()._matrix(a)
                self.assertEqual(selected(owner, 4096), n == 8)
                self.assertTrue(selected(owner, 16384))
        n = 8
        matrix = tuple(tuple(int(i//2 == j//2 and (i % 2 == 0 or j % 2 == 0))
                             for j in range(n)) for i in range(n))
        pool = Pool()
        owner = pool._matrix(matrix)
        answer = owner.power(4096)
        self.assertIn(owner.identity, pool._small_powers)
        self.assertEqual(len(pool._small_powers[owner.identity].modulus), 2)
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'build') as folder:
            path = Path(folder)/'wide.sqlite3'
            pool.save(path)
            with patch('d0_small_power._wide_basis', side_effect=AssertionError('recooked')):
                loaded = Pool(path)
                restored = loaded._matrix(matrix)
                self.assertEqual(rows(restored.power(4096)), rows(answer))
                self.assertEqual(rows(restored.power(4097)), binary_power(matrix, 4097))
                loaded.save(path)
                again = Pool(path)
                self.assertEqual(rows(again._matrix(matrix).power(4097)), binary_power(matrix, 4097))

    def test_weighted_tail_columns_share_one_large_cycle_power(self):
        n, count, gain = 7, 1024, (1 << 256)+29
        destinations = (0, 0, 1, 2, 3, 4, 5)
        weights = (gain, 3, 5, 7, 11, 13, 17)
        matrix = tuple(tuple(weights[j] if destinations[j] == i else 0
                             for j in range(n)) for i in range(n))
        exponents = []
        def recording_power(base, exponent):
            exponents.append(exponent)
            return scalar_power(base, exponent)
        with patch('d0_small_power.scalar_power', recording_power):
            actual = weighted_functional_power(Pool()._matrix(matrix), count)
        self.assertEqual(rows(actual), binary_power(matrix, count))
        self.assertEqual(sum(exponent > n for exponent in exponents), 1)

    def test_weighted_functional_graphs_and_huge_unit_cycles(self):
        rng = Random(2026102233)
        huge = (1 << 16384)+31337
        for n in range(2, 17):
            for rep in range(10):
                destinations = [rng.randrange(-1, n) for j in range(n)]
                weights = [rng.randrange(1, 32) for j in range(n)]
                matrix = tuple(tuple(weights[j] if destinations[j] == i else 0
                                     for j in range(n)) for i in range(n))
                pool = Pool()
                owner = pool._matrix(matrix)
                for count in (0, 1, 2, 17, 64, 257):
                    self.assertEqual(rows(weighted_functional_power(owner, count)),
                                     binary_power(matrix, count))
                self.assertFalse(getattr(pool, '_small_powers', {}))
            tail = n//2
            matrix = tuple(tuple((257 if j < tail else 1) if i == (j+1 if j < n-1 else tail) else 0
                                 for j in range(n)) for i in range(n))
            reduced = n+(huge-n) % lcm(*range(1, n+1))
            self.assertEqual(rows(weighted_functional_power(Pool()._matrix(matrix), huge)),
                             binary_power(matrix, reduced))
        matrix = ((2, 0, 0, 0), (1, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))
        self.assertIsNone(weighted_functional_power(Pool()._matrix(matrix), 129))
        for count in (True, -1, None, 1.5):
            with self.assertRaises(ValueError):
                weighted_functional_power(Pool()._identity(4), count)
    def test_exact_scalar_power(self):
        for base in range(258):
            for exponent in (0, 1, 2, 17, 64, 1024):
                self.assertEqual(scalar_power(base, exponent), pow(base, exponent))
        huge = (1 << 16384)+31337
        for base in (0, 1):
            self.assertEqual(scalar_power(base, huge), base)

    def test_functional_graph_powers_without_new_cache(self):
        rng = Random(2026102224)
        huge = (1 << 16384)+31337
        for n in (4, 5, 6):
            for _ in range(100):
                destinations = [rng.randrange(-1, n) for j in range(n)]
                matrix = tuple(tuple(int(destinations[j] == i) for j in range(n))
                               for i in range(n))
                pool = Pool()
                owner = pool._matrix(matrix)
                for count in (0, 1, 2, 3, 17, 64, 257, huge):
                    reduced = count if count < n else n+(count-n) % lcm(*range(1, n+1))
                    self.assertEqual(rows(functional_power(owner, count)), binary_power(matrix, reduced))
                self.assertFalse(getattr(pool, '_small_powers', {}))
        for matrix in (((2, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1)),
                       ((1, 0, 0, 0), (1, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1))):
            self.assertIsNone(functional_power(Pool()._matrix(matrix), huge))
    def test_random_and_degenerate_against_binary_oracle(self):
        rng = Random(2026102211)
        for n in (4, 5, 6):
            matrices = [identity(n), ((0,)*n,)*n,
                        tuple(tuple(int(j == i+1) for j in range(n)) for i in range(n)),
                        tuple(tuple(int(j == (i+1) % n) for j in range(n)) for i in range(n))]
            matrices += [tuple(tuple(rng.randrange(4) for _ in range(n)) for _ in range(n))
                         for _ in range(12)]
            for matrix in matrices:
                with self.subTest(width=n, matrix=matrix):
                    pool = Pool()
                    plan = Plan(pool._matrix(matrix))
                    for count in (0, 1, 2, 3, 5, 17, 64, 257, 1024):
                        self.assertEqual(rows(plan.power(count)), binary_power(matrix, count))
                    self.assertLessEqual(len(plan.ladder), 11)

    def test_enormous_exponents_without_scalar_ladder(self):
        for n in (4, 5, 6):
            unipotent = tuple(tuple(int(i == j)+int(j == i+1) for j in range(n))
                              for i in range(n))
            plan = Plan(Pool()._matrix(unipotent))
            for bits in (8193, 16385):
                count = (1 << (bits-1))+123
                with self.subTest(width=n, bits=bits):
                    self.assertEqual(rows(plan.power(count)),
                                     tuple(tuple(comb(count, j-i) if j >= i else 0
                                                 for j in range(n)) for i in range(n)))
                    self.assertEqual(len(plan.ladder), 1)
            for m in range(n):
                # The companion matrix obeys A^n=A^m, including a cycle with
                # an optional nilpotent tail. It tests the whole e_m family.
                matrix = tuple(tuple(int(j == i+1) if i < n-1 else int(j == m)
                                     for j in range(n)) for i in range(n))
                plan = Plan(Pool()._matrix(matrix))
                count = (1 << 16384)+321
                reduced = m+(count-m) % (n-m)
                self.assertEqual(rows(plan.power(count)), binary_power(matrix, reduced))
                self.assertEqual(len(plan.ladder), 1)
            nilpotent = tuple(tuple(int(j == i+1) for j in range(n)) for i in range(n))
            plan = Plan(Pool()._matrix(nilpotent))
            self.assertEqual(rows(plan.power((1 << 16384)+321)), ((0,)*n,)*n)
            self.assertEqual(len(plan.ladder), 1)

    def test_large_unipotent_and_expansive_powers(self):
        for n in (4, 5, 6):
            for matrix in (tuple(tuple(int(i == j)+int(j == i+1) for j in range(n))
                                 for i in range(n)),
                           tuple(tuple(int(i == j)+int(j == (i+1) % n) for j in range(n))
                                 for i in range(n))):
                plan = Plan(Pool()._matrix(matrix))
                answer = plan.power(65536)
                self.assertEqual(rows(answer), binary_power(matrix, 65536))
                self.assertEqual(answer.dot(tuple(range(n))),
                                 tuple(sum(a*b for a, b in zip(row, range(n)))
                                       for row in rows(answer)))

    def test_repeated_integer_root_without_scalar_ladder(self):
        rng = Random(2026102225)
        for n in (4, 5, 6):
            for root in (2, 3, 257):
                matrix = tuple(tuple(root if i == j else rng.randrange(5) if i < j else 0
                                     for j in range(n)) for i in range(n))
                plan = Plan(Pool()._matrix(matrix))
                for count in (n, 17, 64, 1024, 65536):
                    self.assertEqual(rows(plan.power(count)), binary_power(matrix, count))
                    self.assertEqual(len(plan.ladder), 1)

    def test_restore_and_merge_preserve_existing_ladder(self):
        matrix = ((1, 1, 0, 0), (0, 1, 1, 0), (0, 0, 1, 1), (1, 0, 0, 1))
        pool = Pool()
        owner = pool._matrix(matrix)
        plan = Plan(owner)
        plan.power(64)
        short = plan.snapshot(lambda m: m.identity)
        answer = plan.power(4096)
        long = tree_unpack(tree_pack(plan.snapshot(lambda m: m.identity)))
        self.assertEqual(merge_snapshots(short, long), long)
        self.assertEqual(merge_snapshots(long, short), long)
        index = {m.identity: m for m in pool._matrices.values()}
        counts = len(pool._matrices), len(pool._products)
        loaded = restore(owner, index.__getitem__, long)
        self.assertEqual((len(pool._matrices), len(pool._products)), counts)
        self.assertEqual(loaded.snapshot(lambda m: m.identity), long)
        with patch('d0_small_power._modulus', side_effect=AssertionError('recooking')):
            self.assertIs(loaded.power(4096), answer)
            self.assertEqual(loaded.snapshot(lambda m: m.identity), long)

    def test_tampered_basis_modulus_and_ladder_are_rejected(self):
        matrix = ((1, 1, 0, 0), (0, 1, 1, 0), (0, 0, 1, 1), (1, 0, 0, 1))
        pool = Pool()
        owner = pool._matrix(matrix)
        plan = Plan(owner)
        plan.power(64)
        data = plan.snapshot(lambda m: m.identity)
        index = {m.identity: m for m in pool._matrices.values()}
        wrong_basis = (owner.identity,)+data[2][1:]
        wrong_modulus = (data[1][0]+1,)+data[1][1:]
        last = data[3][-1]
        wrong_ladder = data[3][:-1]+((last[0]+1,)+last[1:],)
        for corrupt in ((1, data[1], wrong_basis, data[3]),
                        (1, wrong_modulus, data[2], data[3]),
                        (1, data[1], data[2], wrong_ladder),
                        (1, data[1], data[2], ())):
            with self.subTest(data=corrupt), self.assertRaises(ValueError):
                Plan.restore(owner, index.__getitem__, corrupt)
        with self.assertRaises(ValueError):
            merge_snapshots(data, (1, data[1], data[2], wrong_ladder))
        shorter = (1, data[1], data[2], data[3][:2])
        with self.assertRaises(ValueError):
            merge_snapshots(shorter, (1, data[1], data[2], wrong_ladder))
        foreign = Pool()._matrix(matrix)
        with self.assertRaises(ValueError):
            restore(foreign, index.__getitem__, data)

    def test_signed_square_and_steps_validation(self):
        rng = Random(2026102212)
        for n in (4, 5, 6):
            modulus = tuple(rng.randrange(-5, 6) for _ in range(n))
            for _ in range(100):
                left = tuple(rng.randrange(-100, 101) for _ in range(n))
                self.assertEqual(product_mod(left, left, modulus),
                                 product_mod(left, tuple(list(left)), modulus))
        for width in (0, 1, 2, 3, 17):
            with self.assertRaises(ValueError):
                Plan(Pool()._identity(width))
        plan = Plan(Pool()._identity(4))
        for count in (True, False, -1, 1.5, '17', None):
            with self.subTest(count=count), self.assertRaises(ValueError):
                plan.power(count)


if __name__ == '__main__':
    unittest.main()
