import { useEffect, useState, useSyncExternalStore } from 'react'
import { appearanceView, subscribeAppearance } from '../appearance'
import { gradient, type WallpaperSettings } from '../wallpaper'
import { loadPicture } from '../wallpaperStore'
import './wallpaper.css'

export function useImageUrl(source?:Blob|string|null) {
  const [state,setState]=useState<{source:Blob|string;url?:string;error?:string}>()
  useEffect(()=>{
    if(!source) {setState(undefined);return}
    let active=true, url=''
    async function read(){
      const image=typeof source==='string'?await loadPicture(source):source
      if(!active || !image) return
      url=URL.createObjectURL(image)
      const test=new Image()
      test.src=url
      await test.decode()
      if(active) setState({source:source!,url})
    }
    read().catch(()=>{if(active)setState({source,error:'图片无法读取，请重新选择'})})
    return ()=>{active=false;if(url) URL.revokeObjectURL(url)}
  },[source])
  return state?.source===source?state:undefined
}

export function Artwork({w,url}:{w:WallpaperSettings;url?:string}){
  if(w.source==='gradient') return <div style={{backgroundImage:gradient(w.gradientId)}}/>
  const base={backgroundImage:'url("'+url+'")',backgroundPosition:w.position}
  return <>
    {w.fit==='blur-fill' && <div style={{...base,filter:'blur(24px)',inset:-48}}/>}
    <div style={{...base,backgroundSize:w.fit==='cover'?'cover':'contain',
      filter:w.blur?'blur('+w.blur+'px)':undefined}}/>
  </>
}

export function WallpaperLayer({dim}:{dim:number}){
  const {prefs:{wallpaper:w},image}=useSyncExternalStore(subscribeAppearance,appearanceView)
  const picture=useImageUrl(w.enabled && w.source==='image'?image||w.assetId:null)
  const visible=w.enabled && (w.source==='gradient'||!!picture?.url)
  useEffect(()=>{
    if(!visible)return
    const root=document.documentElement
    root.style.setProperty('--ac-guard',String(0.15+0.65*w.opacity))
    root.dataset.wallpaper='on'
    root.style.setProperty('--ac-glass',w.surfaceTransparency*100+'%')
    return ()=>{delete root.dataset.wallpaper;root.style.removeProperty('--ac-guard');root.style.removeProperty('--ac-glass')}
  },[visible,w.surfaceTransparency,w.opacity])
  if(!visible) return null
  return <div aria-hidden className="ac-wallpaper ac-art" style={{opacity:w.opacity*(w.autoDim?dim:1)}}>
    <Artwork w={w} url={picture?.url}/>
  </div>
}
