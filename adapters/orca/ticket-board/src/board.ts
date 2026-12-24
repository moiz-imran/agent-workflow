// Pure types and helpers shared by the worker, sidebar panel, full-width ticket view, and tests.
// No Node or DOM imports so every surface and `orca plugin test` can load it cleanly.
export const LONG_RUN = 8 // review rounds before a repo is flagged
export const QUIET_HOURS = 3 // a builder silent this long has probably stopped

export type Finding = {
  id: string
  severity: string
  file?: string
  summary: string
  requirement?: boolean
  triage?: { action: string; severity?: string; reason?: string; evidence?: string }
}

export type PriorFinding = {
  id: string
  disposition: string
  evidence?: string
  reason?: string
}

export type Round = {
  n: number
  status: string
  blocking: number
  should_fix: number
  reviewType?: string
  scope?: string
  summary?: string
  findings?: Finding[]
  priorFindings?: PriorFinding[]
}

export type ChecksState = {
  ok: boolean
  tree?: string
  summary?: string
}

export type LiveAgent = {
  terminalId: string | null
  title: string | null
  agent: string | null
  state: 'working' | 'blocked' | 'waiting' | 'done'
  stateStartedAt: number
  taskTitle?: string | null
}

export type RepoState = {
  repo: string
  path: string
  builder?: string | null
  rounds: Round[]
  human: string | null
  pr?: string
  workspaceId?: string | null
  workspaceState?: string | null
  branch?: string | null
  agents?: LiveAgent[]
  slices?: string[]
  sliceDone?: Record<string, string>
  integrationPending?: number | null
  checks?: ChecksState | null
  difftourPath?: string | null
}

export type AskItem = {
  n: number
  question: string
  answer?: string
  open: boolean
}

export type DecisionItem = {
  id: string
  text: string
  superseded: boolean
}

export type ArtifactInfo = {
  name: string
  exists: boolean
  bytes?: number
  overLimit?: boolean
  unmarked?: number
}

export type RoleConfig = {
  role: string
  agent: string
  model: string
  effort?: string
}

export type Ticket = {
  ticket: string
  verdict: 'NEXT' | 'STOP' | 'DONE' | 'ERROR'
  phase: string
  why: string
  updated: number // seconds since the epoch
  title?: string
  small?: boolean
  base?: string
  dismissed?: boolean
  openAsks?: number
  openFindings?: number
  reviewHtmlPath?: string | null
  repos: RepoState[]
}

export type TicketDetail = Ticket & {
  ticketText?: string
  asks: AskItem[]
  decisions: DecisionItem[]
  artifacts: ArtifactInfo[]
  roles: RoleConfig[]
  specPreview?: string
  designPreview?: string
  realRunPreview?: string
}

export type Who = 'you' | 'problem' | 'agents' | 'reviewers'
/** What the person reads: who has the next move and what it is. `why` stays for details. */
export type Summary = { who: Who; title: string }

export type StageKey = 'plan' | 'decisions' | 'build' | 'review' | 'ship'
export type StageState = 'done' | 'active' | 'waiting' | 'error' | 'pending'

export const lastRound = (t: Ticket) => Math.max(0, ...t.repos.flatMap((r) => r.rounds.map((x) => x.n)))

