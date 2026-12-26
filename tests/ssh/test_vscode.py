import asyncio
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from types import SimpleNamespace

import pytest

from backend.ssh.vscode import VSCodeService, VSCodeFailure, authority, find_launcher
from backend.ssh.ssh_tunnels import SSHTunnels, TunnelRequest
from backend.storage.store import Store
from backend.ssh import vscode_history


@pytest.fixture(autouse=True)
def history_paths(tmp_path, monkeypatch):
    paths = (tmp_path / 'shared #.vscdb', tmp_path / 'legacy.vscdb')
    monkeypatch.setattr(vscode_history, 'history_databases', lambda: paths)
    return paths


def write_history(path, entries):
    db = sqlite3.connect(path)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS ItemTable (key TEXT PRIMARY KEY, value TEXT)')
        db.execute("REPLACE INTO ItemTable VALUES ('history.recentlyOpenedPathsList', ?)",
                   (json.dumps(dict(entries=entries)),))
        db.commit()
    finally:
        db.close()


def test_history_matches_only_exact_ssh_folders(history_paths):
    shared, legacy = history_paths
    target = 'ssh-remote+server-a'
    prefix = 'vscode-remote://ssh-remote%2Bserver-a'
    write_history(legacy, [
        None, dict(fileUri=prefix+'/file'), dict(folderUri='file:///local'),
        dict(folderUri=prefix+'2/other'), dict(folderUri=prefix+'/wrong', remoteAuthority='other'),
        dict(folderUri=prefix+'/%00'), dict(folderUri=prefix+'/%zz'),
        dict(folderUri=prefix+'/a?query'), dict(folderUri=prefix+'/a#frag'),
        dict(folderUri=prefix+'/a%20b/%23项目%25', remoteAuthority=target),
        dict(folderUri=prefix+'/older'),
    ])
    assert vscode_history.recent_folder_uri(target) == 'vscode-remote://ssh-remote+server-a/a%20b/%23%E9%A1%B9%E7%9B%AE%25'
    write_history(shared, [])
    assert vscode_history.recent_folder_uri(target) is None
    shared.write_bytes(b'broken')
    assert vscode_history.recent_folder_uri(target) is None


def test_history_sees_live_wal_and_distinguishes_ssh_users(history_paths):
    ssh = SimpleNamespace(destination=lambda h: h['target'])
    first, second = [authority(dict(target='fixture', user=user, port=2222), ssh)
                     for user in ('alice', 'bob')]
    uri = 'vscode-remote://' + first + '/project'
    db = sqlite3.connect(history_paths[0])
    try:
        db.execute('PRAGMA journal_mode=WAL')
        write_history(history_paths[0], [dict(folderUri=uri)])
        assert vscode_history.recent_folder_uri(first) == uri
        assert vscode_history.recent_folder_uri(second) is None
    finally:
        db.close()
    assert vscode_history.recent_folder_uri(first) == uri


def test_open_tracks_final_alias_and_updated_history(history_paths):
    host = dict(id='a', target='server-a', key_path='key')
    ssh = SimpleNamespace(destination=lambda h: h['target'])
    tunnels = SimpleNamespace(host=lambda _: host, list=lambda _: [])
    calls = []

    async def alias(_):
        return 'iwb-vscode-test'

    async def launch(argv):
        calls.append(argv)

    service = VSCodeService(tunnels, ssh, launcher=lambda: ['code'], launch=launch,
                            config_export=SimpleNamespace(vscode_alias=alias))
    for folder in ('first', 'second'):
        uri = 'vscode-remote://ssh-remote+iwb-vscode-test/' + folder
        write_history(history_paths[0], [dict(folderUri='vscode-remote://ssh-remote+server-a/wrong'),
                                         dict(folderUri=uri)])
        asyncio.run(service.open('a'))
        assert calls[-1] == ['code', '--new-window', '--folder-uri', uri]


def test_history_lookup_rechecks_account(monkeypatch):
    host = dict(id='a', target='server-a')
    tunnels = SimpleNamespace(host=lambda _: host, list=lambda _: [])
    ssh = SimpleNamespace(destination=lambda h: h['target'])
    service = VSCodeService(tunnels, ssh, launcher=lambda: ['code'])

    def lookup(target):
        host['ssh_default_account_id'] = 'another'

    monkeypatch.setattr('backend.ssh.vscode.recent_folder_uri', lookup)
    with pytest.raises(VSCodeFailure) as exc:
        asyncio.run(service.open('a'))
    assert exc.value.code == 'VSCODE_TARGET_CHANGED'


