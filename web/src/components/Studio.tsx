import {useEffect,useMemo,useRef,useState,type ReactNode, lazy } from 'react'
import {isActive,type Task} from './overviewData'
import './turn.css'

const PHASE:Record<string,string> = {
  compressing:'压缩上下文', generating:'生成回复', waiting_model:'等待模型名额', tool_running:'执行工具',
  cancelling:'正在取消', finalizing:'收尾中', queued:'排队中', pending:'待确认', waiting:'等待确认',
  rate_limited:'限流等待', retrying:'等待重试', running:'运行中', completed:'已完成', failed:'失败',
  interrupted:'已中断', cancelled:'已取消',
}
const statusOf=(t:Task)=>isActive(t)?(t.phase&&PHASE[t.phase])||t.status:t.status
const statusLabel=(t:Task)=>{
  if(t.status==='failed')return '失败'
  if(t.status==='cancelled')return '已取消'
  if(t.status==='completed')return '已完成'
  if(t.phase==='rate_limited')return '限流等待'
  if(t.phase==='retrying')return '等待重试'
  if(t.phase==='tool_running')return '执行工具'
  if(t.phase==='waiting_model')return '等待模型'
  if(t.phase==='queued')return '排队中'
  return PHASE[t.status]??t.status
}
const tickLabel=(t:Task)=>[t.role,t.model].filter(Boolean).join(' · ')

function cssVar(name:string,fallback:string){
  const value=getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value||fallback
}

interface Palette{bg:string;floor:string;wallLine:string;desk:string;deskTop:string;screen:string;ink:string;muted:string;brand:string;ok:string;warn:string;err:string;shirts:string[]}

function palette():Palette{
  return {
    bg:cssVar('--ac-bg-layer-2','#1b2230'),
    floor:cssVar('--ac-bg-layer-3','#2b3445'),
    wallLine:cssVar('--ac-border-l2','rgba(128,146,175,.25)'),
    desk:cssVar('--ac-brand-900','#33446b'),
    deskTop:cssVar('--ac-brand-500','#4f7fce'),
    screen:cssVar('--ac-bg-code','#131a24'),
    ink:cssVar('--ac-label-primary','#e6ebf5'),
    muted:cssVar('--ac-label-tertiary','#98a4b6'),
    brand:cssVar('--ac-brand-ink','#67a6ff'),
    ok:cssVar('--ac-state-success','#4cc38a'),
    warn:cssVar('--ac-state-warn','#e6ad4a'),
    err:cssVar('--ac-state-error','#e06c6c'),
    shirts:[
      cssVar('--ac-brand-500','#4f7fce'),
      cssVar('--ac-amber-500','#d18f1f'),
      cssVar('--ac-violet-400','#9a8cf0'),
      cssVar('--ac-green-500','#22a866'),
    ],
  }
}

