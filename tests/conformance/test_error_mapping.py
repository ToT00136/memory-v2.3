"""Check observed error translations, without inventing native internal errors."""
import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from adapter import ABIError
from adapters.reference import ReferenceAdapter,MemoryServiceAdapter

class ErrorMappingTests(unittest.TestCase):
 def test_native_invalid_request_and_unsupported(self):
  a=ReferenceAdapter()
  try:
   with self.assertRaises(ABIError) as ctx:a.recall({'accountScope':'invalid','chatKey':'wechat:private:99123401','query':'fact'})
   self.assertEqual(ctx.exception.code,'invalid_request')
   with self.assertRaises(ABIError) as ctx:a.export_data({})
   self.assertEqual(ctx.exception.code,'unsupported')
  finally:a.close()
 def test_http_scope_denied_and_not_found(self):
  a=MemoryServiceAdapter()
  try:
   with self.assertRaises(ABIError) as ctx:a.recall({'accountScope':'b'*64,'chatKey':'wechat:private:99123401','subjectIds':['c'*64],'query':'fact'})
   self.assertEqual(ctx.exception.code,'scope_denied')
   with self.assertRaises(ABIError) as ctx:a.rpc('/export',{'accountScope':'a'*64,'chatKey':'wechat:private:99123401'})
   self.assertEqual(ctx.exception.code,'not_found')
  finally:a.close()

if __name__=='__main__':unittest.main(verbosity=2)
