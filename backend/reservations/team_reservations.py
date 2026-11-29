"""Shared GPU booking discovery, validation and notification delivery."""
import asyncio
import json
import logging
import re
import shlex
import time
from datetime import datetime
from pathlib import PurePosixPath

from asyncssh import Error as SSHError
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.mcp.mcp_operations import REQUEST_HOST_SCOPE
from backend.monitoring.snapshot_sections import section_views
from backend.paths import PROBES_DIR
from backend.workspace.interface_language import tr
from .notifications import MAX_NOTIFICATION_AGE
from .reminder_links import host_overview_link

DEFAULT_PATH = '/var/tmp/infra-workbench/'
PATHS_KEY = 'team_reservation_paths_v1'
CURSORS_KEY = 'team_reservation_cursors_v1'
ID = re.compile('[0-9a-f]{32}')
POLL_SECONDS = 5
DISCOVERY_SECONDS = 15


class PathSetting(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    path: str | None = Field(max_length=1024)


class Booking(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str = Field(pattern='^[0-9a-f]{32}$')
    board_id: str = Field(pattern='^[0-9a-f]{32}$')
    devices: list[str] = Field(min_length=1, max_length=64)
    start_at: float | None = Field(default=None, gt=0, lt=10**10)
    end_at: float = Field(gt=0, lt=10**10)


def normalize_path(value):
    if value is None or not value.strip():
        return DEFAULT_PATH
    path = value.strip()
    if (not path.startswith('/') or path.startswith('//') or '..' in path.split('/')
            or any(not char.isprintable() for char in path) or PurePosixPath(path) == PurePosixPath('/')):
        raise HTTPException(422, tr('请输入服务器上的绝对目录路径。', 'Enter an absolute directory path on the server.'))
    return str(PurePosixPath(path)) + '/'


def failure(status):
    messages = {
        'conflict': (409, '所选 GPU 在这段时间已有预约。', 'A selected GPU is already booked during this time.'),
        'board_changed': (409, '共享预约目录已变更，请刷新后重试。', 'The shared board changed. Refresh and try again.'),
        'request_conflict': (409, '预约请求已使用，请重新提交。', 'This request was already used. Submit a new booking.'),
        'invalid_time': (422, '结束时间须晚于当前时间和开始时间。', 'The end must be later than now and the start.'),
        'disabled': (409, '请先启用团队预约。', 'Enable team reservations first.'),
        'permission': (403, '当前 SSH 账号无权访问或写入共享目录。', 'The SSH account lacks access to the shared directory.'),
        'invalid_board': (409, '预约文件无效，现有数据未覆盖。', 'The reservation file is invalid. Existing data was preserved.'),
        'invalid_path': (422, '目录路径不可用，请检查上一级目录和路径类型。', 'The path is unavailable. Check the parent and directory type.'),
        'full': (409, '共享预约列表已满。', 'The shared reservation list is full.'),
    }
    code, zh, en = messages.get(status, (503, '共享预约同步失败，请检查 SSH 后重试。', 'Team reservation sync failed. Check SSH and try again.'))
    return HTTPException(code, tr(zh, en))


class TeamReservations:
    def __init__(self, store, hosts, snapshots, ssh, publish, max_sample_gap):
        self.store, self.hosts, self.snapshots, self.ssh = store, hosts, snapshots, ssh
        self.publish, self.max_sample_gap = publish, max_sample_gap
        self.command = 'python3 -I -c ' + shlex.quote((PROBES_DIR/'team_reservations.py').read_text(encoding='utf-8'))
        self.paths = store.load(PATHS_KEY, {})
        self.cursors = store.load(CURSORS_KEY, {})
        self.cache = {}
        self.locks = {}
        self.due = {}
        self.previously_empty = set()

    def host(self, host_id):
        allowed = REQUEST_HOST_SCOPE.get()
        host = next((host for host in self.hosts if host['id'] == host_id), None)
        if host is None or allowed is not None and host_id not in allowed:
            raise HTTPException(404, tr('找不到机器。', 'Machine not found.'))
        return host

    def path(self, host_id):
        return self.paths.get(host_id, DEFAULT_PATH)

    def view(self, host_id):
        current = self.cache.get(host_id, {})
        return {'status': 'discovering', 'items': [], **current, 'path': self.path(host_id)}

    async def remote(self, host, action, **fields):
        path = self.path(host['id']).rstrip('/')
        command = json.dumps(dict(fields, path=path, action=action), ensure_ascii=True)
        try:
            code, out, _ = await self.ssh.run(host, self.command, command, timeout=10)
            if code == 0:
                line = next(line for line in reversed(out.splitlines()) if line.startswith('IWB_TEAM:'))
                result = json.loads(line.removeprefix('IWB_TEAM:'))
                if result['status'] != 'ready' or ID.fullmatch(result['board_id']):
                    return result
        except (OSError, TimeoutError, ValueError, TypeError, KeyError, StopIteration, SSHError):
            pass
        return {'status': 'unavailable'}

    def remember(self, host, result):
        host_id = host['id']
        previous = self.cache.get(host_id)
        if result['status'] == 'ready':
            board_id, sequence = result['board_id'], result['seq']
            empty = (host_id, self.path(host_id)) in self.previously_empty
            current = self.cursors.get(board_id)
            cursor = (0 if empty else sequence) if current is None else current
            events, desktop = [], []
            device_ids = {device.get('uuid'): device['id']
                          for device in self.snapshots.get(host_id, {}).get('devices', [])}
            for item in result['items']:
                if (item['seq'] <= cursor or item['owner'] == result['owner']
                        or result['server_time'] - item['created_at'] > MAX_NOTIFICATION_AGE):
                    continue
                cards = ', '.join(item['devices'].values())
                finish = datetime.fromtimestamp(item['end_at']).astimezone().strftime('%Y-%m-%d %H:%M')
                owner = item['owner']
                machine = host.get('alias') or host.get('target') or host_id
                message = tr(f'{machine}：{owner} 预约了 GPU {cards}，至 {finish}。',
                             f'{machine}: {owner} booked GPU {cards} until {finish}.')
                devices = [device_ids[key] for key in item['devices'] if key in device_ids]
                events.append((host_id, message))
                desktop.append({'id': f'team-{board_id}-{item["id"]}', 'url': host_overview_link(host_id, devices)})
            if current is None or sequence > current:
                cursors = {**self.cursors, board_id: sequence}
                self.store.save_with_events(CURSORS_KEY, cursors, events, time.time(), desktop=desktop)
                self.cursors = cursors
            self.previously_empty.discard((host_id, self.path(host_id)))
            server_time = result['server_time']
            result = {key: value for key, value in result.items() if key not in ('server_time', 'seq')}
            result['items'] = [item for item in result['items'] if item['end_at'] > server_time]
        elif result['status'] == 'disabled':
            self.previously_empty.add((host_id, self.path(host_id)))
        self.cache[host_id] = result
        self.due[host_id] = time.monotonic() + (POLL_SECONDS if result['status'] == 'ready' else DISCOVERY_SECONDS)
        if previous != result:
            self.publish()
        return self.view(host_id)

    async def sync(self, host):
        host_id = host['id']
        async with self.locks.setdefault(host_id, asyncio.Lock()):
            if not any(current is host for current in self.hosts):
                return None
            result = await self.remote(host, 'read')
            if any(current is host for current in self.hosts):
                return self.remember(host, result)
            return None

    async def configure(self, host_id, value):
        path = normalize_path(value)
        async with self.locks.setdefault(host_id, asyncio.Lock()):
            host = self.host(host_id)
            if path != self.path(host_id):
                paths = dict(self.paths)
                if path == DEFAULT_PATH:
                    paths.pop(host_id, None)
                else:
                    paths[host_id] = path
                self.store.save(PATHS_KEY, paths)
                self.paths = paths
                self.cache.pop(host_id, None)
                self.previously_empty = {entry for entry in self.previously_empty if entry[0] != host_id}
                self.publish()
            return self.remember(host, await self.remote(host, 'read'))

    async def enable(self, host_id):
        async with self.locks.setdefault(host_id, asyncio.Lock()):
            host = self.host(host_id)
            result = await self.remote(host, 'enable')
            if result['status'] != 'ready':
                raise failure(result['status'])
            return self.remember(host, result)

    async def book(self, host_id, booking):
        async with self.locks.setdefault(host_id, asyncio.Lock()):
            host = self.host(host_id)
            snapshot = self.snapshots.get(host_id, {})
            fresh = section_views(snapshot, time.time(), self.max_sample_gap()).get('devices', {}).get('fresh', False)
            inventory = {device['id']: device['uuid'] for device in snapshot.get('devices', [])
                         if device.get('kind') == 'GPU' and re.fullmatch(r'GPU-[0-9a-fA-F-]{8,64}', device.get('uuid') or '')
                         and re.fullmatch(r'[0-9]{1,8}', device['id'])}
            chosen = dict.fromkeys(booking.devices)
            if not fresh or len(chosen) != len(booking.devices) or not chosen.keys() <= inventory.keys():
                raise HTTPException(409, tr('请刷新并选择当前机器上的有效 GPU。', 'Refresh and select valid GPUs on this machine.'))
            result = await self.remote(host, 'book', board_id=booking.board_id,
                                       booking={'id': booking.id, 'start_at': booking.start_at, 'end_at': booking.end_at,
                                                'devices': {inventory[device]: device for device in chosen}})
            if result['status'] != 'ready':
                raise failure(result['status'])
            return self.remember(host, result)

    def forget(self, host_id):
        if host_id in self.paths:
            paths = {key: value for key, value in self.paths.items() if key != host_id}
            self.store.save(PATHS_KEY, paths)
            self.paths = paths
        self.cache.pop(host_id, None)
        self.due.pop(host_id, None)
        self.previously_empty = {entry for entry in self.previously_empty if entry[0] != host_id}

    async def watch(self):
        async def sync_due(host):
            host_id = host['id']
            try:
                await self.sync(host)
            except Exception:
                logging.exception('Team reservations could not sync host_id=%s', host_id)
                self.due[host_id] = time.monotonic() + DISCOVERY_SECONDS

        jobs = {}
        try:
            while True:
                for host_id, job in list(jobs.items()):
                    if job.done():
                        jobs.pop(host_id).result()
                now = time.monotonic()
                due = [host for host in self.hosts if host['id'] not in jobs and self.due.get(host['id'], 0) <= now and (
                    host['id'] in self.paths or host['id'] in self.cache or any(
                        device.get('kind') == 'GPU' for device in self.snapshots.get(host['id'], {}).get('devices', [])))]
                due.sort(key=lambda host: self.due.get(host['id'], 0))
                for host in due[:8-len(jobs)]:
                    jobs[host['id']] = asyncio.create_task(sync_due(host))
                await asyncio.sleep(1)
        finally:
            for job in jobs.values():
                job.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)


def register_team_reservation_routes(app, service):
    @app.put('/api/hosts/{host_id}/team-reservations/settings')
    async def configure_team_reservations(host_id: str, settings: PathSetting):
        return await service.configure(host_id, settings.path)

    @app.post('/api/hosts/{host_id}/team-reservations/enable')
    async def enable_team_reservations(host_id: str):
        return await service.enable(host_id)

    @app.post('/api/hosts/{host_id}/team-reservations')
    async def create_team_reservation(host_id: str, booking: Booking):
        return await service.book(host_id, booking)
