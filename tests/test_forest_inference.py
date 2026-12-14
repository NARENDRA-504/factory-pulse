import datetime as dt
import hashlib,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from api_server import health_model as health
from api_server.forest_inference import forest_scores

def model():
    return {'version':2,'features':list(health.FEATURES),'labels':['Critical','Normal','Suspect'],
            'ranges':{k:[0,10000] for k in health.FEATURES},'feature_importance':{},
            'trees':[{'left':[1,-1,-1],'right':[2,-1,-1],'feature':[0,-2,-2],
                      'threshold':[60,-2,-2],'probabilities':[[.3,.4,.3],[0,1,0],[.8,0,.2]]}]}

def scenario_model():
    return {'version':3,'features':list(health.SCENARIO_FEATURE_NAMES),
            'labels':['Critical','Normal','Suspect'],
            'ranges':{k:([0,1] if k=='temperature_available' else [0,10000])
                      for k in health.SCENARIO_FEATURE_NAMES},
            'imputation_values':{'temperature_c':47.5},'feature_importance':{},
            'trees':[{'left':[1,-1,-1],'right':[2,-1,-1],
                      'feature':[len(health.SCENARIO_FEATURE_NAMES)-1,-2,-2],
                      'threshold':[.5,-2,-2],
                      'probabilities':[[.3,.4,.3],[0,0,1],[0,1,0]]}]}

class ForestTests(unittest.TestCase):
    def test_prediction_and_invalid_numbers(self):
        values={k:20 for k in health.FEATURES}
        self.assertEqual(forest_scores(model(),values)['Normal'],1)
        values['temperature_c']=80
        self.assertEqual(forest_scores(model(),values)['Critical'],.8)
        for bad in [float('nan'),float('inf'),True,None]:
            values['temperature_c']=bad
            with self.assertRaises(ValueError):forest_scores(model(),values)

    def test_corrupt_artifact_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            m=Path(folder)/'model.json';r=Path(folder)/'evaluation.json'
            m.write_text(json.dumps(model()));r.write_text('{"model_sha256":"invalid"}')
            with patch.object(health,'SCENARIO_MODEL',Path(folder)/'scenario.json'), \
                 patch.object(health,'SCENARIO_REPORT',Path(folder)/'scenario-evaluation.json'), \
                 patch.object(health,'FOREST_MODEL',m),patch.object(health,'FOREST_REPORT',r):
                health.load_forest.cache_clear()
                health.load_scenario_forest.cache_clear()
                self.assertEqual(health.model_status()['status'],'unavailable')
        health.load_forest.cache_clear()
        health.load_scenario_forest.cache_clear()

    def test_full_runtime_deployment_and_stale_boundary(self):
        now=dt.datetime.now(dt.timezone.utc)
        rows=[dict(machine_id='MCH-001',reading_id=k,sensor_name=s,sensor_unit=u,
                   sensor_value=20.,data_quality='GOOD',timestamp=now.isoformat()) for k,(s,u) in health.FEATURES.items()]
        report={'model_name':'fixture_forest','training_source':'test only','validation':{},'test':{},
                'majority_test_accuracy':1,'trained_at_utc':now.isoformat(),'release_gate':{}}
        with tempfile.TemporaryDirectory() as folder:
            m=Path(folder)/'model.json';r=Path(folder)/'evaluation.json';raw=json.dumps(model()).encode()
            m.write_bytes(raw);report['model_sha256']=hashlib.sha256(raw).hexdigest();r.write_text(json.dumps(report))
            with patch.object(health,'SCENARIO_MODEL',Path(folder)/'scenario.json'), \
                 patch.object(health,'SCENARIO_REPORT',Path(folder)/'scenario-evaluation.json'), \
                 patch.object(health,'FOREST_MODEL',m),patch.object(health,'FOREST_REPORT',r):
                health.load_forest.cache_clear()
                health.load_scenario_forest.cache_clear()
                result=health.predict_machine(rows,now)
                self.assertEqual(result['classification'],'Normal');self.assertEqual(result['version'],2)
                self.assertFalse(result['alerts_enabled'])
                rows[0]['machine_status']='STOPPED'
                self.assertEqual(health.predict_machine(rows,now)['status'],'not_applicable')
                rows[0]['machine_status']='NORMAL'
                rows[0]['timestamp']=(now-dt.timedelta(seconds=31)).isoformat()
                self.assertEqual(health.predict_machine(rows,now)['status'],'insufficient_data')
                rows[0]['timestamp']=now.isoformat();rows[0]['machine_id']='MCH-002'
                self.assertEqual(health.predict_machine(rows,now)['status'],'insufficient_data')
        health.load_forest.cache_clear()
        health.load_scenario_forest.cache_clear()

    def test_scenario_model_handles_temperature_missing_and_rejects_other_missing_channels(self):
        now=dt.datetime.now(dt.timezone.utc)
        rows=[dict(machine_id='MCH-001',reading_id=feature,sensor_name=sensor,sensor_unit=unit,
                   sensor_value=20.,data_quality='GOOD',timestamp=now.isoformat())
              for feature,(sensor,unit) in health.SCENARIO_FEATURES.items()]
        temperature=next(row for row in rows if row['sensor_name']=='Temperature')
        temperature.update(sensor_value=None,data_quality='NOISY',
                           timestamp=(now-dt.timedelta(seconds=29)).isoformat())
        fixture=scenario_model()
        raw=json.dumps(fixture).encode()
        report={
            'model_name':'scenario_fixture','model_sha256':hashlib.sha256(raw).hexdigest(),
            'training_source':'test only','trained_at_utc':now.isoformat(),
            'evaluation_label':'fixture cross-validation','prediction_target':'fixture target',
            'notice':'fixture notice','release_gate':{},
            'cross_validation':{
                'out_of_fold':{'rows':1,'accuracy':1,'macro_f1':1,'recall':{},'precision':{},
                               'confusion_matrix':[[0,0,0],[0,1,0],[0,0,0]],
                               'matrix_order':list(health.LABELS)},
                'majority_baseline_accuracy':1,
            },
        }
        with tempfile.TemporaryDirectory() as folder:
            model_path=Path(folder)/'scenario.json';report_path=Path(folder)/'scenario-evaluation.json'
            model_path.write_bytes(raw)
            report_path.write_text(json.dumps(report))
            with patch.object(health,'SCENARIO_MODEL',model_path),patch.object(health,'SCENARIO_REPORT',report_path):
                health.load_scenario_forest.cache_clear()
                missing_result=health.predict_machine(rows,now)
                self.assertEqual(missing_result['classification'],'Suspect')
                self.assertEqual(missing_result['version'],3)
                temperature.update(sensor_value=20.,data_quality='GOOD',timestamp=now.isoformat())
                normal_result=health.predict_machine(rows,now)
                self.assertEqual(normal_result['classification'],'Normal')
                voltage=next(row for row in rows if row['sensor_name']=='Voltage')
                voltage.update(sensor_value=None,data_quality='NOISY')
                self.assertEqual(health.predict_machine(rows,now)['status'],'insufficient_data')
        health.load_scenario_forest.cache_clear()

if __name__=='__main__':unittest.main()
