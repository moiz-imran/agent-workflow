import { assert, test } from 'orca/testing'
import { mergeTour, parseDiff, type Tour } from './tour'

const DIFF = `diff --git a/x.py b/x.py
--- a/x.py
+++ b/x.py
@@ -3,3 +3,3 @@ def f():
 a = 1
-b = 2
+b = 3
 c = 4
\\ No newline at end of file
`

test('numbers rows from the hunk header', () => {
  const rows = parseDiff(DIFF)
  assert.deepEqual(
    rows.map((r) => [r.kind, r.old, r.new]),
    [['hunk', null, null], ['ctx', 3, 3], ['del', 4, null], ['add', null, 4], ['ctx', 5, 5]],
  )
})

const t = (comments: Tour['comments'], summary = 's', verdict: Tour['verdict'] = null): Tour => ({
  ticket: 'T-1', summary, base: 'main', decisions: {}, files: [], comments, verdict,
})
const c = (id: string, text: string) => ({ id, path: 'x.py', line: 4, side: 'new' as const, text })

test('keeps my comment edits over a re-rendered guide', () => {
  const base = t([c('a', 'one'), c('b', 'two')])
  const mine = t([c('a', 'one!'), c('n', 'new')], 's', 'changes') // edited a, deleted b, added n
  const outside = t([c('a', 'one'), c('b', 'two')], 'fresh summary')
  const got = mergeTour(base, outside, mine)
  assert.equal(got.summary, 'fresh summary')
  assert.deepEqual(got.comments?.map((x) => [x.id, x.text]), [['a', 'one!'], ['n', 'new']])
  assert.equal(got.verdict, 'changes')
})
