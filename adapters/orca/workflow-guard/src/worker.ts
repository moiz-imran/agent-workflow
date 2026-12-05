// Workflow rules CLAUDE.md can only ask for, enforced on every Orca launch and prompt.
// ponytail: policy is constants here, not plugin settings; change them with the workflow.
import { appendFile } from 'node:fs/promises'
import { homedir } from 'node:os'
import { join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'

const CODEX_MODEL = 'gpt-6.2-sol'
const CODEX_EFFORTS = ['low', 'medium']
const CLAUDE_EFFORT = 'medium'
const STATUS_LOG = join(homedir(), 'agent-workflow', 'agent-status.ndjson')

// Orca single-quotes each argument ('-m' 'gpt-6.2-sol'); match on the unquoted form.
const flag = (command: string, re: RegExp) => command.replace(/'/g, '').match(re)?.[1]?.replace(/^"|"$/g, '')
const model = (c: string) => flag(c, /(?:^|\s)(?:--model|-m)[=\s]+(\S+)/)
const codexEffort = (c: string) =>
  flag(c, /model_reasoning_effort\s*=\s*(\S+)/) ?? flag(c, /(?:^|\s)--reasoning-effort[=\s]+(\S+)/)
const claudeEffort = (c: string) => flag(c, /(?:^|\s)--effort[=\s]+(\S+)/)
// Insert args right after the agent's own word, so a wrapping `env … claude` keeps working.
const addArgs = (c: string, agent: string, args: string) =>
  c.replace(new RegExp(`(^|\\s|/)(${agent})(?=\\s|$)`), `$1$2 ${args}`)

export type Decision = { deny: string } | { command: string } | null

/** null = leave the launch alone. */
export function checkLaunch(agent: string, command: string): Decision {
  if (agent === 'codex') {
    const m = model(command)
    const e = codexEffort(command)
    if (m && m !== CODEX_MODEL) return { deny: `Codex model ${m} is off-policy; use ${CODEX_MODEL}.` }
    if (e && !CODEX_EFFORTS.includes(e)) return { deny: `Codex effort ${e} is off-policy; use medium.` }
    if (/service_tier\s*=\s*"?fast/.test(command.replace(/'/g, ''))) return { deny: 'Codex Fast service tier is off-policy.' }
    const add = [m ? '' : `-m ${CODEX_MODEL}`, e ? '' : `-c model_reasoning_effort="medium"`].filter(Boolean).join(' ')
    return add ? { command: addArgs(command, 'codex', add) } : null
  }
  if (agent === 'claude') {
    // Claude's own default effort is high; a launch without --effort burns quota. Explicit high stays allowed
    // (CLAUDE.md permits it for hard design decisions).
    return claudeEffort(command) ? null : { command: addArgs(command, 'claude', `--effort ${CLAUDE_EFFORT}`) }
  }
  return null
}

const CONTROLLER = /review-loop skill as the (?:review )?controller|you are the (?:review )?controller/i

export function checkPrompt(agent: string | null, prompt: string): string | null {
  return agent === 'codex' && CONTROLLER.test(prompt)
    ? 'The review controller is an Opus worker (claude-opus-5-5, medium); Codex is only the reviewer it starts.'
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
