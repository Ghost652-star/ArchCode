export const skins = {
  classic: ['经典', '#ffffff', '#171b22', '#11151c'],
  midnight: ['午夜', '#f1f6ff', '#101b32', '#0a1226'],
  graphite: ['石墨', '#f7f7f7', '#1d1e21', '#141518'],
  aurora: ['极光', '#f7f5ff', '#201e36', '#17162b'],
  forest: ['松林', '#f3f9f5', '#132620', '#0f1e19'],
}
export type SkinId = keyof typeof skins
export const gradients = {
  aurora:['极光','#30dbb0','#535ae9','#14285e'],
  ocean:['深海','#1497d8','#153785','#0b1636'],
  nebula:['星云','#eb739e','#7a46cb','#251657'],
  pine:['松林','#83c788','#117573','#0b3337'],
  mist:['晨雾','#f3feff','#8ec8fa','#c8c0ed'],
  sand:['暖砂','#ffdda5','#dd886e','#743f57'],
}
export const positions=['left top','center top','right top','left center','center','right center','left bottom','center bottom','right bottom']
export const fits = {cover:'裁剪填满',contain:'完整显示','blur-fill':'模糊填充'}
export interface WallpaperSettings {
  enabled:boolean
  source:'image'|'gradient'
  assetId:string|null
  gradientId:keyof typeof gradients
  opacity:number
  blur:number
  fit:keyof typeof fits
  position:string
  surfaceTransparency:number
  autoDim:boolean
}
export function normalizeWallpaper(raw?:Partial<WallpaperSettings>):WallpaperSettings {
  const w=raw??{}
  const num=(n:number|undefined,max:number,def:number)=>Number.isFinite(n)?Math.max(0,Math.min(max,n!)):def
  return {
    enabled:w.enabled===true, source:w.source==='image'?'image':'gradient',
    assetId:typeof w.assetId==='string'&&/^[0-9a-f]{64}$/.test(w.assetId)?w.assetId:null,
    gradientId:Object.hasOwn(gradients,w.gradientId!)?w.gradientId!:'aurora',
    opacity:num(w.opacity,.6,.25), blur:num(w.blur,24,2),
    fit:Object.hasOwn(fits,w.fit!)?w.fit!:'cover',
    position:positions.includes(w.position!)?w.position!:'center',
    surfaceTransparency:num(w.surfaceTransparency,.35,.15), autoDim:w.autoDim!==false,
  }
}
export function gradient(id:keyof typeof gradients) {
  const [,a,b,c]=gradients[id]
  return `radial-gradient(ellipse at 4% 10%, ${a}, transparent 65%), radial-gradient(ellipse at 95% 75%, ${b}, transparent 65%), linear-gradient(140deg,${b},${c})`
}
