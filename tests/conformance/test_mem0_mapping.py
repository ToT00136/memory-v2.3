import copy,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from adapter import ABIError
from adapters.mem0_import import Mem0ImportAdapter,map_export

class Mem0MappingTests(unittest.TestCase):
 def setUp(self):
  self.payload={'results':[{'id':'external-1','memory':'A memory summary','user_id':'u','metadata':{'unknown':7}}]}
  self.binding={'external-1':{'accountScope':'a'*64,'chatKey':'wechat:private:99123401','subjectId':'c'*64}}
 def test_explicit_scope_mapping_and_no_fabricated_evidence(self):
  b=map_export(self.payload,self.binding);m=b['memories'][0]
  self.assertEqual(m['scope'],self.binding['external-1']);self.assertEqual(m['sourceRecords'],[])
  self.assertIsNone(m['generation']);self.assertIsNone(m['tombstones']);self.assertEqual(m['authority'],'unverified_external_export')
 def test_no_scope_inference_from_user_id(self):
  with self.assertRaises(ABIError) as ctx:map_export(self.payload,{})
  self.assertEqual(ctx.exception.code,'unsupported')
 def test_unknown_metadata_survives_logical_roundtrip(self):
  a=Mem0ImportAdapter(bindings=self.binding);a.import_data({'payload':self.payload})
  self.assertEqual(a.export_data({})['payload'],self.payload)
 def test_custom_projected_schema_is_unsupported(self):
  with self.assertRaises(ABIError) as ctx:map_export({'company':'Example'},self.binding)
  self.assertEqual(ctx.exception.code,'unsupported')
 def test_no_retrieval_emulator_or_runtime_certificate(self):
  a=Mem0ImportAdapter();self.assertFalse(a.capabilities()['runtimeConformanceClaim'])
  with self.assertRaises(ABIError) as ctx:a.recall({'query':'memory'})
  self.assertEqual(ctx.exception.code,'unsupported')

if __name__=='__main__':unittest.main(verbosity=2)
