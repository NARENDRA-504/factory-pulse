"""Optional loopback adapter. Role checks and history isolation stay in FactoryPulse."""
import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from src.rag_pipeline import ask, call_backend, BackendUnavailable
from src.knowledge import retrieve

app = FastAPI(title='FactoryPulse mentor chatbot')


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    machine_id: str | None = Field(default=None, pattern=r'^MCH-\d{3}$')
    use_ai: bool = False
    prior_questions: list[str] = Field(default_factory=list, max_length=4)


def token_from(authorization):
    if not authorization or not authorization.startswith('Bearer ') or not authorization[7:].strip():
        raise HTTPException(401, 'Sign in to FactoryPulse and supply your session token.')
    return authorization[7:]


def forward_error(error):
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        if status in {400, 401, 403, 404, 422, 429}:
            raise HTTPException(status, 'FactoryPulse rejected the request. Check your session, machine access or question.') from None
    raise HTTPException(503, 'FactoryPulse API is unavailable. No live answer was generated.') from None


@app.get('/health')
def health():
    return {'status': 'ok', 'scope': 'adapter only; backend and MySQL not checked'}


@app.post('/chat')
def chat(payload: ChatRequest, authorization: str | None = Header(default=None)):
    token = token_from(authorization)
    if not payload.question.strip() or any(len(q) > 1000 for q in payload.prior_questions):
        raise HTTPException(422, 'Use a nonempty question and bounded history.')
    try:
        return ask(payload.question.strip(), token, payload.machine_id, payload.use_ai, payload.prior_questions)
    except (httpx.HTTPError, BackendUnavailable) as error:
        forward_error(error)


@app.post('/knowledge')
def knowledge(payload: ChatRequest, authorization: str | None = Header(default=None)):
    """Inspect the new single document; static guidance is never live telemetry."""
    token = token_from(authorization)
    try:
        call_backend('GET', '/api/v1/auth/me', token)
    except (httpx.HTTPError, BackendUnavailable) as error:
        forward_error(error)
    try:
        sources = retrieve(payload.question)
    except (ValueError, OSError):
        raise HTTPException(503, 'Run ingest.py to prepare the current knowledge document.') from None
    return {'answer': '\n\n'.join(f"[{s['id']}] {s['title']}: {s['text']}" for s in sources)
            or 'No relevant guidance found. Please rephrase.', 'sources': sources,
            'mode': 'static guidance only; no live machine readings'}
