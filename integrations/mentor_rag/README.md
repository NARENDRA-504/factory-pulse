# FactoryPulse mentor chatbot

Adapted from the supplied Adv_Rag-main ZIP. One readable knowledge document is
`data/factorypulse_knowledge.md`. It combines the six curated guidance sources
used by FactoryPulse; no operational records or credentials are in the document.

## Why two modes?

Replacing a company-policy PDF cannot implement live SQL authorization. This
small adapter therefore offers:

1. **Live `/chat` / `chatbot.py`:** forwards the signed-in session, question,
   selected machine and explicit AI choice to the existing FactoryPulse
   intelligence endpoint. That endpoint performs the same role checks, SQL
   retrieval, advanced RAG, citation checks and optional Gemini generation as
   the main website. Its answer/source JSON is returned unchanged. The existing
   website and voice interface continue to run unchanged.
2. **Static `/knowledge`:** retrieves passages from the single new document,
   after validating the user's session with FactoryPulse. It returns quoted
   guidance, not live readings or a generated diagnosis. The transparent JSON
   index is a basic keyword retriever, not a vector embedding model.

The live mode uses the main backend's existing curated knowledge/index. It does
not upload or silently replace the backend knowledge with this standalone file.
Edit the main curated guidance and rebuild its vectors for a runtime knowledge
change; the document here is a consolidated teaching/reference version.

## Run on Windows

Keep this folder separate from both app source folders. Start FactoryPulse's
API and MySQL normally first. From this folder in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe ingest.py
.\.venv\Scripts\python.exe chatbot.py
```

Enter an existing employee ID and password at the local console prompt. Password
input is hidden. Choose a machine you are allowed to access. Answer `y` to use
the main backend's already configured Gemini service, otherwise it returns local
evidence. No Groq key, new Gemini key or MySQL password is needed in this adapter.
For another backend origin set `FACTORYPULSE_API_URL` in your process; local HTTP
or HTTPS is required. Never use an untrusted endpoint with your credentials.

Optional local API (for another frontend):

```powershell
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8010
```

POST `/chat` with your existing FactoryPulse Bearer session and JSON:

```json
{"question":"What is the current temperature?","machine_id":"MCH-001","use_ai":false,"prior_questions":[]}
```

Use `/knowledge` with the same schema/session to inspect the new document. No
shared `session_id` store exists; the caller supplies at most four previous
questions and the main backend filters them. Changing machine in the console
clears history. API auth failures retain their status code. Backend errors do
not fall back to invented current values. No wildcard CORS policy is enabled.

## Changes from the uploaded code

- Replaced unrelated company-policy content with one FactoryPulse document.
- Replaced the public unauthenticated chat and arbitrary shared history store
  with authenticated delegation to the main app.
- Removed unconditional Groq delivery and its extra API key requirement.
- Removed loading of the uploaded FAISS/pickle files. The bundled index was for
  the old document. Nothing from it was deserialized or executed.
- Basic ingestion is JSON and can run without large model downloads. The main
  app continues using its existing optional local vector search and BM25.

This is deliberately **not a new independent LangChain inference backend**.
It retains the simple ingest -> retrieve -> answer structure while reusing the
verified backend for advanced behavior. The supplied ZIP's LangChain packages
were not installed into the working application's environment.

## Verification limits

Run the package tests with `python -m unittest discover -s tests -v`.
Tests use temporary indexes and a mocked FactoryPulse transport; they verify
auth forwarding, permission failures, unchanged sources, bounded questions,
document ingestion and stale-index rejection. They do not claim new provider,
physical microphone or live database acceptance. No real employee password or
model-provider key is shipped. Never publish environment files or sessions.
