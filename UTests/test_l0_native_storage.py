"""Exact native checks for compact clocks, large core equality and profiles."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import subprocess
import unittest

from d0_binary import tree_unpack
from l0_generic import GenericPlan
from test_l0_generic_wire import require_native_driver


def encoded_rows(rows):
    fields = []
    for row in rows:
        for role in row:
            fields.extend((len(role), *role))
    return fields


class NativeStorage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.executable = require_native_driver()

    def test_abstract_two_destinations(self):
        payload = []
        expected = []
        horizon = 16385
        for width in (64,65):
            fuel,bank,first,second,observer = 0,63,1,62,2
            for reverse in (False,True):
                source = (bank,fuel) if reverse else (fuel,bank)
                rows = ((source,(),(first,second)), ((first,),(),(observer,)),
                        ((second,),(),(bank,)))
                for bits in (1,65,257):
                    quantity = (1 << (bits-1))+1
                    for tied in (False,True):
                        for preset in range(4):
                            initial = [0]*width
                            initial[fuel] = quantity*(1 if tied else 5)
                            initial[bank] = quantity
                            initial[observer] = 1 << 1024
                            if preset == 1:
                                initial[first] = 1 << 1024
                            elif preset == 2:
                                initial[second] = 1 << 1024
                            elif preset == 3:
                                initial[second] = initial[fuel]-max(1,quantity//2)
                            payload.append(' '.join(map(str,(width,len(rows),5,0,65536,0,
                                                             *encoded_rows(rows)))))
                            for stop,mode in ((-1,0),(fuel,0),(bank,0),(fuel,1),(bank,1)):
                                values = initial.copy()
                                date = 0
                                found = stop >= 0 and not values[stop]
                                stable = False
                                while date < 40 and not found:
                                    before = values.copy()
                                    for sources,guards,targets in rows:
                                        amount = min(values[v] for v in sources)
                                        for v in sources:
                                            values[v] -= amount
                                        for v in targets:
                                            values[v] += amount
                                    date += 1
                                    found = stop >= 0 and not values[stop]
                                    if before == values:
                                        stable = True
                                        break
                                self.assertTrue(found or stable)
                                payload.append(' '.join(map(str,(horizon,stop,mode,*initial))))
                                expected.append((mode,date if found else horizon,tuple(values),found))
        process = subprocess.run([self.executable,'--batch-profile'],input='\n'.join(payload)+'\n',
                                 text=True,capture_output=True,timeout=30,check=False)
        self.assertEqual(process.returncode,0,process.stderr)
        lines = process.stdout.splitlines()
        self.assertEqual(len(lines),len(expected))
        for line,(mode,date,values,found) in zip(lines,expected):
            answer = tuple(map(int,line.split()))
            self.assertEqual(answer[0] == 0,found)
            if mode == 0 or found:
                self.assertEqual(answer[1],date)
            if mode == 0:
                self.assertEqual(answer[2:],values)

    def test_large_repeated_core_and_loaded_clocks(self):
        rows = (((0,1),(),(2,)), ((2,),(),(0,1)), ((3,),(),(5,6)),
                ((4,),(),(3,)), ((5,),(),(4,)))
        amount = (1 << 8192)+1
        horizon = (1 << 4096)+1
        initial = (amount,amount,0,amount,3*amount,0,1 << 100)
        expected = (amount,amount,0,3*amount,amount,0,
                    (1 << 100)+(2*horizon-1)*amount)
        fields = [7,len(rows),horizon,0,4,*encoded_rows(rows),*initial]
        result = subprocess.run([self.executable,'--protocol'],input=' '.join(map(str,fields))+'\n',
                                text=True,capture_output=True,timeout=30,check=False)
        self.assertEqual(result.returncode,0,result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[2],'1')
        actual = tuple(map(int,lines[0].split()))
        self.assertEqual(actual,(2,horizon,*expected))
        snapshot = tree_unpack(bytes.fromhex(lines[1]))
        restored = GenericPlan.restore(rows,7,snapshot)
        self.assertEqual(restored.run(initial,horizon,0).values,expected)
        self.assertEqual(restored.run_bounded(initial,horizon,0).status,'NEVER')

    def test_bounded_ledger_profiles(self):
        rows = (((0,1),(),(2,)), ((2,),(),(0,)), ((3,),(),(4,5)),
                ((4,),(),(3,)), ((5,),(),(3,)))
        initial = (1 << 256,3,0,1,0,0)
        payload = []
        expected = []
        for budget in (0,1 << 16,8 << 20):
            for forced in (0,1):
                payload.append(' '.join(map(str,(6,len(rows),12,forced,65536,budget,
                                                 *encoded_rows(rows)))))
                for stop in range(6):
                    values = list(initial)
                    date = 0
                    while date < 257 and values[stop]:
                        for source,guards,targets in rows:
                            if all(values[v] for v in guards):
                                q = min(values[v] for v in source)
                                for v in source:
                                    values[v] -= q
                                for v in targets:
                                    values[v] += q
                        date += 1
                    found = values[stop] == 0
                    for mode in (0,1):
                        payload.append(' '.join(map(str,(257,stop,mode,*initial))))
                        expected.append((mode,date,tuple(values),found))
        process = subprocess.run([self.executable,'--batch-profile'],input='\n'.join(payload)+'\n',
                                 text=True,capture_output=True,timeout=30,check=False)
        self.assertEqual(process.returncode,0,process.stderr)
        lines = process.stdout.splitlines()
        self.assertEqual(len(lines),len(expected))
        for line,(mode,date,values,found) in zip(lines,expected):
            answer = tuple(map(int,line.split()))
            self.assertEqual(answer[0] == 0,found)
            self.assertEqual(answer[1],date)
            if mode == 0:
                self.assertEqual(answer[2:],values)


if __name__ == '__main__':
    unittest.main()
