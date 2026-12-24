// Full-width Ticket View custom editor (`*.ticket.json`): live SVG role-to-artifact flow diagram,
// Needs-You callout, round-by-round findings with triage, per-repo slice progress, decisions, and artifacts.
import {
  activeRoleOf,
  ago,
  type Finding,
  hasBlockedAgent,
  hasWorkingAgent,
  type RepoState,
  type RoleConfig,
  type Round,
  shortNames,
  splitWhy,
  type StageKey,
  stagesOf,
  type StageState,
  summary,
  type TicketDetail
} from './board'

type TabKey = 'findings' | 'repos' | 'decisions' | 'artifacts'
type FlowEdge = { role: string; stage: StageKey; label: string; live: boolean; done: boolean }

const STAGE_TO_TAB: Record<StageKey, TabKey> = {
  plan: 'artifacts',
  decisions: 'decisions',
  build: 'repos',
  review: 'findings',
  ship: 'repos'
}

const css = document.createElement('style')
css.textContent = `
:root{
  --fg:var(--orca-foreground,#1c1917);
  --bg:var(--orca-background,#fff);
  --dim:color-mix(in srgb,var(--fg) 56%,transparent);
  --line:color-mix(in srgb,var(--fg) 13%,transparent);
  --card:color-mix(in srgb,var(--fg) 3.2%,var(--bg));
  --card-hi:color-mix(in srgb,var(--fg) 6%,var(--bg));
  --accent:#2563eb;
  --accent-bg:rgba(37,99,235,.11);
  --warn:#b45309;
  --warn-bg:rgba(245,158,11,.14);
  --bad:#dc2626;
  --bad-bg:rgba(220,38,38,.13);
  --ok:#15803d;
  --ok-bg:rgba(22,163,74,.13);
  --purple:#7c3aed;
  --purple-bg:rgba(124,58,237,.12);
}
html.dark{
  --accent:#60a5fa;
  --accent-bg:rgba(96,165,250,.15);
  --warn:#fbbf24;
  --warn-bg:rgba(251,191,36,.15);
  --bad:#f87171;
  --bad-bg:rgba(248,113,113,.15);
  --ok:#4ade80;
  --ok-bg:rgba(74,222,128,.15);
  --purple:#a78bfa;
  --purple-bg:rgba(167,139,250,.15);
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.5 system-ui,-apple-system,sans-serif}
.page{max-width:1180px;margin:0 auto;padding:18px 22px 64px;display:flex;flex-direction:column;gap:16px}
.hdr{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line);padding-bottom:14px}
.hdr-left{display:flex;flex-direction:column;gap:4px;min-width:240px;flex:1}
.hdr-top{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.ticket-id{font:700 20px ui-monospace,SFMono-Regular,monospace;letter-spacing:-.02em}
.ticket-title{font-size:14px;color:var(--dim)}
.hdr-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.pill{display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:99px;font-size:11.5px;font-weight:600;border:1px solid var(--line);background:var(--card);color:var(--dim);white-space:nowrap}
.pill.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 38%,transparent);background:var(--ok-bg)}
.pill.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 38%,transparent);background:var(--warn-bg)}
.pill.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 38%,transparent);background:var(--bad-bg)}
.pill.accent{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 38%,transparent);background:var(--accent-bg)}
.pill.purple{color:var(--purple);border-color:color-mix(in srgb,var(--purple) 38%,transparent);background:var(--purple-bg)}
.btn{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:7px;padding:5px 11px;font:500 12px system-ui,sans-serif;cursor:pointer;display:inline-flex;align-items:center;gap:5px}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{opacity:.92;color:#fff}
.callout{padding:11px 14px;border-radius:10px;border:1px solid color-mix(in srgb,var(--warn) 40%,transparent);border-left:4px solid var(--warn);background:var(--warn-bg);display:flex;flex-direction:column;gap:6px}
.callout.bad{border-color:color-mix(in srgb,var(--bad) 40%,transparent);border-left-color:var(--bad);background:var(--bad-bg)}
.callout h3{margin:0;font-size:13px;display:flex;align-items:center;gap:8px}
.callout ul{margin:2px 0 0 18px;padding:0}
.callout li{margin:2px 0}
.sec-hdr{display:flex;align-items:center;justify-content:space-between;gap:8px}
.sec-title{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.07em;color:var(--dim)}
.flow-box{position:relative;border:1px solid var(--line);border-radius:12px;background:var(--card);padding:16px;overflow:hidden}
.flow-grid{position:relative;z-index:2;display:grid;grid-template-columns:minmax(220px,280px) 1fr minmax(260px,360px);gap:14px;align-items:center}
.flow-col{display:flex;flex-direction:column;gap:10px}
.flow-svg{position:absolute;inset:0;width:100%;height:100%;z-index:1;pointer-events:none}
.node{border:1px solid var(--line);border-radius:9px;background:var(--bg);padding:9px 11px;display:flex;flex-direction:column;gap:4px;transition:border-color .15s,box-shadow .15s,opacity .15s}
.node.stage{cursor:pointer}
.node.stage:hover,.node.hot{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-bg)}
.node.dim{opacity:.45}
.node.active{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent-bg)}
.node.waiting{border-color:var(--warn);box-shadow:0 0 0 2px var(--warn-bg)}
.node.done{border-color:color-mix(in srgb,var(--ok) 45%,transparent)}
.node.error{border-color:var(--bad);box-shadow:0 0 0 2px var(--bad-bg)}
.node-top{display:flex;align-items:center;justify-content:space-between;gap:8px}
.node-name{font-weight:700;font-size:12.5px;display:flex;align-items:center;gap:6px}
.node-sub{font:11px ui-monospace,SFMono-Regular,monospace;color:var(--dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--dim);flex:0 0 auto}
.dot.live{background:var(--accent);animation:pulse 1.8s infinite}
.dot.ok{background:var(--ok)}
.dot.warn{background:var(--warn)}
.dot.bad{background:var(--bad)}
@keyframes pulse{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--accent) 55%,transparent)}70%{box-shadow:0 0 0 7px transparent}100%{box-shadow:0 0 0 0 transparent}}
.agent-chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:3px}
.agent-chip{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:1px 6px;font:10.5px ui-monospace,SFMono-Regular,monospace;cursor:pointer;display:inline-flex;align-items:center;gap:4px}
.agent-chip:hover{border-color:var(--accent);color:var(--accent)}
.spark{display:flex;align-items:flex-end;gap:3px;height:18px;margin-top:2px}
.spark-bar{width:8px;border-radius:2px 2px 0 0;background:var(--accent);min-height:3px}
.spark-bar.ok{background:var(--ok)}
.spark-bar.warn{background:var(--warn)}
.spark-bar.bad{background:var(--bad)}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);padding-bottom:0}
.tab{border:0;border-bottom:2px solid transparent;background:none;color:var(--dim);padding:7px 12px;font:600 12.5px system-ui,sans-serif;cursor:pointer;display:inline-flex;align-items:center;gap:6px;margin-bottom:-1px}
.tab:hover{color:var(--fg)}
.tab.on{color:var(--accent);border-bottom-color:var(--accent)}
.tab .cnt{font:600 10.5px ui-monospace,monospace;padding:0 6px;border-radius:99px;background:var(--card);border:1px solid var(--line)}
.panel-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.box{border:1px solid var(--line);border-radius:10px;background:var(--card);padding:12px 14px;display:flex;flex-direction:column;gap:8px}
.box-hdr{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.box-title{font-weight:700;font-size:13.5px}
.mono{font-family:ui-monospace,SFMono-Regular,monospace;font-size:11.5px}
.dim{color:var(--dim)}
.slices{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.slice{padding:3px 9px;border-radius:6px;border:1px solid var(--line);background:var(--bg);font:600 11px ui-monospace,monospace;display:inline-flex;align-items:center;gap:5px}
.slice.done{border-color:color-mix(in srgb,var(--ok) 45%,transparent);color:var(--ok);background:var(--ok-bg)}
.slice.cur{border-color:var(--accent);color:var(--accent);background:var(--accent-bg)}
.round-strip{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:4px}
.finding{border:1px solid var(--line);border-left:3px solid var(--line);border-radius:7px;background:var(--bg);padding:8px 10px;display:flex;flex-direction:column;gap:4px}
.finding.blocking{border-left-color:var(--bad)}
.finding.should-fix{border-left-color:var(--warn)}
.finding.minor,.finding.nit{border-left-color:var(--dim)}
.finding.dropped{opacity:.6;text-decoration:line-through}
.triage-note{font-size:11.5px;color:var(--dim);padding:4px 8px;border-radius:5px;background:var(--card)}
.dec-card{border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:7px;background:var(--bg);padding:8px 10px;display:flex;gap:8px;align-items:flex-start}
.dec-card.sup{opacity:.55;border-left-color:var(--dim)}
.ask-card{border:1px solid color-mix(in srgb,var(--warn) 40%,transparent);border-left:3px solid var(--warn);border-radius:7px;background:var(--warn-bg);padding:9px 11px;display:flex;flex-direction:column;gap:4px}
.ask-card.done{border-color:color-mix(in srgb,var(--ok) 40%,transparent);border-left-color:var(--ok);background:var(--ok-bg)}
.art-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:8px}
.art{border:1px solid var(--line);border-radius:8px;background:var(--bg);padding:8px 10px;display:flex;flex-direction:column;gap:3px}
.art.missing{opacity:.5;border-style:dashed}
pre.preview{margin:0;padding:10px 12px;border-radius:8px;border:1px solid var(--line);background:var(--bg);font:12px/1.5 ui-monospace,SFMono-Regular,monospace;white-space:pre-wrap;word-break:break-word;max-height:360px;overflow:auto}
.empty{padding:28px 16px;text-align:center;color:var(--dim);border:1px dashed var(--line);border-radius:10px}
.toast{font-size:12px;color:var(--accent)}
@media (max-width:860px){.flow-grid{grid-template-columns:1fr}.flow-svg{display:none}}
`
document.head.append(css)
document.body.innerHTML = '<div class="page"><div class="empty">Loading ticket view…</div></div>'
const page = document.querySelector('.page') as HTMLElement

