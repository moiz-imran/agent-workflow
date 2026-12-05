// Diff Tour: the reviewer's guide from `review-gate.py guide` as a tour. Overview, one stop per
// file in the guide's reading order, then a finish page. The reviewer's line comments and verdict
// are written back into the same .difftour.json, where the orchestrator reads them.
import { anchor, type Comment, mergeTour, parseDiff, type Tour, type Verdict } from './tour'

const doc = orca.document
if (!doc) throw new Error('this file runs as a custom editor')

const session = await doc.session<Tour>({
  decode: (c) => JSON.parse(c.kind === 'text' ? c.text : new TextDecoder().decode(c.bytes)),
  encode: (v) => ({ kind: 'text', text: `${JSON.stringify(v, null, 2)}\n` }),
  merge: mergeTour,
})

const css = document.createElement('style')
css.textContent = `
:root{--fg:var(--orca-foreground,#1c1917);--bg:var(--orca-background,#fff);--dim:color-mix(in srgb,var(--fg) 55%,transparent);
--line:color-mix(in srgb,var(--fg) 14%,transparent);--card:color-mix(in srgb,var(--fg) 4%,var(--bg));--accent:#2563eb;
--add:rgba(34,197,94,.16);--del:rgba(239,68,68,.16);--warn:#b45309;--warnbg:rgba(245,158,11,.14);--ok:#15803d}
html.dark{--accent:#60a5fa;--warn:#fbbf24;--ok:#4ade80}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:13px/1.5 system-ui,sans-serif}
.app{display:grid;grid-template-columns:240px minmax(0,1fr);height:100vh}
nav{border-right:1px solid var(--line);overflow:auto;padding:8px 0}
nav button{display:flex;gap:8px;width:100%;text-align:left;border:0;background:none;color:inherit;padding:4px 12px;cursor:pointer;font:inherit}
nav button:hover{background:var(--card)}nav button.on{background:var(--card);box-shadow:inset 3px 0 var(--accent)}
nav .n{font:600 11px ui-monospace,monospace;color:var(--dim);min-width:18px}nav .p{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
nav .c{margin-left:auto;font-size:11px;color:var(--accent)}nav .sep{padding:10px 12px 2px;font-size:11px;color:var(--dim);text-transform:uppercase}
main{overflow:auto;padding:16px 20px 60px}h1{font-size:18px;margin:0 0 4px}h2{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--dim);margin:18px 0 6px}
.path{font:600 14px ui-monospace,monospace;word-break:break-all}.dim{color:var(--dim)}
.pill{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:1px 9px;font-size:12px;margin:0 4px 4px 0}
.note{padding:6px 10px;border-left:3px solid var(--accent);background:var(--card);margin:6px 0}.note.warn{border-color:var(--warn);background:var(--warnbg)}
.note.ok{border-color:var(--ok)}.badge{font:600 11px ui-monospace,monospace;color:var(--accent);margin-right:6px}
table{border-collapse:collapse;width:100%;font:12px/1.45 ui-monospace,monospace;margin-top:10px;border:1px solid var(--line)}
td{padding:0 8px;white-space:pre-wrap;word-break:break-all;vertical-align:top}td.ln{width:1%;color:var(--dim);text-align:right;user-select:none;white-space:nowrap}
tr.code{cursor:pointer}tr.code:hover td.ln{color:var(--accent)}tr.add td{background:var(--add)}tr.del td{background:var(--del)}
tr.hunk td{color:var(--dim);background:var(--card)}tr.flag td.ln{box-shadow:inset 3px 0 var(--warn)}
tr.cm td{white-space:normal;font:13px/1.5 system-ui,sans-serif;padding:6px 10px;background:var(--card)}
textarea{width:100%;min-height:60px;font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:6px}
button.b{font:inherit;font-size:12px;border:1px solid var(--line);background:var(--card);color:inherit;border-radius:6px;padding:3px 10px;cursor:pointer;margin:4px 4px 0 0}
button.b.primary{background:var(--accent);border-color:var(--accent);color:#fff}button.b.on{outline:2px solid var(--accent)}
.bar{display:flex;gap:6px;align-items:center;margin-top:18px}.bar .sp{flex:1}
@media (max-width:700px){.app{grid-template-columns:1fr}nav{display:none}}`
document.head.append(css)
document.body.innerHTML = '<div class="app"><nav></nav><main></main></div>'
const nav = document.querySelector('nav') as HTMLElement
const main = document.querySelector('main') as HTMLElement

const esc = (s: unknown) =>
  String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string)

let t = session.value
let view = -1 // -1 overview, 0..n-1 a stop, n the finish page
let draft: { path: string; line: number | null; side: 'new' | 'old' } | null = null

