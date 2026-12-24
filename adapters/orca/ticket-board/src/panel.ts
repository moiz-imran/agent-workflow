// Visual Ticket Board sidebar: grouped by urgency, 5-stage pipeline bar per ticket, live worker indicators,
// dismiss/restore for dead checkouts, and one-click open of the full-width Ticket View tab.
import {
  ago,
  hasBlockedAgent,
  hasWorkingAgent,
  ordered,
  shortNames,
  type StageKey,
  stagesOf,
  summary,
  type Ticket,
  type Who
} from './board'

const REFRESH_MS = 30_000
const STAGES: { key: StageKey; label: string }[] = [
  { key: 'plan', label: 'Plan' },
  { key: 'decisions', label: 'Decide' },
  { key: 'build', label: 'Build' },
  { key: 'review', label: 'Review' },
  { key: 'ship', label: 'Ship' }
]

const css = document.createElement('style')
css.textContent = `
:root{
  --fg:var(--orca-foreground,#1c1917);
  --bg:var(--orca-background,#fff);
  --dim:color-mix(in srgb,var(--fg) 56%,transparent);
  --line:color-mix(in srgb,var(--fg) 13%,transparent);
  --card:color-mix(in srgb,var(--fg) 3.5%,var(--bg));
  --card-hi:color-mix(in srgb,var(--fg) 6.5%,var(--bg));
  --accent:#2563eb;
  --accent-bg:rgba(37,99,235,.12);
  --warn:#b45309;
  --warn-bg:rgba(245,158,11,.15);
  --bad:#dc2626;
  --bad-bg:rgba(220,38,38,.14);
  --ok:#15803d;
  --ok-bg:rgba(22,163,74,.14);
}
html.dark{
  --accent:#60a5fa;
  --accent-bg:rgba(96,165,250,.16);
  --warn:#fbbf24;
  --warn-bg:rgba(251,191,36,.16);
  --bad:#f87171;
  --bad-bg:rgba(248,113,113,.16);
  --ok:#4ade80;
  --ok-bg:rgba(74,222,128,.16);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:12.5px/1.45 system-ui,-apple-system,sans-serif;overflow-x:hidden}
.wrap{padding:10px 10px 28px;display:flex;flex-direction:column;gap:10px}
.top{display:flex;align-items:center;justify-content:space-between;gap:6px}
.counts{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
.chip{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:99px;border:1px solid var(--line);background:var(--card);font-size:11px;font-weight:600;color:var(--dim);cursor:pointer}
.chip.on{border-color:var(--accent);color:var(--accent);background:var(--accent-bg)}
.chip.you{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 35%,transparent);background:var(--warn-bg)}
.chip.act{color:var(--accent)}
.icon-btn{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:3px 7px;font-size:11px;cursor:pointer}
.icon-btn:hover{background:var(--card-hi)}
.sec{font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;color:var(--dim);margin:4px 2px 0}
.card{border:1px solid var(--line);border-left:3px solid var(--line);border-radius:8px;background:var(--card);padding:9px 10px;display:flex;flex-direction:column;gap:6px;transition:background .12s,border-color .12s}
.card:hover{background:var(--card-hi)}
.card.you{border-left-color:var(--warn)}
.card.problem{border-left-color:var(--bad)}
.card.agents{border-left-color:var(--accent)}
.card.reviewers{border-left-color:var(--ok)}
.card.dimmed{opacity:.65}
.row{display:flex;align-items:center;justify-content:space-between;gap:6px;min-width:0}
.id-btn{border:0;background:none;padding:0;margin:0;color:var(--fg);font:700 13px ui-monospace,SFMono-Regular,monospace;cursor:pointer;text-align:left;display:inline-flex;align-items:center;gap:6px}
.id-btn:hover{color:var(--accent);text-decoration:underline}
.dot{width:7px;height:7px;border-radius:50%;background:var(--dim);flex:0 0 auto}
.dot.live{background:var(--accent);box-shadow:0 0 0 0 var(--accent);animation:pulse 1.8s infinite}
.dot.warn{background:var(--warn)}
.dot.bad{background:var(--bad)}
.dot.ok{background:var(--ok)}
@keyframes pulse{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--accent) 55%,transparent)}70%{box-shadow:0 0 0 6px transparent}100%{box-shadow:0 0 0 0 transparent}}
.meta{font-size:11px;color:var(--dim);white-space:nowrap}
.title{font-size:12px;color:var(--fg);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.why{font-size:11.5px;color:var(--dim)}
.why.you{color:var(--warn);font-weight:500}
.why.problem{color:var(--bad);font-weight:500}
.stages{display:grid;grid-template-columns:repeat(5,1fr);gap:3px;margin:2px 0}
.st{height:4px;border-radius:99px;background:var(--line)}
.st.done{background:var(--ok)}
.st.active{background:var(--accent)}
.st.waiting{background:var(--warn)}
.st.error{background:var(--bad)}
.repos{display:flex;flex-direction:column;gap:2px}
.repo-line{display:flex;align-items:center;justify-content:space-between;gap:6px;font:11px ui-monospace,SFMono-Regular,monospace;color:var(--dim)}
.repo-line span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pill{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:99px;font-size:10.5px;font-weight:600;border:1px solid var(--line);background:var(--bg);color:var(--dim);white-space:nowrap}
.pill.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 35%,transparent);background:var(--ok-bg)}
.pill.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 35%,transparent);background:var(--warn-bg)}
.pill.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 35%,transparent);background:var(--bad-bg)}
.pill.accent{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 35%,transparent);background:var(--accent-bg)}
.acts{display:flex;flex-wrap:wrap;gap:5px;margin-top:2px}
.btn{border:1px solid var(--line);background:var(--bg);color:var(--fg);border-radius:6px;padding:2px 8px;font:500 11px system-ui,sans-serif;cursor:pointer}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{opacity:.92;color:#fff}
.btn.ghost{border-color:transparent;background:transparent;color:var(--dim);padding:2px 5px}
.btn.ghost:hover{color:var(--fg)}
.note{font-size:11px;color:var(--accent)}
.err{padding:8px 10px;border-radius:8px;border:1px solid color-mix(in srgb,var(--bad) 40%,transparent);background:var(--bad-bg);color:var(--bad);font-size:12px}
.empty{padding:24px 12px;text-align:center;color:var(--dim);border:1px dashed var(--line);border-radius:8px}
.foot{display:flex;justify-content:center;padding-top:4px}
`
document.head.append(css)
document.body.innerHTML = '<div class="wrap"></div>'
const root = document.querySelector('.wrap') as HTMLElement

