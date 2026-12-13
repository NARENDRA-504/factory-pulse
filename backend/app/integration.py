from contextlib import nullcontext
"""Opt-in durable delivery using FactoryPulse's one-row-per-sensor contract.

The adapter forwards the existing TelemetryRecord shape unchanged. Local SQLite
storage and the durable delivery outbox remain independent of receiver behavior.
"""

import asyncio
import json
import logging
import math
import os
import re
from dataclasses import dataclass
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx

from .database.db import connect, DB_PATH

logger = logging.getLogger(__name__)

# Persistent stop latch survives backend/monitor restarts. No secrets stored.
delivery_gate = asyncio.Lock()
_stop_revision = 0
def transmission_paused():
    return DB_PATH.with_name('delivery.paused').exists()

def set_transmission_paused(paused):
    global _stop_revision
    if paused:_stop_revision += 1
    marker = DB_PATH.with_name('delivery.paused')
    if paused:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text('Stopped by user; resume explicitly in the Simulator.\n')
    else:
        marker.unlink(missing_ok=True)

async def wait_for_delivery_idle():
    async with delivery_gate:
        pass



@dataclass(frozen=True)
class PushConfig:
    enabled: bool
    receiver_url: str
    api_key: str
    auth_header: str
    connect_timeout: float
    max_retries: int
    errors: tuple[str, ...] = ()

    @property
    def configured(self) -> bool:
        return bool(self.receiver_url) and not self.errors


def _positive_float(name: str, default: str) -> float:
    value = float(os.getenv(name, default))
    if value <= 0 or not math.isfinite(value):
        raise ValueError(f"{name} must be greater than zero")
    return value


def _bounded_int(name: str, default: str, maximum: int = 10) -> int:
    value = int(os.getenv(name, default))
    if value < 0 or value > maximum:
        raise ValueError(f"{name} must be between 0 and {maximum}")
    return value


def get_config() -> PushConfig:
    enabled_value = os.getenv("TELEMETRY_PUSH_ENABLED", "false").strip().lower()
    errors = []
    if enabled_value not in {"true", "false", "1", "0", "yes", "no"}:
        errors.append("TELEMETRY_PUSH_ENABLED must be true or false")
    enabled = enabled_value in {"true", "1", "yes"}
    receiver_url = os.getenv("TELEMETRY_RECEIVER_URL", "").strip()
    api_key = os.getenv("TELEMETRY_API_KEY", "")
    auth_header = os.getenv("TELEMETRY_AUTH_HEADER", "").strip()
    try:
        connect_timeout = _positive_float("TELEMETRY_CONNECT_TIMEOUT", "3")
    except (ValueError, OverflowError):
        connect_timeout = 3.0
        errors.append("TELEMETRY_CONNECT_TIMEOUT must be a positive number")
    try:
        max_retries = _bounded_int("TELEMETRY_MAX_RETRIES", "3")
    except (ValueError, OverflowError):
        max_retries = 3
        errors.append("TELEMETRY_MAX_RETRIES must be between 0 and 10")
    if enabled and not receiver_url:
        errors.append("Set TELEMETRY_RECEIVER_URL before enabling delivery")
    if receiver_url and ("<" in receiver_url or ">" in receiver_url):
        errors.append("Replace the TELEMETRY_RECEIVER_URL placeholder with the confirmed receiver URL")
    if receiver_url:
        from urllib.parse import urlparse
        parsed = urlparse(receiver_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            errors.append("TELEMETRY_RECEIVER_URL must be an HTTP or HTTPS URL")
    if bool(api_key) != bool(auth_header):
        errors.append("Set both TELEMETRY_API_KEY and TELEMETRY_AUTH_HEADER, or leave both empty")
    if enabled and not api_key and not auth_header:
        errors.append("Set TELEMETRY_API_KEY and TELEMETRY_AUTH_HEADER before enabling delivery")
    if api_key.startswith("<") and api_key.endswith(">"):
        errors.append("Replace the TELEMETRY_API_KEY placeholder before enabling delivery")
    if auth_header and not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", auth_header):
        errors.append("TELEMETRY_AUTH_HEADER must be a valid header name")
    if api_key and any(ch in api_key for ch in "\r\n"):
        errors.append("TELEMETRY_API_KEY contains invalid header characters")
    return PushConfig(enabled, receiver_url, api_key, auth_header,
                      connect_timeout, max_retries, tuple(errors))


def payload_for_receiver(record: dict) -> dict:
    """Default versioned adapter: preserve the simulator telemetry contract."""
    return dict(record)


def enqueue_records(records: list[dict], connection=None) -> int:
    """Persist outbound work once per reading ID; no network waits here."""
    config = get_config()
    if not config.enabled or not records:
        return 0
    queued_at = datetime.now(timezone.utc).isoformat()
    with (nullcontext(connection) if connection is not None else connect()) as db:
        inserted = 0
        for row in records:
            reading_id = str(row["reading_id"])
            cursor = db.execute("""INSERT OR IGNORE INTO telemetry_delivery
              (reading_id, payload_json, status, attempts, next_attempt_at, created_at)
              VALUES (?, ?, 'PENDING', 0, ?, ?)""",
              (reading_id, json.dumps(payload_for_receiver(row), ensure_ascii=False), queued_at, queued_at))
            if cursor.rowcount:
                inserted += 1
            else:
                # Preserve the first serialized payload on duplicate delivery.
                db.execute("UPDATE telemetry_delivery SET duplicate_count=duplicate_count+1 WHERE reading_id=?",
                           (reading_id,))
        return inserted


def _safe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "Receiver request timed out"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Receiver returned HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.ConnectError):
        return "Could not connect to receiver"
    if isinstance(exc, httpx.RequestError):
        return "Receiver network request failed"
    return "Receiver delivery failed"