const comments = () => t.comments ?? []
function save(next: Partial<Tour>) {
  t = { ...t, ...next }
  session.change(t)
  draw()
}
function go(v: number) {
  view = Math.max(-1, Math.min(t.files.length, v))
  draft = null
  draw()
  main.scrollTop = 0
}

function drawNav() {
  const item = (v: number, n: string, label: string, count = 0) =>
    `<button data-go="${v}" class="${v === view ? 'on' : ''}"><span class="n">${n}</span><span class="p">${esc(label)}</span>${
      count ? `<span class="c">${count}</span>` : ''
    }</button>`
  let html = item(-1, '◆', 'Overview')
  let k = 0
  let sep = false
  t.files.forEach((f, i) => {
    if (f.skim && !sep) {
      sep = true
      html += '<div class="sep">Skim</div>'
    }
    html += item(i, f.skim ? '·' : String(++k), f.path.split('/').pop() ?? f.path, comments().filter((c) => c.path === f.path).length)
  })
  nav.innerHTML = html + item(t.files.length, '✓', 'Finish', comments().length)
}

function drawOverview() {
  const used = new Set(t.files.flatMap((f) => f.decisions ?? []))
  main.innerHTML = `<h1>${esc(t.ticket)} review</h1><div>${esc(t.summary)}</div>
  <div style="margin-top:8px"><span class="pill">base ${esc(t.base)}</span>${(t.checks ?? [])
    .map((c) => `<span class="pill">${esc(c.cmd)}: <b>${esc(c.result)}</b></span>`).join('')}</div>
  ${(t.follow_ups ?? []).map((x) => `<div class="note warn">Follow-up: ${esc(x)}</div>`).join('')}
  <h2>Decisions</h2>${Object.entries(t.decisions).map(([k, v]) => `<div class="note"><span class="badge">${esc(k)}</span>${
    used.has(k) ? '' : '<b style="color:var(--warn)">not in any file note</b> '}${esc(v)}</div>`).join('') || '<div class="dim">None</div>'}
  <h2>Where review pushed back</h2>${(t.pushback ?? []).map((p) => `<div class="note ${p.fixed ? 'ok' : 'warn'}">${
    p.fixed ? 'Fixed' : 'Open'}, <a href="#" data-go="${t.files.findIndex((f) => f.path === p.path)}">${esc(p.path)}:${p.line}</a>: ${esc(p.what)}</div>`).join('') || '<div class="dim">None</div>'}
  <div class="bar"><span class="sp"></span><button class="b primary" data-go="0">Start tour →</button></div>`
}

function commentBox(c?: Comment) {
  return `<textarea data-edit="${c ? esc(c.id) : ''}" placeholder="Comment for the builder">${esc(c?.text)}</textarea>
  <button class="b primary" data-act="save">Save</button><button class="b" data-act="cancel">Cancel</button>${
    c ? '<button class="b" data-act="delete">Delete</button>' : ''}`
}
function commentRow(c: Comment, editing: boolean) {
  return `<tr class="cm"><td colspan="3" data-id="${esc(c.id)}">${editing ? commentBox(c) : `${esc(c.text)} <a href="#" data-act="edit">edit</a>`}</td></tr>`
}

let editing: string | null = null
function drawStop(i: number) {
  const f = t.files[i]
  const mine = comments().filter((c) => c.path === f.path)
  const flags = (t.pushback ?? []).filter((p) => p.path === f.path)
  const at = (line: number | null, side: string) =>
    mine.filter((c) => c.line === line && c.side === side).map((c) => commentRow(c, editing === c.id)).join('')
  const isDraft = (line: number | null, side: string) => draft && draft.path === f.path && draft.line === line && draft.side === side
  const rows = parseDiff(f.diff).map((r) => {
    if (r.kind === 'hunk') return `<tr class="hunk"><td class="ln"></td><td class="ln"></td><td>${esc(r.text)}</td></tr>`
    const a = anchor(r)!
    const flag = flags.some((p) => r.new === p.line)
    const sign = r.kind === 'add' ? '+' : r.kind === 'del' ? '-' : ' '
    return `<tr class="code ${r.kind}${flag ? ' flag' : ''}" data-line="${a.line}" data-side="${a.side}"><td class="ln">${r.old ?? ''}</td><td class="ln">${
      r.new ?? ''}</td><td>${sign}${esc(r.text)}</td></tr>${at(a.line, a.side)}${
      isDraft(a.line, a.side) ? `<tr class="cm"><td colspan="3">${commentBox()}</td></tr>` : ''}`
  }).join('')
  const stop = f.skim ? 'Skim' : `Stop ${t.files.filter((x, j) => j <= i && !x.skim).length} of ${t.files.filter((x) => !x.skim).length}`
  main.innerHTML = `<div class="dim">${stop}</div><div class="path">${esc(f.path)}</div>
  ${f.why ? `<div style="margin-top:6px">${esc(f.why)}</div>` : ''}
  ${f.decisions?.length ? `<details class="note"><summary>Decisions ${f.decisions.map((k) => `<span class="badge">${esc(k)}</span>`).join('')}</summary>${
    f.decisions.map((k) => `<div style="margin-top:6px"><span class="badge">${esc(k)}</span>${esc(t.decisions[k] ?? 'Not in decisions.md')}</div>`).join('')}</details>` : ''}
  ${flags.map((p) => `<div class="note ${p.fixed ? 'ok' : 'warn'}">${p.fixed ? 'Fixed' : 'Open'}, line ${p.line}: ${esc(p.what)}</div>`).join('')}
  <table>${rows || '<tr><td class="dim">No text diff (binary or rename).</td></tr>'}
  ${at(null, 'new')}${isDraft(null, 'new') ? `<tr class="cm"><td colspan="3">${commentBox()}</td></tr>` : ''}</table>
  <div class="bar"><button class="b" data-file>Comment on file</button><span class="sp"></span>
  <button class="b" data-go="${i - 1}">← Back</button><button class="b primary" data-go="${i + 1}">Next →</button></div>
  <div class="dim" style="margin-top:6px">Click a line to comment. ←/→ or j/k move between stops.</div>`
  main.querySelector('textarea')?.focus()
}

