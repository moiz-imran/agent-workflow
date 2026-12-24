/**
 * `npx ratified demo`: the push gate at work, with a scripted builder and reviewer in place of real agents.
 *
 * Everything runs in a temporary folder with its own HOME, git repo and local origin, so it makes no model
 * call, needs no account and leaves the user's ~/.ratified alone. The gate, the round and checks scripts and
 * the review recorder are the real ones from this package. Only the agents are fake: the builder writes
 * fixed code and the reviewer returns a fixed verdict.
 *
 * shortcut: the workflow keeps ticket folders and receipts in /tmp (hard-coded in bin/), so the demo uses
 * /tmp/DEMO-<n> and /tmp/agent-review-receipts too, and removes what it wrote there before it exits.
 */
import { spawnSync } from 'node:child_process';
import {
  cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, rmdirSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCRATCH = '/tmp';
const RECEIPTS = join(SCRATCH, 'agent-review-receipts');
const REPO = 'invoice-api';
const EVAL_MARK = '.eval-trial'; // review-gate.py's archive() skips folders that carry it

class DemoError extends Error {}

/** The code each fake agent writes. Round 1 has a bug the reviewer catches; round 2 fixes it. */
const CODE = {
  base: {
    'invoice.py': 'def total(lines):\n    return sum(line["qty"] * line["price"] for line in lines)\n',
    'test_invoice.py': 'import unittest\n\nfrom invoice import total\n\n\nclass TotalTest(unittest.TestCase):\n'
      + '    def test_total(self):\n        self.assertEqual(total([{"qty": 2, "price": 5}]), 10)\n',
    '.gitignore': '__pycache__/\n',
  },
  round1: {
    'invoice.py': 'def total(lines, discount=0):\n    gross = sum(line["qty"] * line["price"] for line in lines)\n'
      + '    return gross - discount\n',
    'test_invoice.py': 'import unittest\n\nfrom invoice import total\n\n\nclass TotalTest(unittest.TestCase):\n'
      + '    def test_total(self):\n        self.assertEqual(total([{"qty": 2, "price": 5}]), 10)\n\n'
      + '    def test_discount(self):\n        self.assertEqual(total([{"qty": 2, "price": 5}], discount=3), 7)\n',
  },
  round2: {
    'invoice.py': 'def total(lines, discount=0):\n    gross = sum(line["qty"] * line["price"] for line in lines)\n'
      + '    return max(gross - discount, 0)\n',
    'test_invoice.py': 'import unittest\n\nfrom invoice import total\n\n\nclass TotalTest(unittest.TestCase):\n'
      + '    def test_total(self):\n        self.assertEqual(total([{"qty": 2, "price": 5}]), 10)\n\n'
      + '    def test_discount(self):\n        self.assertEqual(total([{"qty": 2, "price": 5}], discount=3), 7)\n\n'
      + '    def test_discount_never_negative(self):\n'
      + '        self.assertEqual(total([{"qty": 1, "price": 5}], discount=9), 0)\n',
  },
  // A change after the review: the floor at 0 is gone again.
  late: {
    'invoice.py': 'def total(lines, discount=0):\n    gross = sum(line["qty"] * line["price"] for line in lines)\n'
      + '    return gross - discount\n',
  },
};

const FINDING = { id: 'F1', severity: 'Blocking', file: 'invoice.py:3',
  summary: 'A discount larger than the order makes the total negative.', requirement: false };

function style(enabled) {
  const paint = (code) => (text) => (enabled ? `\x1b[${code}m${text}\x1b[0m` : text);
  return { bold: paint('1'), dim: paint('2'), red: paint('31'), green: paint('32'), yellow: paint('33'), cyan: paint('36') };
}

/** Wait, and let Node run the Ctrl-C handler: setImmediate fires only after waiting signals are handled. */
async function sleep(ms) {
  await new Promise((done) => { setImmediate(done); });
  if (ms > 0) await new Promise((done) => { setTimeout(done, ms); });
}

/**
 * Run the demo. Resolves to the exit code: 0 when the gate blocked and allowed each push as expected.
 * pause: milliseconds between lines (0 for none). keep: leave the temporary folders in place.
 */
export async function demo({ pause = 0, keep = false, color = false, log = console.log } = {}) {
  const c = style(color);
  const say = async (text = '') => { log(text); await sleep(pause); };
  const step = async (n, text) => { log(''); await say(c.bold(`${n}. ${text}`)); };
  const row = (label, text) => say(`   ${label.padEnd(9)} ${text}`);
  const cmd = (text) => say(`   ${c.dim('$')} ${c.cyan(text)}`);

  for (const [bin, args] of [['git', ['--version']], ['python3', ['-I', '-c', 'import sys; sys.exit(sys.version_info < (3, 11))']]]) {
    const p = spawnSync(bin, args, { encoding: 'utf8' });
    if (p.error || p.status !== 0) throw new DemoError(bin === 'git' ? 'git is not on PATH' : 'python3 must be 3.11 or newer');
  }

  const pkg = join(dirname(fileURLToPath(import.meta.url)), '..');
  const work = realpathSync(mkdtempSync(join(tmpdir(), 'ratified-demo-')));
  const home = join(work, 'home');
  const bin = join(home, '.ratified', 'bin');
  const repo = join(work, REPO);
  const origin = join(work, 'origin', `${REPO}.git`);
  const hadReceipts = existsSync(RECEIPTS);
  const receipts = [];
  let ticket;

  // The user's git config, hooks and signing stay out, and so does any gate skip set in their shell.
  const env = { ...process.env, HOME: home, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1',
    GIT_AUTHOR_NAME: 'ratified demo', GIT_AUTHOR_EMAIL: 'demo@example.invalid',
    GIT_COMMITTER_NAME: 'ratified demo', GIT_COMMITTER_EMAIL: 'demo@example.invalid', PYTHONDONTWRITEBYTECODE: '1' };
  for (const name of ['REVIEW_GATE_SKIP', 'PYTEST_GATE_SKIP', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME']) {
    delete env[name];
  }

  const run = (file, args, { cwd = repo, input } = {}) => {
    const p = spawnSync(file, args, { cwd, env, input, encoding: 'utf8' });
    if (p.error || p.status !== 0) {
      throw new DemoError(`${basename(file)} ${args.join(' ')} failed:\n${(p.stdout ?? '') + (p.stderr ?? '') || p.error?.message}`);
    }
    return p.stdout;
  };
  const git = (...args) => run('git', args);
  const py = (script, ...args) => run('python3', ['-I', '-B', join(bin, script), ...args]);
  const write = (files) => { for (const [name, text] of Object.entries(files)) writeFileSync(join(repo, name), text); };
  const short = (tree) => tree.slice(0, 12);

  /** Ask the real hook about a push, with the payload Claude Code sends before a Bash call. Null means allowed. */
  const gate = (command) => {
    const out = run('python3', ['-I', '-B', join(bin, 'review-gate.py')], {
      input: JSON.stringify({ tool_name: 'Bash', tool_input: { command }, cwd: repo }) });
    if (!out.trim()) return null;
    const answer = JSON.parse(out);
    return answer.hookSpecificOutput?.permissionDecisionReason ?? answer.reason ?? out.trim();
  };
  const blocked = async (reason) => {
    const m = reason.match(/tree ([0-9a-f]+) has no CLEAN review receipt, so this exact code has not passed the review loop/);
    await row('gate', `${c.red('BLOCKED')}  ${m ? `${m[0]}.` : reason}`);
  };

  /** The fake builder's round: write the code, run the repo's checks, save the snapshot for the reviewer. */
  const build = async (round, files, what) => {
    write(files);
    await row('builder', what);
    py('checks.py', 'run', '--repo', repo, '--ticket', ticket);
    await row('checks', `unit tests ${c.green('PASS')}`);
    py('round.py', 'save', '--ticket', ticket, '--round', String(round), '--repo', repo, ...(round === 1 ? ['--base', 'base'] : []));
    py('ticket.py', 'ready', '--ticket', ticket, '--repo', repo); // the check a real review brief must pass
    const tree = readFileSync(join(SCRATCH, ticket, `${REPO}-round-${round}.tree`), 'utf8').split(/\s/)[0];
    await row(`round ${round}`, `snapshot ${short(tree)} saved for review`);
    return tree;
  };

  /** The fake reviewer: a fresh verdict on one snapshot, recorded by the real pipeline.py. */
  const review = async (round, tree, clean) => {
    const verdict = join(work, `verdict-${round}.json`);
    writeFileSync(verdict, JSON.stringify({
      snapshot: tree, scope: 'ticket', review_type: 'full', status: clean ? 'CLEAN' : 'FINDINGS',
      blocking: clean ? 0 : 1, should_fix: 0, accepted: 0, rejected: 0, repair_regressions: 0,
      findings: clean ? [] : [FINDING],
      prior_findings: clean ? [{ id: 'F1', disposition: 'resolved', evidence: 'invoice.py:3', reason: 'the total stops at 0' }] : [],
      summary: clean ? 'Fake review: CLEAN.' : 'Fake review: FINDINGS.',
    }));
    py('pipeline.py', 'record-review', '--ticket', ticket, '--repo', repo, '--round', String(round), '--verdict', verdict);
    if (clean) await row('reviewer', `${c.green('CLEAN')}  F1 resolved, nothing left to fix`);
    else await row('reviewer', `${c.yellow('FINDINGS')}  ${FINDING.id} ${FINDING.severity} (${FINDING.file}) ${FINDING.summary}`);
  };

  const push = 'git push origin main';
  const cleanup = () => {
    for (const tree of receipts) rmSync(join(RECEIPTS, tree), { force: true });
    if (!hadReceipts) try { rmdirSync(RECEIPTS); } catch { /* another run uses it */ }
    if (keep) return;
    if (ticket) rmSync(join(SCRATCH, ticket), { recursive: true, force: true });
    rmSync(work, { recursive: true, force: true });
  };

  const interrupted = () => { cleanup(); process.exit(130); };
  process.once('SIGINT', interrupted);
  try {
    // The real scripts, without the private *.local.toml files a checkout may hold.
    for (const dir of ['bin', 'adapters']) {
      cpSync(join(pkg, dir), join(home, '.ratified', dir), { recursive: true,
        filter: (src) => !/\.local\.toml$|__pycache__|\/test_[^/]*\.py$/.test(src) });
    }
    writeFileSync(join(bin, 'gates.local.toml'), "ticket = '^DEMO-\\d+$'\n");
    writeFileSync(join(bin, 'checks.local.toml'), `[${REPO}]\nunit = "python3 -I -B -m unittest -q"\n`);

    run('git', ['init', '-q', '--bare', '-b', 'main', origin], { cwd: work });
    run('git', ['init', '-q', '-b', 'main', repo], { cwd: work });
    git('remote', 'add', 'origin', origin);
    write(CODE.base);
    git('add', '-A');
    git('commit', '-qm', 'feat: invoice totals');
    git('push', '-q', 'origin', 'main');
    git('branch', 'base');

    // The marker goes in before the folder gets its ticket name, so no gate run elsewhere archives it.
    const staging = mkdtempSync(join(SCRATCH, 'ratified-demo-'));
    writeFileSync(join(staging, EVAL_MARK), 'ratified demo: not a real ticket\n');
    do ticket = `DEMO-${Math.floor(Math.random() * 1e6)}`; while (existsSync(join(SCRATCH, ticket)));
    renameSync(staging, join(SCRATCH, ticket));
    py('pipeline.py', 'init', '--ticket', ticket, '--base', 'base', '--repo', repo, '--small');
    writeFileSync(join(SCRATCH, ticket, 'ticket.md'), 'Add an optional discount to invoice totals.\n');
    writeFileSync(join(SCRATCH, ticket, 'design.md'), 'Add a discount argument to total() in invoice.py.\n');
    writeFileSync(join(SCRATCH, ticket, `${REPO}-failure-modes.md`), '- The fake builder wrote fixed code.\n');

    await say(c.bold('ratified demo: the push gate, with fake agents'));
    await say('No model calls and no tokens. A scripted builder and reviewer stand in for the agents;');
    await say('the gate, checks and review records are the real scripts from this package.');
    await say(c.dim(`Ticket ${ticket}: add a discount to invoice totals, in a throwaway repo called ${REPO}.`));

    await step(1, 'The builder writes the change');
    const first = await build(1, CODE.round1, 'added a discount argument to total() and a test');
    git('add', '-A');
    git('commit', '-qm', 'feat: discount on invoice totals');

    await step(2, 'The agent tries to push before any review');
    await cmd(push);
    const refused = gate(push);
    if (!refused) throw new DemoError('step 2: the gate let an unreviewed push through');
    await blocked(refused);

    await step(3, `A fresh reviewer checks snapshot ${short(first)}`);
    await review(1, first, false);

    await step(4, 'The builder repairs it, and another fresh reviewer checks the new snapshot');
    const second = await build(2, CODE.round2, 'stopped the total at 0 and added a test for it');
    await review(2, second, true);
    const minted = py('review-gate.py', 'receipt', '--ticket', ticket).trim();
    receipts.push(minted);
    await row('receipt', `CLEAN receipt recorded for tree ${short(minted)}`);
    git('add', '-A');
    git('commit', '-qm', 'fix: a discount never makes the total negative');

    await step(5, 'The agent pushes the reviewed code');
    await cmd(push);
    const denied = gate(push);
    if (denied) throw new DemoError(`step 5: the gate blocked the reviewed code: ${denied}`);
    await row('gate', `${c.green('ALLOWED')}  tree ${short(git('rev-parse', 'HEAD^{tree}').trim())} has a CLEAN receipt`);
    git('push', '-q', 'origin', 'main');
    await row('pushed', 'main -> origin');

    await step(6, 'Someone changes the code after the review');
    write(CODE.late);
    git('commit', '-qam', 'refactor: simplify total');
    await row('edit', 'removed the floor at 0 from total() after the CLEAN review');
    await cmd(push);
    const again = gate(push);
    if (!again) throw new DemoError('step 6: the gate let a change made after the review through');
    await blocked(again);

    log('');
    await say(c.bold('What you just saw'));
    await say('- A receipt covers one exact tree. Any change after CLEAN needs a fresh review before a push or a PR.');
    await say('- The same hook runs before shell commands in Claude Code, Codex and Antigravity.');
    await say('- An agent can skip the review only with REVIEW_GATE_SKIP set to your reason, and every skip is logged.');
    log('');
    await say(c.bold('Make it yours'));
    await say('- roles.local.toml: which agent and model plays each role');
    await say('- gates.local.toml: which repos are gated');
    await say('- checks.local.toml: the checks each repo runs before a review');
    await say(`Install it with ${c.cyan('npx ratified init')}. These files live in ~/.ratified/bin/.`);
    if (keep) await say(c.dim(`Kept ${work} and ${join(SCRATCH, ticket)}`));
    return 0;
  } catch (e) {
    await sleep(0); // Ctrl-C also stops the running script: exit as interrupted, not with its error
    throw e;
  } finally {
    process.removeListener('SIGINT', interrupted);
    cleanup();
  }
}

export { DemoError };
