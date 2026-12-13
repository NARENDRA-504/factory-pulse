"""Finite machine-specific scenario frames; original telemetry receiver contract unchanged."""
import asyncio,copy,time,uuid
from datetime import datetime,timezone
from fastapi import HTTPException,Query
from pydantic import BaseModel,Field
from .simulator.engine import Simulator
from .simulator.catalog import MACHINES,SENSORS
from .integration import deliver_selected_once,delivery_states,transmission_paused,wait_for_delivery_idle,set_transmission_paused

SCENARIOS=[
 {'id':'normal','title':'Normal baseline','level':'Normal','signals':{}},
 {'id':'temperature_watch','title':'Temperature watch','level':'Suspect','signals':{'Temperature':'watch_high'}},
 {'id':'temperature_high','title':'Machine overheating','level':'Critical','signals':{'Temperature':'high'}},
 {'id':'motor_heat','title':'Motor overheating','level':'Critical','signals':{'Motor Temperature':'high','Current':'high'}},
 {'id':'vibration_watch','title':'Vibration watch','level':'Suspect','signals':{'Vibration':'watch_high'}},
 {'id':'vibration_high','title':'Severe vibration','level':'Critical','signals':{'Vibration':'high'}},
 {'id':'rpm_high','title':'Spindle overspeed','level':'Critical','signals':{'RPM':'high'}},
 {'id':'rpm_low','title':'Spindle underspeed','level':'Critical','signals':{'RPM':'low'}},
 {'id':'pressure_low','title':'Low hydraulic pressure','level':'Critical','signals':{'Pressure':'low'}},
 {'id':'pressure_high','title':'Excess hydraulic pressure','level':'Critical','signals':{'Pressure':'high'}},
 {'id':'coolant_low','title':'Coolant flow loss','level':'Critical','signals':{'Coolant Flow':'low','Coolant Temperature':'high'}},
 {'id':'coolant_hot','title':'Coolant overheating','level':'Critical','signals':{'Coolant Temperature':'high'}},
 {'id':'current_high','title':'Motor overcurrent','level':'Critical','signals':{'Current':'high'}},
 {'id':'voltage_low','title':'Supply undervoltage','level':'Critical','signals':{'Voltage':'low'}},
 {'id':'voltage_high','title':'Supply overvoltage','level':'Critical','signals':{'Voltage':'high'}},
 {'id':'torque_high','title':'Excess torque / load','level':'Critical','signals':{'Torque':'high'}},
 {'id':'thermal_vibration','title':'Combined heat and vibration','level':'Critical','signals':{'Temperature':'high','Vibration':'high'}},
 {'id':'sensor_missing','title':'Temperature sensor missing value','level':'Suspect','signals':{'Temperature':'missing'}},
]
LOOKUP={s['id']:s for s in SCENARIOS}

def frame(engine,machine_id,scenario,progress=1.0):
    """Bounded demonstration profiles, not OEM limits or a physical failure model.

    Keep original machine bounds/units. Vary fault severity over the finite test;
    low flow/pressure/RPM/voltage values never become physically negative.
    Derived shaft power and load are computed by the existing engine from the
    same emitted RPM/torque values, rather than independently invented values.
    """
    import math
    progress=max(0.0,min(1.0,float(progress)))
    specs=SENSORS[MACHINES[machine_id]['kind']];overrides={}
    for name,mode in scenario['signals'].items():
        if name not in specs:raise ValueError('Scenario requires a sensor not supported by this machine')
        spec=specs[name];low=spec['min'];high=spec['max'];span=high-low
        ripple=.004*math.sin(progress*math.pi*8)
        if mode=='missing':value=None
        elif mode=='watch_high':value=low+(.92+.045*progress+ripple)*span
        elif mode=='high':value=high+(.03+.12*progress+ripple)*span
        else:
            # Loss of supply/flow remains positive for a nonzero configured minimum.
            value=max(0.0,low*(.72-.32*progress+ripple))
        overrides[name]=value
    # Related load response stays inside limits unless the scenario explicitly
    # asks for an overcurrent. Avoid claiming an unrelated simultaneous failure.
    if scenario['id'] in ('torque_high','vibration_high','thermal_vibration') and 'Current' in specs:
        spec=specs['Current'];overrides['Current']=spec['min']+(.72+.12*progress)*(spec['max']-spec['min'])
    rows=engine.generate(machine_id,persist=False,elapsed_seconds=0,overrides=overrides)
    status={'Normal':'NORMAL','Suspect':'WARNING','Critical':'CRITICAL'}[scenario['level']]
    for row in rows:row['fault_mode']='Scenario: '+scenario['title'];row['machine_status']=status
    return rows

class ScenarioRequest(BaseModel):
    machine_id:str=Field(min_length=1,max_length=32)
    scenario_id:str=Field(min_length=1,max_length=64)
    duration_seconds:int=Field(default=0,ge=0,le=60)

