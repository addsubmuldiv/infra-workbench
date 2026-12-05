import {useEffect,useRef,useState} from 'react';
import {t} from '../../shared/i18n';
import {assistantRequest} from './infraAssistant';
import {ChatExecutionStep} from './ChatExecutionStep';
import {chatRequest,appendCodexOutputPage,type CodexOutputPage,codexModelOptions,codexQuestionAnswers,codexVisibleItems,type Chat,type CodexOptions,type CodexModel,type CodexItem,type CodexQuestionRequest} from './agentChat';
export type CodexCapabilities={models:CodexModel[];skills:{name:string;path:string;description:string;enabled:boolean}[];mcp_servers:{name:string;enabled:boolean}[];plugins:{id:string;name:string;enabled:boolean}[];account:{status:string};capabilities:{native_tools:boolean;multi_agent:boolean;skills:boolean;extensions:boolean;limitations:string[]}};
export function CodexHost({value,onChange,disabled}:{value:CodexOptions;onChange:(value:CodexOptions)=>void;disabled:boolean}){
 const [cap,setCap]=useState<CodexCapabilities|null>(null),[error,setError]=useState(''),[refresh,setRefresh]=useState(0),[loading,setLoading]=useState(false);
 useEffect(()=>{const controller=new AbortController();setCap(null);setError('');setLoading(true);const timer=setTimeout(()=>{void assistantRequest<CodexCapabilities>('/codex/capabilities?cwd='+encodeURIComponent(value.cwd),'GET',undefined,controller.signal).then(setCap).catch(e=>{if(!controller.signal.aborted)setError(e.message)}).finally(()=>{if(!controller.signal.aborted)setLoading(false)})},350);return()=>{clearTimeout(timer);controller.abort()}},[value.cwd,refresh]);
 const update=(patch:Partial<CodexOptions>)=>onChange({...value,...patch});
 const model=cap?.models.find(item=>item.id===value.model)??cap?.models.find(item=>item.isDefault)??cap?.models[0];
 const toggle=(key:'enabled_mcp_servers'|'enabled_plugins',id:string,enabled:boolean)=>update({[key]:enabled?[...new Set([...value[key],id])]:value[key].filter(item=>item!==id)});
 return <div className="codex-host"><label>{t('协作模式','Collaboration mode')}<select value={value.collaboration_mode??'default'} disabled={disabled} onChange={e=>update({collaboration_mode:e.target.value as 'default'|'plan'})}><option value="default">{t('执行','Execute')}</option><option value="plan">{t('规划','Plan')}</option></select></label><small>{t('规划模式不改变执行权限；Codex 会先讨论方案，并可提出结构化问题。','Planning mode does not change execution permissions. Codex discusses a plan and can ask structured questions.')}</small><label>{t('本机工作目录','Local working directory')}<input value={value.cwd} disabled={disabled} onChange={e=>update({cwd:e.target.value})} placeholder={t('留空使用持久空白工作区','Leave empty for a persistent empty workspace')}/></label><small>{t('留空会创建应用专用的持久空白目录。目录用于工作上下文；完全访问不受此目录限制。','An empty path creates a persistent application workspace. This directory provides context; full access is not limited to it.')}</small><p className="codex-boundary">{t('机器选择仅限制工作台 MCP。原生 Shell 可自行运行 ssh 或访问本机凭据，不受机器勾选限制。只读模式拒绝 Shell 和写入。','Machine selection restricts workbench MCP only. Native Shell can run ssh or access local credentials beyond that selection. Read only blocks Shell and writes.')}</p>{loading&&<small role="status">{t('正在读取 CLI 能力…','Loading CLI capabilities…')}</small>}{error&&<div role="alert">{error}<p>{t('请检查本机 Codex CLI 安装、登录和目录是否可访问，然后重试。','Check the local Codex CLI installation, login and directory access, then retry.')}</p></div>}<button type="button" disabled={disabled||loading} onClick={()=>setRefresh(x=>x+1)}>{t('刷新 CLI 能力','Refresh CLI capabilities')}</button>{cap&&<><small>{t('CLI 账号状态：','CLI account status: ')}{cap.account.status}</small><label>{t('Codex 模型','Codex model')}<select value={value.model||model?.id||''} disabled={disabled||!cap.models.length} onChange={e=>update(codexModelOptions(cap.models,e.target.value,value.effort))}>{!cap.models.length&&<option value="">{t('没有可用模型','No models available')}</option>}{cap.models.map(item=><option key={item.id} value={item.id}>{item.displayName||item.id}</option>)}</select></label><label>{t('推理强度','Reasoning effort')}<select value={value.effort||model?.defaultReasoningEffort||''} disabled={disabled||!model} onChange={e=>update({effort:e.target.value})}>{model?.supportedReasoningEfforts.map(item=><option key={item.reasoningEffort} value={item.reasoningEffort}>{item.reasoningEffort}{item.description?' · '+item.description:''}</option>)}</select></label><label><input type="checkbox" checked={value.multi_agent} disabled={disabled||!cap.capabilities.multi_agent} onChange={e=>update({multi_agent:e.target.checked})}/>{t('原生多 Agent','Native multi-agent')}</label><details><summary>{t('CLI 技能与扩展','CLI skills and extensions')}</summary><p>{t('下列技能来自 CLI；工作台技能仍在消息框中指定。继承的 MCP 和插件仅在明确勾选后启用。','These skills come from the CLI; select workbench skills in the message box. Inherited MCP servers and plugins are enabled only when explicitly selected.')}</p>{cap.skills.map(skill=><div key={skill.path}><strong>{skill.name}</strong> · {skill.enabled?t('已启用','Enabled'):t('未启用','Disabled')}<small>{skill.path}</small><p>{skill.description}</p></div>)}{cap.mcp_servers.map(server=><label key={server.name}><input type="checkbox" disabled={disabled||!cap.capabilities.extensions} checked={value.enabled_mcp_servers.includes(server.name)} onChange={e=>toggle('enabled_mcp_servers',server.name,e.target.checked)}/>MCP · {server.name}</label>)}{cap.plugins.map(plugin=><label key={plugin.id}><input type="checkbox" disabled={disabled||!cap.capabilities.extensions} checked={value.enabled_plugins.includes(plugin.id)} onChange={e=>toggle('enabled_plugins',plugin.id,e.target.checked)}/>{t('插件','Plugin')} · {plugin.name}</label>)}{!cap.capabilities.extensions&&<p>{t('当前 CLI 不支持会话扩展选择。','This CLI does not support per-session extension selection.')}</p>}</details>{cap.capabilities.limitations.map((text,index)=><p role="note" key={index}>{text}</p>)}</>}</div>
}
export function CodexItems({items,chatId,runId,onStepExpanded}:{items:CodexItem[];chatId:string;runId:string;onStepExpanded?:()=>void}){
 return <div className="codex-items">
   {codexVisibleItems(items).map(item=><ChatExecutionStep key={(item.thread_id||'root')+':'+item.id} onExpanded={onStepExpanded}>
     <CodexItemView item={item} chatId={chatId} runId={runId}/>
   </ChatExecutionStep>)}
 </div>;
}
function CodexItemView({item,chatId,runId}:{item:CodexItem;chatId:string;runId:string}){
 const initial:CodexOutputPage={text:item.output||'',total:item.output_total??(item.output?.length||0),next_offset:item.output_next_offset??null,truncated:!!item.output_truncated};
 const [loaded,setLoaded]=useState<{base:string;page:CodexOutputPage}|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const controller=useRef<AbortController|null>(null);const page=loaded?.base===initial.text?loaded.page:initial;
 useEffect(()=>()=>{controller.current?.abort()},[]);
 const load=async()=>{if(controller.current||page.next_offset===null)return;const active=new AbortController();controller.current=active;setBusy(true);setError('');const offset=page.next_offset;try{
 const next=await chatRequest<CodexOutputPage>('/'+chatId+'/codex-items/'+encodeURIComponent(item.id)+'/output?'+new URLSearchParams({run_id:runId,thread_id:item.thread_id||'',offset:String(offset),limit:'32000'}),'GET',undefined,active.signal);
 if(!active.signal.aborted)setLoaded({base:initial.text,page:appendCodexOutputPage(page,offset,next)});
 }catch(e){if(!active.signal.aborted)setError(e instanceof Error?e.message:String(e))}finally{if(controller.current===active){controller.current=null;if(!active.signal.aborted)setBusy(false)}}};
 const typeLabels:Record<string,string>={
   commandExecution:t('执行命令','Command'),mcpToolCall:t('MCP 工具调用','MCP tool call'),
   fileChange:t('文件变更','File change'),webSearch:t('搜索网页','Web search'),
   agentMessage:t('助手消息','Assistant message'),collabAgentToolCall:t('协作代理调用','Agent collaboration'),
 };
 const statusLabels:Record<string,string>={
   inProgress:t('执行中','Running'),running:t('执行中','Running'),completed:t('已完成','Completed'),
   failed:t('未完成','Failed'),cancelled:t('已取消','Cancelled'),interrupted:t('已中断','Interrupted'),
 };
 return <details className="codex-step">
   <summary><strong>{typeLabels[item.type]||item.type}</strong><small>{item.status?(statusLabels[item.status]||item.status):t('已记录','Recorded')}</small></summary>
   {item.thread_id&&<small>{t('线程','Thread')} · {item.thread_id}</small>}
   <pre>{JSON.stringify(item.data,null,2)}</pre>
   {page.text&&<pre>{page.text}</pre>}
   {page.next_offset!==null&&<button type="button" className="secondary" disabled={busy} onClick={()=>void load()}>{t('读取后续输出','Load next output')}</button>}
   {page.truncated&&<small>{t('输出达到保留上限或数据已截断。','Output reached the retention limit or was truncated.')}</small>}
   {error&&<p role="alert">{error}</p>}
 </details>
}
export function CodexQuestionForm({request,chatId,activeRun,onUpdate}:{request:CodexQuestionRequest;chatId:string;activeRun:string|null;onUpdate:(chat:Chat)=>void}){
 const [values,setValues]=useState<Record<string,string>>({}),[busy,setBusy]=useState(false),[error,setError]=useState('');const pending=useRef(false);
 const actionable=request.status==='pending'&&activeRun===request.run_id;
 useEffect(()=>{if(!actionable)setValues({})},[actionable]);
 const submit=async()=>{if(!actionable||pending.current)return;pending.current=true;setBusy(true);setError('');try{const answers=codexQuestionAnswers(request.questions,values);onUpdate(await chatRequest<Chat>('/'+chatId+'/codex-requests/'+encodeURIComponent(request.id),'POST',{run_id:request.run_id,answers}));setValues({})}catch(e){setError(e instanceof Error?e.message:String(e))}finally{pending.current=false;setBusy(false)}};
 return <section className="codex-questions" aria-label={t('Codex 提问','Codex questions')}>{request.questions.map(question=><fieldset key={question.id} disabled={!actionable||busy}><legend>{question.header||question.question}</legend>{question.header&&<p>{question.question}</p>}{!question.isSecret&&question.options?.map(option=><label key={option.label}><input type="radio" name={request.id+'-'+question.id} checked={values[question.id]===option.label} onChange={()=>setValues(old=>({...old,[question.id]:option.label}))}/>{option.label}<small>{option.description}</small></label>)}{(question.isSecret||!question.options?.length||question.isOther)&&<label>{t('回答','Answer')}<input type={question.isSecret?'password':'text'} autoComplete="off" value={values[question.id]||''} onChange={e=>setValues(old=>({...old,[question.id]:e.target.value}))}/></label>}</fieldset>)}{actionable?<button type="button" disabled={busy} onClick={()=>void submit()}>{t('提交回答','Submit answers')}</button>:<small>{request.status==='pending'?t('该运行已结束','This run has ended'):request.status}</small>}{error&&<p role="alert">{error}</p>}</section>
}
