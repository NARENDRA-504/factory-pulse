"""Continuous background ML inference worker, prediction history persistence, and RBAC API routes.

Architecture guarantees:
- Does NOT block telemetry ingestion routes (/api/v1/telemetry, /api/v1/telemetry/batch).
- Never alters or replaces existing telemetry ingestion, threshold rules (fault_automation.py),
  or manual incident creation workflows.
- Deduplicates unchanged telemetry via deterministic telemetry_signature and DB uniqueness.
- Enforces strict machine scoping and Admin-only governance for ML configuration and MLOps drift views.
"""
import datetime as dt
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .forest_inference import forest_scores
from .health_model import FEATURES, forest_bundle, load_model, model_status, scores, MODEL
from .ml_alerts import MLAlertPolicy, MLAlertTracker, ML_INCIDENT_COMPONENT_AREA, evaluate_release_gate
from .ml_evaluation import build_mlops_overview
from .ml_validation import compute_telemetry_signature, parse_utc_timestamp, validate_and_prepare_ml_features

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / ".local/ml-policy.json"
WORKER_STATE_PATH = ROOT / ".local/ml-worker.json"


def _sql_text(query: str):
    from sqlalchemy import text
    return text(query)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def load_ml_policy(policy_path: Path = POLICY_PATH) -> MLAlertPolicy:
    try:
        if policy_path.is_file():
            raw = json.loads(policy_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return MLAlertPolicy.from_dict(raw)
    except (OSError, ValueError, TypeError):
        pass
    return MLAlertPolicy()


def save_ml_policy(policy: MLAlertPolicy, policy_path: Path = POLICY_PATH) -> None:
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = policy_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(policy.validated().to_dict(), indent=2), encoding="utf-8")
    tmp.replace(policy_path)


def ensure_ml_tables(engine, sql_fn=_sql_text) -> Dict[str, Any]:
    """Ensure additive ML prediction and evaluation tables exist without failing least-privilege DBs."""
    dialect = getattr(getattr(engine, "dialect", None), "name", "mysql")
    try:
        if dialect == "sqlite":
            ddl_stmts = [
                """
                CREATE TABLE IF NOT EXISTS machine_health_predictions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  prediction_id TEXT NOT NULL UNIQUE,
                  machine_id TEXT NOT NULL,
                  machine_code TEXT NOT NULL,
                  predicted_class TEXT NOT NULL,
                  probability_normal REAL NULL,
                  probability_suspect REAL NULL,
                  probability_critical REAL NULL,
                  model_version INTEGER NULL,
                  model_name TEXT NULL,
                  model_sha256 TEXT NULL,
                  telemetry_timestamp TEXT NULL,
                  telemetry_signature TEXT NOT NULL,
                  data_quality TEXT NOT NULL DEFAULT 'UNKNOWN',
                  inference_status TEXT NOT NULL,
                  advisory_only INTEGER NOT NULL DEFAULT 1,
                  alert_triggered INTEGER NOT NULL DEFAULT 0,
                  alert_suppressed_reason TEXT NULL,
                  incident_id INTEGER NULL,
                  sensor_snapshot TEXT NULL,
                  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                  UNIQUE (machine_id, telemetry_signature)
                )
                """,
                "CREATE INDEX IF NOT EXISTS idx_ml_pred_machine_id_created ON machine_health_predictions (machine_id, created_at)",
                "CREATE INDEX IF NOT EXISTS idx_ml_pred_class_created ON machine_health_predictions (predicted_class, created_at)",
                """
                CREATE TABLE IF NOT EXISTS ml_evaluation_runs (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  run_id TEXT NOT NULL UNIQUE,
                  model_version INTEGER NOT NULL,
                  model_name TEXT NOT NULL,
                  model_sha256 TEXT NOT NULL,
                  dataset_source TEXT NOT NULL,
                  sample_count INTEGER NOT NULL,
                  accuracy REAL NULL,
                  macro_f1 REAL NULL,
                  critical_precision REAL NULL,
                  critical_recall REAL NULL,
                  suspect_precision REAL NULL,
                  suspect_recall REAL NULL,
                  false_positive_rate REAL NULL,
                  false_negative_rate REAL NULL,
                  confusion_matrix_json TEXT NULL,
                  drift_summary_json TEXT NULL,
                  release_gate_passed INTEGER NOT NULL DEFAULT 0,
                  evaluated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """,
            ]
        else:
            ddl_stmts = [
                """
                CREATE TABLE IF NOT EXISTS machine_health_predictions (
                  id BIGINT AUTO_INCREMENT PRIMARY KEY,
                  prediction_id VARCHAR(64) NOT NULL UNIQUE,
                  machine_id VARCHAR(32) NOT NULL,
                  machine_code VARCHAR(32) NOT NULL,
                  predicted_class VARCHAR(32) NOT NULL,
                  probability_normal DOUBLE NULL,
                  probability_suspect DOUBLE NULL,
                  probability_critical DOUBLE NULL,
                  model_version INT NULL,
                  model_name VARCHAR(64) NULL,
                  model_sha256 CHAR(64) NULL,
                  telemetry_timestamp TIMESTAMP(6) NULL,
                  telemetry_signature CHAR(64) NOT NULL,
                  data_quality VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',
                  inference_status VARCHAR(32) NOT NULL,
                  advisory_only BOOLEAN NOT NULL DEFAULT TRUE,
                  alert_triggered BOOLEAN NOT NULL DEFAULT FALSE,
                  alert_suppressed_reason VARCHAR(128) NULL,
                  incident_id INT NULL,
                  sensor_snapshot JSON NULL,
                  created_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                  UNIQUE KEY uq_ml_prediction_dedup (machine_id, telemetry_signature),
                  INDEX idx_ml_pred_machine_id_created (machine_id, created_at),
                  INDEX idx_ml_pred_machine_code_created (machine_code, created_at),
                  INDEX idx_ml_pred_class_created (predicted_class, created_at),
                  INDEX idx_ml_pred_status_created (inference_status, created_at)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """,
                """
                CREATE TABLE IF NOT EXISTS ml_evaluation_runs (
                  id BIGINT AUTO_INCREMENT PRIMARY KEY,
                  run_id VARCHAR(64) NOT NULL UNIQUE,
                  model_version INT NOT NULL,
                  model_name VARCHAR(64) NOT NULL,
                  model_sha256 CHAR(64) NOT NULL,
                  dataset_source VARCHAR(255) NOT NULL,
                  sample_count INT NOT NULL,
                  accuracy DOUBLE NULL,
                  macro_f1 DOUBLE NULL,
                  critical_precision DOUBLE NULL,
                  critical_recall DOUBLE NULL,
                  suspect_precision DOUBLE NULL,
                  suspect_recall DOUBLE NULL,
                  false_positive_rate DOUBLE NULL,
                  false_negative_rate DOUBLE NULL,
                  confusion_matrix_json JSON NULL,
                  drift_summary_json JSON NULL,
                  release_gate_passed BOOLEAN NOT NULL DEFAULT FALSE,
                  evaluated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                  INDEX idx_ml_eval_version_time (model_version, evaluated_at)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                """,
            ]
        with engine.begin() as conn:
            for stmt in ddl_stmts:
                conn.execute(sql_fn(stmt))
        return {"ready": True, "warning": None}
    except Exception as exc:
        # Check if table already exists even when CREATE is denied to runtime user
        try:
            with engine.connect() as conn:
                conn.execute(sql_fn("SELECT 1 FROM machine_health_predictions LIMIT 0"))
            return {"ready": True, "warning": None}
        except Exception:
            return {"ready": False, "warning": f"ml_table_unavailable:{type(exc).__name__}"}


