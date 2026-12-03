/** Read-only polling: serialized calls, bounded backoff, no replay of mutations. */
export function retryDelay(failures: number, normalMs = 1000): number {
  return Math.min(15000, normalMs * 2 ** Math.min(Math.max(failures, 0), 4));
}

export function telemetryFreshness(timestamp: string | undefined, now: number, advancing: boolean): string {
  if (!timestamp) return 'WAITING FOR READINGS';
  const age = now - Date.parse(timestamp);
  if (!Number.isFinite(age) || age < -5000) return 'TIMESTAMP UNVERIFIED';
  if (age > 30000) return 'STALE · SAVED READINGS';
  return advancing ? 'LIVE · MYSQL' : 'RECENT · CHECKING STREAM';
}

export function startReadPolling(read: () => Promise<void>, normalMs = 1000): () => void {
  let stopped = false;
  let failures = 0;
  let timer: ReturnType<typeof setTimeout>;
  const poll = async () => {
    try { await read(); failures = 0; }
    catch { failures += 1; }
    if (!stopped) timer = setTimeout(poll, retryDelay(failures, normalMs));
  };
  void poll();
  return () => { stopped = true; clearTimeout(timer); };
}
