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
from .sensor_abnormality import (
    AnomalyAlertTracker,
    extract_machine_limits_map,
    query_fleet_abnormality_overview,
    resolve_validated_range,
)

PATH = Path(__file__).resolve().parents[1] / '.local/fault-policy.json'
UNITS = {
    'RPM': 'RPM', 'Temperature': '°C', 'Motor Temperature': '°C',
    'Vibration': 'mm/s', 'Pressure': 'bar', 'Current': 'A', 'Motor Load': '%',
    'Torque': 'Nm', 'Coolant Flow': 'L/min', 'Coolant Temperature': '°C',
}
PHYSICAL = set(UNITS)


class FaultPolicy(BaseModel):
    enabled: bool = False
    ml_scenario_alerts_enabled: bool = False
    sustained_seconds: int = Field(default=30, ge=15, le=600)
    ml_sustained_seconds: int = Field(default=5, ge=5, le=600)
    ml_minimum_samples: int = Field(default=2, ge=2, le=60)
    minimum_samples: int = Field(default=3, ge=3, le=60)
    multi_sensor_anomaly_alerts: bool = False
    cooldown_seconds: int = Field(default=900, ge=60, le=86400)
    recovery_samples: int = Field(default=3, ge=2, le=30)


class SustainedAlerts:
    def __init__(self):
        self.states = {}
        self.cooldowns = {}

    def observe(self, rows, now, seconds=30, samples=3, cooldown_seconds=0):
        due = []
        seen = set()
        for r in rows:
            key = (r['machine_id'], r['sensor_name'])
            seen.add(key)
            stamp = dt.datetime.fromisoformat(str(r['timestamp']).replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=dt.timezone.utc)
            value, low, high = r['sensor_value'], r.get('expected_min'), r.get('expected_max')
            bad = (
                r['sensor_name'] in PHYSICAL and r['data_quality'] == 'GOOD'
                and isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and r.get('sensor_unit') == UNITS.get(r['sensor_name'])
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in (low, high))
                and low <= high and (value < low or value > high)
                and 0 <= (now - stamp).total_seconds() <= 30
            )
            if not bad:
                self.states.pop(key, None)
                continue
            previous = self.states.get(key)
            if previous and stamp < previous['last']:
                continue
            if not previous or (stamp - previous['last']).total_seconds() > 30:
                previous = {'first': stamp, 'last': stamp, 'samples': 1}
                self.states[key] = previous
            elif stamp > previous['last']:
                previous['samples'] += 1
                previous['last'] = stamp
            if previous['samples'] >= samples and (stamp - previous['first']).total_seconds() >= seconds:
                last_alert = self.cooldowns.get(key)
                if cooldown_seconds and last_alert is not None and (now - last_alert).total_seconds() < cooldown_seconds:
                    continue
                if cooldown_seconds:
                    self.cooldowns[key] = now
                due.append(r)
        for key in set(self.states) - seen:
            self.states.pop(key, None)
        return due


class SustainedMLScenarioAlerts:
    def __init__(self):
        self.states = {}

    def observe(self, candidates, now, seconds=30, samples=3):
        due, seen = [], set()
        rank = {'Suspect': 1, 'Critical': 2}
        for candidate in candidates:
            key = (candidate['machine_id'], candidate['scenario'])
            seen.add(key)
            sample = dt.datetime.fromisoformat(candidate['latest_reading_at'].replace('Z', '+00:00'))
            if sample.tzinfo is None:
                sample = sample.replace(tzinfo=dt.timezone.utc)
            previous = self.states.get(key)
            if previous and (now - previous['last_seen']).total_seconds() > 30:
                previous = None
            if previous is None:
                previous = {
                    'first_seen': now, 'last_seen': now, 'last_sample': sample,
                    'samples': 1, 'classification': candidate['classification'],
                }
                self.states[key] = previous
            else:
                previous['last_seen'] = now
                if sample > previous['last_sample']:
                    previous['last_sample'] = sample
                    previous['samples'] += 1
                if rank[candidate['classification']] > rank[previous['classification']]:
                    previous['classification'] = candidate['classification']
            if previous['samples'] >= samples and (now - previous['first_seen']).total_seconds() >= seconds:
                due.append({**candidate, **previous})
        for key in set(self.states) - seen:
            self.states.pop(key, None)
        return due


