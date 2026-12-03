import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app import create_app
from backend.terminal.terminal import TerminalTickets, NativeTerminal, terminal_arguments


def test_tickets_are_short_lived_single_use_and_bound_to_host_and_origin():
    now=[100.0]
    tickets=TerminalTickets(clock=lambda:now[0])
    token=tickets.issue('one','http://localhost:8765')
    assert not tickets.consume(token,'two','http://localhost:8765')
    assert not tickets.consume(token,'one','http://evil.example')
    token=tickets.issue('one','http://localhost:8765')
    assert tickets.consume(token,'one','http://localhost:8765')
    assert not tickets.consume(token,'one','http://localhost:8765')
    token=tickets.issue('one','http://localhost:8765')
    now[0]+=31
    assert not tickets.consume(token,'one','http://localhost:8765')


def test_native_arguments_keep_ssh_config_and_force_an_interactive_terminal(tmp_path):
    from backend.ssh.ssh import SSHService
    service=SSHService(tmp_path/'data')
    host=dict(id='h',target='example-via-jump',user=None,port=None)
    args=terminal_arguments(service,host)
    assert '-T' not in args and '-tt' in args
    assert 'StrictHostKeyChecking=yes' in args and 'ClearAllForwardings=yes' in args
    assert args[-1]=='example-via-jump'
    assert 'EscapeChar=none' in args
    assert 'BatchMode=no' in args
    assert 'BatchMode=yes' not in args
    assert 'BatchMode=yes' in service.arguments(host)


@pytest.mark.parametrize('windows_pty',[None,dict(backend='conpty',buildNumber=26100)])
def test_web_terminal_requires_same_origin_single_use_ticket_and_closes_only_its_channel(tmp_path,windows_pty):
    app=create_app(tmp_path,start_poll=False)
    app.state.hosts.append(dict(id='one',target='example',auth='key'))
    class Channel:
        def __init__(self):
            self.queue=asyncio.Queue(); self.closed=False; self.size=None; self.sizes=[]
            self.windows_pty=windows_pty
        async def read(self): return await self.queue.get()
        async def write(self,data): await self.queue.put('echo:'+data)
        async def resize(self,cols,rows): self.size=(cols,rows); self.sizes.append(self.size)
        async def close(self): self.closed=True
    channel=Channel()
    async def open_channel(host,cols,rows):
        assert host['id']=='one'
        return channel
    app.state.terminals.open_channel=open_channel
    with TestClient(app) as client:
        path='/api/hosts/one/terminal-ticket'
        assert client.post(path).status_code==403
        assert client.post(path,headers={'X-IWB':'1','Origin':'http://evil.example'}).status_code==403
        ticket=client.post(path,headers={'X-IWB':'1'}).json()['ticket']
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/api/terminal/one',subprotocols=['iwb-terminal',ticket],headers={'Origin':'http://evil.example'}): pass
        ticket=client.post(path,headers={'X-IWB':'1'}).json()['ticket']
        with client.websocket_connect('/api/terminal/one',subprotocols=['iwb-terminal',ticket],headers={'Origin':'http://testserver'}) as socket:
            socket.send_json(dict(type='resize',cols=112,rows=32))
            ready=socket.receive_json()
            assert ready==dict(type='ready',**({'windowsPty':windows_pty} if windows_pty else {}))
            socket.send_json(dict(type='resize',cols=112,rows=32))
            socket.send_json(dict(type='input',data='中文路径\r'))
            assert socket.receive_json()==dict(type='output',data='echo:中文路径\r')
            socket.send_json(dict(type='ack'))
            socket.send_json(dict(type='resize',cols=120,rows=36))
            socket.send_json(dict(type='resize',cols=120,rows=36))
            socket.send_json(dict(type='close'))
            assert socket.receive_json()['type']=='exit'
        assert channel.closed and channel.size==(120,36)
        assert channel.sizes==[(120,36)]
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/api/terminal/one',subprotocols=['iwb-terminal',ticket],headers={'Origin':'http://testserver'}): pass
        assert not app.state.terminals.active


