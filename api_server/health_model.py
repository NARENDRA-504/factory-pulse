"""JSON-only health models. Inference is advisory; scenario incident policy is separate."""
import datetime as dt
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path
from .forest_inference import forest_scores

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / '.local/health-model/model.json'
REPORT = ROOT / '.local/health-model/evaluation.json'
DEFAULT_FOREST_MODEL = ROOT / '.local/health-model-v2/model.json'
DEFAULT_FOREST_REPORT = ROOT / '.local/health-model-v2/evaluation.json'
FOREST_MODEL = DEFAULT_FOREST_MODEL
FOREST_REPORT = DEFAULT_FOREST_REPORT
PORTABLE_FOREST_MODEL = ROOT / 'deploy/artifacts/health-model-v2/model.json'
PORTABLE_FOREST_REPORT = ROOT / 'deploy/artifacts/health-model-v2/evaluation.json'
SCENARIO_MODEL = ROOT / '.local/health-model-v3/model.json'
SCENARIO_REPORT = ROOT / '.local/health-model-v3/evaluation.json'
FEATURES = {
    'temperature_c': ('Temperature', '°C'), 'vibration': ('Vibration', 'mm/s'),
    'spindle_rpm': ('RPM', 'RPM'), 'motor_current_a': ('Current', 'A'),
    'motor_load_pct': ('Motor Load', '%'), 'pressure_bar': ('Pressure', 'bar'),
    'coolant_flow_l_min': ('Coolant Flow', 'L/min'),
}
SCENARIO_FEATURES = {
    'temperature_c': ('Temperature', '°C'), 'motor_temperature_c': ('Motor Temperature', '°C'),
    'vibration': ('Vibration', 'mm/s'), 'spindle_rpm': ('RPM', 'RPM'),
    'motor_current_a': ('Current', 'A'), 'motor_load_pct': ('Motor Load', '%'),
    'voltage_v': ('Voltage', 'V'), 'pressure_bar': ('Pressure', 'bar'),
    'coolant_flow_l_min': ('Coolant Flow', 'L/min'),
    'coolant_temperature_c': ('Coolant Temperature', '°C'),
}
SCENARIO_FEATURE_NAMES = (*SCENARIO_FEATURES, 'temperature_available')
LABELS = ('Normal', 'Suspect', 'Critical')


def resolve_forest_paths():
    """Return active model and evaluation paths while preserving test patches."""
    if FOREST_MODEL != DEFAULT_FOREST_MODEL or FOREST_REPORT != DEFAULT_FOREST_REPORT:
        return FOREST_MODEL, FOREST_REPORT, 'configured_path'
    if FOREST_MODEL.exists() and FOREST_REPORT.exists():
        return FOREST_MODEL, FOREST_REPORT, 'local_runtime'
    if PORTABLE_FOREST_MODEL.exists() and PORTABLE_FOREST_REPORT.exists():
        return PORTABLE_FOREST_MODEL, PORTABLE_FOREST_REPORT, 'deploy_artifacts'
    return FOREST_MODEL, FOREST_REPORT, 'missing'


def _relative_artifact_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


@lru_cache(maxsize=4)
def load_forest(model_stamp, report_stamp, model_path_str=None, report_path_str=None):
    model_path = Path(model_path_str) if model_path_str else FOREST_MODEL
    report_path = Path(report_path_str) if report_path_str else FOREST_REPORT
    raw = model_path.read_bytes()
    if len(raw) > 15_000_000:
        raise ValueError('Model exceeds size bound')
    report = json.loads(report_path.read_text(encoding='utf-8'))
    model = json.loads(raw)
    if hashlib.sha256(raw).hexdigest() != report['model_sha256']:
        raise ValueError('Model checksum mismatch')
    if model.get('version') != 2 or model.get('features') != list(FEATURES) or set(model.get('labels', [])) != set(LABELS):
        raise ValueError('Feature contract mismatch')
    forest_scores(model, {k: sum(model['ranges'][k]) / 2 for k in FEATURES})
    return model, report


def forest_bundle():
    model_path, report_path, _source = resolve_forest_paths()
    return load_forest(
        model_path.stat().st_mtime_ns,
        report_path.stat().st_mtime_ns,
        str(model_path),
        str(report_path),
    )

