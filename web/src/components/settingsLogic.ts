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
