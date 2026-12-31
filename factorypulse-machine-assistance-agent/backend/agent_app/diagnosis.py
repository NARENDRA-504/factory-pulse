from typing import Any

from .models import MachineEvent


def abnormality_category(abnormality: str, sensor_name: str) -> str:
    text = f"{abnormality} {sensor_name}".casefold().replace("_", " ")
    categories = {
        "vibration": ("vibration", "oscillation"),
        "temperature": ("temperature", "thermal", "overheat", "hot"),
        "pressure": ("pressure",),
        "speed": ("rpm", "speed", "overspeed", "underspeed"),
        "electrical": ("voltage", "current", "electrical", "power"),
        "coolant": ("coolant", "flow", "cooling"),
        "load": ("torque", "load"),
    }
    for category, terms in categories.items():
        if any(term in text for term in terms):
            return category
    return "unknown"


CAUSE_LIBRARY: dict[str, list[str]] = {
    "vibration": [
        "A change in alignment, balance, mounting, or bearing condition may contribute.",
        "A sensor mounting, calibration, or signal-quality issue may contribute.",
    ],
    "temperature": [
        "A change in load, cooling performance, lubrication, or ambient conditions may contribute.",
        "A sensor placement, calibration, or signal-quality issue may contribute.",
    ],
    "pressure": [
        "A process demand, restriction, leakage, or control-setting change may contribute.",
        "A pressure sensor or signal-quality issue may contribute.",
    ],
    "speed": [
        "A commanded speed, drive condition, process load, or control configuration change may contribute.",
        "A tachometer or signal-quality issue may contribute.",
    ],
    "electrical": [
        "A supply, connection, drive, or changing load condition may contribute.",
        "A measurement scale, sensor, or signal-quality issue may contribute.",
    ],
    "coolant": [
        "A coolant supply, restriction, pump, or process-demand change may contribute.",
        "A flow or temperature sensor issue may contribute.",
    ],
    "load": [
        "A process load, tooling, material, or operating-condition change may contribute.",
        "A torque/load measurement or signal-quality issue may contribute.",
    ],
    "unknown": [
        "The event does not provide enough sensor or machine context to narrow possible causes.",
    ],
}


def diagnose(event: MachineEvent, context: dict[str, Any] | None) -> dict[str, Any]:
    category = abnormality_category(event.abnormality_type, event.sensor_name)
    out_of_range = event.actual_value < event.expected_min or event.actual_value > event.expected_max
    range_text = (
        f"{event.expected_min:g}–{event.expected_max:g}"
    )
    if out_of_range:
        happened = (
            f"{event.sensor_name} was reported at {event.actual_value:g}, outside the supplied "
            f"expected range ({range_text}). The source classified this event as {event.prediction}."
        )
        concern = (
            f"The supplied reading is outside its stated range and the event severity is {event.severity}. "
            "A single event cannot establish the underlying fault or its duration."
        )
    else:
        happened = (
            f"The source reported {event.abnormality_type} and classified the event as {event.prediction}, "
            f"but the supplied value {event.actual_value:g} is within the stated range ({range_text})."
        )
        concern = (
            "The event label and numeric range do not agree. Verify units, thresholds, timestamp, and sensor "
            "quality before drawing a fault conclusion."
        )
    context_text = context.get("description", "").strip() if context else ""
    causes = [
        {"hypothesis": hypothesis, "basis": f"Category inferred from {event.abnormality_type!r} and {event.sensor_name!r}; not confirmed."}
        for hypothesis in CAUSE_LIBRARY[category]
    ]
    impact = (
        "If the condition persists, it could affect machine availability or product/process quality; this is a "
        "possibility, not an observed impact. Confirm using operating records and an approved site procedure."
    )
    inspection = [
        "Check the event timestamp, sensor name, engineering units, expected limits, and recent sensor trend.",
        "Compare with recent readings and related sensors; note whether the condition is persistent or isolated.",
        "Use only an approved, machine-specific SOP and follow the site's safety and authorization requirements.",
        "If the condition is critical, persistent, or unclear, contact the responsible maintenance supervisor.",
    ]
    evidence = [
        {"field": "abnormality_type", "value": event.abnormality_type},
        {"field": "sensor_name", "value": event.sensor_name},
        {"field": "actual_value", "value": event.actual_value},
        {"field": "expected_range", "value": event.expected_range},
        {"field": "source_prediction", "value": event.prediction},
        {"field": "severity", "value": event.severity},
    ]
    if context_text:
        evidence.append({"field": "machine_context", "value": context_text})
    return {
        "what_happened": happened,
        "why_concerning": concern,
        "possible_causes": causes,
        "potential_impact": impact,
        "inspection_steps": inspection,
        "evidence": evidence,
        "category": category,
        "context_available": bool(context),
    }
