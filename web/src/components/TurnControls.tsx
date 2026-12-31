import { useEffect, useState } from 'react'
import { jsonFetch } from '../api'
import type { Clip, HistoryRef } from '../state/sessionState'
import './turn.css'

function selected(): Clip | undefined {
  const sel=window.getSelection()
  if(!sel?.rangeCount || sel.isCollapsed) return
  const range=sel.getRangeAt(0)
  const root=range.startContainer.parentElement?.closest<HTMLElement>('[data-source]')
  if(!root || !root.contains(range.endContainer)) return
  const rows=Array.from(root.querySelectorAll<HTMLElement>('[data-row]')).filter(el=>range.intersectsNode(el))
  if(!rows.length) return
  const diff=root.dataset.source==='diff'
  const old=diff && rows.some(el=>!el.dataset.new)
  const numbers=rows.map(el=>Number(diff ? (old ? el.dataset.old : el.dataset.new) : el.dataset.row))
  if(numbers.some((n,i)=>!n || n!==numbers[0]+i)) return
  const content=rows.map(el=>{
    const r=document.createRange()
    r.selectNodeContents(el)
    if(el.contains(range.startContainer)) r.setStart(range.startContainer,range.startOffset)
    if(el.contains(range.endContainer)) r.setEnd(range.endContainer,range.endOffset)
    const value=r.toString()
    return diff && !el.contains(range.startContainer) ? value.slice(1) :
      diff && r.toString()===el.textContent ? value.slice(1) : value
  }).join('\n')
  if(content.trim()) return {review:root.dataset.review,digest:root.dataset.patch,source:root.dataset.source!,path:root.dataset.path??'',content,
    startLine:numbers[0],endLine:numbers[numbers.length-1],side:diff?(old?'old':'new'):''}
}

type Note={id:string;text:string;status:'pending'|'consumed'|'cancelled'|'undelivered';ts?:number}
type State={turn:string;items:Note[]}
type Props={id:string;running:boolean;draft:string;setDraft:(s:string)=>void;clips:Clip[];change:(c:Clip[])=>void;historyRefs:HistoryRef[];changeHistoryRefs:(r:HistoryRef[])=>void;error:(s:string)=>void}