const esc = (s: unknown) =>
  String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string)

let ticketId: string | null = null
let detail: TicketDetail | null = null
let loadError: string | null = null
let tab: TabKey = 'findings'
let selectedRepo = 0
let hovered: { kind: 'role' | 'stage'; id: string } | null = null
let toast = ''
let resizeObs: ResizeObserver | null = null

function parseTicketDoc(text: string): string | null {
  try {
    const v = (JSON.parse(text) as { ticket?: unknown }).ticket
    return typeof v === 'string' && v.trim() ? v.trim() : null
  } catch {
    return null
  }
}

async function refresh(): Promise<void> {
  if (!ticketId) return
  try {
    detail = (await orca.plugin.request('board.detail', { ticket: ticketId })) as TicketDetail
    loadError = null
    if (selectedRepo >= detail.repos.length) selectedRepo = 0
  } catch (e) {
    loadError = e instanceof Error ? e.message : String(e)
  }
  draw()
}

function defaultTab(d: TicketDetail): TabKey {
  if (d.asks.some((a) => a.open) || d.phase === 'ask' || d.phase === 'decide') return 'decisions'
  if (d.repos.some((r) => r.rounds.length > 0)) return 'findings'
  if (d.phase === 'plan' || d.phase === 'map' || d.phase === 'plan-review' || d.phase === 'design' || d.phase === 'ticket') return 'artifacts'
  return 'repos'
}

