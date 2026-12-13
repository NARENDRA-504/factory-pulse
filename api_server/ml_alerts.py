"""Gated ML alert engine with sustained critical confirmation, hysteresis, cooldown, and recovery tracking.

Completely separate from:
- fault_automation.py (fixed threshold rules)
- manual incident creation (POST /api/v1/incidents)

ML alert creation is DISABLED by default and blocked unless model validation release gates
have explicitly passed AND an Administrator enables ML alerting in policy.
"""
import datetime as dt
import json
from dataclasses import dataclass, asdict, field
from typing import Any, Dict, List, Optional, Tuple


ML_INCIDENT_COMPONENT_AREA = "ML early warning: Critical failure horizon"


@dataclass
class MLAlertPolicy:
    monitoring_enabled: bool = True
    poll_interval_seconds: int = 10
    stale_seconds: int = 30
    alignment_seconds: int = 5
    alerts_enabled: bool = False
    min_consecutive_critical: int = 3
    critical_score_threshold: float = 0.55
    suspect_score_threshold: float = 0.45
    hysteresis_exit_threshold: float = 0.35
    recovery_consecutive_normal: int = 3
    cooldown_seconds: int = 900
    notify_roles: List[str] = field(default_factory=lambda: ["Operator", "Supervisor", "Maintenance", "Manager"])

    def validated(self) -> "MLAlertPolicy":
        if not (5 <= int(self.poll_interval_seconds) <= 120):
            raise ValueError("poll_interval_seconds must be between 5 and 120")
        if not (10 <= int(self.stale_seconds) <= 300):
            raise ValueError("stale_seconds must be between 10 and 300")
        if not (1 <= int(self.alignment_seconds) <= 60):
            raise ValueError("alignment_seconds must be between 1 and 60")
        if not (2 <= int(self.min_consecutive_critical) <= 30):
            raise ValueError("min_consecutive_critical must be between 2 and 30")
        if not (0.35 <= float(self.critical_score_threshold) <= 0.99):
            raise ValueError("critical_score_threshold must be between 0.35 and 0.99")
        if not (0.30 <= float(self.suspect_score_threshold) <= 0.99):
            raise ValueError("suspect_score_threshold must be between 0.30 and 0.99")
        if not (0.05 <= float(self.hysteresis_exit_threshold) < float(self.critical_score_threshold)):
            raise ValueError("hysteresis_exit_threshold must be >= 0.05 and strictly below critical_score_threshold")
        if not (2 <= int(self.recovery_consecutive_normal) <= 30):
            raise ValueError("recovery_consecutive_normal must be between 2 and 30")
        if not (60 <= int(self.cooldown_seconds) <= 86400):
            raise ValueError("cooldown_seconds must be between 60 and 86400")
        return self

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MLAlertPolicy":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known).validated()


def evaluate_release_gate(status: Optional[Dict[str, Any]]) -> Tuple[bool, List[Dict[str, Any]]]:
    """Check whether trained model release gates permit ML alert generation."""
    if not status or status.get("status") == "unavailable":
        return False, [{"key": "model_loaded", "label": "Verified model artifact loaded", "passed": False}]
    gate = status.get("release_gate") or {}
    checks = [
        {
            "key": "real_machine_validation",
            "label": "Representative real-machine validation completed",
            "passed": gate.get("real_machine_validation") is True,
        },
        {
            "key": "critical_recall_at_least_90_percent",
            "label": "Holdout Critical recall >= 90%",
            "passed": gate.get("critical_recall_at_least_90_percent") is True,
        },
        {
            "key": "critical_precision_at_least_80_percent",
            "label": "Holdout Critical precision >= 80%",
            "passed": gate.get("critical_precision_at_least_80_percent") is True,
        },
    ]
    return all(item["passed"] for item in checks), checks


