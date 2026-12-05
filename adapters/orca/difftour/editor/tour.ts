// The .difftour.json contract and its pure helpers. review-gate.py `guide` writes the file; the
// editor reads it and writes back only `comments` and `verdict`.

export type Comment = { id: string; path: string; line: number | null; side: 'new' | 'old'; text: string }
export type Verdict = 'ship' | 'changes' | null
export type TourFile = { path: string; why?: string; decisions?: string[]; diff: string; skim?: boolean }
export type Tour = {
  ticket: string
  summary: string
  base: string
  checks?: { cmd: string; result: string }[]
  follow_ups?: string[]
  decisions: Record<string, string>
  pushback?: { path: string; line: number; what: string; fixed?: boolean }[]
  files: TourFile[]
  comments?: Comment[]
  verdict?: Verdict
}

export type Row = { kind: 'hunk' | 'add' | 'del' | 'ctx'; old: number | null; new: number | null; text: string }

/** One file's unified diff as rows with old/new line numbers; header lines are dropped. */
export function parseDiff(diff: string): Row[] {
  const rows: Row[] = []
  let o = 0
  let n = 0
  let inHunk = false
  for (const line of diff.split('\n')) {
    const h = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)/.exec(line)
    if (h) {
      o = Number(h[1])
      n = Number(h[2])
      inHunk = true
      rows.push({ kind: 'hunk', old: null, new: null, text: line })
    } else if (!inHunk || line.startsWith('\\')) {
      continue // file header, or "\ No newline at end of file"
    } else if (line.startsWith('+')) {
      rows.push({ kind: 'add', old: null, new: n++, text: line.slice(1) })
    } else if (line.startsWith('-')) {
      rows.push({ kind: 'del', old: o++, new: null, text: line.slice(1) })
    } else if (line.startsWith(' ')) {
      rows.push({ kind: 'ctx', old: o++, new: n++, text: line.slice(1) })
    } else if (line.startsWith('diff --git')) {
      inHunk = false
    }
  }
  return rows
}

/** The comment's anchor on a row: new-side line, or old-side for a deleted line. */
export function anchor(r: Row): { line: number; side: 'new' | 'old' } | null {
  if (r.new !== null) return { line: r.new, side: 'new' }
  if (r.old !== null) return { line: r.old, side: 'old' }
  return null
}

function byId(list: Comment[] | undefined): Map<string, Comment> {
  return new Map((list ?? []).map((c) => [c.id, c]))
}

/**
 * Merges by comment id when the file changes on disk under unsaved edits (a re-run of `guide`):
 * the guide content comes from disk; my adds, edits and deletes since `base` are replayed on top.
 */
export function mergeTour(base: Tour, outside: Tour, mine: Tour): Tour {
  const b = byId(base.comments)
  const m = byId(mine.comments)
  const out = byId(outside.comments)
  for (const [id, c] of m) if (b.get(id)?.text !== c.text) out.set(id, c)
  for (const id of b.keys()) if (!m.has(id)) out.delete(id)
  const verdict = mine.verdict !== base.verdict ? mine.verdict : outside.verdict
  return { ...outside, comments: [...out.values()], verdict: verdict ?? null }
}