function buildEdges(d: TicketDetail, stages: Record<StageKey, StageState>): FlowEdge[] {
  const activeRole = activeRoleOf(d)
  const working = hasWorkingAgent(d)
  const hasRounds = d.repos.some((r) => r.rounds.length > 0)
  return [
    { role: 'orchestrator', stage: 'decisions', label: 'decisions', live: activeRole === 'orchestrator' && working, done: stages.decisions === 'done' },
    { role: 'orchestrator', stage: 'ship', label: 'ship', live: false, done: stages.ship === 'done' },
    { role: 'planner', stage: 'plan', label: 'map & spec', live: activeRole === 'planner' && working, done: stages.plan === 'done' },
    { role: 'planner', stage: 'decisions', label: 'asks', live: false, done: d.asks.length > 0 },
    { role: 'builder', stage: 'build', label: 'code & checks', live: activeRole === 'builder' && working, done: stages.build === 'done' },
    { role: 'builder', stage: 'review', label: 'snapshot', live: false, done: hasRounds },
    { role: 'reviewer', stage: 'review', label: 'verdict', live: activeRole === 'reviewer' && working, done: hasRounds && stages.review === 'done' }
  ]
}

function roleLabel(role: string): string {
  return role.charAt(0).toUpperCase() + role.slice(1)
}