const esc = (s: unknown) =>
  String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string)

let allTickets: Ticket[] | null = null
let loadError: string | null = null
let filter: Who | 'all' = 'all'
let showHidden = false
let flash: { ticket: string; text: string } | null = null

async function refresh(): Promise<void> {
  try {
    allTickets = (await orca.plugin.request('board.read')) as Ticket[]
    loadError = null
  } catch (e) {
    loadError = e instanceof Error ? e.message : String(e)
  }
  draw()
}

function dotClass(t: Ticket, who: Who): string {
  if (hasWorkingAgent(t)) return 'dot live'
  if (hasBlockedAgent(t) || who === 'you') return 'dot warn'
  if (who === 'problem') return 'dot bad'
  if (who === 'reviewers') return 'dot ok'
  return 'dot'
}

function repoSummary(name: string, r: Ticket['repos'][number]): string {
  const last = r.rounds.at(-1)
  const trend = r.rounds.slice(-3).map((x) => x.blocking + x.should_fix).join('→')
  const parts = [
    name,
    last ? `r${last.n} ${last.status.toLowerCase().replace(/_/g, ' ')}` : 'no rounds',
    trend && trend !== '0' ? `(${trend})` : ''
  ].filter(Boolean)
  return parts.join(' · ')
}

function cardHtml(t: Ticket, now: number): string {
  const full = t.repos.map((r) => r.repo)
  const names = shortNames(full)
  const shorten = (text: string) => full.reduce((out, r, i) => out.split(r).join(names[i]), text)
  const { who, title } = summary(t, now)
  const stages = stagesOf(t)
  const working = hasWorkingAgent(t)
  const badge =
    working
      ? '<span class="pill accent">Working</span>'
      : who === 'you'
        ? '<span class="pill warn">Needs you</span>'
        : who === 'problem'
          ? '<span class="pill bad">Stuck</span>'
          : who === 'reviewers'
            ? '<span class="pill ok">PR</span>'
            : `<span class="pill">${esc(t.phase)}</span>`
  const prButtons = t.repos
    .map((r, i) =>
      r.pr ? `<button class="btn" data-act="pr" data-url="${esc(r.pr)}">${t.repos.length > 1 ? `PR ${esc(names[i])}` : 'PR ↗'}</button>` : ''
    )
    .join('')
  const tourButtons = t.repos
    .map((r, i) =>
      r.difftourPath
        ? `<button class="btn" data-act="tour" data-ticket="${esc(t.ticket)}" data-repo="${i}">${t.repos.length > 1 ? `Tour ${esc(names[i])}` : 'Diff Tour'}</button>`
        : ''
    )
    .join('')
  const nudgeButtons =
    t.phase === 'not-ready' && who === 'problem'
      ? t.repos
          .map((r, i) =>
            r.builder
              ? `<button class="btn" data-act="nudge" data-ticket="${esc(t.ticket)}" data-repo="${i}">Nudge ${t.repos.length > 1 ? esc(names[i]) : 'builder'}</button>`
              : ''
          )
          .join('')
      : ''
  const said = flash?.ticket === t.ticket ? `<div class="note">${esc(flash.text)}</div>` : ''
  return `<div class="card ${who}${t.dismissed ? ' dimmed' : ''}">
    <div class="row">
      <button class="id-btn" data-act="report" data-ticket="${esc(t.ticket)}" title="Open visual Ticket View">
        <span class="${dotClass(t, who)}"></span>${esc(t.ticket)}
      </button>
      <div class="row" style="gap:5px">
        ${badge}
        <span class="meta">${esc(ago(t.updated, now))}</span>
      </div>
    </div>
    ${t.title ? `<div class="title" title="${esc(t.title)}">${esc(t.title)}</div>` : ''}
    <div class="why ${who}">${esc(shorten(title))}</div>
    <div class="stages" title="Plan · Decide · Build · Review · Ship">
      ${STAGES.map((s) => `<div class="st ${stages[s.key]}" title="${s.label}: ${stages[s.key]}"></div>`).join('')}
    </div>
    <div class="repos">
      ${t.repos
        .map((r, i) => {
          const live = r.agents?.find((a) => a.state === 'working' || a.state === 'blocked' || a.state === 'waiting')
          const liveTag = live
            ? `<span class="pill ${live.state === 'working' ? 'accent' : 'warn'}">${esc(live.agent ?? 'agent')} · ${esc(live.state)}</span>`
            : r.checks
              ? `<span class="pill ${r.checks.ok ? 'ok' : 'bad'}">${r.checks.ok ? 'checks ✓' : 'checks ✕'}</span>`
              : ''
          return `<div class="repo-line"><span>${esc(repoSummary(names[i], r))}</span>${liveTag}</div>`
        })
        .join('')}
    </div>
    ${said}
    <div class="acts">
      <button class="btn primary" data-act="report" data-ticket="${esc(t.ticket)}">Inspect</button>
      ${t.phase !== 'checkout gone' ? `<button class="btn" data-act="open" data-ticket="${esc(t.ticket)}" data-repo="0">Workspace</button>` : ''}
      ${tourButtons}${prButtons}${nudgeButtons}
      <button class="btn ghost" style="margin-left:auto" data-act="dismiss" data-ticket="${esc(t.ticket)}" data-next="${t.dismissed ? '0' : '1'}" title="${t.dismissed ? 'Restore ticket to board' : 'Hide ticket from board'}">${t.dismissed ? 'Restore' : 'Hide'}</button>
    </div>
  </div>`
}

