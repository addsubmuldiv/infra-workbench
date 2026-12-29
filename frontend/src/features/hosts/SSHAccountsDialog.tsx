import React, {useEffect, useRef, useState} from 'react';
import {Copy, Eye, EyeOff, KeyRound, Plus} from 'lucide-react';
import {t, useLocale} from '../../shared/i18n';
import {ModalDialog} from '../../shared/ModalDialog';
import {sshAccountUrl, sshLoginRequest, type SSHLogin, type SSHLoginSettings} from './sshLogins';
import './sshAccounts.css';

type Account = SSHLogin & {password_saved: boolean | null; can_remember: boolean; error?: string | null};
type Settings = Omit<SSHLoginSettings, 'accounts'> & {accounts: Account[]};
type Edit = {kind: 'add'} | {kind: 'password' | 'remove' | 'forget'; account: Account};
type LoginDetails = {hostname: string; port: number; user: string; password: string};

function connectionText(login: LoginDetails) {
  return [
    t('地址', 'Host') + ': ' + login.hostname,
    t('端口', 'Port') + ': ' + login.port,
    t('账号', 'Username') + ': ' + login.user,
    t('密码', 'Password') + ': ' + login.password,
  ].join('\n');
}

async function copyLogin(text: Promise<string>) {
  try {
    if (typeof ClipboardItem !== 'undefined' && navigator.clipboard?.write) {
      // WebKit requires starting the clipboard write during the click itself.
      const blob = text.then(value => new Blob([value], {type: 'text/plain'}));
      await Promise.all([blob, navigator.clipboard.write([new ClipboardItem({'text/plain': blob})])]);
    } else {
      const value = await text;
      await navigator.clipboard.writeText(value);
    }
  } catch {
    // Preserve errors from the credential store, never echo clipboard contents.
    await text;
    throw new Error(t('复制失败，请检查剪贴板权限。', 'Copy failed. Check clipboard permissions.'));
  }
}

function label(account: SSHLogin) {
  return account.user ?? t('使用 SSH 配置账号', 'Use SSH config user');
}

