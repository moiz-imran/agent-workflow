/** Packs the real npm tarball and runs it against temporary home folders. Run with `npm test`. */
import assert from 'node:assert/strict';
import { execFileSync, spawn, spawnSync } from 'node:child_process';
import {
  appendFileSync, cpSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync,
  symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '..');
const TMP = realpathSync(mkdtempSync(join(tmpdir(), 'ratified-')));
after(() => rmSync(TMP, { recursive: true, force: true }));

const [packed] = JSON.parse(execFileSync('npm', ['pack', '--json', '--pack-destination', TMP], { cwd: REPO, encoding: 'utf8' })
  .replace(/^[^[]*/, ''));
execFileSync('tar', ['-xzf', join(TMP, packed.filename), '-C', TMP]);
const PKG = join(TMP, 'package');
const GATE = '.ratified/bin/review-gate.py';

let homes = 0;
function home(...agents) {
  const dir = join(TMP, `home${homes++}`);
  for (const agent of ['.claude', '.codex', ...agents]) mkdirSync(join(dir, agent), { recursive: true });
  const env = { ...process.env, HOME: dir };
  delete env.CLAUDE_CONFIG_DIR;
  delete env.CODEX_HOME;
  const cli = (args, pkg = PKG) => {
    const p = spawnSync(process.execPath, [join(pkg, 'cli/index.mjs'), ...args.split(' ')], { env, encoding: 'utf8' });
    return { status: p.status, out: p.stdout + p.stderr };
  };
  const path = (p) => join(dir, p);
  return {
    dir, env, cli, path,
    read: (p) => readFileSync(path(p), 'utf8'),
    write: (p, text) => { mkdirSync(dirname(path(p)), { recursive: true }); writeFileSync(path(p), text); },
    tree: () => readdirSync(dir, { recursive: true }).sort(),
  };
}

/** A copy of the package at another version, changed by `edit`. */
function release(version, edit) {
  const dir = join(TMP, `v${version}`);
  cpSync(PKG, dir, { recursive: true });
  const file = join(dir, 'package.json');
  writeFileSync(file, JSON.stringify({ ...JSON.parse(readFileSync(file, 'utf8')), version }));
  edit(dir);
  return dir;
}

test('the tarball holds no private, ignored or test files', () => {
  const files = packed.files.map((f) => f.path);
  const ignored = spawnSync('git', ['check-ignore', '--no-index', ...files], { cwd: REPO, encoding: 'utf8' });
  assert.equal(ignored.status, 1, `ignored files in the tarball: ${ignored.stdout}${ignored.stderr}`);
  assert.deepEqual(files.filter((f) => /local\.toml|test_|^(eval|deck|stack|examples)\//.test(f)), []);
  for (const f of ['adapters/orca/host.toml', 'adapters/t3/host.toml', 'bin/review-gate.py', 'cli/demo.mjs']) assert.ok(files.includes(f), f);
});

test('--dry-run writes nothing', () => {
  const h = home();
  const before = h.tree();
  const { status, out } = h.cli('init --dry-run');
  assert.equal(status, 0, out);
  assert.match(out, /add hook +~\/\.claude\/settings\.json/);
  assert.deepEqual(h.tree(), before);
});

test('init installs once, keeps existing config, and the installed scripts run', () => {
  const h = home('.gemini/config');
  const settings = { model: 'opus', permissions: { allow: [`Bash(python3 ~/${GATE}:*)`] },
    hooks: { Stop: [{ hooks: [] }], PreToolUse: [{ matcher: 'Bash', hooks: [{ type: 'command', command: 'mine' }] }] } };
  h.write('.claude/settings.json', JSON.stringify(settings, null, 4));
  h.write('.claude/CLAUDE.md', '# Mine\n');
  h.write('.gemini/config/hooks.json', '{"other": {"PreToolUse": []}}');
  const first = h.cli('init');
  assert.equal(first.status, 0, first.out);
  assert.match(first.out, /run \/hooks and trust/);

  const claude = JSON.parse(h.read('.claude/settings.json'));
  assert.equal(claude.model, 'opus');
  assert.deepEqual(claude.hooks.Stop, settings.hooks.Stop);
  assert.deepEqual(claude.hooks.PreToolUse[0], settings.hooks.PreToolUse[0]);
  assert.ok(claude.hooks.PreToolUse[1].hooks[0].command.includes(GATE));
  const agy = JSON.parse(h.read('.gemini/config/hooks.json'));
  assert.ok(agy.other && agy['workflow-gates']);
  assert.match(h.read('.claude/CLAUDE.md'), /^# Mine\n\n<!-- ratified:start[\s\S]*end -->\n$/);
  assert.match(h.read('.codex/AGENTS.md'), /Investigators and reviewers/);
  assert.ok(existsSync(h.path('.agents/skills/review-loop/SKILL.md')));
  assert.ok(!existsSync(h.path('.codex/skills')));
  assert.equal(readdirSync(h.path('.claude')).filter((f) => f.includes('.bak-')).length, 2);

  const tree = h.tree();
  const again = h.cli('init');
  assert.equal(again.status, 0, again.out);
  assert.match(again.out, /Nothing to change/);
  assert.deepEqual(h.tree(), tree);

  const scripts = spawnSync('python3', ['-I', '-B', h.path('.ratified/bin/pipeline.py'), '--help'], { env: h.env, encoding: 'utf8' });
  assert.equal(scripts.status, 0, scripts.stderr);
  h.write('.ratified/bin/gates.local.toml', "ticket = '^OPS-\\d+$'\nreview_skills = ['mine']\ngate_origins = ['github.com/x/*']\n");
  assert.match(h.cli('doctor').out, /ok +review gate self-test\nok +pipeline\.py loads/);
});

test('update replaces our files, keeps edits and private files, and removes dropped files', () => {
  const h = home();
  h.cli('init');
  h.write('.ratified/bin/gates.local.toml', 'ignore_paths = ["~/x"]\n');
  h.write('.ratified/usage.csv', 'private\n');
  appendFileSync(h.path('.ratified/bin/roles.toml'), '# my edit\n');
  appendFileSync(h.path('.ratified/standards/backend.md'), 'my rule\n');
  appendFileSync(h.path('.claude/CLAUDE.md'), '\nmy text\n');
  const next = release('9.9.9', (dir) => {
    for (const f of ['bin/roles.toml', 'delegation.md', 'templates/CLAUDE.md']) appendFileSync(join(dir, f), '# new $& text\n');
    rmSync(join(dir, 'skills/review-rubric'), { recursive: true });
  });

  const { status, out } = h.cli('update', next);
  assert.equal(status, 1, out);
  assert.match(out, /CHECK +~\/\.ratified\/bin\/roles\.toml: differs/);
  assert.match(out, /backend\.md: kept your edit/);
  assert.match(h.read('.ratified/bin/roles.toml'), /# my edit\n$/);
  assert.match(h.read('.ratified/delegation.md'), /new \$& text/);
  assert.match(h.read('.claude/CLAUDE.md'), /new \$& text\n<!-- ratified:end -->\n\nmy text\n$/);
  assert.equal(h.read('.ratified/usage.csv'), 'private\n');
  assert.match(h.read('.ratified/bin/gates.local.toml'), /~\/x/);
  assert.ok(!existsSync(h.path('.claude/skills/review-rubric')));

  assert.match(h.cli('update').out, /npx ratified@latest update/); // an old cached copy must not downgrade

  assert.equal(h.cli('update --force', next).status, 0);
  assert.match(h.read('.ratified/bin/roles.toml'), /new \$& text\n$/);
  const copy = readdirSync(h.path('.ratified/bin')).find((f) => f.startsWith('roles.toml.bak-'));
  assert.match(h.read(`.ratified/bin/${copy}`), /# my edit\n$/);
});

test('a manual install is adopted, and files that differ are left alone', () => {
  const h = home();
  h.write('.ratified/bin/gates.toml', 'mine\n');
  h.write('.codex/AGENTS.md', 'Merged by hand from agent-workflow.\n');
  h.write('.codex/skills/review-loop/SKILL.md', readFileSync(join(PKG, 'skills/review-loop/SKILL.md')));
  const { status, out } = h.cli('init');
  assert.equal(status, 1, out);
  assert.equal(h.read('.ratified/bin/gates.toml'), 'mine\n');
  assert.equal(h.read('.codex/AGENTS.md'), 'Merged by hand from agent-workflow.\n');
  assert.ok(existsSync(h.path('.codex/skills/be-review/SKILL.md')) && !existsSync(h.path('.agents')));
});

test('a hook and instructions that use the old ~/agent-workflow folder are reported, not doubled', () => {
  const h = home();
  const hooks = readFileSync(join(PKG, 'templates/settings.json'), 'utf8').replaceAll('/.ratified/', '/agent-workflow/');
  h.write('.claude/settings.json', hooks);
  h.write('.claude/CLAUDE.md', 'Read ~/agent-workflow/delegation.md.\n');
  const { status, out } = h.cli('init');
  assert.equal(status, 1, out);
  assert.match(out, /CHECK +~\/\.claude\/settings\.json: runs the gate from ~\/agent-workflow\//);
  assert.match(out, /CHECK +~\/\.claude\/CLAUDE\.md: names the old folder/);
  assert.equal(h.read('.claude/settings.json'), hooks);
  assert.equal(h.read('.claude/CLAUDE.md'), 'Read ~/agent-workflow/delegation.md.\n');
  h.write('.claude/CLAUDE.md', `Read ${h.dir}/agent-workflow/delegation.md.\n`);
  assert.match(h.cli('init').out, /CHECK +~\/\.claude\/CLAUDE\.md: names the old folder/);
  assert.match(h.cli('doctor').out, /FAIL Claude Code: hook[^\n]*\n(.*\n)?FAIL Claude Code: instructions/);
});

test('config that cannot be changed safely is reported and kept', () => {
  const h = home();
  h.write('.claude/settings.json', '{ // comment\n}');
  h.write('.claude/CLAUDE.md', '<!-- ratified:start (managed by ratified; write your own text outside this block) -->\nno end\n');
  const { status, out } = h.cli('init');
  assert.equal(status, 1, out);
  assert.match(out, /settings\.json: could not add the hook/);
  assert.match(out, /needs exactly one ratified:start/);
  assert.equal(h.read('.claude/settings.json'), '{ // comment\n}');
  assert.equal(JSON.parse(h.read('.codex/hooks.json')).hooks.PreToolUse.length, 1);
  h.write('.claude/settings.json', '[]');
  assert.match(h.cli('init').out, /not a JSON object/);
  assert.equal(h.read('.claude/settings.json'), '[]');
});

test('a stray marker never lets --force remove the text around it', () => {
  const h = home();
  h.cli('init');
  const block = h.read('.claude/CLAUDE.md');
  const text = `${block.split('\n')[0]}\nPERSONAL\n${block}`;
  h.write('.claude/CLAUDE.md', text);
  assert.match(h.cli('init --force').out, /CHECK +~\/\.claude\/CLAUDE\.md: needs exactly one/);
  assert.equal(h.read('.claude/CLAUDE.md'), text);
  assert.match(h.cli('doctor').out, /FAIL Claude Code: instructions/);

  // A comment that only looks like our marker is the user's text, and so is an old path outside the block.
  const mine = '<!-- ratified:starter -->\nPERSONAL ~/agent-workflow/x\n\n';
  h.write('.claude/CLAUDE.md', mine + block.replace('Roles', 'My roles'));
  assert.match(h.cli('init --force').out, /CLAUDE\.md: your text names the old folder/);
  assert.equal(h.read('.claude/CLAUDE.md'), mine + block);
});

test('init never writes over a file that is not its own', () => {
  const h = home('.gemini/config');
  h.write('.claude/CLAUDE.md.ratified-tmp', 'personal\n');
  h.write('.gemini/config/hooks.json', JSON.stringify({ 'workflow-gates': {
    Stop: [{ hooks: [{ command: 'my stop' }] }], PreToolUse: [{ hooks: [{ command: 'my check' }] }] } }));
  assert.equal(h.cli('init').status, 0);
  assert.equal(h.read('.claude/CLAUDE.md.ratified-tmp'), 'personal\n');
  assert.deepEqual(h.tree().filter((f) => f.endsWith('.tmp')), []);
  const group = JSON.parse(h.read('.gemini/config/hooks.json'))['workflow-gates'];
  assert.equal(group.Stop[0].hooks[0].command, 'my stop');
  assert.equal(group.PreToolUse[0].hooks[0].command, 'my check');
  assert.ok(group.PreToolUse[1].hooks[0].command.includes(GATE));
});

test('a dropped skill is not deleted through a symlink', () => {
  const h = home();
  h.cli('init');
  h.write('dotfiles/review-rubric/SKILL.md', h.read('.claude/skills/review-rubric/SKILL.md'));
  rmSync(h.path('.claude/skills/review-rubric'), { recursive: true });
  symlinkSync(h.path('dotfiles/review-rubric'), h.path('.claude/skills/review-rubric'));
  const next = release('9.1.0', (dir) => rmSync(join(dir, 'skills/review-rubric'), { recursive: true }));
  assert.match(h.cli('update', next).out, /review-rubric is a symlink/);
  assert.ok(existsSync(h.path('dotfiles/review-rubric/SKILL.md')));
  assert.ok(!existsSync(h.path('.agents/skills/review-rubric')));
});

test('an update that stopped halfway is finished by a newer version', () => {
  const h = home();
  h.cli('init');
  const edit = (dir) => { for (const f of ['bin/checks.toml', 'templates/CLAUDE.md']) appendFileSync(join(dir, f), `# ${dir}\n`); };
  const [first, second] = [release('9.2.0', edit), release('9.3.0', edit)];
  rmSync(h.path('.codex/hooks.json')); // so the run has a hook to add, and stops there
  const broken = join(first, 'cli/index.mjs');
  writeFileSync(broken, readFileSync(broken, 'utf8').replace('for (const op of ops) {', "for (const op of ops) {\n    if (op.agent) throw new Error('stopped');"));
  assert.match(h.cli('update', first).out, /stopped/);
  assert.match(h.cli('doctor').out, /FAIL the last install or update stopped halfway/);
  assert.match(h.cli('update').out, /version 9\.2\.0 is installed and this is/); // the old version must not undo it
  const { status, out } = h.cli('update', second);
  assert.equal(status, 0, out);
  assert.ok(h.read('.ratified/bin/checks.toml').endsWith(`# ${second}\n`));
  assert.ok(h.read('.claude/CLAUDE.md').includes(`# ${second}\n`));
  assert.equal(JSON.parse(h.read('.ratified/.install.json')).pending, undefined);
});

test('a damaged install record is reported without a stack trace', () => {
  const h = home();
  h.cli('init');
  h.write('.ratified/.install.json', '{"version": "0.0.1", "hashes": null}');
  for (const command of ['update', 'doctor']) {
    const { status, out } = h.cli(command);
    assert.equal(status, 1);
    assert.match(out, /ratified: ~\/\.ratified\/\.install\.json is damaged/);
  }
});

test('doctor fails when hooks are off, and ignores the files of an agent that is gone', () => {
  const h = home();
  h.write('.claude/settings.json', '{"disableAllHooks": true}');
  h.env.CODEX_HOME = h.path('old-codex');
  mkdirSync(h.env.CODEX_HOME);
  assert.match(h.cli('init').out, /CHECK +~\/\.claude\/settings\.json: disableAllHooks is true/);
  assert.equal(JSON.parse(h.read('.claude/settings.json')).disableAllHooks, true);
  rmSync(h.env.CODEX_HOME, { recursive: true });
  delete h.env.CODEX_HOME;
  const { status, out } = h.cli('doctor');
  assert.equal(status, 1);
  assert.match(out, /FAIL Claude Code: hooks are on: remove disableAllHooks/);
  assert.match(out, /ok +installed files present/);
});

test('a Git checkout is refused, also through a symlink', () => {
  const h = home();
  mkdirSync(h.path('code/.git'), { recursive: true });
  symlinkSync(h.path('code'), h.path('.ratified'));
  const { status, out } = h.cli('init --force');
  assert.equal(status, 1);
  assert.match(out, /Git checkout/);
  assert.deepEqual(readdirSync(h.path('code')), ['.git']);
});

test('symlinked skills and instruction files stay symlinks', () => {
  const h = home();
  h.write('dotfiles/CLAUDE.md', 'mine\n');
  h.write('dotfiles/review-loop/SKILL.md', 'mine\n');
  mkdirSync(h.path('.claude/skills'));
  symlinkSync(h.path('dotfiles/CLAUDE.md'), h.path('.claude/CLAUDE.md'));
  symlinkSync(h.path('dotfiles/review-loop'), h.path('.claude/skills/review-loop'));
  assert.equal(h.cli('init').status, 0);
  assert.match(h.read('dotfiles/CLAUDE.md'), /^mine\n\n<!-- ratified:start/);
  assert.equal(h.read('dotfiles/review-loop/SKILL.md'), 'mine\n');
});

test('a skills folder and an instructions file that two agents share are changed once', () => {
  const h = home();
  h.write('.claude/CLAUDE.md', '# Mine\n');
  mkdirSync(h.path('.agents/skills'), { recursive: true });
  symlinkSync(h.path('.agents/skills'), h.path('.claude/skills'));
  symlinkSync(h.path('.claude/CLAUDE.md'), h.path('.codex/AGENTS.md'));
  const first = h.cli('init');
  assert.equal(first.status, 0, first.out);
  assert.equal(h.read('.claude/CLAUDE.md').split('ratified:start').length, 2);
  assert.match(h.cli('init').out, /Nothing to change/);

  const skill = '.agents/skills/fe-review/SKILL.md';
  const shipped = h.read(skill);
  h.write(skill, 'edited');
  const forced = h.cli('init --force');
  assert.equal(forced.status, 0, forced.out);
  assert.equal(h.read(skill), shipped);

  const next = release('9.4.0', (dir) => rmSync(join(dir, 'skills/review-rubric'), { recursive: true }));
  const updated = h.cli('update', next);
  assert.equal(updated.status, 0, updated.out);
  assert.ok(!existsSync(h.path('.agents/skills/review-rubric')));
});

test('a symlink to a missing file is reported and kept', () => {
  const h = home();
  for (const f of ['.claude/CLAUDE.md', '.claude/skills', '.codex/hooks.json']) symlinkSync(h.path('not-mounted'), h.path(f));
  const { status, out } = h.cli('init');
  assert.equal(status, 1, out);
  assert.equal(h.cli('doctor').out.match(/it is a symlink to a missing target/g)?.length, 3);
  for (const f of ['.claude/CLAUDE.md', '.claude/skills', '.codex/hooks.json']) {
    assert.ok(out.includes(`~/${f}: is a symlink to a missing target`), out);
    assert.ok(lstatSync(h.path(f)).isSymbolicLink());
  }
});

test('--host selects T3 once, and bad arguments fail', () => {
  const h = home();
  const { status, out } = h.cli('init --host t3');
  assert.equal(status, 0, out);
  assert.match(out, /t3 project add/);
  assert.equal(h.read('.ratified/bin/roles.local.toml'), '[host]\nname = "t3"\n');
  assert.match(h.cli('init').out, /Nothing to change/);
  assert.match(h.cli('init --host orca').out, /already has a \[host\] table/);
  assert.match(home().cli('init --host nope').out, /Hosts: orca, t3/);
  assert.equal(h.cli('update --host t3').status, 2);
  assert.equal(h.cli('init --nope').status, 1);
  assert.equal(h.cli('init --fast').status, 2);
  assert.match(home().cli('update').out, /ratified init/);
});

/** Run the packed demo; returns its output and the trees and ticket folder it named. */
function runDemo(h, args = '') {
  const p = spawnSync(process.execPath, [join(PKG, 'cli/index.mjs'), 'demo', ...args.split(' ').filter(Boolean)],
    { env: { ...h.env, REVIEW_GATE_SKIP: 'a skip set in my shell' }, encoding: 'utf8' });
  const out = p.stdout + p.stderr;
  return { status: p.status, out, ticket: out.match(/Ticket (DEMO-\d+)/)?.[1], trees: [...new Set(out.match(/\b[0-9a-f]{12}\b/g))] };
}

test('demo blocks the unreviewed push, allows the CLEAN one, blocks a later edit, and leaves nothing behind', () => {
  const h = home();
  const before = h.tree();
  const { status, out, ticket, trees } = runDemo(h);
  assert.equal(status, 0, out);
  const order = ['gate +BLOCKED', 'reviewer +FINDINGS +F1 Blocking', 'reviewer +CLEAN', 'receipt +CLEAN receipt',
    'gate +ALLOWED', 'pushed', 'gate +BLOCKED'];
  let at = 0;
  for (const line of order) {
    const m = new RegExp(line).exec(out.slice(at));
    assert.ok(m, `missing "${line}" after offset ${at}:\n${out}`);
    at += m.index + m[0].length;
  }
  assert.doesNotMatch(out, /\x1b\[/); // no colors when the output is not a terminal
  assert.deepEqual(h.tree(), before); // the user's HOME is untouched
  assert.ok(ticket && !existsSync(join('/tmp', ticket)), ticket);
  assert.equal(trees.length, 3, out);
  const receipts = existsSync('/tmp/agent-review-receipts') ? readdirSync('/tmp/agent-review-receipts') : [];
  for (const tree of trees) assert.ok(!receipts.some((f) => f.startsWith(tree)), `receipt left for ${tree}`);
});

test('demo --keep leaves the repo and ticket folder to look at', () => {
  const { status, out, ticket } = runDemo(home(), '--keep');
  assert.equal(status, 0, out);
  const [, work, folder] = out.match(/Kept (\S+) and (\S+)/);
  try {
    assert.equal(folder, join('/tmp', ticket));
    assert.ok(existsSync(join(folder, 'invoice-api-review-ledger.md')));
    const log = spawnSync('git', ['-C', join(work, 'origin', 'invoice-api.git'), 'log', '--format=%s', 'main'], { encoding: 'utf8' });
    assert.match(log.stdout, /^fix: a discount never makes the total negative$/m); // the reviewed commit reached origin
    assert.doesNotMatch(log.stdout, /refactor: simplify total/); // the late edit did not
  } finally {
    rmSync(work, { recursive: true, force: true });
    rmSync(folder, { recursive: true, force: true });
  }
});

test('Ctrl-C stops the demo and removes what it made', { timeout: 60_000 }, async () => {
  const h = home();
  const tmp = join(h.dir, 'tmp');
  mkdirSync(tmp);
  // Its own process group, signalled as a whole: that is what a terminal does on Ctrl-C.
  const p = spawn(process.execPath, [join(PKG, 'cli/index.mjs'), 'demo'], { env: { ...h.env, TMPDIR: tmp }, detached: true });
  let out = '';
  let sent = false;
  p.stderr.on('data', (d) => { out += d; });
  p.stdout.on('data', (d) => {
    out += d;
    if (!sent && /builder +added/.test(out)) { sent = true; process.kill(-p.pid, 'SIGINT'); }
  });
  const status = await new Promise((done) => { p.on('close', done); });
  assert.equal(status, 130, out);
  assert.doesNotMatch(out, /What you just saw|failed:/);
  assert.deepEqual(readdirSync(tmp), []);
  assert.ok(!existsSync(join('/tmp', out.match(/Ticket (DEMO-\d+)/)[1])));
});
