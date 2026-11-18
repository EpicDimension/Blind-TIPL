"""Exact private chained calls, coupled payloads and bounded affine periods."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from d0 import Pool
from hierarchy_feedback_ray import FeedbackPrefix, _prepare, feedback_ray
from pid import Call, decode, encode
from test_d0_sqlite import Native
from test_hierarchy import fixture, literal_hierarchy, native_query


def move(source,target,guards=()):
    return (source,), guards, (target,)


def shear(source,target,scratch):
    return (((source,),(),(target,scratch)),move(scratch,source))


class Tanda4CallsPeriods(unittest.TestCase):
    def test_shared_payload_state_and_stop(self):
        prefix=(*shear(2,0,3),*shear(6,4,7))
        calls=(Call(move(0,1),shear(8,9,10)),Call(move(4,5),shear(9,8,11)))
        raw=(*prefix,*calls,*shear(12,8,13))
        entry=(0,5,1,0,0,7,1,0,2,5,0,0,1,0)
        pid,program,values,names=fixture(raw,entry)
        with Native() as native:
            handle=native.request(f'analyze {pid} - - - -')['id']
            for T in (1,63,64,257,384):
                for stop in (None,names.index(0),names.index(8),names.index(9)):
                    want=literal_hierarchy(program,values,T,stop)
                    result=native_query(native,'applyl0' if stop is None else 'evaluatel0',handle,values,T,stop)
                    self.assertEqual(tuple(result['values']),want[0])
                    if stop is not None:
                        self.assertEqual((result['steps'],result['first_zero'],result['terminated']),want[1:])
                        date=native_query(native,'firstzerountil',handle,values,T,stop)
                        self.assertEqual(date['steps'] if date['status']=='FOUND' else None,want[2])

    def test_private_chain_state_and_stop(self):
        rng=Random(14435)
        depth=16
        a,b,g,h,output=32,33,34,35,36
        raw=(((a,b),(g,h),(output,)),)
        for level in reversed(range(depth)):
            raw=(Call(((2*level,),(),(2*level+1,) if level%3 else ()),raw),)
        with Native() as native:
            for block in (None,0,depth//2,depth-1,'guard'):
                entry=[rng.randrange(1,9) if i&1 else 1 for i in range(37)]
                entry[a:b+1]=21,13
                if type(block) is int:entry[2*block]=0
                if block=='guard':entry[h]=0
                pid,program,values,names=fixture(raw,entry)
                handle=native.request(f'analyze {pid} - - - -')['id']
                for stop in (names.index(0),names.index(2*(depth-1)),names.index(a),names.index(b),names.index(output)):
                    state,_,date,found=literal_hierarchy(program,values,2,stop)
                    for T in (2,(1<<96)+1):
                        expected=(state,date if found else T,date,found)
                        result=native_query(native,'evaluatel0',handle,values,T,stop)
                        self.assertEqual((tuple(result['values']),result['steps'],result['first_zero'],result['terminated']),expected)
                        date_result=native_query(native,'firstzerountil',handle,values,T,stop)
                        if date is not None:
                            self.assertEqual((date_result['status'],date_result['steps']),('FOUND',date))
                        else:
                            self.assertEqual(date_result['status'],'NEVER')

    def test_affine_period_phases_and_boundary_stop(self):
        period=3
        raw=(Call(((0,),(1,),(4,)),(move(1,2),)),move(2,1),
             move(8,11),move(9,8),move(10,9),move(11,10),
             ((5,6),(),(7,)),move(7,6))
        pid,names=encode(raw,index_to_name=True)
        program=decode(pid)
        events=[]
        for node in program:
            if isinstance(node,Call):
                events.extend(((1,node.header),(0,node.body[0]),(2,None)))
            else:
                events.append((0,node))
        body=_prepare(events)
        cap=(1<<96)+1
        initial={0:cap+11,1:1,5:cap,6:1,8:1}
        x=tuple(initial.get(v,0) for v in names)
        stop=names.index(5)
        with patch('hierarchy_feedback_ray._body',return_value=body):
            for T in (cap-1,cap,cap+1):
                for dates in (False,True):
                    state=list(x)
                    result=feedback_ray(None,None,state,T,stop,dates,lambda _:self.fail('unexpected fallback'))
                    self.assertIsNotNone(result)
                    if isinstance(result,FeedbackPrefix):
                        steps=result.steps
                        self.assertLess(steps,min(T,cap))
                    else:
                        steps,found,never=result
                        self.assertEqual((found,never),(T>=cap,False))
                        self.assertEqual(steps,min(T,cap))
                    if not dates or isinstance(result,FeedbackPrefix):
                        want=initial.copy()
                        want[0]-=steps
                        want[4]=steps
                        want[5]-=steps
                        want[8]=0
                        want[8+(-steps)%period]=1
                        self.assertEqual(state,[want.get(v,0) for v in names])

    def check_historical_alternation(self, run):
        pid=3444076349770118074715967255015836845401740578851
        for n in (1<<96,(1<<96)+1):
            entry=(0,3,0,2,0,n)
            expected=(0,2,0,3,3*(n//2)+2,0) if n&1 else (0,3,0,2,3*(n//2),0)
            self.assertEqual(run(pid, entry), (expected,1,1,True))

    def test_historical_alternation_at_96_bits(self):
        pool=Pool()

        def run(pid, entry):
            analysis=pool.analyze(pid)
            result=analysis.evaluate(entry,1,stop_variable=5)
            self.assertEqual(result.values,analysis.apply(entry))
            return result.values,result.steps,result.first_zero,result.terminated

        self.check_historical_alternation(run)

    def test_native_historical_alternation_at_96_bits(self):
        folder=Path(__file__).resolve().parents[1]/'build'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as directory:
            path=Path(directory)/'period.sqlite'
            source=Pool()

            def run(pid, entry):
                analysis=source.analyze(pid)
                reference=analysis.apply(entry)
                source.save(path)
                encoded=json.dumps(path.as_posix())
                with Native() as native:
                    native.request(f'loadselectedlearned 1 {pid} - - - - {encoded}')
                    identifier=native.request(f'analyze {pid} - - - -')['id']
                    state=native_query(native,'applyl0',identifier,entry,1)
                    result=native_query(native,'evaluatel0',identifier,entry,1,5)
                    date=native_query(native,'firstzerountil',identifier,entry,1,5)
                    self.assertEqual(result['values'],state['values'])
                    self.assertEqual(date,{'status':'FOUND','steps':1})
                    native.request('save '+encoded)
                self.assertEqual(Pool().load(path,programs=[pid]).analyze(pid).apply(entry),reference)
                return tuple(result['values']),result['steps'],result['first_zero'],result['terminated']

            self.check_historical_alternation(run)

    def test_native_stop_in_each_affine_period_phase(self):
        count=(1<<96)+1
        with Native() as native:
            for period in range(2,9):
                ring=tuple(range(8,8+period))
                scratch=ring[-1]+1
                rotation=(move(ring[0],scratch,(1,)),
                          *(move(b,a) for a,b in zip(ring,ring[1:])),move(scratch,ring[-1]))
                raw=(Call(((0,),(1,),(4,)),(move(1,2),)),move(2,1),*rotation,
                     ((5,6),(ring[0],),(7,)),move(7,6))
                for phase in range(1,period+1):
                    initial=[0]*(scratch+1)
                    initial[0]=period*count+20
                    initial[1]=initial[6]=initial[ring[phase%period]]=1
                    initial[5]=count
                    pid,program,values,names=fixture(raw,initial)
                    variable=names.index(5)
                    date=(count-1)*period+phase
                    at=initial.copy()
                    at[0]-=date
                    at[4]=date
                    at[5]=0
                    at[ring[phase%period]]=0
                    at[ring[0]]=1
                    expected=tuple(at[v] for v in names)
                    identifier=native.request(f'analyze {pid} - - - -')['id']
                    before=native_query(native,'firstzerountil',identifier,values,date-1,variable)
                    self.assertEqual(before,{'status':'UP_TO','steps':date-1})
                    after=native_query(native,'firstzerountil',identifier,values,date,variable)
                    self.assertEqual(after,{'status':'FOUND','steps':date})
                    result=native_query(native,'evaluatel0',identifier,values,date+1,variable)
                    self.assertEqual((tuple(result['values']),result['steps'],result['first_zero'],
                                      result['terminated']),(expected,date,date,True))
                    # Verify the closed-form first debit against the literal
                    # executor using the same phase and a one-unit reservoir.
                    initial[5]=1
                    short=tuple(initial[v] for v in names)
                    self.assertEqual(literal_hierarchy(program,short,period,variable)[2],phase)


if __name__=='__main__':
    unittest.main()
