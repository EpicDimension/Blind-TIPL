"""Initial-zero proofs are implicit; persisted legacy proofs remain lossless."""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest

from d0 import Pool,Support
from test_d0 import first_zero_oracle
from test_d0_sqlite import BUILD,Native


class ZeroCacheTests(unittest.TestCase):
    def test_random_zero_dates_without_materializing_universal_proofs(self):
        rng=Random(20261022231)
        for n in range(1,9):
            for _ in range(8):
                matrix=tuple(tuple(rng.randrange(2)for _ in range(n))for _ in range(n))
                columns=tuple(sum(matrix[i][j]<<i for i in range(n))for j in range(n))
                support=Support(Pool(),columns,0)
                for v in range(n):self.assertEqual(support.first_zero(0,v),0)
                self.assertEqual(support.zeros,{})
                self.assertEqual(support.nodes,{})
                for mask in rng.sample(range(1<<n),min(32,1<<n)):
                    for v in range(n):
                        self.assertEqual(support.first_zero(mask,v),first_zero_oracle(matrix,mask,v))
                self.assertTrue(all(answer is None or answer>0 for answer in support.zeros.values()))

    def test_legacy_zero_entries_are_kept_through_native_sqlite(self):
        matrix=((0,1,0),(0,0,1),(1,0,0))
        with TemporaryDirectory(dir=BUILD)as folder:
            path=Path(folder)/'legacy_zero.sqlite3';pool=Pool();engine=pool.from_matrix(matrix)
            legacy={(0,v):0 for v in range(3)}
            engine.support.zeros.update(legacy)
            pool.save(path)
            with Native()as native:
                native.request('load '+str(path))
                handle=native.matrix(matrix)
                for v in range(3):self.assertEqual(native.request(f'firstzero {handle} 0 {v}')['step'],0)
                native.request('save '+str(path))
            loaded=Pool(path);support=loaded.from_matrix(matrix).support
            self.assertEqual(support.zeros,legacy)
            self.assertEqual(support.first_zero(6,0),0)
            self.assertEqual(support.zeros,legacy)
            self.assertIsNone(support.first_zero(7,0))
            for key,value in legacy.items():self.assertEqual(support.zeros[key],value)
            loaded.save(path)
            again=Pool(path).from_matrix(matrix).support
            self.assertEqual(again.zeros,support.zeros)


if __name__=='__main__':unittest.main()
