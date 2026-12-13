import React, { useEffect, useState } from 'react';
import { apiClient } from '../services/apiClient';
import { MLAdminStatusResponse } from '../types';

export const AdminMLGovernance: React.FC = () => {
  const [status, setStatus] = useState<MLAdminStatusResponse | null>(null);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const data = await apiClient.getAdminMLStatus();
      setStatus(data);
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'ML governance status unavailable');
    }
  };

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => void load(), 10000);
    return () => window.clearInterval(timer);
  }, []);

  const handleScanNow = async () => {
    setBusy(true);
    setFeedback('');
    try {
      await apiClient.triggerAdminMLScan();
      await load();
      setFeedback('Completed synchronous ML evaluation cycle across active machines.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not trigger ML scan');
    } finally {
      setBusy(false);
    }
  };

  const updatePolicy = async (patch: Record<string, any>) => {
    if (!status) return;
    setBusy(true);
    setFeedback('');
    setError('');
    try {
      await apiClient.updateAdminMLPolicy({ ...status.policy, ...patch });
      await load();
      setFeedback('ML monitoring policy updated and audited.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Policy update rejected');
    } finally {
      setBusy(false);
    }
  };

  if (!status && !error) {
    return (
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <p className="text-sm text-slate-600">Loading ML monitoring & MLOps governance state…</p>
      </section>
    );
  }

  return (
    <section aria-label="ML governance and MLOps telemetry" className="space-y-4 rounded-xl border border-slate-200 bg-white p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-teal-800">
            Admin ML Governance & MLOps Observability
          </p>
          <h2 className="mt-1 text-lg font-semibold text-slate-900">
            Background ML Worker, Release Gates & Feature Drift
          </h2>
          <p className="mt-1 text-xs text-slate-600">
            Monitor inference health, failure logs, validation gates, and distribution drift. Automatic ML incident creation stays blocked unless all release gates pass.
          </p>
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={handleScanNow}
          className="rounded-lg border border-teal-300 bg-teal-50 px-3 py-2 text-xs font-semibold text-teal-900 disabled:opacity-40"
        >
          {busy ? 'Running…' : 'Run ML Cycle Now'}
        </button>
      </div>

      {error && (
        <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900">
          {error}
        </p>
      )}
      {feedback && (
        <p role="status" className="rounded-lg border border-teal-200 bg-teal-50 p-3 text-xs text-teal-900">
          {feedback}
        </p>
      )}

      {status && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <span className="text-[11px] font-semibold uppercase text-slate-500">Worker State</span>
              <p className="mt-1 text-lg font-semibold text-slate-900">{status.worker.worker_status}</p>
              <span className="text-[11px] text-slate-500 tabular-nums">
                Last cycle: {status.worker.last_cycle_at ? new Date(status.worker.last_cycle_at).toLocaleTimeString() : 'Not yet run'}
              </span>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <span className="text-[11px] font-semibold uppercase text-slate-500">Saved / Skipped</span>
              <p className="mt-1 text-lg font-semibold tabular-nums text-slate-900">
                {status.worker.predictions_saved} saved · {status.worker.skipped_unchanged} skipped
              </p>
              <span className="text-[11px] text-slate-500 tabular-nums">
                Last evaluated: {status.worker.machines_evaluated} / {status.worker.machines_in_scope} active
              </span>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <span className="text-[11px] font-semibold uppercase text-slate-500">Model & Checksum</span>
              <p className="mt-1 truncate text-sm font-semibold text-slate-900">
                {status.model?.model || 'Unavailable'} v{status.model?.version ?? '—'}
              </p>
              <span className="block truncate font-mono text-[10px] text-slate-500">
                {status.model?.artifact_source}: {status.model?.model_sha256?.slice(0, 16) || '—'}
              </span>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <span className="text-[11px] font-semibold uppercase text-slate-500">Inference Failures</span>
              <p className={`mt-1 text-lg font-semibold tabular-nums ${status.worker.error_count ? 'text-rose-800' : 'text-emerald-800'}`}>
                {status.worker.error_count} errors
              </p>
              <span className="block truncate text-[11px] text-slate-500">
                {status.worker.last_error || 'No worker failures logged'}
              </span>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-lg border border-slate-200 p-4">
              <h3 className="text-sm font-semibold text-slate-900">ML Policy Controls</h3>
              <div className="mt-3 space-y-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <strong className="text-slate-800">Background ML Monitoring</strong>
                    <p className="text-slate-500">Continuously evaluate active machines in advisory mode.</p>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => updatePolicy({ monitoring_enabled: !status.policy.monitoring_enabled })}
                    className={`rounded-lg border px-3 py-1.5 font-semibold ${
                      status.policy.monitoring_enabled
                        ? 'border-emerald-300 bg-emerald-50 text-emerald-900'
                        : 'border-slate-300 bg-slate-100 text-slate-700'
                    }`}
                  >
                    {status.policy.monitoring_enabled ? 'Enabled' : 'Paused'}
                  </button>
                </div>

                <div className="flex items-center justify-between gap-2 border-t border-slate-100 pt-3">
                  <div>
                    <strong className="text-slate-800">Automatic ML Incident Alerts</strong>
                    <p className="text-slate-500">
                      Requires all release gates to pass. Separate from threshold alerts.
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => updatePolicy({ alerts_enabled: !status.policy.alerts_enabled })}
                    className={`rounded-lg border px-3 py-1.5 font-semibold ${
                      status.alerts_effectively_active
                        ? 'border-rose-300 bg-rose-50 text-rose-900'
                        : 'border-slate-300 bg-slate-100 text-slate-700'
                    }`}
                  >
                    {status.alerts_effectively_active ? 'Enabled' : status.release_gates_passed ? 'Disabled (Ready)' : 'Locked (Gates Unmet)'}
                  </button>
                </div>

                <div className="grid grid-cols-3 gap-2 border-t border-slate-100 pt-3 tabular-nums text-slate-600">
                  <div>Interval: <strong className="text-slate-900">{status.policy.poll_interval_seconds}s</strong></div>
                  <div>Sustained Critical: <strong className="text-slate-900">{status.policy.min_consecutive_critical}x</strong></div>
                  <div>Cooldown: <strong className="text-slate-900">{status.policy.cooldown_seconds}s</strong></div>
                  <div>Critical Cutoff: <strong className="text-slate-900">{(status.policy.critical_score_threshold * 100).toFixed(0)}%</strong></div>
                  <div>Hysteresis Exit: <strong className="text-slate-900">{(status.policy.hysteresis_exit_threshold * 100).toFixed(0)}%</strong></div>
                  <div>Recovery Samples: <strong className="text-slate-900">{status.policy.recovery_consecutive_normal}x</strong></div>
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-200 p-4">
              <h3 className="text-sm font-semibold text-slate-900">
                Release Gate Status · {status.release_gates_passed ? 'Passed' : 'Blocked'}
              </h3>
              <ul className="mt-3 space-y-2 text-xs">
                {status.release_gates.map((g) => (
                  <li key={g.key} className="flex items-center justify-between rounded border border-slate-100 bg-slate-50 px-3 py-2">
                    <span className="text-slate-700">{g.label}</span>
                    <span className={`font-semibold ${g.passed ? 'text-emerald-800' : 'text-amber-800'}`}>
                      {g.passed ? 'Passed' : 'Not Met'}
                    </span>
                  </li>
                ))}
              </ul>
              {status.worker.persistence_warning && (
                <p className="mt-2 text-xs text-amber-800">DB Persistence Notice: {status.worker.persistence_warning}</p>
              )}
            </div>
          </div>

          {status.mlops?.evaluation?.available && (
            <div className="rounded-lg border border-slate-200 p-4">
              <h3 className="text-sm font-semibold text-slate-900">
                MLOps Holdout Evaluation & Live Feature Drift
              </h3>
              <p className="mt-1 text-xs text-slate-600 tabular-nums">
                Macro F1: {(status.mlops.evaluation.macro_f1 * 100).toFixed(1)}% · Accuracy: {(status.mlops.evaluation.accuracy * 100).toFixed(1)}% · Samples: {status.mlops.evaluation.total_samples?.toLocaleString()}
              </p>

              {status.mlops.drift?.status === 'insufficient_live_samples' ? (
                <p className="mt-3 rounded bg-slate-50 p-3 text-xs text-slate-600">
                  {status.mlops.drift.notice} (Currently {status.mlops.drift.live_samples_evaluated} / {status.mlops.drift.minimum_required} snapshots.)
                </p>
              ) : status.mlops.drift?.features?.length > 0 ? (
                <div className="mt-3 overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-slate-50 text-[11px] text-slate-600">
                      <tr>
                        <th className="p-2">Sensor</th>
                        <th className="p-2 text-right">Live Mean ± Std</th>
                        <th className="p-2 text-right">Live Min / Max</th>
                        <th className="p-2 text-right">Training Range</th>
                        <th className="p-2 text-right">Out of Range %</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 tabular-nums">
                      {status.mlops.drift.features.map((f: any) => (
                        <tr key={f.feature_key}>
                          <td className="p-2 font-medium text-slate-800">{f.sensor_name} ({f.unit})</td>
                          <td className="p-2 text-right font-mono">{f.live_mean} ± {f.live_std}</td>
                          <td className="p-2 text-right font-mono">{f.live_min} / {f.live_max}</td>
                          <td className="p-2 text-right font-mono">{f.training_min} – {f.training_max}</td>
                          <td className={`p-2 text-right font-mono ${f.outside_training_range_rate >= 0.15 ? 'font-semibold text-amber-800' : 'text-slate-600'}`}>
                            {(f.outside_training_range_rate * 100).toFixed(1)}%
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>
          )}

          {status.worker.recent_errors.length > 0 && (
            <div className="rounded-lg border border-rose-200 bg-rose-50/40 p-3">
              <h3 className="text-xs font-semibold text-rose-900">Recent Worker Failures</h3>
              <ul className="mt-2 space-y-1 text-[11px] font-mono text-rose-800">
                {status.worker.recent_errors.map((errItem, idx) => (
                  <li key={idx}>{errItem.at} · {errItem.error}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
};
