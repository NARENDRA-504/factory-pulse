import json

import httpx

from .config import LLM_API_KEY, LLM_BASE_URL, LLM_MODEL
from .models import MachineEvent


def provider_state() -> str:
    supplied = bool(LLM_BASE_URL), bool(LLM_API_KEY), bool(LLM_MODEL)
    if any(supplied) and not all(supplied):
        return "misconfigured"
    return "configured" if all(supplied) else "rules_only"


async def rewrite_explanation(event: MachineEvent, baseline: dict) -> dict:
    state = provider_state()
    if state == "rules_only":
        return {**baseline, "reasoning_engine": "evidence_rules"}
    if state == "misconfigured":
        raise RuntimeError("LLM_BASE_URL, LLM_API_KEY, and LLM_MODEL must be configured together.")
    prompt = {
        "event": {
            "abnormality_type": event.abnormality_type,
            "severity": event.severity,
            "sensor_name": event.sensor_name,
            "actual_value": event.actual_value,
            "expected_range": event.expected_range,
            "prediction": event.prediction,
        },
        "evidence_based_draft": {
            "what_happened": baseline["what_happened"],
            "why_concerning": baseline["why_concerning"],
            "potential_impact": baseline["potential_impact"],
        },
    }
    request_body = {
        "model": LLM_MODEL,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "Analyze only the supplied event and evidence-based draft. Return JSON with exactly "
                    "what_happened, why_concerning, potential_impact (non-empty strings), and possible_causes "
                    "(a list of 1 to 4 short strings). Causes must be explicitly uncertain hypotheses; do not "
                    "assert a confirmed root cause. Do not add measurements, site-specific facts, or operating "
                    "procedures. Do not reveal private reasoning or chain of thought."
                ),
            },
            {"role": "user", "content": json.dumps(prompt, separators=(",", ":"))},
        ],
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as client:
        response = await client.post(
            LLM_BASE_URL + "/chat/completions",
            headers={"Authorization": "Bearer " + LLM_API_KEY},
            json=request_body,
        )
    response.raise_for_status()
    content = response.json()["choices"][0]["message"]["content"]
    rewritten = json.loads(content)
    fields = ("what_happened", "why_concerning", "potential_impact")
    if not isinstance(rewritten, dict) or any(
        not isinstance(rewritten.get(field), str) or not rewritten[field].strip() or len(rewritten[field]) > 2000
        for field in fields
    ):
        raise ValueError("The configured LLM returned an invalid diagnosis response.")
    causes = rewritten.get("possible_causes")
    if not isinstance(causes, list) or not 1 <= len(causes) <= 4 or any(
        not isinstance(cause, str) or not cause.strip() or len(cause) > 500 for cause in causes
    ):
        raise ValueError("The configured LLM returned invalid possible-cause hypotheses.")
    return {
        **baseline,
        **{field: rewritten[field].strip() for field in fields},
        "possible_causes": [
            {
                "hypothesis": cause.strip(),
                "basis": "Unconfirmed hypothesis generated from submitted event evidence; verify before relying on it.",
            }
            for cause in causes
        ],
        "reasoning_engine": "configured_llm_with_evidence_rules",
    }
