from pathlib import Path
from urllib.parse import urlparse
import os

ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE = ROOT / 'data/factorypulse_knowledge.md'
INDEX = ROOT / 'vectorstore/chunks.json'


def backend_url():
    value = os.getenv('FACTORYPULSE_API_URL', 'http://127.0.0.1:8001').rstrip('/')
    url = urlparse(value)
    local = url.hostname in {'127.0.0.1', 'localhost', '::1'}
    if (url.username or url.password or url.query or url.fragment or url.path
            or not url.hostname or not (url.scheme == 'https' or (local and url.scheme == 'http'))):
        raise ValueError('Use a localhost HTTP API address or an HTTPS API origin.')
    return value
