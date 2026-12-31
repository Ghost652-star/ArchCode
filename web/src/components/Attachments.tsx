import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { FileText, X, ImagePlus, Paperclip } from 'lucide-react'
import { jsonFetch } from '../api'
import type { SessionState } from '../state/sessionState'
import './attachments.css'

export type Attachment = {
  id: string
  name: string
  kind: 'file' | 'image'
  size: number
  width: number
  height: number
}
export type Upload = { file: File; error?: string; progress: number; cancel: () => void }
type Check = {
  endpoint: string
  can_send: boolean
  route: string
  provider: string
  model: string
  preflight_id: string
  reason?: string
}
export const AttachmentSession = createContext('')
const url = (sid: string, id: string, action: string) =>
  '/api/attachments/' + encodeURIComponent(id) + action + '?session_id=' + encodeURIComponent(sid)

function Viewer({
  images,
  start,
  sid,
  close,
}: {
  images: Attachment[]
  start: number
  sid: string
  close: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  const [index, set] = useState(start)
  const [zoom, scale] = useState(1)
  const row = images[index]
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  function step(d: number) {
    set((index + d + images.length) % images.length)
    scale(1)
  }
  return (
    <dialog
      className="acViewer"
      ref={ref}
      onCancel={close}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') step(-1)
        if (e.key === 'ArrowRight') step(1)
      }}
    >
      <header>
        <span>
          {row.name} · {row.width} × {row.height}
        </span>
        {images.length > 1 && (
          <>
            <button onClick={() => step(-1)}>上一张</button>
            <button onClick={() => step(1)}>下一张</button>
          </>
        )}
        <button onClick={() => scale(Math.max(0.25, zoom - 0.25))}>−</button>
        <button onClick={() => scale(1)}>{Math.round(100 * zoom)}%</button>
        <button onClick={() => scale(Math.min(5, zoom + 0.25))}>＋</button>
        <a href={url(sid, row.id, '/content')}>原图</a>
        <button aria-label="关闭预览" onClick={close}>
          <X size={18} />
        </button>
      </header>
      <div
        onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
        onPointerMove={(e) => {
          if (e.buttons === 1) e.currentTarget.scrollBy(-e.movementX, -e.movementY)
        }}
      >
        <img
          draggable={false}
          src={url(sid, row.id, '/large')}
          alt="图片不可用"
          style={{ width: zoom * 100 + '%' }}
        />
      </div>
    </dialog>
  )
}

export function Cards({
  rows,
  session,
  remove,
}: {
  rows: Attachment[]
  session?: string
  remove?: (r: Attachment) => void
}) {
  const context = useContext(AttachmentSession)
  const sid = session || context
  const [opened, open] = useState('')
  const images = rows.filter((r) => r.kind === 'image')
  const index = images.findIndex((r) => r.id === opened)
  if (!rows.length) return null
  return (
    <div className="acFiles">
      {rows.map((row) => (
        <div key={row.id} title={row.name}>
          {row.kind === 'image' ? (
            <button onClick={() => open(row.id)}>
              <img src={url(sid, row.id, '/preview')} loading="lazy" alt={row.name + ' · 图片不可用'} />
            </button>
          ) : (
            <a href={url(sid, row.id, '/content')} download={row.name}>
              <FileText size={21} />
              <span>
                {row.name}
                <small>{Math.ceil(row.size / 1024)} KB</small>
              </span>
            </a>
          )}
          {!remove && (
            <button
              title="再次引用"
              aria-label={'再次引用 ' + row.name}
              onClick={() =>
                window.dispatchEvent(new CustomEvent('reuse-attachment', { detail: { sid, row } }))
              }
            >
              <Paperclip size={14} />
            </button>
          )}
          {remove && (
            <button aria-label={'移除 ' + row.name} onClick={() => remove(row)}>
              <X size={14} />
            </button>
          )}
        </div>
      ))}
      {index >= 0 && <Viewer sid={sid} images={images} start={index} close={() => open('')} />}
    </div>
  )
}

