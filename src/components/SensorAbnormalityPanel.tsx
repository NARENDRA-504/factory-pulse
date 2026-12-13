import React, { useEffect, useMemo, useState } from 'react';
import { Activity, AlertTriangle, Cpu, Layers, ShieldAlert } from 'lucide-react';
import { apiClient } from '../services/apiClient';
import {
  FleetAbnormalityOverviewResponse,
  MachineAbnormalityResponse,
  SensorAbnormalityFinding,
  UserProfile,
} from '../types';

interface SensorAbnormalityPanelProps {
  user: UserProfile;
  machineId?: string;
  onSelectMachineId?: (machineId: string) => void;
}

const SOURCE_STYLE: Record<string, string> = {
  'Threshold Rule': 'border-amber-300 bg-amber-50 text-amber-900',
  'ML Prediction': 'border-rose-300 bg-rose-50 text-rose-900',
  'Sensor Anomaly Analytics': 'border-cyan-300 bg-cyan-50 text-cyan-900',
};

const ML_BADGE: Record<string, string> = {
  Normal: 'bg-emerald-50 text-emerald-800 border-emerald-200',
  Suspect: 'bg-amber-50 text-amber-800 border-amber-200',
  Critical: 'bg-rose-50 text-rose-800 border-rose-200',
};

