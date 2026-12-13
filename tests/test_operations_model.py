import sys, unittest
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent/'AI Simulator/backend'))
from app.simulator.engine import Simulator
from app.simulator.operations import advance, DEFAULTS, UNITS
from app.simulator.catalog import MACHINES

class ModelTests(unittest.TestCase):
    def setUp(self):
        self.s=Simulator();self.st=self.s.states['MCH-001'];self.st['running']=True
        self.machine=MACHINES['MCH-001'];self.config=dict(DEFAULTS,scrap_inr_per_part=20,downtime_inr_per_hour=360)
    def advance(self,dt,status='NORMAL',power=9):
        rows=advance(self.st,[{'sensor_name':'Motor Power','sensor_value':power,'data_quality':'GOOD'}],dt,status,self.machine,self.config)
        return {r['sensor_name']:r['sensor_value'] for r in rows}
    def test_time_energy_cost_and_baseline(self):
        self.st['good_parts']=100;self.st['scrap_parts']=7
        self.advance(0);self.st['good_parts']+=1;self.st['scrap_parts']+=1
        v=self.advance(360)
        self.assertEqual(v['Model Window Good'],1);self.assertEqual(v['Model Window Scrap'],1)
        self.assertEqual(v['Model Electrical Energy'],1);self.assertEqual(v['Model Scrap Cost'],20)
        self.st['paused']=True;v=self.advance(10,'IDLE')
        self.assertEqual(v['Model Run Time'],360);self.assertEqual(v['Model Planned Time'],370)
        self.assertEqual(v['Model Downtime Loss'],1)
    def test_missing_power_not_zero_and_unconfigured_costs(self):
        self.config=DEFAULTS;v=self.advance(10,power=None)
        self.assertIsNone(v['Model Electrical Energy']);self.assertIsNone(v['Model Scrap Cost'])
    def test_live_payload_profile(self):
        rows=self.s.generate('MCH-001',elapsed_seconds=5,persist=False)
        models=[r for r in rows if r['sensor_name'].startswith('Model ')]
        self.assertEqual(len(models),len(UNITS));self.assertEqual(len({r['reading_id'] for r in rows}),len(rows))
        self.assertEqual(next(r['sensor_value'] for r in models if r['sensor_name']=='Model Planned Time'),5)
    def test_reduced_pace(self):
        self.st['production_mode']='reduced_performance';v=self.advance(468)
        self.assertAlmostEqual(v['Model Ideal Time'],360,places=4)

if __name__=='__main__':unittest.main()
