import sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path.cwd().parent/'AI Simulator/backend'))
from fastapi.testclient import TestClient
from app.main import app,sim

class AssumptionsTests(unittest.TestCase):
    def test_validated_protected_configuration(self):
        with tempfile.TemporaryDirectory() as folder, patch('app.main.OPERATIONS_CONFIG',Path(folder)/'model.json'), patch('app.main.transmission_paused',return_value=False), patch.object(sim,'operations_assumptions',dict(motor_efficiency=.9,standby_kw=1.2,scrap_inr_per_part=0,downtime_inr_per_hour=0)):
            client=TestClient(app)
            with patch('app.main.api_key','test-key'):
                self.assertEqual(client.get('/api/v1/simulation/operations-assumptions').status_code,401)
                headers={'X-API-Key':'test-key'}
                self.assertEqual(client.post('/api/v1/simulation/operations-assumptions',json={'motor_efficiency':0},headers=headers).status_code,422)
                self.assertEqual(client.post('/api/v1/simulation/operations-assumptions',json={'scrap_inr_per_part':-1},headers=headers).status_code,422)
                self.assertEqual(client.post('/api/v1/simulation/operations-assumptions',json={'unknown':1},headers=headers).status_code,422)
                response=client.post('/api/v1/simulation/operations-assumptions',json={'motor_efficiency':.85,'scrap_inr_per_part':12,'downtime_inr_per_hour':240},headers=headers)
                self.assertEqual(response.status_code,200)
                self.assertEqual(client.get('/api/v1/simulation/operations-assumptions',headers=headers).json()['scrap_inr_per_part'],12)
                self.assertTrue((Path(folder)/'model.json').exists())

if __name__=='__main__':unittest.main()