def _state_signature(
    machine_id: str,
    status: str,
    missing_or_invalid: List[str],
    latest_reading_at: Optional[str],
    model_version: Any,
    model_sha256: Optional[str],
) -> str:
    payload = json.dumps(
        {
            "machine_id": machine_id,
            "status": status,
            "missing": sorted(missing_or_invalid),
            "latest_reading_at": latest_reading_at or "",
            "model_version": model_version,
            "model_sha256": model_sha256 or "",
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _decode_json_field(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return None


def _iso_utc_safe(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        if value.endswith("Z") or "+" in value:
            return value
        return value.replace(" ", "T") + "Z"
    if isinstance(value, dt.datetime):
        parsed = value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value.astimezone(dt.timezone.utc)
        return parsed.isoformat().replace("+00:00", "Z")
    return str(value)


class MLHealthMonitor:
    """Thread-safe ML background inference coordinator and prediction persistence engine."""

    def __init__(
        self,
        *,
        policy_path: Path = POLICY_PATH,
        state_path: Path = WORKER_STATE_PATH,
    ):
        self.policy_path = policy_path
        self.state_path = state_path
        self.tracker = MLAlertTracker()
        self.lock = threading.Lock()
        self._last_signatures: Dict[str, str] = {}
        self._recent_errors: List[Dict[str, str]] = []
        self._tables_checked = False
        self.stats: Dict[str, Any] = {
            "worker_status": "initialized",
            "monitoring_enabled": True,
            "alerts_enabled": False,
            "last_cycle_at": None,
            "last_duration_ms": None,
            "cycles_completed": 0,
            "machines_in_scope": 0,
            "machines_evaluated": 0,
            "predictions_saved": 0,
            "skipped_unchanged": 0,
            "alerts_triggered": 0,
            "recoveries_recorded": 0,
            "error_count": 0,
            "last_error": None,
            "last_error_at": None,
            "persistence_ready": None,
            "persistence_warning": None,
        }

    def _record_error(self, context: str, exc: Exception, now: dt.datetime) -> None:
        msg = f"{context}: {type(exc).__name__}: {str(exc)[:180]}"
        self.stats["error_count"] += 1
        self.stats["last_error"] = msg
        self.stats["last_error_at"] = now.isoformat()
        self._recent_errors.append({"at": now.isoformat(), "error": msg})
        if len(self._recent_errors) > 20:
            self._recent_errors = self._recent_errors[-20:]

    def policy(self) -> MLAlertPolicy:
        return load_ml_policy(self.policy_path)

    def scan_once(
        self,
        *,
        engine,
        catalog: Dict[str, Dict[str, Any]],
        readings: Optional[List[Dict[str, Any]]] = None,
        now: Optional[dt.datetime] = None,
        sql_fn=_sql_text,
        audit_fn: Optional[Callable[..., Any]] = None,
    ) -> Dict[str, Any]:
        """Run one full fault-tolerant ML evaluation cycle across active catalog machines."""
        now_utc = now or _utcnow()
        started = time.perf_counter()

        with self.lock:
            rule = self.policy()
            self.stats["monitoring_enabled"] = rule.monitoring_enabled
            self.stats["alerts_enabled"] = rule.alerts_enabled

            if not rule.monitoring_enabled:
                self.stats["worker_status"] = "paused_by_policy"
                self.stats["last_cycle_at"] = now_utc.isoformat()
                return dict(self.stats)

            if not self._tables_checked:
                tbl = ensure_ml_tables(engine, sql_fn=sql_fn)
                self.stats["persistence_ready"] = tbl["ready"]
                self.stats["persistence_warning"] = tbl["warning"]
                self._tables_checked = tbl["ready"]

            m_status = model_status()
            gates_passed, _ = evaluate_release_gate(m_status)
            if m_status.get("status") == "unavailable":
                self.stats["worker_status"] = "model_unavailable"
                self.stats["last_cycle_at"] = now_utc.isoformat()
                self._record_error("model_load", RuntimeError(m_status.get("notice", "Model unavailable")), now_utc)
                return dict(self.stats)

            # Fetch latest readings per stream if caller did not inject pre-fetched readings
            if readings is None:
                try:
                    with engine.connect() as conn:
                        rows = conn.execute(
                            sql_fn(
                                """
                                SELECT r.reading_id, r.machine_id, r.machine_code, r.reading_timestamp AS timestamp,
                                       r.sensor_name, r.sensor_unit, r.sensor_value_json,
                                       r.expected_min, r.expected_max, r.machine_status,
                                       r.data_quality, r.fault_mode
                                FROM simulator_sensor_latest l
                                JOIN simulator_sensor_readings r ON r.id = l.reading_row_id
                                WHERE r.data_source = 'AI_SIMULATOR'
                                """
                            )
                        ).mappings().all()
                    reading_rows = []
                    for row in rows:
                        item = dict(row)
                        val = item.pop("sensor_value_json", None)
                        if isinstance(val, (int, float)) or val is None:
                            item["sensor_value"] = val
                        else:
                            try:
                                item["sensor_value"] = json.loads(val)
                            except (ValueError, TypeError):
                                item["sensor_value"] = val
                        reading_rows.append(item)
                except Exception as exc:
                    self.stats["worker_status"] = "degraded_db_read"
                    self._record_error("telemetry_query", exc, now_utc)
                    return dict(self.stats)
            else:
                reading_rows = [dict(r) for r in readings]

            by_machine: Dict[str, List[Dict[str, Any]]] = {}
            for row in reading_rows:
                mid = row.get("machine_id")
                if mid:
                    by_machine.setdefault(mid, []).append(row)

            # Restrict strictly to active catalog machines
            active_catalog = {
                mid: meta for mid, meta in catalog.items() if meta.get("is_active", True) is not False
            }

            evaluated_this_cycle = 0
            saved_this_cycle = 0
            skipped_this_cycle = 0
            alerts_this_cycle = 0
            recoveries_this_cycle = 0

            model_version = m_status.get("version")
            model_name = m_status.get("model")
            model_sha = m_status.get("model_sha256")
            dialect = getattr(getattr(engine, "dialect", None), "name", "mysql")

            for mid, machine_meta in sorted(active_catalog.items()):
                machine_code = machine_meta.get("machineCode") or machine_meta.get("machine_code") or mid
                machine_rows = by_machine.get(mid, [])
                if not machine_rows:
                    continue

                evaluated_this_cycle += 1
                validation = validate_and_prepare_ml_features(
                    mid,
                    machine_rows,
                    now_utc,
                    stale_seconds=rule.stale_seconds,
                    alignment_seconds=rule.alignment_seconds,
                )

                if not validation["valid"]:
                    sig = _state_signature(
                        mid,
                        validation["status"],
                        validation.get("missing_or_invalid_sensors", []),
                        validation.get("latest_reading_at"),
                        model_version,
                        model_sha,
                    )
                    if self._last_signatures.get(mid) == sig:
                        skipped_this_cycle += 1
                        continue

                    # Inform alert tracker so streaks reset on STOP/MAINTENANCE/NOISY telemetry
                    alert_decision = self.tracker.evaluate(
                        machine_id=mid,
                        prediction={"status": validation["status"]},
                        now=now_utc,
                        policy=rule,
                        release_gates_passed=gates_passed,
                        alert_eligible=False,
                    )
                    persisted = self._persist_prediction(
                        engine=engine,
                        dialect=dialect,
                        sql_fn=sql_fn,
                        machine_id=mid,
                        machine_code=machine_code,
                        predicted_class=validation["status"],
                        probs=None,
                        model_version=model_version,
                        model_name=model_name,
                        model_sha256=model_sha,
                        telemetry_timestamp=validation.get("latest_reading_at"),
                        telemetry_signature=sig,
                        data_quality=validation.get("data_quality", "UNKNOWN"),
                        inference_status=validation["status"],
                        advisory_only=True,
                        alert_triggered=False,
                        alert_suppressed_reason=alert_decision.get("suppressed_reason") or validation.get("reason_code"),
                        sensor_snapshot={
                            "missing_or_invalid_sensors": validation.get("missing_or_invalid_sensors", []),
                            "validation_reasons": validation.get("validation_reasons", {}),
                            "observed_statuses": validation.get("observed_statuses", []),
                            "notice": validation.get("notice"),
                        },
                        now_utc=now_utc,
                    )
                    self._last_signatures[mid] = sig
                    if persisted:
                        saved_this_cycle += 1
                    else:
                        skipped_this_cycle += 1
                    continue

                # Valid 7-channel snapshot -> check dedup before scoring
                sig = compute_telemetry_signature(
                    mid,
                    validation["sensor_inputs"],
                    model_version=model_version,
                    model_sha256=model_sha,
                )
                if self._last_signatures.get(mid) == sig:
                    skipped_this_cycle += 1
                    continue

                # Score using verified loaded artifact
                try:
                    if model_version == 2:
                        model_obj, _report = forest_bundle()
                        prob = forest_scores(model_obj, validation["feature_values"])
                    else:
                        model_obj, _report = load_model(MODEL.stat().st_mtime_ns)
                        prob = scores(model_obj, validation["feature_values"])
                    predicted_class = max(prob, key=prob.get)
                    outside = [
                        k for k, v in validation["feature_values"].items()
                        if k in model_obj.get("ranges", {})
                        and not (model_obj["ranges"][k][0] <= v <= model_obj["ranges"][k][1])
                    ]
                except Exception as exc:
                    self._record_error(f"inference:{mid}", exc, now_utc)
                    continue

                pred_payload = {
                    "status": "shadow_only",
                    "classification": predicted_class,
                    "relative_scores": prob,
                    "latest_reading_at": validation["latest_reading_at"],
                }
                alert_decision = self.tracker.evaluate(
                    machine_id=mid,
                    prediction=pred_payload,
                    now=now_utc,
                    policy=rule,
                    release_gates_passed=gates_passed,
                    alert_eligible=validation.get("alert_eligible", True),
                )

                snapshot_payload = {
                    "feature_values": validation["feature_values"],
                    "sensor_inputs": validation["sensor_inputs"],
                    "outside_training_range": outside,
                    "alignment_span_seconds": validation["alignment_span_seconds"],
                    "observed_statuses": validation["observed_statuses"],
                    "motor_load_proxy_caveat": validation["motor_load_proxy_caveat"],
                    "consecutive_critical": alert_decision.get("consecutive_critical", 0),
                    "alert_state": alert_decision.get("state"),
                }

                incident_id = None
                alert_created = False
                suppressed_reason = alert_decision.get("suppressed_reason")

                if alert_decision.get("recovered") and audit_fn is not None:
                    recoveries_this_cycle += 1
                    try:
                        with engine.begin() as conn:
                            audit_fn(
                                conn,
                                employee_name="FactoryPulse ML alert engine",
                                event_type="ml_condition_recovered",
                                resource_type="machine",
                                resource_id=machine_code,
                                details=json.dumps({
                                    "machine_id": mid,
                                    "predicted_class": predicted_class,
                                    "critical_score": round(float(prob.get("Critical", 0.0)), 4),
                                }),
                            )
                    except Exception as exc:
                        self._record_error(f"recovery_audit:{mid}", exc, now_utc)

                if alert_decision.get("should_trigger_alert"):
                    incident_id, alert_created, dedup_reason = self._create_ml_incident(
                        engine=engine,
                        dialect=dialect,
                        sql_fn=sql_fn,
                        audit_fn=audit_fn,
                        machine_id=mid,
                        machine_code=machine_code,
                        prob=prob,
                        validation=validation,
                        rule=rule,
                        now_utc=now_utc,
                    )
                    if alert_created:
                        alerts_this_cycle += 1
                    elif dedup_reason:
                        suppressed_reason = dedup_reason

                advisory_only = not (rule.alerts_enabled and gates_passed)
                persisted = self._persist_prediction(
                    engine=engine,
                    dialect=dialect,
                    sql_fn=sql_fn,
                    machine_id=mid,
                    machine_code=machine_code,
                    predicted_class=predicted_class,
                    probs=prob,
                    model_version=model_version,
                    model_name=model_name,
                    model_sha256=model_sha,
                    telemetry_timestamp=validation["telemetry_timestamp"],
                    telemetry_signature=sig,
                    data_quality=validation["data_quality"],
                    inference_status="shadow_only",
                    advisory_only=advisory_only,
                    alert_triggered=alert_created,
                    alert_suppressed_reason=suppressed_reason,
                    incident_id=incident_id,
                    sensor_snapshot=snapshot_payload,
                    now_utc=now_utc,
                )
                self._last_signatures[mid] = sig
                if persisted:
                    saved_this_cycle += 1
                else:
                    skipped_this_cycle += 1

            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            self.stats.update(
                {
                    "worker_status": "monitoring",
                    "last_cycle_at": now_utc.isoformat(),
                    "last_duration_ms": elapsed_ms,
                    "cycles_completed": self.stats["cycles_completed"] + 1,
                    "machines_in_scope": len(active_catalog),
                    "machines_evaluated": evaluated_this_cycle,
                    "predictions_saved": self.stats["predictions_saved"] + saved_this_cycle,
                    "skipped_unchanged": self.stats["skipped_unchanged"] + skipped_this_cycle,
                    "alerts_triggered": self.stats["alerts_triggered"] + alerts_this_cycle,
                    "recoveries_recorded": self.stats["recoveries_recorded"] + recoveries_this_cycle,
                }
            )
            self._write_worker_state()
            return dict(self.stats)

    def _persist_prediction(
        self,
        *,
        engine,
        dialect: str,
        sql_fn,
        machine_id: str,
        machine_code: str,
        predicted_class: str,
        probs: Optional[Dict[str, float]],
        model_version: Any,
        model_name: Optional[str],
        model_sha256: Optional[str],
        telemetry_timestamp: Any,
        telemetry_signature: str,
        data_quality: str,
        inference_status: str,
        advisory_only: bool,
        alert_triggered: bool,
        alert_suppressed_reason: Optional[str],
        sensor_snapshot: Dict[str, Any],
        now_utc: dt.datetime,
        incident_id: Optional[int] = None,
    ) -> bool:
        if not self.stats.get("persistence_ready"):
            return False

        pred_id = "PRED-" + uuid.uuid4().hex[:16].upper()
        ts_val = None
        if isinstance(telemetry_timestamp, dt.datetime):
            ts_val = telemetry_timestamp.astimezone(dt.timezone.utc).replace(tzinfo=None)
            if dialect == "sqlite":
                ts_val = telemetry_timestamp.astimezone(dt.timezone.utc).isoformat()
        elif isinstance(telemetry_timestamp, str):
            try:
                parsed = parse_utc_timestamp(telemetry_timestamp)
                ts_val = parsed.isoformat() if dialect == "sqlite" else parsed.replace(tzinfo=None)
            except ValueError:
                ts_val = None

        params = {
            "prediction_id": pred_id,
            "machine_id": machine_id,
            "machine_code": machine_code,
            "predicted_class": predicted_class,
            "probability_normal": round(float(probs["Normal"]), 6) if probs and "Normal" in probs else None,
            "probability_suspect": round(float(probs["Suspect"]), 6) if probs and "Suspect" in probs else None,
            "probability_critical": round(float(probs["Critical"]), 6) if probs and "Critical" in probs else None,
            "model_version": model_version,
            "model_name": model_name,
            "model_sha256": model_sha256,
            "telemetry_timestamp": ts_val,
            "telemetry_signature": telemetry_signature,
            "data_quality": data_quality,
            "inference_status": inference_status,
            "advisory_only": 1 if advisory_only else 0 if dialect == "sqlite" else bool(advisory_only),
            "alert_triggered": 1 if alert_triggered else 0 if dialect == "sqlite" else bool(alert_triggered),
            "alert_suppressed_reason": alert_suppressed_reason,
            "incident_id": incident_id,
            "sensor_snapshot": json.dumps(sensor_snapshot, default=str),
            "created_at": now_utc.isoformat() if dialect == "sqlite" else now_utc.replace(tzinfo=None),
        }

        try:
            with engine.begin() as conn:
                existing = conn.execute(
                    sql_fn(
                        "SELECT id FROM machine_health_predictions "
                        "WHERE machine_id = :machine_id AND telemetry_signature = :sig LIMIT 1"
                    ),
                    {"machine_id": machine_id, "sig": telemetry_signature},
                ).scalar()
                if existing is not None:
                    return False

                if dialect == "sqlite":
                    conn.execute(
                        sql_fn(
                            """
                            INSERT INTO machine_health_predictions (
                              prediction_id, machine_id, machine_code, predicted_class,
                              probability_normal, probability_suspect, probability_critical,
                              model_version, model_name, model_sha256, telemetry_timestamp,
                              telemetry_signature, data_quality, inference_status,
                              advisory_only, alert_triggered, alert_suppressed_reason,
                              incident_id, sensor_snapshot, created_at
                            ) VALUES (
                              :prediction_id, :machine_id, :machine_code, :predicted_class,
                              :probability_normal, :probability_suspect, :probability_critical,
                              :model_version, :model_name, :model_sha256, :telemetry_timestamp,
                              :telemetry_signature, :data_quality, :inference_status,
                              :advisory_only, :alert_triggered, :alert_suppressed_reason,
                              :incident_id, :sensor_snapshot, :created_at
                            )
                            """
                        ),
                        params,
                    )
                else:
                    conn.execute(
                        sql_fn(
                            """
                            INSERT INTO machine_health_predictions (
                              prediction_id, machine_id, machine_code, predicted_class,
                              probability_normal, probability_suspect, probability_critical,
                              model_version, model_name, model_sha256, telemetry_timestamp,
                              telemetry_signature, data_quality, inference_status,
                              advisory_only, alert_triggered, alert_suppressed_reason,
                              incident_id, sensor_snapshot, created_at
                            ) VALUES (
                              :prediction_id, :machine_id, :machine_code, :predicted_class,
                              :probability_normal, :probability_suspect, :probability_critical,
                              :model_version, :model_name, :model_sha256, :telemetry_timestamp,
                              :telemetry_signature, :data_quality, :inference_status,
                              :advisory_only, :alert_triggered, :alert_suppressed_reason,
                              :incident_id, :sensor_snapshot, :created_at
                            )
                            """
                        ),
                        params,
                    )
            return True
        except Exception as exc:
            # IntegrityError from concurrent duplicate signature is safely ignored
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                return False
            self._record_error(f"persist:{machine_id}", exc, now_utc)
            return False

    def _create_ml_incident(
        self,
        *,
        engine,
        dialect: str,
        sql_fn,
        audit_fn,
        machine_id: str,
        machine_code: str,
        prob: Dict[str, float],
        validation: Dict[str, Any],
        rule: MLAlertPolicy,
        now_utc: dt.datetime,
    ):
        """Transactionally create an ML incident with machine-level dedup."""
        try:
            with engine.begin() as conn:
                reporter = conn.execute(
                    sql_fn(
                        "SELECT id FROM users WHERE role IN ('Admin', 'Super Admin') AND is_active = 1 ORDER BY id LIMIT 1"
                    )
                ).scalar()
                if reporter is None:
                    return None, False, "no_active_admin_reporter"

                for_update = "" if dialect == "sqlite" else " FOR UPDATE"
                machine_row = conn.execute(
                    sql_fn(f"SELECT id FROM machines WHERE machine_code = :code{for_update}"),
                    {"code": machine_code},
                ).scalar()
                if machine_row is None:
                    return None, False, "machine_not_registered_in_sql"

                existing = conn.execute(
                    sql_fn(
                        "SELECT id FROM incidents WHERE machine_code = :code AND component_area = :area AND status <> 'Closed' LIMIT 1"
                    ),
                    {"code": machine_code, "area": ML_INCIDENT_COMPONENT_AREA},
                ).scalar()
                if existing is not None:
                    return int(existing), False, "open_ml_incident_already_exists"

                fv = validation["feature_values"]
                crit_score = float(prob.get("Critical", 0.0))
                description = (
                    f"ML early warning sustained Critical failure-horizon prediction for {rule.min_consecutive_critical} "
                    f"consecutive cycles (score {crit_score:.2f} >= {rule.critical_score_threshold:.2f}). "
                    f"Vibration {fv['vibration']:.2f} mm/s, Temperature {fv['temperature_c']:.1f} C, "
                    f"RPM {fv['spindle_rpm']:.0f}. Review required; LOTO safety protocols apply."
                )
                code = "INC-ML-" + uuid.uuid4().hex[:16].upper()
                snapshot = json.dumps(list(validation["sensor_inputs"].values()), default=str)
                res = conn.execute(
                    sql_fn(
                        """
                        INSERT INTO incidents (
                          incident_code, machine_code, reporter_id, severity, symptom_description,
                          component_area, measured_vib_rms, measured_motor_power_kw, measured_motor_load_pct,
                          data_provenance, status, sensor_snapshot
                        ) VALUES (
                          :code, :machine, :reporter, 'Critical', :description,
                          :area, :vib, 0.0, :load_pct,
                          'SIMULATED', 'Open', :snapshot
                        )
                        """
                    ),
                    {
                        "code": code,
                        "machine": machine_code,
                        "reporter": reporter,
                        "description": description,
                        "area": ML_INCIDENT_COMPONENT_AREA,
                        "vib": float(fv["vibration"]),
                        "load_pct": float(fv["motor_load_pct"]),
                        "snapshot": snapshot,
                    },
                )
                inc_id = getattr(res, "lastrowid", None)
                if audit_fn is not None:
                    audit_fn(
                        conn,
                        employee_name="FactoryPulse ML alert engine",
                        event_type="ml_incident_created",
                        resource_type="incident",
                        resource_id=str(inc_id or code),
                        details=description[:450],
                    )
                return inc_id, True, None
        except Exception as exc:
            self._record_error(f"ml_incident:{machine_id}", exc, now_utc)
            return None, False, f"incident_insert_error_{type(exc).__name__}"

    def _write_worker_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            payload = {**self.stats, "recent_errors": self._recent_errors[-10:]}
            tmp.write_text(json.dumps(payload, default=str), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass


def query_latest_predictions(
    engine,
    machine_ids: Optional[List[str]] = None,
    sql_fn=_sql_text,
) -> Dict[str, Dict[str, Any]]:
    """Fetch the latest persisted ML prediction per machine_id cleanly without full-table scans."""
    try:
        with engine.connect() as conn:
            if machine_ids is not None and not machine_ids:
                return {}
            params: Dict[str, Any] = {}
            where = ""
            if machine_ids is not None:
                placeholders = []
                for idx, mid in enumerate(machine_ids):
                    key = f"mid_{idx}"
                    params[key] = mid
                    placeholders.append(f":{key}")
                where = f"WHERE p.machine_id IN ({', '.join(placeholders)})"
            rows = conn.execute(
                sql_fn(
                    f"""
                    SELECT p.id, p.prediction_id, p.machine_id, p.machine_code, p.predicted_class,
                           p.probability_normal, p.probability_suspect, p.probability_critical,
                           p.model_version, p.model_name, p.model_sha256, p.telemetry_timestamp,
                           p.data_quality, p.inference_status, p.advisory_only,
                           p.alert_triggered, p.alert_suppressed_reason, p.incident_id,
                           p.sensor_snapshot, p.created_at
                    FROM machine_health_predictions p
                    JOIN (
                      SELECT machine_id, MAX(id) AS latest_id
                      FROM machine_health_predictions
                      GROUP BY machine_id
                    ) latest ON latest.latest_id = p.id
                    {where}
                    """
                ),
                params,
            ).mappings().all()
        out: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            item = dict(row)
            item["telemetry_timestamp"] = _iso_utc_safe(item.get("telemetry_timestamp"))
            item["created_at"] = _iso_utc_safe(item.get("created_at"))
            item["advisory_only"] = bool(item.get("advisory_only", True))
            item["alert_triggered"] = bool(item.get("alert_triggered", False))
            item["sensor_snapshot"] = _decode_json_field(item.get("sensor_snapshot"))
            out[item["machine_id"]] = item
        return out
    except Exception:
        return {}


def query_machine_prediction_history(
    engine,
    machine_id: str,
    limit: int = 50,
    sql_fn=_sql_text,
) -> List[Dict[str, Any]]:
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    """
                    SELECT id, prediction_id, machine_id, machine_code, predicted_class,
                           probability_normal, probability_suspect, probability_critical,
                           model_version, model_name, model_sha256, telemetry_timestamp,
                           data_quality, inference_status, advisory_only,
                           alert_triggered, alert_suppressed_reason, incident_id,
                           sensor_snapshot, created_at
                    FROM machine_health_predictions
                    WHERE machine_id = :mid
                    ORDER BY id DESC
                    LIMIT :limit
                    """
                ),
                {"mid": machine_id, "limit": max(1, min(200, int(limit)))},
            ).mappings().all()
        items = []
        for row in rows:
            item = dict(row)
            item["telemetry_timestamp"] = _iso_utc_safe(item.get("telemetry_timestamp"))
            item["created_at"] = _iso_utc_safe(item.get("created_at"))
            item["advisory_only"] = bool(item.get("advisory_only", True))
            item["alert_triggered"] = bool(item.get("alert_triggered", False))
            item["sensor_snapshot"] = _decode_json_field(item.get("sensor_snapshot"))
            items.append(item)
        return items
    except Exception:
        return []


def query_recent_predictions_for_drift(engine, limit: int = 500, sql_fn=_sql_text) -> List[Dict[str, Any]]:
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    """
                    SELECT prediction_id, machine_id, predicted_class, inference_status,
                           sensor_snapshot, created_at
                    FROM machine_health_predictions
                    WHERE inference_status = 'shadow_only'
                    ORDER BY id DESC
                    LIMIT :limit
                    """
                ),
                {"limit": max(1, min(2000, int(limit)))},
            ).mappings().all()
        return [dict(r) for r in rows]
    except Exception:
        return []


def query_machine_alert_breakdown(engine, machine_code: str, sql_fn=_sql_text) -> Dict[str, Any]:
    """Separate ML predictive alerts vs fixed threshold alerts vs sensor anomaly analytics vs manual incidents."""
    result = {
        "open_ml_alerts": [],
        "open_threshold_alerts": [],
        "open_anomaly_analytics_alerts": [],
        "open_manual_incidents": [],
    }
    try:
        with engine.connect() as conn:
            rows = conn.execute(
                sql_fn(
                    """
                    SELECT id, incident_code, severity, status, component_area,
                           symptom_description, created_at
                    FROM incidents
                    WHERE machine_code = :code AND status <> 'Closed'
                    ORDER BY id DESC LIMIT 30
                    """
                ),
                {"code": machine_code},
            ).mappings().all()
        for row in rows:
            item = {
                "id": row["id"],
                "incident_code": row["incident_code"],
                "severity": row["severity"],
                "status": row["status"],
                "component_area": row["component_area"],
                "symptom_description": row["symptom_description"],
                "created_at": _iso_utc_safe(row.get("created_at")),
            }
            area = str(row.get("component_area") or "")
            if area.startswith("ML early warning"):
                result["open_ml_alerts"].append(item)
            elif area.startswith("Automatic sensor alert"):
                result["open_threshold_alerts"].append(item)
            elif area.startswith("Sensor anomaly analytics"):
                result["open_anomaly_analytics_alerts"].append(item)
            else:
                result["open_manual_incidents"].append(item)
    except Exception:
        pass
    return result


def register(app, api, monitor: Optional[MLHealthMonitor] = None):
    """Register background ML monitoring worker and RBAC-protected ML health/MLOps endpoints."""
    from fastapi import Depends, HTTPException, Query, Request
    from pydantic import BaseModel, Field
    from .team_access import check_machine, scoped_catalog

    ml_monitor = monitor or MLHealthMonitor()
    sql = api["_sql_text"]
    get_user = api["get_current_user"]
    require_admin = api["require_roles"](["Admin"])
    stop_event = threading.Event()
    worker_lock = threading.Lock()
    worker_thread_ref: Dict[str, Optional[threading.Thread]] = {"thread": None}

    class MLPolicyUpdateRequest(BaseModel):
        monitoring_enabled: bool = True
        poll_interval_seconds: int = Field(default=10, ge=5, le=120)
        stale_seconds: int = Field(default=30, ge=10, le=300)
        alignment_seconds: int = Field(default=5, ge=1, le=60)
        alerts_enabled: bool = False
        min_consecutive_critical: int = Field(default=3, ge=2, le=30)
        critical_score_threshold: float = Field(default=0.55, ge=0.35, le=0.99)
        suspect_score_threshold: float = Field(default=0.45, ge=0.30, le=0.99)
        hysteresis_exit_threshold: float = Field(default=0.35, ge=0.05, le=0.95)
        recovery_consecutive_normal: int = Field(default=3, ge=2, le=30)
        cooldown_seconds: int = Field(default=900, ge=60, le=86400)
        notify_roles: List[str] = Field(default_factory=lambda: ["Operator", "Supervisor", "Maintenance", "Manager"])

    def _run_scan_cycle() -> Dict[str, Any]:
        engine = api["get_telemetry_engine"]()
        catalog = api["load_available_machine_master"]()
        return ml_monitor.scan_once(
            engine=engine,
            catalog=catalog,
            now=api["_utcnow"](),
            sql_fn=sql,
            audit_fn=api.get("_audit_insert"),
        )

    def _worker_loop():
        while not stop_event.is_set():
            interval = 10
            try:
                interval = max(5, min(120, ml_monitor.policy().poll_interval_seconds))
                _run_scan_cycle()
            except Exception as exc:
                ml_monitor.stats["worker_status"] = f"degraded_{type(exc).__name__}"
                ml_monitor._record_error("background_loop", exc, api["_utcnow"]())
                ml_monitor._write_worker_state()
            if stop_event.wait(interval):
                break

    @app.on_event("startup")
    def start_ml_monitor():
        if os.getenv("DISABLE_BACKGROUND_ML_WORKER", "").strip().lower() == "true":
            ml_monitor.stats["worker_status"] = "disabled_by_env"
            return
        with worker_lock:
            existing = worker_thread_ref["thread"]
            if existing is not None and existing.is_alive():
                return
            stop_event.clear()
            thread = threading.Thread(target=_worker_loop, daemon=True, name="ml-health-monitor")
            worker_thread_ref["thread"] = thread
            thread.start()

    @app.on_event("shutdown")
    def stop_ml_monitor():
        stop_event.set()

    def _prediction_staleness(row: Optional[Dict[str, Any]], now: dt.datetime, max_age_s: int) -> Dict[str, Any]:
        if not row:
            return {"is_stale": True, "prediction_age_seconds": None, "telemetry_age_seconds": None}
        pred_age = None
        tel_age = None
        if row.get("created_at"):
            try:
                pred_age = max(0.0, round((now - parse_utc_timestamp(row["created_at"])).total_seconds(), 1))
            except ValueError:
                pass
        if row.get("telemetry_timestamp"):
            try:
                tel_age = max(0.0, round((now - parse_utc_timestamp(row["telemetry_timestamp"])).total_seconds(), 1))
            except ValueError:
                pass
        stale_threshold = max(max_age_s * 3, 90)
        is_stale = pred_age is None or pred_age > stale_threshold
        return {
            "is_stale": is_stale,
            "prediction_age_seconds": pred_age,
            "telemetry_age_seconds": tel_age,
        }

    @app.get("/api/v1/intelligence/health-overview")
    def get_ml_health_overview(user: Dict[str, Any] = Depends(get_user)):
        """Role-scoped ML predictive maintenance fleet overview from persisted MySQL predictions."""
        now = api["_utcnow"]()
        policy = ml_monitor.policy()
        m_status = model_status()
        gates_passed, gate_checks = evaluate_release_gate(m_status)

        catalog = scoped_catalog(user, api["load_available_machine_master"]())
        if user.get("role") == "Operator":
            assigned = user.get("assigned_machine")
            catalog = {mid: m for mid, m in catalog.items() if m.get("machineCode") == assigned}

        engine = api["get_telemetry_engine"]()
        latest_map = query_latest_predictions(engine, list(catalog.keys()), sql_fn=sql)

        counts = {
            "Normal": 0,
            "Suspect": 0,
            "Critical": 0,
            "insufficient_data": 0,
            "not_applicable": 0,
            "pending": 0,
        }
        machines_summary = []
        for mid, meta in sorted(catalog.items(), key=lambda kv: kv[1].get("machineCode", kv[0])):
            row = latest_map.get(mid)
            staleness = _prediction_staleness(row, now, policy.poll_interval_seconds)
            if not row:
                counts["pending"] += 1
                machines_summary.append({
                    "machine_id": mid,
                    "machine_code": meta["machineCode"],
                    "display_name": meta.get("displayName", meta["machineCode"]),
                    "plant": meta.get("plant"),
                    "production_line": meta.get("productionLine"),
                    "predicted_class": "pending",
                    "inference_status": "pending",
                    "probability_normal": None,
                    "probability_suspect": None,
                    "probability_critical": None,
                    "advisory_only": True,
                    "alert_triggered": False,
                    **staleness,
                })
                continue

            cls_label = row["predicted_class"]
            if cls_label in counts:
                counts[cls_label] += 1
            elif row.get("inference_status") in counts:
                counts[row["inference_status"]] += 1
            else:
                counts["insufficient_data"] += 1

            snap = row.get("sensor_snapshot") or {}
            machines_summary.append({
                "prediction_id": row["prediction_id"],
                "machine_id": mid,
                "machine_code": row["machine_code"],
                "display_name": meta.get("displayName", row["machine_code"]),
                "plant": meta.get("plant"),
                "production_line": meta.get("productionLine"),
                "predicted_class": cls_label,
                "inference_status": row["inference_status"],
                "probability_normal": row["probability_normal"],
                "probability_suspect": row["probability_suspect"],
                "probability_critical": row["probability_critical"],
                "data_quality": row["data_quality"],
                "model_version": row["model_version"],
                "model_name": row["model_name"],
                "telemetry_timestamp": row["telemetry_timestamp"],
                "predicted_at": row["created_at"],
                "advisory_only": row["advisory_only"],
                "alert_triggered": row["alert_triggered"],
                "alert_suppressed_reason": row.get("alert_suppressed_reason"),
                "incident_id": row.get("incident_id"),
                "outside_training_range": snap.get("outside_training_range", []),
                "missing_or_invalid_sensors": snap.get("missing_or_invalid_sensors", []),
                "consecutive_critical": snap.get("consecutive_critical", 0),
                **staleness,
            })

        return {
            "checked_at": now.isoformat().replace("+00:00", "Z"),
            "last_ml_cycle_at": ml_monitor.stats.get("last_cycle_at"),
            "total_monitored": len(catalog),
            "counts": counts,
            "model": {
                "status": m_status.get("status"),
                "name": m_status.get("model"),
                "version": m_status.get("version"),
                "artifact_source": m_status.get("artifact_source"),
                "release_gates_passed": gates_passed,
                "release_gates": gate_checks,
            },
            "policy_summary": {
                "monitoring_enabled": policy.monitoring_enabled,
                "alerts_enabled": policy.alerts_enabled and gates_passed,
                "advisory_only": not (policy.alerts_enabled and gates_passed),
                "poll_interval_seconds": policy.poll_interval_seconds,
            },
            "machines": machines_summary,
            "notice": (
                "Automatic ML incident alerts are currently DISABLED (advisory monitoring only). "
                "Existing physical threshold rules and manual incident workflows remain separate."
                if not (policy.alerts_enabled and gates_passed)
                else "Gated ML early-warning alert engine is active. Physical threshold alerts remain independent."
            ),
        }

    @app.get("/api/v1/intelligence/health-predictions/{machine_id}")
    def get_machine_ml_predictions(
        machine_id: str,
        limit: int = Query(default=50, ge=1, le=200),
        user: Dict[str, Any] = Depends(get_user),
    ):
        """Return latest persisted ML prediction, live validation status, trend history, and separate alert breakdown."""
        machine = api["resolve_canonical_machine"](machine_id)
        check_machine(user, machine["machineCode"])
        if user.get("role") == "Operator" and machine["machineCode"] != user.get("assigned_machine"):
            raise HTTPException(403, "Operators may view ML predictions only for their assigned machine")
        canonical_id = machine.get("machineId") or machine_id

        now = api["_utcnow"]()
        policy = ml_monitor.policy()
        m_status = model_status()
        gates_passed, _ = evaluate_release_gate(m_status)
        engine = api["get_telemetry_engine"]()

        history = query_machine_prediction_history(engine, canonical_id, limit=limit, sql_fn=sql)
        latest = history[0] if history else None
        staleness = _prediction_staleness(latest, now, policy.poll_interval_seconds)

        # Evaluate real-time latest telemetry snapshot non-destructively too
        try:
            fleet_rows = [
                r.model_dump() if hasattr(r, "model_dump") else dict(r)
                for r in api["get_simulator_fleet_latest_readings"](user=user)
                if (r.machine_id if hasattr(r, "machine_id") else r.get("machine_id")) == canonical_id
            ]
        except Exception:
            fleet_rows = []
        live_eval = validate_and_prepare_ml_features(
            canonical_id,
            fleet_rows,
            now,
            stale_seconds=policy.stale_seconds,
            alignment_seconds=policy.alignment_seconds,
        ) if fleet_rows else None

        alerts = query_machine_alert_breakdown(engine, machine["machineCode"], sql_fn=sql)

        return {
            "machine_id": canonical_id,
            "machine_code": machine["machineCode"],
            "machine_name": machine.get("displayName", machine["machineCode"]),
            "checked_at": now.isoformat().replace("+00:00", "Z"),
            "advisory_only": not (policy.alerts_enabled and gates_passed),
            "alerts_enabled": policy.alerts_enabled and gates_passed,
            "model": {
                "status": m_status.get("status"),
                "name": m_status.get("model"),
                "version": m_status.get("version"),
                "artifact_source": m_status.get("artifact_source"),
            },
            "latest_prediction": {
                **(latest or {}),
                **staleness,
            } if latest else None,
            "live_validation": live_eval,
            "history": history,
            "alert_breakdown": alerts,
            "notice": (
                "Persisted ML prediction reflects uncalibrated scores trained on synthetic failure horizons. "
                "ML alerts, threshold-rule alerts, and manual incidents are tracked separately."
            ),
        }

    @app.get("/api/v1/admin/ml/status")
    def get_admin_ml_status(user: Dict[str, Any] = Depends(require_admin)):
        policy = ml_monitor.policy()
        m_status = model_status()
        gates_passed, gate_checks = evaluate_release_gate(m_status)
        engine = api["get_telemetry_engine"]()
        recent_preds = query_recent_predictions_for_drift(engine, limit=500, sql_fn=sql)
        mlops = build_mlops_overview(recent_preds)
        return {
            "checked_at": api["_utcnow"]().isoformat().replace("+00:00", "Z"),
            "policy": policy.to_dict(),
            "release_gates_passed": gates_passed,
            "release_gates": gate_checks,
            "alerts_effectively_active": bool(policy.alerts_enabled and gates_passed),
            "worker": {
                **ml_monitor.stats,
                "recent_errors": list(ml_monitor._recent_errors[-10:]),
                "tracker_states": ml_monitor.tracker.snapshot_states(),
            },
            "model": m_status,
            "mlops": mlops,
        }

    @app.put("/api/v1/admin/ml/policy")
    def update_admin_ml_policy(
        payload: MLPolicyUpdateRequest,
        request: Request,
        user: Dict[str, Any] = Depends(require_admin),
    ):
        try:
            next_policy = MLAlertPolicy(**payload.model_dump()).validated()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        m_status = model_status()
        gates_passed, gate_checks = evaluate_release_gate(m_status)
        engine = api["get_telemetry_engine"]()

        if next_policy.alerts_enabled and not gates_passed:
            failed = [g["label"] for g in gate_checks if not g["passed"]]
            try:
                with engine.begin() as conn:
                    if api.get("_audit_insert"):
                        api["_audit_insert"](
                            conn,
                            employee_id=user["id"],
                            employee_work_id=user["work_id"],
                            employee_name=user["full_name"],
                            role=user["role"],
                            session_id=user.get("session_id"),
                            request=request,
                            event_type="ml_policy_blocked",
                            resource_type="ml_policy",
                            resource_id="predictive_maintenance",
                            details=f"Blocked enabling ML alerts; unmet release gates: {'; '.join(failed)}"[:450],
                        )
            except Exception:
                pass
            raise HTTPException(
                409,
                "Cannot enable automatic ML incident creation until all validation release gates pass: "
                + "; ".join(failed),
            )

        with engine.begin() as conn:
            if api.get("_audit_insert"):
                api["_audit_insert"](
                    conn,
                    employee_id=user["id"],
                    employee_work_id=user["work_id"],
                    employee_name=user["full_name"],
                    role=user["role"],
                    session_id=user.get("session_id"),
                    request=request,
                    event_type="ml_policy_changed",
                    resource_type="ml_policy",
                    resource_id="predictive_maintenance",
                    details=json.dumps(next_policy.to_dict())[:450],
                )
        save_ml_policy(next_policy, ml_monitor.policy_path)
        ml_monitor.stats["monitoring_enabled"] = next_policy.monitoring_enabled
        ml_monitor.stats["alerts_enabled"] = next_policy.alerts_enabled and gates_passed
        return {
            "saved": True,
            "policy": next_policy.to_dict(),
            "release_gates_passed": gates_passed,
            "alerts_effectively_active": bool(next_policy.alerts_enabled and gates_passed),
        }

    @app.post("/api/v1/admin/ml/scan-now")
    def trigger_admin_ml_scan(request: Request, user: Dict[str, Any] = Depends(require_admin)):
        stats = _run_scan_cycle()
        return {"scanned": True, "worker": stats}

    @app.get("/api/v1/admin/ml/evaluation")
    def get_admin_ml_evaluation(user: Dict[str, Any] = Depends(require_admin)):
        engine = api["get_telemetry_engine"]()
        recent_preds = query_recent_predictions_for_drift(engine, limit=500, sql_fn=sql)
        return build_mlops_overview(recent_preds)

    return ml_monitor