class MLAlertTracker:
    """Stateful per-machine ML alert engine enforcing hysteresis, cooldown, and recovery tracking."""

    def __init__(self):
        self.states: Dict[str, Dict[str, Any]] = {}

    def reset(self):
        self.states.clear()

    def snapshot_states(self) -> Dict[str, Dict[str, Any]]:
        out = {}
        for mid, st in self.states.items():
            out[mid] = {
                "consecutive_critical": st["consecutive_critical"],
                "consecutive_recovery": st["consecutive_recovery"],
                "active_alert": st["active_alert"],
                "last_alert_at": st["last_alert_at"].isoformat() if st.get("last_alert_at") else None,
                "last_recovered_at": st["last_recovered_at"].isoformat() if st.get("last_recovered_at") else None,
                "last_telemetry_at": st["last_telemetry_at"].isoformat() if st.get("last_telemetry_at") else None,
            }
        return out

    def evaluate(
        self,
        *,
        machine_id: str,
        prediction: Dict[str, Any],
        now: dt.datetime,
        policy: MLAlertPolicy,
        release_gates_passed: bool,
        alert_eligible: bool = True,
    ) -> Dict[str, Any]:
        """Evaluate whether a prediction should raise an ML alert, suppress, hold, or transition to recovery.

        Does NOT modify DB state directly; caller commits any approved incident atomically.
        """
        st = self.states.setdefault(
            machine_id,
            {
                "consecutive_critical": 0,
                "consecutive_recovery": 0,
                "active_alert": False,
                "last_alert_at": None,
                "last_recovered_at": None,
                "last_telemetry_at": None,
            },
        )

        status = prediction.get("status")
        if status != "shadow_only":
            # Reset consecutive critical streak on non-operating or invalid data without losing cooldown
            st["consecutive_critical"] = 0
            st["consecutive_recovery"] = 0
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "not_evaluated",
                "suppressed_reason": f"inference_status_{status or 'unknown'}",
                "consecutive_critical": 0,
            }

        scores = prediction.get("relative_scores") or {}
        p_crit = float(scores.get("Critical") or 0.0)
        p_susp = float(scores.get("Suspect") or 0.0)
        predicted_class = prediction.get("classification")
        telemetry_ts_raw = prediction.get("latest_reading_at")
        telemetry_ts = None
        if telemetry_ts_raw:
            try:
                telemetry_ts = dt.datetime.fromisoformat(str(telemetry_ts_raw).replace("Z", "+00:00"))
                if telemetry_ts.tzinfo is None:
                    telemetry_ts = telemetry_ts.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                telemetry_ts = None

        # Prevent duplicate sample counting if telemetry timestamp did not advance
        same_sample = bool(
            telemetry_ts is not None
            and st["last_telemetry_at"] is not None
            and telemetry_ts <= st["last_telemetry_at"]
        )
        if telemetry_ts is not None and not same_sample:
            st["last_telemetry_at"] = telemetry_ts

        # Recovery / hysteresis check when an active alert is open
        recovered = False
        is_recovery_reading = (
            predicted_class == "Normal"
            or (predicted_class != "Critical" and p_crit < policy.hysteresis_exit_threshold)
        )
        if is_recovery_reading:
            st["consecutive_critical"] = 0
            if st["active_alert"]:
                if not same_sample:
                    st["consecutive_recovery"] += 1
                if st["consecutive_recovery"] >= policy.recovery_consecutive_normal:
                    st["active_alert"] = False
                    st["consecutive_recovery"] = 0
                    st["last_recovered_at"] = now
                    recovered = True
            return {
                "should_trigger_alert": False,
                "recovered": recovered,
                "state": "recovered" if recovered else ("recovering" if st["active_alert"] else "normal"),
                "suppressed_reason": "recovered_below_hysteresis" if recovered else "no_critical_condition",
                "consecutive_critical": 0,
            }

        # Non-recovery Suspect or sub-threshold reading
        if predicted_class != "Critical" or p_crit < policy.critical_score_threshold:
            st["consecutive_critical"] = 0
            # Keep active_alert until hysteresis recovery is proven, reset recovery streak
            if p_crit >= policy.hysteresis_exit_threshold:
                st["consecutive_recovery"] = 0
            reason = (
                "suspect_advisory_only"
                if predicted_class == "Suspect" and p_susp >= policy.suspect_score_threshold
                else "below_critical_score_threshold"
            )
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "advisory_suspect" if predicted_class == "Suspect" else "hysteresis_hold",
                "suppressed_reason": reason,
                "consecutive_critical": 0,
            }

        # Critical prediction meeting critical_score_threshold
        st["consecutive_recovery"] = 0
        if not alert_eligible:
            st["consecutive_critical"] = 0
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "suppressed_idle",
                "suppressed_reason": "machine_idle_or_ineligible",
                "consecutive_critical": 0,
            }

        if not same_sample:
            st["consecutive_critical"] += 1

        if not policy.alerts_enabled:
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "shadow_critical",
                "suppressed_reason": "ml_alerts_disabled_by_policy",
                "consecutive_critical": st["consecutive_critical"],
            }

        if not release_gates_passed:
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "shadow_critical_gated",
                "suppressed_reason": "release_validation_gates_not_passed",
                "consecutive_critical": st["consecutive_critical"],
            }

        if st["consecutive_critical"] < policy.min_consecutive_critical:
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "pending_sustained_confirmation",
                "suppressed_reason": f"awaiting_consecutive_critical_{st['consecutive_critical']}_of_{policy.min_consecutive_critical}",
                "consecutive_critical": st["consecutive_critical"],
            }

        if st["active_alert"]:
            return {
                "should_trigger_alert": False,
                "recovered": False,
                "state": "active_alert_deduplicated",
                "suppressed_reason": "active_alert_open_pending_recovery",
                "consecutive_critical": st["consecutive_critical"],
            }

        if st["last_alert_at"] is not None:
            elapsed = (now - st["last_alert_at"]).total_seconds()
            if elapsed < policy.cooldown_seconds:
                return {
                    "should_trigger_alert": False,
                    "recovered": False,
                    "state": "cooldown_suppressed",
                    "suppressed_reason": f"cooldown_active_{int(policy.cooldown_seconds - elapsed)}s_remaining",
                    "consecutive_critical": st["consecutive_critical"],
                }

        # All release gates, policy opt-in, sustained samples, and cooldown cleared!
        st["active_alert"] = True
        st["last_alert_at"] = now
        return {
            "should_trigger_alert": True,
            "recovered": False,
            "state": "alert_triggered",
            "suppressed_reason": None,
            "consecutive_critical": st["consecutive_critical"],
        }
