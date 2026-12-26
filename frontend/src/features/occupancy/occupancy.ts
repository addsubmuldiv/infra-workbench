type Device = {host_id:string; device_id:string; kind:string; display_id?:string|null};
export type Coverage = Device & {start:number; end:number};
export type OccupancyRow = Device & {
  alias?:string; address?:string; uuid?:string|null; card_id?:number|string|null; chip_id?:number|string|null;
  physical_id?:string|number|null; device_name?:string|null;
  pid:number; parent_pid?:number|null; user?:string|null; uid?:number|null; effective_uid?:number|null;
  name?:string|null; executable?:string|null; command?:string|null; command_truncated?:boolean; cwd?:string|null; host_cwd?:string|null;
  container?:{id?:string|null; name?:string|null; pid?:number|null; runtime?:string|null; audit_login_user?:string|null;
    audit_login_uid?:number|null; orchestrator?:string|null; host_cwd_status?:string|null}|null;
  detail_source?:string|null; errors?:Record<string,string>; details_collected_at?:number|null;
  identity_verified?:boolean; detail_status?:string|null; process_started_at?:number|null;
  start:number; last_seen:number; released_at?:number|null; status:'active'|'released'|'unknown';
  duration:number; samples:number; memory_avg?:number|null; memory_peak?:number|null; memory_last?:number|null;
  utilization_avg?:number|null; utilization_peak?:number|null; low_seconds?:number|null; zero_seconds?:number|null;
  longest_low_seconds?:number|null; longest_zero_seconds?:number|null; shared?:boolean;
};
export type OccupancyResult = {rows:OccupancyRow[]; start:number; end:number; coverage:Coverage[]; error?:string};

export const lowUsage = (row:OccupancyRow)=>(row.longest_low_seconds??0)>=30*60;
export const cardKey = (r:Device)=>JSON.stringify([r.host_id,r.kind,r.device_id]);
export const deviceOption = (r:Device)=>JSON.stringify([r.kind,r.device_id]);
export const cardName = (r:Device)=>r.kind+' '+(r.display_id??r.device_id);
export const owner = (r:OccupancyRow)=>r.user || (r.uid!=null?'UID '+r.uid:'');

export function matches(row:OccupancyRow,keyword:string){
  const terms=keyword.toLowerCase().trim().split(/\s+/);
  const text=[owner(row),row.pid,row.name,row.executable,row.command,row.cwd,row.host_cwd,row.container?.id,
    row.container?.name,row.container?.audit_login_user,row.alias,row.address,row.uuid].join(' ').toLowerCase();
  return terms.every(term=>text.includes(term));
}

export function groupBy<T>(items:T[],key:(item:T)=>string){
  const result=new Map<string,T[]>();
  for (const item of items){
    const id=key(item);
    if(!result.has(id))result.set(id,[]);
    result.get(id)!.push(item);
  }
  return result;
}

// These groups are only a browsing aid. Keep every interval for details, statistics and export.
export function taskGroups(rows:OccupancyRow[]){
  let single=0;
  return Array.from(groupBy(rows,r=>{
    if(!r.identity_verified||!r.process_started_at||!owner(r))return 'single'+single++;
    const base=[r.host_id,owner(r),r.uid,r.process_started_at];
    if(r.parent_pid && r.parent_pid>1 && r.command && !r.command_truncated && /^[a-f0-9]{64}$/i.test(r.container?.id??'')){
      return JSON.stringify([...base,'siblings',r.container?.id,r.parent_pid,r.command,r.cwd]);
    }
    return JSON.stringify([...base,'pid',r.pid]);
  }).values());
}

// Merge overlapping processes on one card before counting card-hours or concurrent cards.
export function userStats(rows:OccupancyRow[]){
  return Array.from(groupBy(rows,owner),([user,items])=>{
    let seconds=0,peak=0,current=0,weighted=0,weight=0;
    const edges:[number,number][]=[];
    for(const processes of groupBy(items,cardKey).values()){
      let end=-Infinity;
      for(const row of processes.sort((a,b)=>a.start-b.start)){
        if(row.shared===false && row.utilization_avg!=null){
          weighted+=row.utilization_avg*row.duration;
          weight+=row.duration;
        }
        if(row.start>end){
          if(Number.isFinite(end))edges.push([end,-1]);
          edges.push([row.start,1]);
        }
        seconds+=Math.max(0,row.last_seen-Math.max(end,row.start));
        end=Math.max(end,row.last_seen);
      }
      edges.push([end,-1]);
    }
    // A single observation still proves occupancy at that instant.
    for(const [,delta] of edges.sort(([a,x],[b,y])=>a-b||y-x)){
      current+=delta;
      peak=Math.max(peak,current);
    }
    return {user,records:items.length,seconds,peak,utilization:weight?weighted/weight:null};
  }).sort((a,b)=>b.seconds-a.seconds);
}

// Quote every field and neutralize spreadsheet formulas in remote host/process metadata.
export function csv(records:unknown[][]){
  return '\uFEFF'+records.map(fields=>fields.map(field=>{
    const value=String(field??'');
    const safe=/^[\s\u0000-\u001f]*[=+@\-＝＋＠－]/u.test(value)?"'"+value:value;
    return '"'+safe.replaceAll('"','""')+'"';
  }).join(',')).join('\r\n');
}
