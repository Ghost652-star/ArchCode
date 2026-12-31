import {useEffect,useMemo,useState} from 'react'
import RuntimeResources from './RuntimeResources'
import {jsonFetch} from '../api'
import './turn.css'

type Row={day:string;model:string;provider:string;role:string;session:string;requests:number;inputs:number;outputs:number;hits:number;writes:number;unknown_cache:number;priced:number;currency:string|null;cost:number|null}
type Config={roles:Record<string,string>;prices:Record<string,[string,number,number,number,number]>;presets:Record<string,Record<string,string>>;checkpoint_days:number;checkpoint_gib:number;usage_days:number;diagnostics:boolean}
type Size={bytes:number;files:number}
type Data={settings:Config;providers:{name:string;model:string;protocol?:string}[];usage:Row[];sizes:Record<string,Size>}
type Trace={ts:number;category:string;name:string;state:string;task:string;turn:string;layer?:string;ms?:number;detail?:string}

const BUILTIN=['Explore','Plan','general-purpose']
const SIZE_LABELS:Record<string,string>={'sessions':'会话历史','checkpoints':'文件检查点','search_index':'搜索索引','usage':'使用统计','tool_results':'工具结果','diagnostics':'诊断日志','memory':'长期记忆','artifacts':'交付物记录','plans':'计划文件','jobs':'后台命令日志','teams':'团队状态','worktrees':'Worktree 副本','debug_log':'调试日志','appearance':'背景壁纸'}
const ROLES:Record<string,string>={main:'主 Agent',sub:'子 Agent',compact:'上下文压缩',memory:'记忆提取'}
const fmtBytes=(n:number)=>n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KiB':n<1073741824?(n/1048576).toFixed(1)+' MiB':(n/1073741824).toFixed(2)+' GiB'

function download(name:string,body:string){
  const url=URL.createObjectURL(new Blob([body],{type:'text/plain;charset=utf-8'}))
  const a=document.createElement('a')
  a.download=name
  a.href=url
  a.click()
  setTimeout(()=>URL.revokeObjectURL(url),5000)
}

