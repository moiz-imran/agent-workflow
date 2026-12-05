// Pure helpers shared by the worker, the panel and the tests (no Node imports, so the panel can load it).
export const LONG_RUN = 8 // review rounds before a repo is flagged
export const QUIET_HOURS = 3 // a builder silent this long has probably stopped

export type Round = { n: number; status: string; blocking: number; should_fix: number }
export type Ticket = {
  ticket: string
  verdict: 'NEXT' | 'STOP' | 'DONE' | 'ERROR'
  phase: string
  why: string
  updated: number // seconds since the epoch
  repos: { repo: string; path: string; builder?: string | null; rounds: Round[]; human: string | null; pr?: string }[]
}

export type Who = 'you' | 'problem' | 'agents' | 'reviewers'
/** What the person reads: who has the next move and what it is. `why` stays for the agent details. */
export type Summary = { who: Who; title: string }

export const lastRound = (t: Ticket) => Math.max(0, ...t.repos.flatMap((r) => r.rounds.map((x) => x.n)))

/** pipeline.py's reasons start with the repo they are about: "<repo>'s builder …", "<repo> round 3 …". */
const repoOf = (t: Ticket) => /^([\w.-]+?)(?:'s | round | is )/.exec(t.why)?.[1] ?? ''

export function summary(t: Ticket, now = Date.now() / 1000): Summary {
  const repo = repoOf(t)
  const on = repo ? ` on ${repo}` : ''
  const quietHours = Math.floor((now - t.updated) / 3600)
  if (t.verdict === 'ERROR') {
    return { who: 'problem', title: t.phase === 'checkout gone' ? 'Its checkout was deleted. Point pipeline.json at the new one or close the ticket.' : 'The board can’t read this ticket.' }
  }
  switch (t.phase) {
    case 'human review':
      return { who: 'reviewers', title: 'PR is open. Waiting on the team’s review.' }
    case 'recurring':
      return { who: 'you', title: 'The same finding keeps coming back. The orchestrator needs a decision from you.' }
    case 'not-ready':
      return quietHours >= QUIET_HOURS
        ? { who: 'problem', title: `The builder${on} has been quiet for ${quietHours}h. It may have stopped: ask the orchestrator to check it.` }
        : { who: 'agents', title: `The builder${on} is working.` }
    case 'accept':
      return { who: 'agents', title: 'Review is clean. The orchestrator opens the PR next.' }
    case 'decide':
      return { who: 'agents', title: `The orchestrator is deciding on a review question${on}.` }
    case 'repair':
      return { who: 'agents', title: `The builder is fixing review findings${on}.` }
    case 'build':
      return { who: 'agents', title: `Building${on}.` }
    case 'investigate':
    case 'map':
    case 'plan-review':
      return { who: 'agents', title: 'Planning: mapping the code and reviewing the plan.' }
  }
  const review = /^review r(\d+)$/.exec(t.phase)
  if (review) return { who: 'agents', title: `Review round ${review[1]}${on} is next.` }
  return { who: 'agents', title: t.why }
}

const RANK: Record<Who, number> = { you: 0, problem: 1, agents: 2, reviewers: 3 }

/** Your moves first, then problems, then agent work, then open PRs; the most recently touched first within each. */
export function ordered(tickets: Ticket[], now?: number): Ticket[] {
  return [...tickets].sort((a, b) => RANK[summary(a, now).who] - RANK[summary(b, now).who] || b.updated - a.updated)
}

export function statusOf(tickets: Ticket[], now?: number) {
  if (tickets.length === 0) return { text: 'No tickets', tone: 'neutral' as const, tooltip: 'Ticket Board: no open tickets' }
  const count = (w: Who) => tickets.filter((t) => summary(t, now).who === w).length
  const tooltip = ordered(tickets, now).map((t) => `${t.ticket}: ${summary(t, now).title}`).join('\n').slice(0, 256)
  if (count('you')) return { text: `${count('you')} need you`, tone: 'accent' as const, tooltip }
  if (count('problem')) return { text: `${count('problem')} stuck`, tone: 'warning' as const, tooltip }
  if (count('agents')) return { text: `${count('agents')} in progress`, tone: 'neutral' as const, tooltip }
  return { text: `${tickets.length} in PR review`, tone: 'neutral' as const, tooltip }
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