@lru_cache(maxsize=2)
def load_scenario_forest(model_stamp, report_stamp):
    raw = SCENARIO_MODEL.read_bytes()
    if len(raw) > 15_000_000:
        raise ValueError('Model exceeds size bound')
    report = json.loads(SCENARIO_REPORT.read_text(encoding='utf-8'))
    model = json.loads(raw)
    if hashlib.sha256(raw).hexdigest() != report['model_sha256']:
        raise ValueError('Model checksum mismatch')
    if model.get('version') != 3 or model.get('features') != list(SCENARIO_FEATURE_NAMES) or set(model.get('labels', [])) != set(LABELS):
        raise ValueError('Scenario model feature contract mismatch')
    imputation = model.get('imputation_values', {})
    if not isinstance(imputation.get('temperature_c'), (int, float)) or not math.isfinite(imputation['temperature_c']):
        raise ValueError('Scenario model imputation contract mismatch')
    forest_scores(model, {k: sum(model['ranges'][k]) / 2 for k in SCENARIO_FEATURE_NAMES})
    return model, report


def scenario_forest_bundle():
    return load_scenario_forest(SCENARIO_MODEL.stat().st_mtime_ns, SCENARIO_REPORT.stat().st_mtime_ns)


def scores(model, values):
    if list(model['features']) != list(FEATURES):
        raise ValueError('Feature contract mismatch')
        raise ValueError('All finite numeric features are required')
    result = {}
    for label in LABELS:
        p = model['classes'][label]
        result[label] = math.log(p['prior']) + sum(
            -0.5 * (math.log(2 * math.pi * max(p['variance'][k], 1e-6)) + (values[k] - p['mean'][k]) ** 2 / max(p['variance'][k], 1e-6))
            for k in FEATURES
        )
    offset = max(result.values())
    prob = {k: math.exp(v - offset) for k, v in result.items()}
    total = sum(prob.values())
    return {k: v / total for k, v in prob.items()}


@lru_cache(maxsize=2)
def load_model(mtime):
    raw = MODEL.read_bytes()
    if len(raw) > 100000:
        raise ValueError('Model exceeds size limit')
    model = json.loads(raw)
    report = json.loads(REPORT.read_text(encoding='utf-8'))
    if hashlib.sha256(raw).hexdigest() != report['model_sha256']:
        raise ValueError('Model checksum mismatch')
    return model, report