export function TurnControls({id,running,draft,setDraft,clips,change,historyRefs,changeHistoryRefs,error}:Props){
  const [pick,setPick]=useState<{clip:Clip;x:number;y:number}>()
  const [state,setState]=useState<State>()
  const [busy,setBusy]=useState(false)
  const url='/api/sessions/'+encodeURIComponent(id)+'/steer'
  useEffect(()=>{
    function select(){
      const clip=selected()
      if(!clip){ setPick(undefined); return }
      const sel=window.getSelection()
      if(!sel?.rangeCount) return
      const rect=sel.getRangeAt(0).getBoundingClientRect()
      setPick({clip,x:Math.max(8,Math.min(innerWidth-268,rect.left)),y:Math.max(8,rect.top-44)})
    }
    function clear(){setPick(undefined)}
    document.addEventListener('pointerup',select)
    document.addEventListener('pointerdown',clear)
    document.addEventListener('scroll',clear,true)
    return ()=>{
      document.removeEventListener('pointerup',select)
      document.removeEventListener('pointerdown',clear)
      document.removeEventListener('scroll',clear,true)
    }
  },[])
  useEffect(()=>{
    if(!id)return
    const controller=new AbortController()
    const refresh=()=>jsonFetch<State>(url,{signal:controller.signal}).then(setState).catch(()=>{})
    void refresh()
    const onEvent=()=>{void refresh()}
    window.addEventListener('archcode-steer',onEvent)
    const timer=running?setInterval(refresh,3000):undefined
    return ()=>{controller.abort();clearInterval(timer);window.removeEventListener('archcode-steer',onEvent)}
  },[id,running,url])
  useEffect(()=>{
    if(running)return
    // 任务结束后刷新一次，展示未送达状态
    const controller=new AbortController()
    jsonFetch<State>(url,{signal:controller.signal}).then(setState).catch(()=>{})
    return ()=>controller.abort()
  },[running,url])
  async function send(key?:string){
    setBusy(true)
    try {
      await jsonFetch(key?url+'/'+key:url,key?{method:'DELETE'}:{method:'POST',
        body:JSON.stringify({turn:state?.turn,id:crypto.randomUUID(),text:draft})})
      if(!key)setDraft('')
      setState(await jsonFetch<State>(url))
    }catch(e){error(String(e))}finally{setBusy(false)}
  }
  const now=Date.now()
  const notes=state?.items.filter(n=>n.status==='pending'||n.status==='undelivered'
    ||((n.status==='consumed'||n.status==='cancelled')&&now-(n.ts??0)<8000))??[]
  return <div className="turnExtras">
    {pick && <div className="turnPick" style={{left:pick.x,top:pick.y}} onPointerDown={e=>{e.stopPropagation();e.preventDefault()}}>
      <button type="button" onClick={()=>{
        const next=[...clips,pick.clip]
        if(next.length>10||next.reduce((n,c)=>n+c.content.length,0)>32000) error('最多 10 段，共 32000 字符，请缩小选区')
        else change(next)
        setPick(undefined)
        window.getSelection()?.removeAllRanges()
      }}>引用到对话</button>
      {pick.clip.review && <button type="button" onClick={()=>{
        const next=[...clips,{...pick.clip,comment:''}]
        if(next.length>10||next.reduce((n,c)=>n+c.content.length,0)>32000)return error('最多 10 段，共 32000 字符')
        change(next)
        setPick(undefined)
      }}>批注</button>}
      <button type="button" onClick={()=>{void navigator.clipboard.writeText(pick.clip.content);setPick(undefined)}}>复制代码</button>
    </div>}
    {historyRefs.map((r,i)=><span key={r.reference_id ?? i} className="historyRefChip" title={r.content}>
      <details><summary>历史 · {r.source_title || '原会话'} · {r.role==='assistant'?'助手':'用户'}{r.selection==='selection'?' · 片段':''}</summary><pre>{r.content}</pre></details>
      <button type="button" aria-label={`移除历史引用 ${i+1}`} onClick={()=>changeHistoryRefs(historyRefs.filter((_,j)=>j!==i))}>×</button>
    </span>)}
    {clips.map((c,i)=><span key={i}><details><summary>{c.path||'助手代码'}:{c.startLine}-{c.endLine} {c.side==='old'?'旧版':''}</summary>
      <pre>{c.content}</pre></details>
      {c.comment!==undefined&&<input type="text" aria-label={'批注 '+c.path} placeholder="填写审查意见" maxLength={1000}
        value={c.comment} onChange={e=>change(clips.map((v,j)=>i===j?{...v,comment:e.target.value}:v))}/>}
      <button onClick={()=>change(clips.filter((_,j)=>i!==j))}>×</button></span>)}
    {clips.some(c=>c.comment!==undefined)&&<button type="button" onClick={()=>setDraft(draft.trim()||'请逐项处理以下代码审查意见。')}>加入输入框 · {clips.filter(c=>c.comment!==undefined).length} 条批注</button>}
    {notes.map(n=><span key={n.id} title={n.text} data-steer={n.status}>{n.status==='pending'?'等待接收':n.status==='undelivered'?'未送达':n.status==='consumed'?'已接收':'已撤回'} · {n.text.slice(0,28)}
      {n.status==='pending'&&<button disabled={busy} onClick={()=>send(n.id)}>撤回</button>}
      {n.status==='undelivered'&&<button onClick={()=>setDraft((draft?draft+' ':'')+n.text)}>放回输入框</button>}</span>)}
    {running && draft.trim() && <button title="下次决策接收，不代替权限审批。代码选区请使用排队发送" disabled={busy||!state?.turn||!!clips.length}
      onClick={()=>send()}>补充到当前任务</button>}
  </div>
}
