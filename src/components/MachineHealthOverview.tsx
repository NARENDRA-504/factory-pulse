import React, { useEffect, useMemo, useState } from 'react';
import { Activity, AlertTriangle, CheckCircle2, Clock3, ShieldAlert } from 'lucide-react';
import { apiClient } from '../services/apiClient';
import { MLHealthOverviewResponse, MLMachineOverviewRow, UserProfile } from '../types';

interface MachineHealthOverviewProps {
  user: UserProfile;
  selectedMachineId?: string;
  onSelectMachineId?: (machineId: string) => void;
}

const STATUS_STYLE: Record<string, { badge: string; dot: string; label: string }> = {
  Normal: { badge: 'border-emerald-200 bg-emerald-50 text-emerald-900', dot: 'bg-emerald-600', label: 'Normal' },
  Suspect: { badge: 'border-amber-200 bg-amber-50 text-amber-900', dot: 'bg-amber-500', label: 'Suspect' },
  Critical: { badge: 'border-rose-200 bg-rose-50 text-rose-900', dot: 'bg-rose-600', label: 'Critical' },
  insufficient_data: { badge: 'border-slate-200 bg-slate-100 text-slate-700', dot: 'bg-slate-400', label: 'Insufficient Data' },
  not_applicable: { badge: 'border-slate-200 bg-slate-100 text-slate-700', dot: 'bg-slate-400', label: 'Not Applicable' },
  pending: { badge: 'border-slate-200 bg-slate-50 text-slate-600', dot: 'bg-slate-300', label: 'Pending Evaluation' },
};

const getStyle = (cls: string) => STATUS_STYLE[cls] || STATUS_STYLE.insufficient_data;

const fmtScore = (val: number | null) => (val === null || val === undefined ? '—' : `${(val * 100).toFixed(1)}%`);

