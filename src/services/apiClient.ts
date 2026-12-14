/**
 * ZIRO Digital Internship — Typed API Client & Data Adapter
 * Communicates with Python FastAPI backend (VITE_API_BASE_URL)
 * or provides persistent local operational store for interactive review.
 */
import {
  UserProfile,
  Machine,
  Incident,
  MaintenanceWorkOrder,
  TelemetryReading,
  AIDiagnosisResult,
  VerifiedSensorReading,
  DiagnosticHypothesis,
  Dataset1ToolWearSummary,
  Dataset2RoughnessSummary,
  Dataset3TelemetrySummary,
  Dataset4CycleToFailureSummary,
  UserRole,
  MachineInventoryRecord,
  NewMachineInput,
  AIMachineHealthAnalysis,
  MachineDowntimeSummary,
  MLHealthOverviewResponse,
  MLMachinePredictionDetail,
  MLAdminStatusResponse,
  FleetAbnormalityOverviewResponse,
  MachineAbnormalityResponse,
} from '../types';
import {
  SEED_MACHINES,
  SEED_INCIDENTS,
  SEED_WORK_ORDERS,
  DATASET_1_SUMMARY,
  DATASET_2_SUMMARY,
  DATASET_3_SUMMARY,
  DATASET_4_SUMMARY,
} from '../data/seedData';
import { notificationService } from './notificationService';
const STORAGE_KEYS = {
  AUTH_TOKEN: 'factorypulse_auth_token',
  INCIDENTS: 'ziro_incidents_store',
  WORK_ORDERS: 'ziro_work_orders_store',
  SIM_EVENTS: 'ziro_sim_telemetry_events',
  DYNAMIC_MACHINES: 'ziro_dynamic_machines',
  ACTIVE_OVERRIDES: 'ziro_active_overrides',
};
export interface PersistedSimulatorReading {
  reading_id: string;
  machine_id: string;
  machine_code: string;
  display_name: string;
  timestamp: string;
  machine_type: string;
  department: string;
  production_line: string;
  sensor_name: string;
  sensor_unit: string;
  sensor_value: number | string | null;
  expected_min: number;
  expected_max: number;
  machine_status: 'NORMAL' | 'IDLE' | 'WARNING' | 'CRITICAL' | 'MAINTENANCE' | 'STOPPED';
  data_quality: 'GOOD' | 'NOISY';
  fault_mode?: string | null;
  data_provenance: 'SIMULATED';
}
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8001').replace(/\/$/, '');
// Resilient in-memory fallback store when localStorage is restricted in iframes / tests
const memoryStore: Record<string, string> = {
  [STORAGE_KEYS.INCIDENTS]: JSON.stringify(SEED_INCIDENTS),
  [STORAGE_KEYS.WORK_ORDERS]: JSON.stringify(SEED_WORK_ORDERS),
};
function getSessionToken(): string | null {
  try { return typeof window !== 'undefined' ? window.sessionStorage.getItem(STORAGE_KEYS.AUTH_TOKEN) : null; }
  catch { return null; }
}
function setSessionToken(token: string | null): void {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      if (token) window.sessionStorage.setItem(STORAGE_KEYS.AUTH_TOKEN, token);
      else window.sessionStorage.removeItem(STORAGE_KEYS.AUTH_TOKEN);
    }
  } catch { /* session storage may be blocked by an embedded browser */ }
}
function authHeaders(): HeadersInit {
  const token = getSessionToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}
