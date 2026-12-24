/** Packs the real npm tarball and runs it against temporary home folders. Run with `npm test`. */
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import {
  appendFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync,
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
  for (const f of ['adapters/orca/host.toml', 'adapters/t3/host.toml', 'bin/review-gate.py']) assert.ok(files.includes(f), f);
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
  assert.match(h.cli('doctor').out, /FAIL Claude Code: hook[^\n]*\n(.*\n)?FAIL Claude Code: instructions/);
});

test('config that cannot be changed safely is reported and kept', () => {
  const h = home();
  h.write('.claude/settings.json', '{ // comment\n}');
  h.write('.claude/CLAUDE.md', '<!-- ratified:start -->\nno end\n');
  const { status, out } = h.cli('init');
  assert.equal(status, 1, out);
  assert.match(out, /settings\.json: could not add the hook/);
  assert.match(out, /no end marker/);
  assert.equal(h.read('.claude/settings.json'), '{ // comment\n}');
  assert.equal(JSON.parse(h.read('.codex/hooks.json')).hooks.PreToolUse.length, 1);
  h.write('.claude/settings.json', '[]');
  assert.match(h.cli('init').out, /not a JSON object/);
  assert.equal(h.read('.claude/settings.json'), '[]');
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
  assert.match(home().cli('update').out, /ratified init/);
});
