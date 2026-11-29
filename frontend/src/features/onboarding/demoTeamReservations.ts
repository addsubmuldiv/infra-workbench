type GPU={id:string;uuid:string;kind:string};
type Item={id:string;owner:string;devices:Record<string,string>;start_at:number;end_at:number};
type Board={status:'ready'|'disabled';path:string;board_id?:string;items:Item[]};

const defaultPath='/var/tmp/infra-workbench/';
const sampleId='demo-gpu-free';

export function createDemoTeamReservations(now:()=>number){
 const boards=new Map<string,Board>();
 const paths=new Map<string,string>();
 const key=(id:string)=>id+'\0'+(paths.get(id)??defaultPath);
 const view=(id:string):Board=>boards.get(key(id))??{status:'disabled',path:paths.get(id)??defaultPath,items:[]};
 const reset=()=>{
  boards.clear();paths.clear();
  boards.set(key(sampleId),{status:'ready',path:defaultPath,board_id:'demo-board',items:[
   {id:'demo-booking',owner:'alex',devices:{'demo-gpu-0':'0'},start_at:now()-900,end_at:now()+5400},
  ]});
 };
 function request(id:string,gpus:GPU[],item:string|undefined,method:string,body:Record<string,unknown>){
  let board=view(id);
  if(item==='settings'&&method==='PUT'){
   const path=typeof body.path==='string'?body.path.trim():defaultPath;
   if(!path.startsWith('/')||path.split('/').includes('..'))return null;
   paths.set(id,path.endsWith('/')?path:path+'/');
   return view(id);
  }
  if(item==='enable'&&method==='POST'){
   board={...board,status:'ready',board_id:'demo-board'};
   boards.set(key(id),board);
   return board;
  }
  if(item||method!=='POST'||board.status!=='ready'||!Array.isArray(body.devices))return null;
  const devices=Object.fromEntries(gpus.filter(gpu=>gpu.kind==='GPU'&&(body.devices as unknown[]).includes(gpu.id))
   .map(gpu=>[gpu.uuid,gpu.id]));
  const end=Number(body.end_at),start=Number(body.start_at??now());
  if(!Object.keys(devices).length||!Number.isFinite(start)||!Number.isFinite(end)||end<=Math.max(now(),start))return null;
  if(board.items.some(entry=>entry.id===body.id))return board;
  if(board.items.some(entry=>entry.start_at<end&&start<entry.end_at&&Object.keys(devices).some(gpu=>gpu in entry.devices)))return null;
  board={...board,items:[...board.items,{id:String(body.id),owner:'demo',devices,start_at:start,end_at:end}]};
  boards.set(key(id),board);
  return board;
 }
 return {view,request,reset};
}
