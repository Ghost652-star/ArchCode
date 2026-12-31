import {useState,useEffect,useRef} from 'react'
import {Minus,Square,X} from 'lucide-react'
import {api,jsonFetch} from './api'
import './desktop.css'

const bridge=(window as unknown as {__TAURI_INTERNALS__?:{invoke:(cmd:string,args:object)=>Promise<unknown>}}).__TAURI_INTERNALS__
export const desktop=!!bridge
export function native<T=unknown>(op:string,value=''){return bridge!.invoke('desktop',{op,value}) as Promise<T>}
type Release={available?:boolean;version?:string;size?:number;phase?:string;notes?:string;bytes?:number;speed?:number}
type Entry={key:string;path:string;size:number|null;parts:Record<string,number>}
type Info={entries:Entry[];report:{os:string;version:string;uptime:number;workspaces:number;running:number;wallpapers?:number;wallpaper_bytes?:number;errors:string[]};path?:string;restart?:boolean}
const store=(action='info',key='user',target='')=>jsonFetch<Info>('/api/desktop/storage',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,key,target})})
const mb=(n=0)=>(n/1048576).toFixed(2)+' MB'
const enabled=(k:string)=>localStorage.getItem('ac-'+k)!=='off'
const names:Record<string,string>={install:'程序安装位置',user:'用户配置与记忆',logs:'运行日志',cache:'WebView 缓存',updates:'更新安装包',sessions:'会话',memory:'记忆','session/tool-results':'工具输出',skills:'技能',agents:'智能体','appearance/wallpapers':'壁纸'}
export function DesktopBar({busy,permission,failed,action}:{busy:boolean;permission:boolean;failed:boolean;action:(key:string)=>void}){
 const previous=useRef(false)
 const lastActivity=useRef(0)
 useEffect(()=>{
   const stream=new EventSource('/api/activities/stream')
   stream.addEventListener("agent",e=>{
     const {data}=e as MessageEvent
     const event=JSON.parse(data)
     if(event.type!=='activity'||!['task','command','plan'].includes(event.kind)||!event.event_id)return
     lastActivity.current=Date.now()
     if(!enabled('tasks'))return
     const muted=JSON.parse(localStorage.getItem('ac-activity-muted')||'[]')
     if(muted.includes(event.workspace_id))return
     const deliver=()=>{
       const key='ac-notified-events'
       const seen:string[]=JSON.parse(localStorage.getItem(key)||'[]')
       if(seen.includes(event.event_id))return
       localStorage.setItem(key,JSON.stringify([...seen.slice(-99),event.event_id]))
       const subject=event.kind==='plan'?'计划':event.kind==='command'?'后台命令':'子任务'
       const state=event.kind==='plan'?'待批准':event.status==='completed'?'已完成':event.status==='cancelled'?'已取消':'需要检查'
       void native('notify',subject+state+'，请查看活动中心')
     }
     if(navigator.locks)void navigator.locks.request('archcode-notifications',deliver)
     else deliver()
   })
   return ()=>stream.close()
 },[])
 useEffect(()=>{
    native('prefs',localStorage.getItem('ac-close')||'exit')
    if(enabled('automatic') && Date.now()-Number(localStorage.getItem('ac-last-check'))>86400000){
      localStorage.setItem('ac-last-check',String(Date.now()))
      native<Release>('check').then(r=>{if(r.available && r.version!==localStorage.getItem('ac-skip'))action('updates')}).catch(()=>{})
    }
 },[])
 useEffect(()=>{
    native('busy',busy?'1':'0')
    if(previous.current&&!busy&&Date.now()-lastActivity.current>3000&&enabled('tasks'))native('notify',failed?'任务失败，请查看会话':'任务已完成')
    previous.current=busy
 },[busy,failed])
 useEffect(()=>{if(permission&&enabled('permissions'))native('notify','有操作需要你的确认')},[permission])
 useEffect(()=>{
    const listener=(event:Event)=>{
      const id=(event as CustomEvent<string>).detail
      if(id==='quit'||id==='close'){
        if(confirm(busy?'仍有任务正在运行，确认退出并停止任务？':'退出 ArchCode？取消将保留窗口。'))native('quit')
      }else if(id==='lost'){if(confirm('后端已停止，重新启动 ArchCode？'))native('restart')}
      else action(id)
    }
    window.addEventListener('desktop-action',listener)
    return ()=>window.removeEventListener('desktop-action',listener)
 },[action,busy])
 return <div className="ac-title"><div onMouseDown={e=>{if(e.button===0)native(e.detail===2?'max':'drag')}}><img src="/archcode.png" width="16" height="16" alt="" draggable={false} />ArchCode</div>
 {([['min','最小化',Minus],['max','最大化或还原',Square],['close','关闭',X]] as const).map(([id,title,Icon])=><button key={id} title={title} onClick={()=>native(id)}><Icon size={14}/></button>)}</div>
}
function Toggle({name,label}:{name:string;label:string}){
 const [on,set]=useState(enabled(name))
 return <label>{label}<input type="checkbox" checked={on} onChange={()=>{localStorage.setItem('ac-'+name,on?'off':'on');set(!on)}}/></label>
}
export function DesktopPanel({section,workspace}:{section:string;workspace:string}){
 const [data,set]=useState<Info>()
 const [note,tell]=useState('')
 const [release,update]=useState<Release>({})
 const [working,work]=useState(false)
 const [version,setVersion]=useState('')
 const refresh=()=>store().then(set).catch(e=>tell(String(e)))
 useEffect(()=>{
   if(section==='updates'){native<string>('version').then(setVersion).catch(e=>tell(String(e)));native<Release>('status').then(update)}
   else if(section!=='behavior')refresh()
 },[section,workspace])
 async function request(op:string){
    let timer=0
    try{
      tell('');work(true)
      if(op==='download')timer=window.setInterval(()=>native<Release>('status').then(update),400)
      const r=await native<Release>(op)
      update(r)
      if(op==='check'&&!r.available)tell('已是最新版本')
    }catch(e){tell(String(e))}finally{clearInterval(timer);work(false)}
 }
 async function importModels(file:File){
    try{
      const list=JSON.parse(await file.text()).providers
      if(!Array.isArray(list)||!list.length)throw Error('未找到模型')
      const current=(await api.getSettings('user','')).data.providers as {name:string}[]
      const seen=new Set(current.map(p=>p.name))
      const extra=[]
      for(const {name,model,protocol,base_url} of list){
        if(![name,model,protocol,base_url].every(v=>typeof v==='string'&&v.length>0&&!v.includes('$')))throw Error('模型字段无效')
        if(seen.has(name))continue
        const url=new URL(base_url)
        if(!['http:','https:'].includes(url.protocol)||url.username||url.password||url.search||url.hash)throw Error('模型地址无效')
        seen.add(name)
        extra.push({name,model,protocol,base_url,api_key:'$'+'{ARCHCODE_IMPORTED_KEY}'})
      }
      if(!extra.length){tell('没有可新增的模型，同名供应商已跳过');return}
      if(confirm('导入下列模型，请确认地址可信并重新配置密钥：\n'+extra.map(p=>p.name+' · '+p.base_url).join('\n'))){
        await api.putSettings('user','','providers',[...current,...extra])
        tell('已导入，请在模型设置中填写密钥。')
      }
    }catch(e){tell(String(e))}
 }
 async function change(action:string,key='user'){
    try{
      let target=''
      if(action==='move'){
        const pick=await api.pickDirectory()
        if(!pick.path||!confirm('将数据复制到 '+pick.path+' 并重启。保留旧目录，浏览器缓存将在新位置重建。'))return
        target=pick.path
      }
      if(action==='clean'&&!confirm('删除已下载的更新安装包和旧轮转日志？'))return
      work(true);tell('处理中…')
      const result=await store(action,key,target)
      if(result.restart){await native('restart');return}
      tell(result.path||'操作完成')
      await refresh()
    }catch(e){tell(String(e))}finally{work(false)}
 }
 return <div className="ac-system">
 {section==='behavior'&&<>
   <label>关闭主窗口时<select defaultValue={localStorage.getItem('ac-close')||'exit'} onChange={e=>{localStorage.setItem('ac-close',e.target.value);native('prefs',e.target.value)}}>
     <option value="exit">退出应用</option><option value="tray">最小化至托盘</option><option value="ask">每次询问</option></select></label>
   <Toggle name="tasks" label="后台任务结束通知"/><Toggle name="permissions" label="权限确认通知"/>
 </>}
 {section==='storage'&&<>
   {data?.entries.map(row=><section key={row.key}><strong>{names[row.key]||row.key}{workspace===row.key?' · 当前项目':''}</strong>
   {row.size!=null&&<span>{mb(row.size)}</span>}<p>{row.path}</p>
   {Object.entries(row.parts).map(([k,n])=><small key={k}>{names[k]} {mb(n)}　</small>)}
   <div><button disabled={working} onClick={()=>change('open',row.key)}>打开目录</button>
   {!['install','updates'].includes(row.key)&&<button disabled={working} onClick={()=>change('move',row.key)}>更改位置</button>}</div></section>)}
   <section><strong>模型配置</strong><p>导出模型和服务地址，不含密钥。特殊接口路径需手动补充。</p>
    <button onClick={()=>change('models')}>导出配置</button>
    <label>导入 JSON 文件 <input type="file" accept=".json" style={{width:200}} onChange={e=>{const file=e.target.files?.[0];if(file)void importModels(file);e.target.value=''}}/></label></section>
   <button disabled={working} onClick={()=>change('clean')}>清理旧日志和安装包</button>
 </>}
 {section==='diagnostics'&&<>
   {data&&<section><strong>后端在线 · {data.report.os}</strong><p>已运行 {data.report.uptime} 秒 · {data.report.workspaces} 个工作区 · {data.report.running} 个会话运行中</p>
   {data.report.wallpapers!=null&&<p>本地壁纸 {data.report.wallpapers} 张 · {mb(data.report.wallpaper_bytes??0)}</p>}
    <p>最近异常　{data.report.errors.join(' · ')||'无'}</p>
    <button onClick={()=>navigator.clipboard.writeText(JSON.stringify(data.report)).then(()=>tell('已复制'))}>复制摘要</button>
    <button onClick={()=>change('export')}>导出诊断包</button>
    <button onClick={()=>change('open','logs')}>查看日志</button></section>}
   <button onClick={()=>{if(confirm('重启应用将停止当前任务，继续？'))native('restart')}}>重启应用</button>
 </>}
 {section==='updates'&&<>
   <section><strong>ArchCode　{version}</strong><p>GitHub · Ghost652-star/ArchCode</p>
    <button disabled={working} onClick={()=>request('check')}>检查更新</button></section>
   {release.available&&<section><strong>发现新版 {release.version} · {mb(release.size)}</strong><p>{release.notes}</p>
    {working?<><progress max={release.size} value={release.bytes||0}/><p>{mb(release.bytes)} · {mb(release.speed)}/s</p><button onClick={()=>native('cancel')}>取消下载</button></>:
     release.phase==='ready'?<button onClick={()=>{if(confirm('安装包来自 GitHub，已核对 SHA256，未做发布者签名。确认退出并启动安装向导？'))request('install')}}>退出并安装</button>:
     <button onClick={()=>request('download')}>下载更新</button>}
    <button onClick={()=>{localStorage.setItem('ac-skip',release.version||'');update({})}}>跳过此版本</button></section>}
   <Toggle name="automatic" label="每天自动检查更新"/>
 </>}
 {note&&<p role="status">{note}</p>}
 </div>
}