export const SensorAbnormalityPanel: React.FC<SensorAbnormalityPanelProps> = ({
  user,
  machineId,
  onSelectMachineId,
}) => {
  const canFleet = user.role !== 'Operator';
  const [scope, setScope] = useState<'machine' | 'fleet'>(machineId ? 'machine' : 'fleet');
  const [sourceFilter, setSourceFilter] = useState<string>('ALL');
  const [machineData, setMachineData] = useState<MachineAbnormalityResponse | null>(null);
  const [fleetData, setFleetData] = useState<FleetAbnormalityOverviewResponse | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!canFleet && scope === 'fleet') {
      setScope('machine');
    }
  }, [canFleet, scope]);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const load = async () => {
      try {
        if (scope === 'machine' && machineId) {
          const res = await apiClient.getMachineAbnormalities(machineId);
          if (active) {
            setMachineData(res);
            setError('');
          }
        } else if (canFleet) {
          const res = await apiClient.getFleetAbnormalities();
          if (active) {
            setFleetData(res);
            setError('');
          }
        }
      } catch (e) {
        if (active) {
          setError(e instanceof Error ? e.message : 'Sensor abnormality analytics unavailable');
        }
      } finally {
        if (active) timer = window.setTimeout(load, 8000);
      }
    };
    if ((scope === 'machine' && machineId) || canFleet) {
      void load();
    }
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [scope, machineId, canFleet, user.id, user.role]);

  const activeCounts = scope === 'machine' ? machineData?.counts : fleetData?.counts;
  const rawFindings: SensorAbnormalityFinding[] = useMemo(() => {
    const base = scope === 'machine' ? machineData?.unified_findings || [] : fleetData?.unified_findings || [];
    if (sourceFilter === 'ALL') return base;
    return base.filter((item) => item.detection_source === sourceFilter);
  }, [scope, machineData, fleetData, sourceFilter]);

  const channelEntries = useMemo(() => {
    if (scope !== 'machine' || !machineData?.channel_states) return [];
    return Object.values(machineData.channel_states);
  }, [scope, machineData]);

  return (
    <section
      aria-label="Intelligent sensor abnormality detection"
      className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-cyan-800">
            Three-Layer Abnormality & Multi-Sensor Pattern Analytics
          </p>
          <h2 className="mt-1 text-base font-semibold text-slate-900">
            Sensor Limits, Multi-Sensor Combinations & ML Health Separation
          </h2>
          <p className="mt-1 text-xs text-slate-600">
            Monitors all 7 telemetry channels while keeping Threshold Rules, Balanced Random Forest v2 ML Predictions, and Sensor Anomaly Analytics strictly distinct.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {canFleet && (
            <div className="inline-flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
              <button
                type="button"
                disabled={!machineId}
                onClick={() => setScope('machine')}
                className={`rounded px-2.5 py-1 font-medium disabled:opacity-40 ${
                  scope === 'machine' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                Selected Machine
              </button>
              <button
                type="button"
                onClick={() => setScope('fleet')}
                className={`rounded px-2.5 py-1 font-medium ${
                  scope === 'fleet' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                Authorized Fleet
              </button>
            </div>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="mt-3 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
          {error}
        </p>
      )}

      {activeCounts && (
        <div className="mt-4 grid grid-cols-2 gap-2.5 lg:grid-cols-4">
          <button
            type="button"
            onClick={() => setSourceFilter(sourceFilter === 'Threshold Rule' ? 'ALL' : 'Threshold Rule')}
            className={`rounded-lg border p-3 text-left transition ${
              sourceFilter === 'Threshold Rule'
                ? 'border-amber-400 bg-amber-50'
                : 'border-amber-200 bg-amber-50/40 hover:bg-amber-50'
            }`}
          >
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-amber-900">
              <span>Threshold Rule</span>
              <AlertTriangle className="h-3.5 w-3.5 text-amber-700" />
            </div>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-amber-950">
              {activeCounts.threshold_violations}
            </p>
            <p className="mt-0.5 text-[11px] text-amber-800">Validated operating-limit breaches</p>
          </button>

          <button
            type="button"
            onClick={() =>
              setSourceFilter(sourceFilter === 'Sensor Anomaly Analytics' ? 'ALL' : 'Sensor Anomaly Analytics')
            }
            className={`rounded-lg border p-3 text-left transition ${
              sourceFilter === 'Sensor Anomaly Analytics'
                ? 'border-cyan-400 bg-cyan-50'
                : 'border-cyan-200 bg-cyan-50/40 hover:bg-cyan-50'
            }`}
          >
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-cyan-900">
              <span>Sensor Anomaly Analytics</span>
              <Layers className="h-3.5 w-3.5 text-cyan-700" />
            </div>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-cyan-950">
              {activeCounts.sensor_anomaly_patterns}
            </p>
            <p className="mt-0.5 text-[11px] text-cyan-800">Multi-sensor combinations & trends</p>
          </button>

          <button
            type="button"
            onClick={() => setSourceFilter(sourceFilter === 'ML Prediction' ? 'ALL' : 'ML Prediction')}
            className={`rounded-lg border p-3 text-left transition ${
              sourceFilter === 'ML Prediction'
                ? 'border-rose-400 bg-rose-50'
                : 'border-rose-200 bg-rose-50/40 hover:bg-rose-50'
            }`}
          >
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-rose-900">
              <span>ML Prediction</span>
              <ShieldAlert className="h-3.5 w-3.5 text-rose-700" />
            </div>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-rose-950">
              {activeCounts.ml_elevated}
            </p>
            <p className="mt-0.5 text-[11px] text-rose-800">Suspect / Critical RF v2 horizon</p>
          </button>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-700">
              <span>Quality / Stale Flags</span>
              <Activity className="h-3.5 w-3.5 text-slate-600" />
            </div>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-slate-900">
              {activeCounts.quality_issues}
            </p>
            <p className="mt-0.5 text-[11px] text-slate-600">Noisy, stale, missing, or unit-mismatch</p>
          </div>
        </div>
      )}

      {scope === 'machine' && channelEntries.length > 0 && (
        <div className="mt-4">
          <div className="mb-2 flex items-center gap-2">
            <Cpu className="h-3.5 w-3.5 text-slate-600" />
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
              Seven Monitored Channels · {machineData?.machine_code}
            </h3>
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
            {channelEntries.map((ch) => {
              const isViolation = ch.status === 'threshold_violation';
              const isUnreliable = ch.status === 'unreliable' || ch.status === 'missing';
              return (
                <div
                  key={ch.sensor_name}
                  className={`rounded-lg border p-2.5 text-xs ${
                    isViolation
                      ? 'border-amber-300 bg-amber-50'
                      : isUnreliable
                      ? 'border-slate-300 bg-slate-100'
                      : 'border-slate-200 bg-slate-50/70'
                  }`}
                >
                  <span className="block truncate text-[10px] font-semibold uppercase text-slate-600">
                    {ch.sensor_name}
                  </span>
                  <span className="mt-1 block font-mono text-sm font-semibold tabular-nums text-slate-900">
                    {ch.actual_value !== null && ch.actual_value !== undefined
                      ? `${Number(ch.actual_value).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${ch.sensor_unit}`
                      : '—'}
                  </span>
                  <span className="mt-0.5 block truncate text-[10px] text-slate-500" title={ch.validated_range}>
                    Range: {ch.validated_range}
                  </span>
                  {ch.issues && ch.issues.length > 0 && (
                    <span className="mt-0.5 block text-[10px] font-medium text-amber-800">
                      {ch.issues.join(', ').replaceAll('_', ' ')}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="mt-4 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-semibold text-slate-800">
          Active Abnormality & Inspection Queue ({rawFindings.length})
        </span>
        {sourceFilter !== 'ALL' && (
          <button
            type="button"
            onClick={() => setSourceFilter('ALL')}
            className="font-medium text-cyan-800 hover:underline"
          >
            Show all detection sources
          </button>
        )}
      </div>

      <div className="mt-2 max-h-80 overflow-x-auto overflow-y-auto rounded-lg border border-slate-200">
        <table className="w-full min-w-[920px] text-left text-xs">
          <thead className="sticky top-0 bg-slate-50 text-[11px] font-semibold uppercase tracking-wide text-slate-600">
            <tr>
              <th className="px-3 py-2">Machine ID</th>
              <th className="px-3 py-2">Sensor Name</th>
              <th className="px-3 py-2">Actual Reading</th>
              <th className="px-3 py-2">Validated Range</th>
              <th className="px-3 py-2">Detection Source</th>
              <th className="px-3 py-2">ML Prediction</th>
              <th className="px-3 py-2">Abnormality Description</th>
              <th className="px-3 py-2">Recommended Inspection</th>
              <th className="px-3 py-2">Timestamp</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {rawFindings.map((item, idx) => {
              const badgeCls = SOURCE_STYLE[item.detection_source] || 'border-slate-200 bg-slate-50 text-slate-800';
              const mlCls = ML_BADGE[item.ml_prediction || ''] || 'border-slate-200 bg-slate-100 text-slate-700';
              return (
                <tr
                  key={`${item.machine_id}:${item.sensor_name}:${item.detection_mechanism}:${idx}`}
                  onClick={() => onSelectMachineId?.(item.machine_id)}
                  className={onSelectMachineId ? 'cursor-pointer hover:bg-slate-50' : ''}
                >
                  <td className="px-3 py-2.5 font-medium text-slate-900">
                    {item.machine_id}
                    <span className="block text-[10px] font-normal text-slate-500">{item.machine_code}</span>
                  </td>
                  <td className="px-3 py-2.5 font-medium text-slate-800">{item.sensor_name}</td>
                  <td className="px-3 py-2.5 font-mono text-[11px] tabular-nums text-slate-900">
                    {item.actual_reading}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[11px] tabular-nums text-slate-600">
                    {item.validated_range}
                  </td>
                  <td className="px-3 py-2.5">
                    <span className={`inline-block whitespace-nowrap rounded border px-2 py-0.5 text-[10px] font-semibold ${badgeCls}`}>
                      {item.detection_source}
                    </span>
                  </td>
                  <td className="px-3 py-2.5">
                    <span className={`inline-block whitespace-nowrap rounded border px-2 py-0.5 text-[10px] font-semibold ${mlCls}`}>
                      {item.ml_prediction || 'unavailable'}
                    </span>
                  </td>
                  <td className="max-w-xs px-3 py-2.5 text-slate-700 leading-relaxed">
                    {item.abnormality_description}
                  </td>
                  <td className="max-w-xs px-3 py-2.5 text-slate-700 leading-relaxed">
                    {item.recommended_inspection}
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[11px] tabular-nums text-slate-500">
                    {item.timestamp ? new Date(item.timestamp).toLocaleTimeString() : '—'}
                  </td>
                </tr>
              );
            })}
            {!rawFindings.length && (
              <tr>
                <td colSpan={9} className="px-3 py-6 text-center text-xs text-slate-500">
                  No active operating-limit violations, multi-sensor abnormal patterns, or elevated ML warnings in this selection.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <p className="mt-2.5 text-[11px] text-slate-500">
        {scope === 'machine'
          ? machineData?.notice
          : fleetData?.notice ||
            'Threshold Rules, ML Predictions, and Sensor Anomaly Analytics remain separate. Patterns indicate potential abnormalities requiring inspection, never physical failure proof.'}
      </p>
    </section>
  );
};
