import asyncio,copy,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from app import integration
from app.database import db
from app.simulator.engine import Simulator
from app.manual_scenarios import frame,LOOKUP,SCENARIOS,register
from test_integration import FakeClient,FakeResponse

class FrameTests(unittest.TestCase):
 def test_all_scenarios_have_relevant_values_and_preserve_counts(self):
  for scenario in SCENARIOS:
   engine=Simulator();engine.states['MCH-001']['running']=True;before=copy.deepcopy(engine.states['MCH-001'])
   rows=frame(engine,'MCH-001',scenario);by={r['sensor_name']:r for r in rows}
   self.assertEqual(len({r['reading_id'] for r in rows}),len(rows))
   for name,mode in scenario['signals'].items():
    row=by[name]
    if mode=='missing':self.assertIsNone(row['sensor_value']);self.assertEqual(row['data_quality'],'NOISY')
    elif mode=='high':self.assertGreater(row['sensor_value'],row['expected_max'])
    elif mode=='low':self.assertLess(row['sensor_value'],row['expected_min'])
   self.assertEqual(by['Good Parts']['sensor_value'],before['good_parts'])
   if by['RPM']['sensor_value'] and by['Torque']['sensor_value']:
    self.assertAlmostEqual(by['Motor Power']['sensor_value'],by['RPM']['sensor_value']*by['Torque']['sensor_value']/9550,delta=.1)

class ManualDeliveryTests(unittest.IsolatedAsyncioTestCase):
 async def test_manual_send_never_drains_old_queue_and_emergency_revokes_grant(self):
  with tempfile.TemporaryDirectory() as directory,patch.object(db,'DB_PATH',Path(directory)/'test.db'),patch.object(integration,'DB_PATH',Path(directory)/'test.db'),patch.dict('os.environ',{'TELEMETRY_PUSH_ENABLED':'true','TELEMETRY_RECEIVER_URL':'http://127.0.0.1:8001/api/v1/telemetry','TELEMETRY_AUTH_HEADER':'X-Simulator-API-Key','TELEMETRY_API_KEY':'test-manual-secret'},clear=True):
   db.initialize();integration.set_transmission_paused(True)
   old={'reading_id':'OLD','timestamp':'2026-11-12T00:00:00+00:00','machine_id':'MCH-001','sensor_name':'RPM','sensor_value':2400,'sensor_unit':'RPM','machine_status':'NORMAL','data_quality':'GOOD','fault_mode':None}
   new={**old,'reading_id':'NEW'};integration.enqueue_records([old,new])
   fake=FakeClient(response=FakeResponse(201))
   await integration.deliver_selected_once(['NEW'],client_factory=lambda **kwargs:fake)
   self.assertEqual([call[1]['json']['reading_id'] for call in fake.calls],['NEW'])
   self.assertEqual(integration.delivery_states(['OLD','NEW']),{'OLD':'PENDING','NEW':'DELIVERED'})
   self.assertTrue(integration.transmission_paused());revision=integration._stop_revision
   integration.set_transmission_paused(True);self.assertTrue(integration.delivery_blocked(revision))