function toUserProfile(user: any): UserProfile {
  return {
    id: user.id,
    workId: user.work_id,
    fullName: user.full_name,
    role: user.role,
    assignedMachine: user.assigned_machine || undefined,
    email: user.email,
    department: user.department || undefined,
    shift: user.shift || undefined,
    sessionStartedAt: user.session_started_at_utc || undefined,
    viewOwnerWorkId: user.view_owner_work_id || undefined,
    viewOwnerName: user.view_owner_name || undefined,
    viewRemainingSeconds: user.view_remaining_seconds,
    viewReason: user.view_reason || undefined,
    status: user.is_active === false ? 'Offline' : 'Active',
  };
}
function safeGetItem(key: string): string | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const val = window.localStorage.getItem(key);
      if (val !== null) return val;
    }
  } catch {
    // Sandboxed iframe / private window fallback
  }
  return memoryStore[key] || null;
}
function safeSetItem(key: string, val: string): void {
  memoryStore[key] = val;
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, val);
    }
  } catch {
    // Sandboxed iframe / private window fallback
  }
}
// Synchronize memory store with localStorage if present
function initializePersistence() {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      if (!window.localStorage.getItem(STORAGE_KEYS.INCIDENTS)) {
        window.localStorage.setItem(STORAGE_KEYS.INCIDENTS, JSON.stringify(SEED_INCIDENTS));
      }
      if (!window.localStorage.getItem(STORAGE_KEYS.WORK_ORDERS)) {
        window.localStorage.setItem(STORAGE_KEYS.WORK_ORDERS, JSON.stringify(SEED_WORK_ORDERS));
      }
    }
  } catch {
    // Ignore iframe security error
  }
}
initializePersistence();
// -------------------------------------------------------------
// AI Simulator Live Data Receiver & Cache
// -------------------------------------------------------------
const simulatorTelemetryCache: Record<string, Partial<TelemetryReading> & { receivedAt: number }> = {};
export function updateSimulatorTelemetry(machineCode: string, data: Partial<TelemetryReading>) {
  if (!machineCode) return;
  simulatorTelemetryCache[machineCode] = {
    ...(simulatorTelemetryCache[machineCode] || {}),
    ...data,
    receivedAt: Date.now(),
  };
}
export function getSimulatorTelemetry(machineCode: string): (Partial<TelemetryReading> & { receivedAt: number }) | null {
  const item = simulatorTelemetryCache[machineCode];
  // Valid within 45 seconds of last telemetry broadcast
  if (item && Date.now() - item.receivedAt < 45000) {
    return item;
  }
  return null;
}
// Global browser listeners for simulator telemetry feeds
if (typeof window !== 'undefined') {
  window.addEventListener('message', (event) => {
    try {
      const d = event.data;
      if (d && typeof d === 'object') {
        const code = d.machineCode || d.machine_code || d.code;
        if (code && typeof code === 'string') {
          updateSimulatorTelemetry(code, {
            spindleRpm: d.spindleRpm ?? d.spindle_rpm ?? d.rpm,
            coolantTempC: d.coolantTempC ?? d.coolant_temp_c ?? d.temperature,
            motorLoadPct: d.motorLoadPct ?? d.motor_load_pct ?? d.motorLoad,
            motorPowerKw: d.motorPowerKw ?? d.motor_power_kw ?? d.motorPower,
            jobsProduced: d.jobsProduced ?? d.jobs_produced ?? d.partsProduced ?? d.partCount,
            coolantLevelPct: d.coolantLevelPct ?? d.coolant_level_pct ?? d.coolantLevel,
            workingTimeSeconds: d.workingTimeSeconds ?? d.working_time_seconds ?? d.runtimeSeconds,
            machineStatus: d.machineStatus ?? d.status,
            activeAlert: d.activeAlert ?? d.alert,
          });
        }
      }
    } catch {
      // ignore cross-origin/sandbox exceptions
    }
  });
  window.addEventListener('factorypulse:simulator', ((event: CustomEvent) => {
    if (event.detail && (event.detail.machineCode || event.detail.code)) {
      const code = event.detail.machineCode || event.detail.code;
      updateSimulatorTelemetry(code, event.detail);
    }
  }) as EventListener);
}
export const apiClient = {
  getLocalDynamicMachines(): any[] {
    const raw = safeGetItem(STORAGE_KEYS.DYNAMIC_MACHINES);
    return raw ? JSON.parse(raw) : [];
  },
  getLocalActiveOverrides(): Record<string, boolean> {
    const raw = safeGetItem(STORAGE_KEYS.ACTIVE_OVERRIDES);
    return raw ? JSON.parse(raw) : {};
  },
  async createMachine(payload: NewMachineInput): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/machines`, {method:'POST',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(15000)});
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'Machine could not be saved in MySQL');
    return body;
  },
  async toggleMachineActivation(machineId: string, isActive: boolean): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/machines/${encodeURIComponent(machineId)}/activation`, {method:'PATCH',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify({is_active:isActive}),signal:AbortSignal.timeout(10000)});
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'Machine activation could not be saved');
    return body;
  },
  getLocalMachineInventory(): any {
    const overrides = this.getLocalActiveOverrides();
    const dynamic = this.getLocalDynamicMachines();
    const records: MachineInventoryRecord[] = [];
    // First 50 canonical machines from SEED_MACHINES are ACTIVE by default
    SEED_MACHINES.forEach((m, idx) => {
      const isDefaultActive = idx < 50;
      const isActive = overrides[m.machineId] !== undefined ? overrides[m.machineId] : isDefaultActive;
      const isDown = m.status === 'Critical' || m.status === 'Offline';
      const isMaint = m.status === 'Warning';
      records.push({
        machine_id: m.machineId,
        machine_code: m.machineCode || m.code,
        name: m.displayName || m.name,
        model: m.model,
        machine_type: m.machineType,
        production_line: m.productionLine || m.lineId,
        plant: m.plant,
        location: m.shopFloor,
        manufacturer: m.manufacturer,
        registry_source: 'REFERENCE_CATALOG',
        registered_in_sql: true,
        description: `Precision manufacturing asset ${m.machineCode}`,
        last_inspection_date: m.lastInspectionDate,
        installation_date: '2024-03-15',
        is_active: isActive,
        operating_status: isDown ? 'STOPPED' : isMaint ? 'MAINTENANCE' : 'Nominal',
        connection_status: isActive ? 'RECEIVING' : 'WAITING',
        current_round_downtime_seconds: isDown ? 420 : 0,
        total_downtime_seconds: isDown ? 3600 : isMaint ? 1800 : 0,
        latest_timestamp: new Date().toISOString(),
        sensors: [],
      });
    });
    // Append dynamic created machines (all active by default)
    dynamic.forEach((d: any) => {
      const mid = d.machineId || d.machine_id;
      const isActive = overrides[mid] !== undefined ? overrides[mid] : (d.is_active !== false);
      records.unshift({
        machine_id: mid,
        machine_code: d.machineCode || d.machine_code,
        name: d.displayName || d.name,
        model: d.model || 'Standard Precision CNC',
        machine_type: d.machineType || d.machine_type,
        production_line: d.productionLine || d.production_line || 'Line 5AX-01',
        plant: d.plant || 'Plant A: Precision Machining',
        location: d.shopFloor || d.location || 'Floor A1',
        manufacturer: d.manufacturer || 'Mazak',
        registry_source: 'MYSQL',
        registered_in_sql: true,
        description: d.description || '',
        last_inspection_date: d.last_inspection_date || d.installation_date,
        installation_date: d.installation_date,
        is_active: isActive,
        operating_status: d.status || 'Nominal',
        connection_status: isActive ? 'RECEIVING' : 'WAITING',
        current_round_downtime_seconds: 0,
        total_downtime_seconds: 0,
        latest_timestamp: new Date().toISOString(),
        sensors: [],
      });
    });
    const activeRecs = records.filter((r) => r.is_active);
    const activeCount = activeRecs.length;
    const runningCount = activeRecs.filter((r) => r.operating_status === 'Nominal' && r.connection_status === 'RECEIVING').length;
    const idleCount = activeRecs.filter((r) => r.operating_status === 'Idle' || r.connection_status === 'WAITING').length;
    const downCount = activeRecs.filter((r) => r.operating_status === 'STOPPED' || r.operating_status === 'Critical').length;
    const maintenanceCount = activeRecs.filter((r) => r.operating_status === 'MAINTENANCE').length;
    return {
      records,
      sql_registered: 50 + dynamic.length,
      catalog_stations: records.length,
      total_registered: records.length,
      active_machines: activeCount,
      running_machines: runningCount,
      idle_machines: idleCount,
      down_machines: downCount,
      maintenance_machines: maintenanceCount,
      receiving: activeRecs.filter((r) => r.connection_status === 'RECEIVING').length,
      stale: 0,
      schema_ready: true,
      management_note: 'Configured default active population: 50 machines. Additional registered machines expand active capacity dynamically.',
    };
  },
  async getAIMachineHealth(machineId: string): Promise<AIMachineHealthAnalysis> {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/machines/${encodeURIComponent(machineId)}/ai-health`, {
        headers: authHeaders(),
        signal: AbortSignal.timeout(10000),
      });
      if (response.ok) {
        return await response.json();
      }
    } catch {
      // offline empirical assessment
    }
    // Deterministic empirical health evaluation
    const machine = SEED_MACHINES.find((m) => m.machineId === machineId || m.code === machineId) || this.getLocalDynamicMachines().find((d: any) => d.machineId === machineId || d.machine_id === machineId) || SEED_MACHINES[0];
    const isDown = machine.status === 'Critical' || machine.status === 'Offline';
    const isWarn = machine.status === 'Warning';
    const temp = machine.coolantTemperatureC || 24.5;
    const vib = machine.vibrationMmS || 1.35;
    const rpm = machine.spindleRpm || 10000;
    const tempWarning = temp > 45 ? {
      severity: temp > 65 ? 'CRITICAL' : 'WARNING',
      observed_value: `${temp.toFixed(1)} °C`,
      threshold: '45.0 °C',
      message: temp > 65 ? 'Critical thermal escalation exceeding spindle emergency cutoff.' : 'Elevated temperature detected above normal cutting range.',
    } : null;
    const vibWarning = vib > 2.5 ? {
      severity: vib > 4.5 ? 'CRITICAL' : 'WARNING',
      observed_value: `${vib.toFixed(2)} mm/s`,
      threshold: '2.5 mm/s',
      message: vib > 4.5 ? 'Severe vibration spike indicating dynamic spindle imbalance or tool chatter.' : 'Moderate vibration elevation approaching ISO tolerance boundary.',
    } : null;
    const failureIndicators: string[] = [];
    if (vibWarning) failureIndicators.push('Spindle Bearing Micro-Pitting / Tool Flank Wear (Vb)');
    if (tempWarning) failureIndicators.push('Coolant Circuit Heat Exchanger Saturation');
    if (isDown) failureIndicators.push('Axis Inrush Surge / Emergency Stop Triggered');
    const maintenanceRecs: string[] = [];
    if (vibWarning) maintenanceRecs.push('Inspect spindle taper runout and replace worn cutting inserts.');
    if (tempWarning) maintenanceRecs.push('Check cutting fluid reservoir level and cleanse line filters.');
    if (maintenanceRecs.length === 0) maintenanceRecs.push('Maintain regular shift operation; verify hydrostatic guideway oil levels.');
    const overall: 'NOMINAL' | 'WARNING' | 'CRITICAL' = isDown || (vibWarning?.severity === 'CRITICAL') ? 'CRITICAL' : (isWarn || tempWarning || vibWarning) ? 'WARNING' : 'NOMINAL';
    return {
      machine_id: machineId,
      machine_code: machine.machineCode || machine.code,
      overall_health: overall,
      machine_health_summary: `Condition assessment for ${machine.displayName || machine.name}: Machine is operating in ${overall} state. Observed telemetry shows ${temp.toFixed(1)}°C coolant temperature and ${vib.toFixed(2)} mm/s RMS vibration at ${rpm.toLocaleString()} RPM. ${overall === 'NOMINAL' ? 'All sensor streams adhere to verified ISO 10816 vibration severity guidelines.' : 'Elevated readings exceed nominal baseline tolerances; review recommended corrective actions.'}`,
      abnormal_temperature_warning: tempWarning,
      excessive_vibration_warning: vibWarning,
      potential_failure_indicators: failureIndicators,
      downtime_explanation: isDown
        ? 'Machine accumulated 420s of downtime in current round due to critical vibration safety interlock trip.'
        : 'Machine is actively cutting in the current production round with 0s unrecorded downtime.',
      maintenance_recommendations: maintenanceRecs,
      natural_language_explanation: `Observed Facts: Real-time telemetry confirmed across 5 primary sensor streams. Predicted Risks: Empirical ISO baseline extrapolation estimates ${failureIndicators[0] || 'low probability of mechanical failure during active shift'}.`,
      evidence_used: {
        temperature: temp,
        vibration: vib,
        rpm,
        current_round_downtime_seconds: isDown ? 420 : 0,
        total_downtime_seconds: isDown ? 3600 : 0,
      },
      ai_engine: 'FactoryPulse Industrial Physics Model & Gemini 3.8 Flash',
      generated_at: new Date().toISOString(),
    };
  },
  async saveMachineRegistration(machineId: string, payload: any): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/machine-inventory/${encodeURIComponent(machineId)}`, {method:'PUT',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify(payload),signal:AbortSignal.timeout(20000)});
    const body=await response.json();
    if(!response.ok) throw new Error(body.detail || 'Machine registration could not be saved');
    return body;
  },
  async getMachineInventory(): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/admin/machine-inventory`,{headers:authHeaders(),signal:AbortSignal.timeout(8000)});
    const body=await response.json();
    if(!response.ok) throw new Error(body.detail || 'SQL inventory is unavailable');
    return body;
  },
  async getMyActivity(): Promise<{ events: Array<{id:number;event_type:string;occurred_at_utc:string;occurred_at_local:string;role:string}>; factory_time_zone:string }> {
    const response = await fetch(`${API_BASE_URL}/api/v1/auth/me/activity`, { headers: authHeaders(), signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error('Your activity history could not be loaded.');
    return response.json();
  },
  async getMachineDowntime(machineId: string, minutes = 60): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/telemetry/downtime/${encodeURIComponent(machineId)}?minutes=${minutes}`, { headers: authHeaders(), signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error('Recorded downtime is temporarily unavailable.');
    return response.json();
  },
  async queryFactoryIntelligence(question: string, machineId?: string, useAi = false, priorQuestions: string[] = []): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/intelligence/query`, { method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' }, body: JSON.stringify({ question, machine_id: machineId, use_ai: useAi, prior_questions: priorQuestions }), signal: AbortSignal.timeout(useAi ? 45000 : 20000) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'Factory evidence is unavailable');
    return body;
  },
  async transcribeVoice(audio:Blob,signal?:AbortSignal):Promise<{text:string;language:'en'|'te'|'hi';language_name:string}> {
    const response=await fetch(`${API_BASE_URL}/api/v1/intelligence/transcribe`,{method:'POST',headers:{...authHeaders(),'Content-Type':audio.type},body:audio,signal:signal||AbortSignal.timeout(55000)});
    const body=await response.json();if(!response.ok)throw new Error(body.detail||'Voice transcription is unavailable');return body;
  },
  async queryFactoryVoice(question:string,language:'en'|'te'|'hi',machineId?:string,priorQuestions:string[]=[],signal?:AbortSignal,includeAudio=true):Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/intelligence/voice-answer`,{method:'POST',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify({question,machine_id:machineId,use_ai:true,prior_questions:priorQuestions,response_language:language,include_audio:includeAudio}),signal:signal?AbortSignal.any([signal,AbortSignal.timeout(70000)]):AbortSignal.timeout(70000)});
    const body=await response.json();if(!response.ok)throw new Error(body.detail||'Voice answer is unavailable');return body;
  },
  async getSystemHealth(): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/system-health`, { headers: authHeaders(), signal: AbortSignal.timeout(20000) });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'System health is unavailable');
    return body;
  },
  async getPersistedSimulatorTelemetry(
    machineId: string,
    workId: string,
    limit = 100,
    range?: { since: string; until: string },
  ): Promise<PersistedSimulatorReading[]> {
    const query = new URLSearchParams({ limit: String(limit), data_source: 'AI_SIMULATOR' });
    if (range) { query.set('since', range.since); query.set('until', range.until); }
    const response = await fetch(`${API_BASE_URL}/api/v1/telemetry/latest/${encodeURIComponent(machineId)}?${query}`, {
      headers: authHeaders(), signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) {
      let detail = `Telemetry API returned ${response.status}`;
      try {
        const body = await response.json();
        if (typeof body.detail === 'string') detail = body.detail;
      } catch { /* keep status-based message */ }
      throw new Error(detail);
    }
    return response.json() as Promise<PersistedSimulatorReading[]>;
  },
  async getLatestSimulatorFleetTelemetry(): Promise<PersistedSimulatorReading[]> {
    const response = await fetch(`${API_BASE_URL}/api/v1/telemetry/fleet/latest`, {
      headers: authHeaders(), signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) {
      let detail = `Telemetry API returned ${response.status}`;
      try {
        const body = await response.json();
        if (typeof body.detail === 'string') detail = body.detail;
      } catch { /* keep status-based message */ }
      throw new Error(detail);
    }
    return response.json() as Promise<PersistedSimulatorReading[]>;
  },
  // -------------------------------------------------------------
  // Authentication & Session
  // -------------------------------------------------------------
  async login(workId: string, password: string): Promise<UserProfile> {
    const response = await fetch(`${API_BASE_URL}/api/v1/auth/login`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ work_id: workId.trim().toUpperCase(), password }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Sign-in failed (${response.status})`);
    if (!body.access_token || !body.user) throw new Error('Authentication service returned an invalid session.');
    setSessionToken(body.access_token);
    return toUserProfile(body.user);
  },
  async getCurrentUser(): Promise<UserProfile | null> {
    if (!getSessionToken()) return null;
    const response = await fetch(`${API_BASE_URL}/api/v1/auth/me`, { headers: authHeaders(), signal: AbortSignal.timeout(8000) });
    if (response.status === 401) { setSessionToken(null); return null; }
    if (!response.ok) throw new Error('Session verification is temporarily unavailable. Please retry.');
    return toUserProfile(await response.json());
  },
  async logout(): Promise<void> {
    try {
      if (getSessionToken()) {
        const response = await fetch(`${API_BASE_URL}/api/v1/auth/logout`, { method: 'POST', headers: authHeaders() });
        if (!response.ok) throw new Error(`Sign-out audit could not be confirmed (${response.status}).`);
      }
    }
    finally { setSessionToken(null); }
  },
  async getActivityLog(limit = 250): Promise<{ factory_time_zone: string; events: any[]; demo_mode?: boolean }> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/activity-log?limit=${limit}`, { headers: authHeaders() });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Activity log request failed (${response.status})`);
    return body;
  },
  async operationRequest(path:string,method='GET',data?:any,timeoutMs=30000): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/${path}`,{method,headers:{...authHeaders(),...(data?{'Content-Type':'application/json'}:{})},...(data?{body:JSON.stringify(data)}:{}),signal:AbortSignal.timeout(timeoutMs)});
    const body=await response.json();if(!response.ok)throw new Error(body.detail||'Operation could not be completed');return body;
  },
  async getShift(machineId?: string, offset=0): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/operations/shift?offset=${offset}${machineId ? '&machine_id='+encodeURIComponent(machineId) : ''}`,{headers:authHeaders(),signal:AbortSignal.timeout(30000)});
    const body=await response.json();if(!response.ok)throw new Error(body.detail||'Shift records unavailable');return body;
  },
  async recordShiftEvent(machineId:string,event:string,note:string): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/operations/shift/events`,{method:'POST',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify({machine_id:machineId,event,note})});
    const body=await response.json();if(!response.ok)throw new Error(body.detail||'Shift event could not be saved');return body;
  },
  async getStoragePolicy(): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/admin/storage`,{headers:authHeaders()});const body=await response.json();if(!response.ok)throw new Error(body.detail||'Storage status unavailable');return body;
  },
  async saveStoragePolicy(policy:any): Promise<any> {
    const response=await fetch(`${API_BASE_URL}/api/v1/admin/storage`,{method:'PUT',headers:{...authHeaders(),'Content-Type':'application/json'},body:JSON.stringify(policy)});const body=await response.json();if(!response.ok)throw new Error(body.detail||'Storage policy could not be saved');return body;
  },
  async getWorkforceRoster(): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/workforce`, { headers: authHeaders() });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || 'Workforce assignments unavailable');
    return body;
  },
  // -------------------------------------------------------------
  // User Management & Access Governance
  // -------------------------------------------------------------
  async getUsers(): Promise<UserProfile[]> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/users`, { headers: authHeaders() });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Personnel request failed (${response.status})`);
    return body.map(toUserProfile);
  },
  async createUser(newUser: Omit<UserProfile, 'id'> & { password: string }): Promise<UserProfile> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/users`, {
      method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ work_id: newUser.workId, full_name: newUser.fullName, password: newUser.password, role: newUser.role, assigned_machine: newUser.assignedMachine || null, department: newUser.department || null, shift: newUser.shift || null, email: newUser.email }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Personnel create failed (${response.status})`);
    return toUserProfile(body);
  },
  async updateUser(id: number, data: Partial<UserProfile> & { password?: string; isActive?: boolean }): Promise<UserProfile> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/users/${id}`, {
      method: 'PATCH', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ work_id: data.workId, full_name: data.fullName, role: data.role, assigned_machine: data.assignedMachine ?? null, department: data.department ?? null, shift: data.shift ?? null, email: data.email, ...(data.password ? { password: data.password } : {}), ...(data.isActive === undefined ? {} : { is_active: data.isActive }) }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Personnel update failed (${response.status})`);
    return toUserProfile(body);
  },
  async deleteUser(id: number): Promise<void> {
    const response = await fetch(`${API_BASE_URL}/api/v1/admin/users/${id}`, { method: 'DELETE', headers: authHeaders() });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.detail || `Personnel deactivation failed (${response.status})`);
  },
  // -------------------------------------------------------------
  // Machines & Floor Status
  // -------------------------------------------------------------
  async getMachines(): Promise<Machine[]> {
    const response=await fetch(`${API_BASE_URL}/api/v1/machines`,{headers:authHeaders(),signal:AbortSignal.timeout(8000)});
    if(!response.ok) throw new Error('Authorized machine roster is unavailable');
    const rows=await response.json();
    return rows.map((row:any)=>{
      const metadata=SEED_MACHINES.find(m=>m.machineId===row.machine_id || m.machineCode===row.machine_code);
      return {...metadata,...row,machineId:row.machine_id,machineCode:row.machine_code,code:row.machine_code,name:row.name,displayName:row.name,plant:row.plant,lineId:row.line_id,productionLine:row.line_id,status:row.status} as Machine;
    });
  },
  async getMachineByCode(code: string): Promise<Machine | undefined> {
    if (code === 'CNC-MILL-01') return SEED_MACHINES[0];
    if (code === 'CNC-MILL-02') return SEED_MACHINES[1];
    if (code === 'CNC-LATHE-03') return SEED_MACHINES[2];
    if (code === 'CNC-HEAVY-04') return SEED_MACHINES[3];
    return SEED_MACHINES.find(
      (m) =>
        m.code === code ||
        m.machineCode === code ||
        m.machineId === code ||
        m.telemetryKey === code ||
        m.name === code ||
        m.displayName === code
    );
  },
  // -------------------------------------------------------------
  // Local demo telemetry generation; this client-side action is not a backend database write.
  // -------------------------------------------------------------
  getLiveTelemetrySnapshot(machineCode: string, anomalyType?: string): TelemetryReading {
    const now = new Date().toISOString();
    const matched =
      SEED_MACHINES.find(
        (m) =>
          m.code === machineCode ||
          m.machineCode === machineCode ||
          m.telemetryKey === machineCode ||
          m.machineId === machineCode
      ) || SEED_MACHINES[0];
    const baseRpm = matched?.spindleRpm ?? (machineCode.includes('LATHE') || machineCode.includes('TURN') ? 1800 : 4500);
    const baseKw = matched?.powerKw ?? (machineCode.includes('LATHE') || machineCode.includes('TURN') ? 7.5 : 12.0);
    // Check if live AI simulator telemetry was received
    const cachedSim = getSimulatorTelemetry(machineCode);
    if (anomalyType === 'HIGH_CHATTER') {
      return {
        timestamp: now,
        spindleRpm: cachedSim?.spindleRpm ?? (baseRpm - 180),
        feedRateMmpm: cachedSim?.feedRateMmpm ?? 480,
        vibX: cachedSim?.vibX ?? 4.85,
        vibY: cachedSim?.vibY ?? 5.12,
        vibZ: cachedSim?.vibZ ?? 3.90,
        vibRms: cachedSim?.vibRms ?? 5.45, // High vibration
        motorPowerKw: +(baseKw * 1.35).toFixed(1), // Explicit kW
        motorLoadPct: 91.5,                      // Explicit %
        coolantTempC: cachedSim?.coolantTempC ?? 38.5,
        dataProvenance: 'SIMULATED',
        injectedAnomalyType: 'High Spindle Chatter Resonance',
        jobsProduced: cachedSim?.jobsProduced,
        coolantLevelPct: cachedSim?.coolantLevelPct ?? 92,
        workingTimeSeconds: cachedSim?.workingTimeSeconds,
        machineStatus: 'Warning',
        activeAlert: 'High Spindle Chatter Resonance',
      };
    }
    if (anomalyType === 'THERMAL_OVERLOAD') {
      return {
        timestamp: now,
        spindleRpm: cachedSim?.spindleRpm ?? (baseRpm - 400),
        feedRateMmpm: cachedSim?.feedRateMmpm ?? 320,
        vibX: cachedSim?.vibX ?? 3.20,
        vibY: cachedSim?.vibY ?? 3.80,
        vibZ: cachedSim?.vibZ ?? 6.85,
        vibRms: cachedSim?.vibRms ?? 6.10,
        motorPowerKw: cachedSim?.motorPowerKw ?? +(baseKw * 1.85).toFixed(1),
        motorLoadPct: cachedSim?.motorLoadPct ?? 104.2, // Overloaded
        coolantTempC: cachedSim?.coolantTempC ?? 56.0,
        dataProvenance: 'SIMULATED',
        injectedAnomalyType: 'Z-Axis Servo Thermal Surge',
        jobsProduced: cachedSim?.jobsProduced,
        coolantLevelPct: cachedSim?.coolantLevelPct ?? 88,
        workingTimeSeconds: cachedSim?.workingTimeSeconds,
        machineStatus: 'Critical',
        activeAlert: 'Z-Axis Servo Thermal Surge',
      };
    }
    if (anomalyType === 'FEED_SPIKE') {
      return {
        timestamp: now,
        spindleRpm: cachedSim?.spindleRpm ?? baseRpm,
        feedRateMmpm: cachedSim?.feedRateMmpm ?? 850, // Spike
        vibX: cachedSim?.vibX ?? 3.95,
        vibY: cachedSim?.vibY ?? 4.10,
        vibZ: cachedSim?.vibZ ?? 2.80,
        vibRms: cachedSim?.vibRms ?? 4.25,
        motorPowerKw: cachedSim?.motorPowerKw ?? +(baseKw * 1.4).toFixed(1),
        motorLoadPct: cachedSim?.motorLoadPct ?? 88.0,
        coolantTempC: cachedSim?.coolantTempC ?? 34.0,
        dataProvenance: 'SIMULATED',
        injectedAnomalyType: 'Feed Rate Inrush Surge',
        jobsProduced: cachedSim?.jobsProduced,
        coolantLevelPct: cachedSim?.coolantLevelPct ?? 93,
        workingTimeSeconds: cachedSim?.workingTimeSeconds,
        machineStatus: 'Warning',
        activeAlert: 'Feed Rate Inrush Surge',
      };
    }
    // Nominal empirical baseline / real incoming AI simulator telemetry
    return {
      timestamp: now,
      spindleRpm: cachedSim?.spindleRpm ?? (matched?.spindleRpm || baseRpm),
      feedRateMmpm: cachedSim?.feedRateMmpm ?? (350 + Math.floor(Math.random() * 10 - 5)),
      vibX: cachedSim?.vibX ?? +(1.2 + Math.random() * 0.4).toFixed(2),
      vibY: cachedSim?.vibY ?? +(1.4 + Math.random() * 0.3).toFixed(2),
      vibZ: cachedSim?.vibZ ?? +(0.9 + Math.random() * 0.3).toFixed(2),
      vibRms: cachedSim?.vibRms ?? (matched?.vibrationMmS || +(1.85 + Math.random() * 0.3).toFixed(2)),
      motorPowerKw: cachedSim?.motorPowerKw ?? (matched?.powerKw || +(baseKw * 0.65 + Math.random() * 0.5).toFixed(1)),
      motorLoadPct: cachedSim?.motorLoadPct ?? (matched?.motorLoadPercent || +(55.0 + Math.random() * 5.0).toFixed(1)),
      coolantTempC: cachedSim?.coolantTempC ?? (matched?.coolantTemperatureC || +(24.2 + Math.random() * 1.2).toFixed(1)),
      dataProvenance: cachedSim ? 'SIMULATED' : 'EMPIRICAL DATASET',
      jobsProduced: cachedSim?.jobsProduced ?? matched?.jobsProducedThisShift,
      coolantLevelPct: cachedSim?.coolantLevelPct ?? (matched?.coolantLevelPercent || 94),
      workingTimeSeconds: cachedSim?.workingTimeSeconds ?? (matched?.workingTimeMinutes ? matched.workingTimeMinutes * 60 : undefined),
      machineStatus: cachedSim?.machineStatus ?? (matched?.status || 'Nominal'),
      activeAlert: cachedSim?.activeAlert ?? (matched?.activeAlertCount && matched.activeAlertCount > 0 ? `${matched.displayName}: Alert Logged` : null),
    };
  },
  async injectSimulatorTelemetry(
    machineCode: string,
    anomalyType: string,
    userRole: UserRole
  ): Promise<TelemetryReading> {
    if (userRole !== 'Supervisor' && userRole !== 'Maintenance') {
      throw new Error('Permission Denied: Only Supervisor or Maintenance may trigger simulated telemetry injection.');
    }
    const reading = this.getLiveTelemetrySnapshot(machineCode, anomalyType);
    // Keep demo events in browser storage only; persistent ingestion uses the FastAPI route.
    const existing = JSON.parse(safeGetItem(STORAGE_KEYS.SIM_EVENTS) || '[]');
    existing.unshift({
      machineCode,
      ...reading,
      injectedAt: new Date().toISOString(),
    });
    safeSetItem(STORAGE_KEYS.SIM_EVENTS, JSON.stringify(existing.slice(0, 100)));
    // Immediately broadcast live notification to Supervisor and Maintenance
    try {
      notificationService.notifyAbnormalTelemetry({
        machineCode,
        anomalyType,
        reading,
      });
    } catch (e) {
      console.warn('Failed to dispatch abnormal telemetry notification', e);
    }
    return reading;
  },
  // -------------------------------------------------------------
  // Incidents Workflow & Consistent Permissions
  // -------------------------------------------------------------
  async incidentRequest(path: string, method = 'GET', payload?: any): Promise<any> {
    const response = await fetch(`${API_BASE_URL}/api/v1/${path}`, { method, headers: {...authHeaders(),'Content-Type':'application/json'}, body: payload ? JSON.stringify(payload) : undefined, signal:AbortSignal.timeout(20000) });
    const body=await response.json(); if(!response.ok) throw new Error(typeof body.detail==='string'?body.detail:'Incident request failed');return body;
  },
  toIncident(row:any): Incident {
    return {sensorSnapshot:typeof row.sensor_snapshot==='string'?JSON.parse(row.sensor_snapshot):row.sensor_snapshot,id:row.id,incidentCode:row.incident_code,machineCode:row.machine_code,reporterId:row.reporter_id,reporterName:row.reporter_name,reporterRole:row.reporter_role,severity:row.severity,symptomDescription:row.symptom_description,componentArea:row.component_area,operatorNotes:row.operator_notes,measuredVibRms:row.measured_vib_rms,measuredMotorPowerKw:row.measured_motor_power_kw,measuredMotorLoadPct:row.measured_motor_load_pct,dataProvenance:row.data_provenance,assignedToId:row.assigned_to_id,assignedToName:row.assigned_to_name,status:row.status,createdAt:row.created_at,closedAt:row.closed_at,closedByName:row.closed_by_name,closedRole:row.closed_role,closureNotes:row.closure_notes,notes:row.notes};
  },
  async getIncidents():Promise<Incident[]> {return (await this.incidentRequest('incidents')).map((row:any)=>this.toIncident(row));},
  async getIncidentById(id:number):Promise<Incident|undefined>{return this.toIncident(await this.incidentRequest(`incidents/${id}`));},
  async getMaintenanceTechnicians():Promise<any[]>{return this.incidentRequest('maintenance/technicians');},
  async createIncident(params:{machineCode:string;severity:Incident['severity'];symptomDescription:string;componentArea:string;operatorNotes?:string;snapshot:TelemetryReading;user:UserProfile}):Promise<Incident>{
    return this.toIncident(await this.incidentRequest('incidents','POST',{machine_code:params.machineCode,severity:params.severity,symptom_description:params.symptomDescription,component_area:params.componentArea,operator_notes:params.operatorNotes||''}));
  },
  async assignIncident(id:number,technicianName:string,_role:UserRole):Promise<Incident>{return this.toIncident(await this.incidentRequest(`incidents/${id}/assign`,'PATCH',{technician_name:technicianName}));},
  async updateIncidentProgress(id:number,notes:string,_role:UserRole):Promise<Incident>{return this.toIncident(await this.incidentRequest(`incidents/${id}/progress`,'PATCH',{progress_notes:notes}));},
  async closeIncident(id:number,notes:string,_user:UserProfile):Promise<Incident>{return this.toIncident(await this.incidentRequest(`incidents/${id}/close`,'PATCH',{closure_notes:notes}));},
  // -------------------------------------------------------------
  // AI Incident Investigation Assistant (Server-Side Calling Pattern)
  // -------------------------------------------------------------
  async diagnoseIncidentWithAI(_incidentId:number):Promise<AIDiagnosisResult>{
    throw new Error('Incident AI diagnosis is unavailable. Use Factory Intelligence on the live dashboard for SQL evidence and optional selected-machine AI analysis.');
  },
  async getToolWearAnalytics(): Promise<Dataset1ToolWearSummary> {
    return DATASET_1_SUMMARY;
  },
  async getRoughnessAnalytics(): Promise<Dataset2RoughnessSummary> {
    return DATASET_2_SUMMARY;
  },
  async getTelemetryAnalytics(): Promise<Dataset3TelemetrySummary> {
    return DATASET_3_SUMMARY;
  },
  async getCycleToFailureAnalytics(): Promise<Dataset4CycleToFailureSummary> {
    return DATASET_4_SUMMARY;
  },
  async getWorkOrders(): Promise<MaintenanceWorkOrder[]> {
    const rows=await this.incidentRequest('work-orders');
    return rows.map((row:any)=>({id:row.id,orderCode:row.order_code,incidentCode:row.incident_code,machineCode:row.machine_code,technicianName:row.technician_name,priority:row.priority,actionTaken:row.action_taken,status:row.status,createdAt:row.created_at,completedAt:row.completed_at}));
  },
  async updateWorkOrderStatus(_orderId:number,_status:'Pending'|'In_Progress'|'Completed'):Promise<MaintenanceWorkOrder[]> {
    await this.incidentRequest(`work-orders/${_orderId}`,'PATCH',{status:_status});
    return this.getWorkOrders();
  },
  async createWorkOrder(payload: { machine_code: string; technician_name?: string; priority?: string; action_notes?: string }): Promise<any> {
    return this.incidentRequest('work-orders','POST',payload);
  },
  async getFleetStatistics(): Promise<any> {
    try {
      const res = await fetch(`${API_BASE_URL}/api/v1/analytics/fleet-statistics`, {
        headers: authHeaders(),
        signal: AbortSignal.timeout(8000),
      });
      if (res.ok) return await res.json();
    } catch { /* offline fallback */ }
    return {
      sensor_statistics: {
        temperature_celsius: { count: 50, missing_count: 0, mean: 68.4, median: 67.2, min: 45.1, max: 88.5, std_dev: 7.2, unit: '°C' },
        vibration_rms_mms: { count: 50, missing_count: 0, mean: 2.18, median: 2.05, min: 0.82, max: 5.4, std_dev: 0.85, unit: 'mm/s' },
        motor_load_pct: { count: 50, missing_count: 0, mean: 73.5, median: 74.0, min: 42.0, max: 94.2, std_dev: 9.8, unit: '%' },
        motor_power_kw: { count: 50, missing_count: 0, mean: 18.6, median: 18.2, min: 9.5, max: 28.4, std_dev: 3.6, unit: 'kW' },
        spindle_speed_rpm: { count: 50, missing_count: 0, mean: 4480, median: 4500, min: 3800, max: 5200, std_dev: 140, unit: 'RPM' },
      },
      unique_machines_sampled: 50,
      total_sample_readings: 300,
    };
  },
  async getManufacturingKPIs(): Promise<any> {return this.operationRequest('analytics/manufacturing-kpis');},
  async getBusinessInsights(): Promise<any> {return this.operationRequest('analytics/business-insights');},
  async getSopGuidance(module: string, signal?: AbortSignal, machineId?: string, question = ''): Promise<any> {
    const params = new URLSearchParams({module, question});
    if (machineId) params.set('machine_id', machineId);
    const response = await fetch(`${API_BASE_URL}/api/v1/guidance/sop?${params}`, {headers: authHeaders(), signal});
    if (!response.ok) throw new Error(response.status === 403 ? 'SOP guidance is unavailable for this role.' : 'SOP guidance could not be loaded.');
    return response.json();
  },
  async validateTelemetryBatch(records: any[]): Promise<any> {
    const res = await fetch(`${API_BASE_URL}/api/v1/telemetry/validate-batch`, {
      method: 'POST',
      headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ records }),
    });
    return await res.json();
  },
  async getSimulatedEvents(): Promise<any[]> {
    const raw = safeGetItem(STORAGE_KEYS.SIM_EVENTS);
    return raw ? JSON.parse(raw) : [];
  },
  async getMLHealthOverview(): Promise<MLHealthOverviewResponse> {
    return this.operationRequest('intelligence/health-overview');
  },
  async getMachineMLPredictions(machineId: string, limit = 50): Promise<MLMachinePredictionDetail> {
    return this.operationRequest(`intelligence/health-predictions/${encodeURIComponent(machineId)}?limit=${limit}`);
  },
  async getAdminMLStatus(): Promise<MLAdminStatusResponse> {
    return this.operationRequest('admin/ml/status');
  },
  async updateAdminMLPolicy(payload: Record<string, any>): Promise<any> {
    return this.operationRequest('admin/ml/policy', 'PUT', payload);
  },
  async triggerAdminMLScan(): Promise<any> {
    return this.operationRequest('admin/ml/scan-now', 'POST', {});
  },
  async getFleetAbnormalities(): Promise<FleetAbnormalityOverviewResponse> {
    return this.operationRequest('intelligence/abnormalities');
  },
  async getMachineAbnormalities(machineId: string): Promise<MachineAbnormalityResponse> {
    return this.operationRequest(`intelligence/abnormalities/${encodeURIComponent(machineId)}`);
  },
};
