import { assert, test } from 'orca/testing'
import {
  activeRoleOf,
  ago,
  openFindingsOf,
  ordered,
  parseDecisions,
  parseLedgerRounds,
  shortNames,
  splitWhy,
  stagesOf,
  statusOf,
  summary,
  type Ticket
} from './board'

const H = 3600
const baseTicket = (ticket: string, verdict: Ticket['verdict'], phase: string, updated: number, extra: Partial<Ticket> = {}): Ticket => ({
  ticket,
  verdict,
  phase,
  why: '',
  updated,
  repos: [{ repo: 'r', rounds: [{ n: 1, status: 'CLEAN', blocking: 0, should_fix: 0 }], path: '/w', human: null }],
  ...extra
})

test('every pipeline phase maps to who moves next in plain words', () => {
  const now = 100 * H
  const quiet = baseTicket('A', 'STOP', 'not-ready', now - 20 * H, {
    why: "content-management-service's builder hasn't finished: rerun checks.py"
  })
  assert.equal(summary(quiet, now).who, 'problem')
  assert.ok(summary(quiet, now).title.includes('20h'))
  // Live working agent overrides quiet-hours warning
  const working: Ticket = {
    ...quiet,
    repos: [{ ...quiet.repos[0], agents: [{ terminalId: 't1', title: 'b', agent: 'claude', state: 'working', stateStartedAt: now * 1000 }] }]
  }
  assert.equal(summary(working, now).who, 'agents')
  assert.equal(summary(baseTicket('B', 'DONE', 'human review', now), now).who, 'reviewers')
  assert.equal(summary(baseTicket('C', 'NEXT', 'review r12', now, { why: 'svc is saved and ready' }), now).title, 'Review round 12 on svc is ready.')
  assert.equal(summary(baseTicket('D', 'ERROR', 'checkout gone', now), now).who, 'problem')
  assert.equal(summary(baseTicket('E', 'STOP', 'ask', now, { openAsks: 2 }), now).who, 'you')
  assert.ok(summary(baseTicket('E', 'STOP', 'ask', now, { openAsks: 2 }), now).title.includes('2 open'))
  assert.equal(summary(baseTicket('F', 'STOP', 'decide', now), now).who, 'you')
  assert.equal(summary(baseTicket('G', 'DONE', 'accept', now), now).who, 'you')
  assert.equal(summary(baseTicket('H', 'STOP', 'slice-done s1', now, { why: 'svc slice s1 is CLEAN' }), now).who, 'agents')
  assert.equal(summary(baseTicket('I', 'NEXT', 'build s2', now, { why: 'no builder' }), now).who, 'agents')
})

test('stagesOf and activeRoleOf reflect pipeline progression', () => {
  const now = 100 * H
  assert.equal(stagesOf(baseTicket('A', 'STOP', 'ask', now, { openAsks: 1 })).decisions, 'waiting')
  assert.equal(stagesOf(baseTicket('B', 'NEXT', 'review r2', now)).review, 'active')
  assert.equal(stagesOf(baseTicket('C', 'DONE', 'human review', now)).ship, 'done')
  assert.equal(stagesOf(baseTicket('D', 'ERROR', 'checkout gone', now)).plan, 'error')
  assert.equal(activeRoleOf(baseTicket('P', 'NEXT', 'plan', now)), 'planner')
  assert.equal(activeRoleOf(baseTicket('B', 'NEXT', 'build s1', now)), 'builder')
  assert.equal(activeRoleOf(baseTicket('R', 'NEXT', 'review r3', now)), 'reviewer')
  assert.equal(activeRoleOf(baseTicket('O', 'STOP', 'ask', now)), 'orchestrator')
})

test('your moves first, then problems, agent work and open PRs; dismissed hidden from status bar', () => {
  const now = 100 * H
  const list = [
    baseTicket('A', 'NEXT', 'build', now - 1),
    baseTicket('B', 'STOP', 'not-ready', now - 9 * H),
    baseTicket('C', 'DONE', 'human review', now - 50 * H),
    baseTicket('D', 'NEXT', 'repair', now),
    baseTicket('E', 'STOP', 'recurring', now - 60 * H)
  ]
  assert.deepEqual(
    ordered(list, now).map((x) => x.ticket),
    ['E', 'B', 'D', 'A', 'C']
  )
  assert.equal(statusOf([]).text, 'No tickets')
  assert.equal(statusOf([baseTicket('X', 'ERROR', 'checkout gone', now, { dismissed: true })], now).text, 'No tickets')
  assert.equal(statusOf([baseTicket('A', 'NEXT', 'build', now)], now).text, '1 active')
  const needYou = statusOf([baseTicket('E', 'STOP', 'ask', now, { openAsks: 1 }), baseTicket('C', 'DONE', 'human review', now)], now)
  assert.deepEqual([needYou.text, needYou.tone], ['1 need you', 'accent'])
})

test('decisions.md and review ledger parsers extract D-entries, approved Asks, findings and triage', () => {
  const dec = parseDecisions([
    '- Ask 1: keep separate. Approved by user 2026-12-21',
    '- Ask 2: still unapproved',
    '- **D1**: Use single-pass planner.',
    '- D2: Old approach (SUPERSEDED)'
  ].join('\n'))
  assert.deepEqual(Object.keys(dec.answeredAsks), ['1'])
  assert.equal(dec.decisions.length, 2)
  assert.equal(dec.decisions[0].id, 'D1')
  assert.equal(dec.decisions[1].superseded, true)

  const ledger = parseLedgerRounds([
    '## Round 1, 2026-12-21 10:00: full',
    'Snapshot: abcdef123456',
    'Status: FINDINGS',
    'Summary: One blocking bug',
    '- **F1 Blocking** (src/app.py:42) Missing null check',
    '- triage: F1 downgrade (blocking -> minor): unreachable in production (src/app.py:10)'
  ].join('\n'))
  assert.equal(ledger[1].reviewType, 'full')
  assert.equal(ledger[1].findings.length, 1)
  assert.equal(ledger[1].findings[0].triage?.action, 'downgrade')
  assert.equal(ledger[1].findings[0].triage?.severity, 'minor')
})

test('openFindingsOf, splitWhy, shortNames and ago format cleanly', () => {
  assert.equal(
    openFindingsOf([
      { repo: 'a', path: '/a', human: null, rounds: [{ n: 1, status: 'FINDINGS', blocking: 1, should_fix: 2 }] },
      { repo: 'b', path: '/b', human: null, rounds: [{ n: 1, status: 'CLEAN', blocking: 0, should_fix: 0 }] }
    ]),
    3
  )
  assert.deepEqual(splitWhy("fe's builder hasn't finished: rerun checks.py; run round.py save"), {
    head: "fe's builder hasn't finished",
    steps: ['rerun checks.py', 'run round.py save']
  })
  assert.deepEqual(shortNames(['content-management-frontend', 'content-management-service']), ['frontend', 'service'])
  assert.equal(ago(1000, 1020), 'just now')
  assert.equal(ago(1000, 1300), '5m ago')
  assert.equal(ago(1000, 8200), '2h ago')
})
