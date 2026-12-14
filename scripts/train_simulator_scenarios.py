"""Train the shadow health classifier from every finite AI Simulator preset.

The script generates data in memory from the Simulator's own scenario frames.
It never starts the Simulator, reads live telemetry, or sends data to FactoryPulse.
"""
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.model_selection import GroupKFold
import sklearn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
from api_server.forest_inference import forest_scores
from api_server.health_model import LABELS, SCENARIO_FEATURES, SCENARIO_FEATURE_NAMES
from connect_local_apps import simulator_root

SIM_ROOT = simulator_root(ROOT)
if not (SIM_ROOT / 'backend' / 'app' / 'manual_scenarios.py').is_file():
    raise SystemExit('AI Simulator source is unavailable; no model was trained.')
sys.path.insert(0, str(SIM_ROOT / 'backend'))
from app.manual_scenarios import SCENARIOS, frame
from app.simulator.catalog import MACHINES, SENSORS
from app.simulator.engine import Simulator

OUTPUT = ROOT / '.local' / 'health-model-v3'
REPLICATES = 2
FRAMES_PER_SCENARIO = 13
FOLDS = 5


def _read_machine_ids(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    ids = data.get('machine_ids')
    if not isinstance(ids, list) or not ids or any(not isinstance(item, str) for item in ids):
        raise ValueError(f'Invalid machine roster: {path.name}')
    if len(ids) != len(set(ids)):
        raise ValueError(f'Duplicate machine IDs in {path.name}')
    return ids


def _source_hashes():
    paths = {
        'scenario_catalog': SIM_ROOT / 'backend' / 'app' / 'manual_scenarios.py',
        'simulator_engine': SIM_ROOT / 'backend' / 'app' / 'simulator' / 'engine.py',
        'sensor_catalog': SIM_ROOT / 'backend' / 'app' / 'simulator' / 'catalog.py',
        'simulator_roster': SIM_ROOT / 'available-machine-ids.json',
        'factorypulse_roster': ROOT / 'public' / 'available-machine-ids.json',
    }
    return {
        name: hashlib.sha256(path.read_bytes()).hexdigest()
        for name, path in paths.items()
    }


def _supported_scenarios(machine_ids):
    missing = []
    for machine_id in machine_ids:
        machine = MACHINES.get(machine_id)
        if machine is None:
            missing.append((machine_id, 'machine not in Simulator catalog'))
            continue
        sensors = SENSORS[machine['kind']]
        for scenario in SCENARIOS:
            required = scenario['signals']
            unsupported = [sensor for sensor in required if sensor not in sensors]
            if unsupported:
                missing.append((machine_id, scenario['id'] + ': ' + ', '.join(unsupported)))
    if missing:
        raise ValueError(f'Not every preset is supported on every selected machine: {missing[:12]}')


def _training_rows(machine_ids):
    imputation = {
        'temperature_c': sum(
            SENSORS[MACHINES[machine_ids[0]]['kind']]['Temperature'][key]
            for key in ('min', 'max')
        ) / 2
    }
    rows = []
    for machine_id in machine_ids:
        for scenario in SCENARIOS:
            for replicate in range(REPLICATES):
                engine = Simulator()
                engine.states[machine_id]['running'] = True
                seed_material = f'{machine_id}:{scenario["id"]}:{replicate}'.encode()
                seed = int(hashlib.sha256(seed_material).hexdigest()[:8], 16)
                engine.set_seed(machine_id, seed)
                for frame_index in range(FRAMES_PER_SCENARIO):
                    progress = frame_index / (FRAMES_PER_SCENARIO - 1)
                    readings = frame(engine, machine_id, scenario, progress)
                    by_sensor = {reading['sensor_name']: reading for reading in readings}
                    values = {}
                    temperature_available = 1.0
                    for feature, (sensor, unit) in SCENARIO_FEATURES.items():
                        reading = by_sensor.get(sensor)
                        if reading is None or reading.get('sensor_unit') != unit:
                            raise ValueError(f'Missing or mislabeled {sensor} reading for {machine_id}/{scenario["id"]}')
                        value = reading.get('sensor_value')
                        if (feature == 'temperature_c'
                                and reading.get('data_quality') == 'NOISY'
                                and value is None):
                            values[feature] = imputation[feature]
                            temperature_available = 0.0
                            continue
                        if (reading.get('data_quality') != 'GOOD'
                                or isinstance(value, bool)
                                or not isinstance(value, (int, float))
                                or not np.isfinite(value)):
                            raise ValueError(f'Invalid {sensor} input for {machine_id}/{scenario["id"]}')
                        values[feature] = float(value)
                    values['temperature_available'] = temperature_available
                    rows.append({
                        'machine_id': machine_id,
                        'scenario_id': scenario['id'],
                        'scenario_title': scenario['title'],
                        'expected_level': scenario['level'],
                        'replicate': replicate,
                        'progress': progress,
                        'values': values,
                    })
    if {row['expected_level'] for row in rows} != set(LABELS):
        raise ValueError('Scenario catalog does not cover every health label')
    return rows, imputation


def _new_model():
    return RandomForestClassifier(
        n_estimators=180,
        max_depth=14,
        min_samples_leaf=2,
        class_weight='balanced_subsample',
        random_state=42,
        n_jobs=2,
    )


def _evaluate(actual, predicted):
    report = classification_report(
        actual, predicted, labels=list(LABELS), output_dict=True, zero_division=0
    )
    matrix = confusion_matrix(actual, predicted, labels=list(LABELS))
    normal_index = LABELS.index('Normal')
    return {
        'rows': int(len(actual)),
        'accuracy': float(report['accuracy']),
        'macro_f1': float(report['macro avg']['f1-score']),
        'recall': {label: float(report[label]['recall']) for label in LABELS},
        'precision': {label: float(report[label]['precision']) for label in LABELS},
        'confusion_matrix': matrix.tolist(),
        'matrix_order': list(LABELS),
        'normal_to_critical_rate': float(
            ((np.asarray(predicted) == 'Critical')
             & (np.asarray(actual) == 'Normal')).sum()
            / max(1, (np.asarray(actual) == 'Normal').sum())
        ),
        'normal_false_alert_rate': float(
            (np.asarray(predicted)[np.asarray(actual) == 'Normal'] != 'Normal').mean()
        ),
    }


def _scenario_coverage(rows, predicted):
    results = {}
    for scenario in SCENARIOS:
        indexes = [i for i, row in enumerate(rows) if row['scenario_id'] == scenario['id']]
        expected = scenario['level']
        actual = np.asarray([rows[i]['expected_level'] for i in indexes])
        guesses = np.asarray([predicted[i] for i in indexes])
        item = {
            'title': scenario['title'],
            'expected_level': expected,
            'rows': len(indexes),
            'exact_level_rate': float((guesses == actual).mean()),
        }
        if expected == 'Normal':
            item['false_alert_rate'] = float((guesses != 'Normal').mean())
        else:
            item['alertable_rate'] = float((guesses != 'Normal').mean())
        results[scenario['id']] = item
    return results


def _export_model(model, x, imputation):
    exported = {
        'version': 3,
        'model_name': 'simulator_scenario_balanced_random_forest',
        'features': list(SCENARIO_FEATURE_NAMES),
        'labels': list(model.classes_),
        'ranges': {
            feature: [float(x[:, index].min()), float(x[:, index].max())]
            for index, feature in enumerate(SCENARIO_FEATURE_NAMES)
        },
        'imputation_values': imputation,
        'feature_importance': dict(zip(SCENARIO_FEATURE_NAMES, map(float, model.feature_importances_))),
        'trees': [],
    }
    for estimator in model.estimators_:
        tree = estimator.tree_
        values = tree.value[:, 0, :]
        values = values / values.sum(axis=1, keepdims=True)
        exported['trees'].append({
            'left': tree.children_left.tolist(),
            'right': tree.children_right.tolist(),
            'feature': tree.feature.tolist(),
            'threshold': tree.threshold.tolist(),
            'probabilities': values.tolist(),
        })
    return exported


def main():
    factorypulse_ids = _read_machine_ids(ROOT / 'public' / 'available-machine-ids.json')
    simulator_ids = _read_machine_ids(SIM_ROOT / 'available-machine-ids.json')
    if len(factorypulse_ids) != 40 or set(factorypulse_ids) != set(simulator_ids):
        raise ValueError('FactoryPulse and Simulator must have the same 40-machine training roster')
    _supported_scenarios(factorypulse_ids)

    rows, imputation = _training_rows(factorypulse_ids)
    x = np.asarray(
        [[row['values'][feature] for feature in SCENARIO_FEATURE_NAMES] for row in rows],
        dtype=np.float32,
    )
    y = np.asarray([row['expected_level'] for row in rows])
    groups = np.asarray([row['machine_id'] for row in rows])
    out_of_fold = np.empty(len(rows), dtype=object)

    splitter = GroupKFold(n_splits=FOLDS)
    folds = []
    for fold_number, (train_index, test_index) in enumerate(splitter.split(x, y, groups), 1):
        train_groups = set(groups[train_index])
        test_groups = set(groups[test_index])
        if train_groups & test_groups:
            raise ValueError('Machine leakage detected between cross-validation partitions')
        model = _new_model()
        model.fit(x[train_index], y[train_index])
        out_of_fold[test_index] = model.predict(x[test_index])
        folds.append({
            'fold': fold_number,
            'training_machines': len(train_groups),
            'held_out_machines': sorted(test_groups),
            'rows': int(len(test_index)),
        })

    metrics = _evaluate(y, out_of_fold)
    majority = max(LABELS, key=lambda label: int(np.sum(y == label)))
    majority_accuracy = float(np.mean(y == majority))
    cross_validation = {
        'method': '5-fold GroupKFold; each machine is held out once',
        'machine_groups': len(set(groups)),
        'folds': folds,
        'out_of_fold': metrics,
        'majority_baseline_accuracy': majority_accuracy,
        'scenario_coverage': _scenario_coverage(rows, out_of_fold),
    }

    final_model = _new_model()
    final_model.fit(x, y)
    exported = _export_model(final_model, x, imputation)
    probe = x[:min(1024, len(x))]
    reference = final_model.predict_proba(probe)
    deployed = np.asarray([
        [forest_scores(exported, dict(zip(SCENARIO_FEATURE_NAMES, map(float, row))))[label]
         for label in final_model.classes_]
        for row in probe
    ])
    parity_error = float(np.max(np.abs(reference - deployed)))
    if parity_error > 1e-9:
        raise ValueError(f'Deployed JSON inference parity failed: {parity_error}')

    raw = json.dumps(exported, separators=(',', ':'), allow_nan=False).encode()
    source_hashes = _source_hashes()
    report = {
        'model_name': exported['model_name'],
        'trained_at_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
        'sklearn_version': sklearn.__version__,
        'model_sha256': hashlib.sha256(raw).hexdigest(),
        'training_source': 'AI Simulator finite scenario catalog; synthetic frames only',
        'evaluation_label': '5-fold machine-held-out cross-validation on synthetic Simulator frames',
        'prediction_target': 'Configured Simulator scenario level (Normal, Suspect, or Critical); not a physical-failure forecast.',
        'notice': (
            'Trained on all 18 declared Simulator presets across all 40 available machine IDs. '
            'Labels come from the preset definitions and cross-validation is synthetic; it does not '
            'validate physical faults. Real-machine predictions remain advisory. Automatic incidents '
            'remain limited to sustained, explicitly labeled Simulator scenarios.'
        ),
        'source_sha256': source_hashes,
        'scenario_count': len(SCENARIOS),
        'machine_count': len(factorypulse_ids),
        'training_rows': len(rows),
        'replicates_per_machine_scenario': REPLICATES,
        'frames_per_replicate': FRAMES_PER_SCENARIO,
        'cross_validation': cross_validation,
        'scenario_coverage': cross_validation['scenario_coverage'],
        'deployment_parity_rows': len(probe),
        'max_score_error': parity_error,
        'alerts_enabled': False,
        'release_gate': {
            'real_machine_validation': False,
            'automatic_model_alerts_enabled': False,
        },
        'limitations': [
            'Training labels are the Simulator preset severity levels, not observed physical failures.',
            'All 40 machines currently share the Simulator motor sensor profile; this is not validation across real equipment types.',
            'Group cross-validation holds out machine IDs, but all folds use the same synthetic frame-generation code and scenario catalog.',
            'Temperature missingness is an explicit scenario input; other missing or noisy channels remain insufficient data.',
            'Real sensor calibration, event-level lead time, false-alert burden, and safety validation remain unverified.',
        ],
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / 'model.json').write_bytes(raw)
    (OUTPUT / 'evaluation.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({
        'model': exported['model_name'],
        'machines': len(factorypulse_ids),
        'scenarios': len(SCENARIOS),
        'training_rows': len(rows),
        'cross_validation': metrics,
        'scenario_coverage': report['scenario_coverage'],
        'deployment_parity_rows': len(probe),
        'max_score_error': parity_error,
        'alerts_enabled': False,
    }, indent=2))


if __name__ == '__main__':
    main()
