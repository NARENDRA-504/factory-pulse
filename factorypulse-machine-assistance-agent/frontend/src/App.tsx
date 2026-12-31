import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity, AlertTriangle, ArrowUpRight, Check, ChevronRight, CircleHelp,
  ClipboardCheck, Clock3, Gauge, History, LoaderCircle, LockKeyhole,
  MessageSquareText, Radio, RefreshCw, ShieldAlert, ShieldCheck, Siren,
  Sparkles, Thermometer, X,
} from "lucide-react";

const API_BASE = import.meta.env.VITE_API_URL || "http://127.0.0.1:8000";

type EventRecord = {
  event_id: string;
  machine_id: string;
  incident_id: string;
  abnormality_type: string;
  severity: string;
  sensor_name: string;
  actual_value: number;
  expected_range: string;
  prediction: string;
  timestamp: string;
};

type Diagnosis = {
  what_happened: string;
  why_concerning: string;
  possible_causes: { hypothesis: string; basis: string }[];
  potential_impact: string;
  inspection_steps: string[];
  evidence: { field: string; value: string | number }[];
  reasoning_engine: string;
};

type Sop = {
  sop_id: string;
  name: string;
  problem_description: string;
  safety_precautions: string[];
  inspection_procedure: string[];
  corrective_actions: string[];
  escalation_conditions: string[];
  verification_procedure: string[];
  source_reference: string;
  is_verified: boolean;
};

type AgentSession = {
  session_id: string;
  status: string;
  event: EventRecord;
  diagnosis: Diagnosis | null;
  sop_recommendation: { status: string; rationale: string; sop: Sop | null } | null;
  approval: {
    approval_id: string;
    proposed_action: string;
    status: string;
    decision_note?: string;
  } | null;
};

type TimelineEntry = {
  sequence: number;
  step: string;
  status: string;
  summary: string;
  evidence: { field: string; value: unknown }[];
  created_at: string;
};

type ConversationEntry = { role: string; content: string; created_at?: string };

type EventForm = {
  event_id: string;
  machine_id: string;
  incident_id: string;
  abnormality_type: string;
  severity: string;
  sensor_name: string;
  actual_value: string;
  expected_range: string;
  prediction: string;
  timestamp: string;
};

function freshEvent(): EventForm {
  const params = new URLSearchParams(window.location.search);
  const machineId = params.get("machine_id")?.trim().slice(0, 80) || "";
  const fromFactoryPulse = params.get("source") === "factorypulse";
  return {
    event_id: `EVT-${Date.now().toString().slice(-7)}`,
    machine_id: machineId || (fromFactoryPulse ? "" : "MCH-012"),
    incident_id: fromFactoryPulse ? "" : `INC-${Date.now().toString().slice(-7)}`,
    abnormality_type: fromFactoryPulse ? "" : "High Vibration",
    severity: fromFactoryPulse ? "Warning" : "Critical",
    sensor_name: fromFactoryPulse ? "" : "vibration_rms_mms",
    actual_value: fromFactoryPulse ? "" : "8.5",
    expected_range: fromFactoryPulse ? "" : "0.0-5.0",
    prediction: fromFactoryPulse ? "" : "Abnormal",
    timestamp: new Date().toISOString(),
  };
}