def test_authority_preserves_alias_case_and_direct_host_options():
    ssh=SimpleNamespace(destination=lambda h:h['target'])
    assert authority({'target':'server-a'},ssh)=='ssh-remote+server-a'
    data=json.loads(bytes.fromhex(authority({'target':'Server-A'},ssh).removeprefix('ssh-remote+')))
    assert data=={'hostName':'Server-A'}
    data=json.loads(bytes.fromhex(authority({'target':'2001:db8::1','user':'test','port':2222,'manual':True},ssh).removeprefix('ssh-remote+')))
    assert data=={'hostName':'2001:db8::1','user':'test','port':2222}
    for target in ('-oProxyCommand=bad','host\nHost evil','host space','a/b','a\\b','a;bad'):
        with pytest.raises(VSCodeFailure):authority({'target':target},ssh)


def test_windows_launcher_resolves_cmd_without_shell(tmp_path):
    root=tmp_path/'VS Code with spaces'
    (root/'bin').mkdir(parents=True)
    (root/'resources/app/out').mkdir(parents=True)
    exe=root/'Code.exe';exe.touch()
    cli=root/'resources/app/out/cli.js';cli.touch()
    cmd=root/'bin/code.cmd';cmd.touch()
    launch=find_launcher(platform='win32',which=lambda name:str(cmd),environ={})
    assert launch==[str(exe),str(cli)]
    with pytest.raises(VSCodeFailure):find_launcher(platform='linux',which=lambda name:None,environ={})


def test_windows_versioned_install_uses_cmd_referenced_cli(tmp_path):
    root=tmp_path/'VS Code';(root/'bin').mkdir(parents=True)
    version=root/'261c84cb1e/resources/app/out';version.mkdir(parents=True)
    (root/'Code.exe').touch();(version/'cli.js').touch()
    cmd=root/'bin/code.cmd'
    cmd.write_text('"%~dp0..\\Code.exe" "%~dp0..\\261c84cb1e\\resources\\app\\out\\cli.js" %*',encoding='utf-8')
    assert find_launcher(platform='win32',which=lambda name:str(cmd),environ={})==[str(root/'Code.exe'),str(version/'cli.js')]


def test_prepare_selected_tunnels_and_launch_gate(tmp_path):
    async def run():
        store=Store(tmp_path/'test.db')
        hosts=[dict(id='a',target='server-a'),dict(id='b',target='server-b')]
        ssh=SimpleNamespace(destination=lambda h:h['target'])
        tunnels=SSHTunnels(store,ssh,hosts,None)
        old=dict(id='old',host_id='a',name='Old',direction='remote',local_port=1,remote_port=2,auto_reconnect=True,auto_start=False)
        tunnels.rules.append(old)
        selected=tunnels.create('a',TunnelRequest(name='Proxy',local_port=7890,remote_port=18899,before_vscode=True))
        tunnels.create('b',TunnelRequest(name='Other host',local_port=7890,remote_port=18899,before_vscode=True))
        calls=[];started=[]
        async def start(host_id,rule_id): started.append((host_id,rule_id));tunnels.state(rule_id,'connecting')
        tunnels.start=start
        async def launch(argv):calls.append(argv)
        service=VSCodeService(tunnels,ssh,launcher=lambda:['code'],launch=launch)
        try:
            prepared=await service.prepare('a')
            assert started==[('a',selected['id'])]
            assert [r['id'] for r in prepared['tunnels']]==[selected['id']]
            with pytest.raises(VSCodeFailure) as exc:await service.open('a')
            assert exc.value.code=='TUNNEL_NOT_READY' and not calls
            tunnels.state(selected['id'],'connected')
            await service.open('a')
            assert calls==[['code','--new-window','--remote','ssh-remote+server-a']]
            tunnels.state(selected['id'],'error','bind rejected')
            await service.open('a',skip_tunnels=True,expected_authority='ssh-remote+server-a')
            assert len(calls)==2
            hosts.clear()
            with pytest.raises(ValueError):await service.open('a',skip_tunnels=True,expected_authority='ssh-remote+server-a')
        finally:await tunnels.close();store.db.close()
    asyncio.run(run())


def test_missing_editor_does_not_start_tunnels(tmp_path):
    async def run():
        store=Store(tmp_path/'missing.db')
        tunnels=SSHTunnels(store,None,[dict(id='a',target='server-a')],None)
        tunnels.create('a',TunnelRequest(name='Proxy',local_port=7890,remote_port=18899,before_vscode=True))
        def missing():raise VSCodeFailure('VSCODE_NOT_FOUND','missing')
        service=VSCodeService(tunnels,SimpleNamespace(destination=lambda h:h['target']),launcher=missing)
        try:
            with pytest.raises(VSCodeFailure):await service.prepare('a')
            assert not tunnels.tasks
        finally:await tunnels.close();store.db.close()
    asyncio.run(run())


