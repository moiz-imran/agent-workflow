// Live Ticket Board worker: reads `pipeline.py status`, enriches each ticket from `/tmp/<ticket>/` and Orca's live
// workspace/agent APIs, pushes live updates on agent events, and opens the full-width Ticket View custom editor.
import { execFile } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { homedir, platform } from 'node:os'
import { join, resolve } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import {
  type ArtifactInfo,
  type AskItem,
  type ChecksState,
  type Finding,
  type LiveAgent,
  openFindingsOf,
  ordered,
  parseDecisions,
  parseLedgerRounds,
  type RoleConfig,
  type Round,
  statusOf,
  type Ticket,
  type TicketDetail
} from './board'

const env = (name: string, fallback: string) => process.env[name] || fallback
const PATH = env(
  'TICKET_BOARD_PATH',
  '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/Applications/Orca.app/Contents/Resources/bin'
)
const PYTHON = env('TICKET_BOARD_PYTHON', 'python3')
const GH = env('TICKET_BOARD_GH', 'gh')
const GIT = env('TICKET_BOARD_GIT', 'git')
const ORCA = env('TICKET_BOARD_ORCA', 'orca')
const WORKFLOW_DIR = env('TICKET_BOARD_WORKFLOW', join(homedir(), 'agent-workflow'))
const PIPELINE = env('TICKET_BOARD_PIPELINE', join(WORKFLOW_DIR, 'bin', 'pipeline.py'))
const ROLES_FILE = join(WORKFLOW_DIR, 'bin', 'roles.toml')
const ROLES_LOCAL_FILE = join(WORKFLOW_DIR, 'bin', 'roles.local.toml')
const REFRESH_MS = 30_000
const ENV = { HOME: homedir(), PATH }
const SAFE_TICKET = /^[A-Za-z0-9._-]+$/
const REPORT_DIR = '.orca/ticket-board'
const DIFFTOUR_DIR = '.orca/difftour'
const SIZE_LIMIT = 15 * 1024

const toJson = <T>(v: T): never => JSON.parse(JSON.stringify(v)) as never

function run(file: string, args: string[], cwd?: string): Promise<string> {
  return new Promise((resolveOut, reject) =>
    execFile(file, args, { cwd, timeout: 30_000, env: ENV }, (error, stdout, stderr) =>
      error ? reject(new Error((stderr || error.message).trim().split('\n').pop())) : resolveOut(stdout)
    )
  )
}

function readText(path: string, maxBytes = 64 * 1024): string | null {
  try {
    if (!existsSync(path)) return null
    const raw = readFileSync(path, 'utf8')
    return raw.length > maxBytes ? `${raw.slice(0, maxBytes)}\n…` : raw
  } catch {
    return null
  }
}

function readJson<T = Record<string, unknown>>(path: string): T | null {
  const text = readText(path, 512 * 1024)
  if (!text) return null
  try {
    return JSON.parse(text) as T
  } catch {
    return null
  }
}

function parseRolesToml(baseText: string | null, localText: string | null): RoleConfig[] {
  const parse = (text: string) => {
    const out: Record<string, Record<string, string>> = {}
    let cur: Record<string, string> | null = null
    for (const raw of text.split('\n')) {
      const line = raw.replace(/#.*$/, '').trim()
      const sec = line.match(/^\[([\w.-]+)\]$/)
      if (sec) cur = out[sec[1]] = {}
      const kv = cur && line.match(/^(\w+)\s*=\s*"([^"]*)"$/)
      if (kv) cur![kv[1]] = kv[2]
    }
    return out
  }
  const merged = parse(baseText ?? '')
  for (const [sec, fields] of Object.entries(parse(localText ?? ''))) {
    merged[sec] = { ...(merged[sec] ?? {}), ...fields }
  }
  const order = ['orchestrator', 'planner', 'builder', 'reviewer']
  return order
    .map((role) => {
      const src = merged[role] ?? (role === 'planner' ? merged.investigator : undefined)
      if (!src?.agent || !src?.model) return null
      return { role, agent: src.agent, model: src.model, ...(src.effort ? { effort: src.effort } : {}) }
    })
    .filter((r): r is RoleConfig => r !== null)
}

const PR_TTL_MS = 30 * 60_000
const prs = new Map<string, { url: string; at: number }>()
export async function prOf(path: string, now = Date.now()): Promise<string | undefined> {
  if (!existsSync(path)) return undefined
  try {
    const branch = (await run(GIT, ['rev-parse', '--abbrev-ref', 'HEAD'], path)).trim()
    const key = `${path}\0${branch}`
    const hit = prs.get(key)
    if (hit && now - hit.at < PR_TTL_MS) return hit.url
    const url = (await run(GH, ['pr', 'view', branch, '--json', 'url', '-q', '.url'], path)).trim()
    if (url) prs.set(key, { url, at: now })
    return url || undefined
  } catch {
    return undefined
  }
}

