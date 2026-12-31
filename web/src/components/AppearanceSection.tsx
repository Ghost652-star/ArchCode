import {useEffect,useRef,useState} from 'react'
import {Check, ImagePlus, Maximize2, X} from 'lucide-react'
import {accents,codeFonts,defaults,getAppearance,previewAppearance,setAppearance,type Appearance} from '../appearance'
import {skins,gradients,gradient,positions,fits,type SkinId,type WallpaperSettings} from '../wallpaper'
import {deletePicture,listPictures,preparePicture,savePicture,type Picture,type Thumbnail} from '../wallpaperStore'
import {Artwork,useImageUrl} from './WallpaperLayer'
import styles from './SettingsPanel.module.css'
import s from './AppearanceSection.module.css'

function Thumb({blob}:{blob:Blob}) {
  const img=useImageUrl(blob)
  return img?.url?<img src={img.url} alt=""/>:null
}

export default function AppearanceSection(){
  const [tab,setTab]=useState(0)
  const [prefs,setPrefs]=useState(getAppearance)
  const [pending,setPending]=useState<Picture>()
  const [library,setLibrary]=useState<Thumbnail[]>([])
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [full,setFull]=useState(false)
  const generation=useRef(0)
  const file=useRef<HTMLInputElement>(null)
  const w=prefs.wallpaper
  const picture=useImageUrl(w.enabled && w.source==='image'?pending?.image||w.assetId:null)
  const dirty=!!pending || JSON.stringify(prefs)!==JSON.stringify(getAppearance())
  const refresh=()=>listPictures().then(setLibrary).catch(()=>setError('无法打开本地图片库'))
  useEffect(()=>{
    void refresh()
    return ()=>{generation.current++;previewAppearance()}
  },[])
  useEffect(()=>{
    previewAppearance(prefs,pending?.image)
  },[prefs,pending])

  function update(change:Partial<Appearance>){
    const next={...prefs,...change}
    if(tab===2 && !setAppearance({...getAppearance(),...change})) setError('存储不可用，排版仅在本次生效')
    setPrefs(next)
  }
  function patch(change:Partial<WallpaperSettings>){
    update({wallpaper:{...w,...change}})
  }
  function cancel(){
    generation.current++
    setBusy(false);setFull(false);setError('');setPrefs(getAppearance());setPending(undefined)
  }
  async function apply(){
    const seq=++generation.current
    setBusy(true);setError('')
    try {
      const next={...prefs}
      if(pending && w.source==='image') {
        const assetId=await savePicture(pending)
        if(seq!==generation.current) return
        next.wallpaper={...w,assetId}
      }
      const old=getAppearance()
      if(!setAppearance(next)){
        setAppearance(old)
        throw Error('无法保存外观配置')
      }
      setPrefs(next);setPending(undefined);setFull(false)
      void refresh()
    } catch(e){cancel();setError(String(e))}
    finally {setBusy(false)}
  }
  async function choose(image?:File){
    if(!image||busy)return
    const seq=++generation.current
    setBusy(true);setError('')
    try{
      const pic=await preparePicture(image)
      if(seq!==generation.current)return
      setPending(pic)
      patch({enabled:true,source:'image',assetId:null})
    }catch(e){if(seq===generation.current)setError(String(e))}
    finally{if(seq===generation.current)setBusy(false)}
  }
  async function remove(id:string){
    if(getAppearance().wallpaper.assetId===id && getAppearance().wallpaper.enabled && getAppearance().wallpaper.source==='image'){
      setError('请先关闭壁纸或切换到其他背景并应用');return
    }
    if(!confirm('从本地图片库删除这张壁纸？原始文件不受影响。'))return
    try{
      await deletePicture(id)
      const old=getAppearance()
      if(old.wallpaper.assetId===id)setAppearance({...old,wallpaper:{...old.wallpaper,assetId:null}})
      if(w.assetId===id) patch({assetId:null,enabled:w.source==='gradient'&&w.enabled})
      setError('');await refresh()
    }catch(e){setError(String(e))}
  }
  function slider(label:string,key:'opacity'|'blur'|'surfaceTransparency',max:number){
    const scale=key==='blur'?1:100
    const value=Math.round(w[key]*scale)
    return <label className={s.range}>{label}
      <input type="range" min={0} max={max} value={value}
        onChange={e=>patch({[key]:Number(e.target.value)/scale})}/>
      <output>{value}{scale===1?' px':'%'}</output>
    </label>
  }
  return <div className={s.editor}>
    <div className={s.tabs}>{['主题与颜色','背景壁纸','字体与交互'].map((name,i)=>
      <button key={name} disabled={busy} aria-pressed={tab===i} onClick={()=>setTab(i)}>{name}</button>)}</div>
    <fieldset disabled={busy} className={s.body}>
    {tab===0 && <>
      <div className={styles.themes}>
        {([['light', '浅色'], ['dark', '深色'], ['system', '跟随系统']] as const).map(([id, name]) => (
          <button key={id} aria-pressed={prefs.theme === id} onClick={() => update({ theme: id })}>
            <span aria-hidden className={styles.preview} data-preview={id}>
              <i /><i /><i />
            </span>
            <span>{name} {prefs.theme === id && <Check size={15} />}</span>
          </button>
        ))}
      </div>
      <div className={styles.prefRow}>
        强调色
        <div className={styles.swatches}>
          {(Object.keys(accents) as Array<Appearance['accent']>).map(accent => (
            <button key={accent} title={accents[accent][0]} aria-label={accents[accent][0]}
              aria-pressed={prefs.accent === accent} style={{ background: accents[accent][2] }}
              onClick={() => update({ accent })}>
              {prefs.accent === accent && <Check size={14} strokeWidth={3} />}
            </button>
          ))}
        </div>
      </div>

      <h4>工作区皮肤</h4>
      <div className={s.cards}>
        {(Object.keys(skins) as SkinId[]).map(id=>{
          const [label,light,dark,side]=skins[id]
          return <button key={id} aria-pressed={prefs.skin===id} onClick={()=>update({skin:id})}>
            <span className={s.palette} style={{background:'linear-gradient(115deg,'+side+' 27%,'+dark+' 27% 68%,'+light+' 68%)'}}/>
            {label} {prefs.skin===id&&<Check size={13}/>}
          </button>
        })}
      </div>
    </>}
    {tab===1 && <>
      <label className={styles.prefRow}>启用背景壁纸<input type="checkbox" role="switch" checked={w.enabled}
        onChange={e=>patch({enabled:e.target.checked,source:pending||w.assetId?w.source:'gradient'})}/></label>
      <div className={s.drop} tabIndex={0}
        onDragOver={e=>e.preventDefault()} onDrop={e=>{e.preventDefault();e.stopPropagation();void choose(e.dataTransfer.files[0])}}
        onPaste={e=>{if(e.clipboardData.files.length){e.preventDefault();e.stopPropagation();void choose(e.clipboardData.files[0])}}}>
        {w.enabled && (w.source==='gradient'||picture?.url) &&
          <div className={'ac-art '+s.art} style={{opacity:w.opacity}}><Artwork w={w} url={picture?.url}/></div>}
        <button onClick={()=>file.current?.click()}><ImagePlus size={16}/>选择图片</button>
        <span>拖入或粘贴图片 · PNG / JPEG / WebP · 20 MiB 以内</span>
        <input hidden ref={file} type="file" accept="image/png,image/jpeg,image/webp"
          onChange={e=>{void choose(e.target.files?.[0]);e.target.value=''}}/>
      </div>

      {picture?.error && <p role="alert">{picture.error}</p>}
      {library.length>0 && <><h4>本地图片 · {library.length}/12</h4>
        <div className={s.cards}>{library.map(({id,thumb},i)=>
          <div className={s.tile} key={id}>
            <button aria-label={'使用壁纸 '+(i+1)} aria-pressed={w.enabled&&w.source==='image'&&id===w.assetId}
              onClick={()=>{setError('');setPending(undefined);patch({source:'image',enabled:true,assetId:id})}}>
              <Thumb blob={thumb}/>
            </button>
            <button aria-label={'删除壁纸 '+(i+1)} onClick={()=>remove(id)}><X size={14}/></button>
          </div>)}</div></>}
      <h4>渐变背景</h4>
      <div className={s.cards}>{(Object.keys(gradients) as Array<keyof typeof gradients>).map(id=>
        <button key={id} aria-pressed={w.enabled&&w.source==='gradient'&&w.gradientId===id}
          onClick={()=>{setError('');setPending(undefined);patch({source:'gradient',enabled:true,gradientId:id})}}>
          <span style={{backgroundImage:gradient(id)}}/>{gradients[id][0]}
        </button>)}</div>
      {w.enabled && <>
        {w.source==='image' && <div className={styles.prefRow}>
          <label>填充方式 <select value={w.fit} onChange={e=>patch({fit:e.target.value as WallpaperSettings['fit']})}>
            {Object.entries(fits).map(([id,name])=><option key={id} value={id}>{name}</option>)}
          </select></label>
          <div className={s.position}>{positions.map((pos,i)=><button title={pos} key={pos} aria-pressed={pos===w.position}
            onClick={()=>patch({position:pos})}>{'↖↑↗←●→↙↓↘'[i]}</button>)}</div>
        </div>}
        {slider('背景可见度','opacity',60)}
        {w.source==='image'&&slider('图片模糊','blur',24)}
        {slider('界面透明度','surfaceTransparency',35)}
        <label className={styles.prefRow}>智能弱化背景
          <input type="checkbox" role="switch" checked={w.autoDim} onChange={e=>patch({autoDim:e.target.checked})}/>
        </label>
        <small>在对话、执行任务和审查文件时自动降低背景可见度。</small>
      </>}
    </>}
    {tab===2 && <>
      {([['fontSize', '界面字号', [14, 15, 16, 17, 18]], ['codeSize', '代码字号', [12, 13, 14, 15, 16, 17, 18]]] as const).map(([key, label, sizes]) => (
        <label key={key} className={styles.prefRow}>{label}
          <select value={prefs[key]} onChange={e => update({ [key]: Number(e.target.value) })}>
            {sizes.map(size => <option key={size} value={size}>{size} px</option>)}
          </select>
        </label>
      ))}
      <label className={styles.prefRow}>代码字体
        <select value={prefs.codeFont} onChange={e => update({ codeFont: e.target.value as Appearance['codeFont'] })}>
          {Object.entries(codeFonts).map(([key, name]) => <option key={key} value={key}>{name}</option>)}
        </select>
      </label>
      <div className={styles.sample}><code><span>const</span> project = "ArchCode"</code></div>
      <div className={styles.prefRow}>界面密度
        <div className={styles.segment}>
          {(['normal', 'compact'] as const).map(density => (
            <button key={density} aria-pressed={prefs.density === density} onClick={() => update({ density })}>
              {density === 'normal' ? '舒适' : '紧凑'}
            </button>
          ))}
        </div>
      </div>
      <label className={styles.prefRow}>减少动态效果
        <input type="checkbox" role="switch" checked={prefs.motion === 'reduced'}
          onChange={e => update({ motion: e.target.checked ? 'reduced' : 'auto' })} />
      </label>

      <button className={styles.reset} onClick={()=>{
        const {fontSize,codeSize,codeFont,density,motion}=defaults
        update({fontSize,codeSize,codeFont,density,motion})
      }}>恢复默认排版与交互</button>
    </>}
    </fieldset>
    {error && <div role="alert" className={styles.errorText}>{error}</div>}
    {(tab!==2||dirty) && <div className={s.actions} data-full={full||undefined}>
      {!full&&tab!==2&&<button disabled={busy} onClick={()=>{
        if(tab===1)setPending(undefined)
        update(tab===1?{wallpaper:defaults.wallpaper}:{theme:defaults.theme,accent:defaults.accent,skin:defaults.skin})
      }}>{tab===1?'恢复默认背景':'恢复默认主题'}</button>}
      <button disabled={busy} onClick={()=>setFull(!full)}><Maximize2 size={14}/>{full?'返回调整':'查看完整效果'}</button>
      <button onClick={cancel}>取消</button>
      <button disabled={busy||!dirty} onClick={apply}>{busy?'处理中…':'应用'}</button>
    </div>}
  </div>
}
