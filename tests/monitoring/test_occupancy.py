import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.monitoring.occupancy import OccupancyHistory, RETENTION
from backend.storage.store import Store

HOST = dict(id='alpha', alias='A', target='example.invalid', password='not-for-history')


@pytest.fixture
def history(tmp_path):
    store = Store(tmp_path / 'occupancy.db')
    try:
        yield OccupancyHistory(store)
    finally:
        store.db.close()


def snapshot(*pids, ticks='100', boot='abc', util=0, memory=100, known=True, **extra):
    processes = [dict(dict(pid=pid, start_ticks=ticks, user='bob', identity_verified=True, name='python',
                           memory_used=memory, uid=1000, process_started_at=12), **extra) for pid in pids]
    device = dict(id='phy:7', display_id='7', kind='NPU', uuid='npu-3-1', card_id='3', chip_id='1',
                  processes_known=known, processes=processes, utilization=util)
    return dict(status='online', boot_id=boot, devices=[device], freshness_seconds=45)


def test_observation_duration_release_shared_and_window(history):
    for stamp, sample in [(100, snapshot(2)), (110, snapshot(2, 3, util=8, memory=200)),
                          (120, snapshot(2, util=40, memory=300)), (130, snapshot(2, util=0, memory=400)),
                          (140, snapshot())]:
        history.observe(HOST, sample, now=stamp)
    with ThreadPoolExecutor() as pool:
        result = pool.submit(history.query, ['alpha'], 1, 140, 140).result()
    short, long = result['rows']
    assert short['duration'] == 0 and short['samples'] == 1 and short['released_at'] == 120
    assert long['start'] == 100 and long['last_seen'] == 130 and long['released_at'] == 140
    assert long['status'] == 'released' and long['duration'] == 30 and long['samples'] == 4
    assert long['memory_avg'] == 250 and long['memory_peak'] == long['memory_last'] == 400
    assert long['utilization_avg'] == 12 and long['utilization_peak'] == 40 and long['shared']
    assert long['longest_zero_seconds'] == long['zero_seconds'] == 10
    assert long['low_seconds'] == long['longest_low_seconds'] == 20
    assert result['coverage'][0]['end'] == 140 and result['coverage'][0]['display_id'] == '7'
    assert not history.query(['other'], 1, 140, 140)['rows']
    clipped, = history.query(['alpha'], 112, 125, 140)['rows']
    assert clipped['duration'] == 13 and clipped['low_seconds'] == 8 and clipped['memory_peak'] == 300
    assert clipped['samples'] == 1


@pytest.mark.parametrize('interruption', [dict(status='error'), snapshot(known=False), snapshot(2, boot='new')])
def test_unknown_gaps_never_confirm_release(history, interruption):
    history.observe(HOST, snapshot(2), now=100)
    history.observe(HOST, interruption, now=110)
    history.observe(HOST, snapshot(2), now=125)
    result = history.query(['alpha'], 1, 125, 125)
    assert len(result['coverage']) >= 2
    assert all(row['duration'] == 0 and row['released_at'] is None for row in result['rows'])
    assert result['rows'][-1]['status'] == 'unknown' and result['rows'][0]['status'] == 'active'


def test_pid_reuse_missing_metrics_and_staleness(history):
    history.observe(HOST, snapshot(2), now=100)
    history.observe(HOST, snapshot(2, ticks='110', memory=None, util=float('nan')), now=110)
    middle, first = history.query(['alpha'], 1, 160, 160)['rows']
    assert first['released_at'] == 110
    assert middle['memory_avg'] is middle['utilization_peak'] is None and middle['status'] == 'unknown'
    assert middle['low_seconds'] is middle['longest_zero_seconds'] is None
    history.observe(HOST, snapshot(2, ticks='110'), now=165)
    latest, middle, first = history.query(['alpha'], 1, 165, 165)['rows']
    assert latest['status'] == 'active' and middle['status'] == 'unknown'


def test_persistent_summary_redacts_values_and_preserves_script(history):
    command = "python train.py --api-key=keyvalue --password 'sensitive text' --custom positional -c 'private code'"
    history.observe(HOST, snapshot(4, command=command, env='private env',
                                    container=dict(id='cid', name='train', env='not allowed')), now=100)
    history.observe(HOST, snapshot(4), now=110)
    row, = history.query(['alpha'], 1, 110, 110)['rows']
    assert row['command'].startswith('python train.py --api-key=[redacted]')
    assert row['container']['name'] == 'train'
    persisted = json.dumps(history.db.execute('SELECT * FROM occupancy_intervals').fetchall())
    for secret in ['keyvalue', 'sensitive text', 'positional', 'private code', 'private env', 'not allowed', 'not-for-history']:
        assert secret not in persisted


def test_rolling_cutoff_deletes_expired_rows_and_trims_live_intervals(history):
    history.observe(HOST, snapshot(2, 3, memory=2000), now=90)
    history.observe(HOST, snapshot(2, memory=100), now=100)
    history.observe(HOST, snapshot(2, memory=200), now=110)
    now = RETENTION + 100
    # Before the hourly sweep, even a sample just before the rolling window
    # cannot contribute its old peak to a retained interval.
    before, = history.query(['alpha'], 1, now-5, now-5)['rows']
    assert before['memory_peak'] == 200 and before['start'] == 95
    for _ in range(2):
        row, = history.query(['alpha'], 1, now, now)['rows']
        assert row['memory_peak'] == 200 and row['start'] == 100 and row['samples'] == 2
        history.cleanup(now)
    assert history.db.execute('SELECT MIN(stamp) FROM occupancy_metrics').fetchone()[0] == 100
    assert history.db.execute('SELECT MIN(first_seen) FROM occupancy_intervals').fetchone()[0] == 100
    assert history.db.execute('SELECT COUNT(*) FROM occupancy_intervals WHERE pid=3').fetchone()[0] == 0
    history.cleanup(now + 11)
    for table in ('occupancy_metrics', 'occupancy_intervals'):
        assert history.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] == 0


def test_unverified_pid_never_transfers_between_users(history):
    history.observe(HOST, snapshot(7, ticks=None, user='one'), now=100)
    history.observe(HOST, snapshot(7, ticks=None, user='two'), now=110)
    history.observe(HOST, snapshot(), now=120)
    other, original = history.query(['alpha'], 1, 115, now=120)['rows']
    assert not other['identity_verified'] and not original['identity_verified']
    assert other['user'] == 'two' and original['user'] == 'one'
    assert other['released_at'] is original['released_at'] is None
    assert original['status'] == 'unknown'


def test_error_isolated_from_sampling_and_breaks_continuity(history):
    history.observe(HOST, snapshot(2), now=100)
    history.observe(HOST, snapshot(2, uid=object()), now=105)
    assert history.error
    history.observe(HOST, snapshot(2), now=110)
    new, old = history.query(['alpha'], 1, 110, now=110)['rows']
    assert not history.error and old['status'] == 'unknown' and new['duration'] == 0
