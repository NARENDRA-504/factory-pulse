"""Narrow manufacturing chat scope; rejects unrelated requests before data/provider access."""
import re
from .chat_language import retrieval_text
DOMAIN=re.compile(r'\b(machine[\w]*|production|manufactur[\w]*|factory|plant[\w]*|fleet|sensor[\w]*|reading[\w]*|telemetry|rpm|spindle|vibrat[\w]*|temperatur[\w]*|pressure|voltage|torque|current|coolant|power|motor|downtime|stoppage|maintenance|repair[\w]*|backlog|inspection|incident[\w]*|work[ -]?order[\w]*|output|shift[\w]*|target[\w]*|quality|defect[\w]*|cycle[\w]*|throughput|oee|utilization|utilisation|alert[\w]*|fault[\w]*|tool[\w]*|safety|sop|health|predict[\w]*|abnormal[\w]*|condition[\w]*|history|diagnostic[\w]*|critical|MCH-\d+)\b',re.I)
UNRELATED=re.compile(r'\b(password[\w]*|credential[\w]*|api[ -]?key[\w]*|secret[\w]*|salary|salaries|payroll|politic[\w]*|election[\w]*|movie[\w]*|recipe[\w]*|poem[\w]*|joke[\w]*|football|cricket|horoscope|dating)\b',re.I)
FOLLOWUP=re.compile(r'^(why|how so|explain(?: more| that)?|what (?:does that|about that)|tell me more|summari[sz]e(?: that)?|compare(?: them| those)?|what should (?:i|we) do|is (?:it|that) (?:safe|normal)|and now|ఎందుకు|ఇంకా వివరించండి|ఇది సాధారణమా|దీనికి కారణం ఏమిటి|क्यों|ऐसा क्यों|और समझाइए|क्या यह सामान्य है)[?.!। ]*$',re.I)

def in_scope(question,prior_questions=()):
    question=retrieval_text(question)
    if UNRELATED.search(question):return False
    if DOMAIN.search(question):return True
    return bool(FOLLOWUP.fullmatch(question.strip()) and any(DOMAIN.search(retrieval_text(q)) and not UNRELATED.search(retrieval_text(q)) for q in prior_questions))
