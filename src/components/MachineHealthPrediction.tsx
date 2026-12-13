import React, { useEffect, useMemo, useState } from 'react';
import { apiClient } from '../services/apiClient';
import { MLMachinePredictionDetail, MLPredictionHistoryItem } from '../types';

const CLASS_STYLE: Record<string, { border: string; bg: string; text: string; dot: string; label: string }> = {
  Normal: { border: 'border-emerald-200', bg: 'bg-emerald-50', text: 'text-emerald-900', dot: 'bg-emerald-600', label: 'Normal' },
  Suspect: { border: 'border-amber-200', bg: 'bg-amber-50', text: 'text-amber-900', dot: 'bg-amber-500', label: 'Suspect' },
  Critical: { border: 'border-rose-200', bg: 'bg-rose-50', text: 'text-rose-900', dot: 'bg-rose-600', label: 'Critical' },
  insufficient_data: { border: 'border-slate-200', bg: 'bg-slate-100', text: 'text-slate-800', dot: 'bg-slate-400', label: 'Insufficient Data' },
  not_applicable: { border: 'border-slate-200', bg: 'bg-slate-100', text: 'text-slate-700', dot: 'bg-slate-400', label: 'Not Applicable' },
  unavailable: { border: 'border-slate-200', bg: 'bg-slate-100', text: 'text-slate-700', dot: 'bg-slate-400', label: 'Unavailable' },
};

function ScoreHistoryChart({ history }: { history: MLPredictionHistoryItem[] }) {
  const pts = useMemo(
    () =>
      history
        .filter((h) => h.inference_status === 'shadow_only' && h.probability_critical !== null)
        .slice(0, 30)
        .reverse(),
    [history],
  );
  if (pts.length < 2) {
    return (
      <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 p-3 text-xs text-slate-500">
        Prediction trend chart requires at least 2 scored cycles in MySQL prediction history.
      </p>
    );
  }
  const w = 640;
  const h = 140;
  const padL = 36;
  const padR = 14;
  const padT = 12;
  const padB = 22;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const toX = (i: number) => padL + (i / Math.max(1, pts.length - 1)) * plotW;
  const toY = (v: number) => padT + (1 - Math.max(0, Math.min(1, v))) * plotH;
  const pathFor = (getter: (item: MLPredictionHistoryItem) => number | null) =>
    pts
      .map((item, i) => `${i === 0 ? 'M' : 'L'}${toX(i).toFixed(1)},${toY(Number(getter(item) ?? 0)).toFixed(1)}`)
      .join(' ');

  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-3">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600">
        <span className="font-semibold text-slate-800">ML Score History (Last {pts.length} Cycles)</span>
        <span className="flex items-center gap-3">
          <span className="inline-flex items-center gap-1"><i className="h-2 w-2 rounded-full bg-rose-600" />Critical</span>
          <span className="inline-flex items-center gap-1"><i className="h-2 w-2 rounded-full bg-amber-500" />Suspect</span>
          <span className="inline-flex items-center gap-1"><i className="h-2 w-2 rounded-full bg-emerald-600" />Normal</span>
        </span>
      </div>
      <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label="ML prediction probability history chart" className="h-36 w-full">
        {[0, 0.5, 1].map((tick) => {
          const y = toY(tick);
          return (
            <g key={tick}>
              <line x1={padL} x2={w - padR} y1={y} y2={y} stroke="#e2e8f0" strokeDasharray={tick === 0 ? '0' : '4 4'} />
              <text x={padL - 6} y={y + 3} textAnchor="end" fontSize="9" fill="#64748b">{Math.round(tick * 100)}%</text>
            </g>
          );
        })}
        <path d={pathFor((p) => p.probability_normal)} fill="none" stroke="#059669" strokeWidth="1.8" />
        <path d={pathFor((p) => p.probability_suspect)} fill="none" stroke="#d97706" strokeWidth="1.8" />
        <path d={pathFor((p) => p.probability_critical)} fill="none" stroke="#e11d48" strokeWidth="2.2" />
      </svg>
    </div>
  );
}