def test_oversized_input_is_rejected_without_ending_the_session(tmp_path):
    app=create_app(tmp_path,start_poll=False)
    app.state.hosts.append(dict(id='one',target='example',auth='key'))
    class Channel:
        def __init__(self): self.queue=asyncio.Queue(); self.closed=False
        async def read(self): return await self.queue.get()
        async def write(self,data): await self.queue.put(data)
        async def resize(self,*size): pass
        async def close(self): self.closed=True
    channel=Channel()
    async def open_channel(*args): return channel
    app.state.terminals.open_channel=open_channel
    with TestClient(app) as client:
        ticket=client.post('/api/hosts/one/terminal-ticket',headers={'X-IWB':'1'}).json()['ticket']
        with client.websocket_connect('/api/terminal/one',subprotocols=['iwb-terminal',ticket],headers={'Origin':'http://testserver'}) as socket:
            socket.send_json(dict(type='resize',cols=100,rows=24))
            assert socket.receive_json()['type']=='ready'
            socket.send_json(dict(type='input',data='x'*17000))
            assert socket.receive_json()['type']=='warning'
            assert not channel.closed
            socket.send_json(dict(type='input',data='still-connected'))
            assert socket.receive_json()==dict(type='output',data='still-connected')
            socket.send_json(dict(type='close'))
            assert socket.receive_json()['type']=='exit'
        assert channel.closed


@pytest.mark.skipif(os.name!='nt',reason='Windows native PTY')
def test_native_pty_roundtrip_resize_and_close_uses_only_its_own_process():
    async def scenario():
        terminal=await NativeTerminal.spawn(['powershell.exe','-NoLogo','-NoProfile','-Command',"Write-Output 'PTY-READY'; $v = Read-Host; Write-Output ('PTY-REPLY:'+$v)"],100,24)
        assert terminal.windows_pty==dict(backend='conpty',buildNumber=sys.getwindowsversion().build)
        await terminal.resize(120,32)
        output=''
        async def read_until_reply():
            nonlocal output
            sent=False
            while 'PTY-REPLY:iwb-terminal-test' not in output:
                chunk=await terminal.read()
                if not chunk: raise AssertionError('PTY exited before replying: '+repr(output))
                output+=chunk
                if '\x1b[6n' in chunk: await terminal.write('\x1b[1;1R')
                if not sent and 'PTY-READY' in output:
                    await terminal.write('iwb-terminal-test\r')
                    sent=True
        try:
            await asyncio.wait_for(read_until_reply(),10)
        finally:
            await terminal.close()
        assert terminal.closed
    asyncio.run(scenario())


@pytest.mark.skipif(os.name!='nt',reason='Windows native PTY')
def test_native_pty_preserves_argument_boundaries_without_duplicating_executable():
    async def scenario():
        term=await NativeTerminal.spawn([sys.executable,'-u','-c',"import sys; print('ARGV-OK:'+repr(sys.argv[1:]),flush=True)",'literal space'],100,24)
        output=''
        async def receive():
            nonlocal output
            while 'ARGV-OK:' not in output:
                chunk=await term.read()
                if not chunk: raise AssertionError(repr(output))
                output+=chunk
                if '\x1b[6n' in chunk: await term.write('\x1b[1;1R')
        try:
            await asyncio.wait_for(receive(),10)
            assert "['literal space']" in output
        finally: await term.close()
    asyncio.run(scenario())


@pytest.mark.skipif(os.name!='nt',reason='Windows native PTY')
def test_native_pty_advertises_xterm_without_changing_parent_environment(monkeypatch):
    monkeypatch.setenv('TERM','dumb')
    monkeypatch.setenv('IWB_PTY_TEST','preserved value')
    async def scenario():
        code="import os; print('ENV:'+os.environ.get('TERM','')+'|'+os.environ.get('IWB_PTY_TEST',''),flush=True)"
        term=await NativeTerminal.spawn([sys.executable,'-u','-c',code],100,24)
        output=''
        async def receive():
            nonlocal output
            while 'ENV:' not in output:
                chunk=await term.read()
                if not chunk: raise AssertionError(repr(output))
                output+=chunk
                if '\x1b[6n' in chunk: await term.write('\x1b[1;1R')
        try:
            await asyncio.wait_for(receive(),10)
            assert 'ENV:xterm-256color|preserved value' in output
            assert os.environ['TERM']=='dumb'
        finally: await term.close()
    asyncio.run(scenario())


