"""Opt-in, sustained sensor alerts; never controls equipment or auto-closes incidents."""
import datetime as dt
import json
import math
import threading
import uuid
from pathlib import Path
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .health_model import predict_machine

PATH=Path(__file__).resolve().parents[1]/'.local/fault-policy.json'
UNITS={'RPM':'RPM','Temperature':'\u00b0C','Motor Temperature':'\u00b0C','Vibration':'mm/s','Pressure':'bar','Current':'A','Torque':'Nm','Coolant Flow':'L/min','Coolant Temperature':'\u00b0C'}
PHYSICAL=set(UNITS)


class FaultPolicy(BaseModel):
    enabled: bool=False
    ml_scenario_alerts_enabled: bool=False
    sustained_seconds: int=Field(default=30,ge=15,le=600)
    ml_sustained_seconds: int=Field(default=5,ge=5,le=600)
    ml_minimum_samples: int=Field(default=2,ge=2,le=60)
    minimum_samples: int=Field(default=3,ge=3,le=60)


class SustainedAlerts:
    def __init__(self):self.states={}
    def observe(self, rows, now, seconds=30, samples=3):
        due=[];seen=set()
        for r in rows:
            key=(r['machine_id'],r['sensor_name']);seen.add(key)
            stamp=dt.datetime.fromisoformat(str(r['timestamp']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=dt.timezone.utc)
            value=r['sensor_value'];low=r.get('expected_min');high=r.get('expected_max')
            bad=(r['sensor_name'] in PHYSICAL and r['data_quality']=='GOOD' and isinstance(value,(int,float))
                 and not isinstance(value,bool) and math.isfinite(value) and r.get('sensor_unit')==UNITS.get(r['sensor_name'])
                 and all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in (low,high)) and low<=high
                 and (value<low or value>high) and 0<=(now-stamp).total_seconds()<=30)
            if not bad:self.states.pop(key,None);continue
            previous=self.states.get(key)
            if previous and stamp<previous['last']:continue
            if not previous or (stamp-previous['last']).total_seconds()>30:
                previous={'first':stamp,'last':stamp,'samples':1};self.states[key]=previous
            elif stamp>previous['last']:
                previous['samples']+=1;previous['last']=stamp
            if previous['samples']>=samples and (stamp-previous['first']).total_seconds()>=seconds:due.append(r)
        for key in set(self.states)-seen:self.states.pop(key,None)
        return due


class SustainedMLScenarioAlerts:
    def __init__(self):self.states={}
    def observe(self, candidates, now, seconds=30, samples=3):
        due=[];seen=set();rank={'Suspect':1,'Critical':2}
        for candidate in candidates:
            key=(candidate['machine_id'],candidate['scenario'])
            seen.add(key)
            sample=dt.datetime.fromisoformat(candidate['latest_reading_at'].replace('Z','+00:00'))
            if sample.tzinfo is None:sample=sample.replace(tzinfo=dt.timezone.utc)
            previous=self.states.get(key)
            if previous and (now-previous['last_seen']).total_seconds()>30:
                previous=None
            if previous is None:
                previous={'first_seen':now,'last_seen':now,'last_sample':sample,'samples':1,
                          'classification':candidate['classification']}
                self.states[key]=previous
            else:
                previous['last_seen']=now
                if sample>previous['last_sample']:
                    previous['last_sample']=sample
                    previous['samples']+=1
                if rank[candidate['classification']]>rank[previous['classification']]:
                    previous['classification']=candidate['classification']
            if (previous['samples']>=samples and
                    (now-previous['first_seen']).total_seconds()>=seconds):
                due.append({**candidate,**previous})
        for key in set(self.states)-seen:self.states.pop(key,None)
        return due


