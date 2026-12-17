import unittest
from memory_statistics import _binom_two_sided, _holm, analyze, frontier
class StatisticsTests(unittest.TestCase):
 def test_exact_mcnemar_edges_and_symmetry(self):
  self.assertEqual(_binom_two_sided(0,0),1.0)
  self.assertAlmostEqual(_binom_two_sided(10,0),0.001953125)
  self.assertEqual(_binom_two_sided(10,2),_binom_two_sided(2,10))
 def test_holm_family_twelve(self):
  got=_holm([.01,.04],12);self.assertAlmostEqual(got[0],.12);self.assertAlmostEqual(got[1],.44)
 def test_pairs_and_delta(self):
  a=[{'id':str(i),'passed':i<3} for i in range(4)]
  b=[{'id':str(i),'passed':i!=0} for i in range(4)]
  r=analyze({'A0':a,'A1':b})[0];self.assertEqual((r['b'],r['c']), (1,1));self.assertEqual(r['delta_pp'],0)
  with self.assertRaises(ValueError): analyze({'A0':a,'A1':b[:-1]})
 def test_frontier_small_or_tied_has_no_knee(self):
  self.assertIsNone(frontier([{'contextChars':1,'passRate':.5},{'contextChars':2,'passRate':.6}])['knee'])
  r=frontier([{'contextChars':1,'passRate':.5},{'contextChars':2,'passRate':.7},{'contextChars':3,'passRate':.6}]);self.assertEqual(len(r['pareto']),2)
if __name__=='__main__':unittest.main()