async def deliver_due_once(*args, **kwargs):
    async with delivery_gate:
        if transmission_paused():
            return 0
        return await _deliver_due_once(*args, **kwargs)


def delivery_blocked(manual_revision=None):
    return (manual_revision is not None and manual_revision != _stop_revision) or (transmission_paused() and manual_revision is None)

async def deliver_selected_once(reading_ids, client_factory=None, *, prefer_batch=False):
    """An explicit user action sends only these IDs; background delivery stays stopped.

    Emergency stop invalidates the grant; no historical queue scan or global resume.
    """
    ids=list(dict.fromkeys(str(x) for x in reading_ids if x))
    if not ids or len(ids)>256:raise ValueError('Manual delivery requires 1–256 explicit reading IDs')
    revision=_stop_revision
    async with delivery_gate:
        if revision != _stop_revision:return 0
        return await _deliver_due_once(client_factory=client_factory,reading_ids=ids,newest_limit=0,oldest_limit=0,manual_revision=revision,prefer_batch=prefer_batch)

async def _deliver_due_once(client_factory=None, now: datetime | None = None, *, newest_limit=80, oldest_limit=40, reading_ids=None, prefer_batch=False, manual_revision=None) -> int:
    """Attempt a bounded, concurrent batch of due rows; preserve every retry.

    An explicit reading_ids list prioritizes one user-selected snapshot without
    scanning or draining a large historical outbox backlog.
    """
    config = get_config()
    if not config.enabled or not config.configured:
        return 0
    now = now or datetime.now(timezone.utc)
    now_text = now.isoformat()
    def select_due():
        with connect() as db:
            if reading_ids is not None:
                ids = list(dict.fromkeys(str(value) for value in reading_ids if value))
                if not ids:
                    return [], []
                placeholders = ",".join("?" for _ in ids)
                selected = db.execute(f"""SELECT reading_id, payload_json, attempts FROM telemetry_delivery
                  WHERE status='PENDING' AND next_attempt_at <= ? AND reading_id IN ({placeholders})""",
                  (now_text, *ids)).fetchall()
                newest, oldest = selected, []
            else:
                newest = db.execute("""SELECT reading_id, payload_json, attempts FROM telemetry_delivery INDEXED BY ix_delivery_pending_created
                  WHERE status='PENDING' AND next_attempt_at <= ? ORDER BY created_at DESC LIMIT ?""",
                  (now_text, newest_limit)).fetchall()
                oldest = db.execute("""SELECT reading_id, payload_json, attempts FROM telemetry_delivery INDEXED BY ix_delivery_pending_created
                  WHERE status='PENDING' AND next_attempt_at <= ? ORDER BY created_at ASC LIMIT ?""",
                  (now_text, oldest_limit)).fetchall()
        return newest, oldest
    newest, oldest = await asyncio.to_thread(select_due)
    rows_by_id = {row['reading_id']: row for row in (*newest, *oldest)}
    rows = list(rows_by_id.values())
    if not rows:
        return 0

    headers = {config.auth_header: config.api_key} if config.api_key else {}
    factory = client_factory or httpx.AsyncClient
    semaphore = asyncio.Semaphore(12)
    delivered = []
    failure_updates = []

    async def deliver_row(client, row):
        async with semaphore:
            if delivery_blocked(manual_revision):
                return
            attempted_at = datetime.now(timezone.utc).isoformat()
            try:
                response = await client.post(config.receiver_url,
                    json=json.loads(row["payload_json"]), headers=headers)
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                error = _safe_error(exc)
                retryable = exc.response.status_code in {408, 425, 429} or exc.response.status_code >= 500
                await _record_failure(row, error, attempted_at, retryable, config, now, failure_updates)
            except httpx.RequestError as exc:
                await _record_failure(row, _safe_error(exc), attempted_at, True, config, now, failure_updates)
            else:
                delivered.append((attempted_at, attempted_at, row["reading_id"]))

    async with factory(timeout=httpx.Timeout(config.connect_timeout)) as client:
        if prefer_batch:
            batch_slots = asyncio.Semaphore(2)
            async def deliver_batch(chunk):
                async with batch_slots:
                    if delivery_blocked(manual_revision):
                        return
                    try:
                        response = await client.post(config.receiver_url.rstrip('/') + '/batch',
                            json={'readings': [json.loads(row['payload_json']) for row in chunk]}, headers=headers,
                            timeout=httpx.Timeout(15.0, connect=config.connect_timeout))
                        response.raise_for_status()
                        accepted = set(response.json().get('accepted_reading_ids', []))
                        if accepted != {row['reading_id'] for row in chunk}:
                            raise httpx.RequestError('Receiver did not acknowledge the complete batch')
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code in {404, 405, 409, 422}:
                            # Preserve compatibility and isolate a bad record.
                            await asyncio.gather(*(deliver_row(client, row) for row in chunk))
                        else:
                            attempted_at = datetime.now(timezone.utc).isoformat()
                            for row in chunk:
                                await _record_failure(row, _safe_error(exc), attempted_at,
                                    exc.response.status_code in {408,425,429} or exc.response.status_code >= 500, config, now, failure_updates)
                    except (httpx.RequestError, ValueError) as exc:
                        attempted_at = datetime.now(timezone.utc).isoformat()
                        for row in chunk:
                            await _record_failure(row, _safe_error(exc), attempted_at, True, config, now, failure_updates)
                    else:
                        stamp = datetime.now(timezone.utc).isoformat()
                        delivered.extend((stamp, stamp, row['reading_id']) for row in chunk)
            await asyncio.gather(*(deliver_batch(rows[i:i+100]) for i in range(0,len(rows),100)))
        else:
            await asyncio.gather(*(deliver_row(client, row) for row in rows))
    # A single acknowledgement transaction avoids opening/committing SQLite
    # once per sensor. If interrupted before this commit, stable reading IDs
    # make the next delivery an idempotent retry at the receiver.
    if delivered or failure_updates:
        def acknowledge():
            with connect() as db:
                db.executemany("""UPDATE telemetry_delivery SET status='DELIVERED', attempts=attempts+1,
                  last_attempt_at=?, last_success_at=?, last_error=NULL WHERE reading_id=?""", delivered)
                if failure_updates:
                    db.executemany("UPDATE telemetry_delivery SET status=?,attempts=?,last_attempt_at=?,next_attempt_at=?,last_error=? WHERE reading_id=?",failure_updates)
        await asyncio.to_thread(acknowledge)
    return len(rows)