/** One pixel desk scene; only real task status drives actions and indicators. */
function Desk({task,select,index,lead=false}:{task:Task;select?:(t:Task)=>void;index:number;lead?:boolean}){
  const canvas=useRef<HTMLCanvasElement>(null)
  const phase=task.phase??''
  const status=task.status
  const active=lead?Boolean(task.cancellable??isActive(task)):isActive(task)
  useEffect(()=>{
    const el=canvas.current
    const ctx=el?.getContext('2d')
    if(!ctx)return
    let frame=0, last=0
    const motion=matchMedia('(prefers-reduced-motion: reduce)')
    let colors=palette()
    const reduced=()=>motion.matches||document.documentElement.dataset.motion==='reduced'
    const canAnimate=()=>active&&!document.hidden&&!reduced()

    function paint(time:number){
      const p=colors
      const animate=canAnimate()
      const pulse=animate?Math.floor(time/340)%2:0
      const typing=animate&&phase==='tool_running'
      const wait=phase==='waiting_model'||phase==='queued'
      const throttle=phase==='rate_limited'||phase==='retrying'
      const approval=phase==='waiting'||phase==='pending'||phase==='compressing'
      const failed=status==='failed'
      const done=status==='completed'
      const cancelled=status==='cancelled'||status==='interrupted'
      const accent=failed?p.err:done?p.ok:throttle?p.warn:approval?p.warn:active?p.brand:p.muted
      const rect=(x:number,y:number,w:number,h:number,c:string)=>{ctx.fillStyle=c;ctx.fillRect(x,y,w,h)}
      // 房间：墙面、地板、窗格与地板条纹
      rect(0,0,96,72,p.bg)
      for(let x=0;x<96;x+=16)rect(x,0,1,50,p.wallLine)
      rect(0,46,96,26,p.floor)
      rect(0,46,96,2,p.wallLine)
      for(let y=52;y<72;y+=6){for(let x=((y/6)%2?0:8);x<96;x+=16)rect(x,y,7,1,p.wallLine)}
      // 墙上挂饰/日程板
      rect(6,6,18,12,p.floor)
      rect(7,7,16,10,p.screen)
      for(let i=0;i<3;i++)rect(9,9+i*3,5+(i*3+pulse)%8,1,i===1?accent:p.muted)
      // 盆栽
      rect(80,36,8,8,p.desk)
      rect(78,34,12,3,p.deskTop)
      rect(82,28,4,6,p.ok)
      rect(79,31,3,4,p.ok)
      rect(86,31,3,4,p.ok)
      // 桌子与阴影
      rect(18,46,60,3,p.deskTop)
      rect(18,49,60,5,p.desk)
      rect(22,54,4,10,p.screen)
      rect(70,54,4,10,p.screen)
      rect(24,57,48,2,p.wallLine)
      // 显示器（屏幕内容随阶段变化）
      rect(31,24,30,20,p.screen)
      rect(33,26,26,15,failed?'#3a2328':done?'#1f3329':throttle?'#3a3221':'#1b2a3f')
      const lines=6
      for(let i=0;i<lines;i++){
        const width=4+(i*7+(typing?pulse*3:0))%(typing?20:18)
        const bright=(i+Math.floor(time/1400))%4===0
        rect(35,28+i*2,width,1,bright?accent:(i===2?p.ink:p.muted))
      }
      if(wait){ // 等待模型名额：屏幕出现省略号
        for(let i=0;i<3;i++)if(!animate||Math.floor(time/400)%3!==i)rect(38+i*4,37,2,1,p.warn)
      }
      if(throttle){ // 限流/重试：琥珀色进度条
        const span=animate?((Math.floor(time/160)%16)):8
        rect(34,38,span,2,p.warn)
        rect(52,38,6,2,p.wallLine)
      }
      if(approval){ // 等待审批/压缩：暂停双竖条
        rect(41,32,3,5,p.warn);rect(46,32,3,5,p.warn)
      }
      rect(44,44,4,2,p.wallLine);rect(38,45,16,1,p.screen)
      // 角色（像素小人）
      const bob=animate&&(typing||wait)?pulse:0
      const shirt=lead?p.brand:p.shirts[index%p.shirts.length]
      const cx=61, top=22+bob
      rect(cx-1,top,12,12,'#f3bd95')
      rect(cx-3,top-2,16,5,'#141d33')
      rect(cx+6,top+2,6,6,'#141d33')
      rect(cx,top+5,2,2,'#242841')
      if(failed)rect(cx+1,top+10,7,1,p.err)
      rect(cx-2,top+12,14,10,shirt)
      // 手臂：编辑/命令时敲键盘，读取时抬起指向屏幕
      const arm=typing?(pulse?1:0):phase==='generating'?pulse:-1
      if(phase==='tool_running'&&arm>=0){rect(52,top+15+arm,5,2,shirt);rect(49,top+16+arm,4,2,'#ffc296')}
      else if(phase==='generating'){rect(66,top+15,5,2,shirt);rect(71,top+14,3,3,'#ffc296')}
      else{rect(56,top+17,9,3,shirt);rect(53,top+18,4,2,'#ffc296')}
      // 键盘与椅子
      rect(36,43,25,2,'#141d33')
      rect(61,top+21,16,4,p.screen)
      rect(68,top+25,3,10,p.screen)
      rect(62,top+34,14,2,p.screen)
      // 头顶状态标记（不靠模型自述）
      const markY=4
      if(failed){rect(78,markY,12,10,p.err);rect(81,markY+2,2,4,p.bg);rect(85,markY+2,2,4,p.bg);rect(81,markY+7,6,1,p.bg)}
      else if(done){rect(78,markY,12,10,p.ok);rect(81,markY+5,2,2,p.bg);rect(83,markY+6,2,2,p.bg);rect(85,markY+3,2,3,p.bg)}
      else if(approval){rect(78,markY,12,10,p.warn);rect(83,markY+2,2,4,p.bg);rect(83,markY+7,2,2,p.bg)}
      else if(throttle){rect(78,markY,12,10,p.warn);rect(81,markY+2,2,5,p.bg);rect(85,markY+2,2,5,p.bg)}
      else if(cancelled){rect(78,markY,12,10,p.muted);rect(81,markY+2,6,1,p.bg);rect(81,markY+5,6,1,p.bg)}
      else if(active){rect(78,markY,12,10,accent);rect(81,markY+4,6,2,p.bg);if(animate)rect(81+((Math.floor(time/500))%3)*3,markY+2,2,2,p.ink)}
      // 当前动作小标签（纯像素点，不伪造工具）
      if(typing)rect(32,20,28,3,accent)
    }
    function tick(t:number){
      if(t-last>=34){paint(t);last=t}
      frame=requestAnimationFrame(tick)
    }
    function sync(){
      cancelAnimationFrame(frame)
      colors=palette()
      paint(0)
      if(canAnimate())frame=requestAnimationFrame(tick)
    }
    const observer=new MutationObserver(sync)
    observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','data-skin','data-motion','style']})
    document.addEventListener('visibilitychange',sync)
    motion.addEventListener('change',sync)
    sync()
    return ()=>{cancelAnimationFrame(frame);observer.disconnect();document.removeEventListener('visibilitychange',sync);motion.removeEventListener('change',sync)}
  },[task.phase,task.status,index,active,lead,phase,status])
  const label=lead?'主 Agent':task.name
  const meta=lead?(active?'调度中':'空闲'):statusLabel(task)
  const body= <>
    <canvas ref={canvas} width={96} height={72} style={{width:'100%',imageRendering:'pixelated',borderRadius:6,display:'block'}} aria-hidden/>
    <span className="deskName">{label}</span>
    <small className="deskMeta" data-status={status}>{meta}{!lead&&task.tool_calls!=null?` · ${task.tool_calls} 次工具`:''}</small>
  </>
  return select&&!lead
    ? <button type="button" className="deskCard" data-status={status} data-lead={lead||undefined} title={lead?undefined:tickLabel(task)} onClick={()=>select(task)}>{body}</button>
    : <div className="deskCard" data-status={status} data-lead={lead||undefined} title={tickLabel(task)}>{body}</div>
}

