import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import ErrorBoundary from './components/ErrorBoundary'
import './tokens.css'
import './app.css'

import { initAppearance } from './appearance'


async function boot() {
  if ('__TAURI_INTERNALS__' in window) {
    const url = '/api/desktop/state'
    try {
      const response = await fetch(url)
      if (!response.ok) throw Error()
      const saved = await response.json() as Record<string,string>
      for (const [k,v] of Object.entries(saved)) if(k.startsWith('ac-')) localStorage.setItem(k,v)
      let last = JSON.stringify(saved)
      const save = () => {
        const next = JSON.stringify(Object.fromEntries(Object.keys(localStorage).filter(k=>k.startsWith('ac-')).map(k=>[k,localStorage.getItem(k)])))
        if (next !== last && navigator.sendBeacon(url,next)) last=next
      }
      window.setInterval(save,500)
      window.addEventListener('pagehide',save)
    } catch { console.warn('桌面状态恢复失败') }
  }
initAppearance()
ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </React.StrictMode>,
)

}
void boot()
