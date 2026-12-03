"""One-document retrieval with source hashes; no pickle or private data ingestion."""
import hashlib
import json
import re
from .config import KNOWLEDGE, INDEX

STOP = {'a', 'an', 'and', 'are', 'for', 'how', 'i', 'in', 'is', 'it', 'me',
        'my', 'of', 'the', 'to', 'what', 'please', 'tell', 'about', 'can'}


def terms(text):
    aliases = {'parts': 'part', 'readings': 'reading', 'shifts': 'shift',
               'alarms': 'incident', 'repair': 'maintenance', 'hot': 'temperature'}
    return {aliases.get(word, word) for word in re.findall(r'[a-z0-9]+', text.lower()) if word not in STOP}


def chunks(document=KNOWLEDGE):
    text = document.read_text(encoding='utf-8')
    if len(text.encode()) > 100_000:
        raise ValueError('Knowledge document exceeds the 100 KB limit.')
    result = []
    for section in re.split(r'(?m)^## ', text)[1:]:
        heading, _, body = section.partition('\n')
        for start in range(0, len(body.strip()), 900):
            passage = body.strip()[start:start + 1100]
            result.append({'id': f'K{len(result) + 1}', 'title': heading.strip(),
                           'text': passage, 'source': 'data/factorypulse_knowledge.md'})
    return result


def ingest():
    data = {'sha256': hashlib.sha256(KNOWLEDGE.read_bytes()).hexdigest(), 'chunks': chunks()}
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    return len(data['chunks'])


def retrieve(question, limit=3):
    if not INDEX.is_file():
        raise ValueError('Run python ingest.py first.')
    data = json.loads(INDEX.read_text(encoding='utf-8'))
    if data['sha256'] != hashlib.sha256(KNOWLEDGE.read_bytes()).hexdigest():
        raise ValueError('Knowledge changed. Run python ingest.py again.')
    query = terms(question)
    ranked = []
    for chunk in data['chunks']:
        overlap = query & terms(chunk['title'] + ' ' + chunk['text'])
        score = len(overlap) + 2 * len(query & terms(chunk['title']))
        if score:
            ranked.append((score, chunk))
    return [chunk for _, chunk in sorted(ranked, key=lambda row: (-row[0], row[1]['id']))[:limit]]
