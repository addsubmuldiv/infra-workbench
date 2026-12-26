import {Fragment,useEffect,useMemo,useState} from 'react';
import {Download,RefreshCw,X,ChevronRight} from 'lucide-react';
import {ModalDialog} from '../../shared/ModalDialog';
import {t,useLocale} from '../../shared/i18n';
import {cardName,deviceOption,lowUsage,matches,owner,taskGroups,userStats,type OccupancyResult,type OccupancyRow} from './occupancy';
import {details,duration,exportHistory,localTime,percent,stamp,status} from './details';
import {Timeline} from './Timeline';
import './occupancy.css';

type Props={
  hosts:{id:string;name:string}[]; initialHostId?:string; initialDeviceId?:string; initialKind?:string;
  load:(start:number,end:number,signal:AbortSignal)=>Promise<OccupancyResult>;
  onClose:()=>void;
};
type View='records'|'timeline'|'users';
const week=7*86400;
const unknown=()=>t('未知','Unknown');

function Records({rows,select}:{rows:OccupancyRow[];select:(row:OccupancyRow)=>void}){
  const [count,setCount]=useState(100);
  const [expanded,setExpanded]=useState<OccupancyRow|null>(null);
  const groups=useMemo(()=>taskGroups(rows),[rows]);
  return <>
    <table><thead><tr>
      <th>{t('用户 / PID','User / PID')}</th><th>{t('机器 / 设备','Host / Device')}</th>
      <th>{t('进程 / 容器','Process / Container')}</th><th>{t('首次 / 最后发现','First / Last seen')}</th>
      <th>{t('占用时长','Duration')}</th><th>{t('整卡平均利用率','Mean card usage')}</th>
      <th>{t('峰值显存','Peak memory')}</th><th>{t('详情','Details')}</th>
    </tr></thead><tbody>
    {groups.slice(0,count).map(([first,...others],index)=>{
      const group=[first,...others],open=expanded===first;
      return <Fragment key={index}>
      {!!others.length&&<tr><td colSpan={8}>
        <button aria-expanded={open} onClick={()=>setExpanded(open?null:first)}>
          <ChevronRight size={14} style={{transform:open?'rotate(90deg)':''}}/>
          {t('关联进程','Related processes')} · {group.length} {t('条记录','records')}
        </button> {owner(first)} · {first.alias||first.host_id} · {first.name} · {Array.from(new Set(group.map(cardName))).join(', ')}
        {group.some(lowUsage)&&<small className="oc-low">{t('长期低利用率','Sustained low usage')}</small>}
      </td></tr>}
      {(!others.length||open)&&group.map((r,i)=><tr key={i} className="oc-record" onClick={()=>select(r)}>
      <td>{owner(r)||unknown()}<small>PID {r.pid}</small></td>
      <td>{r.alias||r.address||r.host_id}<small>{cardName(r)}</small></td>
      <td>{r.name||r.executable||'—'}<small>{r.container?.name||r.container?.id?.slice(0,12)||'—'}</small></td>
      <td>{stamp(r.start)}<small>{stamp(r.last_seen)}</small></td>
      <td>{duration(r.duration)}<small className={'oc-'+r.status}>{status(r)}</small></td>
      <td>{percent(r.utilization_avg)} {r.shared&&t('共用','shared')}
        {lowUsage(r)&&<small className="oc-low">{t('低利用率','Low usage')} · {duration(r.longest_low_seconds)}</small>}</td>
      <td>{r.memory_peak==null?'—':(r.memory_peak/1024**3).toFixed(2)+' GiB'}</td>
      <td><button aria-label={t('查看详情','View details')+' PID '+r.pid}><ChevronRight size={15}/></button></td>
    </tr>)}</Fragment>})}
    </tbody></table>
    {count<groups.length&&<button className="oc-more" onClick={()=>setCount(count+100)}>{t('显示更多','Show more')} · {count}/{groups.length}</button>}
  </>;
}

