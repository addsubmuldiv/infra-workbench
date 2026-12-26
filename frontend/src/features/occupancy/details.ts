import {t} from '../../shared/i18n';
import {csv,lowUsage,type OccupancyRow} from './occupancy';

const pad=(n:number)=>String(n).padStart(2,'0');
export function localTime(seconds:number){
  const d=new Date(seconds*1000);
  return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'T'+pad(d.getHours())+':'+pad(d.getMinutes());
}
export function stamp(seconds?:number|null,full=false){
  if(seconds==null)return '—';
  const date=localTime(seconds).replace('T',' ');
  return full?date+':'+pad(new Date(seconds*1000).getSeconds()):date.slice(5);
}
export function duration(seconds?:number|null){
  if(seconds==null)return '—';
  const n=Math.floor(seconds), h=Math.floor(n/3600),m=Math.floor(n%3600/60);
  return (h?h+'h ':'')+(m?m+'m ':'')+(!h||n%60?n%60+'s':'');
}
export const percent=(n?:number|null)=>n==null?'—':n.toFixed(1)+'%';
const gib=(n?:number|null)=>n==null?null:(n/1024**3).toFixed(3);
export function status(r:OccupancyRow){
  return r.status==='active'?t('仍在占用','Active'):r.status==='released'?t('已释放','Released'):t('结束未知','End unknown');
}

type Field = [string,unknown];
export function details(r:OccupancyRow):Field[]{
  const yesNo=(value?:boolean)=>value==null?null:value?t('是','Yes'):t('否','No');
  return [
    [t('机器','Host'),r.alias],[t('地址','Address'),r.address],[t('机器 ID','Host ID'),r.host_id],
    [t('设备类型','Device type'),r.kind],[t('设备编号','Device ID'),r.device_id],[t('显示编号','Display ID'),r.display_id],
    [t('型号','Model'),r.device_name],['UUID',r.uuid],[t('物理编号','Physical ID'),r.physical_id],
    [t('卡号','Card ID'),r.card_id],[t('芯片号','Chip ID'),r.chip_id],
    [t('进程用户','Process user'),r.user],['UID',r.uid],['EUID',r.effective_uid],
    [t('审计登录用户','Audit login user'),r.container?.audit_login_user],
    [t('审计登录 UID','Audit login UID'),r.container?.audit_login_uid],
    ['PID',r.pid],['PPID',r.parent_pid],[t('进程名','Process name'),r.name],
    [t('进程启动','Process started'),stamp(r.process_started_at,true)],
    [t('容器','Container'),r.container?.name],[t('容器 ID','Container ID'),r.container?.id],
    [t('容器内 PID','Container PID'),r.container?.pid],[t('容器运行时','Container runtime'),r.container?.runtime],
    [t('状态','Status'),status(r)],[t('区间首次发现','First seen in range'),stamp(r.start,true)],
    [t('区间最后发现','Last seen in range'),stamp(r.last_seen,true)],
    [t('首次确认释放','First observed release'),stamp(r.released_at,true)],
    [t('占用时长 (秒)','Duration (s)'),r.duration],[t('采样次数','Samples'),r.samples],
    [t('平均显存 (GiB)','Average memory (GiB)'),gib(r.memory_avg)],
    [t('峰值显存 (GiB)','Peak memory (GiB)'),gib(r.memory_peak)],
    [t('最后显存 (GiB)','Last memory (GiB)'),gib(r.memory_last)],
    [t('整卡平均利用率','Mean card utilization'),percent(r.utilization_avg)],
    [t('整卡峰值利用率','Peak card utilization'),percent(r.utilization_peak)],
    [t('存在共用','Shared card'),yesNo(r.shared)],
    [t('长期低利用率','Sustained low usage'),r.longest_low_seconds==null?null:yesNo(lowUsage(r))],
    [t('低利用率累计 (秒)','Low usage (s)'),r.low_seconds],
    [t('最长连续低利用率 (秒)','Longest low usage (s)'),r.longest_low_seconds],
    [t('零利用率累计 (秒)','Zero usage (s)'),r.zero_seconds],
    [t('最长连续零利用率 (秒)','Longest zero usage (s)'),r.longest_zero_seconds],
    [t('进程身份已核验','PID verified'),yesNo(r.identity_verified)],
    [t('采集状态','Detail status'),r.detail_status],
    [t('采集来源','Source'),r.detail_source],[t('详情采样时间','Details sampled'),stamp(r.details_collected_at,true)],
    [t('命令截断','Command truncated'),yesNo(r.command_truncated)],
    [t('采集异常','Collection errors'),Object.entries(r.errors??{}).map(([k,v])=>k+' · '+v).join(', ')],
    [t('可执行文件','Executable'),r.executable],[t('进程工作目录','Process working directory'),r.cwd],
    [t('宿主机工作目录','Host working directory'),r.host_cwd],[t('脱敏命令','Redacted command'),r.command]
  ];
}

export function exportHistory(rows:OccupancyRow[]){
  if(!rows.length)return;
  const records=[details(rows[0]).map(([name])=>name),...rows.map(r=>details(r).map(([,value])=>value))];
  const url=URL.createObjectURL(new Blob([csv(records)],{type:'text/csv;charset=utf-8'}));
  const link=document.createElement('a');
  link.href=url;link.download='occupancy-'+localTime(Date.now()/1000).replace(':','-')+'.csv';
  link.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
}