def ml_scenario_candidates(rows, now):
    """Run shadow inference only on fresh, explicitly simulated fault scenarios."""
    grouped = {}
    for row in rows:
        if row.get('data_provenance') != 'SIMULATED':
            continue
        fault = str(row.get('fault_mode') or '').strip()
        if not fault.startswith('Scenario:'):
            continue
        scenario = fault.removeprefix('Scenario:').strip()
        if not scenario or scenario.lower() == 'normal' or scenario.lower().startswith('normal '):
            continue
        grouped.setdefault(row['machine_id'], {}).setdefault(scenario, []).append(row)
    candidates = []
    for machine_id, scenarios in grouped.items():
        if len(scenarios) != 1:
            continue
        scenario, machine_rows = next(iter(scenarios.items()))
        prediction = predict_machine(machine_rows, now)
        if prediction.get('status') != 'shadow_only' or prediction.get('classification') not in {'Suspect', 'Critical'}:
            continue
        candidates.append({
            'machine_id': machine_id, 'scenario': scenario,
            'classification': prediction['classification'],
            'relative_scores': prediction.get('relative_scores', {}),
            'latest_reading_at': prediction['latest_reading_at'],
            'reading_ids': prediction.get('reading_ids', []),
            'outside_training_range': prediction.get('outside_training_range', []),
        })
    return candidates


