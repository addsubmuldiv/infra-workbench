import {useEffect,useId,useState,type FormEvent} from 'react';
import {CalendarClock,Settings2,X} from 'lucide-react';
import {ModalDialog} from '../../shared/ModalDialog';
import {dateLocale,t} from '../../shared/i18n';
import {type NotificationRecord} from './notifications';
import './teamReservations.css';

export const defaultTeamReservationPath='/var/tmp/infra-workbench/';

type TeamBooking={
  id:string;owner:string;devices:Record<string,string>;start_at:number;end_at:number;
};
export type TeamBoard={status:string;path:string;board_id?:string;items?:TeamBooking[]};
type GPU={id:string;uuid?:string;name:string;kind:string};
type Request=(path:string,method:string,body?:unknown)=>Promise<TeamBoard>;

function timeLabel(seconds:number){
  const end=new Date(seconds*1000),now=new Date();
  return new Intl.DateTimeFormat(dateLocale(),{
    ...(end.toDateString()===now.toDateString()?{}:{month:'short',day:'numeric'}),
    hour:'2-digit',minute:'2-digit',hourCycle:'h23',
  }).format(end);
}

function dateInput(date:Date){
  const local=new Date(date.getTime()-date.getTimezoneOffset()*60000);
  return local.toISOString().slice(0,16);
}

function statusLabel(status:string|undefined){
  switch(status){
    case 'disabled':return t('尚未启用','Not enabled');
    case 'ready':return t('已连接共享目录','Connected to shared directory');
    case 'discovering':
    case undefined:return t('正在查找共享目录','Looking for shared directory');
    case 'permission':return t('当前 SSH 账号无权访问','Access denied for this SSH account');
    case 'invalid_board':return t('预约文件无效','Invalid reservation file');
    case 'invalid_path':return t('共享目录路径不可用','Shared directory path unavailable');
    default:return t('暂时无法同步','Sync temporarily unavailable');
  }
}

export function TeamReservationCell({board,device,now}:{board?:TeamBoard;device:GPU;now:number}){
  const uuid=device.uuid;
  if(device.kind!=='GPU'||!uuid)return <span className="subtle">—</span>;
  if(board?.status!=='ready')return <span className="subtle">{statusLabel(board?.status)}</span>;
  const items=(board.items??[]).filter(item=>uuid in item.devices&&item.end_at>now)
    .sort((a,b)=>a.start_at-b.start_at);
  const booking=items[0];
  if(!booking)return <span className="subtle">{t('无人预约','No bookings')}</span>;
  return <span className="team-reservation-cell">
    <strong><bdi>{booking.owner}</bdi></strong>
    <small>{booking.start_at<=now?t('至 '+timeLabel(booking.end_at),'Until '+timeLabel(booking.end_at)):
      timeLabel(booking.start_at)+' – '+timeLabel(booking.end_at)}{items.length>1&&' · +'+(items.length-1)}</small>
  </span>;
}

type Props={
  host:string;hostId:string;board?:TeamBoard;devices:GPU[];selected:string[];fresh:boolean;now:number;
  request:Request;close:()=>void;changed:()=>Promise<unknown>;
};

