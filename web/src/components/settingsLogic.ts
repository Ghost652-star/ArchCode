export function groupHooks(hooks: Record<string, unknown>[]) {
  const result = new Map<string, number[]>()
  hooks.forEach((hook, index) => {
    const event = String(hook.event ?? '')
    if (!result.has(event)) result.set(event, [])
    result.get(event)!.push(index)
  })
  return [...result]
}

export function validAddress(value: string) {
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password
  } catch {
    return false
  }
}

export type Pair = [string, string]
export type Transport = { name: string; type: string; command: string; args: string[]; env: Pair[]; url: string; headers: Pair[] }

export function validatePairs(rows: Pair[], http: boolean) {
  const keys = new Set<string>()
  for (const [name, value] of rows) {
    const key = http ? name.toLowerCase() : name
    if (!key || key !== key.trim() || /[=\r\n\0]/.test(key)) return '请输入有效的字段名'
    if (http && (!/^[!#$%&'*+.^_`|~\w-]+$/.test(name) || /[\r\n]/.test(value))) return '请检查请求头名称与值'
    if (keys.has(key)) return '字段名不能重复'
    keys.add(key)
  }
  return ''
}

export function mcpEntry(original: Record<string, unknown>, form: Transport) {
  const { url, headers, command, args, env, ...rest } = original
  const transport = form.type === 'http'
    ? { url: form.url.trim(), headers: Object.fromEntries(form.headers) }
    : { command: form.command.trim(), args: form.args, env: Object.fromEntries(form.env) }
  return { ...rest, name: form.name.trim(), ...transport }
}

export type SettingsSectionId =
  | 'operations' | 'memory' | 'models' | 'mcp' | 'skills' | 'agents' | 'hooks'
  | 'permissions' | 'appearance' | 'storage' | 'behavior' | 'diagnostics' | 'updates'

/** 旧 13 个 section ID 原样保留；label 按 V2.1 调整，旧称通过 keywords 检索。 */
export const SETTINGS_NAV: Array<{
  id: SettingsSectionId
  label: string
  group: number
  desktopOnly?: boolean
  keywords: string[]
}> = [
  { id: 'appearance', label: '通用', group: 0, keywords: ['外观', 'appearance', '主题', '皮肤', '壁纸', '背景', '字体', '密度', '动效', '通用'] },
  { id: 'models', label: '模型', group: 1, keywords: ['模型', 'model', '供应商', 'provider', 'api', '密钥', '视觉'] },
  { id: 'permissions', label: '权限', group: 1, keywords: ['权限', 'permission', '审批', '确认'] },
  { id: 'agents', label: '子 Agent', group: 1, keywords: ['agent', 'agents', '子代理', '子智能体', '代理', '智能体'] },
  { id: 'mcp', label: 'MCP 服务器', group: 2, keywords: ['mcp', '服务器', '外部工具', '扩展'] },
  { id: 'skills', label: '技能与命令', group: 2, keywords: ['skills', 'skill', '技能', '命令', '技能与命令'] },
  { id: 'memory', label: '规则与记忆', group: 2, keywords: ['memory', '记忆', '长期记忆', '规则', '规则与记忆', 'agents.md', '指令'] },
  { id: 'hooks', label: 'Hooks', group: 2, keywords: ['hook', 'hooks', '钩子'] },
  { id: 'operations', label: '运行管理', group: 3, keywords: ['运行', '用量', '统计', 'operations', '策略'] },
  { id: 'behavior', label: '桌面行为', group: 3, desktopOnly: true, keywords: ['桌面', '通知', '窗口'] },
  { id: 'storage', label: '存储与数据', group: 3, desktopOnly: true, keywords: ['存储', '迁移', '数据目录'] },
  { id: 'diagnostics', label: '诊断中心', group: 3, desktopOnly: true, keywords: ['诊断', '日志', '导出'] },
  { id: 'updates', label: '关于与更新', group: 3, desktopOnly: true, keywords: ['更新', '版本', '升级', '关于'] },
]

export const LEGACY_SECTION_IDS: SettingsSectionId[] = [
  'operations', 'memory', 'models', 'mcp', 'skills', 'agents', 'hooks',
  'permissions', 'appearance', 'storage', 'behavior', 'diagnostics', 'updates',
]

export function filterSettingsNav(query: string, isDesktop: boolean) {
  const q = query.trim().toLowerCase()
  return SETTINGS_NAV.filter(item => {
    if (item.desktopOnly && !isDesktop) return false
    if (!q) return true
    return item.label.toLowerCase().includes(q) || item.keywords.some(k => k.toLowerCase().includes(q))
  })
}

export function nextEscapeAction(state: { modalOpen: boolean; drawerOpen: boolean; query: string }) {
  if (state.modalOpen) return 'close-modal' as const
  if (state.drawerOpen) return 'close-drawer' as const
  if (state.query) return 'clear-search' as const
  return 'request-leave' as const
}