def register(app, api):
    sql = api['_sql_text']
    stop = threading.Event()
    tracker = SustainedAlerts()
    ml_tracker = SustainedMLScenarioAlerts()
    anomaly_tracker = AnomalyAlertTracker()
    state = {'status': 'disabled', 'created': 0, 'ml_created': 0, 'anomaly_created': 0}

    def policy():
        return FaultPolicy.model_validate_json(PATH.read_text()) if PATH.exists() else FaultPolicy()

    def create_incident(machine_code, reporter, severity, description, area, snapshot_rows,
                        *, code_prefix='INC-AUTO-', employee='FactoryPulse alert worker',
                        event='automatic_incident_created'):
        with api['get_telemetry_engine']().begin() as c:
            machine_row = c.execute(sql('SELECT id FROM machines WHERE machine_code=:code FOR UPDATE'), {'code': machine_code}).scalar()
            if machine_row is None:
                return False
            existing = c.execute(sql("SELECT id FROM incidents WHERE machine_code=:code AND component_area=:area AND status<>'Closed' LIMIT 1"), {'code': machine_code, 'area': area}).scalar()
            if existing:
                return False
            result = c.execute(sql('''INSERT INTO incidents(incident_code,machine_code,reporter_id,severity,symptom_description,component_area,data_provenance,status,sensor_snapshot)
                VALUES(:code,:machine,:reporter,:severity,:description,:area,'SIMULATED','Open',:snapshot)'''), {
                'code': code_prefix + uuid.uuid4().hex[:16].upper(), 'machine': machine_code,
                'reporter': reporter, 'severity': severity, 'description': description,
                'area': area, 'snapshot': json.dumps(snapshot_rows, default=str),
            })
            api['_audit_insert'](c, employee_name=employee, event_type=event,
                                 resource_type='incident', resource_id=str(result.lastrowid), details=description[:450])
            return True

    def scan():
        rule = policy()
        if not rule.enabled and not rule.ml_scenario_alerts_enabled:
            tracker.states.clear()
            tracker.cooldowns.clear()
            ml_tracker.states.clear()
            anomaly_tracker.reset()
            state['status'] = 'disabled'
            return
        with api['get_telemetry_engine']().connect() as c:
            reporter = c.execute(sql("SELECT id FROM users WHERE role IN ('Admin','Super Admin') AND is_active=1 ORDER BY id LIMIT 1")).scalar()
            limit_rows = c.execute(sql('SELECT machine_id,machine_code,operating_limits,sensor_configuration FROM machines')).mappings().all()
        if not reporter:
            state['status'] = 'no_active_admin_reporter'
            return
        now = api['_utcnow']()
        machine_limits_by_id = {
            mr['machine_id']: extract_machine_limits_map(mr.get('operating_limits'), mr.get('sensor_configuration'))
            for mr in limit_rows if mr.get('machine_id')
        }
        raw_fleet = api['get_simulator_fleet_latest_readings'](user={'role': 'Admin'})
        rows = []
        for item in raw_fleet:
            row = item.model_dump()
            resolved = resolve_validated_range(row['sensor_name'], machine_limits_by_id.get(row['machine_id'], {}), row)
            if resolved:
                row['expected_min'], row['expected_max'] = resolved['min'], resolved['max']
            rows.append(row)

        if rule.ml_scenario_alerts_enabled:
            for candidate in ml_tracker.observe(ml_scenario_candidates(rows, now), now,
                                                rule.ml_sustained_seconds, rule.ml_minimum_samples):
                machine = api['resolve_canonical_machine'](candidate['machine_id'])
                area = 'ML simulation alert: ' + candidate['scenario']
                description = (
                    f"Shadow model repeatedly classified the explicitly simulated '{candidate['scenario']}' scenario as "
                    f"{candidate['classification']} over at least {rule.ml_sustained_seconds}s and {rule.ml_minimum_samples} fresh observations. "
                    "This is simulated training data, not a physical diagnosis; model scores are uncalibrated and human review is required. "
                    "No equipment action was performed."
                )
                snapshot = [r for r in rows if r.get('machine_id') == candidate['machine_id'] and r.get('reading_id') in candidate['reading_ids']]
                if create_incident(machine['machineCode'], reporter,
                                   'Critical' if candidate['classification'] == 'Critical' else 'High',
                                   description, area, snapshot, code_prefix='INC-ML-',
                                   employee='FactoryPulse ML scenario monitor',
                                   event='automatic_ml_scenario_incident_created'):
                    state['ml_created'] += 1
        else:
            ml_tracker.states.clear()

        if rule.enabled:
            for row in tracker.observe(rows, now, rule.sustained_seconds, rule.minimum_samples,
                                       cooldown_seconds=rule.cooldown_seconds):
                machine = api['resolve_canonical_machine'](row['machine_id'])
                area = 'Automatic sensor alert: ' + row['sensor_name']
                description = (
                    f"{row['sensor_name']} remained outside configured {row['expected_min']}–{row['expected_max']} "
                    f"{row['sensor_unit']} for at least {rule.sustained_seconds}s. Latest value {row['sensor_value']} "
                    f"{row['sensor_unit']}. Review required; no diagnosis or equipment action was performed."
                )
                if create_incident(machine['machineCode'], reporter,
                                   'Critical' if row.get('machine_status') == 'CRITICAL' else 'High',
                                   description, area, [row]):
                    state['created'] += 1

            if rule.multi_sensor_anomaly_alerts:
                overview = query_fleet_abnormality_overview(
                    api['get_telemetry_engine'](), catalog=api['load_available_machine_master'](),
                    fleet_rows=rows, now=now, sql_fn=sql,
                )
                for machine_report in overview.get('machines', []):
                    patterns = anomaly_tracker.evaluate(
                        machine_id=machine_report['machine_id'],
                        patterns=machine_report.get('sensor_anomaly_analytics', []), now=now,
                        sustained_seconds=rule.sustained_seconds, minimum_samples=rule.minimum_samples,
                        recovery_samples=rule.recovery_samples, cooldown_seconds=rule.cooldown_seconds,
                    )
                    for pattern in patterns:
                        area = 'Sensor anomaly analytics: ' + pattern['pattern_code']
                        description = f"{pattern['abnormality_description']} Recommended inspection: {pattern['recommended_inspection']}"
                        if create_incident(machine_report['machine_code'], reporter,
                                           'High' if pattern.get('severity') == 'High' else 'Medium',
                                           description, area, [pattern]):
                            state['anomaly_created'] += 1
        else:
            tracker.states.clear()
            tracker.cooldowns.clear()
            anomaly_tracker.reset()
        state.update(status='monitoring', checked_at=now.isoformat())

    def worker():
        while not stop.wait(5):
            try:
                scan()
            except Exception as exc:
                state['status'] = 'degraded_' + type(exc).__name__
            try:
                tmp = PATH.with_name('fault-worker.tmp')
                tmp.write_text(json.dumps(state))
                tmp.replace(PATH.with_name('fault-worker.json'))
            except OSError:
                pass

    @app.on_event('startup')
    def start():
        threading.Thread(target=worker, daemon=True, name='sustained-fault-monitor').start()

    @app.on_event('shutdown')
    def shutdown():
        stop.set()

    @app.get('/api/v1/admin/fault-policy')
    def get(user=Depends(api['require_roles'](['Admin']))):
        return {'policy': policy().model_dump(), 'worker': state}

    @app.put('/api/v1/admin/fault-policy')
    def save(payload: FaultPolicy, request: Request, user=Depends(api['require_roles'](['Admin']))):
        with api['get_telemetry_engine']().begin() as c:
            api['_audit_insert'](c, employee_id=user['id'], employee_work_id=user['work_id'],
                                 employee_name=user['full_name'], role=user['role'],
                                 event_type='fault_policy_changed', request=request,
                                 resource_type='fault_policy', resource_id='physical_sensors',
                                 details=payload.model_dump_json())
        tmp = PATH.with_suffix('.tmp')
        tmp.write_text(payload.model_dump_json())
        tmp.replace(PATH)
        return {'saved': True}

