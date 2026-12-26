import {t} from '../../shared/i18n';
import {cardKey,cardName,groupBy,owner,type Coverage,type OccupancyRow} from './occupancy';
import {duration,stamp} from './details';

type Props={
  rows:OccupancyRow[]; coverage:Coverage[]; start:number; end:number;
  hosts:Map<string,string>; select:(r:OccupancyRow)=>void;
};

function color(user:string){
  let hash=0;
  for(const char of user)hash=(hash*31+char.charCodeAt(0))|0;
  return user?'hsl('+Math.abs(hash%360)+' 52% 36%)':'#536777';
}

export function Timeline({rows,coverage,start,end,hosts,select}:Props){
  const samples=groupBy(coverage,cardKey), records=groupBy(rows,cardKey);
  const keys=Array.from(new Set([...samples.keys(),...records.keys()])).sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}));
  const position=(when:number)=>Math.max(0,Math.min(100,(when-start)/(end-start)*100));
  return <>
    <p className="oc-note">{t('彩条为匹配的进程，浅色为已采样，斜纹为未知。点击彩条查看详情。','Bars show matching processes. Solid background means sampled, stripes mean unknown. Select a bar for details.')}</p>
    <div className="oc-timeline">
      <div className="oc-axis">{Array.from({length:6},(_,i)=>{
        const time=start+(end-start)*i/5;
        return <span key={i}>{end-start>86400?stamp(time):stamp(time).slice(6)}</span>;
      })}</div>
      {keys.map(key=>{
        const ranges=samples.get(key)??[], items=records.get(key)??[];
        const device=ranges[0]??items[0],host=hosts.get(device.host_id)??items[0]?.alias??device.host_id;
        // Keep simultaneous occupants on separate, independently selectable lanes.
        const lanes:number[]=[];
        const bars=items.sort((a,b)=>a.start-b.start).map((r,i)=>{
          const left=position(r.start),right=position(r.last_seen);
          let lane=lanes.findIndex(end=>end<=left);
          if(lane===-1)lane=lanes.length;
          lanes[lane]=Math.max(left+0.8,right);
          const user=owner(r),text=(user||t('未知','Unknown'))+' · PID '+r.pid;
          const label=text+' · '+stamp(r.start,true)+' – '+stamp(r.last_seen,true)+' · '+duration(r.duration);
          return <button key={i} title={label} aria-label={label} onClick={()=>select(r)}
            style={{left:Math.min(99.2,left)+'%',width:Math.max(.8,right-left)+'%',top:lane*25+5,background:color(user)}}>{text}</button>;
        });
        return <div key={key} className="oc-track">
          <div title={host}><strong>{cardName(device)}</strong><small>{host}</small></div>
          <div className="oc-grid" style={{height:Math.max(1,lanes.length)*25+8}}>
            {ranges.map((s,i)=><i key={i} style={{left:position(s.start)+'%',width:(position(s.end)-position(s.start))+'%'}}/>)}
            {bars}
          </div>
        </div>;
      })}
    </div>
  </>;
}
