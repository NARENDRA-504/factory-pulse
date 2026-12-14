"""MLOps evaluation metrics, release-gate auditing, and live feature drift analysis."""
import json
import math
from typing import Any, Dict, List, Optional

from .health_model import FEATURES, LABELS, model_status
from .ml_alerts import evaluate_release_gate


def compute_confusion_metrics(evaluation_report: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Extract confusion matrix and per-class precision/recall/F1/FPR/FNR from real evaluation artifacts."""
    if not evaluation_report:
        return {"available": False, "notice": "Evaluation report unavailable."}

    test = evaluation_report.get("test") or {}
    matrix = test.get("confusion_matrix")
    order = test.get("matrix_order") or list(LABELS)
    if (
        not isinstance(matrix, list)
        or len(matrix) != 3
        or any(not isinstance(row, list) or len(row) != 3 for row in matrix)
    ):
        return {"available": False, "notice": "Consistent 3x3 confusion matrix is unavailable."}

    total = sum(sum(row) for row in matrix)
    if total <= 0:
        return {"available": False, "notice": "Confusion matrix has zero samples."}

    per_class: Dict[str, Dict[str, Any]] = {}
    for idx, label in enumerate(order):
        tp = matrix[idx][idx]
        actual = sum(matrix[idx])
        predicted = sum(row[idx] for row in matrix)
        fp = predicted - tp
        fn = actual - tp
        tn = total - tp - fp - fn
        precision = tp / predicted if predicted > 0 else 0.0
        recall = tp / actual if actual > 0 else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        fnr = fn / actual if actual > 0 else 0.0
        per_class[label] = {
            "support": actual,
            "predicted": predicted,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "false_positive_rate": round(fpr, 4),
            "false_negative_rate": round(fnr, 4),
        }

    accuracy = sum(matrix[i][i] for i in range(3)) / total
    macro_f1 = sum(per_class[label]["f1"] for label in order) / len(order)
    return {
        "available": True,
        "total_samples": total,
        "accuracy": round(accuracy, 4),
        "macro_f1": round(macro_f1, 4),
        "majority_baseline_accuracy": evaluation_report.get("majority_test_accuracy"),
        "matrix_order": order,
        "confusion_matrix": matrix,
        "per_class": per_class,
        "normal_to_critical_rate": test.get("normal_to_critical_rate"),
    }


def compute_live_drift_summary(
    prediction_rows: List[Dict[str, Any]],
    training_ranges: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    """Compare live persisted feature values against model training bounds without fabricating drift."""
    status = model_status() if training_ranges is None else {"training_ranges": training_ranges}
    ranges = training_ranges if training_ranges is not None else (status.get("training_ranges") or {})

    samples_by_feature: Dict[str, List[float]] = {k: [] for k in FEATURES}
    valid_snapshots = 0
    outside_any_count = 0

    for row in prediction_rows:
        if row.get("inference_status") != "shadow_only":
            continue
        snap = row.get("sensor_snapshot")
        if isinstance(snap, str):
            try:
                snap = json.loads(snap)
            except ValueError:
                continue
        if not isinstance(snap, dict):
            continue
        feats = snap.get("feature_values") or {}
        if not isinstance(feats, dict) or not feats:
            continue
        valid_snapshots += 1
        row_outside = False
        for key in FEATURES:
            val = feats.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                samples_by_feature[key].append(float(val))
                if key in ranges and len(ranges[key]) == 2:
                    lo, hi = ranges[key]
                    if not (lo <= float(val) <= hi):
                        row_outside = True
        if row_outside:
            outside_any_count += 1

    if valid_snapshots < 5:
        return {
            "status": "insufficient_live_samples",
            "live_samples_evaluated": valid_snapshots,
            "minimum_required": 5,
            "outside_range_rate": None,
            "features": [],
            "notice": "At least 5 valid live ML prediction snapshots are required before reporting distribution drift.",
        }

    feature_stats: List[Dict[str, Any]] = []
    any_high_drift = False
    for key, (sensor_name, unit) in FEATURES.items():
        vals = samples_by_feature[key]
        if not vals:
            continue
        mean_val = sum(vals) / len(vals)
        variance = sum((v - mean_val) ** 2 for v in vals) / len(vals)
        std_val = math.sqrt(variance)
        bounds = ranges.get(key)
        outside_cnt = 0
        range_mid = None
        normalized_shift = None
        if bounds and len(bounds) == 2:
            lo, hi = float(bounds[0]), float(bounds[1])
            outside_cnt = sum(1 for v in vals if not (lo <= v <= hi))
            span = max(hi - lo, 1e-6)
            range_mid = (lo + hi) / 2.0
            normalized_shift = round(abs(mean_val - range_mid) / span, 4)
        out_rate = outside_cnt / len(vals)
        if out_rate >= 0.15:
            any_high_drift = True
        feature_stats.append({
            "feature_key": key,
            "sensor_name": sensor_name,
            "unit": unit,
            "sample_count": len(vals),
            "live_mean": round(mean_val, 3),
            "live_std": round(std_val, 3),
            "live_min": round(min(vals), 3),
            "live_max": round(max(vals), 3),
            "training_min": bounds[0] if bounds and len(bounds) == 2 else None,
            "training_max": bounds[1] if bounds and len(bounds) == 2 else None,
            "outside_training_range_count": outside_cnt,
            "outside_training_range_rate": round(out_rate, 4),
            "center_shift_ratio": normalized_shift,
        })

    return {
        "status": "elevated_out_of_range_drift" if any_high_drift else "within_training_bounds",
        "live_samples_evaluated": valid_snapshots,
        "minimum_required": 5,
        "outside_range_snapshot_count": outside_any_count,
        "outside_range_rate": round(outside_any_count / valid_snapshots, 4),
        "features": feature_stats,
        "notice": (
            "Elevated out-of-range telemetry observed relative to synthetic training distributions; "
            "human engineering review recommended before retraining or gating decisions."
            if any_high_drift
            else "Recent live feature distributions remain largely within training range bounds."
        ),
    }


def build_mlops_overview(recent_predictions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Assemble full MLOps evaluation, release-gate readiness, and drift report."""
    status = model_status()
    gates_passed, gates = evaluate_release_gate(status)
    metrics = compute_confusion_metrics(status)
    drift = compute_live_drift_summary(recent_predictions, status.get("training_ranges"))
    return {
        "model_available": status.get("status") != "unavailable",
        "model": status.get("model"),
        "version": status.get("version"),
        "model_sha256": status.get("model_sha256"),
        "artifact_source": status.get("artifact_source"),
        "artifact_path": status.get("artifact_path"),
        "trained_at_utc": status.get("trained_at_utc"),
        "training_source": status.get("training_source"),
        "release_gates_passed": gates_passed,
        "release_gates": gates,
        "evaluation": metrics,
        "drift": drift,
        "limitations": status.get("limitations", []),
    }
