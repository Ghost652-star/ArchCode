import { jsonFetch } from './api'

export type Group = 'unstaged' | 'staged' | 'untracked'

export interface GitFile {
  path: string
  group: Group
  status: string
  oldPath?: string | null
  added?: number
  removed?: number
}

export interface GitStatus {
  branch: string
  repository: boolean
  files: GitFile[]
  truncated: boolean
}

export interface Patch {
  diff: string
  binary: boolean
  truncated: boolean
}

export function gitStatus(workspace: string, signal: AbortSignal) {
  return jsonFetch<GitStatus>('/api/git/status?' + new URLSearchParams({ workspace }), { signal })
}

export function gitDiff(workspace: string, { group, path }: GitFile, signal: AbortSignal) {
  return jsonFetch<Patch>('/api/git/diff?' + new URLSearchParams({ workspace, path, group }), { signal })
}

// Detect stale review drafts without persisting the entire patch.
export function patchRevision(diff:string){
  let hash=2166136261
  for(let i=0;i<diff.length;i++) hash=Math.imul(hash^diff.charCodeAt(i),16777619)
  return diff.length+':'+hash
}