class ScenarioApiTests(unittest.TestCase):
 def test_one_round_is_finite_scoped_and_preserves_paused_mode(self):
  sim=Simulator();original=copy.deepcopy(sim.states);saved=[];app=FastAPI()
  def machine(mid):
   from app.simulator.catalog import MACHINES
   if mid not in MACHINES:raise HTTPException(404,'Unknown machine')
   return MACHINES[mid]
  control=register(app,sim,lambda rows:saved.extend(rows),machine)
  async def deliver(ids, *, prefer_batch=False):return len(ids)
  with patch('app.manual_scenarios.transmission_paused',return_value=True),patch('app.manual_scenarios.deliver_selected_once',side_effect=deliver),patch('app.manual_scenarios.delivery_states',side_effect=lambda ids:{i:'DELIVERED' for i in ids}),TestClient(app) as client:
   self.assertEqual(client.get('/api/v1/simulation/scenarios?machine_id=BAD').status_code,404)
   self.assertEqual(client.post('/api/v1/simulation/scenarios/send',json={'machine_id':'MCH-001','scenario_id':'bad'}).status_code,422)
   result=client.post('/api/v1/simulation/scenarios/send',json={'machine_id':'MCH-001','scenario_id':'pressure_low'}).json()
   self.assertEqual(result['frames'],1);self.assertEqual(result['delivered'],len(saved));self.assertFalse(control.active)
   self.assertTrue(all(r['machine_id']=='MCH-001' for r in saved));self.assertEqual(sim.states,original)
   sim.states['MCH-002']['running']=True
   self.assertEqual(client.post('/api/v1/simulation/scenarios/send',json={'machine_id':'MCH-001','scenario_id':'normal'}).status_code,409)

 def test_receiver_unavailable_stops_60_second_test_after_first_round(self):
  sim=Simulator();saved=[];app=FastAPI()
  from app.simulator.catalog import MACHINES
  control=register(app,sim,lambda rows:saved.extend(rows),lambda mid:MACHINES[mid])
  async def deliver(ids, *, prefer_batch=False):return 0
  with patch('app.manual_scenarios.transmission_paused',return_value=True),patch('app.manual_scenarios.deliver_selected_once',side_effect=deliver),patch('app.manual_scenarios.delivery_states',side_effect=lambda ids:{i:'PENDING' for i in ids}),TestClient(app) as client:
   result=client.post('/api/v1/simulation/scenarios/send',json={'machine_id':'MCH-001','scenario_id':'temperature_high','duration_seconds':60}).json()
   self.assertEqual(result['frames'],1);self.assertEqual(result['pending'],len(saved));self.assertFalse(control.active)
   self.assertIn('Delivery incomplete',result['message'])

 def test_cancel_prevents_remaining_60_second_rounds(self):
  sim=Simulator();saved=[];app=FastAPI()
  from app.simulator.catalog import MACHINES
  control=register(app,sim,lambda rows:saved.extend(rows),lambda mid:MACHINES[mid])
  async def deliver(ids, *, prefer_batch=False):control.stop();return len(ids)
  with patch('app.manual_scenarios.transmission_paused',return_value=True),patch('app.manual_scenarios.deliver_selected_once',side_effect=deliver),patch('app.manual_scenarios.delivery_states',side_effect=lambda ids:{i:'DELIVERED' for i in ids}),TestClient(app) as client:
   result=client.post('/api/v1/simulation/scenarios/send',json={'machine_id':'MCH-001','scenario_id':'vibration_high','duration_seconds':60}).json()
   self.assertEqual(result['frames'],1);self.assertFalse(control.active);self.assertIn('stopped by user',result['message'])


class PhysicalProfileTests(unittest.TestCase):
 def test_low_faults_are_nonnegative_and_below_machine_bounds(self):
  for key in ('pressure_low','rpm_low','coolant_low','voltage_low'):
   e=Simulator();e.states['MCH-001']['running']=True
   for progress in (0,.25,.5,.75,1):
    rows={r['sensor_name']:r for r in frame(e,'MCH-001',LOOKUP[key],progress)}
    for name,mode in LOOKUP[key]['signals'].items():
     if mode=='low':
      self.assertGreaterEqual(rows[name]['sensor_value'],0)
      self.assertLess(rows[name]['sensor_value'],rows[name]['expected_min'])
 def test_fault_has_progression_and_preserves_derived_power(self):
  e=Simulator();e.states['MCH-001']['running']=True
  values=[]
  for progress in (0,.25,.5,.75,1):
   rows={r['sensor_name']:r for r in frame(e,'MCH-001',LOOKUP['torque_high'],progress)}
   values.append(rows['Torque']['sensor_value'])
   self.assertAlmostEqual(rows['Motor Power']['sensor_value'],rows['Torque']['sensor_value']*rows['RPM']['sensor_value']/9549,delta=.02)
   self.assertTrue(all(r['machine_status']=='CRITICAL' for r in rows.values()))
  self.assertGreater(values[-1],values[0])
