import { skins, normalizeWallpaper, type SkinId, type WallpaperSettings } from './wallpaper'
export const accents = {
  ice: ['冰蓝', '#94c5ff', '#286ac9'],
  violet: ['紫罗兰', '#b59afc', '#7351c7'],
  jade: ['翡翠', '#5ad4b4', '#087862'],
  rose: ['玫瑰', '#fb95ad', '#bb3a63'],
} as const

export const codeFonts = {
  default: '默认等宽',
  Consolas: 'Consolas',
  'Courier New': 'Courier New',
  monospace: '系统等宽',
}

export interface Appearance {
  skin: SkinId
  wallpaper: WallpaperSettings
  theme: 'light' | 'dark' | 'system'
  accent: keyof typeof accents
  fontSize: number
  codeSize: number
  codeFont: keyof typeof codeFonts
  density: 'normal' | 'compact'
  motion: 'auto' | 'reduced'
}

export const defaults: Appearance = {
  skin:'classic', wallpaper:normalizeWallpaper(),
  theme: 'system', accent: 'ice', fontSize: 16, codeSize: 14,
  codeFont: 'default', density: 'normal', motion: 'auto',
}

const colorScheme = window.matchMedia('(prefers-color-scheme: dark)')

function readPreferences(): Appearance {
  try {
    const prefs = JSON.parse(localStorage.getItem('ac-appearance') || '{}')
    const theme = localStorage.getItem('ac-theme')
    return {
      skin:Object.hasOwn(skins,prefs.skin)?prefs.skin:'classic',
      wallpaper:normalizeWallpaper(prefs.wallpaper),
      theme: theme === 'light' || theme === 'dark' ? theme : 'system',
      accent: Object.hasOwn(accents, prefs.accent) ? prefs.accent : defaults.accent,
      codeFont: Object.hasOwn(codeFonts, prefs.codeFont) ? prefs.codeFont : defaults.codeFont,
      fontSize: [14, 15, 16, 17, 18].includes(prefs.fontSize) ? prefs.fontSize : defaults.fontSize,
      codeSize: [12, 13, 14, 15, 16, 17, 18].includes(prefs.codeSize) ? prefs.codeSize : defaults.codeSize,
      density: prefs.density === 'compact' ? 'compact' : 'normal',
      motion: prefs.motion === 'reduced' ? 'reduced' : 'auto',
    }
  } catch {
    return defaults
  }
}

let current = readPreferences()
export function getAppearance() { return current }

const listeners = new Set<()=>void>()
let view = {prefs:current, image:undefined as Blob|undefined}
export function subscribeAppearance(fn:()=>void) {
  listeners.add(fn)
  return ()=>{listeners.delete(fn)}
}
export function appearanceView(){return view}
export function previewAppearance(prefs=current,image?:Blob) {
  view={prefs,image}
  applyAppearance()
  listeners.forEach(fn=>fn())
}

function applyAppearance() {
  const root = document.documentElement
  const { theme, accent, fontSize, codeSize, codeFont, density, motion, skin } = view.prefs
  root.dataset.skin=skin
  const dark = theme === 'system' ? colorScheme.matches : theme === 'dark'
  root.dataset.theme = dark ? 'dark' : 'light'
  root.dataset.density = density
  root.dataset.motion = motion
  const [, bright, deep] = accents[accent]
  const ink = dark ? bright : deep
  const colors = {
    'brand-ink': ink, 'state-brand': ink, 'brand-500': deep, 'brand-400': bright,
    'brand-450': 'color-mix(in srgb, ' + deep + ' 88%, black)',
    'brand-soft': 'color-mix(in srgb, ' + ink + ' 12%, transparent)',
    'brand-soft-border': 'color-mix(in srgb, ' + ink + ' 36%, transparent)',
  }
  for (const [key, color] of Object.entries(colors)) {
    root.style.setProperty('--ac-' + key, accent === 'ice' ? '' : color)
  }
  root.style.setProperty('--ac-font-size', fontSize + 'px')
  root.style.setProperty('--ac-font-size-secondary', Math.max(13, fontSize - 2) + 'px')
  root.style.setProperty('--ac-font-size-caption', Math.max(12, fontSize - 3.5) + 'px')
  root.style.setProperty('--ac-code-size', codeSize + 'px')
  root.style.setProperty('--ac-font-code', codeFont === 'default' ? '' : codeFont === 'monospace' ? codeFont : '"' + codeFont + '", monospace')
}

export function setAppearance(next: Appearance) {
  current = next
  previewAppearance()
  try {
    localStorage.setItem('ac-theme', next.theme)
    localStorage.setItem('ac-appearance', JSON.stringify(next))
    return true
  } catch {
    return false
  }
}

export function initAppearance() {
  current=readPreferences()
  previewAppearance()
  colorScheme.addEventListener('change', () => {
    if (view.prefs.theme === 'system') applyAppearance()
  })
}