function renderFlow(d: TicketDetail, stages: Record<StageKey, StageState>): string {
  const activeRole = activeRoleOf(d)
  const working = hasWorkingAgent(d)
  const blocked = hasBlockedAgent(d)
  const roles: RoleConfig[] = d.roles.length
    ? d.roles
    : ['orchestrator', 'planner', 'builder', 'reviewer'].map((r) => ({ role: r, agent: 'configured', model: 'roles.toml' }))
  const liveAgents = d.repos.flatMap((r) => (r.agents ?? []).map((a) => ({ ...a, repo: r.repo })))

  const roleHtml = roles
    .map((r) => {
      const isAct = activeRole === r.role
      const matchingAgents = liveAgents.filter((a) => a.agent === r.agent)
      const isWorking = matchingAgents.some((a) => a.state === 'working') || (isAct && working)
      const isBlocked = matchingAgents.some((a) => a.state === 'blocked' || a.state === 'waiting') || (isAct && blocked)
      const cls = isWorking ? 'active' : isBlocked ? 'waiting' : isAct ? 'active' : ''
      const dot = isWorking ? 'dot live' : isBlocked ? 'dot warn' : isAct ? 'dot ok' : 'dot'
      const chips = matchingAgents
        .filter((a) => a.terminalId)
        .slice(0, 3)
        .map(
          (a) =>
            `<button class="agent-chip" data-act="focus" data-term="${esc(a.terminalId)}" title="Focus ${esc(a.title ?? a.agent ?? 'agent')} terminal">
              <span class="dot ${a.state === 'working' ? 'live' : a.state === 'done' ? 'ok' : 'warn'}"></span>
              ${esc(a.title || a.taskTitle || a.repo)} ↗
            </button>`
        )
        .join('')
      return `<div class="node ${cls}" data-role="${esc(r.role)}">
        <div class="node-top">
          <span class="node-name"><span class="${dot}"></span>${esc(roleLabel(r.role))}</span>
          <span class="pill ${isWorking ? 'accent' : isBlocked ? 'warn' : ''}">${isWorking ? 'working' : isBlocked ? 'waiting' : isAct ? 'active' : 'idle'}</span>
        </div>
        <div class="node-sub">${esc(r.agent)} · ${esc(r.model)}${r.effort ? ` (${esc(r.effort)})` : ''}</div>
        ${chips ? `<div class="agent-chips">${chips}</div>` : ''}
      </div>`
    })
    .join('')

  const openAsks = d.asks.filter((a) => a.open).length
  const totalRounds = d.repos.reduce((sum, r) => sum + r.rounds.length, 0)
  const latestTrend = d.repos.flatMap((r) => r.rounds).slice(-8)
  const maxFind = Math.max(1, ...latestTrend.map((r) => r.blocking + r.should_fix))
  const sparkHtml = latestTrend.length
    ? `<div class="spark" title="Findings per round (recent)">${latestTrend
        .map((r) => {
          const n = r.blocking + r.should_fix
          const h = Math.max(3, Math.round((n / maxFind) * 18))
          const c = r.status === 'CLEAN' || r.status === 'DELTA_PASS' ? 'ok' : r.blocking > 0 ? 'bad' : 'warn'
          return `<div class="spark-bar ${c}" style="height:${h}px" title="r${r.n}: ${n} required (${r.status})"></div>`
        })
        .join('')}</div>`
    : ''

  const allSlices = d.repos.reduce((n, r) => n + (r.slices?.length ?? 0), 0)
  const doneSlices = d.repos.reduce((n, r) => n + Object.keys(r.sliceDone ?? {}).length, 0)
  const checksKnown = d.repos.filter((r) => r.checks)
  const checksOk = checksKnown.length > 0 && checksKnown.every((r) => r.checks?.ok)
  const planDocs = d.artifacts.filter((a) => ['ticket.md', 'map.md', 'spec.md', 'plan-review.md', 'design.md'].includes(a.name))
  const planPresent = planDocs.filter((a) => a.exists).length
  const prs = d.repos.filter((r) => r.pr).length
  const tours = d.repos.filter((r) => r.difftourPath).length

  const stageCards: { key: StageKey; name: string; pill: string; pillCls: string; sub: string; extra?: string }[] = [
    {
      key: 'plan',
      name: 'Ticket & Plan',
      pill: `${planPresent}/${planDocs.length} docs`,
      pillCls: stages.plan === 'done' ? 'ok' : stages.plan === 'active' ? 'accent' : stages.plan === 'error' ? 'bad' : '',
      sub: d.small ? 'Small ticket (design.md)' : 'Full ticket (map.md + spec.md + plan-review.md)'
    },
    {
      key: 'decisions',
      name: 'Decisions & Asks',
      pill: openAsks ? `${openAsks} open Ask` : `${d.decisions.length} decisions`,
      pillCls: openAsks ? 'warn' : d.decisions.length ? 'ok' : '',
      sub: openAsks ? 'Waiting for approved user answer in decisions.md' : 'Binding decisions recorded in decisions.md'
    },
    {
      key: 'build',
      name: 'Build & Checks',
      pill: checksKnown.length ? (checksOk ? 'checks ✓' : 'checks ✕') : allSlices ? `${doneSlices}/${allSlices} slices` : `${d.repos.length} repo`,
      pillCls: checksKnown.length ? (checksOk ? 'ok' : 'bad') : stages.build === 'active' ? 'accent' : '',
      sub: allSlices ? `${doneSlices} of ${allSlices} slices committed` : d.repos.map((r) => r.repo).join(', ')
    },
    {
      key: 'review',
      name: 'Review Loop',
      pill: totalRounds ? `${totalRounds} round${totalRounds === 1 ? '' : 's'}` : 'not started',
      pillCls: d.openFindings ? 'warn' : stages.review === 'done' ? 'ok' : stages.review === 'active' ? 'accent' : '',
      sub: d.openFindings ? `${d.openFindings} open required finding(s)` : totalRounds ? 'Zero open required findings' : 'Fresh independent reviewer',
      extra: sparkHtml
    },
    {
      key: 'ship',
      name: 'Ship & PR',
      pill: prs ? `${prs} PR open` : tours ? 'Diff Tour ready' : stages.ship === 'waiting' ? 'Ready to ship' : 'Pending',
      pillCls: prs ? 'ok' : stages.ship === 'waiting' ? 'warn' : '',
      sub: d.repos.map((r) => r.human).filter(Boolean).join(', ') || 'CLEAN receipt → review guide → PR'
    }
  ]

  const stageHtml = stageCards
    .map(
      (s) => `<div class="node stage ${stages[s.key]}" data-stage="${s.key}" data-tab="${STAGE_TO_TAB[s.key]}" title="Open ${s.name} details">
        <div class="node-top">
          <span class="node-name">${esc(s.name)}</span>
          <span class="pill ${s.pillCls}">${esc(s.pill)}</span>
        </div>
        <div class="node-sub">${esc(s.sub)}</div>
        ${s.extra ?? ''}
      </div>`
    )
    .join('')

  return `<div class="flow-box" id="flow-box">
    <svg class="flow-svg" id="flow-svg"></svg>
    <div class="flow-grid">
      <div class="flow-col">${roleHtml}</div>
      <div></div>
      <div class="flow-col">${stageHtml}</div>
    </div>
  </div>`
}