function draw(): void {
  const now = Date.now() / 1000
  const list = allTickets ?? []
  const active = list.filter((t) => !t.dismissed)
  const hidden = list.filter((t) => t.dismissed)
  const count = (w: Who) => active.filter((t) => summary(t, now).who === w).length
  const shown = ordered(
    (showHidden ? list : active).filter((t) => filter === 'all' || summary(t, now).who === filter),
    now
  )

  const groups: { who: Who; label: string }[] = [
    { who: 'you', label: 'Needs you' },
    { who: 'problem', label: 'Attention' },
    { who: 'agents', label: 'In progress' },
    { who: 'reviewers', label: 'In PR review' }
  ]

  const body =
    allTickets === null
      ? '<div class="empty">Reading pipeline…</div>'
      : shown.length === 0
        ? `<div class="empty">${active.length === 0 ? 'No active tickets' : 'No tickets match this filter'}</div>`
        : groups
            .map((g) => {
              const items = shown.filter((t) => summary(t, now).who === g.who)
              if (!items.length) return ''
              return `<div class="sec">${g.label} (${items.length})</div>${items.map((t) => cardHtml(t, now)).join('')}`
            })
            .join('')

  root.innerHTML = `
    <div class="top">
      <div class="counts">
        <button class="chip ${filter === 'all' ? 'on' : ''}" data-filter="all">All ${active.length}</button>
        ${count('you') ? `<button class="chip you ${filter === 'you' ? 'on' : ''}" data-filter="you">You ${count('you')}</button>` : ''}
        ${count('agents') ? `<button class="chip act ${filter === 'agents' ? 'on' : ''}" data-filter="agents">Active ${count('agents')}</button>` : ''}
        ${count('reviewers') ? `<button class="chip ${filter === 'reviewers' ? 'on' : ''}" data-filter="reviewers">PR ${count('reviewers')}</button>` : ''}
      </div>
      <button class="icon-btn" data-act="refresh" title="Refresh board">↻</button>
    </div>
    ${loadError ? `<div class="err">${esc(loadError)}</div>` : ''}
    ${body}
    ${hidden.length ? `<div class="foot"><button class="btn ghost" data-act="toggle-hidden">${showHidden ? 'Hide dismissed' : `Show ${hidden.length} hidden`}</button></div>` : ''}
  `
}

