// Draws the panel with tickets in every state, so a layout Orca would refuse fails here, not in Orca.
import { assert, mockHost, mount, test } from 'orca/testing'
import type { Ticket } from './board'
import * as Panel from './panel'

const H = 3600
const now = Date.now() / 1000
const repo = (repo: string, extra = {}) => ({ repo, path: `/w/${repo}`, builder: 'dispatch:ctx_1', human: null,
  rounds: [{ n: 1, status: 'FINDINGS', blocking: 1, should_fix: 0 }, { n: 2, status: 'CLEAN', blocking: 0, should_fix: 0 }], ...extra })
const tickets: Ticket[] = [
  { ticket: 'A-1', verdict: 'DONE', phase: 'human review', why: 'pushed', updated: now, repos: [repo('svc', { pr: 'https://github.com/o/r/pull/1' })] },
  { ticket: 'A-2', verdict: 'STOP', phase: 'not-ready', why: "fe-app's builder hasn't finished", updated: now - 9 * H, repos: [repo('fe-app'), repo('fe-lib')] },
  { ticket: 'A-3', verdict: 'ERROR', phase: 'checkout gone', why: 'gone', updated: now, repos: [repo('svc')] },
]

test('every ticket state draws without a refusal, and the buttons reach the worker', async () => {
  const sent: unknown[] = []
  const host = mockHost({ requests: { 'board.read': tickets, 'board.nudge': (i: unknown) => (sent.push(i), null), 'board.open': null } })
  const p = await mount(Panel, { host })
  try {
    assert.deepEqual([p.errors, p.warnings, p.refusals], [[], [], []])
    await p.press({ text: 'Nudge app builder' })
    assert.deepEqual(sent, [{ ticket: 'A-2', repo: 0 }])
    assert.ok(p.find({ text: 'Nudge sent.' }))
    await p.press(p.findAll({ label: 'Show agent details' })[0])
    assert.ok(p.find({ text: /^human review: pushed/ }))
    await p.press({ type: 'Link', text: 'A-1' })
    assert.deepEqual([p.errors, p.refusals], [[], []])
  } finally {
    await p.unmount()
  }
})
