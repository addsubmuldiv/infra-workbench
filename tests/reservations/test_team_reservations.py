import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from backend.mcp.mcp_operations import REQUEST_HOST_SCOPE
from backend.paths import PROBES_DIR
from backend.reservations.team_reservations import Booking, DEFAULT_PATH, TeamReservations
from backend.storage.store import Store

GPU = 'GPU-00000000-0000-0000-0000-000000000001'


@pytest.mark.skipif(os.name == 'nt', reason='The remote probe uses Unix file descriptors and locks')
def test_probe_creates_public_board_and_serializes_overlapping_bookings(tmp_path):
    directory = tmp_path/'board'

    def run(action, **fields):
        result = subprocess.run([sys.executable, '-I', str(PROBES_DIR/'team_reservations.py')],
                                input=json.dumps(dict(fields, action=action, path=str(directory))),
                                capture_output=True, text=True, check=True, timeout=10)
        return json.loads(result.stdout.removeprefix('IWB_TEAM:'))

    assert run('read') == {'status': 'disabled'}
    assert not directory.exists()
    board = run('enable')
    assert board['status'] == 'ready'
    assert stat.S_IMODE(directory.stat().st_mode) == 0o777
    assert stat.S_IMODE((directory/'reservations.json').stat().st_mode) == 0o666
    assert stat.S_IMODE((directory/'.reservations.lock').stat().st_mode) == 0o666

    end = time.time()+3600
    requests = [dict(id=character*32, devices={GPU: '0'}, start_at=None, end_at=end) for character in 'ab']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda booking: run('book', board_id=board['board_id'], booking=booking), requests))
    assert sorted(result['status'] for result in results) == ['conflict', 'ready']
    stored = run('read')
    assert stored['seq'] == 1
    assert len(stored['items']) == 1
    winner = next(booking for booking in requests if booking['id'] == stored['items'][0]['id'])
    assert run('book', board_id=board['board_id'], booking=winner)['seq'] == 1
    assert stat.S_IMODE((directory/'reservations.json').stat().st_mode) == 0o666

    (directory/'reservations.json').unlink()
    outside = tmp_path/'outside.json'
    outside.write_text('untouched', encoding='utf-8')
    (directory/'reservations.json').symlink_to(outside)
    assert run('enable')['status'] == 'invalid_path'
    assert outside.read_text(encoding='utf-8') == 'untouched'


def test_sync_deduplicates_restarts_and_ignores_own_and_existing_bookings(tmp_path):
    def booking(seq, owner):
        return {'id': f'{seq:032x}', 'owner': owner, 'seq': seq, 'start_at': now-10,
                'end_at': now+3600, 'created_at': now-10, 'devices': {GPU: '0'}}

    now = time.time()
    host = {'id': 'sample'}
    result = {'status': 'ready', 'board_id': 'b'*32, 'seq': 1, 'owner': 'bob',
              'server_time': now, 'items': [booking(1, 'alice')]}
    database = tmp_path/'store.db'
    store = Store(database)
    snapshots = {'sample': {'devices': [{'id': '0', 'uuid': GPU}]}}
    service = TeamReservations(store, [host], snapshots, object(), lambda: None, lambda: 30)
    sample = service.collection_request('sample')
    assert sample[0] == DEFAULT_PATH.rstrip('/')
    service.observe_collection(host, sample, result)
    assert store.events() == []

    result['items'].extend([booking(2, 'alice'), booking(3, 'bob')])
    result['seq'] = 3
    for _ in range(3):
        service.observe_collection(host, sample, result)

    events = store.events()
    assert len(events) == 1
    assert events[0]['reservation_id'] == 'team-'+'b'*32+'-'+f'{2:032x}'
    assert events[0]['url'] == '#overview?host=sample&device=0'

    store.db.close()
    reopened = Store(database)
    restarted = TeamReservations(reopened, [host], snapshots, object(), lambda: None, lambda: 30)
    restarted.observe_collection(host, restarted.collection_request('sample'), result)
    assert reopened.events() == events
    reopened.db.close()


def test_scope_stale_devices_and_custom_path(tmp_path):
    class SSH:
        async def run(self, host, command, source, *, timeout):
            request = json.loads(source)
            assert request['path'] == '/shared/my team'
            return 0, 'IWB_TEAM:{"status":"disabled"}', ''

    store = Store(tmp_path/'store.db')
    host = {'id': 'sample'}
    service = TeamReservations(store, [host], {}, SSH(), lambda: None, lambda: 30)

    token = REQUEST_HOST_SCOPE.set(frozenset())
    try:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(service.configure('sample', '/shared/my team'))
        assert exc.value.status_code == 404
    finally:
        REQUEST_HOST_SCOPE.reset(token)

    old_sample = service.collection_request('sample')
    view = asyncio.run(service.configure('sample', '/shared/my team'))
    service.observe_collection(host, old_sample, {'status': 'permission'})
    assert service.view('sample') == view
    assert view['path'] == '/shared/my team/'
    assert view['status'] == 'disabled'
    again = TeamReservations(store, [host], {}, SSH(), lambda: None, lambda: 30)
    assert again.path('sample') == '/shared/my team/'

    with pytest.raises(HTTPException) as exc:
        asyncio.run(service.book('sample', Booking(id='b'*32, board_id='c'*32, devices=['0'],
                                                   end_at=time.time()+3600)))
    assert exc.value.status_code == 409
    store.db.close()