export default function Operations({workspace,scope,sessionId}:{workspace:string;scope:string;sessionId:string|null}){
  const [range,setRange]=useState<'1'|'7'|'30'|'365'|'custom'>('7')
  const [from,setFrom]=useState('')
  const [to,setTo]=useState('')
  const [data,setData]=useState<Data>()
  const [events,setEvents]=useState<Trace[]>([])
  const [message,setMessage]=useState('')
  const [filter,filterBy]=useState('')
  const [category,setCategory]=useState('all')
  const [rev,reload]=useState(0)
  const [busy,setBusy]=useState(false)
  const [unified,setUnified]=useState('')
  const [presetName,setPresetName]=useState('')
  const qs=new URLSearchParams({workspace,scope})
  const base='/api/operations?'+qs
  const windowMs=useMemo(()=>{
    const start=new Date(); start.setHours(0,0,0,0)
    if(range==='custom'){
      const s=from?new Date(from+'T00:00:00').getTime():Date.now()-6*86400000
      const e=to?new Date(to+'T23:59:59').getTime():Date.now()
      return {since:Math.floor(s/1000),until:Math.floor(e/1000)}
    }
    start.setDate(start.getDate()-Number(range)+1)
    return {since:Math.floor(start.getTime()/1000),until:Math.floor(Date.now()/1000)+60}
  },[range,from,to,rev])

  useEffect(()=>{
    const c=new AbortController()
    jsonFetch<Data>(base+'&since='+windowMs.since+'&until='+windowMs.until,{signal:c.signal}).then(setData).catch(e=>{if(!c.signal.aborted)setMessage(String(e))})
    if(sessionId)jsonFetch<Trace[]>('/api/diagnostics/events?session_id='+encodeURIComponent(sessionId),{signal:c.signal})
      .then(setEvents).catch(()=>{})
    return ()=>c.abort()
  },[base,windowMs,sessionId,rev])

  const totals=useMemo(()=>{
    const rows=data?.usage??[]
    const input=rows.reduce((n,r)=>n+r.inputs+r.hits+r.writes,0)
    const output=rows.reduce((n,r)=>n+r.outputs,0)
    const requests=rows.reduce((n,r)=>n+r.requests,0)
    const hits=rows.reduce((n,r)=>n+r.hits,0)
    const unknownCache=rows.some(r=>r.unknown_cache>0)
    const currencies=new Map<string,{value:number;unpriced:number}>()
    for(const r of rows){
      const key=r.currency??''
      const item=currencies.get(key)??{value:0,unpriced:0}
      item.value+=r.cost??0
      if(r.cost==null)item.unpriced+=r.requests
      else item.unpriced+=Math.max(0,r.requests-r.priced)
      currencies.set(key,item)
    }
    return {input,output,requests,hits,unknownCache,currencies}
  },[data])

  const byModel=useMemo(()=>{
    const map=new Map<string,Row>()
    for(const r of data?.usage??[]){
      const key=[r.model,r.provider,r.role,r.currency].join('\u0001')
      const row=map.get(key)??{...r,requests:0,inputs:0,outputs:0,hits:0,writes:0,cost:null,priced:0,unknown_cache:0}
      row.requests+=r.requests; row.inputs+=r.inputs; row.outputs+=r.outputs; row.hits+=r.hits; row.writes+=r.writes
      row.unknown_cache+=r.unknown_cache; row.priced+=r.priced
      row.cost=(r.cost==null&&row.cost==null)?null:(row.cost??0)+(r.cost??0)
      map.set(key,row)
    }
    return [...map.values()].sort((a,b)=>b.inputs+b.outputs-(a.inputs+a.outputs))
  },[data])

  const days=useMemo(()=>{
    const map=new Map<string,{input:number;output:number}>()
    for(const r of data?.usage??[]){
      const row=map.get(r.day)??{input:0,output:0}
      row.input+=r.inputs+r.hits+r.writes; row.output+=r.outputs
      map.set(r.day,row)
    }
    return [...map.entries()].sort((a,b)=>a[0].localeCompare(b[0]))
  },[data])
  const maxDay=Math.max(1,...days.map(([,v])=>v.input+v.output))

  useEffect(()=>{ if(data&&!unified&&data.providers.length)setUnified(data.providers[0].name) },[data,unified])

  if(!data)return <p>{message||'正在读取运行数据…'}</p>
  const {usage,sizes,settings,providers}=data
  const roles=settings.roles??{}
  const prices=settings.prices??{}
  const presets=settings.presets??{}
  const roleNames=[...new Set([...BUILTIN,...Object.keys(roles)])]
  const models=[...new Set([...providers.map(p=>p.model),...Object.keys(prices)])]

  function update(change:Partial<Config>){
    setData({...data!,settings:{...settings,...change}})
  }
  function setRole(role:string,value:string){
    update({roles:{...roles,[role]:value}})
  }
  async function run(kind:string){
    setBusy(true); setMessage('')
    try{
      if(kind==='save'){
        await jsonFetch(base,{method:'PUT',body:JSON.stringify({roles,prices,presets,
          checkpoint_days:settings.checkpoint_days,checkpoint_gib:settings.checkpoint_gib,
          usage_days:settings.usage_days,diagnostics:settings.diagnostics})})
        setMessage('配置已保存')
      }else if(kind==='rebuild'){
        await jsonFetch('/api/sessions/search/rebuild?'+qs,{method:'POST'})
        setMessage('搜索索引已重建')
      }else if(kind==='usage'){
        if(!confirm(`清除 ${settings.usage_days} 天前的用量统计？`))return
        const res=await jsonFetch<{removed:number}>('/api/operations/usage?'+qs+'&before='+(Date.now()/1000-settings.usage_days*86400),{method:'DELETE'})
        setMessage('已清理 '+res.removed+' 条用量记录')
      }else if(kind==='checkpoints'){
        const res=await jsonFetch<{manifests:number;objects:number;freed:number}>('/api/operations/checkpoints/clean?workspace='+encodeURIComponent(workspace),{method:'POST',body:JSON.stringify({clear:false})})
        setMessage(`已清理 ${res.manifests} 份过期清单、${res.objects} 个快照对象，释放 ${fmtBytes(res.freed)}`)
      }else if(kind==='checkpoints-all'){
        if(!confirm('清空全部检查点清单？不会删除项目源文件，但将无法撤销历史改动。'))return
        const res=await jsonFetch<{manifests:number;objects:number;freed:number}>('/api/operations/checkpoints/clean?workspace='+encodeURIComponent(workspace),{method:'POST',body:JSON.stringify({clear:true})})
        setMessage(`已清空 ${res.manifests} 份清单，释放 ${fmtBytes(res.freed)}`)
      }else if(kind==='tool-results'){
        if(!confirm('清理全部已落盘的工具结果？历史会话中引用这些结果的消息可能无法回读。'))return
        const res=await jsonFetch<{removed:number;freed:number;failed:number}>('/api/operations/tool-results?workspace='+encodeURIComponent(workspace),{method:'DELETE'})
        setMessage(`已清理 ${res.removed} 个文件，释放 ${fmtBytes(res.freed)}`+(res.failed?`，${res.failed} 个失败`:'，全部成功'))
      }else if(kind==='diagnostics'){
        await jsonFetch('/api/operations/diagnostics?workspace='+encodeURIComponent(workspace),{method:'DELETE'})
        setMessage('详细诊断日志已清理')
      }else if(kind==='commands'){
        if(!confirm('清理已结束的后台命令日志与记录？运行中的命令不受影响，项目文件不会被删除。'))return
        const res=await jsonFetch<{removed:number;freed:number;failed:number}>('/api/operations/commands?workspace='+encodeURIComponent(workspace),{method:'DELETE'})
        setMessage(`已清理 ${res.removed} 个命令日志，释放 ${fmtBytes(res.freed)}`+(res.failed?`，${res.failed} 个失败`:'，全部成功'))
      }
      reload(v=>v+1)
    }catch(e){setMessage(String(e))}finally{setBusy(false)}
  }

  function csv(){
    if(!usage.length)return
    const keys=Object.keys(usage[0])
    download('usage.csv',[keys.join(','),...usage.map(row=>keys.map(k=>'"'+String(row[k as keyof Row]??'').replace(/^[=+@-]/,"'$&").replaceAll('"','""')+'"').join(','))].join('\n'))
  }
  const visible=events.filter(e=>(category==='all'||e.category===category)
    &&[e.category,e.name,e.state,e.task,e.turn,e.layer,e.detail].join(' ').toLowerCase().includes(filter.toLowerCase()))
  const categories=[...new Set(events.map(e=>e.category))]
  const totalSize=Object.values(sizes).reduce((n,v)=>n+(v?.bytes??0),0)

  return <div className="turnReport operations">
      <RuntimeResources/>
    <p role="status">{message}</p>
    <section className="opCards">
      <div><small>总 Token</small><b>{totals.input+totals.output>0?(totals.input+totals.output).toLocaleString():'0'}</b></div>
      <div><small>缓存读取占比</small><b>{totals.unknownCache?'未知':totals.input>0?(totals.hits/totals.input*100).toFixed(1)+'%':'—'}</b></div>
      <div><small>模型请求</small><b>{totals.requests}</b></div>
      <div><small>预估费用</small><b>{totals.currencies.size===0?'未配置价格':[...totals.currencies.entries()].map(([c,v])=>(c||'未知')+' '+((v.value===0&&v.unpriced)?'未知':v.value.toFixed(4)+(v.unpriced?'（部分未知）':''))).join(' · ')}</b></div>
    </section>

    <details open><summary>用量统计 · 最近 {usage.length} 条汇总</summary>
      <div className="opRow">
        <select aria-label="统计范围" value={range} onChange={e=>setRange(e.target.value as typeof range)}>
          {[['1','今天'],['7','最近 7 天'],['30','最近 30 天'],['365','最近一年'],['custom','自定义']].map(([v,l])=><option key={v} value={v}>{l}</option>)}
        </select>
        {range==='custom'&&<><input type="date" aria-label="开始日期" value={from} onChange={e=>setFrom(e.target.value)}/><span>至</span><input type="date" aria-label="结束日期" value={to} onChange={e=>setTo(e.target.value)}/></>}
        <button onClick={()=>reload(v=>v+1)}>刷新</button>
        <button disabled={!usage.length} onClick={csv}>导出 CSV</button>
      </div>
      {!usage.length&&<p>暂无用量记录，仅统计启用后的模型请求（主任务、子任务、压缩和记忆提取）。</p>}
      {days.length>0&&<div className="opTrend" aria-label="每日 Token 趋势">
        {days.map(([day,v])=><div key={day} title={`${day} · 输入 ${v.input} · 输出 ${v.output}`}>
          <span style={{height:Math.max(2,(v.input+v.output)/maxDay*46)+'px'}}/>
          <small>{day.slice(5)}</small>
        </div>)}
      </div>}
      {byModel.length>0&&<div className="opTable">
        <div className="opHead"><span>模型 / 供应商</span><span>角色</span><span>请求</span><span>输入</span><span>输出</span><span>缓存读</span><span>费用</span></div>
        {byModel.map((r,i)=><div key={i}>
          <span title={r.session}>{r.model}<small>{r.provider||'默认'}</small></span>
          <span>{ROLES[r.role]??r.role}</span>
          <span>{r.requests}</span>
          <span>{r.inputs.toLocaleString()}</span>
          <span>{r.outputs.toLocaleString()}</span>
          <span>{r.unknown_cache===r.requests?'未知':r.hits.toLocaleString()}</span>
          <span>{r.cost==null?'未知':`${r.currency??''} ${r.cost.toFixed(5)}`}</span>
        </div>)}
      </div>}
    </details>

    <details><summary>子 Agent 模型策略 · {scope==='project'?'项目':'用户'}</summary>
      <p className="opHint">优先级：任务显式指定 → Agent 定义 → 项目角色映射 → 用户角色映射 → 继承当前主模型。修改后对下一次子任务启动生效。</p>
      <div className="opRow">
        <label>统一模型
          <select value={unified} onChange={e=>setUnified(e.target.value)}>
            <option value="">继承主 Agent</option>
            {providers.map(p=><option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
          </select>
        </label>
        <button onClick={()=>{const next:Record<string,string>={...roles};for(const role of roleNames)next[role]=unified;update({roles:next})}}>应用到全部角色</button>
        <button title="多供应商时把 Explore / Plan 分配到不同供应商，其余角色继承主模型" onClick={()=>{
          const map:Record<string,string>={}
          roleNames.forEach((role,i)=>{map[role]=(providers.length>1&&i<2)?providers[i].name:(i<2?providers[0]?.name??'':'')})
          update({roles:map})
        }}>均衡模式</button>
      </div>
      {roleNames.map(role=><label key={role} className="opLine">{role}
        <select value={roles[role]||''} onChange={e=>setRole(role,e.target.value)}>
          <option value="">继承主 Agent</option>
          {providers.map(p=><option key={p.name} value={p.name}>{p.name} · {p.model}</option>)}
        </select>
      </label>)}
      <div className="opRow">
        <input placeholder="预设名称" value={presetName} onChange={e=>setPresetName(e.target.value)}/>
        <button disabled={!presetName.trim()} onClick={()=>{update({presets:{...presets,[presetName.trim()]:{...roles}}});setPresetName('')}}>保存当前为预设</button>
        {Object.keys(presets).map(name=><span key={name} className="opChip">{name}
          <button onClick={()=>update({roles:{...presets[name]}})}>载入</button>
          <button onClick={()=>{const next={...presets};delete next[name];update({presets:next})}}>删</button></span>)}
      </div>

      <h4>模型价格（每百万 Token）</h4>
      {models.map(model=>{
        const rate=prices[model]
        return <div key={model} className="opPrice">{model}
          {rate?<>
            <select aria-label={`${model} 货币`} value={rate[0]} onChange={e=>update({prices:{...prices,[model]:[e.target.value,rate[1],rate[2],rate[3],rate[4]]}})}><option>CNY</option><option>USD</option></select>
            {(['输入','输出','缓存读','缓存写'] as const).map((label,i)=><label key={label}>{label}
              <input aria-label={`${model} ${label}`} type="number" min="0" step="any" value={rate[i+1]}
                onChange={e=>{const next=rate.slice() as [string,number,number,number,number];next[i+1]=Math.max(0,Number(e.target.value)||0);update({prices:{...prices,[model]:next}})}}/></label>)}
            <button onClick={()=>{const next={...prices};delete next[model];update({prices:next})}}>移除</button>
          </>:<button onClick={()=>update({prices:{...prices,[model]:['CNY',0,0,0,0]}})}>配置价格</button>}
        </div>
      })}
      <button disabled={busy} onClick={()=>run('save')}>保存策略与价格</button>
    </details>

    <details><summary>保留策略与诊断</summary>
      <label className="opLine">检查点保留（天）<input type="number" min="1" max="3650" value={settings.checkpoint_days} onChange={e=>update({checkpoint_days:Math.max(1,Math.min(3650,Number(e.target.value)||30))})}/></label>
      <label className="opLine">项目快照容量上限（GiB）<input type="number" min="0.05" max="1024" step="0.05" value={settings.checkpoint_gib} onChange={e=>update({checkpoint_gib:Math.max(0.05,Math.min(1024,Number(e.target.value)||1))})}/></label>
      <label className="opLine">用量统计保留（天）<input type="number" min="1" max="3650" value={settings.usage_days} onChange={e=>update({usage_days:Math.max(1,Math.min(3650,Number(e.target.value)||365))})}/></label>
      <label className="opLine">详细诊断日志（默认关闭，开启后保留 7 天、最多 50 MiB）<input type="checkbox" checked={settings.diagnostics} onChange={e=>update({diagnostics:e.target.checked})}/></label>
      <button disabled={busy} onClick={()=>run('save')}>保存策略</button>
    </details>

    <details><summary>当前会话运行事件 · {events.length}</summary>
      <div className="opRow">
        <select aria-label="事件类别" value={category} onChange={e=>setCategory(e.target.value)}>
          <option value="all">全部</option>
          {categories.map(c=><option key={c}>{c}</option>)}
        </select>
        <input placeholder="筛选名称、状态或任务" value={filter} onChange={e=>filterBy(e.target.value)}/>
        <button onClick={()=>download('events.json',JSON.stringify(visible,null,2))}>导出脱敏事件</button>
        <button onClick={()=>{void navigator.clipboard.writeText(JSON.stringify(visible,null,2));setMessage('已复制脱敏事件')}}>复制脱敏事件</button>
      </div>
      <p className="opHint">仅记录结构化结果与原因码（权限层级、Hook 结果、审批决定、限流/重试、压缩与记忆状态），不保存密钥、参数或工具输出。</p>
      {!visible.length&&<p>当前会话暂无诊断事件。</p>}
      <div className="opEvents">
        {visible.slice(-200).reverse().map((e,i)=><div key={i}>
          <time>{new Date(e.ts*1000).toLocaleTimeString()}</time>
          <b>{e.category}</b>
          <span>{e.name||'—'}</span>
          <em data-state={e.state}>{e.state}</em>
          {e.layer&&<small>层级 {e.layer}</small>}
          {e.ms!=null&&<small>{e.ms}ms</small>}
          {e.detail&&<small>{e.detail}</small>}
          {e.task&&<small>任务 {e.task}</small>}
        </div>)}
      </div>
    </details>

    <details><summary>项目存储 · {fmtBytes(totalSize)}</summary>
      {Object.entries(sizes).map(([name,info])=><div key={name} className="opLine">
        <span>{SIZE_LABELS[name]??name}</span>
        <span>{fmtBytes(info?.bytes??0)} <small>{info?.files??0} 个文件</small></span>
      </div>)}
      <div className="opRow">
        <button disabled={busy} onClick={()=>run('rebuild')}>重建搜索索引</button>
        <button disabled={busy} onClick={()=>run('checkpoints')}>清理过期检查点</button>
        <button disabled={busy} onClick={()=>run('checkpoints-all')}>清空检查点</button>
        <button disabled={busy} onClick={()=>run('tool-results')}>清理工具结果</button>
        <button disabled={busy} onClick={()=>run('usage')}>清理旧用量</button>
        <button disabled={busy} onClick={()=>run('diagnostics')}>清理诊断日志</button>
        <button disabled={busy} onClick={()=>run('commands')}>清理命令日志</button>
      </div>
      <p className="opHint">检查点默认保留 {settings.checkpoint_days} 天、单项目 {settings.checkpoint_gib} GiB 上限；清理只删除快照清单与对象，不会删除项目源文件，也不会触碰会话 JSONL。任务运行中不允许清理。</p>
    </details>
  </div>
}
