// One flat row per open ticket. Read-only by design: gates are answered in chat or with gate-resolve, so decisions.md stays the record.
import { atom, Button, EmptyState, host, IconButton, Link, plugin, read, RelativeTime, Row, Separator, set, Stack, Text, type PanelContext } from 'orca'
import { shortNames, summary, type Ticket } from './board'

const REFRESH_MS = 60000
const tickets = atom<Ticket[] | null>(null)
const failure = atom<string | null>(null)
const opened = atom<string | null>(null) // the ticket whose agent details are showing
const note = atom<{ ticket: string; text: string } | null>(null) // the result of the last button press

async function act(name: 'board.open' | 'board.nudge', ticket: string, repo: number, done: string): Promise<void> {
  try {
    await plugin.request(name, { ticket, repo })
    set(note, done ? { ticket, text: done } : null)
  } catch (error) {
    set(note, { ticket, text: error instanceof Error ? error.message : String(error) })
  }
}

async function refresh(): Promise<void> {
  try {
    set(tickets, (await plugin.request('board.read')) as Ticket[])
    set(failure, null)
  } catch (error) {
    set(failure, error instanceof Error ? error.message : String(error))
  }
}

export function setup(ctx: PanelContext): void {
  const timer = setInterval(() => void refresh(), REFRESH_MS)
  ctx.subscriptions.push({ dispose: () => clearInterval(timer) })
  void refresh()
}

// Styled like Orca's own sidebar lists (sessions, agents): flat rows, a medium title, one plain line, a small
// grey meta line and hairline separators. Colour goes only on the line that needs you or shows a problem.
const TONE = { you: 'accent', problem: 'warning', agents: undefined, reviewers: undefined } as const
const HUMAN: Record<string, string> = { APPROVED: 'approved', CHANGES_REQUESTED: 'changes requested' }

/** One grey line per repo: "service · round 11 clean · findings 2 → 1 → 0 · approved". */
function repoLine(name: string, repo: Ticket['repos'][number]): string {
  const last = repo.rounds[repo.rounds.length - 1]
  const trend = repo.rounds.slice(-3).map((r) => r.blocking + r.should_fix).join(' → ')
  return [name, last && `round ${last.n} ${last.status.toLowerCase().replace(/_/g, ' ')}`, trend && `findings ${trend}`,
    repo.human && (HUMAN[repo.human] ?? repo.human.toLowerCase())].filter(Boolean).join(' · ')
}

function TicketRow(props: { t: Ticket }) {
  const t = props.t
  const full = t.repos.map((r) => r.repo)
  const names = shortNames(full)
  const shorten = (text: string) => full.reduce((out, r, i) => out.split(r).join(names[i]), text)
  const { who, title } = summary(t)
  const open = read(opened) === t.ticket
  const last = read(note)
  const said = last?.ticket === t.ticket ? last.text : ''
  return (
    <Stack gap="xs">
      <Row justify="between" align="center">
        {/* Link takes only plain text. ponytail: opens the first repo's workspace; a cross-repo ticket's others are a sidebar click away */}
        <Link onPress={() => act('board.open', t.ticket, 0, '')}>{t.ticket}</Link>
        <Row gap="xs" align="center">
          <Text size="xs" muted><RelativeTime at={t.updated * 1000} /></Text>
          <IconButton icon={open ? 'collapse' : 'info'} label={open ? 'Hide agent details' : 'Show agent details'} variant="ghost" size="xs"
            onPress={() => set(opened, open ? null : t.ticket)} />
        </Row>
      </Row>
      <Text size="xs" tone={TONE[who]} muted={who === 'agents'}>{shorten(title)}</Text>
      {t.repos.map((r, i) => <Text size="xs" muted truncate>{repoLine(names[i], r)}</Text>)}
      {/* the orchestrator's own wording, for when you need to nudge it */}
      {open ? <Text size="xs" muted>{`${t.phase}: ${shorten(t.why)}`}</Text> : null}
      {t.phase === 'not-ready' && who === 'problem' ? (
        <Row gap="xs" wrap>
          {t.repos.map((r, i) => r.builder ? (
            <Button size="xs" variant="outline" icon="agent" onPress={() => act('board.nudge', t.ticket, i, 'Nudge sent.')}>
              {t.repos.length > 1 ? `Nudge ${names[i]} builder` : 'Nudge builder'}
            </Button>
          ) : null)}
        </Row>
      ) : null}
      {said ? <Text size="xs" muted>{said}</Text> : null}
      {t.repos.some((r) => r.pr) ? (
        <Row gap="xs" wrap>
          {t.repos.map((r, i) => r.pr ? (
            <Button size="xs" variant="outline" icon="open-external" onPress={() => host.call('shell.openExternal', { url: r.pr! })}>
              {t.repos.length > 1 ? `Open ${names[i]} PR` : 'Open PR'}
            </Button>
          ) : null)}
        </Row>
      ) : null}
    </Stack>
  )
}

export default function Panel() {
  const list = read(tickets)
  const error = read(failure)
  const waiting = (list ?? []).filter((t) => summary(t).who === 'you').length
  return (
    <Stack gap="md">
      <Row justify="between" align="center">
        <Text size="sm" muted>{list === null ? 'Reading pipeline…' : `${list.length} open${waiting ? ` · ${waiting} need you` : ''}`}</Text>
        <IconButton icon="refresh" label="Refresh" variant="ghost" size="sm" onPress={refresh} />
      </Row>
      {error ? <Text size="sm" tone="danger">{error}</Text> : null}
      {list?.length === 0 ? <EmptyState title="No open tickets" description="Shipped tickets and ones untouched for 14 days are hidden." icon="flag" /> : null}
      {(list ?? []).map((t, i) => (
        <Stack gap="md">
          {i ? <Separator /> : null}
          <TicketRow t={t} />
        </Stack>
      ))}
    </Stack>
  )
}