export const MachineHealthOverview: React.FC<MachineHealthOverviewProps> = ({
  user,
  selectedMachineId,
  onSelectMachineId,
}) => {
  const [data, setData] = useState<MLHealthOverviewResponse | null>(null);
  const [error, setError] = useState('');
  const [filterStatus, setFilterStatus] = useState<string>('ALL');
  const [search, setSearch] = useState('');

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const load = async () => {
      try {
        const res = await apiClient.getMLHealthOverview();
        if (active) {
          setData(res);
          setError('');
        }
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : 'ML health overview unavailable');
      } finally {
        if (active) timer = window.setTimeout(load, 10000);
      }
    };
    void load();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [user.id, user.role]);

  const filteredMachines = useMemo(() => {
    if (!data) return [];
    const q = search.trim().toLowerCase();
    return data.machines.filter((m) => {
      if (filterStatus !== 'ALL') {
        if (filterStatus === 'Insufficient') {
          if (!['insufficient_data', 'not_applicable', 'pending'].includes(m.predicted_class)) return false;
        } else if (m.predicted_class !== filterStatus) {
          return false;
        }
      }
      if (!q) return true;
      return (
        m.machine_code.toLowerCase().includes(q) ||
        m.machine_id.toLowerCase().includes(q) ||
        (m.display_name || '').toLowerCase().includes(q)
      );
    });
  }, [data, filterStatus, search]);

  return (
    <section aria-label="ML machine health overview" className="rounded-xl border border-slate-200 bg-white p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-teal-800">
            Predictive maintenance · {data?.model?.name || 'Balanced Random Forest'} v{data?.model?.version ?? 2}
          </p>
          <h2 className="mt-1 text-base font-semibold text-slate-900">ML Machine Health Overview</h2>
          <p className="mt-1 text-xs text-slate-600">
            Continuous 7-sensor failure-horizon classification across your authorized machines. Scores are uncalibrated and separate from physical threshold alerts.
          </p>
        </div>
        <div className="flex flex-col items-end gap-1 text-right text-xs">
          <span
            className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 font-medium ${
              data?.policy_summary?.alerts_enabled
                ? 'border-rose-200 bg-rose-50 text-rose-900'
                : 'border-slate-200 bg-slate-50 text-slate-700'
            }`}
          >
            <span className={`h-2 w-2 rounded-full ${data?.policy_summary?.alerts_enabled ? 'bg-rose-600' : 'bg-slate-400'}`} />
            {data?.policy_summary?.alerts_enabled ? 'ML Alerts Active (Gated)' : 'ML Alerts Disabled · Advisory Only'}
          </span>
          <span className="text-[11px] text-slate-500 tabular-nums">
            Last ML cycle: {data?.last_ml_cycle_at ? new Date(data.last_ml_cycle_at).toLocaleTimeString() : 'Awaiting worker cycle'}
          </span>
        </div>
      </div>

      {error && (
        <p role="alert" className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          {error}
        </p>
      )}

      {data && (
        <>
          <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-5">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-600">
                <span>Monitored</span>
                <Activity className="h-3.5 w-3.5 text-slate-600" />
              </div>
              <p className="mt-1.5 text-2xl font-semibold tabular-nums text-slate-900">{data.total_monitored}</p>
              <p className="mt-0.5 text-[11px] text-slate-500">Authorized scope</p>
            </div>

            <button
              type="button"
              onClick={() => setFilterStatus(filterStatus === 'Normal' ? 'ALL' : 'Normal')}
              className={`rounded-lg border p-3 text-left transition ${
                filterStatus === 'Normal' ? 'border-emerald-400 bg-emerald-50/70' : 'border-emerald-200 bg-emerald-50/40 hover:bg-emerald-50'
              }`}
            >
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-emerald-900">
                <span>Normal</span>
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-700" />
              </div>
              <p className="mt-1.5 text-2xl font-semibold tabular-nums text-emerald-950">{data.counts.Normal}</p>
              <p className="mt-0.5 text-[11px] text-emerald-800">&gt;120 min horizon</p>
            </button>

            <button
              type="button"
              onClick={() => setFilterStatus(filterStatus === 'Suspect' ? 'ALL' : 'Suspect')}
              className={`rounded-lg border p-3 text-left transition ${
                filterStatus === 'Suspect' ? 'border-amber-400 bg-amber-50' : 'border-amber-200 bg-amber-50/40 hover:bg-amber-50'
              }`}
            >
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-amber-900">
                <span>Suspect</span>
                <AlertTriangle className="h-3.5 w-3.5 text-amber-700" />
              </div>
              <p className="mt-1.5 text-2xl font-semibold tabular-nums text-amber-950">{data.counts.Suspect}</p>
              <p className="mt-0.5 text-[11px] text-amber-800">30–120 min window</p>
            </button>

            <button
              type="button"
              onClick={() => setFilterStatus(filterStatus === 'Critical' ? 'ALL' : 'Critical')}
              className={`rounded-lg border p-3 text-left transition ${
                filterStatus === 'Critical' ? 'border-rose-400 bg-rose-50' : 'border-rose-200 bg-rose-50/40 hover:bg-rose-50'
              }`}
            >
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-rose-900">
                <span>Critical</span>
                <ShieldAlert className="h-3.5 w-3.5 text-rose-700" />
              </div>
              <p className="mt-1.5 text-2xl font-semibold tabular-nums text-rose-950">{data.counts.Critical}</p>
              <p className="mt-0.5 text-[11px] text-rose-800">&lt;30 min horizon</p>
            </button>

            <button
              type="button"
              onClick={() => setFilterStatus(filterStatus === 'Insufficient' ? 'ALL' : 'Insufficient')}
              className={`col-span-2 rounded-lg border p-3 text-left transition sm:col-span-1 ${
                filterStatus === 'Insufficient' ? 'border-slate-400 bg-slate-100' : 'border-slate-200 bg-slate-50 hover:bg-slate-100'
              }`}
            >
              <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-700">
                <span>Insufficient / N/A</span>
                <Clock3 className="h-3.5 w-3.5 text-slate-600" />
              </div>
              <p className="mt-1.5 text-2xl font-semibold tabular-nums text-slate-900">
                {data.counts.insufficient_data + data.counts.not_applicable + data.counts.pending}
              </p>
              <p className="mt-0.5 text-[11px] text-slate-600">Stopped, pending, or noisy</p>
            </button>
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter machines by ID or code…"
              aria-label="Filter ML health machines"
              className="w-full max-w-xs rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs text-slate-800"
            />
            {filterStatus !== 'ALL' && (
              <button
                type="button"
                onClick={() => setFilterStatus('ALL')}
                className="text-xs font-medium text-teal-800 hover:underline"
              >
                Show all ({data.total_monitored})
              </button>
            )}
          </div>

          <div className="mt-3 max-h-64 overflow-x-auto overflow-y-auto rounded-lg border border-slate-200">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-slate-50 text-[11px] font-semibold uppercase tracking-wide text-slate-600">
                <tr>
                  <th className="px-3 py-2">Machine</th>
                  <th className="px-3 py-2">Predicted Class</th>
                  <th className="px-3 py-2 text-right">Critical Score</th>
                  <th className="px-3 py-2 text-right">Suspect Score</th>
                  <th className="px-3 py-2 text-right">Normal Score</th>
                  <th className="px-3 py-2">Freshness & Mode</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredMachines.map((row: MLMachineOverviewRow) => {
                  const st = getStyle(row.predicted_class);
                  const isSelected = selectedMachineId === row.machine_id;
                  return (
                    <tr
                      key={row.machine_id}
                      onClick={() => onSelectMachineId?.(row.machine_id)}
                      className={`${onSelectMachineId ? 'cursor-pointer hover:bg-slate-50' : ''} ${isSelected ? 'bg-teal-50/50' : ''}`}
                    >
                      <td className="px-3 py-2 font-medium text-slate-900">
                        {row.machine_code}
                        <span className="block text-[10px] font-normal text-slate-500">{row.machine_id} · {row.production_line || 'Unassigned'}</span>
                      </td>
                      <td className="px-3 py-2">
                        <span className={`inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] font-semibold ${st.badge}`}>
                          <span className={`h-1.5 w-1.5 rounded-full ${st.dot}`} />
                          {st.label}
                        </span>
                        {!!row.outside_training_range?.length && (
                          <span className="mt-1 block text-[10px] text-amber-800">
                            Out of range: {row.outside_training_range.join(', ')}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right font-mono tabular-nums text-slate-800">{fmtScore(row.probability_critical)}</td>
                      <td className="px-3 py-2 text-right font-mono tabular-nums text-slate-700">{fmtScore(row.probability_suspect)}</td>
                      <td className="px-3 py-2 text-right font-mono tabular-nums text-slate-700">{fmtScore(row.probability_normal)}</td>
                      <td className="px-3 py-2 text-[11px] text-slate-600">
                        {row.predicted_at ? (
                          <>
                            <span className="tabular-nums">{new Date(row.predicted_at).toLocaleTimeString()}</span>
                            {row.is_stale && (
                              <span className="ml-1.5 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-900">
                                Stale ({row.prediction_age_seconds ?? '?'}s)
                              </span>
                            )}
                            <span className="block text-[10px] text-slate-500">
                              {row.alert_triggered ? 'ML alert open' : row.advisory_only ? 'Advisory' : 'Monitored'}
                            </span>
                          </>
                        ) : (
                          <span className="text-slate-400">No prediction saved yet</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
                {!filteredMachines.length && (
                  <tr>
                    <td colSpan={6} className="px-3 py-6 text-center text-xs text-slate-500">
                      No authorized machines match the current filter.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <p className="mt-2.5 text-[11px] text-slate-500">{data.notice}</p>
        </>
      )}
    </section>
  );
};
