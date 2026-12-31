const desktop = '__TAURI_INTERNALS__' in window
const api = '/api/desktop/wallpapers'
type Asset = { id: string; image: Blob; thumb: Blob; created: number }
export type Picture = Pick<Asset,'image'|'thumb'>
export type Thumbnail = Pick<Asset,'id'|'thumb'>
const full = '图片库已满，请先删除一张图片'

async function request(path: string, init?: RequestInit) {
  const res = await fetch(api + path, init)
  if (!res.ok) throw Error((await res.json().catch(()=>null))?.detail || '壁纸不可用，请重新选择')
  return res
}

function transaction<T>(mode: IDBTransactionMode, run: (store: IDBObjectStore, done: (value:T)=>void)=>void) {
  return new Promise<T>((resolve,reject)=>{
    const db = indexedDB.open('ac-wallpapers', 1)
    db.onupgradeneeded = () => db.result.createObjectStore('images',{keyPath:'id'})
    db.onerror = () => reject(db.error)
    db.onsuccess = () => {
      const tx = db.result.transaction('images', mode)
      let result: T
      tx.oncomplete = () => resolve(result)
      tx.onabort = () => reject(tx.error || Error(full))
      run(tx.objectStore('images'), value=>{ result=value })
      db.result.close()
    }
  })
}

export async function listPictures(): Promise<Thumbnail[]> {
  if (desktop) {
    const ids: string[] = await (await request('')).json()
    return Promise.all(ids.map(async id=>({id,thumb:await (await request('/'+id+'?thumb=1')).blob()})))
  }
  return transaction('readonly',(store,done)=>{
    const all = store.getAll()
    all.onsuccess = () => done((all.result as Asset[]).sort((a,b)=>b.created-a.created).map(({id,thumb})=>({id,thumb})))
  })
}

export async function loadPicture(id:string): Promise<Blob> {
  if (desktop) return (await request('/'+id)).blob()
  const image = await transaction<Blob>('readonly',(store,done)=>{
    const row = store.get(id)
    row.onsuccess = () => done(row.result?.image)
  })
  if (!image) throw Error('图片已丢失，请重新选择')
  return image
}

export async function savePicture({image,thumb}: Picture): Promise<string> {
  if (desktop) return (await request('',{method:'POST',headers:{'X-Thumbnail-Size':String(thumb.size)},body:new Blob([thumb,image])})).json()
  if (!crypto.subtle) throw Error('保存本地壁纸请使用 localhost 或 HTTPS 打开工作台')
  const digest = await crypto.subtle.digest('SHA-256', await image.arrayBuffer())
  const id = Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('')
  return transaction('readwrite',(store,done)=>{
    const keys = store.getAllKeys()
    keys.onsuccess = () => {
      if (keys.result.length>=12 && !keys.result.includes(id)) return store.transaction.abort()
      store.put({id,image,thumb,created:Date.now()})
      done(id)
    }
  })
}

export async function deletePicture(id:string) {
  if (desktop) await request('/'+id,{method:'DELETE'})
  else await transaction<void>('readwrite',(store,done)=>{store.delete(id);done()})
}

// Read canvas dimensions before handing compressed bytes to the decoder.
function dimensions(b: Uint8Array) {
  const v = new DataView(b.buffer)
  const tag = (i:number,n=4)=>String.fromCharCode(...b.subarray(i,i+n))
  if (tag(0,8)==='\x89PNG\r\n\x1a\n') {
    for(let i=8;i+8<b.length;i+=12+v.getUint32(i)) {
      if(tag(i+4)==='acTL') throw Error('请使用静态图片')
      if(tag(i+4)==='IDAT') return [v.getUint32(16),v.getUint32(20)]
    }
  }
  if (tag(0)==='RIFF' && tag(8)==='WEBP') {
    if(tag(12)==='VP8X' && !(b[20]&2)) return [22,25].map(i=>1+(v.getUint32(i,true)&0xffffff))
    if(tag(12)==='VP8 ') return [26,28].map(i=>v.getUint16(i,true)&16383)
    if(tag(12)==='VP8L') {
      const size=v.getUint32(21,true)
      return [1+(size&16383),1+((size>>>14)&16383)]
    }
  }
  if(v.getUint16(0)===0xffd8) {
    for(let i=2;i+9<b.length && b[i]===255;) {
      const code=b[++i]
      if(code===255) continue
      if([192,193,194].includes(code)) return [v.getUint16(i+5),v.getUint16(i+3)]
      if(code===218) break
      i+=1+v.getUint16(i+1)
    }
  }
  throw Error('请选择静态 PNG、JPEG 或 WebP 图片')
}

export async function preparePicture(file:File):Promise<Picture> {
  if(file.size>20*1024*1024 || file.size<32) throw Error('请选择 20 MiB 以内的有效图片')
  const [w,h]=dimensions(new Uint8Array(await file.arrayBuffer()))
  if(!w || !h || w*h>40_000_000) throw Error('图片尺寸无效或超过 4000 万像素')
  const bitmap=await createImageBitmap(file)
  const canvas=document.createElement('canvas')
  async function encode(bound:number) {
    const ratio=Math.min(1,bound/Math.max(bitmap.width,bitmap.height))
    canvas.width=Math.max(1,Math.round(bitmap.width*ratio))
    canvas.height=Math.max(1,Math.round(bitmap.height*ratio))
    const ctx=canvas.getContext('2d',{alpha:false})!
    ctx.drawImage(bitmap,0,0,canvas.width,canvas.height)
    return new Promise<Blob>((resolve,reject)=>canvas.toBlob(blob=>{
      if(blob?.type==='image/webp') resolve(blob)
      else reject(Error('无法转换为 WebP'))
    },'image/webp',0.88))
  }
  try {
    if(bitmap.width*bitmap.height>40_000_000) throw Error('图片过大')
    return {image:await encode(3840),thumb:await encode(256)}
  } finally { bitmap.close();canvas.width=canvas.height=0 }
}