async def _record_failure(row, error, attempted_at, retryable, config, now, pending_updates=None):
    attempts = row["attempts"] + 1
    can_retry = retryable and attempts <= config.max_retries
    delay = min(60, 2 ** min(attempts, 6))
    next_attempt = (now + timedelta(seconds=delay)).isoformat()
    status = "PENDING" if can_retry else "FAILED"
    update = (status, attempts, attempted_at, next_attempt, error, row['reading_id'])
    if pending_updates is not None:
        pending_updates.append(update)
    else:
        def persist_failure():
            with connect() as db:
                db.execute("UPDATE telemetry_delivery SET status=?,attempts=?,last_attempt_at=?,next_attempt_at=?,last_error=? WHERE reading_id=?", update)
        await asyncio.to_thread(persist_failure)


def delivery_states(reading_ids: list[str]) -> dict[str, str]:
    """Return delivery state for the requested IDs without selecting payloads."""
    ids = list(dict.fromkeys(str(value) for value in reading_ids if value))
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with connect() as db:
        rows = db.execute(
            f"SELECT reading_id, status FROM telemetry_delivery WHERE reading_id IN ({placeholders})",
            ids,
        ).fetchall()
    return {row["reading_id"]: row["status"] for row in rows}


def delivery_status() -> dict:
    config = get_config()
    try:
        with connect() as db:
            # Bounded recent-window counters; never scan all archived delivery rows.
            aggregates = list(db.execute("""SELECT status, COUNT(*) AS count,
                COALESCE(SUM(duplicate_count),0) AS duplicates,
                SUM(CASE WHEN attempts>0 THEN 1 ELSE 0 END) AS attempted
                FROM (SELECT status,attempts,duplicate_count FROM telemetry_delivery ORDER BY rowid DESC LIMIT 1000)
                GROUP BY status"""))
            counts = {r['status']: r['count'] for r in aggregates}
            duplicate_count = sum(r['duplicates'] for r in aggregates)
            retrying_count = next((r['attempted'] for r in aggregates if r['status']=='PENDING'),0)
            sample_count = sum(counts.values())
            last_attempt = db.execute('SELECT last_attempt_at FROM telemetry_delivery ORDER BY last_attempt_at DESC LIMIT 1').fetchone()
            last_attempt = last_attempt[0] if last_attempt else None
            last_success = db.execute('SELECT last_success_at FROM telemetry_delivery ORDER BY last_success_at DESC LIMIT 1').fetchone()
            last_success = last_success[0] if last_success else None
            latest_error = db.execute("""SELECT last_error,last_attempt_at FROM telemetry_delivery
                INDEXED BY ix_delivery_error_time WHERE last_error IS NOT NULL ORDER BY last_attempt_at DESC LIMIT 1""").fetchone()
        error_is_stale = bool(latest_error and last_success and latest_error["last_attempt_at"] <= last_success)
        return {"enabled": config.enabled, "configured": config.configured,
            "ready": config.enabled and config.configured and not transmission_paused(), "paused": transmission_paused(), "configuration_errors": list(config.errors),
            "last_attempt_at": last_attempt, "last_success_at": last_success,
            "counts_scope": "latest_1000_entries" if sample_count == 1000 else "all_entries",
            "sample_size": sample_count,
            "pending": counts.get("PENDING", 0), "failed": counts.get("FAILED", 0),
            "delivered": counts.get("DELIVERED", 0),
            "queued": counts.get("PENDING", 0), "retrying": retrying_count,
            "duplicates": duplicate_count,
            "latest_error": latest_error["last_error"] if latest_error and not error_is_stale else None}
    except Exception:
        logger.error("Could not read telemetry delivery status")
        return {"enabled": config.enabled, "configured": config.configured,
            "ready": False, "paused": transmission_paused(), "configuration_errors": list(config.errors),
            "last_attempt_at": None, "last_success_at": None, "pending": 0,
            "queued": 0, "retrying": 0, "duplicates": 0,
            "failed": 0, "delivered": 0, "latest_error": "Delivery status is unavailable"}


async def delivery_worker():
    # Reuse TCP connections and finish a small fresh-first batch before taking
    # another snapshot. Historical backlog still advances in every batch.
    async with httpx.AsyncClient(timeout=httpx.Timeout(get_config().connect_timeout)) as client:
        @asynccontextmanager
        async def shared_client(**kwargs):
            yield client
        config = get_config()
        batch_supported = False
        try:
            if config.enabled and config.configured:
                response = await client.get(config.receiver_url.rstrip('/') + '/capabilities',
                    headers={config.auth_header: config.api_key})
                batch_supported = response.status_code == 200 and response.json().get('batch_version') == 1
        except (httpx.RequestError, ValueError):
            pass
        while True:
            try:
                await deliver_due_once(client_factory=shared_client, newest_limit=800 if batch_supported else 80,
                    oldest_limit=40, prefer_batch=batch_supported)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error("Telemetry delivery worker encountered an internal error")
            await asyncio.sleep(.02)
