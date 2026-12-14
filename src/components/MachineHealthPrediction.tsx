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
  const points = useMemo(() => history.filter((item) => item.inference_status === 'shadow_only' && item.probability_critical !== null).slice(0, 30).reverse(), [history]);
  if (points.length < 2) return <p className="rounded-lg border border-dashed border-slate-200 bg-slate-50 p-3 text-xs text-slate-500">Prediction trend requires at least 2 scored cycles in saved history.</p>;
  const width = 640, height = 140, left = 36, right = 14, top = 12, bottom = 22;
  const x = (i: number) => left + (i / Math.max(1, points.length - 1)) * (width - left - right);
  const y = (v: number) => top + (1 - Math.max(0, Math.min(1, v))) * (height - top - bottom);
  const path = (get: (item: MLPredictionHistoryItem) => number | null) => points.map((item, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(Number(get(item) ?? 0)).toFixed(1)}`).join(' ');
  return <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-3"><p className="text-xs font-semibold text-slate-800">ML Score History (Last {points.length} Cycles)</p><svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="ML prediction score history chart" className="h-36 w-full">{[0, 0.5, 1].map((tick) => <g key={tick}><line x1={left} x2={width - right} y1={y(tick)} y2={y(tick)} stroke="#e2e8f0" strokeDasharray={tick ? '4 4' : '0'} /><text x={left - 6} y={y(tick) + 3} textAnchor="end" fontSize="9" fill="#64748b">{Math.round(tick * 100)}%</text></g>)}<path d={path((p) => p.probability_normal)} fill="none" stroke="#059669" strokeWidth="1.8" /><path d={path((p) => p.probability_suspect)} fill="none" stroke="#d97706" strokeWidth="1.8" /><path d={path((p) => p.probability_critical)} fill="none" stroke="#e11d48" strokeWidth="2.2" /></svg></div>;
}

export function MachineHealthPrediction({ machineId }: { machineId: string }) {
  const [live, setLive] = useState<{ owner: string; data: any; error: string }>({ owner: '', data: null, error: '' });
  const [saved, setSaved] = useState<{ owner: string; data: MLMachinePredictionDetail | null; error: string }>({ owner: '', data: null, error: '' });
  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    setLive({ owner: machineId, data: null, error: '' });
    setSaved({ owner: machineId, data: null, error: '' });
    const load = async () => {
      try {
        const [liveResult, savedResult] = await Promise.allSettled([
          apiClient.operationRequest('intelligence/health-model/' + encodeURIComponent(machineId)),
          apiClient.getMachineMLPredictions(machineId, 30),
        ]);
        if (!active) return;
        setLive(liveResult.status === 'fulfilled'
          ? { owner: machineId, data: liveResult.value, error: '' }
          : { owner: machineId, data: null, error: liveResult.reason instanceof Error ? liveResult.reason.message : 'Model unavailable' });
        setSaved(savedResult.status === 'fulfilled'
          ? { owner: machineId, data: savedResult.value, error: '' }
          : { owner: machineId, data: null, error: savedResult.reason instanceof Error ? savedResult.reason.message : '' });
      } finally {
        if (active) timer = window.setTimeout(load, 10000);
      }
    };
    if (machineId) void load();
    return () => { active = false; if (timer !== undefined) window.clearTimeout(timer); };
  }, [machineId]);

  const result = live.owner === machineId ? live.data : null;
  const detail = saved.owner === machineId ? saved.data : null;
  const latest = detail?.latest_prediction || null;
  const status = result?.classification || (result?.status && result.status !== 'shadow_only' ? result.status : null) || latest?.predicted_class || 'unavailable';
  const style = CLASS_STYLE[status] || CLASS_STYLE.unavailable;
  const scores: Record<string, number> | null = result?.relative_scores || (latest && latest.probability_normal !== null ? { Normal: Number(latest.probability_normal), Suspect: Number(latest.probability_suspect), Critical: Number(latest.probability_critical) } : null);
  const missing: string[] = result?.missing_or_invalid_sensors || latest?.sensor_snapshot?.missing_or_invalid_sensors || [];
  const outside: string[] = result?.outside_training_range || latest?.sensor_snapshot?.outside_training_range || [];
  const inputs: Record<string, any> | null = result?.sensor_inputs || latest?.sensor_snapshot?.sensor_inputs || null;
  const reasons: Record<string, string> = result?.validation_reasons || latest?.sensor_snapshot?.validation_reasons || {};

  return <section aria-label="Machine health model" className="rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-[11px] font-semibold uppercase tracking-wide text-teal-800">Individual Machine ML Health · {machineId}</p><h2 className="mt-1 text-base font-semibold text-slate-900">{result?.version === 3 ? 'Simulator scenario classifier' : 'Machine health early warning'}</h2></div><div className="flex flex-wrap items-center gap-2"><span className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-xs font-semibold ${style.border} ${style.bg} ${style.text}`}><span className={`h-2 w-2 rounded-full ${style.dot}`} />{style.label}</span><span className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700">{detail?.alerts_enabled ? 'ML Alerts Enabled' : 'Advisory Mode · ML Alerts Off'}</span>{latest?.is_stale && <span className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-900">Saved prediction stale ({latest.prediction_age_seconds ?? '?'}s old)</span>}</div></div>
    <p className="mt-2 text-sm text-slate-700">{result?.classification ? `${machineId} · ${result.classification} · ${result.model || 'Local model'} v${result.version ?? 2}` : result?.status === 'insufficient_data' ? 'Waiting for fresh, aligned model sensor channels' : result?.status ? result.status.replaceAll('_', ' ') : live.error || 'Checking saved machine readings…'}</p>
    <p className="mt-1 text-xs text-slate-500">{result?.notice || 'Synthetic-data classifier for human review. Predictions are advisory and do not authorize equipment operation.'}</p>
    {(result || latest) && <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-600" aria-label="Prediction monitoring"><span>Model version: {result?.version ?? latest?.model_version ?? 'unavailable'}</span><span>Live checked: {result?.checked_at ? new Date(result.checked_at).toLocaleTimeString() : '—'}</span><span>Last saved: {latest?.created_at ? new Date(latest.created_at).toLocaleTimeString() : 'None persisted yet'}</span><span>Newest input: {result?.latest_reading_at ? new Date(result.latest_reading_at).toLocaleTimeString() : latest?.telemetry_timestamp ? new Date(latest.telemetry_timestamp).toLocaleTimeString() : 'No eligible input'}</span><span>Freshness limit: {result?.max_reading_age_seconds ?? 30}s</span></div>}
    {scores && <div className="mt-4 grid gap-3 sm:grid-cols-3">{(['Normal', 'Suspect', 'Critical'] as const).map((label) => { const value = Number(scores[label] ?? 0); const color = label === 'Critical' ? 'bg-rose-600' : label === 'Suspect' ? 'bg-amber-500' : 'bg-emerald-600'; return <div key={label} className="rounded-lg border border-slate-200 bg-slate-50 p-3"><div className="flex justify-between text-xs"><span>{label}</span><span>{(value * 100).toFixed(1)}% score</span></div><div className="mt-1.5 h-2 rounded-full bg-slate-200"><div className={`h-2 rounded-full ${color}`} style={{ width: `${Math.min(100, value * 100)}%` }} /></div></div>; })}<p className="text-[11px] text-slate-500 sm:col-span-3">{result?.version === 3 ? 'Uncalibrated scores against synthetic Simulator scenario levels; these are not physical-failure probabilities.' : 'Uncalibrated classifier scores, not calibrated failure probabilities. Critical targets failure within 30 minutes; Suspect targets 30–120 minutes.'}</p></div>}
    {inputs && <div className="mt-4"><h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">Sensor Inputs Evaluated</h3><div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">{Object.entries(inputs).map(([key, info]: [string, any]) => <div key={key} className={`rounded-lg border p-2.5 text-xs ${outside.includes(key) ? 'border-amber-300 bg-amber-50' : 'border-slate-200 bg-slate-50'}`}><span className="block truncate text-[10px] font-semibold uppercase text-slate-500">{info.sensor_name}</span><span className="mt-1 block font-mono text-sm font-semibold">{Number(info.value).toLocaleString(undefined, { maximumFractionDigits: 2 })} {info.sensor_unit}</span>{outside.includes(key) && <span className="text-[10px] text-amber-800">Outside train range</span>}</div>)}</div></div>}
    {!!missing.length && <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900"><strong>Missing or invalid sensors:</strong> {missing.join(', ')}{Object.keys(reasons).length > 0 && <span className="mt-1 block">Reasons: {Object.entries(reasons).map(([key, value]) => `${key}: ${value}`).join(' · ')}</span>}</div>}
    {!!outside.length && <p className="mt-2 text-xs text-amber-800">Outside training distribution: {outside.join(', ')}. Human review required.</p>}
    {detail && <div className="mt-5 space-y-4 border-t border-slate-200 pt-4"><ScoreHistoryChart history={detail.history} /><div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4"><div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs">ML predictive alerts: {detail.alert_breakdown.open_ml_alerts.length}</div><div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs">Threshold alerts: {detail.alert_breakdown.open_threshold_alerts.length}</div><div className="rounded-lg border border-cyan-200 bg-cyan-50 p-3 text-xs">Sensor anomaly alerts: {detail.alert_breakdown.open_anomaly_analytics_alerts?.length ?? 0}</div><div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">Manual incidents: {detail.alert_breakdown.open_manual_incidents.length}</div></div>{detail.history.length > 0 && <div className="max-h-48 overflow-auto rounded-lg border border-slate-200"><table className="w-full text-left text-xs"><thead className="sticky top-0 bg-slate-50"><tr><th className="p-2">Saved At</th><th className="p-2">Class</th><th className="p-2">Critical</th><th className="p-2">Status</th></tr></thead><tbody className="divide-y divide-slate-100">{detail.history.slice(0, 10).map((item) => <tr key={item.prediction_id}><td className="p-2">{item.created_at ? new Date(item.created_at).toLocaleTimeString() : '—'}</td><td className="p-2">{item.predicted_class}</td><td className="p-2">{item.probability_critical !== null ? `${(item.probability_critical * 100).toFixed(1)}%` : '—'}</td><td className="p-2">{item.alert_triggered ? 'ML incident triggered' : item.alert_suppressed_reason || item.inference_status}</td></tr>)}</tbody></table></div>}</div>}
  </section>;
}
}
