"""Live mode reuses the same authorized RAG as the main app. Never queries SQL directly."""
import httpx
from .config import backend_url


class BackendUnavailable(Exception):
    pass


def call_backend(method, path, token=None, payload=None):
    headers = {'Authorization': f'Bearer {token}'} if token else {}
    try:
        with httpx.Client(base_url=backend_url(), timeout=60, follow_redirects=False, trust_env=False) as client:
            response = client.request(method, path, headers=headers, json=payload)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError:
        raise
    except (httpx.RequestError, ValueError):
        raise BackendUnavailable('FactoryPulse is unavailable. Start its API and check the local address.') from None


def ask(question, token, machine_id=None, use_ai=False, prior_questions=()):
    if not token:
        raise ValueError('Sign in to FactoryPulse first.')
    return call_backend('POST', '/api/v1/intelligence/query', token, {
        'question': question, 'machine_id': machine_id, 'use_ai': use_ai,
        'prior_questions': list(prior_questions)[-4:]})