def ml_scenario_candidates(rows,now):
    """Run shadow inference only on fresh, explicitly simulated fault scenarios."""
    grouped={}
    for row in rows:
        if row.get('data_provenance')!='SIMULATED':continue
        fault=str(row.get('fault_mode') or '').strip()
        if not fault.startswith('Scenario:'):continue
        scenario=fault.removeprefix('Scenario:').strip()
        if not scenario or scenario.lower()=='normal' or scenario.lower().startswith('normal '):continue
        grouped.setdefault(row['machine_id'],{}).setdefault(scenario,[]).append(row)
    candidates=[]
    for machine_id,scenarios in grouped.items():
        if len(scenarios)!=1:continue
        scenario,machine_rows=next(iter(scenarios.items()))
        prediction=predict_machine(machine_rows,now)
        if prediction.get('status')!='shadow_only' or prediction.get('classification') not in {'Suspect','Critical'}:
            continue
        candidates.append({'machine_id':machine_id,'scenario':scenario,
                           'classification':prediction['classification'],
                           'relative_scores':prediction.get('relative_scores',{}),
                           'latest_reading_at':prediction['latest_reading_at'],
                           'reading_ids':prediction.get('reading_ids',[]),
                           'outside_training_range':prediction.get('outside_training_range',[])})
    return candidates


