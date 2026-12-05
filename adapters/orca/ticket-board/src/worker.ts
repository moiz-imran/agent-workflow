// Shows the ticket pipeline. State comes from `pipeline.py status`, which writes nothing. The only actions are
// opening a ticket's workspace and nudging a quiet builder; both name their target from this worker's own read.
import { execFile } from 'node:child_process'
import { homedir } from 'node:os'
import { join } from 'node:path'
import type { OrcaWorkerApi } from 'orca/worker'
import { ordered, statusOf, type Ticket } from './board'

// Orca's worker gets a reduced environment, so commands resolve through this PATH, not your shell's.
// A version-manager shim (pyenv, asdf) may not run here: point TICKET_BOARD_PYTHON at a real python3 (3.11+).
// Override any of these with the environment variable named next to it, or edit the defaults.
const env = (name: string, fallback: string) => process.env[name] || fallback
const PATH = env('TICKET_BOARD_PATH',
  '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/Applications/Orca.app/Contents/Resources/bin')
const PYTHON = env('TICKET_BOARD_PYTHON', 'python3')
const GH = env('TICKET_BOARD_GH', 'gh')
const GIT = env('TICKET_BOARD_GIT', 'git')
const ORCA = env('TICKET_BOARD_ORCA', 'orca')
const PIPELINE = env('TICKET_BOARD_PIPELINE', join(homedir(), 'agent-workflow', 'bin', 'pipeline.py'))
const REFRESH_MS = 60000
const ENV = { HOME: homedir(), PATH }

function run(file: string, args: string[], cwd?: string): Promise<string> {
  return new Promise((resolve, reject) => execFile(file, args, { cwd, timeout: 30000, env: ENV }, (error, stdout, stderr) =>
    error ? reject(new Error((stderr || error.message).trim().split('\n').pop())) : resolve(stdout)))
}

// One `gh pr view` per checkout waiting on review. Each link is remembered for the branch it was found on, so a
// reused workspace on a new branch looks again, and for 30 minutes, so a PR closed and replaced shows up.
const PR_TTL_MS = 30 * 60000
const prs = new Map<string, { url: string; at: number }>() // key: "<path>\0<branch>"
export async function prOf(path: string, now = Date.now()): Promise<string | undefined> {
  try {
    const branch = (await run(GIT, ['rev-parse', '--abbrev-ref', 'HEAD'], path)).trim()
    const key = `${path}\0${branch}`
    const hit = prs.get(key)
    if (hit && now - hit.at < PR_TTL_MS) return hit.url
    const url = (await run(GH, ['pr', 'view', branch, '--json', 'url', '-q', '.url'], path)).trim()
    if (url) prs.set(key, { url, at: now })
    return url || undefined
  } catch {
    return undefined // no PR for this branch yet, or gh is offline: retried on the next refresh
  }
}

async function withPrs(tickets: Ticket[]): Promise<Ticket[]> {
  await Promise.all(tickets.filter((t) => t.phase === 'human review').flatMap((t) => t.repos.map(async (r) => { r.pr = await prOf(r.path) })))
  return tickets
}

function readBoard(): Promise<Ticket[]> {
  return new Promise((resolve, reject) => {
    execFile(PYTHON, ['-I', PIPELINE, 'status'], { timeout: 30000, maxBuffer: 8 << 20, env: ENV },
      (error, stdout, stderr) => {
        if (error) return reject(new Error((stderr || error.message).trim().split('\n').pop()))
        try {
          resolve(JSON.parse(stdout))
        } catch {
          reject(new Error(`unexpected pipeline.py output: ${stdout.slice(0, 120)}`))
        }
      })
  })
}

export default function activate(orca: OrcaWorkerApi): void {
  let inflight: Promise<Ticket[]> | null = null
  let last: Ticket[] = []
  const read = () => (inflight ??= readBoard().then(withPrs).then((t) => (last = t)).finally(() => (inflight = null)))
  // The panel names a ticket and repo index; the path and builder come from the last read, never from the panel.
  const repoOf = (input: unknown) => {
    const { ticket, repo } = (input ?? {}) as { ticket?: string; repo?: number }
    const r = last.find((t) => t.ticket === ticket)?.repos[repo ?? 0]
    if (!r) throw new Error(`${ticket} is not on the board`)
    return { ticket: ticket!, ...r }
  }
  orca.panels.handle('board.open', async (input) => {
    await run(ORCA, ['worktree', 'activate', '--worktree', `path:${repoOf(input).path}`])
    return null
  })
  orca.panels.handle('board.nudge', async (input) => {
    const r = repoOf(input)
    if (!r.builder) throw new Error(`no builder is recorded for ${r.repo}`)
    await run(ORCA, ['orchestration', 'send', '--to', r.builder, '--subject', `${r.ticket}: status check`, '--body',
      `The Ticket Board has seen no progress on ${r.ticket} (${r.repo}) for a while. If you stopped, continue the task. ` +
      'If you are blocked, tell the orchestrator what you need.'])
    return null
  })
  const refresh = async () => {
    try {
      await orca.host.call('statusBar.update', { id: 'stopped', icon: 'flag', visible: true, ...statusOf(await read()) })
    } catch (e) {
      await orca.host.call('statusBar.update', { id: 'stopped', icon: 'flag', text: 'Tickets ?', tone: 'danger', tooltip: String(e) })
    }
  }
  orca.panels.handle('board.read', async () => ordered(await read()) as never)
  setInterval(() => void refresh(), REFRESH_MS)
  void refresh()
}