function Graph({tasks,zoom,select}:{tasks:Task[];zoom:number;select:(t:Task)=>void}){
  const [closed,setClosed]=useState<string[]>([])
  const ids=new Set(tasks.map(t=>t.id))
  const children=new Map<string,Task[]>()
  for(const task of tasks){
    const parent=task.parent_id&&ids.has(task.parent_id)?task.parent_id:'lead'
    const list=children.get(parent)??[]
    list.push(task)
    children.set(parent,list)
  }
  const hasDangling=tasks.some(t=>t.parent_id&&!ids.has(t.parent_id))
  const order=(list:Task[])=>[...list].sort((a,b)=>Number(isActive(b))-Number(isActive(a)))
  function node(task:Task,depth:number,path:string[]):ReactNode{
    if(path.includes(task.id))return null
    const kids=order(children.get(task.id)??[])
    const folded=closed.includes(task.id)
    return <div className="graphBranch" key={task.id}>
      <button type="button" className="graphNode" data-status={task.status} data-active={isActive(task)||undefined}
        onClick={()=>select(task)} aria-label={`${task.name} ${statusLabel(task)}`}>
        <header>
          <span className="graphDot"/>
          <b>{task.name}</b>
          <em>{statusLabel(task)}</em>
        </header>
        <small>{tickLabel(task)||task.worktree||'子 Agent'}</small>
        <footer>
          <span>{task.tool_calls??0} 次调用</span>
          {task.elapsed!=null&&<span>{task.elapsed<60?task.elapsed.toFixed(1)+'s':Math.floor(task.elapsed/60)+'m '+Math.floor(task.elapsed%60)+'s'}</span>}
          {task.worktree&&<span className="graphTag">Worktree</span>}
          {task.retries?<span className="graphTag">重试 {task.retries}</span>:null}
        </footer>
        {isActive(task)&&task.activity&&<p>{task.activity}</p>}
      </button>
      {kids.length>0&&<div className="graphChildren" data-folded={folded||undefined}>
        <button type="button" className="graphFold" onClick={()=>setClosed(folded?closed.filter(id=>id!==task.id):[...closed,task.id])}>
          {folded?`展开 ${kids.length} 个子任务`:`收起 ${kids.length} 个子任务`}
        </button>
        {!folded&&kids.map(kid=>node(kid,depth+1,[...path,task.id]))}
      </div>}
    </div>
  }
  const roots=order(children.get('lead')??[])
  const active=tasks.filter(isActive).length
  return <div className="studioGraph" style={{transform:`scale(${zoom})`,transformOrigin:'top left',width:`${100/zoom}%`}}>
    <div className="graphRoot" data-active={active>0||undefined}>
      <span className="graphDot"/>
      <b>主 Agent</b>
      <small>{active>0?`调度中 · ${active} 个活跃任务`:'空闲'}</small>
    </div>
    {hasDangling&&<p className="opHint">部分任务记录的父任务缺失，已按直接子任务展示。</p>}
    <div className="graphChildren rootChildren">
      {roots.map(task=>node(task,1,[]))}
      {roots.length===0&&<p className="opHint">当前会话暂无子任务。</p>}
    </div>
  </div>
}

