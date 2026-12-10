// Workflow rules CLAUDE.md can only ask for, enforced on every Orca launch and prompt.
// The policy is ~/agent-workflow/bin/roles.toml (+ optional roles.local.toml): the models each agent may run,
// their efforts, and who controls review.
import { appendFile } from 'node:fs/promises'
import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'

const ROLES_FILE = join(homedir(), 'agent-workflow', 'bin', 'roles.toml')
const ROLES_LOCAL_FILE = join(homedir(), 'agent-workflow', 'bin', 'roles.local.toml')
const STATUS_LOG = join(homedir(), 'agent-workflow', 'agent-status.ndjson')

export type Role = { agent: string; model: string; effort?: string; efforts?: string[] }
export type Roles = Record<string, Role>

function parseSections(text: string): Record<string, Record<string, unknown>> {
  const sections: Record<string, Record<string, unknown>> = {}
  let cur: Record<string, unknown> | null = null
  for (const raw of text.split('\n')) {
    const line = raw.replace(/#.*$/, '').trim()
    const sec = line.match(/^\[([\w.-]+)\]$/)
    if (sec) cur = sections[sec[1]] = {}
    const kv = cur && line.match(/^(\w+)\s*=\s*(.+)$/)
    if (kv) cur![kv[1]] = kv[2].startsWith('[') ? [...kv[2].matchAll(/"([^"]*)"/g)].map((m) => m[1]) : kv[2].replace(/^"|"$/g, '')
  }
  return sections
}

function mergeSections(
  base: Record<string, Record<string, unknown>>,
  local: Record<string, Record<string, unknown>>
): Record<string, Record<string, unknown>> {
  const out: Record<string, Record<string, unknown>> = {}
  for (const [k, v] of Object.entries(base)) out[k] = { ...v }
  for (const [sec, fields] of Object.entries(local)) {
    const merged: Record<string, unknown> = { ...(out[sec] ?? {}) }
    for (const [k, v] of Object.entries(fields)) {
      if (Array.isArray(v) && Array.isArray(merged[k])) {
        const list = [...(merged[k] as unknown[])]
        for (const item of v) if (!list.includes(item)) list.push(item)
        merged[k] = list
      } else {
        merged[k] = v
      }
    }
    out[sec] = merged
  }
  return out
}

/** shortcut: reads only `[section]` and `key = "text"` or `key = ["text", …]` lines, the shape roles.toml uses. */
export function parseRoles(text: string, localText?: string): Roles {
  const raw = localText ? mergeSections(parseSections(text), parseSections(localText)) : parseSections(text)
  const out: Roles = {}
  for (const [k, v] of Object.entries(raw)) {
    if (!v.agent || !v.model) continue
    const role: Record<string, unknown> = { ...v }
    if (role.effort === '') delete role.effort
    out[k] = role as Role
  }
  return out
}

function loadRoles(): Roles {
  try {
    const base = readFileSync(ROLES_FILE, 'utf8')
    let local: string | undefined
    try {
      local = readFileSync(ROLES_LOCAL_FILE, 'utf8')
    } catch {
      local = undefined
    }
    return parseRoles(base, local)
  } catch {
    return {}
  }
}

// Orca single-quotes each argument ('-m' 'gpt-6.2-sol'); match on the unquoted form.
const flag = (command: string, re: RegExp) => command.replace(/'/g, '').match(re)?.[1]?.replace(/^"|"$/g, '')
const model = (c: string) => flag(c, /(?:^|\s)(?:--model|-m)[=\s]+(\S+)/)
// The guard can read and add effort only for agents whose effort flag it knows.
const EFFORT: Record<string, { read: (c: string) => string | undefined; add: (e: string) => string }> = {
  codex: {
    read: (c) => flag(c, /model_reasoning_effort\s*=\s*(\S+)/) ?? flag(c, /(?:^|\s)--reasoning-effort[=\s]+(\S+)/),
    add: (e) => `-c model_reasoning_effort="${e}"`
  },
  claude: { read: (c) => flag(c, /(?:^|\s)--effort[=\s]+(\S+)/), add: (e) => `--effort ${e}` }
}
const MODEL_FLAG: Record<string, string> = { codex: '-m' }
// Insert args right after the agent's own word, so a wrapping `env … claude` keeps working.
const addArgs = (c: string, agent: string, args: string) =>
  c.replace(new RegExp(`(^|\\s|/)(${agent})(?=\\s|$)`), `$1$2 ${args}`)

export type Decision = { deny: string } | { command: string } | null

/** null = leave the launch alone. An agent with no role in roles.toml is left alone. */
export function checkLaunch(agent: string, command: string, roles: Roles = loadRoles()): Decision {
  const mine = Object.values(roles).filter((r) => r.agent === agent)
  if (!mine.length) return null
  const models = [...new Set(mine.map((r) => r.model))]
  const m = model(command)
  if (m && !models.includes(m)) return { deny: `${agent} model ${m} has no role in roles.toml; use ${models.join(' or ')}.` }
  if (!m && models.length > 1) return { deny: `Name the ${agent} model: ${models.join(' or ')}.` }
  if (agent === 'codex' && /service_tier\s*=\s*"?fast/.test(command.replace(/'/g, ''))) {
    return { deny: 'Codex Fast service tier is off-policy.' }
  }
  const use = mine.filter((r) => r.model === (m ?? models[0]))
  const add = m ? [] : [`${MODEL_FLAG[agent] ?? '--model'} ${models[0]}`]
  const fx = EFFORT[agent]
  if (fx) {
    const e = fx.read(command)
    const allowed = [...new Set(use.flatMap((r) => [r.effort ?? [], ...(r.efforts ?? [])].flat()))]
    if (e && !allowed.includes(e)) return { deny: `${agent} effort ${e} isn't allowed for ${m ?? models[0]}; use ${allowed.join(' or ')}.` }
    if (!e && use[0].effort) add.push(fx.add(use[0].effort))
  }
  return add.length ? { command: addArgs(command, agent, add.join(' ')) } : null
}

const CONTROLLER = /review-loop skill as the (?:review )?controller|you are the (?:review )?controller/i

export function checkPrompt(agent: string | null, prompt: string, roles: Roles = loadRoles()): string | null {
  const rc = roles.review_controller
  return rc && agent && agent !== rc.agent && CONTROLLER.test(prompt)
    ? `The review controller is ${rc.agent} (${rc.model}) in roles.toml; ${agent} is only the reviewer it starts.`
    : null
}

export default function activate(orca: OrcaWorkerApi): void {
  // Both hooks decide synchronously: an await before returning could turn a deny into a pass.
  orca.hooks.on('agent.launch.before', (event, next) => {
    const d = checkLaunch(event.agent, event.command)
    if (!d) return
    if ('deny' in d) {
      orca.log(`denied ${event.agent}: ${d.deny} (${event.command})`)
      return d
    }
    orca.log(`rewrote ${event.agent}: ${d.command}`)
    return next({ ...event, command: d.command })
  })

  orca.hooks.on('agent.prompt.before', (event) => {
    const deny = checkPrompt(event.agent, event.prompt)
    if (deny) {
      orca.log(`denied prompt to ${event.agent}: ${event.prompt.slice(0, 120)}`)
      return { deny }
    }
  })

  // ponytail: unbounded append-only log; rotate if it ever matters.
  orca.events.on('agent.status.changed', async (e) => {
    const row = { at: new Date(e.receivedAt).toISOString(), workspaceId: e.workspaceId, terminalId: e.terminalId, title: e.title, state: e.state }
    await appendFile(STATUS_LOG, JSON.stringify(row) + '\n').catch((err) => orca.log(`status log: ${err}`))
  })
}