def register(app,api):
    sql=api['_sql_text'];stop=threading.Event();tracker=SustainedAlerts();ml_tracker=SustainedMLScenarioAlerts();state={'status':'disabled','created':0,'ml_created':0}
    def policy():return FaultPolicy.model_validate_json(PATH.read_text()) if PATH.exists() else FaultPolicy()
    def scan():
        rule=policy()
        if not rule.enabled and not rule.ml_scenario_alerts_enabled:
            tracker.states.clear();ml_tracker.states.clear();state['status']='disabled';return
        with api['get_telemetry_engine']().connect() as c:
            reporter=c.execute(sql("SELECT id FROM users WHERE role IN ('Admin','Super Admin') AND is_active=1 ORDER BY id LIMIT 1")).scalar()
        if not reporter:state['status']='no_active_admin_reporter';return
        rows=[r.model_dump() for r in api['get_simulator_fleet_latest_readings'](user={'role':'Admin'})]
        now=api['_utcnow']()
        if rule.ml_scenario_alerts_enabled:
            candidates=ml_scenario_candidates(rows,now)
            for candidate in ml_tracker.observe(candidates,now,rule.ml_sustained_seconds,rule.ml_minimum_samples):
                machine=api['resolve_canonical_machine'](candidate['machine_id'])
                area='ML simulation alert: '+candidate['scenario']
                with api['get_telemetry_engine']().begin() as c:
                    machine_row=c.execute(sql('SELECT id FROM machines WHERE machine_code=:code FOR UPDATE'),{'code':machine['machineCode']}).scalar()
                    if machine_row is None:continue
                    existing=c.execute(sql("SELECT id FROM incidents WHERE machine_code=:code AND component_area=:area AND status<>'Closed' LIMIT 1"),{'code':machine['machineCode'],'area':area}).scalar()
                    if existing:continue
                    description=(f"Shadow model repeatedly classified the explicitly simulated '{candidate['scenario']}' scenario as "
                        f"{candidate['classification']} over at least {rule.ml_sustained_seconds}s and {rule.ml_minimum_samples} fresh observations. "
                        "This is simulated training data, not a physical diagnosis; model scores are uncalibrated and human review is required. "
                        "No equipment action was performed.")
                    result=c.execute(sql('''INSERT INTO incidents(incident_code,machine_code,reporter_id,severity,symptom_description,component_area,data_provenance,status,sensor_snapshot)
                        VALUES(:code,:machine,:reporter,:severity,:description,:area,'SIMULATED','Open',:snapshot)'''),
                        {'code':'INC-ML-'+uuid.uuid4().hex[:16].upper(),'machine':machine['machineCode'],'reporter':reporter,
                         'severity':'Critical' if candidate['classification']=='Critical' else 'High',
                         'description':description,'area':area,'snapshot':json.dumps(
                             [r for r in rows if r.get('machine_id')==candidate['machine_id'] and r.get('reading_id') in candidate['reading_ids']],default=str)})
                    api['_audit_insert'](c,employee_name='FactoryPulse ML scenario monitor',event_type='automatic_ml_scenario_incident_created',resource_type='incident',resource_id=str(result.lastrowid),details=description[:450])
                state['ml_created']+=1
        else:ml_tracker.states.clear()
        if rule.enabled:
            due_sensor_alerts=tracker.observe(rows,now,rule.sustained_seconds,rule.minimum_samples)
        else:
            tracker.states.clear();due_sensor_alerts=[]
        for r in due_sensor_alerts:
            machine=api['resolve_canonical_machine'](r['machine_id']);area='Automatic sensor alert: '+r['sensor_name']
            with api['get_telemetry_engine']().begin() as c:
                machine_row=c.execute(sql('SELECT id FROM machines WHERE machine_code=:code FOR UPDATE'),{'code':machine['machineCode']}).scalar()
                if machine_row is None:continue
                existing=c.execute(sql("SELECT id FROM incidents WHERE machine_code=:code AND component_area=:area AND status<>'Closed' LIMIT 1"),{'code':machine['machineCode'],'area':area}).scalar()
                if existing:continue
                description=f"{r['sensor_name']} remained outside configured {r['expected_min']}–{r['expected_max']} {r['sensor_unit']} for at least {rule.sustained_seconds}s. Latest value {r['sensor_value']} {r['sensor_unit']}. Review required; no diagnosis or equipment action was performed."
                result=c.execute(sql('''INSERT INTO incidents(incident_code,machine_code,reporter_id,severity,symptom_description,component_area,data_provenance,status,sensor_snapshot)
                    VALUES(:code,:machine,:reporter,:severity,:description,:area,'SIMULATED','Open',:snapshot)'''),
                    {'code':'INC-AUTO-'+uuid.uuid4().hex[:16].upper(),'machine':machine['machineCode'],'reporter':reporter,
                     'severity':'Critical' if r['machine_status']=='CRITICAL' else 'High','description':description,'area':area,'snapshot':json.dumps([r],default=str)})
                api['_audit_insert'](c,employee_name='FactoryPulse alert worker',event_type='automatic_incident_created',resource_type='incident',resource_id=str(result.lastrowid),details=description[:450])
            # Commit precedes visibility to the existing role-authorized incident polling.
            state['created']+=1
        state.update(status='monitoring',checked_at=now.isoformat())
    def worker():
        while not stop.wait(5):
            try:scan()
            except Exception as exc:state['status']='degraded_'+type(exc).__name__
            try:
                tmp=PATH.with_name('fault-worker.tmp');tmp.write_text(json.dumps(state));tmp.replace(PATH.with_name('fault-worker.json'))
            except OSError:pass
    @app.on_event('startup')
    def start():threading.Thread(target=worker,daemon=True,name='sustained-fault-monitor').start()
    @app.on_event('shutdown')
    def shutdown():stop.set()
    @app.get('/api/v1/admin/fault-policy')
    def get(user=Depends(api['require_roles'](['Admin']))):return {'policy':policy().model_dump(),'worker':state}
    @app.put('/api/v1/admin/fault-policy')
    def save(payload:FaultPolicy,request:Request,user=Depends(api['require_roles'](['Admin']))):
        with api['get_telemetry_engine']().begin() as c:
            api['_audit_insert'](c,employee_id=user['id'],employee_work_id=user['work_id'],employee_name=user['full_name'],role=user['role'],event_type='fault_policy_changed',request=request,resource_type='fault_policy',resource_id='physical_sensors',details=payload.model_dump_json())
        tmp=PATH.with_suffix('.tmp');tmp.write_text(payload.model_dump_json());tmp.replace(PATH)
        return {'saved':True}