export function useUploads(
  s: SessionState | undefined,
  update: () => void,
  error: (msg: string) => void,
  model: string,
  settings: () => void,
) {
  const input = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const [check, result] = useState<Check & { key: string }>()
  const rows = s?.attachments ?? []
  const uploads = s?.uploads ?? []
  const key = JSON.stringify([s?.id, model, rows.map((r) => r.id)])
  const images = rows.some((r) => r.kind === 'image')
  const valid = check?.key === key ? check : undefined
  const blocked = !!uploads.length || (images && !valid?.can_send)
  useEffect(() => {
    if (!s || !images) return
    const c = new AbortController()
    const refresh = () =>
      jsonFetch<Check>('/api/attachments/preflight', {
        method: 'POST',
        signal: c.signal,
        body: JSON.stringify({ session_id: s.id, attachment_ids: s.attachments.map((r) => r.id) }),
      })
        .then((value) => {
          if (!c.signal.aborted) {
            s.preflight = value.preflight_id
            result({ ...value, key })
          }
        })
        .catch((e) => {
          if (!c.signal.aborted)
            result({ key, can_send: false, reason: String(e) } as Check & { key: string })
        })
    void refresh()
    window.addEventListener('vision-settings', refresh)
    return () => {
      c.abort()
      window.removeEventListener('vision-settings', refresh)
    }
  }, [key, images, s])
  useEffect(() => {
    const reuse = (e: Event) => {
      const { sid, row } = (e as CustomEvent<{ sid: string; row: Attachment }>).detail
      if (!s || s.id !== sid || s.attachments.some((r) => r.id === row.id)) return
      if (
        s.attachments.length + s.uploads.length >= 10 ||
        [...s.attachments, ...s.uploads.map((u) => u.file)].reduce((n, r) => n + r.size, row.size) >
          100 * 1024 ** 2
      )
        return error('附件数量或大小已超限')
      s.attachments = [...s.attachments, row]
      update()
    }
    window.addEventListener('reuse-attachment', reuse)
    return () => window.removeEventListener('reuse-attachment', reuse)
  }, [s, update, error])
  function add(files: File[]) {
    if (!s) return
    for (const file of files) {
      if (
        s.uploads.length + s.attachments.length >= 10 ||
        file.size > 50 * 1024 ** 2 ||
        file.size + [...s.uploads.map((u) => u.file), ...s.attachments].reduce((n, r) => n + r.size, 0) >
          100 * 1024 ** 2
      ) {
        error('最多 10 个附件，单文件 50 MiB，合计 100 MiB')
        break
      }
      const req = new XMLHttpRequest()
      const item: Upload = {
        file,
        progress: 0,
        cancel: () => {
          req.abort()
          s.uploads = s.uploads.filter((v) => v !== item)
          update()
        },
      }
      s.uploads.push(item)
      req.open('POST', '/api/attachments?' + new URLSearchParams({ session_id: s.id, name: file.name }))
      req.responseType = 'json'
      req.upload.onprogress = (e) => {
        item.progress = Math.round((e.loaded / Math.max(file.size, 1)) * 100)
        update()
      }
      req.onload = () => {
        if (req.status === 200 && req.response?.id) {
          s.attachments = [...s.attachments, req.response]
          s.uploads = s.uploads.filter((v) => v !== item)
        } else item.error = req.response?.detail || '上传失败'
        update()
      }
      req.onerror = () => {
        item.error = '上传中断'
        update()
      }
      req.send(file)
    }
    update()
  }
  useEffect(() => {
    function over(e: DragEvent) {
      if (!e.dataTransfer?.types.includes('Files')) return
      e.preventDefault()
      if (!document.querySelector('dialog[open]')) setDrag(true)
    }
    function leave(e: DragEvent) {
      if (!e.relatedTarget) setDrag(false)
    }
    function drop(e: DragEvent) {
      if (!e.dataTransfer?.types.includes('Files')) return
      e.preventDefault()
      setDrag(false)
      if (document.querySelector('dialog[open]')) return
      if (Array.from(e.dataTransfer.items).some((i) => i.webkitGetAsEntry?.()?.isDirectory))
        return error('请直接选择文件，不支持上传文件夹')
      add(Array.from(e.dataTransfer.files))
    }
    window.addEventListener('dragover', over)
    window.addEventListener('dragleave', leave)
    window.addEventListener('drop', drop)
    return () => {
      window.removeEventListener('dragover', over)
      window.removeEventListener('dragleave', leave)
      window.removeEventListener('drop', drop)
    }
  }, [s])
  function choose(imagesOnly: boolean) {
    input.current!.accept = imagesOnly ? 'image/png,image/jpeg,image/webp' : ''
    input.current!.click()
  }
  return {
    blocked,
    has: !!rows.length,
    add,
    choose,
    menu: (
      <>
        <Paperclip size={16} /> 上传文件
      </>
    ),
    image: (
      <>
        <ImagePlus size={16} /> 添加图片
      </>
    ),
    view: (
      <>
        {s?.returned.map((entry, i) => (
          <div className="acMediaStatus" key={i}>
            未发送 · {entry.attachments[0]?.name}
            <button
              disabled={!!(s.draft || rows.length || uploads.length || s.retry)}
              onClick={() => {
                s.attachments = entry.attachments
                s.setDraft(entry.text)
                s.returned.splice(i, 1)
                update()
              }}
            >
              恢复到空草稿
            </button>
            <button
              onClick={() => {
                s.returned.splice(i, 1)
                update()
              }}
            >
              忽略
            </button>
          </div>
        ))}
        <input
          type="file"
          multiple
          hidden
          ref={input}
          onChange={(e) => {
            add(Array.from(e.target.files ?? []))
            e.target.value = ''
          }}
        />
        {drag && <div className="acDrop">松开以上传到当前会话</div>}
        {s && (
          <Cards
            rows={rows}
            session={s.id}
            remove={(r) => {
              s.attachments = s.attachments.filter((v) => v.id !== r.id)
              update()
              void jsonFetch(url(s.id, r.id, ''), { method: 'DELETE' }).catch((e) => error(String(e)))
            }}
          />
        )}
        {!!uploads.length && (
          <div className="acFiles">
            {uploads.map((u, i) => (
              <div key={i}>
                <span>
                  {u.file.name}
                  <small>{u.error || u.progress + '%'}</small>
                </span>
                {u.error && (
                  <button
                    onClick={() => {
                      u.cancel()
                      add([u.file])
                    }}
                  >
                    重试
                  </button>
                )}
                <button aria-label="取消上传" onClick={u.cancel}>
                  <X size={14} />
                </button>
              </div>
            ))}
          </div>
        )}
        {images && (
          <div className="acMediaStatus" role="status">
            {!valid ? (
              '正在检查图片能力…'
            ) : valid.can_send ? (
              (valid.route === 'native' ? '主模型看图' : '辅助识别') +
              ' · ' +
              valid.provider +
              ' / ' +
              valid.model +
              ' · ' +
              valid.endpoint +
              (valid.route === 'auxiliary' ? '（接收图片和本次问题）' : '')
            ) : (
              <>
                {valid.reason} <button onClick={settings}>配置视觉模型</button>
              </>
            )}
          </div>
        )}
      </>
    ),
  }
}