async function runAction(ticket: string, work: () => Promise<unknown>, okNote = ''): Promise<void> {
  try {
    await work()
    flash = okNote ? { ticket, text: okNote } : null
  } catch (e) {
    flash = { ticket, text: e instanceof Error ? e.message : String(e) }
  }
  draw()
}

document.addEventListener('click', (e) => {
  const el = (e.target as HTMLElement).closest('[data-act],[data-filter]') as HTMLElement | null
  if (!el) return
  if (el.dataset.filter) {
    filter = el.dataset.filter as Who | 'all'
    draw()
    return
  }
  const act = el.dataset.act
  const ticket = el.dataset.ticket ?? ''
  const repo = Number(el.dataset.repo ?? 0)
  if (act === 'refresh') {
    void refresh()
  } else if (act === 'toggle-hidden') {
    showHidden = !showHidden
    draw()
  } else if (act === 'report') {
    void runAction(ticket, () => orca.plugin.request('board.openReport', { ticket }))
  } else if (act === 'open') {
    void runAction(ticket, () => orca.plugin.request('board.open', { ticket, repo }))
  } else if (act === 'tour') {
    void runAction(ticket, () => orca.plugin.request('board.openDifftour', { ticket, repo }))
  } else if (act === 'nudge') {
    void runAction(ticket, () => orca.plugin.request('board.nudge', { ticket, repo }), 'Nudge sent.')
  } else if (act === 'dismiss') {
    const dismissed = el.dataset.next === '1'
    void runAction(ticket, async () => {
      await orca.plugin.request('board.dismiss', { ticket, dismissed })
      await refresh()
    })
  } else if (act === 'pr' && el.dataset.url) {
    void orca.shell?.openExternal(el.dataset.url)
  }
})

orca.plugin.on('changed', () => void refresh())
orca.on('theme', () => draw())
setInterval(() => void refresh(), REFRESH_MS)
draw()
void refresh()
