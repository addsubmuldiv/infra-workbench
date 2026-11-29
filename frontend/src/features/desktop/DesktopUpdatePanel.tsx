import {lazy,Suspense,useEffect,useSyncExternalStore} from 'react';
import {t,useLocale} from '../../shared/i18n';
import {isDemo} from '../onboarding/demoBootstrap';
import {workspaceStorage} from '../../workspace/workspaceState';
import {canRestartForUpdate,createDesktopUpdater,nativeUpdateBridge,RELEASES_URL} from './desktopUpdates';
import {canSwitchEdition} from './useEditionSwitchGuard';
import './desktopUpdates.css';
declare const __IWB_VERSION__:string;
const currentVersion=typeof __IWB_VERSION__==='undefined'?'':__IWB_VERSION__;
const bridge=nativeUpdateBridge(typeof window==='undefined'?null:window,isDemo);
const updater=createDesktopUpdater(bridge,()=>canRestartForUpdate(window,()=>workspaceStorage.hasUnsaved()),async()=>{
  try{
    const response=await fetch('/api/desktop/update-capability',{cache:'no-store'});
    return response.ok&&(await response.json()).supported===true;
  }catch{return false}
});
const ReleaseNotes=lazy(()=>import('./ReleaseNotes'));
if(bridge){
  const target=window as unknown as {__IWB_DESKTOP_UPDATE_SAFETY__?:(freeze:boolean,switching?:boolean)=>{safe:boolean};__IWB_DESKTOP_UPDATE_FREEZE__?:(frozen:boolean,switching?:boolean)=>void};
  target.__IWB_DESKTOP_UPDATE_SAFETY__=(freeze,switching)=>{
    target.__IWB_DESKTOP_UPDATE_FREEZE__?.(freeze,switching);
    const guard=switching?canSwitchEdition:canRestartForUpdate;
    return {safe:guard(window,()=>workspaceStorage.hasUnsaved())};
  };
  target.__IWB_DESKTOP_UPDATE_FREEZE__=(frozen,switching)=>{
    document.getElementById('desktop-update-freeze')?.remove();
    const root=document.getElementById('root');if(root)root.inert=frozen;
    if(!frozen)return;
    const overlay=document.createElement('div');overlay.id='desktop-update-freeze';overlay.className='desktop-update-freeze';overlay.setAttribute('role','status');
    if(!switching&&document.querySelector('.desktop-updates')?.getClientRects().length){
      overlay.className='desktop-update-announcement';
      void updater.run('status');
    }
    overlay.textContent=switching?t('正在检查窗口状态并准备切换版本…','Checking open windows and preparing to switch editions…'):t('正在安装更新，完成后应用会自动重启。','Installing the update. The app will restart automatically.');document.body.append(overlay);
  };
}
function useUpdates(){useLocale();return useSyncExternalStore(updater.subscribe,updater.getSnapshot)}
const readVersion=()=>updater.getSnapshot().current_version||currentVersion;
export function DesktopVersion(){
  return useSyncExternalStore(updater.subscribe,readVersion);
}
function errorText(error:string){
  if(error==='update_backend_unavailable')return t('本机后台暂时无法提供更新服务。请重新检查，或前往官方发布页面。','The local service cannot provide updates right now. Check again or visit the official releases page.');
  if(error==='restart_blocked')return t('请先保存所有窗口中的修改、关闭活动终端，并等待工作区写入完成，再重试安装。','Save changes in all windows, close active terminals, and wait for workspace writes to finish before retrying.');
  if(error==='update_shutdown_busy')return t('后台仍有操作正在进行。请等助手任务、远程命令或导入结束后，再点击安装。','The background service is still busy. Wait for assistant tasks, remote commands, or imports to finish, then install again.');
  if(error==='update_shutdown_terminals')return t('请关闭所有工作台窗口中的活动终端，再点击安装。','Close active terminals in all workbench windows, then install again.');
  if(error==='update_shutdown_transfers')return t('请等待文件传输结束，再点击安装。','Wait for file transfers to finish, then install again.');
  if(error==='update_shutdown_identity')return t('当前后台实例与更新请求不匹配。请保存工作，从托盘退出后重新打开应用，再安装更新。','The running background service does not match the update request. Save your work, quit from the tray, and reopen the app before installing.');
  if(error==='update_force_timeout')return t('强制退出后，后台进程或服务端口仍未释放，安装尚未启动。','The background process or service port is still active after force quit. Installation has not started.');
  if(error.startsWith('update_shutdown_failed')||error.includes('后台拒绝更新退出'))return t('本机后台拒绝退出，安装程序尚未启动。请保存工作，确认后台操作结束后重试。','The local background service refused to exit. The installer has not started. Save your work and retry when background operations have finished.');
  if(/404|not found|private|public.*feed/i.test(error))return t('暂时无法读取公开更新源。仓库可能尚未公开或尚未发布更新，请稍后重试。','The public update feed is unavailable. The repository or release may not be public yet. Please retry later.');
  return t('更新操作未完成。详情：','Update could not complete. Details: ')+error;
}
export function DesktopUpdateNotification({openSettings}:{openSettings:()=>void}){
  const status=useUpdates();
  useEffect(()=>{if(!isDemo)updater.start()},[]);
  useEffect(()=>{if(!['checking','downloading','installing'].includes(status.phase))return;const timer=window.setInterval(()=>void updater.run('status'),1000);return()=>clearInterval(timer)},[status.phase]);
  if(isDemo||!status.supported||!['available','downloaded'].includes(status.phase))return null;
  return <aside className="desktop-update-notice" role="status"><span>{status.phase==='downloaded'?status.error?t('安装已暂停，请查看更新详情。','Installation paused. See update details.'):t('更新已下载，可安装并重启。','Update downloaded. Ready to install and restart.'):t('发现新版本：','New version available: ')+status.available_version}</span><button type="button" className="secondary" onClick={()=>{
    try{localStorage.setItem('iwb.settings.navigation',JSON.stringify({category:'about',ai:'models',integrations:'mcp'}))}catch{/* Optional navigation preference. */}
    window.dispatchEvent(new Event('iwb:show-update-settings'));
    openSettings();
  }}>{t('查看更新','View update')}</button></aside>;
}
export function DesktopUpdates(){
  const status=useUpdates();
  if(!status.supported&&!(bridge&&status.phase==='error'))return null;
  const downloading=status.phase==='downloading';
  const installing=status.phase==='installing';
  const busy=status.phase==='checking'||downloading||installing;
  const ready=!!status.available_version;
  const downloaded=status.phase==='downloaded';
  const label={idle:t('尚未检查更新','Not checked yet'),checking:t('正在检查更新…','Checking for updates…'),available:t('有新版本可用','Update available'),downloading:t('正在下载…','Downloading…'),downloaded:status.error?t('安装已暂停','Installation paused'):t('下载完成','Download complete'),installing:t('正在安装，完成后会自动重启…','Installing. The app will restart automatically…'),error:t('更新操作未完成','Update could not complete')}[status.phase];
  return <section className="settings-page desktop-updates"><div className="settings-section-title"><div><h2>{t('桌面应用更新','Desktop app updates')}</h2><p>{t('启动时自动检查更新。','Checks for updates at startup.')}</p></div></div><div className="settings-card">
      <p>{t('当前版本：','Current version: ')}{readVersion()}{ready&&<> · {t('可用版本：','Available version: ')}{status.available_version}</>}</p>
      <p role="status">{status.phase==='idle'&&status.last_checked?t('已是最新版本','Up to date'):label}</p>
      {(downloading||installing)&&<progress aria-label={label} value={downloading&&status.total_bytes?status.downloaded_bytes:undefined} max={downloading&&status.total_bytes?status.total_bytes:undefined}/>}
      {downloading&&<p>{(status.downloaded_bytes/1024/1024).toFixed(1)} MB{status.total_bytes?` / ${(status.total_bytes/1024/1024).toFixed(1)} MB`:''}</p>}
      {status.notes&&<details open><summary>{t('版本说明','Release notes')}</summary><Suspense fallback={null}><ReleaseNotes>{status.notes}</ReleaseNotes></Suspense></details>}
      {status.error&&<p role="alert" className="connection-error">{errorText(status.error)}</p>}
      <div className="desktop-update-actions"><button disabled={busy} onClick={()=>void updater.run('check')}>{t('检查更新','Check for updates')}</button>{ready&&<button className="primary" disabled={busy} onClick={()=>void updater.run(downloaded?'install':'download')}>{downloaded?(status.error?t('重试安装','Retry installation'):t('安装并重启','Install and restart')):t('立即更新','Update now')}</button>}</div>
      {ready&&!busy&&!downloaded&&<p className="subtle">{t('下载完成后会自动安装并重启应用。请先保存修改并关闭活动终端。','The app will install the update and restart automatically after downloading. Save changes and close active terminals first.')}</p>}
    <a href={RELEASES_URL} target="_blank" rel="noreferrer">{t('官方发布页面','Official releases')}</a>
  </div></section>;
}
