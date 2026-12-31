import { useCallback, useEffect, useRef, useState } from 'react'

const clamp = (width: number, min: number, max: number) =>
  Math.max(min, Math.min(Math.round(width), Math.floor(max)))

function savedWidth(key: string, fallback: number) {
  const value = Number(localStorage.getItem(key))
  return Number.isFinite(value) && value > 0 ? value : fallback
}

export function useResizablePanels(workspace: string) {
  const [width, setWidth] = useState(window.innerWidth)
  const [sidebar, setSidebar] = useState(() => savedWidth('ac-sidebar-w', 264))
  const [files, setFiles] = useState(() => savedWidth('ac-files-w', 340))
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('ac-sidebar-collapsed') === '1')
  const [pinned, setPinned] = useState(() => localStorage.getItem('ac-overview-pin') === '1')
  const [overviewWidth, setOverviewWidth] = useState(() => savedWidth('ac-overview-w', 340))
  const [overview, setOverview] = useState<string | null>(() => pinned && width >= 1200 && localStorage.getItem('ac-files-open') !== '1' ? 'summary' : null)
  const [filesOpen, setFilesOpen] = useState(() => localStorage.getItem('ac-files-open') === '1')
  const [drawer, setDrawer] = useState<'sidebar' | 'files' | null>(null)
  const [gitRequest, setGitRequest] = useState<{ workspace: string; changes?: boolean } | null>(null)
  const [fileRequest, setFileRequest] = useState<{ workspace: string; path: string; line?: number; end?: number } | null>(null)
  const [dragging, setDragging] = useState(false)
  const [animating, setAnimating] = useState(false)
  const dragBase = useRef(0)
  const mobile = width < 700
  const compact = width < 900
  const overlay = width < 1200
  const sidebarDrawer = compact && drawer === 'sidebar'
  const filesDrawer = overlay && drawer === 'files' && Boolean(workspace)
  const sidebarCollapsed = compact ? !sidebarDrawer : collapsed
  const overviewVisible = Boolean(workspace && overview)
  const docked = overviewVisible && pinned && !overlay
  const showFiles = !overviewVisible && (overlay ? filesDrawer : filesOpen && Boolean(workspace))
  const sidebarW = clamp(sidebar, 264, 420)
  const left = mobile ? 0 : sidebarCollapsed || sidebarDrawer ? 56 : sidebarW
  const filesMax = Math.min(width * 0.62, width - left - 420)
  const filesW = clamp(docked ? overviewWidth : files, 300, filesMax)
  const gridTemplateColumns = `${left}px minmax(0, 1fr) ${docked || (showFiles && !overlay) ? filesW : 0}px`

  const closeDrawers = useCallback(() => setDrawer(null), [])
  function openOverview(page = 'summary') {
    setDrawer(null)
    setOverview(page)
    setFilesOpen(false)
    localStorage.setItem('ac-files-open', '0')
    setAnimating(true)
  }

  function pinOverview() {
    setPinned(!pinned)
    localStorage.setItem('ac-overview-pin', pinned ? '0' : '1')
    setAnimating(true)
  }

  function closeOverview() {
    setOverview(null)
    setAnimating(true)
  }

  // The panel consumes this one-shot request on mount or update.
  useEffect(() => {
    if (fileRequest) setFileRequest(null)
    if (gitRequest) setGitRequest(null)
  }, [fileRequest, gitRequest])
  useEffect(() => {
    const resize = () => setWidth(window.innerWidth)
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [])

  useEffect(() => {
    setDrawer(null)
    setDragging(false)
  }, [compact, overlay, mobile, workspace])

  useEffect(() => {
    if (!drawer) return
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open]')) closeDrawers()
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [drawer, closeDrawers])

  useEffect(() => {
    if (!animating) return
    const timer = window.setTimeout(() => setAnimating(false), 320)
    return () => window.clearTimeout(timer)
  }, [animating])

  function toggleSidebarCollapsed() {
    if (compact) setOverview(null)
    if (compact) return setDrawer(sidebarDrawer ? null : 'sidebar')
    setCollapsed(!collapsed)
    localStorage.setItem('ac-sidebar-collapsed', collapsed ? '0' : '1')
    setAnimating(true)
  }

  function toggleFiles() {
    setOverview(null)
    if (overlay) return setDrawer(filesDrawer ? null : 'files')
    setFilesOpen(!filesOpen)
    localStorage.setItem('ac-files-open', filesOpen ? '0' : '1')
    setAnimating(true)
  }

  function openFile(path: string, line?: number, end?: number) {
    if (!showFiles) toggleFiles()
    setGitRequest(null)
    setFileRequest({ workspace, path, line, end })
  }

  function openGit(changes = false) {
    if (!showFiles) toggleFiles()
    setFileRequest(null)
    setGitRequest({ workspace, changes })
  }

  function onSidebarStart() {
    dragBase.current = sidebarW
    setDragging(true)
  }

  function onSidebarDrag(dx: number) {
    const next = clamp(dragBase.current + dx, 264, 420)
    setSidebar(next)
    localStorage.setItem('ac-sidebar-w', String(next))
  }

  function onFilesStart() {
    dragBase.current = filesW
    setDragging(true)
  }

  function onFilesDrag(dx: number) {
    const next = clamp(dragBase.current - dx, 300, filesMax)
    if (docked) {
      setOverviewWidth(next)
      localStorage.setItem('ac-overview-w', String(next))
      return
    }
    setFiles(next)
    localStorage.setItem('ac-files-w', String(next))
  }

  return {
    overview, overviewVisible, docked, overlay, openOverview, pinOverview, closeOverview,
    sidebarCollapsed, sidebarW, filesW, showFiles, dragging, animating,
    toggleSidebarCollapsed, toggleFiles, onSidebarStart, onSidebarDrag, onFilesStart,
    onFilesDrag, onDragEnd: () => setDragging(false), gridTemplateColumns,
    sidebarDrawer, filesDrawer, mobile, closeDrawers, openFile, fileRequest, openGit, gitRequest,
  }
}