def test_password_connection_can_open_and_resize_a_pty_without_closing_monitor_transport(tmp_path):
    import asyncssh
    from backend.ssh.ssh import SSHService
    from backend.terminal.terminal import TerminalManager
    async def scenario():
        class Server(asyncssh.SSHServer):
            def begin_auth(self,username): return True
            def password_auth_supported(self): return True
            def validate_password(self,username,password): return password=='synthetic-terminal-test'
        async def process(proc):
            if proc.command:
                proc.stdout.write('monitor-still-connected')
                proc.exit(0)
                return
            assert proc.term_type=='xterm-256color'
            proc.stdout.write('PTY-READY')
            try:
                while True:
                    line=await proc.stdin.readline()
                    if not line: break
                    proc.stdout.write('size:'+str(proc.term_size[:2])+' '+line)
            except asyncssh.TerminalSizeChanged: pass
            finally: proc.exit(0)
        key=asyncssh.generate_private_key('ssh-ed25519')
        listener=await asyncssh.create_server(Server,'127.0.0.1',0,server_host_keys=[key],process_factory=process)
        known=tmp_path/'known_hosts'
        known.write_text('[127.0.0.1]:'+str(listener.get_port())+' '+key.export_public_key().decode())
        ssh=SSHService(tmp_path/'data',known_hosts=known)
        host=dict(id='password',target='127.0.0.1',user='tester',port=listener.get_port(),manual=True)
        try:
            await ssh.connect(host,'synthetic-terminal-test')
            manager=TerminalManager(ssh)
            channel=await manager.open_channel(host,100,24)
            assert await asyncio.wait_for(channel.read(),3)=='PTY-READY'
            await channel.write('hello\n')
            async def reply():
                output=''
                while 'size:(100, 24) hello' not in output:
                    chunk=await channel.read()
                    assert chunk,output
                    output+=chunk
                return output
            assert 'size:(100, 24) hello' in await asyncio.wait_for(reply(),3)
            await channel.resize(120,32)
            await channel.close()
            code,out,_=await ssh.run(host,'printf test')
            assert code==0 and out=='monitor-still-connected'
            assert not ssh.sessions['password'].is_closed()
        finally:
            await ssh.close(); listener.close(); await listener.wait_closed()
    asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['session-limit', 'pty-denied'])
def test_terminal_handles_channel_rejection_without_interrupting_collection(tmp_path, monkeypatch, failure):
    import asyncssh
    from backend.ssh.ssh import SSHService
    from backend.terminal.terminal import TerminalManager
    from backend.terminal.terminal_posix import PosixTerminal

    async def scenario():
        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return False

            def session_requested(self):
                if probe_started.is_set() and failure == 'session-limit':
                    raise asyncssh.ChannelOpenError(asyncssh.OPEN_CONNECT_FAILED, 'open failed')
                return ProbeSession()

        class ProbeSession(asyncssh.SSHServerSession):
            def exec_requested(self, command):
                return command == 'monitor # IWB_MONITOR'

            def pty_requested(self, term_type, term_size, term_modes):
                return False

            def connection_made(self, channel):
                self.channel = channel

            def session_started(self):
                self.channel.write('probe-running\n')
                probe_started.set()

            def eof_received(self):
                self.channel.exit(0)
                return True

        probe_started = asyncio.Event()
        key = asyncssh.generate_private_key('ssh-ed25519')
        listener = await asyncssh.create_server(Server, '127.0.0.1', 0, server_host_keys=[key])
        port = listener.get_port()
        known = tmp_path / 'known_hosts'
        known.write_bytes(f'[127.0.0.1]:{port} '.encode() + key.export_public_key())
        host = dict(id='monitor', target='127.0.0.1', user='tester', port=port, manual=True, auth='key')
        config = dict(hostname=host['target'], user=host['user'], port=str(port))
        ssh = SSHService(tmp_path / 'data', known_hosts=known)
        monitor = await asyncssh.connect(host['target'], port=port, username=host['user'],
                                         known_hosts=str(known), config=None)
        ssh.sessions[host['id']] = monitor
        ssh.monitor_sessions.add(host['id'])
        ssh.connection_configs[monitor] = config
        native_channel = object()
        native_calls = []

        async def spawn(args, cols, rows):
            native_calls.append((args, cols, rows))
            return native_channel

        monkeypatch.setattr(NativeTerminal if os.name == 'nt' else PosixTerminal, 'spawn', spawn)
        try:
            probe = await monitor.create_process('monitor # IWB_MONITOR')
            assert await asyncio.wait_for(probe.stdout.readline(), 3) == 'probe-running\n'
            manager = TerminalManager(ssh)
            if failure == 'session-limit':
                channel = await manager.open_channel(host, 100, 24, command='exec test-shell', config=config)
                assert channel is native_channel
                [(args, cols, rows)] = native_calls
                assert 'ControlPath=none' in args and 'StrictHostKeyChecking=yes' in args
                assert args[-2:] == ['127.0.0.1', 'exec test-shell']
                assert (cols, rows) == (100, 24)
            else:
                with pytest.raises(ValueError, match='服务器拒绝分配 SSH 伪终端'):
                    await manager.open_channel(host, 100, 24, config=config)
                assert native_calls == []
            assert ssh.sessions[host['id']] is monitor and not monitor.is_closed()
            probe.stdin.write_eof()
            assert (await probe.wait(timeout=3)).exit_status == 0
        finally:
            await ssh.close()
            listener.close()
            await listener.wait_closed()

    asyncio.run(scenario())