function Users({rows}:{rows:OccupancyRow[]}){
  return <>
    <p className="oc-note">{t('按进程用户名汇总，同一用户在同一卡上的重叠时间只计一次。共用账号可能对应多人。','Grouped by process username. Overlap on the same card counts once per user. Accounts may be shared.')}</p>
    <table><thead><tr>
      <th>{t('用户','User')}</th><th>{t('进程占卡记录','Process records')}</th><th>{t('累计卡时','Card-hours')}</th>
      <th>{t('最大同时占卡','Peak cards')}</th><th>{t('独占时平均利用率','Avg. exclusive utilization')}</th>
    </tr></thead><tbody>{userStats(rows).map(s=><tr key={s.user}><td>{s.user||unknown()}</td>
      <td>{s.records}</td><td>{(s.seconds/3600).toFixed(2)}</td><td>{s.peak||'—'}</td><td>{percent(s.utilization)}</td></tr>)}</tbody></table>
  </>;
}

export function OccupancyHistory({hosts,initialHostId,initialDeviceId,initialKind,load,onClose}:Props){
  useLocale();
  const [view,setView]=useState<View>(initialDeviceId!=null?'timeline':'records');
  const [host,setHost]=useState(initialHostId??'');
  const [device,setChoice]=useState(initialDeviceId==null?'':JSON.stringify([initialKind??'',initialDeviceId]));
  const [keyword,setKeyword]=useState(''),[onlyLow,setOnlyLow]=useState(false);
  const [range,setRange]=useState(week),[refresh,setRefresh]=useState(0);
  const [from,setFrom]=useState(()=>localTime(Date.now()/1000-86400)),[to,setTo]=useState(()=>localTime(Date.now()/1000));
  const [data,setData]=useState<OccupancyResult>(),[error,setError]=useState('');
  const [selected,select]=useState<OccupancyRow|null>(null);
  const invalid=t('请在最近 7 天内选择有效的起止时间。','Choose a valid time range within the last 7 days.');
  useEffect(()=>{
    const request=new AbortController(),now=Date.now()/1000;
    const start=range?now-range:Date.parse(from)/1000,end=range?now:Date.parse(to)/1000;
    setData(undefined);setError('');select(null);
    if(!(end>start && start>=now-week-60 && end<=now)){setError(invalid);return}
    load(Math.max(start,now-week),end,request.signal).then(result=>{
      if(!request.signal.aborted)setData(result);
    }).catch(e=>{if(!request.signal.aborted)setError(String(e))});
    return ()=>request.abort();
  },[load,range,from,to,refresh,invalid]);

  const hostNames=new Map(hosts.map(h=>[h.id,h.name]));
  const devices=new Map<string,string>();
  if(data){
    for(const item of [...data.rows,...data.coverage]){
      if(!host||host===item.host_id)devices.set(deviceOption(item),cardName(item));
    }
  }
  if(device&&!devices.has(device))devices.set(device,JSON.parse(device).join(' '));
  const {rows,coverage}=useMemo(()=>{
    const [kind,id]=device?JSON.parse(device):['',''];
    const scope=(r:{host_id:string;device_id:string;kind:string})=>
      (!host||host===r.host_id)&&(!device||((!kind||kind===r.kind)&&id===r.device_id));
    return {
      rows:(data?.rows??[]).filter(r=>scope(r)&&(!onlyLow||lowUsage(r))&&(!keyword||matches(r,keyword)))
        .sort((a,b)=>b.last_seen-a.last_seen||b.start-a.start),
      coverage:(data?.coverage??[]).filter(scope)
    };
  },[data,host,device,onlyLow,keyword]);
  const tabs={records:t('占用明细','Records'),timeline:t('单卡时间轴','Timeline'),users:t('用户统计','Users')};
  const now=Date.now()/1000;
  return <ModalDialog className="occupancy" labelledBy="oc-title" onDismiss={onClose}>
    <div className="oc-heading">
      <h2 id="oc-title">{t('占卡历史','Device occupancy')}</h2>
      <span>{t('自动保留最近 7 天','Rolling 7 days')}</span>
      <button onClick={()=>setRefresh(v=>v+1)} aria-label={t('刷新','Refresh')}><RefreshCw size={15}/></button>
      <button disabled={!rows.length} onClick={()=>exportHistory(rows)}><Download size={15}/>{t('导出明细 CSV','Export records CSV')}</button>
      <button onClick={onClose} aria-label={t('关闭','Close')}><X size={17}/></button>
    </div>
    <div className="oc-filters">
      <select aria-label={t('时间范围','Time range')} value={range} onChange={e=>setRange(+e.target.value)}>
        <option value={week}>{t('最近 7 天','Last 7 days')}</option><option value={86400}>{t('最近 24 小时','Last 24 hours')}</option>
        <option value={3600}>{t('最近 1 小时','Last hour')}</option><option value={0}>{t('自定义','Custom')}</option>
      </select>
      {!range&&<>
        <input type="datetime-local" min={localTime(now-week)} max={to} value={from} aria-label={t('开始','Start')} onChange={e=>setFrom(e.target.value)}/>
        <input type="datetime-local" min={from} max={localTime(now)} value={to} aria-label={t('结束','End')} onChange={e=>setTo(e.target.value)}/>
      </>}
      <select aria-label={t('机器','Host')} value={host} onChange={e=>{setHost(e.target.value);setChoice('')}}>
        <option value="">{t('全部机器','All hosts')}</option>{hosts.map(h=><option value={h.id} key={h.id}>{h.name}</option>)}
      </select>
      <select aria-label={t('设备','Device')} value={device} onChange={e=>setChoice(e.target.value)}>
        <option value="">{t('全部设备','All devices')}</option>{Array.from(devices,([id,name])=><option key={id} value={id}>{name}</option>)}
      </select>
      <input type="search" placeholder={t('用户、PID、容器、命令或目录','User, PID, container, command or path')} aria-label={t('搜索记录','Search records')} value={keyword} onChange={e=>setKeyword(e.target.value)}/>
      <label><input type="checkbox" checked={onlyLow} onChange={e=>setOnlyLow(e.target.checked)}/>{t('仅长期低利用率','Sustained low usage only')}</label>
    </div>
    <div className="oc-tabs">
      {(Object.keys(tabs) as View[]).map(id=><button key={id} aria-pressed={view===id} onClick={()=>setView(id)}>{tabs[id]}</button>)}
      {data&&<span>{stamp(data.start)} – {stamp(data.end)} · {rows.length} {t('条记录','records')}</span>}
    </div>
    <div className="oc-body" key={view}>
      {(error||data?.error)&&<p role="alert">{error||data?.error}</p>}
      {!data&&!error&&<p role="status">{t('正在读取占卡历史…','Loading history…')}</p>}
      {data&&(rows.length||view==='timeline'&&coverage.length?
        view==='records'?<Records rows={rows} select={select}/>:view==='users'?<Users rows={rows}/>:
          <Timeline rows={rows} coverage={coverage} start={data.start} end={data.end} hosts={hostNames} select={select}/>:
        <p role="status">{t('没有匹配的占用记录。未采样时段的占用情况未知。','No matching records. Usage outside sampled periods is unknown.')}</p>)}
    </div>
    <p className="oc-note">{t('时长按区间内首次至最后一次观测计算。整卡利用率连续低于 10% 达 30 分钟会标记，不能据此判断单个进程的用量。','Duration spans first to last observation in range. Flags indicate card utilization below 10% for at least 30 minutes. This does not measure individual processes.')}</p>
    {selected&&<ModalDialog className="occupancy oc-details" labelledBy="oc-detail-title" onDismiss={()=>select(null)}>
      <div className="oc-heading"><h2 id="oc-detail-title">{cardName(selected)} · PID {selected.pid}</h2><button onClick={()=>select(null)} aria-label={t('关闭详情','Close details')}><X size={17}/></button></div>
      <dl>{details(selected).map(([label,value])=><div key={label}><dt>{label}</dt><dd>{value==null||value===''?'—':String(value)}</dd></div>)}</dl>
    </ModalDialog>}
  </ModalDialog>;
}
