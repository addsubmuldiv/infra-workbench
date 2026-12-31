import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.ssh import wall_broadcasts
from backend.storage.store import Store


def test_wall_channel_splits_consecutive_broadcasts_and_ignores_startup_output():
    async def run():
        reader = asyncio.StreamReader()
        separator = b' ' * 79 + b'\r\r\n'

        def frame(message):
            return b'\r' + separator + b'Broadcast message from ops\a\a\r\r\n' + separator + message + b'\r\r\n' + separator

        payload = frame(b'\x1b[31mMaintenance\x1b[0m\r\r\n' + separator * 2 + b'Plan ahead') + frame('第二条广播'.encode())
        reader.feed_data(b'Login banner\r\nIWB_WALL_READY\r\n' + payload[:38])
        remaining = await wall_broadcasts.wait_ready(reader)
        reader.feed_data(payload[38:])
        reader.feed_eof()
        assert [event async for event in wall_broadcasts.read_broadcasts(reader, remaining)] == [
            ('Broadcast message from ops\n\nMaintenance\n\n\nPlan ahead', False, 'Broadcast message from ops'),
            ('Broadcast message from ops\n\n第二条广播', False, 'Broadcast message from ops'),
        ]

    asyncio.run(run())


def test_wall_batch_uses_body_and_one_ack_for_eight_machines():
    async def run():
        service = wall_broadcasts.WallBroadcasts([], None, lambda: None, enabled=True)
        separator = b' ' * 79 + b'\r\r\n'
        body = '今晚维护\n\n请保存任务'
        for index in range(8):
            host = dict(id=str(index), alias=f'Node {index}', target=f'node{index}.example')
            banner = f'Broadcast message from ops@node{index} (pts/{index}) (17:00:0{index}):'
            if index == 7:
                banner = '来自 ops@node7 的广播消息'
            reader = asyncio.StreamReader()
            reader.feed_data(separator + banner.encode() + b'\a\a\r\r\n' + separator
                             + body.encode() + b'\r\r\n' + separator)
            reader.feed_eof()
            async for fields in wall_broadcasts.read_broadcasts(reader, b''):
                service.receive(host, *fields)
            event, = service.pending
            if not index:
                first_id = event['id']
                assert event['message'] == banner + '\n\n' + body
            assert event['id'] == first_id
        assert event['message'] == body
        assert [s['host'] for s in event['sources']] == [f'Node {i}' for i in range(8)]
        assert event['sources'][-1] == dict(host_id='7', host='Node 7', target='node7.example', banner=banner)
        assert service.take_desktop_notifications() == [event]
        service.acknowledge(first_id)
        assert not service.pending

    asyncio.run(run())


def test_wall_batch_survives_early_ack_and_expires_from_first_copy(monkeypatch):
    now = 100
    monkeypatch.setattr(wall_broadcasts, 'time', SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    service = wall_broadcasts.WallBroadcasts([], None, lambda: None, enabled=True)
    a, b = (dict(id=name, target=name) for name in ('A', 'B'))
    service.receive(a, 'Maintenance', False, '')
    first, = service.take_desktop_notifications()
    service.acknowledge(first['id'])
    now += 29
    service.receive(b, 'Maintenance', False, '')
    assert not service.pending and not service.take_desktop_notifications()
    now += 1
    service.receive(b, 'Maintenance', False, '')
    second, = service.pending
    assert second['id'] != first['id']
    service.configure(False)
    service.configure(True)
    service.receive(a, 'Maintenance', False, '')
    assert service.pending[0]['host'] == 'A'


def test_wall_batch_preserves_order_and_keeps_distinct_and_truncated_messages():
    service = wall_broadcasts.WallBroadcasts([], None, lambda: None, enabled=True)
    a, b = (dict(id=name, target=name) for name in ('A', 'B'))
    service.receive(a, '17:00', False, '')
    service.receive(b, '18:00', False, '')
    service.take_desktop_notifications()
    service.receive(b, '17:00', False, '')
    service.receive(b, '17:00', False, '')
    assert not service.take_desktop_notifications()
    service.receive(a, '17:00', True, '')
    service.receive(b, '17:00', True, '')
    assert [(e['message'], len(e['sources']), e['truncated']) for e in service.pending] == [
        ('17:00', 2, False), ('18:00', 1, False), ('17:00', 1, True), ('17:00', 1, True)]


def test_wall_listener_lifecycle_and_shared_acknowledgement(monkeypatch):
    async def run():
        started, closed, changed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        host = {'id': 'compute', 'target': 'compute.example', 'alias': 'Lab'}

        @asynccontextmanager
        async def open_channel(ssh, target):
            reader = asyncio.StreamReader()
            reader.feed_data(b'IWB_WALL_READY\r\nMaintenance at 17:00\r\n')
            started.set()
            try:
                yield reader
            finally:
                closed.set()

        monkeypatch.setattr(wall_broadcasts, 'open_wall_channel', open_channel)
        service = wall_broadcasts.WallBroadcasts([host], None, changed.set, enabled=True)
        task = asyncio.create_task(service.watch())
        try:
            await asyncio.wait_for(started.wait(), 2)
            while not service.pending:
                changed.clear()
                await asyncio.wait_for(changed.wait(), 2)
            assert service.status['compute'] == 'listening'
            event, = service.pending
            assert event['host'] == 'Lab'
            assert event['target'] == 'compute.example'
            assert event['message'] == 'Maintenance at 17:00'
            service.acknowledge(event['id'])
            service.acknowledge(event['id'])
            assert not service.pending
            assert service.take_desktop_notifications() == [event]
            assert not service.take_desktop_notifications()
            service.configure(False)
            await asyncio.wait_for(closed.wait(), 2)
            assert not service.status
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_wall_setting_persists_and_is_scoped_to_the_workbench(tmp_path):
    store = Store(tmp_path / 'workbench.db')
    store.save('hosts', [{'id': 'compute', 'target': 'localhost', 'manual': True},
                         {'id': 'second', 'target': 'compute2', 'manual': True}])
    store.db.close()
    headers = {'X-IWB': '1'}
    path = '/api/settings/wall-broadcast'
    with TestClient(create_app(tmp_path, start_poll=False)) as client:
        assert client.get('/api/state', headers=headers).json()['wall_broadcast_settings'] == {
            'enabled': True, 'listening': 0, 'connecting': 2, 'retrying': 0,
        }
        assert client.put(path, json={'enabled': False}).status_code == 403
        assert client.put(path, headers=headers, json={'enabled': 'false'}).status_code == 422
        assert client.put(path, headers=headers, json={'enabled': False}).json() == {
            'enabled': False, 'listening': 0, 'connecting': 0, 'retrying': 0,
        }
        assert 'wall_broadcasts' not in client.get('/api/state').json()
        assert 'wall_broadcasts' not in client.get('/api/state', headers={**headers, 'X-IWB-MCP': '1'}).json()
    with TestClient(create_app(tmp_path, start_poll=False)) as client:
        state = client.get('/api/state', headers=headers)
        assert state.headers['Cache-Control'] == 'no-store'
        assert state.json()['wall_broadcast_settings']['enabled'] is False
        assert state.json()['wall_broadcasts'] == []