export function TeamReservationDialog({host,hostId,board,devices,selected,fresh,now,request,close,changed}:Props){
  const title=useId();
  const endpoint='/hosts/'+encodeURIComponent(hostId)+'/team-reservations';
  const gpus=devices.filter(device=>device.kind==='GPU'&&device.uuid);
  const [chosen,setChosen]=useState(()=>gpus.filter(gpu=>selected.includes(gpu.id)).map(gpu=>gpu.id));
  const [start,setStart]=useState('');
  const [end,setEnd]=useState(()=>dateInput(new Date(Date.now()+3600000)));
  const [path,setPath]=useState(board?.path??defaultTeamReservationPath);
  const [requestId,setRequestId]=useState('');
  const [pending,setPending]=useState(false);
  const [error,setError]=useState('');
  const ready=board?.status==='ready'&&!!board.board_id;
  const items=(board?.items??[]).filter(item=>item.end_at>now).sort((a,b)=>a.start_at-b.start_at);
  const selectedGPUs=gpus.filter(gpu=>chosen.includes(gpu.id)).map(gpu=>gpu.id);

  async function apply(suffix:string,method:string,body?:unknown,dismiss=false){
    setPending(true);
    setError('');
    try{
      await request(endpoint+suffix,method,body);
      await changed();
      if(dismiss)close();
    }catch(reason){
      setError(reason instanceof Error?reason.message:t('操作失败','The operation failed'));
    }finally{setPending(false)}
  }

  function book(event:FormEvent){
    event.preventDefault();
    if(!ready||!fresh||!selectedGPUs.length||pending)return;
    const endAt=new Date(end).getTime()/1000;
    const startAt=start?new Date(start).getTime()/1000:null;
    if(!Number.isFinite(endAt)||startAt!==null&&(!Number.isFinite(startAt)||endAt<=startAt)||endAt<=Date.now()/1000){
      setError(t('结束时间须晚于当前时间和开始时间。','The end must be later than now and the start.'));
      return;
    }
    const id=requestId||(crypto.randomUUID().replaceAll('-',''));
    setRequestId(id);
    void apply('','POST',{id,board_id:board.board_id,devices:selectedGPUs,start_at:startAt,end_at:endAt},true);
  }

  return <ModalDialog className="team-reservation-dialog" labelledBy={title} onDismiss={()=>{if(!pending)close()}}>
    <header className="team-reservation-heading">
      <div><h2 id={title}><CalendarClock size={20}/>{t('团队预约','Team reservations')}</h2><p><bdi>{host}</bdi> · {statusLabel(board?.status)}</p></div>
      <button type="button" className="icon-button" aria-label={t('关闭','Close')} disabled={pending} onClick={close}><X size={19}/></button>
    </header>
    <details className="team-reservation-settings">
      <summary><Settings2 size={15}/>{t('共享目录','Shared directory')} <code>{board?.path??defaultTeamReservationPath}</code></summary>
      <form onSubmit={event=>{event.preventDefault();setRequestId('');void apply('/settings','PUT',{path:path.trim()||null})}}>
        <label>{t('服务器上的绝对路径','Absolute path on the server')}
          <input value={path} disabled={pending} maxLength={1024} onChange={event=>setPath(event.target.value)} placeholder={defaultTeamReservationPath}/>
        </label>
        <button type="submit" className="secondary compact" disabled={pending}>{t('保存目录','Save directory')}</button>
        <button type="button" className="text-button" disabled={pending} onClick={()=>{setPath(defaultTeamReservationPath);setRequestId('');void apply('/settings','PUT',{path:null})}}>{t('恢复默认','Use default')}</button>
      </form>
    </details>
    {error&&<p className="error-banner" role="alert">{error}</p>}
    {!ready&&<div className="team-reservation-enable">
      <p>{t('启用后，能访问此目录的 SSH 用户会自动看到预约。工作台新建的目录允许服务器账号共同读写。','After activation, SSH users with access to this directory see bookings automatically. Directories created here are writable by server accounts.')}</p>
      <button type="button" className="primary compact" disabled={pending} onClick={()=>void apply('/enable','POST')}>{t('启用团队预约','Enable team reservations')}</button>
    </div>}
    {ready&&<>
      <form className="team-reservation-form" onSubmit={book}>
        <fieldset disabled={pending||!fresh}>
          <legend>{t('选择 GPU','Select GPUs')}</legend>
          <div className="team-reservation-gpus">{gpus.map(gpu=><label key={gpu.id} title={gpu.name}>
            <input type="checkbox" checked={chosen.includes(gpu.id)} onChange={event=>{
              setRequestId('');setChosen(old=>event.target.checked?[...old,gpu.id]:old.filter(id=>id!==gpu.id));
            }}/> GPU {gpu.id}
          </label>)}</div>
        </fieldset>
        {!fresh&&<p className="subtle">{t('请刷新设备信息后预约。','Refresh the device data to make a booking.')}</p>}
        <div className="team-reservation-times">
          <label>{t('开始时间','Start time')}
            <input type="datetime-local" value={start} disabled={pending} onChange={event=>{setStart(event.target.value);setRequestId('')}}/>
            <small>{t('留空则立即开始','Leave blank to start now')}</small>
          </label>
          <label>{t('结束时间','End time')}
            <input type="datetime-local" value={end} required disabled={pending} onChange={event=>{setEnd(event.target.value);setRequestId('')}}/>
          </label>
        </div>
        <button className="primary compact" type="submit" disabled={pending||!fresh||!selectedGPUs.length}>{t('提交预约','Book GPUs')}</button>
      </form>
      <section className="team-reservation-list">
        <h3>{t('当前与后续预约','Current and upcoming bookings')}</h3>
        {items.length===0?<p className="subtle">{t('暂无预约','No bookings')}</p>:<ul>{items.map(item=><li key={item.id}>
          <strong><bdi>{item.owner}</bdi></strong><span>GPU {Object.values(item.devices).join(', ')}</span>
          <time dateTime={new Date(item.end_at*1000).toISOString()}>{timeLabel(item.start_at)} – {timeLabel(item.end_at)}</time>
        </li>)}</ul>}
      </section>
    </>}
  </ModalDialog>;
}

export function TeamReservationPopup({event,locate,dismiss}:{
  event:NotificationRecord;locate:()=>void;dismiss:(id:number)=>void;
}){
  useEffect(()=>{
    const timer=window.setTimeout(()=>dismiss(event.id),8500);
    return ()=>window.clearTimeout(timer);
  },[dismiss,event.id]);
  return <div className="team-reservation-popup" role="status">
    <CalendarClock size={17}/><span>{event.message}</span>
    <button className="text-button" type="button" onClick={()=>{dismiss(event.id);locate()}}>{t('查看','View')}</button>
    <button className="icon-button" type="button" onClick={()=>dismiss(event.id)} aria-label={t('关闭通知','Dismiss notification')}><X size={16}/></button>
  </div>;
}