async function request<T>(path: string, token: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(`${API_BASE}/api/v1${path}`, { ...init, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${response.status}).`);
  }
  return data as T;
}

const stepLabel: Record<string, string> = {
  event_received: "Event received",
  event_validated: "Event validated",
  machine_context_retrieved: "Machine context retrieved",
  abnormality_analyzed: "Abnormality analyzed",
  sop_retrieved: "Verified SOP lookup",
  recommendation_generated: "Recommendation generated",
  human_approval: "Waiting for human approval",
  action_confirmed: "Action confirmed",
  action_cancelled: "Action cancelled",
};

function App() {
  const [role, setRole] = useState("operator");
  const [tokenInput, setTokenInput] = useState("");
  const [token, setToken] = useState(() => sessionStorage.getItem("machine-agent-token") || "");
  const [connected, setConnected] = useState(false);
  const [eventForm, setEventForm] = useState<EventForm>(freshEvent);
  const [events, setEvents] = useState<EventRecord[]>([]);
  const [activeSession, setActiveSession] = useState<AgentSession | null>(null);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [messages, setMessages] = useState<ConversationEntry[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);

  const api = useCallback(
    <T,>(path: string, init?: RequestInit) => request<T>(path, token, init),
    [token],
  );
  const canApprove = role === "maintenance" || role === "supervisor" || role === "admin";

  const loadEvents = useCallback(async (incidentId?: string) => {
    const query = incidentId ? `?incident_id=${encodeURIComponent(incidentId)}&limit=30` : "?limit=30";
    const result = await api<{ items: EventRecord[] }>(`/events${query}`);
    setEvents(result.items);
  }, [api]);

  const loadSession = useCallback(async (sessionId: string) => {
    const [details, stepData, messageData] = await Promise.all([
      api<AgentSession>(`/agent/sessions/${sessionId}`),
      api<{ timeline: TimelineEntry[] }>(`/agent/sessions/${sessionId}/timeline`),
      api<{ messages: ConversationEntry[] }>(`/agent/sessions/${sessionId}/messages`),
    ]);
    setActiveSession(details);
    setTimeline(stepData.timeline);
    setMessages(messageData.messages);
  }, [api]);

  useEffect(() => {
    if (!token) {
      setConnected(false);
      return;
    }
    let active = true;
    Promise.all([
      request<{ status: string }>(`/health`, ""),
      request<{ items: EventRecord[] }>(`/events?limit=30`, token),
    ]).then(([, result]) => {
      if (active) {
        setConnected(true);
        setEvents(result.items);
        setError("");
      }
    }).catch((cause: Error) => {
      if (active) {
        setConnected(false);
        setError(cause.message);
      }
    });
    return () => { active = false; };
  }, [token]);

  useEffect(() => {
    if (!activeSession?.session_id || activeSession.status !== "waiting_for_approval") return;
    const timer = window.setInterval(() => {
      api<{ timeline: TimelineEntry[] }>(`/agent/sessions/${activeSession.session_id}/timeline`)
        .then((result) => setTimeline(result.timeline))
        .catch((cause: Error) => setError(cause.message));
    }, 2500);
    return () => window.clearInterval(timer);
  }, [activeSession?.session_id, activeSession?.status, api]);

  const latestStatus = useMemo(() => {
    if (!activeSession) return "No analysis yet";
    if (activeSession.approval?.status === "pending") return "Review required";
    return activeSession.status.replaceAll("_", " ");
  }, [activeSession]);

  function signIn(event: React.FormEvent) {
    event.preventDefault();
    const cleaned = tokenInput.trim();
    if (!cleaned) {
      setError("Enter a local API token to connect.");
      return;
    }
    sessionStorage.setItem("machine-agent-token", cleaned);
    setToken(cleaned);
    setError("");
  }

  function signOut() {
    sessionStorage.removeItem("machine-agent-token");
    setToken("");
    setTokenInput("");
    setConnected(false);
    setActiveSession(null);
    setTimeline([]);
    setMessages([]);
  }

  async function submitEvent(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload = {
        ...eventForm,
        actual_value: Number(eventForm.actual_value),
      };
      const result = await api<{ event: EventRecord; duplicate: boolean }>("/events", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setNotice(result.duplicate ? "Existing event recognized; analysis reused when available." : "Event stored in the agent database.");
      const analyzed = await api<AgentSession>("/agent/analyze", {
        method: "POST",
        body: JSON.stringify({ event_id: result.event.event_id }),
      });
      await loadSession(analyzed.session_id);
      await loadEvents();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not analyze the event.");
    } finally {
      setBusy(false);
    }
  }

  async function analyzeExisting(eventId: string) {
    setBusy(true);
    setError("");
    try {
      const analyzed = await api<AgentSession>("/agent/analyze", {
        method: "POST",
        body: JSON.stringify({ event_id: eventId }),
      });
      await loadSession(analyzed.session_id);
      setHistoryOpen(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not analyze the event.");
    } finally {
      setBusy(false);
    }
  }

  async function askAgent(text = question) {
    if (!activeSession || !text.trim()) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ answer: string }>(`/agent/sessions/${activeSession.session_id}/questions`, {
        method: "POST",
        body: JSON.stringify({ question: text.trim() }),
      });
      setMessages((items) => [...items, { role: "user", content: text.trim() }, { role: "assistant", content: result.answer }]);
      setQuestion("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not send the question.");
    } finally {
      setBusy(false);
    }
  }

  async function decideApproval(decision: "confirm" | "cancel") {
    const approvalId = activeSession?.approval?.approval_id;
    if (!approvalId) return;
    setBusy(true);
    setError("");
    try {
      await api(`/approvals/${approvalId}/${decision}`, {
        method: "POST",
        body: JSON.stringify({ note: decision === "confirm" ? "Confirmed by human reviewer in the agent UI." : "Cancelled by human reviewer in the agent UI." }),
      });
      await loadSession(activeSession.session_id);
      setNotice(decision === "confirm"
        ? "Approved. The maintenance escalation was recorded only in this agent database."
        : "Cancelled. No action execution record was created.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not update approval.");
    } finally {
      setBusy(false);
    }
  }

  async function showHistory() {
    setHistoryOpen(true);
    try {
      await loadEvents(activeSession?.event.incident_id);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not load incident history.");
    }
  }

  async function refreshAll() {
    setBusy(true);
    try {
      await loadEvents(activeSession?.event.incident_id);
      if (activeSession) await loadSession(activeSession.session_id);
      setNotice("Agent data refreshed.");
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Refresh failed.");
    } finally {
      setBusy(false);
    }
  }

  const quickActions = [
    { label: "Explain problem", icon: CircleHelp, prompt: "Explain the problem in simple language." },
    { label: "Analyze abnormality", icon: Activity, action: () => activeSession && analyzeExisting(activeSession.event.event_id) },
    { label: "Show sensor details", icon: Gauge, prompt: "Show the sensor reading, expected range, and evidence." },
    { label: "Recommend SOP", icon: ClipboardCheck, prompt: "Is there a verified SOP for this event?" },
    { label: "Explain SOP steps", icon: ChevronRight, prompt: "Explain the relevant verified SOP steps." },
    { label: "Ask maintenance", icon: MessageSquareText, action: () => document.getElementById("question-input")?.focus() },
    { label: "Escalate to supervisor", icon: ArrowUpRight, action: () => document.getElementById("approval-panel")?.scrollIntoView({ behavior: "smooth" }) },
    { label: "Review incident history", icon: History, action: showHistory },
  ];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark"><Activity size={21} /></div>
          <div><strong>FactoryPulse</strong><span>Machine assistance</span></div>
        </div>
        <div className="nav-caption">WORKSPACE</div>
        <div className="nav-item active"><ShieldCheck size={17} /> Assistance console</div>
        <div className="nav-item"><History size={17} /> Incident history</div>
        <div className="sidebar-bottom">
          <div className="standalone-card">
            <div className="standalone-title"><LockKeyhole size={15} /> Independent service</div>
            <p>Embedded in FactoryPulse with a selected-machine handoff. The agent still has its own API, database, and sign-in.</p>
            <span className="safe-chip"><ShieldCheck size={13} /> No machine control</span>
          </div>
          <div className="sidebar-foot">Machine Assistance Agent <span>v1.0 API</span></div>
        </div>
      </aside>

      <main className="main-content">
        <header className="topbar">
          <div className="breadcrumb">Operations <ChevronRight size={14} /> <b>Machine assistance</b></div>
          <div className="topbar-actions">
            <span className={`connection ${connected ? "online" : "offline"}`}><i />{connected ? "Agent connected" : "Not connected"}</span>
            <button className="icon-button" onClick={refreshAll} disabled={!connected || busy} aria-label="Refresh">
              <RefreshCw size={16} className={busy ? "spin" : ""} />
            </button>
            {token && <button className="button button-quiet" onClick={signOut}>Disconnect</button>}
          </div>
        </header>

        <section className="page-heading">
          <div>
            <div className="eyebrow"><span className="eyebrow-line" /> MACHINE INTELLIGENCE</div>
            <h1>Machine assistance</h1>
            <p>Evidence-led diagnosis, verified procedures, and human-controlled actions.</p>
          </div>
          <div className="header-status"><span>ACTIVE SESSION</span><strong>{latestStatus}</strong></div>
        </section>

        {error && <div className="notice error" role="alert"><AlertTriangle size={17} />{error}<button onClick={() => setError("")} aria-label="Dismiss error"><X size={15} /></button></div>}
        {notice && <div className="notice success" role="status"><Check size={17} />{notice}<button onClick={() => setNotice("")} aria-label="Dismiss message"><X size={15} /></button></div>}

        <section className="safety-banner">
          <ShieldAlert size={19} />
          <div><strong>Human review required</strong><span>Analysis is advisory. This standalone agent cannot control machinery or create external work orders.</span></div>
          <span className="banner-tag">SAFETY BOUNDARY</span>
        </section>

        {!token && (
          <section className="connect-card">
            <div className="card-title-row"><div className="section-icon"><LockKeyhole size={18} /></div><div><h2>Connect to the local agent</h2><p>Use a development token generated for this standalone project.</p></div></div>
            <form className="connect-form" onSubmit={signIn}>
              <label>Role<select value={role} onChange={(event) => setRole(event.target.value)}><option value="operator">Operator</option><option value="maintenance">Maintenance</option><option value="supervisor">Supervisor</option><option value="admin">Administrator</option></select></label>
              <label>Bearer token<input value={tokenInput} onChange={(event) => setTokenInput(event.target.value)} type="password" autoComplete="off" placeholder="Paste local development token" /></label>
              <button className="button button-primary" type="submit">Connect <ArrowUpRight size={15} /></button>
            </form>
            <div className="connect-note">Generate credentials with <code>python scripts/create_local_config.py</code>. Tokens stay in your local session.</div>
          </section>
        )}

        <div className="dashboard-grid">
          <section className="card event-card">
            <div className="card-heading">
              <div><span className="card-kicker">INPUT</span><h2>Machine abnormality</h2></div>
              <span className="tiny-tag"><Radio size={13} /> API EVENT</span>
            </div>
            {new URLSearchParams(window.location.search).get("source") === "factorypulse" && (
              <p role="note" className="mb-4 rounded-lg border border-sky-200 bg-sky-50 p-3 text-xs leading-relaxed text-sky-900">
                FactoryPulse may prefill a machine ID, but it does not transfer incident details or sensor readings. Verify the machine and enter observed values before submitting.
              </p>
            )}
            <p className="card-subtitle">Submit a signed event to the separate agent API for analysis.</p>
            <form className="event-form" onSubmit={submitEvent}>
              <div className="field-grid">
                <label>Machine ID<input value={eventForm.machine_id} onChange={(e) => setEventForm({ ...eventForm, machine_id: e.target.value })} required /></label>
                <label>Incident ID<input value={eventForm.incident_id} onChange={(e) => setEventForm({ ...eventForm, incident_id: e.target.value })} required /></label>
                <label className="field-wide">Abnormality<input value={eventForm.abnormality_type} onChange={(e) => setEventForm({ ...eventForm, abnormality_type: e.target.value })} required /></label>
                <label>Severity<select value={eventForm.severity} onChange={(e) => setEventForm({ ...eventForm, severity: e.target.value })}><option>Info</option><option>Warning</option><option>Critical</option></select></label>
                <label>Sensor<input value={eventForm.sensor_name} onChange={(e) => setEventForm({ ...eventForm, sensor_name: e.target.value })} required /></label>
                <label>Actual value<input type="number" step="any" value={eventForm.actual_value} onChange={(e) => setEventForm({ ...eventForm, actual_value: e.target.value })} required /></label>
                <label>Expected range<input value={eventForm.expected_range} onChange={(e) => setEventForm({ ...eventForm, expected_range: e.target.value })} required /></label>
                <label className="field-wide">Source timestamp<input type="datetime-local" value={eventForm.timestamp.slice(0, 16)} onChange={(e) => setEventForm({ ...eventForm, timestamp: new Date(e.target.value).toISOString() })} required /></label>
              </div>
              <div className="sample-note"><AlertTriangle size={14} /> Form values are illustrative test data; they are not real FactoryPulse detections.</div>
              <button className="button button-primary submit-button" type="submit" disabled={!connected || busy}>
                {busy ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}
                Submit event & analyze
              </button>
            </form>
          </section>

          <section className="card alert-card">
            <div className="card-heading">
              <div><span className="card-kicker">EVENT REVIEW</span><h2>Assistance alert</h2></div>
              <span className={`severity-pill ${activeSession?.event.severity === "Critical" ? "critical" : ""}`}><span />{activeSession?.event.severity || "Awaiting event"}</span>
            </div>
            {activeSession ? (
              <>
                <div className="alert-machine"><div className="machine-icon"><Gauge size={21} /></div><div><strong>{activeSession.event.machine_id}</strong><span>Incident {activeSession.event.incident_id}</span></div><div className="alert-age"><Clock3 size={13} />{new Date(activeSession.event.timestamp).toLocaleString()}</div></div>
                <div className="alert-title"><Siren size={18} /><div><strong>{activeSession.event.abnormality_type}</strong><span>{activeSession.event.prediction} · {activeSession.event.sensor_name}</span></div></div>
                <div className="reading-strip">
                  <div><span>ACTUAL READING</span><strong>{activeSession.event.actual_value}</strong></div>
                  <div className="reading-divider" />
                  <div><span>EXPECTED RANGE</span><strong>{activeSession.event.expected_range}</strong></div>
                  <Thermometer className="reading-icon" size={19} />
                </div>
                <div className="alert-foot"><span>Event {activeSession.event.event_id}</span><span>Analysis {activeSession.diagnosis?.reasoning_engine || "pending"}</span></div>
              </>
            ) : (
              <div className="empty-alert"><div className="empty-rings"><Activity size={24} /></div><strong>No event analyzed</strong><span>Submit an abnormality event to start a contextual review.</span></div>
            )}
          </section>

          <section className="card diagnosis-card">
            <div className="card-heading">
              <div><span className="card-kicker">AGENT ASSESSMENT</span><h2>AI diagnosis</h2></div>
              <span className="confidence-tag"><Sparkles size={13} /> Evidence linked</span>
            </div>
            {activeSession?.diagnosis ? (
              <div className="diagnosis-content">
                <article><span className="mini-label">WHAT HAPPENED</span><p>{activeSession.diagnosis.what_happened}</p></article>
                <article className="concern-article"><span className="mini-label">WHY IT MATTERS</span><p>{activeSession.diagnosis.why_concerning}</p></article>
                <article><span className="mini-label">POSSIBLE CAUSES <em>UNCONFIRMED</em></span>
                  <ul className="cause-list">{activeSession.diagnosis.possible_causes.map((cause) => <li key={cause.hypothesis}><span /> <div>{cause.hypothesis}<small>{cause.basis}</small></div></li>)}</ul>
                </article>
                <article><span className="mini-label">POTENTIAL IMPACT</span><p>{activeSession.diagnosis.potential_impact}</p></article>
                <article><span className="mini-label">NEXT INSPECTION STEPS</span>
                  <ol className="inspection-list">{activeSession.diagnosis.inspection_steps.map((step, index) => <li key={step}><i>{index + 1}</i>{step}</li>)}</ol>
                </article>
              </div>
            ) : <div className="empty-state"><Activity size={21} /><span>Evidence-based diagnosis will appear here after analysis.</span></div>}
          </section>

          <section className="card sop-card">
            <div className="card-heading">
              <div><span className="card-kicker">KNOWLEDGE BASE</span><h2>Recommended SOP</h2></div>
              {activeSession?.sop_recommendation?.sop && <span className="verified-tag"><ShieldCheck size={13} /> VERIFIED</span>}
            </div>
            {activeSession?.sop_recommendation ? (
              activeSession.sop_recommendation.sop ? (
                <div className="sop-content">
                  <div className="sop-title"><div className="sop-mark"><ClipboardCheck size={20} /></div><div><strong>{activeSession.sop_recommendation.sop.name}</strong><span>{activeSession.sop_recommendation.sop.sop_id} · {activeSession.sop_recommendation.sop.source_reference}</span></div></div>
                  <p>{activeSession.sop_recommendation.sop.problem_description}</p>
                  <div className="safety-callout"><ShieldAlert size={16} /><span>{activeSession.sop_recommendation.sop.safety_precautions.join(" ")}</span></div>
                  <SopList title="Inspection procedure" items={activeSession.sop_recommendation.sop.inspection_procedure} />
                  <SopList title="Corrective actions" items={activeSession.sop_recommendation.sop.corrective_actions} />
                  <SopList title="Escalate if" items={activeSession.sop_recommendation.sop.escalation_conditions} />
                  <SopList title="Verification" items={activeSession.sop_recommendation.sop.verification_procedure} />
                </div>
              ) : (
                <div className="no-sop"><div className="no-sop-icon"><ShieldAlert size={20} /></div><strong>No verified SOP available</strong><p>{activeSession.sop_recommendation.rationale}</p><span>Escalate to qualified maintenance staff. Unverified procedures are never shown as approved guidance.</span></div>
              )
            ) : <div className="empty-state"><ClipboardCheck size={21} /><span>Verified procedure matching runs after an event is analyzed.</span></div>}
          </section>

          <section className="card workflow-card">
            <div className="card-heading">
              <div><span className="card-kicker">AUDIT TRAIL</span><h2>Agent workflow</h2></div>
              <span className="timeline-live"><i /> {timeline.length ? "LIVE TIMELINE" : "AWAITING EVENT"}</span>
            </div>
            {timeline.length ? (
              <div className="timeline">
                {timeline.map((item, index) => (
                  <div className={`timeline-item ${item.status === "waiting_for_approval" ? "pending" : "done"}`} key={`${item.sequence}-${item.step}`}>
                    <div className="timeline-marker">{item.status === "waiting_for_approval" ? <Clock3 size={14} /> : <Check size={14} />}</div>
                    <div className="timeline-body"><div className="timeline-title">{stepLabel[item.step] || item.step.replaceAll("_", " ")}<span>{item.status === "waiting_for_approval" ? "IN REVIEW" : "DONE"}</span></div><p>{item.summary}</p></div>
                    {index < timeline.length - 1 && <div className="timeline-connector" />}
                  </div>
                ))}
              </div>
            ) : <div className="empty-state"><Clock3 size={21} /><span>Every analysis and approval decision is recorded here.</span></div>}
            <div className="timeline-foot"><LockKeyhole size={13} /> Append-only audit records · Agent database</div>
          </section>

          <section className="card approval-card" id="approval-panel">
            <div className="card-heading">
              <div><span className="card-kicker">HUMAN-IN-THE-LOOP</span><h2>Action approval</h2></div>
              <span className={`approval-state ${activeSession?.approval?.status === "confirmed" ? "approved" : activeSession?.approval?.status === "cancelled" ? "cancelled" : ""}`}>
                {activeSession?.approval?.status || "Not started"}
              </span>
            </div>
            {activeSession?.approval ? (
              <>
                <div className="approval-message"><div className="approval-icon"><ShieldAlert size={18} /></div><div><strong>Proposed action</strong><p>{activeSession.approval.proposed_action}</p></div></div>
                <div className="approval-boundary"><LockKeyhole size={15} /> Confirm records a maintenance escalation in this agent only. It does not create an external work order or control equipment.</div>
                {activeSession.approval.status === "pending" && (
                  <div className="approval-actions">
                    <button className="button button-danger" disabled={!connected || !canApprove || busy} onClick={() => decideApproval("cancel")}><X size={15} /> Cancel action</button>
                    <button className="button button-approve" disabled={!connected || !canApprove || busy} onClick={() => decideApproval("confirm")}><Check size={15} /> Confirm & record</button>
                  </div>
                )}
                {!canApprove && activeSession.approval.status === "pending" && <div className="role-hint">Sign in with the Maintenance, Supervisor, or Admin role to decide this request.</div>}
                {activeSession.approval.status !== "pending" && <div className="decision-note"><Check size={15} />Decision recorded: {activeSession.approval.status}. No external system was changed.</div>}
              </>
            ) : <div className="empty-state"><ShieldCheck size={21} /><span>Approval requests are created after diagnosis and require an authorized human reviewer.</span></div>}
          </section>

          <section className="card conversation-card">
            <div className="card-heading">
              <div><span className="card-kicker">CONTEXTUAL ASSISTANT</span><h2>Ask about this incident</h2></div>
              <span className="conversation-context"><MessageSquareText size={13} /> Incident context</span>
            </div>
            <div className="quick-actions">
              {quickActions.map(({ label, icon: Icon, prompt, action }) => (
                <button key={label} disabled={!connected || !activeSession || busy} onClick={() => action ? action() : prompt && askAgent(prompt)}>
                  <Icon size={14} />{label}<ChevronRight size={13} className="quick-chevron" />
                </button>
              ))}
            </div>
            <div className="chat-log" aria-live="polite">
              {messages.length ? messages.map((message, index) => (
                <div key={`${message.role}-${index}`} className={`chat-message ${message.role === "user" ? "from-user" : "from-agent"}`}>
                  <span>{message.role === "user" ? "YOU" : "AGENT"}</span><p>{message.content}</p>
                </div>
              )) : <div className="chat-empty"><Sparkles size={16} />Ask a question to get an explanation grounded in this event’s evidence.</div>}
            </div>
            <form className="chat-input" onSubmit={(event) => { event.preventDefault(); void askAgent(); }}>
              <input id="question-input" value={question} onChange={(event) => setQuestion(event.target.value)} disabled={!connected || !activeSession} placeholder="Ask a maintenance question…" />
              <button type="submit" aria-label="Send question" disabled={!connected || !activeSession || !question.trim() || busy}><ArrowUpRight size={17} /></button>
            </form>
          </section>
        </div>

        {historyOpen && (
          <div className="modal-backdrop" role="presentation" onClick={() => setHistoryOpen(false)}>
            <section className="history-modal" role="dialog" aria-modal="true" aria-labelledby="history-title" onClick={(event) => event.stopPropagation()}>
              <div className="modal-header"><div><span className="card-kicker">AUDITABLE EVENT HISTORY</span><h2 id="history-title">Incident history</h2></div><button className="icon-button" onClick={() => setHistoryOpen(false)} aria-label="Close history"><X size={17} /></button></div>
              {events.length ? <div className="history-list">{events.map((item) => (
                <button key={item.event_id} className="history-row" onClick={() => analyzeExisting(item.event_id)}>
                  <span className="history-dot" /><span className="history-description"><strong>{item.machine_id} · {item.abnormality_type}</strong><small>{item.incident_id} · {item.event_id}</small></span><span className={`history-severity ${item.severity.toLowerCase()}`}>{item.severity}</span><ChevronRight size={15} />
                </button>
              ))}</div> : <div className="empty-state">No events recorded yet.</div>}
              <div className="modal-foot">Selecting an event reopens its existing analysis; duplicate events are not reprocessed.</div>
            </section>
          </div>
        )}
        <footer className="page-footer"><span>Standalone development instance</span><span>Advisory only <i /> Human approval required <i /> No physical control</span></footer>
      </main>
    </div>
  );
}

function SopList({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return <div className="sop-list"><strong>{title}</strong><ol>{items.map((item, index) => <li key={`${title}-${index}`}>{item}</li>)}</ol></div>;
}

export default App;