/** pipeline.py's reasons start with the repo they are about: "<repo>'s builder …", "<repo> round 3 …". */
const repoOf = (t: Ticket) => /^([\w.-]+?)(?:'s | round | is | slice )/.exec(t.why)?.[1] ?? ''

export function hasWorkingAgent(t: Ticket): boolean {
  return t.repos.some((r) => r.agents?.some((a) => a.state === 'working') || r.workspaceState === 'working')
}

export function hasBlockedAgent(t: Ticket): boolean {
  return t.repos.some(
    (r) => r.agents?.some((a) => a.state === 'blocked' || a.state === 'waiting') || r.workspaceState === 'permission'
  )
}

export function summary(t: Ticket, now = Date.now() / 1000): Summary {
  const repo = repoOf(t)
  const on = repo ? ` on ${repo}` : ''
  const quietHours = Math.floor((now - t.updated) / 3600)
  if (t.verdict === 'ERROR') {
    return {
      who: 'problem',
      title:
        t.phase === 'checkout gone'
          ? 'Checkout deleted. Dismiss or re-init with the current worktree.'
          : 'Board cannot read this ticket.'
    }
  }
  if (t.phase === 'ask') {
    const n = t.openAsks ?? 0
    return {
      who: 'you',
      title: n > 1 ? `${n} open design questions need your answer.` : 'An open design question needs your answer.'
    }
  }
  if (t.phase === 'recurring') {
    return { who: 'you', title: 'Same finding keeps returning. Needs your decision.' }
  }
  if (t.phase === 'round-cap') {
    return { who: 'you', title: 'Review hit the round cap. Needs your decision to continue.' }
  }
  if (t.phase.startsWith('slice-done ')) {
    const sl = t.phase.slice('slice-done '.length)
    return { who: 'agents', title: `Slice ${sl}${on} is CLEAN. Commit and advance slice.` }
  }
  if (t.phase.startsWith('build ')) {
    const sl = t.phase.slice('build '.length)
    return { who: 'agents', title: `Building slice ${sl}${on}.` }
  }
  switch (t.phase) {
    case 'human review':
      return { who: 'reviewers', title: 'PR is open. Waiting on team review.' }
    case 'ticket':
      return { who: 'agents', title: 'Waiting for ticket.md before planning starts.' }
    case 'design':
      return { who: 'agents', title: 'Writing design.md before first build.' }
    case 'plan':
    case 'investigate':
    case 'map':
    case 'plan-review':
      return { who: 'agents', title: 'Planning: mapping code, spec, and plan review.' }
    case 'not-ready':
      if (hasWorkingAgent(t)) return { who: 'agents', title: `Builder${on} is working.` }
      if (hasBlockedAgent(t)) return { who: 'you', title: `Agent${on} is waiting for input or permission.` }
      return quietHours >= QUIET_HOURS
        ? { who: 'problem', title: `Builder${on} quiet for ${quietHours}h. It may have stopped.` }
        : { who: 'agents', title: `Builder${on} is working.` }
    case 'accept':
      return { who: 'you', title: 'All repos CLEAN. Review Diff Tour and open PR.' }
    case 'decide':
      return { who: 'you', title: `Review stopped for a decision${on}.` }
    case 'repair':
      return { who: 'agents', title: `Builder is fixing review findings${on}.` }
    case 'build':
      return { who: 'agents', title: `Building${on}.` }
    case 'real-run':
      return { who: 'you', title: `Needs a real run before final review${on}.` }
  }
  const review = /^review r(\d+)$/.exec(t.phase)
  if (review) return { who: 'agents', title: `Review round ${review[1]}${on} is ready.` }
  return { who: 'agents', title: t.why }
}

/** Pipeline stage progress for the 5-stage visual bar and SVG flow diagram. */
export function stagesOf(t: Ticket): Record<StageKey, StageState> {
  if (t.verdict === 'ERROR') {
    return { plan: 'error', decisions: 'pending', build: 'pending', review: 'pending', ship: 'pending' }
  }
  const p = t.phase
  const hasRounds = t.repos.some((r) => r.rounds.length > 0)
  const allClean = t.repos.length > 0 && t.repos.every((r) => r.rounds.at(-1)?.status === 'CLEAN')
  const openAsks = (t.openAsks ?? 0) > 0

  if (p === 'human review') {
    return { plan: 'done', decisions: 'done', build: 'done', review: 'done', ship: 'done' }
  }
  if (p === 'accept') {
    return { plan: 'done', decisions: 'done', build: 'done', review: 'done', ship: 'waiting' }
  }
  if (p === 'ticket' || p === 'plan' || p === 'investigate' || p === 'map' || p === 'plan-review' || p === 'design') {
    return {
      plan: p === 'ticket' ? 'waiting' : 'active',
      decisions: openAsks ? 'waiting' : 'pending',
      build: 'pending',
      review: 'pending',
      ship: 'pending'
    }
  }
  if (p === 'ask') {
    return { plan: 'done', decisions: 'waiting', build: 'pending', review: 'pending', ship: 'pending' }
  }
  if (p === 'build' || p.startsWith('build ') || p === 'not-ready' || p === 'repair' || p.startsWith('slice-done ')) {
    const revState: StageState = hasRounds ? (p === 'repair' ? 'waiting' : 'active') : 'pending'
    return {
      plan: 'done',
      decisions: openAsks ? 'waiting' : 'done',
      build: 'active',
      review: revState,
      ship: 'pending'
    }
  }
  if (p === 'decide' || p === 'recurring' || p === 'round-cap' || p === 'real-run') {
    return {
      plan: 'done',
      decisions: p === 'decide' || p === 'recurring' ? 'waiting' : 'done',
      build: 'done',
      review: 'waiting',
      ship: 'pending'
    }
  }
  if (/^review r\d+$/.test(p)) {
    return {
      plan: 'done',
      decisions: openAsks ? 'waiting' : 'done',
      build: 'done',
      review: 'active',
      ship: allClean ? 'waiting' : 'pending'
    }
  }
  return { plan: 'done', decisions: 'done', build: 'active', review: hasRounds ? 'active' : 'pending', ship: 'pending' }
}

/** Which workflow role is currently driving this ticket. */
export function activeRoleOf(t: Ticket): 'orchestrator' | 'planner' | 'builder' | 'reviewer' {
  const p = t.phase
  if (p === 'plan' || p === 'investigate' || p === 'map') return 'planner'
  if (/^review r\d+$/.test(p)) return 'reviewer'
  if (p === 'build' || p.startsWith('build ') || p === 'repair' || p === 'not-ready') return 'builder'
  return 'orchestrator'
}

const RANK: Record<Who, number> = { you: 0, problem: 1, agents: 2, reviewers: 3 }

/** Your moves first, then problems, then agent work, then open PRs; most recently touched first within each. */
export function ordered(tickets: Ticket[], now?: number): Ticket[] {
  return [...tickets].sort((a, b) => RANK[summary(a, now).who] - RANK[summary(b, now).who] || b.updated - a.updated)
}

export function statusOf(tickets: Ticket[], now?: number) {
  const visible = tickets.filter((t) => !t.dismissed)
  if (visible.length === 0) return { text: 'No tickets', tone: 'neutral' as const, tooltip: 'Ticket Board: no open tickets' }
  const count = (w: Who) => visible.filter((t) => summary(t, now).who === w).length
  const tooltip = ordered(visible, now).map((t) => `${t.ticket}: ${summary(t, now).title}`).join('\n').slice(0, 256)
  if (count('you')) return { text: `${count('you')} need you`, tone: 'accent' as const, tooltip }
  if (count('problem')) return { text: `${count('problem')} stuck`, tone: 'warning' as const, tooltip }
  if (count('agents')) return { text: `${count('agents')} active`, tone: 'neutral' as const, tooltip }
  return { text: `${visible.length} in PR review`, tone: 'neutral' as const, tooltip }
}

/** The reason as a headline plus one line per step: "X hasn't finished: a; b" → ["X hasn't finished", "a", "b"]. */
export function splitWhy(why: string): { head: string; steps: string[] } {
  const i = why.indexOf(': ')
  if (i < 0) return { head: why, steps: [] }
  return { head: why.slice(0, i), steps: why.slice(i + 2).split('; ').map((s) => s.trim()).filter(Boolean) }
}

/** Repo names without the prefix the ticket's repos share, so a narrow sidebar shows what differs. */
export function shortNames(repos: string[]): string[] {
  if (repos.length < 2) return repos
  let p = repos[0]
  for (const r of repos) while (!r.startsWith(p)) p = p.slice(0, -1)
  p = p.slice(0, p.lastIndexOf('-') + 1)
  return repos.map((r) => r.slice(p.length) || r)
}

/** Parse decisions.md into D-entries and approved Ask answers. */
export function parseDecisions(text: string): { decisions: DecisionItem[]; answeredAsks: Record<number, string> } {
  const decisions: DecisionItem[] = []
  const answeredAsks: Record<number, string> = {}
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    const ask = line.match(/^(?:-\s*)?Ask\s+(\d+)\s*[:.]\s*(.+)$/i)
    if (ask) {
      const body = ask[2].trim()
      if (/approved by user\s+\d{4}-\d{2}-\d{2}/i.test(body)) {
        answeredAsks[Number(ask[1])] = body
      }
      continue
    }
    const dec = line.match(/^(?:#+\s*|-\s*\*\*|-\s*|\*\*)?(D\d+)\b\**\s*[:.—-]?\s*(.*)$/)
    if (dec) {
      const body = dec[2].trim()
      decisions.push({
        id: dec[1],
        text: body || line,
        superseded: /\bSUPERSEDED\b/i.test(line)
      })
    }
  }
  return { decisions, answeredAsks }
}

/** Parse findings from a markdown review ledger as fallback when round verdict JSON is absent. */
export function parseLedgerRounds(text: string): Record<number, { reviewType?: string; summary?: string; findings: Finding[] }> {
  const out: Record<number, { reviewType?: string; summary?: string; findings: Finding[] }> = {}
  let cur: number | null = null
  for (const raw of text.split('\n')) {
    const hdr = raw.match(/^##\s+Round\s+(\d+)\b.*:\s*(\S+)\s*$/i)
    if (hdr) {
      cur = Number(hdr[1])
      out[cur] = { reviewType: hdr[2].toLowerCase(), findings: [] }
      continue
    }
    if (cur === null) continue
    const sum = raw.match(/^Summary:\s*(.+)$/)
    if (sum) {
      out[cur].summary = sum[1].trim()
      continue
    }
    const finding = raw.match(/^-\s+\*\*(F\d+)\s+([\w-]+)\*\*(?:\s+\(([^)]+)\))?\s*(.*)$/)
    if (finding) {
      out[cur].findings.push({
        id: finding[1],
        severity: finding[2],
        file: finding[3] || undefined,
        summary: finding[4].trim()
      })
      continue
    }
    const triage = raw.match(/^-\s+triage:\s+(F\d+)\s+(drop|downgrade|keep)\s+\([^)]*->\s*([^)]+)\):\s*(.+?)(?:\s+\(([^)]+)\))?$/)
    if (triage) {
      const hit = out[cur].findings.find((f) => f.id === triage[1])
      if (hit) {
        hit.triage = { action: triage[2], severity: triage[3].trim(), reason: triage[4].trim(), evidence: triage[5]?.trim() }
      }
    }
  }
  return out
}

/** Count open required findings in a repo's latest non-clean round. */
export function openFindingsOf(repos: RepoState[]): number {
  let total = 0
  for (const r of repos) {
    const last = r.rounds.at(-1)
    if (last && last.status !== 'CLEAN' && last.status !== 'DELTA_PASS') {
      total += last.blocking + last.should_fix
    }
  }
  return total
}

/** Human-readable relative time ("just now", "4m ago", "2h ago", "3d ago"). */
export function ago(epochSec: number, nowSec = Date.now() / 1000): string {
  const s = Math.max(0, Math.floor(nowSec - epochSec))
  if (s < 45) return 'just now'
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h ago`
  return `${Math.floor(h / 24)}d ago`
}