def test_old_rules_default_to_no_vscode_prerequisite(tmp_path):
    store=Store(tmp_path/'old.db')
    store.save('ssh_tunnels',[dict(id='old',host_id='a',name='Old',direction='remote',local_port=1,remote_port=2,auto_reconnect=True,auto_start=False)])
    manager=SSHTunnels(store,None,[{'id':'a'}],None)
    assert manager.list('a')[0]['before_vscode'] is False
    store.db.close()


def test_routes_recheck_readiness_and_target_without_launching_external_app(tmp_path):
    from backend.app import create_app
    from fastapi.testclient import TestClient
    app=create_app(tmp_path,start_poll=False)
    host=dict(id='a',target='server-a');app.state.hosts.append(host)
    service=app.state.vscode;calls=[]
    service.launcher=lambda:['fixture-code']
    async def launch(argv):calls.append(argv)
    service.launch=launch
    manager=app.state.ssh_tunnels
    rule=manager.create('a',TunnelRequest(name='Proxy',local_port=7890,remote_port=18899,before_vscode=True))
    async def start(host_id,rule_id):manager.state(rule_id,'connecting')
    manager.start=start
    headers={'X-IWB':'1'};path='/api/hosts/a/vscode'
    with TestClient(app) as client:
        assert client.post(path+'/open',json={}).status_code==403
        prepared=client.post(path+'/prepare',headers=headers).json()
        assert prepared['tunnels'][0]['status']=='connecting'
        response=client.post(path+'/open',headers=headers,json={})
        assert response.status_code==409 and response.json()['detail']['code']=='TUNNEL_NOT_READY'
        assert not calls
        manager.state(rule['id'],'connected')
        host['target']='server-b'
        changed=client.post(path+'/open',headers=headers,json={'expected_authority':prepared['authority']})
        assert changed.json()['detail']['code']=='VSCODE_TARGET_CHANGED' and not calls
        assert client.post(path+'/open',headers=headers,json={'skip_tunnels':True,'expected_authority':prepared['authority']}).status_code==409
        assert not calls
        assert client.post(path+'/open',headers=headers,json={'skip_tunnels':True,'expected_authority':'ssh-remote+server-b'}).json()['launched']
        assert calls==[['fixture-code','--new-window','--remote','ssh-remote+server-b']]


def test_cli_launch_uses_safe_environment_and_checks_exit(monkeypatch):
    import backend.ssh.vscode as module
    async def run():
        captured=[]
        class Process:
            returncode=0
            async def wait(self):return self.returncode
        async def spawn(*args,**kwargs):captured.append((args,kwargs));return Process()
        monkeypatch.setattr(module.asyncio,'create_subprocess_exec',spawn)
        monkeypatch.setenv('VSCODE_IPC_HOOK_CLI','stale-ipc-endpoint')
        monkeypatch.setenv('VSCODE_DEV','1')
        await module.launch_cli(['code','--new-window','--remote','ssh-remote+fixture'])
        args,kwargs=captured[0]
        assert args[-1]=='ssh-remote+fixture' and 'shell' not in kwargs
        assert 'VSCODE_IPC_HOOK_CLI' not in kwargs['env']
        assert 'VSCODE_DEV' not in kwargs['env']
        if module.sys.platform=='win32':assert kwargs['env']['ELECTRON_RUN_AS_NODE']=='1'
        Process.returncode=1
        with pytest.raises(VSCodeFailure) as exc:await module.launch_cli(['code'])
        assert exc.value.code=='VSCODE_LAUNCH_FAILED'
    asyncio.run(run())


def test_prepare_collision_retains_expected_target_for_explicit_skip(tmp_path):
    async def run():
        store=Store(tmp_path/'conflict.db')
        tunnels=SSHTunnels(store,None,[dict(id='a',target='server-a')],None)
        tunnels.create('a',TunnelRequest(name='Proxy',local_port=7890,remote_port=18899,before_vscode=True))
        async def start(*args):raise ValueError('conflict')
        tunnels.start=start
        service=VSCodeService(tunnels,SimpleNamespace(destination=lambda h:h['target']),launcher=lambda:['code'])
        try:
            with pytest.raises(VSCodeFailure) as exc:await service.prepare('a')
            assert exc.value.code=='TUNNEL_START_FAILED'
            assert exc.value.expected_authority=='ssh-remote+server-a'
        finally:await tunnels.close();store.db.close()
    asyncio.run(run())


