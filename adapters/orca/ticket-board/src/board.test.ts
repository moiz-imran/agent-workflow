import { assert, test } from 'orca/testing'
import { ordered, shortNames, splitWhy, statusOf, summary, type Ticket } from './board'

const t = (ticket: string, verdict: Ticket['verdict'], updated: number, n = 1): Ticket => ({
  ticket, verdict, phase: 'p', why: '', updated, repos: [{ repo: 'r', rounds: [{ n, status: 'CLEAN', blocking: 0, should_fix: 0 }], path: "/w", human: null }]
})

const H = 3600
const at = (ticket: string, verdict: Ticket['verdict'], phase: string, updated: number, why = ''): Ticket => ({ ...t(ticket, verdict, updated), phase, why })

test('each phase says who moves next, in plain words', () => {
  const now = 100 * H
  const quiet = at('A', 'STOP', 'not-ready', now - 20 * H, "content-management-service's builder hasn't finished: rerun checks.py")
  assert.deepEqual(summary(quiet, now), { who: 'problem', title: 'The builder on content-management-service has been quiet for 20h. It may have stopped: ask the orchestrator to check it.' })
  assert.equal(summary({ ...quiet, updated: now - H }, now).who, 'agents')
  assert.equal(summary(at('B', 'DONE', 'human review', now), now).who, 'reviewers')
  assert.equal(summary(at('C', 'NEXT', 'review r12', now, 'svc is saved and ready'), now).title, 'Review round 12 on svc is next.')
  assert.equal(summary(at('D', 'ERROR', 'checkout gone', now), now).who, 'problem')
})

test('your moves first, then problems, agent work and open PRs', () => {
  const now = 100 * H
  const list = [at('A', 'NEXT', 'build', now - 1), at('B', 'STOP', 'not-ready', now - 9 * H), at('C', 'DONE', 'human review', now - 50 * H), at('D', 'NEXT', 'repair', now), at('E', 'STOP', 'recurring', now - 60 * H)]
  assert.deepEqual(ordered(list, now).map((x) => x.ticket), ['E', 'B', 'D', 'A', 'C'])
})

test('status bar counts what waits on you first', () => {
  const now = 100 * H
  assert.equal(statusOf([]).text, 'No tickets')
  assert.deepEqual(statusOf([at('A', 'NEXT', 'build', now)], now).text, '1 in progress')
  assert.deepEqual(statusOf([at('A', 'STOP', 'not-ready', now - 9 * H), at('B', 'NEXT', 'build', now)], now).text, '1 stuck')
  const s = statusOf([at('A', 'STOP', 'recurring', now - 9 * H), at('B', 'DONE', 'human review', now)], now)
  assert.deepEqual([s.text, s.tone], ['1 need you', 'accent'])
  assert.equal(statusOf([at('B', 'DONE', 'human review', now)], now).text, '1 in PR review')
  assert.ok(statusOf([at('B', 'DONE', 'human review', now)], now).tooltip.startsWith('B: PR is open'))
})

test('reasons split into steps and repo names lose their shared prefix', () => {
  assert.deepEqual(splitWhy("fe's builder hasn't finished: rerun checks.py; run round.py save"),
    { head: "fe's builder hasn't finished", steps: ['rerun checks.py', 'run round.py save'] })
  assert.deepEqual(splitWhy('map.md is missing'), { head: 'map.md is missing', steps: [] })
  assert.deepEqual(shortNames(['content-management-frontend', 'content-management-service']), ['frontend', 'service'])
  assert.deepEqual(shortNames(['content-management-service']), ['content-management-service'])
  assert.deepEqual(shortNames(['api-a', 'api-ab']), ['a', 'ab'])
})
