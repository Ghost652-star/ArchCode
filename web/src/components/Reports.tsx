import {useEffect,useState} from 'react'
import {jsonFetch} from '../api'
import {toolTitle} from './toolPresentation'

type FileSummary={path:string;rel?:string;tree?:string;writes:number;conflict:boolean;incomplete:boolean;created:boolean;added?:number;removed?:number}
type VerificationItem={id:string;name:string;status:string;exit_code?:number|null;validity:string;reason?:string;started_at?:number;ended_at?:number|null;background?:boolean;turn_id?:string;from_turn?:boolean}
type VerificationSummary={verified:number;stale:number;failed:number;running:number;total:number;state:string}
type EventRow={kind:string;ts:number;model?:string;status?:string;offset?:number;failed?:boolean;name?:string;code?:number;inputs?:number;outputs?:number;read?:number;write?:number;role?:string;child?:string;path?:string;reason?:string;files?:FileSummary[];items?:VerificationItem[];summary?:VerificationSummary;plan?:{title?:string;acceptance?:string[]}|null}
type Change={path:string;rel?:string;before:string|null;after:string|null;conflict:boolean;incomplete?:boolean;added?:number;removed?:number}
type Preview={token:string;rows:Change[]}

export default function Reports({id,branch}:{id:string;branch:(id:string,text:string,files?:import('../components/Attachments').Attachment[])=>void}){
  const [ids,setIds]=useState<string[]>([])
  const [tid,setTid]=useState('')
  const [events,setEvents]=useState<EventRow[]>([])
  const [preview,setPreview]=useState<Preview>()
  const [paths,setPaths]=useState<string[]>([])
  const [message,setMessage]=useState('')
  const [visible,setVisible]=useState(false)
  const [revision,refresh]=useState(0)
  const url=(path:string)=>'/api/turns/'+tid+'/'+path+'?session_id='+encodeURIComponent(id)
  useEffect(()=>{
    if(!visible)return
    const c=new AbortController()
    const load=()=>jsonFetch<string[]>('/api/sessions/'+id+'/turns',{signal:c.signal}).then(list=>{
      setIds(list)
      setTid(v=>list.includes(v)?v:list[0]??'')
    }).catch(e=>{if(!c.signal.aborted)setMessage(String(e))})
    void load()
    const timer=setInterval(load,5000)
    return ()=>{c.abort();clearInterval(timer)}
  },[id,visible,revision])
  useEffect(()=>{
    setEvents([])
    setPreview(undefined)
    if(!tid||!visible)return
    const c=new AbortController()
    const load=()=>jsonFetch<EventRow[]>(url('report'),{signal:c.signal}).then(setEvents)
      .catch(e=>{if(!c.signal.aborted)setMessage(String(e))})
    void load()
    const timer=setInterval(load,3500)
    return ()=>{c.abort();clearInterval(timer)}
  },[tid,visible,revision])
  const start=events[0]
  const endEvent=events.find(e=>e.kind==='end')
  const tools=events.filter(e=>e.kind==='tool')
  const failedTools=tools.filter(e=>e.failed)
  const checks=events.filter(e=>e.kind==='command')
  const verified=checks.filter(e=>e.name&&e.name!=='Bash')
  const tokens=events.filter(e=>e.kind==='usage').reduce((n,e)=>n+(e.inputs??0)+(e.outputs??0)+(e.read??0)+(e.write??0),0)
  const children=events.filter(e=>e.kind==='child')
  const ends=new Map(events.filter(e=>e.kind==='child_end').map(e=>[e.child,e.status]))
  const activeChildren=children.filter(e=>!ends.has(e.child))
  const failedChildren=children.filter(e=>ends.has(e.child)&&ends.get(e.child)!=='completed')
  const files=events.find(e=>e.kind==='files')?.files??[]
  const verificationEvent=events.find(e=>e.kind==='verifications')
  const verifications=verificationEvent?.items??[]
  const vSummary=verificationEvent?.summary
  const planAcceptance=verificationEvent?.plan?.acceptance??[]
  const validityText=(v:string)=>v==='current'?'已验证有效':v==='possibly_stale'?'可能过期':v==='unverified'?'未验证':'未知'
  const vStatusText=(v:string)=>v==='passed'?'通过':v==='failed'?'失败':v==='running'?'运行中':v==='cancelled'?'已取消':v==='timed_out'?'超时':v==='outcome_unknown'?'结果未知':'未知'
  const unprotected=events.filter(e=>e.kind==='unprotected')
  const modified=files.filter(f=>f.writes>0&&!f.incomplete)
  const added=files.reduce((n,f)=>n+(f.added??0),0)
  const removed=files.reduce((n,f)=>n+(f.removed??0),0)
  const status=endEvent?.status??(start?.offset!=null?'进行中或未记录结束':'—')
  const summary=[
    start && new Date(start.ts*1000).toLocaleString()+' · '+(start.model||((start as {restore?:string}).restore?'文件恢复':'恢复操作')),
    '主任务 '+(status==='finished'?'完成':status==='failed'?'失败':status==='cancelled'?'已取消':status),
    '文件 '+files.length+' 个'+(added||removed?`（+${added} -${removed}）`:''),
    '工具 '+tools.length+' 次 · 失败 '+failedTools.length+' 次'+(failedTools.length?`（${[...new Set(failedTools.map(t=>toolTitle(t.name??'')))].join('、')}）`:''),
    '子任务 '+children.length+' 个 · 失败 '+failedChildren.length+' 个'+(activeChildren.length?` · 运行中 ${activeChildren.length} 个`:''),
    '模型用量 '+tokens+' tokens',
    ...verifications.slice(-8).map(v=>(v.status==='passed'?'✓ ':v.status==='failed'?'✗ ':v.status==='running'?'● ':'— ')+v.name+' · '+vStatusText(v.status)+(v.exit_code!=null?' · 退出码 '+v.exit_code:'')+' · '+validityText(v.validity)+(v.validity==='possibly_stale'&&v.reason?'（'+v.reason+'）':'')),
    ...(verifications.length===0?['未记录可识别的测试或构建命令（不采信模型自述）']:[]),
    ...(vSummary&&vSummary.stale>0?['验证汇总：'+vSummary.verified+' 项有效 · '+vSummary.stale+' 项可能过期'+(vSummary.failed?' · '+vSummary.failed+' 项失败':'')]:[]),
    ...(planAcceptance.length?['计划验收项：'+planAcceptance.join('；')+'（以验证记录为准，未验证项不视为完成）']:[]),
    ...unprotected.map(e=>'未保护写入 '+e.path+(e.reason?` (${e.reason})`:'')),
    ...(files.some(f=>f.conflict)?['存在冲突或中断的文件改动，撤销前请核对']:[])
  ].filter(Boolean).join('\n')
  async function act(action:string){
    setMessage('')
    try{
      if(action==='branch'){
        if(!confirm('从本轮开始前创建会话，使用当前磁盘文件，不会自动恢复文件。原指令将放回输入框。'))return
        const data=await jsonFetch<{id:string;text:string;attachments?:import('../components/Attachments').Attachment[]}>('/api/sessions/'+id+'/branch',{method:'POST',body:JSON.stringify({offset:start.offset})})
        branch(data.id,data.text,data.attachments)
      }else if(action==='preview'){
        const p=await jsonFetch<Preview>(url('restore/preview'),{method:'POST'})
        setPreview(p)
        setPaths(p.rows.filter(r=>!r.conflict).map(r=>r.path))
      }else if(action==='restore'&&preview){
        if(!confirm('确认恢复所选 '+paths.length+' 个文件？本轮新建文件将被删除，Bash/Git 等命令副作用不会撤销。'))return
        const result=await jsonFetch<{failed:string[];inverse:string;restored?:string[]}>(url('restore'),{method:'POST',body:JSON.stringify({paths,token:preview.token})})
        setMessage(result.failed.length?`已恢复 ${result.restored?.length??0} 个；未恢复 ${result.failed.join('、')}`:'恢复完成，可从最新恢复记录反向恢复')
        setPreview(undefined)
        setTid(result.inverse)
        refresh(v=>v+1)
      }else await navigator.clipboard.writeText(summary)
    }catch(e){setMessage(String(e))}
  }
  return <details className="turnReport" onToggle={e=>setVisible(e.currentTarget.open)}>
    <summary>执行报告与文件恢复</summary>
    <button onClick={()=>refresh(v=>v+1)}>刷新</button>
    {ids.length?<select aria-label="执行轮次" value={tid} onChange={e=>{setTid(e.target.value);setPreview(undefined);setMessage('')}}>
      {ids.map((key,i)=><option key={key} value={key}>记录 {ids.length-i} · {key.slice(0,8)}</option>)}
    </select>:'暂无轮次记录'}
    {start&&<>
      <pre className="opReport" style={{whiteSpace:'pre-wrap'}}>{summary}</pre>
      <button onClick={()=>act('copy')}>复制 Markdown 报告</button>
      {start.offset!=null&&<button onClick={()=>act('branch')}>分支重试</button>}
      <button onClick={()=>act('preview')}>预览撤销</button>
      {files.length>0&&<div className="opFiles">
        {files.map(f=><div key={f.path}>
          <span>{f.created?'A':'M'} {f.path}</span>
          <span>{f.added!=null&&`+${f.added}`}{f.removed!=null&&` -${f.removed}`}</span>
          {f.conflict&&<em>冲突</em>}
          {f.rel&&<button type="button" onClick={async()=>{
            try{
              await jsonFetch('/api/turns/'+tid+'/artifacts?'+new URLSearchParams({session_id:id}),{method:'POST',body:JSON.stringify({path:f.rel,worktree:f.tree??''})})
              window.dispatchEvent(new Event('archcode-artifacts'))
              setMessage('已添加到交付物：'+f.rel)
            }catch(e){setMessage(String(e))}
          }}>添加到交付物</button>}
        </div>)}
      </div>}
      {verifications.length>0&&<div className="opFiles" aria-label="验证记录">
        {verifications.slice().reverse().slice(0,10).map(v=><div key={v.id}>
          <span>{(v.status==='passed'?'✓':v.status==='failed'?'✗':v.status==='running'?'●':'—')+' '+v.name+(v.exit_code!=null?' · 退出码 '+v.exit_code:'')}{v.background?' · 后台':''}</span>
          <span data-validity={v.validity}>{vStatusText(v.status)+' · '+validityText(v.validity)}{v.validity==='possibly_stale'&&v.reason?'：'+v.reason:''}</span>
        </div>)}
        {planAcceptance.length>0&&<p className="opHint">计划验收项：{planAcceptance.join('；')}</p>}
      </div>}
      {verifications.length===0&&<p className="opHint">未记录可识别的测试或构建命令，当前没有经过验证的结果（不采信模型自述）。</p>}
      {failedTools.length>0&&<p className="opHint">失败工具：{failedTools.map(t=>`${toolTitle(t.name??'')}${t.ts?` @${new Date(t.ts*1000).toLocaleTimeString()}`:''}`).join('、')}</p>}
      {preview&&<div className="opPreview">
        <p>仅撤销受控文件写入（Edit/Write）；Bash、Git 与 MCP 副作用不会撤销。已重新校验当前文件，冲突项不可勾选。</p>
        {preview.rows.length===0&&<p>本轮没有可恢复的受控写入。</p>}
        {preview.rows.map(r=><label key={r.path} style={{display:'block'}}>
          <input type="checkbox" checked={paths.includes(r.path)} disabled={r.conflict}
            onChange={e=>setPaths(e.target.checked?[...paths,r.path]:paths.filter(x=>x!==r.path))}/>
          {r.path} · {r.conflict?(r.incomplete?'未完成写入，需人工核验':'文件已变化或快照损坏，冲突跳过'):!r.before?'删除本轮新建文件':'恢复原始字节'}
          {r.added!=null&&r.removed!=null&&<small>（+{r.added} -{r.removed}）</small>}
        </label>)}
        <button disabled={!paths.length} onClick={()=>act('restore')}>确认恢复所选文件</button>
      </div>}
    </>}
    <p role="status">{message}</p>
  </details>
}
