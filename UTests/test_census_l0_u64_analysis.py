"""Distinct PID guarantees cannot be OR-folded independently per component."""
import sys as _sys
from pathlib import Path as _Path
for _p in (_Path(__file__).resolve().parent, _Path(__file__).resolve().parents[1]):
    if str(_p) not in _sys.path:
        _sys.path.insert(0, str(_p))
import unittest
from analyze_census_l0_u64 import signature_class,signature_guarantees,word_group,rejection_reason


class SignatureGuarantees(unittest.TestCase):
    def test_mixed_component_guarantees_do_not_cover_whole_program(self):
        flags=bytearray((0,1|2|8,1|4))
        self.assertEqual(signature_class((1,),flags),('ACCELERATION_ONLY',False))
        self.assertEqual(signature_class((2,),flags),('GLOBAL_DECISION_ONLY',False))
        self.assertEqual(signature_class((1,2),flags),('GENERAL_FINITE_T',True))

    def test_global_and_flat_are_separate_ands(self):
        flags=bytearray((0,1|2|4,1|2|4,1|4,1|8))
        self.assertEqual(signature_class((1,2),flags),('BOTH',False))
        self.assertEqual(signature_class((1,3),flags),('GLOBAL_DECISION_ONLY',False))
        self.assertEqual(signature_class((1,4),flags),('GENERAL_FINITE_T',False))

    def test_partial_signature_is_explicitly_unknown(self):
        self.assertIsNone(signature_class((1,2),bytearray((0,1|2|4,0))))
        for ids in ((),(0,),(1,1),(3,)):
            with self.assertRaises(ValueError):signature_class(ids,bytearray((0,1,0)))

    def test_numeric_provider_scope_is_validated(self):
        self.assertEqual(word_group(3,True,False),'FLAT_SCOPED')
        self.assertEqual(word_group(2,False,True),'GENERAL_GLOBAL')
        self.assertEqual(word_group(0,False,False),'GENERAL_NO_DOMAIN_FOUND')
        for row in ((0,True,False),(3,False,True),(1,False,False),(5,False,False)):
            with self.assertRaises(ValueError):word_group(*row)

    def test_global_scope_is_exact_without_control(self):
        domains=bytearray((0,1|4,1|4,1|8))
        control=bytearray((0,0,0,0))
        self.assertEqual(signature_guarantees((1,2),domains,control),(None,True,True))
        self.assertEqual(signature_guarantees((1,3),domains,control),(None,False,None))

    def test_no_numeric_domain_is_a_current_flat_rejection_without_graph(self):
        domains=bytearray((0,1|4,1))
        control=bytearray((0,0,0))
        self.assertEqual(signature_guarantees((1,2),domains,control),(False,False,False))

    def test_one_known_flat_rejection_decides_negative_acceleration(self):
        domains=bytearray((0,1|4,1|8))
        control=bytearray((0,0,1))
        self.assertEqual(signature_guarantees((1,2),domains,control),(False,False,False))
        control[2]=1|2|8
        self.assertEqual(signature_guarantees((1,2),domains,control),(None,False,None))
        control[1]=1|4
        self.assertEqual(signature_guarantees((1,2),domains,control),(False,False,False))

    def test_deferred_control_is_distinct_from_missing_numeric_domain(self):
        self.assertEqual(rejection_reason(0,False,'DEFERRED','CONTROL_LEAF_BUDGET',False),'NO_NUMERIC_DOMAIN_FOUND')
        self.assertEqual(rejection_reason(1,False,'DEFERRED','CONTROL_LEAF_BUDGET',False),'CONTROL_LEAF_BUDGET')
        self.assertEqual(rejection_reason(1,False,'CLOSED_NONFLAT','',False),'NONFLAT_CONTROL')


if __name__=='__main__':unittest.main()
