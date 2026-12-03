import test from 'node:test';
import assert from 'node:assert/strict';
import { retryDelay, telemetryFreshness, startReadPolling } from '../src/utils/telemetryConnection.ts';
test('snapshot, live, stale and invalid timestamps remain distinct', () => {
 const now = Date.UTC(2026,10,28), stamp = delta => new Date(now + delta).toISOString();
 assert.equal(telemetryFreshness(undefined, now, false), 'WAITING FOR READINGS');
 assert.equal(telemetryFreshness(stamp(0), now, false), 'RECENT · CHECKING STREAM');
 assert.equal(telemetryFreshness(stamp(0), now, true), 'LIVE · MYSQL');
 assert.equal(telemetryFreshness(stamp(-31000), now, true), 'STALE · SAVED READINGS');
 assert.equal(telemetryFreshness(stamp(10000), now, true), 'TIMESTAMP UNVERIFIED');
 assert.equal(telemetryFreshness('bad', now, true), 'TIMESTAMP UNVERIFIED');
});
test('retry backoff is bounded', () => {
 assert.deepEqual([0,1,2,3,4,20].map(n => retryDelay(n)), [1000,2000,4000,8000,15000,15000]);
});
test('read polling recovers, never overlaps and stops', async () => {
 let count=0, active=0, maxActive=0;
 const stop=startReadPolling(async () => {
  count++; active++; maxActive=Math.max(maxActive,active);
  await new Promise(r => setTimeout(r,5)); active--;
  if(count===1) throw new Error('restart');
 },5);
 await new Promise(r => setTimeout(r,150)); stop(); const stopped=count;
 await new Promise(r => setTimeout(r,30));
 assert.ok(count>=2); assert.equal(count,stopped); assert.equal(maxActive,1);
});