function drawFlowLines(d: TicketDetail): void {
  const box = document.getElementById('flow-box')
  const svg = document.getElementById('flow-svg')
  if (!box || !svg) return
  const br = box.getBoundingClientRect()
  if (br.width < 860) {
    svg.innerHTML = ''
    return
  }
  const stages = stagesOf(d)
  const edges = buildEdges(d, stages)
  const roleRects = new Map<string, DOMRect>()
  const stageRects = new Map<string, DOMRect>()
  box.querySelectorAll<HTMLElement>('[data-role]').forEach((el) => roleRects.set(el.dataset.role!, el.getBoundingClientRect()))
  box.querySelectorAll<HTMLElement>('[data-stage]').forEach((el) => stageRects.set(el.dataset.stage!, el.getBoundingClientRect()))

  const paths: string[] = []
  const defs = `<defs>
    <marker id="arr-dim" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L7,4 L0,7 z" fill="var(--line)"/></marker>
    <marker id="arr-ok" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L7,4 L0,7 z" fill="var(--ok)"/></marker>
    <marker id="arr-acc" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L7,4 L0,7 z" fill="var(--accent)"/></marker>
  </defs>`

  edges.forEach((e, idx) => {
    const a = roleRects.get(e.role)
    const b = stageRects.get(e.stage)
    if (!a || !b) return
    const x1 = a.right - br.left + 2
    const y1 = a.top + a.height / 2 - br.top
    const x2 = b.left - br.left - 4
    const y2 = b.top + b.height / 2 - br.top
    const dx = Math.max(40, (x2 - x1) * 0.45)
    const pathD = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`
    const match = hovered ? (hovered.kind === 'role' ? e.role === hovered.id : e.stage === hovered.id) : true
    const color = e.live ? 'var(--accent)' : e.done ? 'var(--ok)' : 'var(--line)'
    const marker = e.live ? 'url(#arr-acc)' : e.done ? 'url(#arr-ok)' : 'url(#arr-dim)'
    const dash = e.done || e.live ? '' : 'stroke-dasharray="4 4"'
    const opacity = match ? (e.live ? 1 : e.done ? 0.78 : 0.65) : 0.14
    const width = e.live ? 2.4 : match && hovered ? 2.2 : 1.5
    const id = `edge-${idx}`
    paths.push(`<path id="${id}" d="${pathD}" fill="none" stroke="${color}" stroke-width="${width}" ${dash} opacity="${opacity}" marker-end="${marker}"/>`)
    if (e.live) {
      paths.push(`<circle r="3.5" fill="var(--accent)"><animateMotion dur="1.8s" repeatCount="indefinite"><mpath href="#${id}"/></animateMotion></circle>`)
    }
  })

  svg.setAttribute('viewBox', `0 0 ${br.width} ${br.height}`)
  svg.innerHTML = defs + paths.join('')

  box.querySelectorAll<HTMLElement>('[data-role],[data-stage]').forEach((el) => {
    if (!hovered) {
      el.classList.remove('dim', 'hot')
      return
    }
    const isRole = Boolean(el.dataset.role)
    const id = el.dataset.role ?? el.dataset.stage!
    const connected =
      (hovered.kind === 'role' && isRole && id === hovered.id) ||
      (hovered.kind === 'stage' && !isRole && id === hovered.id) ||
      edges.some((e) => (hovered!.kind === 'role' ? e.role === hovered!.id && !isRole && e.stage === id : e.stage === hovered!.id && isRole && e.role === id))
    el.classList.toggle('dim', !connected)
    el.classList.toggle('hot', connected && ((hovered.kind === 'role' && isRole) || (hovered.kind === 'stage' && !isRole)))
  })
}

function sevClass(sev: string): string {
  const s = sev.toLowerCase()
  if (s === 'blocking') return 'blocking'
  if (s === 'should-fix') return 'should-fix'
  if (s === 'dropped') return 'dropped'
  return 'minor'
}

function sevPill(sev: string): string {
  const s = sev.toLowerCase()
  const cls = s === 'blocking' ? 'bad' : s === 'should-fix' ? 'warn' : s === 'dropped' ? '' : 'accent'
  return `<span class="pill ${cls}">${esc(sev)}</span>`
}

function statusPill(st: string): string {
  const cls = st === 'CLEAN' || st === 'DELTA_PASS' ? 'ok' : st === 'FINDINGS' ? 'warn' : st === 'NEEDS_DECISION' || st === 'INCOMPLETE' ? 'bad' : ''
  return `<span class="pill ${cls}">${esc(st)}</span>`
}

function renderFinding(f: Finding): string {
  const tr = f.triage
    ? `<div class="triage-note">Triage (${esc(f.triage.action)}${f.triage.severity ? ` → ${esc(f.triage.severity)}` : ''}): ${esc(f.triage.reason ?? '')}${f.triage.evidence ? ` · <span class="mono">${esc(f.triage.evidence)}</span>` : ''}</div>`
    : ''
  return `<div class="finding ${sevClass(f.severity)}">
    <div class="node-top">
      <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
        <span class="mono" style="font-weight:700">${esc(f.id)}</span>
        ${sevPill(f.severity)}
        ${f.requirement ? '<span class="pill purple">requirement</span>' : ''}
        ${f.file ? `<span class="mono dim">${esc(f.file)}</span>` : ''}
      </div>
    </div>
    <div>${esc(f.summary)}</div>
    ${tr}
  </div>`
}

function renderRound(r: Round): string {
  const findings = r.findings ?? []
  const prior = r.priorFindings ?? []
  return `<div class="box">
    <div class="box-hdr">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        <span class="box-title">Round ${r.n}</span>
        ${statusPill(r.status)}
        ${r.reviewType ? `<span class="pill">${esc(r.reviewType)}</span>` : ''}
        ${r.scope && r.scope !== 'ticket' ? `<span class="pill purple">${esc(r.scope)}</span>` : ''}
      </div>
      <div class="mono dim">Blocking ${r.blocking} · Should-fix ${r.should_fix}</div>
    </div>
    ${r.summary ? `<div>${esc(r.summary)}</div>` : ''}
    ${findings.length ? findings.map(renderFinding).join('') : '<div class="dim">No findings recorded for this round.</div>'}
    ${
      prior.length
        ? `<div class="sec-title" style="margin-top:4px">Prior findings verified</div>${prior
            .map(
              (p) =>
                `<div class="triage-note"><span class="mono" style="font-weight:700">${esc(p.id)}</span> · <b>${esc(p.disposition)}</b>${p.evidence ? ` · <span class="mono">${esc(p.evidence)}</span>` : ''}${p.reason ? ` — ${esc(p.reason)}` : ''}</div>`
            )
            .join('')}`
        : ''
    }
  </div>`
}

function renderFindingsTab(d: TicketDetail): string {
  const names = shortNames(d.repos.map((r) => r.repo))
  const repoPicker =
    d.repos.length > 1
      ? `<div class="round-strip">${d.repos
          .map((r, i) => `<button class="btn ${i === selectedRepo ? 'primary' : ''}" data-repo-tab="${i}">${esc(names[i])} (${r.rounds.length}r)</button>`)
          .join('')}</div>`
      : ''
  const repo = d.repos[selectedRepo]
  if (!repo || !repo.rounds.length) {
    return `${repoPicker}<div class="empty">No review rounds recorded yet${repo ? ` for ${esc(repo.repo)}` : ''}.</div>`
  }
  const strip = `<div class="round-strip">${repo.rounds
    .map((r) => `<span class="pill ${r.status === 'CLEAN' || r.status === 'DELTA_PASS' ? 'ok' : r.blocking ? 'bad' : 'warn'}">r${r.n} ${esc(r.status)} (${r.blocking}B/${r.should_fix}S)</span>`)
    .join('')}</div>`
  return `${repoPicker}${strip}<div style="display:flex;flex-direction:column;gap:10px">${[...repo.rounds].reverse().map(renderRound).join('')}</div>`
}

function renderRepoCard(d: TicketDetail, r: RepoState, idx: number): string {
  const slices = r.slices ?? []
  const done = r.sliceDone ?? {}
  const nextSlice = slices.find((s) => !(s in done))
  const sliceHtml = slices.length
    ? `<div class="sec-title">Slices</div><div class="slices">
        ${slices
          .map((sl) => {
            const isDone = sl in done
            const isCur = sl === nextSlice
            return `<span class="slice ${isDone ? 'done' : isCur ? 'cur' : ''}">${isDone ? '✓' : isCur ? '●' : '○'} ${esc(sl)}</span>`
          })
          .join('')}
        ${r.integrationPending != null ? `<span class="slice cur">Integration</span>` : ''}
      </div>`
    : ''
  const agents = r.agents ?? []
  const agentHtml = agents.length
    ? `<div class="sec-title">Live agents in workspace</div><div class="agent-chips">${agents
        .map(
          (a) => `<button class="agent-chip" data-act="focus" data-term="${esc(a.terminalId ?? '')}" ${a.terminalId ? '' : 'disabled'}>
            <span class="dot ${a.state === 'working' ? 'live' : a.state === 'done' ? 'ok' : 'warn'}"></span>
            ${esc(a.agent ?? 'agent')}: ${esc(a.title || a.taskTitle || a.state)} (${esc(a.state)})
          </button>`
        )
        .join('')}</div>`
    : ''
  return `<div class="box">
    <div class="box-hdr">
      <div>
        <div class="box-title">${esc(r.repo)}</div>
        <div class="mono dim">${esc(r.path)}</div>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        ${r.branch ? `<span class="pill">${esc(r.branch)}</span>` : ''}
        ${r.checks ? `<span class="pill ${r.checks.ok ? 'ok' : 'bad'}">${esc(r.checks.summary ?? (r.checks.ok ? 'checks ✓' : 'checks ✕'))}</span>` : ''}
        ${r.human ? `<span class="pill ${r.human === 'APPROVED' ? 'ok' : 'warn'}">Human: ${esc(r.human)}</span>` : ''}
      </div>
    </div>
    ${r.builder ? `<div class="mono dim">Builder: ${esc(r.builder)}</div>` : ''}
    ${sliceHtml}
    ${agentHtml}
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:2px">
      ${d.phase !== 'checkout gone' ? `<button class="btn" data-act="open" data-repo="${idx}">Open workspace</button>` : ''}
      ${r.difftourPath ? `<button class="btn" data-act="tour" data-repo="${idx}">Open Diff Tour</button>` : ''}
      ${r.pr ? `<button class="btn" data-act="pr" data-url="${esc(r.pr)}">Open PR ↗</button>` : ''}
      ${r.builder ? `<button class="btn" data-act="nudge" data-repo="${idx}">Nudge builder</button>` : ''}
    </div>
  </div>`
}

function renderDecisionsTab(d: TicketDetail): string {
  const open = d.asks.filter((a) => a.open)
  const answered = d.asks.filter((a) => !a.open)
  const asksHtml =
    d.asks.length === 0
      ? ''
      : `<div class="sec-title">Design questions (Ask)</div>
         ${open.map((a) => `<div class="ask-card"><b>Ask ${a.n} · Needs your answer</b><div>${esc(a.question)}</div></div>`).join('')}
         ${answered.map((a) => `<div class="ask-card done"><b>Ask ${a.n} · Answered</b><div>${esc(a.question)}</div><div class="dim">${esc(a.answer)}</div></div>`).join('')}`
  const decHtml = d.decisions.length
    ? `<div class="sec-title">Recorded decisions (${d.decisions.length})</div>
       ${d.decisions
         .map(
           (dec) => `<div class="dec-card ${dec.superseded ? 'sup' : ''}">
             <span class="pill ${dec.superseded ? '' : 'accent'}">${esc(dec.id)}</span>
             <div>${esc(dec.text)}</div>
           </div>`
         )
         .join('')}`
    : '<div class="empty">No decisions recorded in decisions.md yet.</div>'
  return `<div style="display:flex;flex-direction:column;gap:8px">${asksHtml}${decHtml}</div>`
}

function renderArtifactsTab(d: TicketDetail): string {
  const grid = `<div class="art-grid">${d.artifacts
    .map((a) => {
      const kb = a.bytes != null ? `${(a.bytes / 1024).toFixed(1)} KB` : 'missing'
      const warn = a.overLimit ? '<span class="pill bad">&gt;15 KB</span>' : a.unmarked ? `<span class="pill warn">${a.unmarked} unmarked</span>` : ''
      return `<div class="art ${a.exists ? '' : 'missing'}">
        <div class="node-top"><span class="mono" style="font-weight:600">${esc(a.name)}</span>${warn}</div>
        <div class="dim" style="font-size:11px">${a.exists ? kb : 'not created yet'}</div>
      </div>`
    })
    .join('')}</div>`
  const section = (title: string, content?: string) =>
    content ? `<div class="box"><div class="box-title">${esc(title)}</div><pre class="preview">${esc(content)}</pre></div>` : ''
  return `<div style="display:flex;flex-direction:column;gap:12px">
    ${grid}
    ${section('ticket.md', d.ticketText)}
    ${section('spec.md', d.specPreview)}
    ${section('design.md', d.designPreview)}
    ${section('real-run.md', d.realRunPreview)}
  </div>`
}

function draw(): void {
  if (resizeObs) {
    resizeObs.disconnect()
    resizeObs = null
  }
  if (!detail) {
    page.innerHTML = loadError
      ? `<div class="callout bad"><h3>Could not load ${esc(ticketId ?? 'ticket')}</h3><div>${esc(loadError)}</div><div><button class="btn" data-act="refresh">Retry</button></div></div>`
      : '<div class="empty">Loading ticket view…</div>'
    return
  }
  const d = detail
  const now = Date.now() / 1000
  const { who, title } = summary(d, now)
  const stages = stagesOf(d)
  const working = hasWorkingAgent(d)
  const openAsks = d.asks.filter((a) => a.open)
  const totalRounds = d.repos.reduce((n, r) => n + r.rounds.length, 0)
  const { head, steps } = splitWhy(d.why)
  const needsCallout = who === 'you' || who === 'problem'

  const calloutHtml = needsCallout
    ? `<div class="callout ${who === 'problem' ? 'bad' : ''}">
        <h3>${who === 'you' ? 'Action needed from you' : 'Needs attention'} <span class="pill ${who === 'you' ? 'warn' : 'bad'}">${esc(d.phase)}</span></h3>
        <div>${esc(title)}</div>
        ${
          openAsks.length
            ? `<ul>${openAsks.map((a) => `<li><b>Ask ${a.n}:</b> ${esc(a.question)}</li>`).join('')}</ul>`
            : steps.length
              ? `<div class="dim">${esc(head)}</div><ul>${steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ul>`
              : `<div class="dim">${esc(d.why)}</div>`
        }
      </div>`
    : ''

  const body =
    tab === 'findings'
      ? renderFindingsTab(d)
      : tab === 'repos'
        ? `<div class="panel-grid">${d.repos.map((r, i) => renderRepoCard(d, r, i)).join('')}</div>`
        : tab === 'decisions'
          ? renderDecisionsTab(d)
          : renderArtifactsTab(d)

  const prActs = d.repos
    .map((r) => (r.pr ? `<button class="btn" data-act="pr" data-url="${esc(r.pr)}">PR (${esc(r.repo)}) ↗</button>` : ''))
    .join('')
  const tourIdx = d.repos.findIndex((r) => r.difftourPath)

  page.innerHTML = `
    <div class="hdr">
      <div class="hdr-left">
        <div class="hdr-top">
          <span class="ticket-id">${esc(d.ticket)}</span>
          <span class="pill ${working ? 'accent' : who === 'you' ? 'warn' : who === 'problem' ? 'bad' : who === 'reviewers' ? 'ok' : ''}">${working ? 'Working' : esc(d.phase)}</span>
          ${d.base ? `<span class="pill">base ${esc(d.base)}</span>` : ''}
          ${d.small ? '<span class="pill">small</span>' : ''}
          <span class="dim" style="font-size:12px">Updated ${esc(ago(d.updated, now))}</span>
        </div>
        ${d.title ? `<div class="ticket-title">${esc(d.title)}</div>` : ''}
        ${toast ? `<div class="toast">${esc(toast)}</div>` : ''}
      </div>
      <div class="hdr-acts">
        ${d.phase !== 'checkout gone' ? '<button class="btn" data-act="open" data-repo="0">Workspace</button>' : ''}
        ${tourIdx >= 0 ? `<button class="btn primary" data-act="tour" data-repo="${tourIdx}">Diff Tour</button>` : ''}
        ${d.reviewHtmlPath ? '<button class="btn" data-act="review-html">review.html ↗</button>' : ''}
        ${prActs}
        <button class="btn" data-act="refresh">↻ Refresh</button>
      </div>
    </div>
    ${calloutHtml}
    <div class="sec-hdr">
      <span class="sec-title">Live Pipeline Flow</span>
      <span class="dim" style="font-size:11.5px">Hover a role or stage to trace · Click a stage card to inspect</span>
    </div>
    ${renderFlow(d, stages)}
    <div class="tabs">
      <button class="tab ${tab === 'findings' ? 'on' : ''}" data-tab="findings">Review &amp; Findings <span class="cnt">${totalRounds}</span></button>
      <button class="tab ${tab === 'repos' ? 'on' : ''}" data-tab="repos">Repos &amp; Slices <span class="cnt">${d.repos.length}</span></button>
      <button class="tab ${tab === 'decisions' ? 'on' : ''}" data-tab="decisions">Decisions &amp; Asks <span class="cnt">${d.decisions.length + openAsks.length}</span></button>
      <button class="tab ${tab === 'artifacts' ? 'on' : ''}" data-tab="artifacts">Brief &amp; Artifacts <span class="cnt">${d.artifacts.filter((a) => a.exists).length}/${d.artifacts.length}</span></button>
    </div>
    ${body}
  `

  requestAnimationFrame(() => drawFlowLines(d))
  const box = document.getElementById('flow-box')
  if (box && typeof ResizeObserver !== 'undefined') {
    resizeObs = new ResizeObserver(() => detail && drawFlowLines(detail))
    resizeObs.observe(box)
  }
}

async function act(work: () => Promise<unknown>, okMsg = ''): Promise<void> {
  try {
    await work()
    toast = okMsg
  } catch (e) {
    toast = e instanceof Error ? e.message : String(e)
  }
  draw()
}

document.addEventListener('click', (e) => {
  const el = (e.target as HTMLElement).closest('[data-act],[data-tab],[data-repo-tab]') as HTMLElement | null
  if (!el) return
  if (el.dataset.tab) {
    tab = el.dataset.tab as TabKey
    draw()
    return
  }
  if (el.dataset.repoTab) {
    selectedRepo = Number(el.dataset.repoTab)
    draw()
    return
  }
  const kind = el.dataset.act
  const repo = Number(el.dataset.repo ?? 0)
  if (!ticketId) return
  if (kind === 'refresh') void refresh()
  else if (kind === 'open') void act(() => orca.plugin.request('board.open', { ticket: ticketId, repo }))
  else if (kind === 'tour') void act(() => orca.plugin.request('board.openDifftour', { ticket: ticketId, repo }))
  else if (kind === 'review-html') void act(() => orca.plugin.request('board.openReviewHtml', { ticket: ticketId }))
  else if (kind === 'nudge') void act(() => orca.plugin.request('board.nudge', { ticket: ticketId, repo }), 'Nudge sent.')
  else if (kind === 'focus' && el.dataset.term) void act(() => orca.plugin.request('board.focusTerminal', { terminalId: el.dataset.term }))
  else if (kind === 'pr' && el.dataset.url) void orca.shell?.openExternal(el.dataset.url)
})

document.addEventListener('pointerover', (e) => {
  const node = (e.target as HTMLElement).closest<HTMLElement>('[data-role],[data-stage]')
  const next = node ? ({ kind: node.dataset.role ? 'role' : 'stage', id: node.dataset.role ?? node.dataset.stage! } as const) : null
  if (next?.kind === hovered?.kind && next?.id === hovered?.id) return
  hovered = next
  if (detail) drawFlowLines(detail)
})

document.addEventListener('pointerout', (e) => {
  if (!hovered) return
  const related = e.relatedTarget as HTMLElement | null
  if (related?.closest('[data-role],[data-stage]')) return
  hovered = null
  if (detail) drawFlowLines(detail)
})

const doc = orca.document
if (!doc) {
  page.innerHTML = '<div class="empty">Ticket View opens a <code>.ticket.json</code> file as an Orca custom editor.</div>'
} else {
  const loadFromDoc = (content: { kind: string; text?: string; bytes?: ArrayBuffer }) => {
    const text = content.kind === 'text' ? (content.text ?? '') : new TextDecoder().decode(content.bytes)
    const id = parseTicketDoc(text)
    if (!id) {
      loadError = 'This .ticket.json file does not name a ticket.'
      detail = null
      draw()
      return
    }
    const changed = id !== ticketId
    ticketId = id
    void refresh().then(() => {
      if (changed && detail) {
        tab = defaultTab(detail)
        draw()
      }
    })
  }
  void doc.get().then((d) => loadFromDoc(d.content))
  doc.onDidChange((d) => loadFromDoc(d.content))
  orca.plugin.on('changed', () => void refresh())
  orca.on('theme', () => draw())
  setInterval(() => void refresh(), 30_000)
}