class ScenarioControl:
    def __init__(self):self.revision=0;self.active=False;self.state={'active':False,'message':'Manual mode: no scenario running.'}
    def stop(self):self.revision+=1


def register(app,sim,persist,require_machine):
    control=ScenarioControl()
    @app.get('/api/v1/simulation/scenarios')
    def catalog(machine_id:str=Query(max_length=32)):
        machine=require_machine(machine_id);sensors=SENSORS[machine['kind']]
        return {'machine_id':machine_id,'scenarios':[s for s in SCENARIOS if all(name in sensors for name in s['signals'])],
                'note':'Simulated scenarios, not fault diagnoses. Single-sample mode updates readings; automatic incidents still require the receiver sustained-fault rule.'}
    @app.get('/api/v1/simulation/scenarios/status')
    def status():return control.state
    @app.post('/api/v1/simulation/scenarios/send')
    async def send(req:ScenarioRequest):
        require_machine(req.machine_id)
        scenario=LOOKUP.get(req.scenario_id)
        if not scenario:raise HTTPException(422,'Unknown scenario')
        if req.duration_seconds not in (0,60):raise HTTPException(422,'Choose a single sample (0) or a bounded 60-second test')
        if control.active:raise HTTPException(409,'A scenario is already running. Stop it or wait for completion.')
        if any(s['running'] or s['paused'] for s in sim.states.values()):raise HTTPException(409,'Stop all continuous streams before sending a finite scenario')
        if sim.states[req.machine_id]['maintenance']:raise HTTPException(409,'Complete this machine maintenance mode first')
        if not transmission_paused():raise HTTPException(409,'Use STOP ALL first so old queued readings remain paused')
        specs=SENSORS[MACHINES[req.machine_id]['kind']]
        if any(n not in specs for n in scenario['signals']):raise HTTPException(422,'This machine does not support the scenario sensors')
        revision=control.revision;control.active=True
        local=Simulator();baseline=local.states[req.machine_id]['values']
        local.states[req.machine_id]=copy.deepcopy(sim.states[req.machine_id]);local.states[req.machine_id].update(running=True,paused=False,maintenance=False,noise='OFF',fault=None,values=baseline)
        control.state={'active':True,'job_id':uuid.uuid4().hex,'machine_id':req.machine_id,'scenario_id':req.scenario_id,'title':scenario['title'],'level':scenario['level'],'duration_seconds':req.duration_seconds,'profile_note':'Time-compressed demonstration using configured machine ranges; not a physical diagnosis or OEM safety limit.','stored':0,'delivered':0,'pending':0,'failed':0,'frames':0,'started_at':datetime.now(timezone.utc).isoformat(),'last_readings':[]}
        start=time.monotonic();rounds=13 if req.duration_seconds else 1
        try:
            for index in range(rounds):
                while index and time.monotonic()-start<index*5:
                    if control.revision!=revision:break
                    await asyncio.sleep(.1)
                if control.revision!=revision:break
                rows=frame(local,req.machine_id,scenario,index/(rounds-1) if rounds>1 else 1.0)
                await asyncio.to_thread(persist,rows)
                if control.revision==revision:
                    await deliver_selected_once([r['reading_id'] for r in rows], prefer_batch=True)
                states=await asyncio.to_thread(delivery_states,[r['reading_id'] for r in rows])
                control.state['stored']+=len(rows);control.state['frames']+=1
                for key in ('delivered','pending','failed'):control.state[key]+=sum(s==key.upper() for s in states.values())
                control.state['last_readings']=[{k:r[k] for k in ('reading_id','machine_id','sensor_name','sensor_value','sensor_unit','data_quality','machine_status','fault_mode','timestamp')} for r in rows if r['sensor_name'] in scenario['signals'] or (not scenario['signals'] and r['sensor_name'] in ('RPM','Temperature'))]
                if any(s!='DELIVERED' for s in states.values()):
                    control.state['message']='Delivery incomplete; stopped generating. These new readings remain in the outbox; old backlog was not resumed.';break
            else:control.state['message']='Finite scenario completed. No continuous stream was started; background delivery stays paused.'
            if control.revision!=revision:control.state['message']='Scenario stopped by user; unsent readings retained.'
        except Exception:
            control.state['message']='Scenario stopped after a storage or delivery error. Check backend logs; no further samples will be generated.'
            raise HTTPException(503,'Scenario could not finish; no continuous stream was started')
        finally:
            control.active=False;control.state['active']=False;control.state['finished_at']=datetime.now(timezone.utc).isoformat()
        return control.state
    @app.post('/api/v1/simulation/scenarios/stop')
    async def stop():
        control.stop();set_transmission_paused(True);await wait_for_delivery_idle()
        return {'stopped':True,'message':'Finite scenario cancelled; any request already accepted by the receiver may have completed.'}
    return control