@pytest.mark.skipif(not shutil.which('ssh'), reason='OpenSSH required')
@pytest.mark.parametrize('system_defaults', [False, True])
def test_connect_prepares_vscode_key_and_existing_hosts_get_it_on_open(tmp_path, monkeypatch, system_defaults):
    from fastapi.testclient import TestClient
    from backend.app import create_app
    from backend.ssh import ssh_config_export

    app = create_app(tmp_path / 'data', start_poll=False)
    ssh = app.state.ssh
    config = tmp_path / '.ssh' / 'config'
    config.parent.mkdir()
    original = b'Host jump fixture\n    HostName 192.0.2.11\n'
    config.write_bytes(original)
    if system_defaults:
        system_config = tmp_path / 'ssh_config'
        system_config.write_text('Host *\n    SendEnv LANG LC_*\n', encoding='utf-8')
        if os.name == 'nt':
            # OpenSSH rejects Include files inheriting pytest's OWNER RIGHTS ACE.
            # Cover the replacement config created by the exporter as well.
            user = subprocess.check_output(['whoami'], text=True).strip()
            for path, grant in ((config.parent, ':(OI)(CI)F'), (system_config, ':F')):
                subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', user + grant],
                               capture_output=True, check=True)
        default_config = tmp_path / 'combined_config'
        resolve = ssh.config_details

        async def config_details(options, target):
            # Model OpenSSH's automatic system lookup with isolated config files.
            if '-F' not in options:
                default_config.write_text(
                    f'Include "{config}"\nHost *\n    Include "{system_config}"\n', encoding='utf-8',
                )
                options = ['-F', str(default_config), *options]
            return await resolve(options, target)

        monkeypatch.setattr(Path, 'home', lambda: tmp_path)
        monkeypatch.setattr(ssh_config_export, 'MACOS_SYSTEM_CONFIG', system_config)
        monkeypatch.setattr(ssh, 'config_details', config_details)
    else:
        app.state.ssh_config_export.config = config
    key_path = tmp_path / 'key with spaces'
    key_path.touch()

    async def connect(host, password, provision):
        assert provision
        host['key_path'] = str(key_path)
        return dict(auth='key', message='test connection')

    async def run(*args, **kwargs):
        return 255, '', 'synthetic probe failure'

    calls = []
    async def launch(argv):
        calls.append(argv)

    ssh.connect, ssh.run = connect, run
    service = app.state.vscode
    service.launcher, service.launch = lambda: ['fixture-code'], launch
    headers = {'X-IWB': '1'}
    with TestClient(app) as client:
        result = client.post('/api/connect', headers=headers, json=dict(
            target='192.0.2.10', user='tester', manual=True, port=2222,
            password='test-password', provision=True,
        ))
        assert result.status_code == 200
        host_id = result.json()['host_id']
        added = config.read_bytes()
        assert added.startswith(original) and b'Host iwb-vscode-' in added
        assert b'Include' not in added

        # This also models a host added by an older Workbench version.
        config.write_bytes(original)
        path = f'/api/hosts/{host_id}/vscode'
        prepared = client.post(path + '/prepare', headers=headers).json()
        opened = client.post(path + '/open', headers=headers, json={
            'expected_authority': prepared['authority'],
        })
        assert opened.json() == {'launched': True}
        assert config.read_bytes() == added
        alias = calls[-1][-1].removeprefix('ssh-remote+')
        assert alias.startswith('iwb-vscode-')
        options = [] if system_defaults else ['-F', str(config)]
        details = client.portal.call(ssh.config_details, options, alias)
        assert (details['hostname'], details['user'], details['port']) == ('192.0.2.10', 'tester', '2222')
        assert details['identityfile'] == [str(key_path)]
        assert details['identitiesonly'] == 'yes'
        if system_defaults:
            assert details['sendenv'] == ['LANG', 'LC_*']
        assert client.post(path + '/open', headers=headers, json={}).json() == {'launched': True}
        assert calls[-1][-1] == 'ssh-remote+' + alias
        assert config.read_bytes() == added

        # If an existing rule shadows the alias, keep using the original target.
        conflict = b'Host iwb-vscode-*\n    HostName 192.0.2.99\n'
        config.write_bytes(conflict + added)
        assert client.post(path + '/open', headers=headers, json={}).json() == {'launched': True}
        assert calls[-1][-1] == prepared['authority']
        assert config.read_bytes() == conflict + added

        # A machine whose key has gone missing still opens through Remote - SSH.
        key_path.unlink()
        config.write_bytes(original)
        assert client.post(path + '/open', headers=headers, json={}).json() == {'launched': True}
        assert calls[-1][-1] == prepared['authority']
        assert config.read_bytes() == original