function drawFinish() {
  const list = comments()
  const v = t.verdict ?? null
  main.innerHTML = `<h1>Finish</h1>
  <h2>Your comments (${list.length})</h2>${list.map((c) => `<div class="note"><a href="#" data-go="${
    t.files.findIndex((f) => f.path === c.path)}">${esc(c.path)}${c.line === null ? '' : `:${c.line}${c.side === 'old' ? ' (old)' : ''}`}</a> ${esc(c.text)}</div>`).join('') || '<div class="dim">None</div>'}
  <h2>Verdict</h2>
  <button class="b ${v === 'ship' ? 'on' : ''}" data-verdict="ship">Ready to ship</button>
  <button class="b ${v === 'changes' ? 'on' : ''}" data-verdict="changes">Needs changes</button>
  <div class="dim" style="margin-top:8px">Saved in this file. Tell the orchestrator you are done; it reads the comments and the verdict from here.</div>`
}

function draw() {
  drawNav()
  if (view < 0) drawOverview()
  else if (view >= t.files.length) drawFinish()
  else drawStop(view)
}

document.addEventListener('click', (e) => {
  const el = e.target as HTMLElement
  const goEl = el.closest('[data-go]') as HTMLElement | null
  if (goEl) {
    e.preventDefault()
    const v = Number(goEl.dataset.go)
    if (v >= -1) go(v)
    return
  }
  const verdict = el.closest('[data-verdict]') as HTMLElement | null
  if (verdict) return save({ verdict: (verdict.dataset.verdict === t.verdict ? null : verdict.dataset.verdict) as Verdict })
  const f = t.files[view]
  if (el.closest('[data-file]') && f) {
    draft = { path: f.path, line: null, side: 'new' }
    editing = null
    return draw()
  }
  const act = el.closest('[data-act]') as HTMLElement | null
  if (act) {
    e.preventDefault()
    const box = act.parentElement?.querySelector('textarea') as HTMLTextAreaElement | null
    const id = act.closest('[data-id]')?.getAttribute('data-id') ?? box?.dataset.edit ?? ''
    const kind = act.dataset.act
    if (kind === 'edit') editing = id
    else if (kind === 'delete') {
      editing = null
      return save({ comments: comments().filter((c) => c.id !== id) })
    } else if (kind === 'save' && box) {
      const text = box.value.trim()
      const wasEditing = editing
      editing = null
      if (wasEditing) return save({ comments: comments().map((c) => (c.id === wasEditing ? { ...c, text } : c)).filter((c) => c.text) })
      if (draft && text) {
        const c: Comment = { id: `c${Date.now().toString(36)}`, ...draft, text }
        draft = null
        return save({ comments: [...comments(), c] })
      }
      draft = null
    } else {
      editing = null
      draft = null
    }
    return draw()
  }
  const row = el.closest('tr.code') as HTMLElement | null
  if (row && f && !session.readOnly) {
    draft = { path: f.path, line: Number(row.dataset.line), side: row.dataset.side as 'new' | 'old' }
    editing = null
    draw()
  }
})

document.addEventListener('keydown', (e) => {
  if ((e.target as HTMLElement).closest('textarea')) {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) (main.querySelector('[data-act="save"]') as HTMLElement | null)?.click()
    if (e.key === 'Escape') (main.querySelector('[data-act="cancel"]') as HTMLElement | null)?.click()
    return
  }
  if (e.key === 'ArrowRight' || e.key === 'j') go(view + 1)
  else if (e.key === 'ArrowLeft' || e.key === 'k') go(view - 1)
})

session.onReplace((v) => {
  t = v
  draw()
})
draw()
