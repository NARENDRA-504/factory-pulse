-- ==============================================================================
-- FACTORYPULSE MIGRATION: END-TO-END ML PREDICTIVE MAINTENANCE LAYER
-- Compatible with MySQL 8.0+ (InnoDB, utf8mb4).
-- Purely additive: preserves all existing tables, telemetry fields, incidents,
-- and existing Power BI reporting views.
-- ==============================================================================

USE ziro_manufacturing;

-- 1. Persisted ML Prediction History
CREATE TABLE IF NOT EXISTS machine_health_predictions (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  prediction_id VARCHAR(64) NOT NULL UNIQUE,
  machine_id VARCHAR(32) NOT NULL COMMENT 'Canonical machine_id (e.g. MCH-001)',
  machine_code VARCHAR(32) NOT NULL COMMENT 'Canonical machine_code (e.g. CNC-5AX-001)',
  predicted_class VARCHAR(32) NOT NULL COMMENT 'Normal, Suspect, Critical, insufficient_data, not_applicable, unavailable',
  probability_normal DOUBLE NULL,
  probability_suspect DOUBLE NULL,
  probability_critical DOUBLE NULL,
  model_version INT NULL,
  model_name VARCHAR(64) NULL,
  model_sha256 CHAR(64) NULL,
  telemetry_timestamp TIMESTAMP(6) NULL,
  telemetry_signature CHAR(64) NOT NULL COMMENT 'Deterministic SHA-256 fingerprint preventing duplicate inference persistence',
  data_quality VARCHAR(32) NOT NULL DEFAULT 'UNKNOWN',
  inference_status VARCHAR(32) NOT NULL COMMENT 'shadow_only, insufficient_data, not_applicable, unavailable, error',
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
  INDEX idx_ml_pred_status_created (inference_status, created_at),
  CONSTRAINT fk_ml_pred_incident FOREIGN KEY (incident_id) REFERENCES incidents(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2. MLOps Evaluation & Validation Audit Table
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
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 3. Additive Power BI Analytical Views (never modify existing views)
CREATE OR REPLACE VIEW v_factorypulse_ml_latest_predictions AS
SELECT
  p.id,
  p.prediction_id,
  p.machine_id,
  p.machine_code,
  COALESCE(m.name, p.machine_code) AS machine_name,
  COALESCE(m.line_id, 'Unassigned') AS production_line,
  COALESCE(m.plant, 'Unassigned') AS plant,
  p.predicted_class,
  p.probability_normal,
  p.probability_suspect,
  p.probability_critical,
  p.model_version,
  p.model_name,
  p.telemetry_timestamp,
  p.data_quality,
  p.inference_status,
  p.advisory_only,
  p.alert_triggered,
  p.alert_suppressed_reason,
  p.incident_id,
  p.created_at AS predicted_at
FROM machine_health_predictions p
JOIN (
  SELECT machine_id, MAX(id) AS latest_id
  FROM machine_health_predictions
  GROUP BY machine_id
) latest ON latest.latest_id = p.id
LEFT JOIN machines m ON m.machine_code = p.machine_code;

CREATE OR REPLACE VIEW v_factorypulse_ml_fleet_health AS
SELECT
  COUNT(*) AS total_monitored_machines,
  SUM(CASE WHEN predicted_class = 'Normal' THEN 1 ELSE 0 END) AS normal_count,
  SUM(CASE WHEN predicted_class = 'Suspect' THEN 1 ELSE 0 END) AS suspect_count,
  SUM(CASE WHEN predicted_class = 'Critical' THEN 1 ELSE 0 END) AS critical_count,
  SUM(CASE WHEN inference_status = 'insufficient_data' THEN 1 ELSE 0 END) AS insufficient_data_count,
  SUM(CASE WHEN inference_status = 'not_applicable' THEN 1 ELSE 0 END) AS not_applicable_count,
  ROUND(AVG(probability_critical), 4) AS avg_critical_score,
  SUM(CASE WHEN alert_triggered = TRUE THEN 1 ELSE 0 END) AS active_alert_predictions,
  MAX(predicted_at) AS last_prediction_at
FROM v_factorypulse_ml_latest_predictions;

CREATE OR REPLACE VIEW v_factorypulse_ml_alert_summary AS
SELECT
  i.machine_code,
  CASE
    WHEN i.component_area LIKE 'ML early warning%' THEN 'ML_PREDICTIVE_ALERT'
    WHEN i.component_area LIKE 'Automatic sensor alert%' THEN 'THRESHOLD_RULE_ALERT'
    WHEN i.component_area LIKE 'Sensor anomaly analytics%' THEN 'SENSOR_ANOMALY_ANALYTICS'
    ELSE 'MANUAL_OR_OPERATOR_INCIDENT'
  END AS alert_origin,
  COUNT(*) AS total_incidents,
  SUM(CASE WHEN i.status <> 'Closed' THEN 1 ELSE 0 END) AS open_incidents,
  SUM(CASE WHEN i.status = 'Closed' THEN 1 ELSE 0 END) AS closed_incidents,
  MAX(i.created_at) AS latest_incident_at
FROM incidents i
GROUP BY
  i.machine_code,
  CASE
    WHEN i.component_area LIKE 'ML early warning%' THEN 'ML_PREDICTIVE_ALERT'
    WHEN i.component_area LIKE 'Automatic sensor alert%' THEN 'THRESHOLD_RULE_ALERT'
    WHEN i.component_area LIKE 'Sensor anomaly analytics%' THEN 'SENSOR_ANOMALY_ANALYTICS'
    ELSE 'MANUAL_OR_OPERATOR_INCIDENT'
  END;
