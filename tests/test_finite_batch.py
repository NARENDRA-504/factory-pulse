import tempfile,unittest,httpx
from pathlib import Path
from unittest.mock import patch
from app.database import db
from app import integration
from test_integration import FakeClient
class FiniteBatchTests(unittest.IsolatedAsyncioTestCase):
 async def test_only_selected_ids_are_batched_and_backlog_stays_paused(self):
  with tempfile.TemporaryDirectory() as directory,patch.object(db,'DB_PATH',Path(directory)/'test.db'),patch.object(integration,'DB_PATH',Path(directory)/'test.db'),patch.dict('os.environ',{'TELEMETRY_PUSH_ENABLED':'true','TELEMETRY_RECEIVER_URL':'http://127.0.0.1:8001/api/v1/telemetry','TELEMETRY_AUTH_HEADER':'X-Simulator-API-Key','TELEMETRY_API_KEY':'test-finite-batch-secret'},clear=True):
   db.initialize();integration.set_transmission_paused(True)
   def row(rid):return {'reading_id':rid,'timestamp':'2026-11-23T00:00:00+00:00','machine_id':'MCH-001','sensor_name':'RPM','sensor_value':2400,'sensor_unit':'RPM','machine_status':'NORMAL','data_quality':'GOOD','fault_mode':None}
   integration.enqueue_records([row('OLD'),row('NEW1'),row('NEW2')])
   response=httpx.Response(201,json={'accepted_reading_ids':['NEW1','NEW2']},request=httpx.Request('POST','http://receiver/telemetry/batch'))
   fake=FakeClient(response=response)
   await integration.deliver_selected_once(['NEW1','NEW2'],client_factory=lambda **kwargs:fake,prefer_batch=True)
   self.assertEqual(len(fake.calls),1);self.assertTrue(fake.calls[0][0].endswith('/batch'))
   self.assertEqual({r['reading_id'] for r in fake.calls[0][1]['json']['readings']},{'NEW1','NEW2'})
   self.assertEqual(integration.delivery_states(['OLD','NEW1','NEW2']),{'OLD':'PENDING','NEW1':'DELIVERED','NEW2':'DELIVERED'})
   self.assertTrue(integration.transmission_paused())