type Vision = {
  models: { id: string; name: string; model: string; endpoint: string; capability: string }[]
  fallback: string
}
type Space = { bytes: number; quota: number; reclaimable: number }
export function VisionSettings({ workspace }: { workspace: string }) {
  const [data, set] = useState<Vision>()
  const [space, stats] = useState<Space>()
  const [msg, note] = useState('')
  const query = '?workspace_path=' + encodeURIComponent(workspace)
  const url = '/api/attachments/vision' + query
  const storage = (body: object) =>
    jsonFetch<Space>('/api/attachments/storage' + query, { method: 'POST', body: JSON.stringify(body) })
      .then(stats)
      .catch((e) => note(String(e)))
  useEffect(() => {
    void jsonFetch<Vision>(url)
      .then((v) => set({ ...v, fallback: v.models.some((m) => m.id === v.fallback) ? v.fallback : '' }))
      .catch((e) => note(String(e)))
    void storage({})
  }, [url])
  async function save() {
    const p = data?.models.find((m) => m.id === data.fallback)
    if (!data) return
    if (
      p &&
      !confirm(
        '允许将本轮图片与问题发送到 ' +
          p.name +
          ' / ' +
          p.model +
          ' (' +
          p.endpoint +
          ') 进行辅助识别？授权保存在本机，可随时取消。',
      )
    )
      return
    try {
      await jsonFetch(url, { method: 'PUT', body: JSON.stringify({ ...data, authorized: !!p }) })
      window.dispatchEvent(new Event('vision-settings'))
      note('视觉设置已保存')
    } catch (e) {
      note(String(e))
    }
  }
  return (
    <details className="acVision">
      <summary>图片识别与附件存储</summary>
      <p>本机偏好 · 主模型优先。请根据接口实际能力设置，未知时不会直接发送图片。</p>
      {data && (
        <>
          {data.models.map((m) => (
            <label key={m.id}>
              {m.name} / {m.model} · {m.endpoint}
              <select
                value={m.capability}
                onChange={(e) =>
                  set({
                    ...data,
                    models: data.models.map((v) => (v === m ? { ...v, capability: e.target.value } : v)),
                    fallback: data.fallback === m.id ? '' : data.fallback,
                  })
                }
              >
                <option value="unknown">未确认</option>
                <option value="supported">支持图片</option>
                <option value="unsupported">纯文本</option>
              </select>
            </label>
          ))}
          <label>
            辅助视觉模型
            <select value={data.fallback} onChange={(e) => set({ ...data, fallback: e.target.value })}>
              <option value="">不启用</option>
              {data.models
                .filter((m) => m.capability === 'supported')
                .map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} / {m.model}
                  </option>
                ))}
            </select>
          </label>
          <button onClick={save}>保存视觉设置</button>
        </>
      )}
      {space && (
        <>
          <p>
            项目附件 {(space.bytes / 1048576).toFixed(2)} MiB · 可回收{' '}
            {(space.reclaimable / 1048576).toFixed(2)} MiB {space.bytes >= 1073741824 ? '占用较大' : ''}
          </p>
          <label>
            原件上限 MiB
            <input
              type="number"
              min={1}
              max={102400}
              value={space.quota}
              onChange={(e) => stats({ ...space, quota: Number(e.target.value) })}
            />
          </label>
          <button onClick={() => storage({ quota: space.quota })}>保存上限</button>
          <button
            onClick={() => confirm('清理过期草稿、识别缓存和无引用附件？') && storage({ clean: true })}
          >
            清理过期数据
          </button>
        </>
      )}
      <p role="status">{msg}</p>
    </details>
  )
}
