"""Seven-day device/process intervals. Never extrapolate across missing inventory."""
import json
import math
import re
import shlex
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from backend.probes.remote_probe import redact_arguments

RETENTION = 7 * 86400
LOW_UTILIZATION = 10


def _command_summary(command):
    # Probe output is shell-quoted and already redacted. For durable records, also
    # drop positional secrets, option values and embedded shell / Python snippets.
    if not command:
        return None
    try:
        args = redact_arguments(shlex.split(command))
    except ValueError:
        return None
    result = []
    for index, arg in enumerate(args[:128]):
        name, separator, _ = arg.partition('=')
        if (index == 0 or arg.endswith(('.py', '.sh'))) and re.fullmatch(r'[\w./+-]+', arg):
            result.append(arg)
        elif index and args[index - 1] == '-m' and re.fullmatch(r'[\w.]+', arg):
            result.append(arg)
        elif re.fullmatch(r'--[A-Za-z][\w.-]*|-[A-Za-z]', name):
            result.append(name + ('=[redacted]' if separator else ''))
        else:
            result.append('[redacted]')
    return ' '.join(result)[:4096] or None


def _metric(value, maximum=math.inf):
    if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum:
        return value
    return None


def _details(proc):
    fields = ('pid', 'uid', 'user', 'effective_uid', 'parent_pid', 'executable', 'cwd', 'host_cwd',
              'process_started_at', 'identity_verified', 'detail_status', 'detail_source',
              'command_truncated', 'details_collected_at')
    result = {key: proc.get(key) for key in fields}
    # Some drivers report the entire invocation instead of an executable name.
    names = (proc.get('name') or '').split(maxsplit=1)
    result['name'] = names[0][:256] if names else None
    result['command'] = _command_summary(proc.get('command'))
    container = proc.get('container')
    result['container'] = {key: container.get(key) for key in (
        'name', 'id', 'runtime', 'pid', 'audit_login_user', 'audit_login_uid', 'orchestrator',
        'host_cwd_status')} if container else None
    result['errors'] = {key: error for key, error in (proc.get('errors') or {}).items()
                        if error in ('permission_denied', 'not_visible_or_exited', 'unavailable')}
    return result


def _summarize(samples, start, end):
    memory, utilization = [], []
    low = zero = low_run = zero_run = longest_low = longest_zero = count = 0
    shared = False
    last = None
    for index, (stamp, used, util, concurrent) in enumerate(samples):
        until = samples[index + 1][0] if index + 1 < len(samples) else end
        elapsed = max(0, min(end, until) - max(start, stamp))
        if stamp < start and not elapsed:
            continue
        count += int(stamp >= start)
        shared |= bool(concurrent)
        last = used
        if used is not None:
            memory.append(used)
        if util is not None:
            utilization.append(util)
        low_run = low_run + elapsed if util is not None and util < LOW_UTILIZATION else 0
        zero_run = zero_run + elapsed if util == 0 else 0
        if low_run:
            low += elapsed
        if zero_run:
            zero += elapsed
        longest_low = max(longest_low, low_run)
        longest_zero = max(longest_zero, zero_run)
    return dict(samples=count, shared=shared, duration=end-start, memory_last=last,
                memory_avg=sum(memory)/len(memory) if memory else None, memory_peak=max(memory, default=None),
                utilization_avg=sum(utilization)/len(utilization) if utilization else None,
                utilization_peak=max(utilization, default=None),
                low_seconds=low if utilization else None, zero_seconds=zero if utilization else None,
                longest_low_seconds=longest_low if utilization else None,
                longest_zero_seconds=longest_zero if utilization else None)