export function SSHAccountsDialog({host, close, updated}: {
  host: {id: string; target: string};
  close: () => void;
  updated: () => Promise<void>;
}) {
  useLocale();
  const [settings, setSettings] = useState<Settings>();
  const [machine, setMachine] = useState('');
  const [interactive, setInteractive] = useState('');
  const [edit, setEdit] = useState<Edit>();
  const [user, setUser] = useState('');
  const [password, setPassword] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [revealed, setRevealed] = useState<{id: string; password: string}>();
  const [copied, setCopied] = useState<{id: string; message: string}>();
  const request = useRef(0);
  const base = '/api/hosts/' + encodeURIComponent(host.id);
  const endpoint = base + '/ssh-accounts';

  useEffect(() => {
    let active = true;
    sshLoginRequest<Settings>(endpoint).then(value => {
      if (!active) return;
      setSettings(value);
      setMachine(value.default_account_id);
      setInteractive(value.interactive_account_id ?? '');
    }).catch(err => {if (active) setError(String(err.message ?? err))});
    return () => {active = false};
  }, [endpoint]);

  useEffect(() => {
    function hide() {
      request.current++;
      setRevealed(undefined);
    }
    window.addEventListener('blur', hide);
    document.addEventListener('visibilitychange', hide);
    return () => {
      request.current++;
      window.removeEventListener('blur', hide);
      document.removeEventListener('visibilitychange', hide);
    };
  }, []);

  useEffect(() => {
    if (!revealed) return;
    const timer = window.setTimeout(() => setRevealed(undefined), 15000);
    return () => window.clearTimeout(timer);
  }, [revealed]);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(undefined), 3000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  function startEdit(next?: Edit) {
    setRevealed(undefined);
    setCopied(undefined);
    setEdit(next);
    setUser('');
    setPassword('');
    setError('');
  }

  async function act(operation: () => Promise<void>) {
    if (pending) return;
    setRevealed(undefined);
    setCopied(undefined);
    setPending(true);
    setError('');
    try { await operation() }
    catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setPending(false) }
  }

  function accessLogin(id: string, action: 'show' | 'password' | 'connection') {
    void act(async () => {
      const current = ++request.current;
      const login = sshLoginRequest<LoginDetails>(endpoint + '/' + encodeURIComponent(id) + '/reveal', 'POST');
      if (action === 'show') {
        const {password} = await login;
        if (current === request.current) setRevealed({id, password});
        return;
      }
      const text = login.then(value => {
        if (current !== request.current) throw new Error(t('已取消复制', 'Copy cancelled'));
        return action === 'password' ? value.password : connectionText(value);
      });
      await copyLogin(text);
      setCopied({id, message: action === 'password' ? t('密码已复制', 'Password copied') : t('已复制连接信息（含密码）', 'Connection details copied with password')});
    });
  }

  function savePreferences() {
    void act(async () => {
      await sshLoginRequest(endpoint + '/preferences', 'PUT', {
        default_account_id: machine,
        interactive_account_id: interactive || null,
      });
      await updated();
      close();
    });
  }

  function saveAccount(event: React.FormEvent) {
    event.preventDefault();
    if (!edit || !settings) return;
    void act(async () => {
      if (edit.kind === 'add') {
        await sshLoginRequest(endpoint, 'POST', {user: user.trim(), password});
      } else if (edit.kind === 'remove') {
        await sshLoginRequest(endpoint + '/' + encodeURIComponent(edit.account.id), 'DELETE');
      } else {
        const path = sshAccountUrl(base + '/ssh-password', edit.account.id);
        if (edit.kind === 'password') await sshLoginRequest(path, 'POST', {password});
        else await sshLoginRequest(path, 'DELETE');
      }
      startEdit();
      const saved = await sshLoginRequest<Settings>(endpoint);
      setSettings(saved);
      if (!saved.accounts.some(account => account.id === machine)) setMachine(saved.default_account_id);
      if (interactive && !saved.accounts.some(account => account.id === interactive)) {
        setInteractive(saved.interactive_account_id ?? '');
      }
      await updated();
    });
  }

  const listed = settings?.accounts ?? [];
  const chosenDefault = listed.find(account => account.id === machine);
  const missingInteractive = interactive && !listed.some(account => account.id === interactive);
  const add = edit?.kind === 'add';
  const changePassword = edit?.kind === 'password';
  const writePassword = add || changePassword;
  const canRemember = listed.some(account => account.can_remember);
  const explanation = edit?.kind === 'remove'
    ? t('移除此账号及保存的 SSH 密码？', 'Remove this account and its saved SSH password?')
    : t('删除此账号保存的 SSH 密码？', 'Delete the saved SSH password for this account?');

  return <ModalDialog className="modal ssh-accounts-modal" labelledBy="ssh-accounts-title"
    onDismiss={() => {if (!pending) close()}}>
    <div className="modal-header">
      <h2 id="ssh-accounts-title">{host.target} · {t('SSH 账号', 'SSH accounts')}</h2>
      <div className="ssh-account-actions">
        <button type="button" className="secondary" onClick={close} disabled={pending}>{t('取消', 'Cancel')}</button>
        <button type="button" className="primary" onClick={savePreferences} disabled={pending || !settings || !!edit}>{t('保存', 'Save')}</button>
      </div>
    </div>
    {!settings && !error && <p role="status">{t('正在读取 SSH 账号…', 'Loading SSH accounts…')}</p>}
    {settings && <>
      <div className="ssh-account-preferences">
        <label className="form-label">
          {t('机器默认账号', 'Machine default account')}
          <select data-dialog-focus value={machine} onChange={event => setMachine(event.target.value)} disabled={pending}>
            {listed.map(account => <option key={account.id} value={account.id}>{label(account)}</option>)}
          </select>
          <small>{t('用于助手、资源采集和新建隧道', 'Used for the assistant, monitoring, and new tunnels')}</small>
        </label>
        <label className="form-label">
          {t('终端与文件', 'Terminal and files')}
          <select value={interactive} onChange={event => setInteractive(event.target.value)} disabled={pending}>
            {missingInteractive && <option value={interactive} disabled>{t('账号已删除，请重新选择', 'Account removed. Choose another account.')}</option>}
            <option value="">{t('跟随机器默认账号', 'Use machine default')}{chosenDefault ? ' (' + label(chosenDefault) + ')' : ''}</option>
            {listed.map(account => <option key={account.id} value={account.id}>{label(account)}</option>)}
          </select>
          <small>{t('用于新开的终端和文件窗口', 'Used for new terminal and file windows')}</small>
        </label>
      </div>
      <div className="ssh-account-list-heading">
        <strong>{t('已保存账号', 'Saved accounts')}</strong>
        <button type="button" className="secondary compact" disabled={pending || !canRemember} onClick={() => startEdit({kind: 'add'})}>
          <Plus size={15}/>{t('添加账号', 'Add account')}
        </button>
      </div>
      <ul className="ssh-account-list">
        {listed.map(account => <li key={account.id}>
          <div className="ssh-account-name">
            <strong>{label(account)}</strong>
            <small>{account.password_saved === true ? t('密码已保存', 'Password saved') : account.password_saved === false
              ? t('未保存密码', 'No saved password') : t('未能读取密码状态', 'Password status unavailable')}</small>
          </div>
          <div className="ssh-account-actions">
            <button type="button" className="secondary compact" disabled={pending || !account.can_remember} onClick={() => startEdit({kind: 'password', account})}>
              <KeyRound size={14}/>{account.password_saved ? t('改密码', 'Change saved password') : t('保存密码', 'Save password')}
            </button>
            {account.password_saved && <button type="button" className="secondary compact" disabled={pending} onClick={() => startEdit({kind: 'forget', account})}>
              {t('清除密码', 'Forget password')}
            </button>}
            {account.id !== settings.default_account_id && <button type="button" className="secondary compact" disabled={pending} onClick={() => startEdit({kind: 'remove', account})}>
              {t('移除账号', 'Remove account')}
            </button>}
          </div>
          {account.password_saved && <div className="ssh-account-access">
            <button type="button" className="icon-button" disabled={pending || !!edit}
              title={revealed?.id === account.id ? t('隐藏密码', 'Hide password') : t('显示密码 15 秒', 'Show password for 15 seconds')}
              aria-label={(revealed?.id === account.id ? t('隐藏密码', 'Hide password') : t('显示密码', 'Show password')) + ' · ' + label(account)}
              onClick={() => revealed?.id === account.id ? setRevealed(undefined) : accessLogin(account.id, 'show')}>
              {revealed?.id === account.id ? <EyeOff size={16}/> : <Eye size={16}/>}
            </button>
            {revealed?.id === account.id && <code dir="ltr">{revealed.password}</code>}
            <button type="button" className="text-button" disabled={pending || !!edit} onClick={() => accessLogin(account.id, 'password')}>
              <Copy size={14}/>{t('复制密码', 'Copy password')}
            </button>
            <button type="button" className="text-button" disabled={pending || !!edit} onClick={() => accessLogin(account.id, 'connection')}>
              <Copy size={14}/>{t('复制连接信息（含密码）', 'Copy connection details with password')}
            </button>
            {copied?.id === account.id && <small role="status">{copied.message}</small>}
          </div>}
        </li>)}
      </ul>
      {listed.some(account => account.password_saved) && <p className="subtle">
        {t('连接信息包含地址、端口、账号和密码。复制后，密码可能保留在剪贴板历史中。', 'Connection details include the host, port, username and password. Copied passwords may remain in clipboard history.')}
      </p>}
      {!canRemember && <p className="subtle">{t('此系统暂不支持保存 SSH 密码。', 'Saving SSH passwords is unavailable on this system.')}</p>}
    </>}
    {edit && <form className="ssh-account-editor" onSubmit={saveAccount}>
      <strong>{add ? t('添加账号', 'Add account') : label(edit.account)}</strong>
      {add && <label className="form-label">{t('用户名', 'Username')}
        <input value={user} onChange={event => setUser(event.target.value)} required maxLength={100} autoComplete="off" disabled={pending}/>
      </label>}
      {writePassword ? <label className="form-label">{t('SSH 登录密码', 'SSH login password')}
        <input type="password" value={password} onChange={event => setPassword(event.target.value)} required maxLength={2048} autoComplete="off" disabled={pending}/>
      </label> : <p>{explanation}</p>}
      <div className="modal-footer">
        <button type="button" className="secondary" disabled={pending} onClick={() => startEdit()}>{t('返回', 'Back')}</button>
        <button type="submit" className="primary" disabled={pending}>{writePassword ? t('验证并保存', 'Verify and save') : t('确认删除', 'Confirm removal')}</button>
      </div>
    </form>}
    {error && <p className="connection-error" role="alert">{error}</p>}
  </ModalDialog>;
}