const WorktreeResults = lazy(() => import('./WorktreeResults'))

export default function Studio({tasks,select,children,workspace}:{tasks:Task[];select:(t:Task)=>void;children:ReactNode;workspace?:string}){
  const [mode,change]=useState(0)
  const [page,setPage]=useState(0)
  const [zoom,setZoom]=useState(1)
  const perPage=12
  const sorted=useMemo(()=>[...tasks].sort((a,b)=>Number(isActive(b))-Number(isActive(a))), [tasks])
  const start=Math.max(0,Math.min(page,Math.ceil(sorted.length/perPage)-1))*perPage
  const pages=Math.max(1,Math.ceil(sorted.length/perPage))
  const activeCount=tasks.filter(isActive).length
  const failedCount=tasks.filter(t=>t.status==='failed').length
  return <>
    <div className="turnReport studio">
      <div className="studioTabs" role="tablist" aria-label="任务视图">
        {['任务列表','关系图','虚拟工位','工作成果'].map((name,i)=>
          <button key={name} role="tab" aria-selected={mode===i} data-active={mode===i||undefined} onClick={()=>change(i)}>{name}</button>)}
      </div>
      {mode===3&&workspace&&<WorktreeResults key={workspace} workspace={workspace}/>}
      {mode===3&&!workspace&&<p className="opHint">先打开一个工作区。</p>}
      {mode===1&&<div className="studioToolbar">
        <small>主 Agent · {activeCount} 个活跃任务{failedCount?` · ${failedCount} 个失败`:''}</small>
        <label>缩放 <input type="range" aria-label="关系图缩放" min=".7" max="1.4" step=".05" value={zoom} onChange={e=>setZoom(+e.target.value)}/></label>
        <button onClick={()=>setZoom(1)}>重置</button>
      </div>}
      {mode===1&&<Graph tasks={tasks} zoom={zoom} select={select}/>}

      {mode===2&&<>
        {activeCount>0&&<p className="opHint">状态来自真实任务阶段；选中任务可查看详情，关闭或隐藏面板时动画停止。</p>}
        <div className="studioGrid">
          <Desk task={{id:'lead',name:'主 Agent',status:activeCount>0?'running':'completed',phase:activeCount>0?'generating':''} as Task}
            lead index={0}/>
          {sorted.slice(start,start+perPage).map((t,i)=><Desk key={t.id} task={t} index={i+1} select={select}/>)}
        </div>
        {pages>1&&<div className="studioToolbar">
          <button disabled={page<=0} onClick={()=>setPage(p=>Math.max(0,p-1))}>上一页</button>
          <small>第 {Math.min(page,pages-1)+1} / {pages} 页 · 每页 {perPage} 个角色</small>
          <button disabled={page>=pages-1} onClick={()=>setPage(p=>Math.min(pages-1,p+1))}>下一页</button>
        </div>}
        {sorted.length===0&&<p className="opHint">当前会话暂无可展示的子 Agent 工位。</p>}
      </>}
    </div>
    {mode===0&&children}
  </>
}