function readPipelineStatus(ticket?: string): Promise<Ticket[]> {
  const args = ['-I', PIPELINE, 'status', ...(ticket ? ['--ticket', ticket] : [])]
  return new Promise((resolveOut, reject) => {
    execFile(PYTHON, args, { timeout: 30_000, maxBuffer: 8 << 20, env: ENV }, (error, stdout, stderr) => {
      if (error) return reject(new Error((stderr || error.message).trim().split('\n').pop()))
      try {
        resolveOut(JSON.parse(stdout))
      } catch {
        reject(new Error(`unexpected pipeline.py output: ${stdout.slice(0, 120)}`))
      }
    })
  })
}

function ticketTitleOf(text: string | null): string | undefined {
  if (!text) return undefined
  for (const raw of text.split('\n')) {
    const line = raw.replace(/^#+\s*/, '').trim()
    if (line) return line.slice(0, 140)
  }
  return undefined
}

function asksOf(folder: string, pipelineJson: Record<string, unknown> | null, answered: Record<number, string>): AskItem[] {
  const seen = new Map<number, string>()
  const stored = (pipelineJson?.asks ?? {}) as Record<string, string>
  for (const [k, v] of Object.entries(stored)) {
    if (/^\d+$/.test(k)) seen.set(Number(k), String(v).trim())
  }
  for (const name of ['design.md', 'map.md', 'spec.md', 'plan-review.md']) {
    const text = readText(join(folder, name))
    if (!text) continue
    for (const raw of text.split('\n')) {
      const m = raw.match(/^\s*(?:-\s*)?Ask\s+(\d+)\b(.*)$/)
      if (m && !seen.has(Number(m[1]))) {
        seen.set(Number(m[1]), m[2].trim().replace(/^[:*\s]+/, '').slice(0, 220))
      }
    }
  }
  return [...seen.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([n, question]) => ({ n, question, answer: answered[n], open: !(n in answered) }))
}

function enrichRounds(folder: string, repoName: string, rounds: Round[]): Round[] {
  const ledgerText = readText(join(folder, `${repoName}-review-ledger.md`), 256 * 1024)
  const ledger = ledgerText ? parseLedgerRounds(ledgerText) : {}
  return rounds.map((r) => {
    const verdict = readJson<{
      review_type?: string
      scope?: string
      summary?: string
      findings?: Finding[]
      prior_findings?: { id: string; disposition: string; evidence?: string; reason?: string }[]
    }>(join(folder, `${repoName}-round-${r.n}-verdict.json`))
    const triage = readJson<{ id: string; action: string; severity?: string; reason?: string; evidence?: string }[]>(
      join(folder, `${repoName}-round-${r.n}-triage.json`)
    )
    const triageById = new Map((Array.isArray(triage) ? triage : []).map((t) => [String(t.id), t]))
    const fromLedger = ledger[r.n]
    const rawFindings = verdict?.findings ?? fromLedger?.findings ?? []
    const findings: Finding[] = rawFindings.map((f) => {
      const tr = triageById.get(String(f.id)) ?? f.triage
      return {
        id: String(f.id),
        severity: tr?.action === 'drop' ? 'dropped' : tr?.action === 'downgrade' && tr.severity ? tr.severity : String(f.severity),
        file: f.file || undefined,
        summary: String(f.summary ?? ''),
        requirement: f.requirement === true ? true : undefined,
        ...(tr ? { triage: { action: tr.action, severity: tr.severity, reason: tr.reason, evidence: tr.evidence } } : {})
      }
    })
    return {
      ...r,
      reviewType: verdict?.review_type ?? fromLedger?.reviewType,
      scope: verdict?.scope,
      summary: verdict?.summary ?? fromLedger?.summary,
      findings,
      priorFindings: verdict?.prior_findings ?? []
    }
  })
}

function checksOf(folder: string, repoName: string): ChecksState | null {
  const data = readJson<{ ok?: boolean; tree?: string; failed?: unknown[]; summary?: string }>(
    join(folder, 'checks', `${repoName}-result.json`)
  )
  if (!data || typeof data.ok !== 'boolean') return null
  const failedCount = Array.isArray(data.failed) ? data.failed.length : 0
  return {
    ok: data.ok,
    tree: typeof data.tree === 'string' ? data.tree.slice(0, 12) : undefined,
    summary: data.summary ?? (data.ok ? 'All checks passed' : failedCount ? `${failedCount} new failure(s)` : 'Checks failed')
  }
}

function artifactsOf(folder: string, small: boolean): ArtifactInfo[] {
  const names = small
    ? ['ticket.md', 'design.md', 'decisions.md', 'real-run.md', 'review.html']
    : ['ticket.md', 'map.md', 'map-fieldrefs.md', 'spec.md', 'plan-review.md', 'decisions.md', 'real-run.md', 'review.html']
  return names.map((name) => {
    const full = join(folder, name)
    if (!existsSync(full)) return { name, exists: false }
    const bytes = statSync(full).size
    const info: ArtifactInfo = { name, exists: true, bytes }
    if (name === 'map.md' || name === 'spec.md') info.overLimit = bytes > SIZE_LIMIT
    if (name === 'map-fieldrefs.md' || name === 'map.md') {
      const text = readText(full, 256 * 1024) ?? ''
      const unmarked = (text.match(/^\s*-\s+\[\s\]/gm) ?? []).length
      if (unmarked) info.unmarked = unmarked
    }
    return info
  })
}

async function excludeDirInGit(repoPath: string, relDir: string): Promise<void> {
  try {
    const common = (await run(GIT, ['rev-parse', '--git-common-dir'], repoPath)).trim()
    const excludePath = resolve(repoPath, common, 'info', 'exclude')
    const lines = existsSync(excludePath) ? readFileSync(excludePath, 'utf8').split('\n') : []
    const entry = `${relDir.replace(/\/$/, '')}/`
    if (!lines.includes(entry)) {
      mkdirSync(resolve(excludePath, '..'), { recursive: true })
      writeFileSync(excludePath, `${[...lines.filter(Boolean), entry].join('\n')}\n`)
    }
  } catch {
    // Non-git folder workspace: nothing to exclude.
  }
}

type WsInfo = { id: string; path: string; branch: string | null; state: string | null }

async function loadWorkspaces(orca: OrcaWorkerApi): Promise<Map<string, WsInfo>> {
  const byPath = new Map<string, WsInfo>()
  try {
    const res = await orca.host.call('workspace.list', { includeStatus: true })
    for (const w of res.workspaces ?? []) {
      if (!w.path) continue
      byPath.set(resolve(w.path), {
        id: w.id,
        path: resolve(w.path),
        branch: w.branch ?? null,
        state: w.status?.state ?? null
      })
    }
  } catch {
    // Capability or host version unavailable: degrade cleanly without live workspace links.
  }
  return byPath
}

async function loadAgents(orca: OrcaWorkerApi, workspaceId: string): Promise<LiveAgent[]> {
  try {
    const res = await orca.host.call('agents.list', { workspaceId })
    return (res.agents ?? []).map((a) => ({
      terminalId: a.terminalId ?? null,
      title: a.title ?? null,
      agent: a.agent ?? null,
      state: a.state,
      stateStartedAt: a.stateStartedAt,
      taskTitle: a.task?.title ?? null
    }))
  } catch {
    return []
  }
}

async function enrichTicket(
  orca: OrcaWorkerApi,
  t: Ticket,
  wsMap: Map<string, WsInfo>,
  dismissed: Set<string>,
  full: boolean
): Promise<Ticket | TicketDetail> {
  const folder = join('/tmp', t.ticket)
  const pjson = readJson<Record<string, unknown>>(join(folder, 'pipeline.json'))
  const ticketText = readText(join(folder, 'ticket.md'), full ? 16 * 1024 : 2048)
  const decText = readText(join(folder, 'decisions.md'), 64 * 1024) ?? ''
  const { decisions, answeredAsks } = parseDecisions(decText)
  const asks = asksOf(folder, pjson, answeredAsks)
  const slicesMap = (pjson?.slices ?? {}) as Record<string, string[]>
  const sliceDoneMap = (pjson?.slice_done ?? {}) as Record<string, Record<string, string>>
  const integMap = (pjson?.integration_pending ?? {}) as Record<string, number>
  const reviewHtml = join(folder, 'review.html')

  const repos = await Promise.all(
    t.repos.map(async (r) => {
      const abs = resolve(r.path)
      const ws = wsMap.get(abs)
      const difftour = join(abs, DIFFTOUR_DIR, `${t.ticket}.difftour.json`)
      const pr = t.phase === 'human review' || r.rounds.at(-1)?.status === 'CLEAN' ? await prOf(r.path) : r.pr
      const agents = ws ? await loadAgents(orca, ws.id) : []
      return {
        ...r,
        pr,
        workspaceId: ws?.id ?? null,
        workspaceState: ws?.state ?? null,
        branch: ws?.branch ?? null,
        agents,
        slices: slicesMap[abs] ?? slicesMap[r.path] ?? [],
        sliceDone: sliceDoneMap[abs] ?? sliceDoneMap[r.path] ?? {},
        integrationPending: integMap[abs] ?? integMap[r.path] ?? null,
        checks: checksOf(folder, r.repo),
        difftourPath: existsSync(difftour) ? `${DIFFTOUR_DIR}/${t.ticket}.difftour.json` : null,
        rounds: full ? enrichRounds(folder, r.repo, r.rounds) : r.rounds
      }
    })
  )

  const base: Ticket = {
    ...t,
    title: ticketTitleOf(ticketText),
    small: Boolean(pjson?.small),
    base: typeof pjson?.base === 'string' ? pjson.base : undefined,
    dismissed: dismissed.has(t.ticket),
    openAsks: asks.filter((a) => a.open).length,
    openFindings: openFindingsOf(repos),
    reviewHtmlPath: existsSync(reviewHtml) ? reviewHtml : null,
    repos
  }

  if (!full) return base

  const roles = parseRolesToml(readText(ROLES_FILE), readText(ROLES_LOCAL_FILE))
  return {
    ...base,
    ticketText: ticketText ?? undefined,
    asks,
    decisions,
    artifacts: artifactsOf(folder, Boolean(pjson?.small)),
    roles,
    specPreview: readText(join(folder, 'spec.md'), 16 * 1024) ?? undefined,
    designPreview: readText(join(folder, 'design.md'), 8 * 1024) ?? undefined,
    realRunPreview: readText(join(folder, 'real-run.md'), 4 * 1024) ?? undefined
  }
}

export default function activate(orca: OrcaWorkerApi): void {
  let inflight: Promise<Ticket[]> | null = null
  let last: Ticket[] = []
  let debounce: ReturnType<typeof setTimeout> | null = null

  async function loadDismissed(): Promise<Set<string>> {
    try {
      const res = await orca.host.call('storage.get', { key: 'dismissed' })
      return new Set(Array.isArray(res.value) ? (res.value as unknown[]).filter((x): x is string => typeof x === 'string') : [])
    } catch {
      return new Set()
    }
  }

  async function saveDismissed(set: Set<string>): Promise<void> {
    await orca.host.call('storage.set', { key: 'dismissed', value: [...set] })
  }

  async function readAll(): Promise<Ticket[]> {
    const [raw, wsMap, dismissed] = await Promise.all([readPipelineStatus(), loadWorkspaces(orca), loadDismissed()])
    const enriched = await Promise.all(raw.map((t) => enrichTicket(orca, t, wsMap, dismissed, false)))
    last = enriched
    return enriched
  }

  const read = () => (inflight ??= readAll().finally(() => (inflight = null)))

  const repoOf = async (input: unknown) => {
    const { ticket, repo } = (input ?? {}) as { ticket?: string; repo?: number }
    const list = last.length ? last : await read()
    const found = list.find((t) => t.ticket === ticket)
    const r = found?.repos[repo ?? 0]
    if (!found || !r) throw new Error(`${ticket ?? 'ticket'} is not on the board`)
    return { ticket: found.ticket, ...r }
  }

  async function updateStatusBar(list?: Ticket[]): Promise<void> {
    try {
      const items = list ?? (await read())
      await orca.host.call('statusBar.update', { id: 'stopped', icon: 'flag', visible: true, ...statusOf(items) })
    } catch (e) {
      await orca.host.call('statusBar.update', { id: 'stopped', icon: 'flag', text: 'Tickets ?', tone: 'danger', tooltip: String(e) })
    }
  }

  function notifyChanged(): void {
    if (debounce) clearTimeout(debounce)
    debounce = setTimeout(() => {
      debounce = null
      orca.panels.post('changed', { at: Date.now() })
      void updateStatusBar()
    }, 450)
  }

  orca.panels.handle('board.read', async () => toJson(ordered(await read())))

  orca.panels.handle('board.detail', async (input) => {
    const ticket = String((input as { ticket?: unknown } | undefined)?.ticket ?? '').trim()
    if (!SAFE_TICKET.test(ticket)) throw new Error('Invalid ticket id')
    const [raw, wsMap, dismissed] = await Promise.all([readPipelineStatus(ticket), loadWorkspaces(orca), loadDismissed()])
    if (!raw.length) throw new Error(`Ticket ${ticket} not found`)
    return toJson(await enrichTicket(orca, raw[0], wsMap, dismissed, true))
  })

  orca.panels.handle('board.openReport', async (input) => {
    const ticket = String((input as { ticket?: unknown } | undefined)?.ticket ?? '').trim()
    if (!SAFE_TICKET.test(ticket)) throw new Error('Invalid ticket id')
    const list = last.length ? last : await read()
    const item = list.find((t) => t.ticket === ticket)
    const wsMap = await loadWorkspaces(orca)
    let targetWs: WsInfo | undefined
    if (item) {
      for (const r of item.repos) {
        const hit = wsMap.get(resolve(r.path))
        if (hit && existsSync(hit.path)) {
          targetWs = hit
          break
        }
      }
    }
    if (!targetWs) {
      try {
        const ctx = await orca.host.call('workspace.readContext')
        if (ctx?.workspaceId) {
          for (const w of wsMap.values()) {
            if (w.id === ctx.workspaceId && existsSync(w.path)) {
              targetWs = w
              break
            }
          }
        }
      } catch {
        // Ignore and fall back to any local workspace below.
      }
    }
    if (!targetWs) {
      targetWs = [...wsMap.values()].find((w) => existsSync(w.path))
    }
    if (!targetWs) throw new Error('Open a local workspace in Orca to view this ticket tab')
    await excludeDirInGit(targetWs.path, REPORT_DIR)
    const relPath = `${REPORT_DIR}/${ticket}.ticket.json`
    const fullPath = join(targetWs.path, relPath)
    mkdirSync(resolve(fullPath, '..'), { recursive: true })
    writeFileSync(fullPath, `${JSON.stringify({ ticket }, null, 2)}\n`)
    await orca.host.call('editor.open', { workspaceId: targetWs.id, path: relPath })
    return { ok: true }
  })

  orca.panels.handle('board.open', async (input) => {
    const r = await repoOf(input)
    if (r.workspaceId) {
      await orca.host.call('workspace.open', { workspaceId: r.workspaceId })
    } else {
      await run(ORCA, ['worktree', 'activate', '--worktree', `path:${r.path}`])
    }
    return null
  })

  orca.panels.handle('board.focusTerminal', async (input) => {
    const terminalId = String((input as { terminalId?: unknown } | undefined)?.terminalId ?? '')
    if (!terminalId) throw new Error('Missing terminalId')
    return toJson(await orca.host.call('terminal.focus', { terminalId }))
  })

  orca.panels.handle('board.openDifftour', async (input) => {
    const r = await repoOf(input)
    if (!r.workspaceId || !r.difftourPath) throw new Error(`No Diff Tour file for ${r.ticket} (${r.repo})`)
    await orca.host.call('editor.open', { workspaceId: r.workspaceId, path: r.difftourPath })
    return { ok: true }
  })

  orca.panels.handle('board.openReviewHtml', async (input) => {
    const ticket = String((input as { ticket?: unknown } | undefined)?.ticket ?? '').trim()
    if (!SAFE_TICKET.test(ticket)) throw new Error('Invalid ticket id')
    const file = join('/tmp', ticket, 'review.html')
    if (!existsSync(file)) throw new Error(`No review.html yet for ${ticket}`)
    await run(platform() === 'darwin' ? 'open' : 'xdg-open', [file])
    return { ok: true }
  })

  orca.panels.handle('board.nudge', async (input) => {
    const r = await repoOf(input)
    if (!r.builder) throw new Error(`no builder is recorded for ${r.repo}`)
    await run(ORCA, [
      'orchestration',
      'send',
      '--to',
      r.builder,
      '--subject',
      `${r.ticket}: status check`,
      '--body',
      `The Ticket Board has seen no progress on ${r.ticket} (${r.repo}) for a while. If you stopped, continue the task. ` +
        'If you are blocked, tell the orchestrator what you need.'
    ])
    return null
  })

  orca.panels.handle('board.dismiss', async (input) => {
    const { ticket, dismissed } = (input ?? {}) as { ticket?: string; dismissed?: boolean }
    if (!ticket || !SAFE_TICKET.test(ticket)) throw new Error('Invalid ticket id')
    const set = await loadDismissed()
    if (dismissed) set.add(ticket)
    else set.delete(ticket)
    await saveDismissed(set)
    notifyChanged()
    return { ok: true }
  })

  orca.events.on('agent.status.changed', () => notifyChanged())
  orca.events.on('workspace.removed', () => notifyChanged())

  setInterval(() => void updateStatusBar(), REFRESH_MS)
  void updateStatusBar()
}