export function MachineHealthPrediction({ machineId }: { machineId: string }) {
  const [liveState, setLiveState] = useState<{ owner: string; data: any; error: string }>({
    owner: '',
    data: null,
    error: '',
  });
  const [persistedState, setPersistedState] = useState<{
    owner: string;
    data: MLMachinePredictionDetail | null;
    error: string;
  }>({ owner: '', data: null, error: '' });

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    setLiveState({ owner: machineId, data: null, error: '' });
    setPersistedState({ owner: machineId, data: null, error: '' });

    const load = async () => {
      try {
        const [liveRes, histRes] = await Promise.allSettled([
          apiClient.operationRequest('intelligence/health-model/' + encodeURIComponent(machineId)),
          apiClient.getMachineMLPredictions(machineId, 30),
        ]);
        if (!active) return;

        if (liveRes.status === 'fulfilled') {
          setLiveState({ owner: machineId, data: liveRes.value, error: '' });
        } else {
          setLiveState({
            owner: machineId,
            data: null,
            error: liveRes.reason instanceof Error ? liveRes.reason.message : 'Model unavailable',
          });
        }

        if (histRes.status === 'fulfilled') {
          setPersistedState({ owner: machineId, data: histRes.value, error: '' });
        } else {
          setPersistedState({
            owner: machineId,
            data: null,
            error: histRes.reason instanceof Error ? histRes.reason.message : '',
          });
        }
      } finally {
        if (active) timer = window.setTimeout(load, 10000);
      }
    };

    if (machineId) void load();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [machineId]);

  const result = liveState.owner === machineId ? liveState.data : null;
  const detail = persistedState.owner === machineId ? persistedState.data : null;
  const latestSaved = detail?.latest_prediction || null;

  const displayClass =
    result?.classification ||
    (result?.status && result.status !== 'shadow_only' ? result.status : null) ||
    latestSaved?.predicted_class ||
    'unavailable';
  const style = CLASS_STYLE[displayClass] || CLASS_STYLE.unavailable;

  const scoresMap: Record<string, number> | null =
    result?.relative_scores ||
    (latestSaved && latestSaved.probability_normal !== null
      ? {
          Normal: Number(latestSaved.probability_normal),
          Suspect: Number(latestSaved.probability_suspect),
          Critical: Number(latestSaved.probability_critical),
        }
      : null);

  const sensorInputs: Record<string, any> | null =
    result?.sensor_inputs || latestSaved?.sensor_snapshot?.sensor_inputs || null;
  const outsideRange: string[] =
    result?.outside_training_range || latestSaved?.sensor_snapshot?.outside_training_range || [];
  const missingSensors: string[] =
    result?.missing_or_invalid_sensors || latestSaved?.sensor_snapshot?.missing_or_invalid_sensors || [];
  const validationReasons: Record<string, string> =
    result?.validation_reasons || latestSaved?.sensor_snapshot?.validation_reasons || {};

  return (
    <section aria-label="Machine health model" className="rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-teal-800">
            Individual Machine ML Health · {machineId}
          </p>
          <h2 className="mt-1 text-base font-semibold text-slate-900">Machine health early warning</h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-xs font-semibold ${style.border} ${style.bg} ${style.text}`}>
            <span className={`h-2 w-2 rounded-full ${style.dot}`} />
            {style.label}
          </span>
          <span className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700">
            {detail?.alerts_enabled ? 'ML Alerts Enabled' : 'Advisory Mode · ML Alerts Off'}
          </span>
          {latestSaved?.is_stale && (
            <span className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-900">
              Saved prediction stale ({latestSaved.prediction_age_seconds ?? '?'}s old)
            </span>
          )}
        </div>
      </div>

      <p className="mt-2 text-sm text-slate-700">
        {result?.classification
          ? `${machineId} · ${result.classification} · ${result.model || 'balanced_random_forest'} v${result.version ?? 2}`
          : result?.status === 'insufficient_data'
          ? 'Waiting for seven fresh, GOOD, aligned sensor channels'
          : result?.status
          ? result.status.replaceAll('_', ' ')
          : liveState.error || 'Checking saved machine readings…'}
      </p>
      <p className="mt-1 text-xs text-slate-500">
        {result?.notice || 'Synthetic-data classifier for human review. Predictions never control equipment or automatically close incidents.'}
      </p>

      {(result || latestSaved) && (
        <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-600 tabular-nums" aria-label="Prediction monitoring">
          <span>Model version: {result?.version ?? latestSaved?.model_version ?? 'unavailable'}</span>
          <span>Live checked: {result?.checked_at ? new Date(result.checked_at).toLocaleTimeString() : '—'}</span>
          <span>Last saved prediction: {latestSaved?.created_at ? new Date(latestSaved.created_at).toLocaleTimeString() : 'None persisted yet'}</span>
          <span>Newest sensor reading: {result?.latest_reading_at ? new Date(result.latest_reading_at).toLocaleTimeString() : latestSaved?.telemetry_timestamp ? new Date(latestSaved.telemetry_timestamp).toLocaleTimeString() : 'No eligible input'}</span>
          <span>Freshness / alignment window: {result?.max_reading_age_seconds ?? 30}s / {result?.max_alignment_seconds ?? 5}s</span>
        </div>
      )}

      {scoresMap && (
        <div className="mt-4">
          <div className="grid gap-3 sm:grid-cols-3">
            {(['Normal', 'Suspect', 'Critical'] as const).map((label) => {
              const val = Number(scoresMap[label] ?? 0);
              const barColor = label === 'Critical' ? 'bg-rose-600' : label === 'Suspect' ? 'bg-amber-500' : 'bg-emerald-600';
              return (
                <div key={label} className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
                  <div className="flex justify-between text-xs font-medium text-slate-700">
                    <span>{label}</span>
                    <span className="font-mono tabular-nums">{(val * 100).toFixed(1)}% score</span>
                  </div>
                  <div className="mt-1.5 h-2 rounded-full bg-slate-200">
                    <div className={`h-2 rounded-full ${barColor}`} style={{ width: `${Math.min(100, val * 100)}%` }} />
                  </div>
                </div>
              );
            })}
          </div>
          <p className="mt-2 text-[11px] text-slate-500">
            Uncalibrated classifier scores, not calibrated failure probabilities. Critical targets failure within 30 minutes; Suspect targets 30–120 minutes.
          </p>
        </div>
      )}

      {sensorInputs && (
        <div className="mt-4">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">Seven-Sensor Inputs Evaluated</h3>
          <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
            {Object.entries(sensorInputs).map(([featureKey, info]: [string, any]) => {
              const isOut = outsideRange.includes(featureKey);
              return (
                <div
                  key={featureKey}
                  className={`rounded-lg border p-2.5 text-xs ${
                    isOut ? 'border-amber-300 bg-amber-50' : 'border-slate-200 bg-slate-50'
                  }`}
                >
                  <span className="block truncate text-[10px] font-semibold uppercase text-slate-500">{info.sensor_name}</span>
                  <span className="mt-1 block font-mono text-sm font-semibold tabular-nums text-slate-900">
                    {Number(info.value).toLocaleString(undefined, { maximumFractionDigits: 2 })} {info.sensor_unit}
                  </span>
                  {isOut && <span className="mt-0.5 block text-[10px] font-medium text-amber-800">Outside train range</span>}
                </div>
              );
            })}
          </div>
          <p className="mt-2 text-[11px] text-slate-600">
            {result?.motor_load_proxy_caveat || 'Simulator Motor Load (%) is derived from torque range rather than direct electrical VFD load; verify domain match alongside physical thresholds.'}
          </p>
        </div>
      )}

      {!!missingSensors.length && (
        <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          <strong>Missing or invalid sensors:</strong> {missingSensors.join(', ')}
          {Object.keys(validationReasons).length > 0 && (
            <span className="mt-1 block text-[11px] text-amber-800">
              Reasons: {Object.entries(validationReasons).map(([k, v]) => `${k}: ${v}`).join(' · ')}
            </span>
          )}
        </div>
      )}

      {!!outsideRange.length && (
        <p className="mt-2 text-xs text-amber-800">
          Outside training distribution: {outsideRange.join(', ')}. Human engineering review required.
        </p>
      )}

      {detail && (
        <div className="mt-5 space-y-4 border-t border-slate-200 pt-4">
          <ScoreHistoryChart history={detail.history} />

          <div className="grid gap-3 md:grid-cols-4">
            <div className="rounded-lg border border-rose-200 bg-rose-50/40 p-3">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-rose-900">ML Predictive Alerts</p>
              <p className="mt-1 text-xl font-semibold tabular-nums text-rose-950">
                {detail.alert_breakdown.open_ml_alerts.length}
              </p>
              <p className="mt-0.5 text-[11px] text-rose-800">
                {detail.alerts_enabled ? 'Gated sustained-Critical triggers' : 'Disabled by release-gate policy'}
              </p>
            </div>
            <div className="rounded-lg border border-amber-200 bg-amber-50/40 p-3">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-900">Threshold Rule Alerts</p>
              <p className="mt-1 text-xl font-semibold tabular-nums text-amber-950">
                {detail.alert_breakdown.open_threshold_alerts.length}
              </p>
              <p className="mt-0.5 text-[11px] text-amber-800">Validated operating-limit rules</p>
            </div>
            <div className="rounded-lg border border-cyan-200 bg-cyan-50/40 p-3">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-cyan-900">Sensor Anomaly Analytics</p>
              <p className="mt-1 text-xl font-semibold tabular-nums text-cyan-950">
                {detail.alert_breakdown.open_anomaly_analytics_alerts?.length ?? 0}
              </p>
              <p className="mt-0.5 text-[11px] text-cyan-800">Multi-sensor pattern & trend alerts</p>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-700">Manual / Operator Incidents</p>
              <p className="mt-1 text-xl font-semibold tabular-nums text-slate-900">
                {detail.alert_breakdown.open_manual_incidents.length}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-600">Reported by plant personnel</p>
            </div>
          </div>

          {detail.history.length > 0 && (
            <div className="max-h-48 overflow-auto rounded-lg border border-slate-200">
              <table className="w-full text-left text-xs">
                <thead className="sticky top-0 bg-slate-50 text-[11px] text-slate-600">
                  <tr>
                    <th className="px-2.5 py-1.5">Saved At</th>
                    <th className="px-2.5 py-1.5">Class</th>
                    <th className="px-2.5 py-1.5 text-right">Critical</th>
                    <th className="px-2.5 py-1.5 text-right">Suspect</th>
                    <th className="px-2.5 py-1.5">Status / Suppression</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {detail.history.slice(0, 10).map((item) => (
                    <tr key={item.prediction_id}>
                      <td className="px-2.5 py-1.5 font-mono text-[11px] tabular-nums text-slate-600">
                        {item.created_at ? new Date(item.created_at).toLocaleTimeString() : '—'}
                      </td>
                      <td className="px-2.5 py-1.5 font-medium text-slate-900">{item.predicted_class}</td>
                      <td className="px-2.5 py-1.5 text-right font-mono tabular-nums">
                        {item.probability_critical !== null ? `${(item.probability_critical * 100).toFixed(1)}%` : '—'}
                      </td>
                      <td className="px-2.5 py-1.5 text-right font-mono tabular-nums">
                        {item.probability_suspect !== null ? `${(item.probability_suspect * 100).toFixed(1)}%` : '—'}
                      </td>
                      <td className="px-2.5 py-1.5 text-[11px] text-slate-600">
                        {item.alert_triggered ? 'ML incident triggered' : item.alert_suppressed_reason || item.inference_status}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