class OccupancyHistory:
    def __init__(self, store):
        self.db = store.db
        self.path = self.db.execute('PRAGMA database_list').fetchone()[2]
        self.lock = threading.RLock()
        self.gaps = set()
        self.error = ''
        with self.db as db:
            # PID 0 is reserved for intervals of known device inventory (including idle).
            db.execute("""CREATE TABLE IF NOT EXISTS occupancy_intervals (
                id INTEGER PRIMARY KEY, host_id TEXT NOT NULL, device_key TEXT NOT NULL,
                pid INTEGER NOT NULL, process_key TEXT, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
                fresh_until REAL NOT NULL, status TEXT NOT NULL, released_at REAL, details TEXT NOT NULL)""")
            db.execute('CREATE INDEX IF NOT EXISTS occupancy_window ON occupancy_intervals(host_id,last_seen)')
            db.execute("CREATE INDEX IF NOT EXISTS occupancy_active ON occupancy_intervals(host_id) WHERE status='active'")
            db.execute('CREATE INDEX IF NOT EXISTS occupancy_expiry ON occupancy_intervals(last_seen)')
            db.execute("""CREATE TABLE IF NOT EXISTS occupancy_metrics (
                interval_id INTEGER NOT NULL, stamp REAL NOT NULL, memory INTEGER, utilization REAL,
                shared INTEGER NOT NULL, PRIMARY KEY(interval_id,stamp)) WITHOUT ROWID""")
            db.execute('CREATE INDEX IF NOT EXISTS occupancy_metrics_expiry ON occupancy_metrics(stamp)')
            # A backend restart leaves an unobserved gap, even for matching PIDs.
            db.execute("UPDATE occupancy_intervals SET status='unknown' WHERE status='active'")
        self.cleanup()

    @contextmanager
    def _connection(self, readonly=False):
        if not self.path:
            with self.lock:
                yield self.db
            return
        uri = Path(self.path).as_uri() + ('?mode=ro' if readonly else '?mode=rw')
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            yield db
        finally:
            db.close()

    def cleanup(self, now=None):
        cutoff = (time.time() if now is None else now) - RETENTION
        with self._connection() as db, db:
            db.execute('DELETE FROM occupancy_metrics WHERE stamp < ?', (cutoff,))
            db.execute('DELETE FROM occupancy_intervals WHERE last_seen < ?', (cutoff,))
            db.execute('UPDATE occupancy_intervals SET first_seen=? WHERE first_seen < ?', (cutoff, cutoff))

    def observe(self, host, snapshot, now=None):
        now = time.time() if now is None else now
        host_id = host['id']
        with self.lock:
            try:
                with self.db:
                    self._observe(host, snapshot, now)
                self.gaps.discard(host_id)
            except (sqlite3.Error, OSError, TypeError, ValueError, KeyError, OverflowError):
                # Failed history writes cannot change the SSH collection result.
                self.gaps.add(host_id)
            self.error = '占卡历史未能写入，历史可能不完整' if self.gaps else ''

    def _observe(self, host, snapshot, now):
        db = self.db
        host_id = host['id']
        active = {(device, pid): (row_id, key, last, fresh, details)
                  for row_id, device, pid, key, last, fresh, details in db.execute(
                      """SELECT id,device_key,pid,process_key,last_seen,fresh_until,details
                         FROM occupancy_intervals WHERE host_id=? AND status='active'""", (host_id,))}
        fresh_until = snapshot.get('collection_started_at', now) + snapshot.get('freshness_seconds', 70)
        known = set()

        def finish(previous, released):
            row_id, _, last, fresh, _ = previous
            confirmed = released and last <= now <= fresh and host_id not in self.gaps
            db.execute('UPDATE occupancy_intervals SET status=?,released_at=? WHERE id=?',
                       ('released' if confirmed else 'unknown', now if confirmed else None, row_id))

        def record(device_key, pid, process_key, details):
            previous = active.pop((device_key, pid), None)
            if previous:
                row_id, old_key, last, fresh, old_details = previous
                old = json.loads(old_details)
                same_owner = all(details.get(k) == old.get(k) for k in ('uid', 'user'))
                same_identity = old_key == process_key and (not pid or (
                    same_owner and (process_key is not None or details['name'] == old['name'])))
                if same_identity and last <= now <= fresh and host_id not in self.gaps:
                    if pid:
                        # A fast sample can lack the slow probe's command/container.
                        for field in ('command', 'executable', 'cwd', 'host_cwd', 'container', 'process_started_at'):
                            if details.get(field) is None and details.get('identity_verified'):
                                details[field] = old.get(field)
                    if details != old:
                        db.execute('UPDATE occupancy_intervals SET details=? WHERE id=?',
                                   (json.dumps(details, allow_nan=False), row_id))
                    db.execute('UPDATE occupancy_intervals SET last_seen=?,fresh_until=? WHERE id=?',
                               (now, fresh_until, row_id))
                    return row_id
                finish(previous, bool(pid and old_key != process_key and old_key and process_key))
            return db.execute("""INSERT INTO occupancy_intervals
                (host_id,device_key,pid,process_key,first_seen,last_seen,fresh_until,status,details)
                VALUES (?,?,?,?,?,?,?,'active',?)""", (host_id, device_key, pid, process_key, now, now,
                                                       fresh_until, json.dumps(details, allow_nan=False))).lastrowid

        for device in snapshot.get('devices', []) if snapshot.get('status') == 'online' else []:
            slot = str(device['id'])
            info = dict(host_id=host_id, device_id=slot, display_id=str(device.get('display_id', slot)),
                        kind=device['kind'], uuid=device.get('uuid'), device_name=device.get('name'),
                        physical_id=device.get('physical_id'), card_id=device.get('card_id'), chip_id=device.get('chip_id'),
                        alias=host.get('alias') or host.get('target') or host_id, address=host.get('target'))
            key = json.dumps([snapshot.get('boot_id'), info['address'], info['kind'], slot, info['uuid']])
            if device.get('processes_known') is True:
                known.add(key)
                record(key, 0, None, info)
            processes = {p['pid']: p for p in device.get('processes', []) if type(p.get('pid')) is int and p['pid'] > 0}
            for pid, proc in processes.items():
                details = _details(proc)
                ticks = proc.get('start_ticks')
                process_key = str(ticks) if ticks is not None else None
                if not snapshot.get('boot_id') or not process_key:
                    details['identity_verified'] = False
                row_id = record(key, pid, process_key, {**info, **details})
                db.execute('INSERT OR REPLACE INTO occupancy_metrics VALUES (?,?,?,?,?)',
                           (row_id, now, _metric(proc.get('memory_used')), _metric(device.get('utilization'), 100),
                            len(processes) > 1 or key not in known))
        for (key, pid), previous in active.items():
            finish(previous, pid and key in known)

    def query(self, host_ids, start, end, now=None):
        now = time.time() if now is None else now
        if not math.isfinite(start) or not math.isfinite(end) or start >= end:
            raise ValueError('无效的占卡历史时间范围')
        start, end = max(start, now-RETENTION), min(end, now)
        rows, coverage = [], []
        if end >= start:
            with self._connection(readonly=True) as db:
                for host_id in dict.fromkeys(host_ids):
                    intervals = db.execute("""SELECT id,pid,first_seen,last_seen,status,released_at,fresh_until,details
                        FROM occupancy_intervals WHERE host_id=? AND last_seen>=? AND first_seen<=?""",
                        (host_id, start, end)).fetchall()
                    for row_id, pid, first, last, status, released, fresh, details in intervals:
                        begin, finish = max(first, start), min(last, end)
                        info = json.loads(details)
                        if not pid:
                            coverage.append(dict(info, start=begin, end=finish))
                            continue
                        samples = db.execute("""SELECT stamp,memory,utilization,shared FROM occupancy_metrics
                            WHERE interval_id=? AND stamp>=COALESCE((SELECT MAX(stamp) FROM occupancy_metrics
                            WHERE interval_id=? AND stamp BETWEEN ? AND ?),?) AND stamp<=? ORDER BY stamp""",
                            (row_id, row_id, now-RETENTION, begin, begin, finish)).fetchall()
                        if released is not None and released > end:
                            status, released = 'unknown', None
                        if status == 'active' and fresh < now:
                            status = 'unknown'
                        rows.append(dict(info, start=begin, last_seen=finish, status=status, released_at=released,
                                         **_summarize(samples, begin, finish)))
        rows.sort(key=lambda row: row['start'], reverse=True)
        return dict(start=start, end=end, rows=rows, coverage=coverage, error=self.error)