def model_status():
    model_path, report_path, artifact_source = resolve_forest_paths()
    try:
        if SCENARIO_MODEL.exists():
            model, r = scenario_forest_bundle()
            test = r['cross_validation']['out_of_fold']
            return {
                'status': 'shadow_only', 'model': r['model_name'], 'version': 3,
                'training_source': r['training_source'], 'validation': r['cross_validation'],
                'test': test, 'majority_test_accuracy': r['cross_validation']['majority_baseline_accuracy'],
                'trained_at_utc': r['trained_at_utc'], 'model_sha256': r['model_sha256'],
                'release_gate': r['release_gate'], 'alerts_enabled': False,
                'evaluation_label': r['evaluation_label'], 'feature_importance': model['feature_importance'],
                'notice': r['notice'],
            }
        if model_path.exists() and report_path.exists():
            model, r = load_forest(
                model_path.stat().st_mtime_ns, report_path.stat().st_mtime_ns,
                str(model_path), str(report_path),
            )
            return {
                'status': 'shadow_only', 'model': r['model_name'], 'version': 2,
                'training_source': r['training_source'], 'validation': r['validation'],
                'test': r['test'], 'majority_test_accuracy': r['majority_test_accuracy'],
                'trained_at_utc': r['trained_at_utc'], 'model_sha256': r['model_sha256'],
                'release_gate': r['release_gate'], 'alerts_enabled': False,
                'feature_importance': model['feature_importance'], 'training_ranges': model.get('ranges', {}),
                'artifact_source': artifact_source, 'artifact_path': _relative_artifact_path(model_path),
                'evaluation_path': _relative_artifact_path(report_path),
                'fallback_v1_available': MODEL.exists() and REPORT.exists(),
                'limitations': r.get('limitations', []),
                'notice': 'Trained seven-sensor early-warning model deployed in advisory monitoring mode. Synthetic-data validation only; predictions do not authorize equipment operation.',
            }
        if MODEL.exists() and REPORT.exists():
            _, r = load_model(MODEL.stat().st_mtime_ns)
            return {
                'status': 'shadow_only', 'model': 'Gaussian Naive Bayes', 'version': 1,
                'training_source': 'fictional practice dataset', 'validation': r['validation'],
                'test': r['test'], 'majority_test_accuracy': r['majority_test_accuracy'],
                'trained_at_utc': r['trained_at_utc'], 'alerts_enabled': False,
                'artifact_source': 'v1_fallback', 'artifact_path': _relative_artifact_path(MODEL),
                'evaluation_path': _relative_artifact_path(REPORT), 'fallback_v1_available': True,
                'notice': 'Research baseline only. No real-machine validation, calibrated risk or failure diagnosis is claimed. An administrator may separately enable incident creation for sustained, explicitly simulated scenarios only.',
            }
        return {
            'status': 'unavailable', 'alerts_enabled': False, 'artifact_source': artifact_source,
            'artifact_path': _relative_artifact_path(model_path),
            'evaluation_path': _relative_artifact_path(report_path), 'fallback_v1_available': False,
            'notice': 'Model artifacts missing or unreadable; verify health-model-v2 checksum and files.',
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
        return {
            'status': 'unavailable', 'alerts_enabled': False, 'artifact_source': artifact_source,
            'artifact_path': _relative_artifact_path(model_path), 'error': type(exc).__name__,
            'notice': 'Train and verify the local practice baseline first.',
        }


def predict_machine(rows, now, *, stale_seconds: int = 30, alignment_seconds: int = 5):
    result = _predict_machine(rows, now, stale_seconds=stale_seconds, alignment_seconds=alignment_seconds)
    result['checked_at'] = now.isoformat()
    result['max_reading_age_seconds'] = stale_seconds
    result['max_alignment_seconds'] = alignment_seconds
    status = model_status()
    result.setdefault('version', status.get('version'))
    result.setdefault('model', status.get('model'))
    result.setdefault('model_sha256', status.get('model_sha256'))
    result.setdefault('artifact_source', status.get('artifact_source'))
    result['advisory_only'] = True
    result['alerts_enabled'] = False
    return result


def _predict_machine(rows, now, *, stale_seconds: int = 30, alignment_seconds: int = 5):
    status = model_status()
    if status['status'] == 'unavailable':
        return dict(status)
    if len({r.get('machine_id') for r in rows if r.get('machine_id')}) > 1:
        return {
            'status': 'insufficient_data',
            'alerts_enabled': False,
            'validation_reasons': {'batch': 'mixed_machine_ids'},
            'notice': 'A prediction must contain one authorized machine only.',
        }
    by_sensor = {}
    for r in rows:
        name = r.get('sensor_name')
        if name not in by_sensor or str(r.get('timestamp', '')) > str(by_sensor[name].get('timestamp', '')):
            by_sensor[name] = r
    if any(r.get('machine_status') in {'STOPPED', 'MAINTENANCE'} for r in by_sensor.values()):
        return {
            'status': 'not_applicable', 'alerts_enabled': False,
            'notice': 'Machine is stopped or in maintenance. The early-warning model is not used to clear an existing stop or authorize restart.',
        }
    if status.get('version') == 3:
        model, report = scenario_forest_bundle()
        missing, values, stamps, ids = [], {}, [], []
        temperature_available = 1.0
        for key, (sensor, unit) in SCENARIO_FEATURES.items():
            r = by_sensor.get(sensor, {})
            try:
                stamp = dt.datetime.fromisoformat(str(r['timestamp']).replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=dt.timezone.utc)
                value = r.get('sensor_value')
                temp_missing = key == 'temperature_c' and r.get('data_quality') == 'NOISY' and value is None
                if r.get('sensor_unit') != unit or not 0 <= (now - stamp).total_seconds() <= 30:
                    raise ValueError()
                if temp_missing:
                    values[key] = model['imputation_values'][key]
                    temperature_available = 0.0
                    ids.append(r.get('reading_id'))
                    continue
                if r.get('data_quality') == 'GOOD' and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                    values[key] = value
                else:
                    raise ValueError()
                stamps.append(stamp)
                ids.append(r.get('reading_id'))
            except (KeyError, ValueError, TypeError):
                missing.append(sensor)
        if missing or (stamps and (max(stamps) - min(stamps)).total_seconds() > 5):
            return {
                'status': 'insufficient_data', 'missing_or_invalid_sensors': missing, 'alerts_enabled': False,
                'notice': 'Requires all ten fresh, correctly unit-labeled Simulator channels; only an explicit missing Temperature value is modeled as a Suspect signal.',
            }
        values['temperature_available'] = temperature_available
        probabilities = forest_scores(model, values)
        return {
            'status': 'shadow_only', 'classification': max(probabilities, key=probabilities.get),
            'relative_scores': probabilities, 'model': status.get('model'), 'version': 3,
            'prediction_target': report['prediction_target'], 'review_required': True,
            'outside_training_range': [k for k, v in values.items() if not model['ranges'][k][0] <= v <= model['ranges'][k][1]],
            'reading_ids': ids, 'latest_reading_at': max(stamps).isoformat(), 'alerts_enabled': False,
            'notice': status['notice'],
        }
    missing = []
    validation_reasons = {}
    values = {}
    stamps = []
    ids = []
    sensor_inputs = {}
    for key, (sensor, unit) in FEATURES.items():
        r = by_sensor.get(sensor)
        if not r:
            missing.append(sensor)
            validation_reasons[sensor] = 'missing_channel'
            continue
        try:
            stamp = dt.datetime.fromisoformat(str(r['timestamp']).replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=dt.timezone.utc)
        except (KeyError, ValueError, TypeError):
            missing.append(sensor)
            validation_reasons[sensor] = 'invalid_timestamp'
            continue

        age_s = (now - stamp).total_seconds()
        if age_s < 0:
            missing.append(sensor)
            validation_reasons[sensor] = 'future_timestamp'
            continue
        if age_s > stale_seconds:
            missing.append(sensor)
            validation_reasons[sensor] = f'stale_reading_{round(age_s, 1)}s'
            continue
        if r.get('data_quality') != 'GOOD':
            missing.append(sensor)
            validation_reasons[sensor] = f"quality_{r.get('data_quality') or 'unknown'}"
            continue
        if r.get('sensor_unit') != unit:
            missing.append(sensor)
            validation_reasons[sensor] = f"unit_mismatch_{r.get('sensor_unit')}_expected_{unit}"
            continue
        value = r.get('sensor_value')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            missing.append(sensor)
            validation_reasons[sensor] = 'non_numeric_or_nan'
            continue
        values[key] = float(value)
        stamps.append(stamp)
        ids.append(r.get('reading_id'))
        sensor_inputs[key] = {
            'sensor_name': sensor,
            'sensor_unit': unit,
            'value': float(value),
            'timestamp': stamp.isoformat(),
            'reading_id': r.get('reading_id'),
        }

    alignment_span_s = round((max(stamps) - min(stamps)).total_seconds(), 3) if len(stamps) >= 2 else 0.0
    if not missing and stamps and alignment_span_s > alignment_seconds:
        validation_reasons['_alignment'] = f'window_exceeded_{alignment_span_s}s_max_{alignment_seconds}s'
        return {
            'status': 'insufficient_data',
            'missing_or_invalid_sensors': missing,
            'validation_reasons': validation_reasons,
            'alignment_span_seconds': alignment_span_s,
            'alerts_enabled': False,
            'notice': f'Sensor channels misaligned by {alignment_span_s}s (max {alignment_seconds}s).',
        }
    if missing:
        return {
            'status': 'insufficient_data',
            'missing_or_invalid_sensors': missing,
            'validation_reasons': validation_reasons,
            'alerts_enabled': False,
            'notice': f'Requires all seven GOOD, correctly unit-labeled readings within {stale_seconds}s, aligned within {alignment_seconds}s.',
        }

    try:
        if status.get('version') == 2:
            model, _report = forest_bundle()
            prob = forest_scores(model, values)
        else:
            model, _ = load_model(MODEL.stat().st_mtime_ns)
            prob = scores(model, values)
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
        return {
            'status': 'unavailable',
            'alerts_enabled': False,
            'notice': 'Model validation failed; threshold alerts and telemetry remain independent.',
        }

    outside = [k for k, v in values.items() if not model['ranges'][k][0] <= v <= model['ranges'][k][1]]
    motor_load_proxy_caveat = (
        'Simulator Motor Load (%) is derived from configured torque range rather than measured VFD electrical load; '
        'interpret relative scores alongside physical sensor thresholds.'
    )
    return {
        'status': 'shadow_only',
        'classification': max(prob, key=prob.get),
        'relative_scores': prob,
        'model': status.get('model'),
        'version': status.get('version', 1),
        'model_sha256': status.get('model_sha256'),
        'artifact_source': status.get('artifact_source'),
        'prediction_target': 'Critical: failure within 30 minutes; Suspect: 30 to 120 minutes; Normal: no failure within 120 minutes in the synthetic training labels.',
        'review_required': True,
        'outside_training_range': outside,
        'motor_load_proxy_caveat': motor_load_proxy_caveat,
        'sensor_inputs': sensor_inputs,
        'feature_values': values,
        'alignment_span_seconds': alignment_span_s,
        'reading_ids': ids,
        'latest_reading_at': max(stamps).isoformat(),
        'alerts_enabled': False,
        'notice': 'Synthetic-data model; relative scores are not calibrated failure probabilities. Never authorizes equipment operation.',
    }
