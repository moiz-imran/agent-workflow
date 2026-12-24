#!/usr/bin/env node
/**
 * ratified: install the workflow playbook, skills, instructions and hooks for this user.
 *
 *   npx ratified init [--host orca|t3] [--dry-run] [--force]
 *   npx ratified@latest update [--dry-run] [--force]
 *   npx ratified doctor
 *   npx ratified demo [--fast] [--keep]
 *
 * ~/.ratified/.install.json records a hash of everything written. On the next run, a file that still
 * matches its hash is ours to replace. Any other file was edited by the user: it stays as it is and is
 * reported, unless --force (which saves a .bak-<time> copy first). Private *.local.toml files, tickets
 * and outcomes are not in the package, so they are never touched.
 */
import { spawnSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import {
  constants, copyFileSync, existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync,
  renameSync, rmSync, rmdirSync, statSync, writeFileSync,
} from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { demo, DemoError } from './demo.mjs';

const PKG = join(dirname(fileURLToPath(import.meta.url)), '..');
const VERSION = JSON.parse(readFileSync(join(PKG, 'package.json'), 'utf8')).version;
const HOME = homedir();
const ROOT = join(HOME, '.ratified'); // the scripts and skills hard-code this path
const RECORD = join(ROOT, '.install.json');
const PAYLOAD = ['bin', 'skills', 'templates', 'standards', 'docs', 'adapters', 'clients',
  'ticket-workflow.md', 'delegation.md', 'README.md', 'LICENSE'];
const GATE = '.ratified/bin/review-gate.py';
// Setups made by hand before this package used ~/agent-workflow. Their settings are the user's to move.
const OLD_ROOT = '~/agent-workflow/';
const namesOldRoot = (text) => ['~', '$HOME', '${HOME}', HOME].some((home) => text.includes(`${home}/agent-workflow/`));
const OLD_GATE = 'agent-workflow/bin/review-gate.py';
const START = '<!-- ratified:start (managed by ratified; write your own text outside this block) -->';
const END = '<!-- ratified:end -->';

class Stop extends Error {}

const hash = (data) => createHash('sha256').update(data).digest('hex');
const show = (path) => (path.startsWith(HOME + sep) ? `~${path.slice(HOME.length)}` : path);
const run = (cmd, args) => spawnSync(cmd, args, { encoding: 'utf8' });
const onPath = (bin) => run('sh', ['-c', 'command -v "$1"', 'sh', bin]).status === 0;
const isLink = (path) => lstatSync(path, { throwIfNoEntry: false })?.isSymbolicLink() ?? false;
const isCheckout = () => existsSync(join(ROOT, '.git'));

function filesUnder(path) {
  if (!statSync(path).isDirectory()) return [path];
  return readdirSync(path).sort().flatMap((name) => filesUnder(join(path, name)));
}

function readJson(path) {
  let data;
  try {
    data = JSON.parse(readFileSync(path, 'utf8').trim() || '{}');
  } catch (e) {
    throw new Stop(`${show(path)} is not valid JSON (${e.message})`);
  }
  if (data === null || typeof data !== 'object' || Array.isArray(data)) throw new Stop(`${show(path)} is not a JSON object`);
  return data;
}

/** The install record. `pending` is there only when the last run stopped halfway: the hashes it meant to write. */
function readRecord() {
  if (!existsSync(RECORD)) return { hashes: {} };
  const record = readJson(RECORD);
  const isHashes = (h) => h !== null && typeof h === 'object' && !Array.isArray(h) && Object.values(h).every((v) => typeof v === 'string');
  if (!isHashes(record.hashes) || !isHashes(record.pending ?? {}) || !['string', 'undefined'].includes(typeof record.version)) {
    throw new Stop(`${show(RECORD)} is damaged. Move it away and run \`npx ratified init\``);
  }
  for (const [path, next] of Object.entries(record.pending ?? {})) {
    if (!existsSync(path)) continue;
    const data = readFileSync(path);
    if ([data, findBlock(data.toString()).block ?? ''].some((d) => hash(d) === next)) record.hashes[path] = next;
  }
  return record;
}

/** Our block in an instructions file. `broken` means the marker lines are not exactly one pair, in order. */
function findBlock(text) {
  const lines = text.split(/\r?\n/);
  const count = (marker) => lines.filter((line) => line === marker).length;
  const [start, end] = [text.indexOf(START), text.lastIndexOf(END)];
  if (!count(START) && !count(END)) return { outside: text };
  if (count(START) !== 1 || count(END) !== 1 || text.split(START).length !== 2 || text.split(END).length !== 2 || end < start) return { broken: true, outside: text };
  const [before, after] = [text.slice(0, start), text.slice(end + END.length)];
  return { block: text.slice(start, end + END.length), before, after, outside: before + after };
}

function readToml(path) {
  const code = 'import json,sys,tomllib; print(json.dumps(tomllib.load(open(sys.argv[1], "rb")), default=str))';
  const p = run('python3', ['-I', '-c', code, path]);
  if (p.status !== 0) throw new Stop(`${show(path)} is not valid TOML (${p.stderr.trim().split('\n').pop()})`);
  return JSON.parse(p.stdout);
}

function requirePython() {
  const p = run('python3', ['-I', '-c', 'import sys; print(sys.version.split()[0]); sys.exit(sys.version_info < (3, 11))']);
  if (p.status !== 0) throw new Stop(`python3 must be 3.11 or newer (found ${p.stdout?.trim() || 'none'})`);
  return p.stdout.trim();
}

/** The agents on this machine, and where each one reads skills, hooks and instructions. */
function findAgents() {
  const claude = process.env.CLAUDE_CONFIG_DIR || join(HOME, '.claude');
  const codex = process.env.CODEX_HOME || join(HOME, '.codex');
  const agy = join(HOME, '.gemini', 'config');
  // Codex reads both folders. Use one, or each skill shows twice: the old one only if it already has ours.
  const oldCodexSkills = join(codex, 'skills');
  const codexSkills = existsSync(join(oldCodexSkills, 'review-loop')) ? oldCodexSkills : join(HOME, '.agents', 'skills');
  return [
    { name: 'Claude Code', bin: 'claude', dir: claude, skills: join(claude, 'skills'),
      hooks: join(claude, 'settings.json'), hookTemplate: 'settings.json',
      instructions: join(claude, 'CLAUDE.md'), template: 'CLAUDE.md' },
    { name: 'Codex', bin: 'codex', dir: codex, skills: codexSkills,
      hooks: join(codex, 'hooks.json'), hookTemplate: 'codex-hooks.json',
      instructions: join(codex, 'AGENTS.md'), template: 'AGENTS.md' },
    { name: 'Antigravity', bin: 'agy', dir: agy, skills: join(agy, 'skills'),
      hooks: join(agy, 'hooks.json'), hookTemplate: 'agy-hooks.json',
      instructions: join(HOME, '.gemini', 'GEMINI.md'), template: 'AGENTS.md' },
  ].filter((a) => existsSync(a.dir) || onPath(a.bin));
}

/** Antigravity can load skills from other folders that skills.json lists. */
function linkedSkills(agent) {
  const config = join(agent.dir, 'skills.json');
  if (agent.bin !== 'agy' || !existsSync(config)) return false;
  return (readJson(config).entries ?? []).some((e) => e.path && existsSync(join(e.path, 'review-loop')));
}

/** Claude and Codex keep events under `hooks`. Antigravity keeps them under any named group. */
const hookGroups = (agent, data) => (agent.bin === 'agy' ? Object.values(data) : [data.hooks]);
const hasGate = (agent, data, gate = GATE) => hookGroups(agent, data)
  .flatMap((group) => group?.PreToolUse ?? [])
  .some((entry) => (entry.hooks ?? []).some((h) => h.command?.includes(gate)));

/** Claude Code has one switch that turns every hook off. */
const hooksOff = (agent, data) => agent.bin === 'claude' && data.disableAllHooks === true;

function withGate(agent, data) {
  const ours = readJson(join(PKG, 'templates', agent.hookTemplate));
  if (agent.bin === 'agy') {
    const [[name, group]] = Object.entries(ours);
    const mine = data[name] ?? {};
    return { ...data, [name]: { ...group, ...mine, PreToolUse: [...(mine.PreToolUse ?? []), ...group.PreToolUse] } };
  }
  const hooks = data.hooks ?? {};
  return { ...data, hooks: { ...hooks, PreToolUse: [...(hooks.PreToolUse ?? []), ...ours.hooks.PreToolUse] } };
}

function instructionBlock(template) {
  const raw = readFileSync(join(PKG, 'templates', template), 'utf8');
  const end = raw.indexOf('-->'); // drop the note to people who copy the template by hand
  const text = (end < 0 ? raw : raw.slice(0, raw.indexOf('<!--')) + raw.slice(end + 3).trimStart()).trim();
  return `${START}\n${text}\n${END}`;
}

/** Work out every change without writing anything. */
function plan(record, force) {
  const ops = []; // { verb, path, data?, mode?, backup? }
  const attention = []; // needs the user: conflicts and files we could not change safely
  const notes = [];
  const hashes = { ...record.hashes };

  /** Compare what is there with what we ship and what we last wrote. Returns the verb, or null to leave it. */
  function decide(path, current, next) {
    const recorded = record.hashes[path];
    const verb = current === null ? 'create' : current === recorded ? 'update' : force ? 'replace' : null;
    if (current === next || verb) hashes[path] = next;
    if (current === next) return null;
    if (!verb && recorded === next) notes.push(`${show(path)}: kept your edit`);
    else if (!verb) attention.push(`${show(path)}: differs from version ${VERSION}, left as it is (--force replaces it and saves a copy)`);
    return verb;
  }

  const roots = [];
  function planTree(from, to) {
    for (const source of filesUnder(from)) {
      const path = join(to, relative(from, source));
      wanted.add(path);
      const data = readFileSync(source);
      const verb = decide(path, existsSync(path) ? hash(readFileSync(path)) : null, hash(data));
      if (verb) ops.push({ verb, path, data, mode: statSync(source).mode, backup: verb === 'replace' });
    }
  }
  const wanted = new Set();

  roots.push(ROOT);
  for (const name of PAYLOAD) planTree(join(PKG, name), join(ROOT, name));

  /** Two agents can share one file or folder through a symlink. Change it once, for the first agent. */
  const seen = new Set();
  function shared(path) {
    const real = existsSync(path) ? realpathSync(path) : path;
    if (!seen.has(real)) {
      seen.add(real);
      return false;
    }
    notes.push(`${show(path)}: shared with another agent through a symlink, so it was handled once`);
    return true;
  }

  const agents = findAgents();
  for (const agent of agents) {
    if (linkedSkills(agent)) {
      notes.push(`${agent.name}: skills.json already points at a folder with the skills`);
      continue;
    }
    if (danglingLink(agent.skills) || shared(agent.skills)) continue;
    roots.push(agent.skills);
    for (const skill of readdirSync(join(PKG, 'skills'))) {
      const to = join(agent.skills, skill);
      if (isLink(to)) {
        notes.push(`${show(to)}: is a symlink, left as it is`);
        for (const path of Object.keys(record.hashes)) if (path.startsWith(to + sep)) wanted.add(path);
      } else planTree(join(PKG, 'skills', skill), to);
    }
  }

  // Files an earlier version installed that this one no longer has.
  for (const [path, recorded] of Object.entries(record.hashes)) {
    const root = roots.find((r) => path.startsWith(r + sep));
    if (wanted.has(path) || !root) continue;
    delete hashes[path];
    if (!existsSync(path)) continue;
    let link = path;
    while (link !== root && !isLink(link)) link = dirname(link);
    if (link !== root) { // the user moved it elsewhere, so the file behind the link is theirs
      notes.push(`${show(path)}: no longer part of the workflow, kept because ${show(link)} is a symlink`);
      continue;
    }
    if (hash(readFileSync(path)) === recorded) ops.push({ verb: 'remove', path });
    else notes.push(`${show(path)}: no longer part of the workflow, kept because you edited it`);
  }

  /** Writing through a link whose target is missing would replace the user's link with a file. */
  function danglingLink(path) {
    const dangling = isLink(path) && !existsSync(path);
    if (dangling) attention.push(`${show(path)}: is a symlink to a missing target, left as it is`);
    return dangling;
  }

  for (const agent of agents) {
    const path = agent.instructions;
    const text = existsSync(path) ? readFileSync(path, 'utf8') : '';
    const block = instructionBlock(agent.template);
    const { block: old, broken, before, after, outside } = findBlock(text);
    if (danglingLink(path) || shared(path)) continue;
    if (old && namesOldRoot(outside)) attention.push(`${show(path)}: your text names the old folder ${OLD_ROOT}. Change those paths to ~/.ratified/`);
    if (broken) {
      attention.push(`${show(path)}: needs exactly one ratified:start and one ratified:end marker, left as it is`);
    } else if (!old && namesOldRoot(text)) {
      attention.push(`${show(path)}: names the old folder ${OLD_ROOT}, left as it is. Change those paths to ~/.ratified/`);
    } else if (!old && /\.ratified|agent-workflow/.test(text)) {
      notes.push(`${show(path)}: already mentions this workflow, left as it is. Compare it with ~/.ratified/templates/${agent.template}`);
    } else {
      const verb = decide(path, old ? hash(old) : null, hash(block));
      const data = old ? before + block + after : `${text.trimEnd()}${text.trim() ? '\n\n' : ''}${block}\n`;
      if (verb) ops.push({ verb: old ? verb : 'add block', path, data, backup: text !== '' });
    }
  }

  // Hooks go last, so no hook ever points at a script that is not there yet.
  for (const agent of agents) {
    if (danglingLink(agent.hooks)) continue;
    try {
      const text = existsSync(agent.hooks) ? readFileSync(agent.hooks, 'utf8') : '';
      const data = text ? readJson(agent.hooks) : {};
      if (hooksOff(agent, data)) attention.push(`${show(agent.hooks)}: disableAllHooks is true, so the gate does not run`);
      if (hasGate(agent, data)) continue;
      if (hasGate(agent, data, OLD_GATE)) { // a second hook would run the gate twice
        attention.push(`${show(agent.hooks)}: runs the gate from ${OLD_ROOT}, left as it is. Change that path to ~/.ratified/`);
        continue;
      }
      const indent = text.match(/^[ \t]+/m)?.[0] ?? 2;
      const merged = `${JSON.stringify(withGate(agent, data), null, indent)}\n`;
      ops.push({ verb: 'add hook', path: agent.hooks, data: merged, backup: text !== '', agent: agent.bin });
    } catch (e) {
      attention.push(`${show(agent.hooks)}: could not add the hook (${e.message}). Fix the file and run this again`);
    }
  }
  return { ops, attention, notes, hashes, agents };
}

/** The host in use, plus the op that selects it when the user asked for a new one. */
function planHost(wantedHost) {
  const path = join(ROOT, 'bin', 'roles.local.toml');
  const text = existsSync(path) ? readFileSync(path, 'utf8') : '';
  const local = text ? readToml(path).host : undefined;
  const current = local?.name ?? 'orca';
  const name = wantedHost ?? current;
  const manifest = [PKG, ROOT].map((dir) => join(dir, 'adapters', name, 'host.toml')).find((p) => existsSync(p));
  if (!/^[\w-]+$/.test(name) || !manifest) {
    throw new Stop(`no host "${name}". Hosts: ${readdirSync(join(PKG, 'adapters')).join(', ')}`);
  }
  if (name !== current && local) throw new Stop(`${show(path)} already has a [host] table. Set name = "${name}" there`);
  const op = name === current ? null
    : { verb: text ? 'update' : 'create', path, data: `${text}${text && !text.endsWith('\n') ? '\n' : ''}[host]\nname = "${name}"\n`, backup: text !== '' };
  return { name, op, install: readToml(manifest).install ?? {} };
}

function write({ path, data, mode, backup }, stamp) {
  mkdirSync(dirname(path), { recursive: true });
  const target = existsSync(path) ? realpathSync(path) : path; // keep a dotfiles symlink in place
  if (backup) copyFileSync(target, `${target}.bak-${stamp}`, constants.COPYFILE_EXCL);
  const temp = join(dirname(target), `.${randomUUID()}.tmp`);
  try {
    writeFileSync(temp, data, { flag: 'wx', mode: mode ?? (existsSync(target) ? statSync(target).mode : 0o644) });
    renameSync(temp, target);
  } catch (e) {
    rmSync(temp, { force: true });
    throw e;
  }
}

function apply(ops) {
  const stamp = new Date().toISOString().replace(/\D/g, '');
  for (const op of ops) {
    if (op.verb !== 'remove') write(op, stamp);
    else {
      rmSync(op.path);
      try { rmdirSync(dirname(op.path)); } catch { /* the folder still has files */ }
    }
  }
}

const newer = (a, b) => a.localeCompare(b, 'en', { numeric: true }) > 0;

function sync(command, { host: wantedHost, force, 'dry-run': dryRun }) {
  requirePython();
  if (isCheckout()) throw new Stop('~/.ratified is a Git checkout. Update it with git pull, or move it away and run this again');
  if (command === 'update' && !existsSync(RECORD)) throw new Stop('nothing to update: run `npx ratified init` first');
  const record = readRecord();
  if (record.version && newer(record.version, VERSION) && !force) {
    throw new Stop(`version ${record.version} is installed and this is ${VERSION}. Run \`npx ratified@latest ${command}\``);
  }

  const host = planHost(wantedHost);
  const { ops, attention, notes, hashes, agents } = plan(record, force);
  if (host.op) ops.push(host.op);

  if (!dryRun) {
    const save = (data) => write({ path: RECORD, data: `${JSON.stringify(data, null, 2)}\n` });
    // If this run stops halfway, the next one must know which files are ours and not the user's edits.
    if (ops.length) save({ version: VERSION, hashes: record.hashes, pending: hashes });
    apply(ops);
    save({ version: VERSION, hashes });
  }

  const quiet = (op) => !dryRun && op.data instanceof Buffer && op.verb !== 'replace';
  for (const op of ops.filter((o) => !quiet(o))) console.log(`${op.verb.padEnd(9)} ${show(op.path)}`);
  const files = ops.filter(quiet).length;
  if (files) console.log(`wrote     ${files} workflow and skill files`);
  if (!ops.length) console.log('Nothing to change.');
  for (const note of notes) console.log(`note      ${note}`);
  for (const item of attention) console.log(`CHECK     ${item}`);
  if (dryRun) {
    console.log('\nDry run: nothing was written.');
    return attention.length ? 1 : 0;
  }

  const next = [];
  if (!agents.length) next.push('No agent found. Install Claude Code or Codex, then run `npx ratified init` again.');
  if (ops.some((op) => op.agent === 'codex')) next.push('Codex skips a new hook until you trust it. Open Codex, run /hooks and trust the workflow gate.');
  if (command === 'init') {
    next.push('Every repo with an origin is now gated: agents cannot push there without a CLEAN review. To gate only some, set gate_origins in ~/.ratified/bin/gates.local.toml.');
    next.push('Choose the model for each role in ~/.ratified/bin/roles.local.toml, and describe each repo\'s checks in checks.local.toml.');
  }
  const hostChanged = ops.some((op) => op.path.startsWith(join(ROOT, 'adapters', host.name) + sep));
  if ((command === 'init' || hostChanged) && host.install.steps) {
    next.push(`Host ${host.name}: ${host.install.about}\n${host.install.steps.map((s) => `       ${s}`).join('\n')}`);
  }
  next.push('Check the install: `npx ratified doctor`');
  console.log(`\nratified ${VERSION} is installed. Next:`);
  next.forEach((line, i) => console.log(`  ${i + 1}. ${line}`));
  return attention.length ? 1 : 0;
}

function doctor() {
  let failed = false;
  const report = (ok, text, fix) => {
    failed ||= !ok;
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${text}${ok || !fix ? '' : `: ${fix}`}`);
  };
  report(true, `python3 ${requirePython()}`);
  report(onPath('git'), 'git on PATH');

  const agents = findAgents();
  if (isCheckout()) report(true, '~/.ratified is a Git checkout');
  else if (!existsSync(RECORD)) {
    report(false, '~/.ratified is not installed', 'run `npx ratified init`');
    return 1;
  } else {
    const { version, hashes, pending } = readRecord();
    // Files of an agent that is gone, or whose config folder moved, are not missing.
    const roots = [ROOT, ...agents.flatMap((a) => [a.skills, a.instructions])];
    const missing = Object.keys(hashes).filter((path) => !existsSync(path) && roots.some((r) => path === r || path.startsWith(r + sep)));
    report(!pending, pending ? 'the last install or update stopped halfway' : `ratified ${version} installed`, 'run `npx ratified@latest init`');
    report(!missing.length, 'installed files present', `run \`npx ratified update\` to restore ${missing.map(show).join(', ')}`);
  }

  const gate = run('python3', ['-I', '-B', join(ROOT, 'bin', 'review-gate.py'), 'test']);
  report(gate.status === 0, 'review gate self-test', gate.stderr?.trim().split('\n').pop());
  const pipeline = run('python3', ['-I', '-B', join(ROOT, 'bin', 'pipeline.py'), '--help']);
  report(pipeline.status === 0, 'pipeline.py loads the roles and the host', pipeline.stderr?.trim().split('\n').pop());

  const host = planHost();
  if (host.install.check) report(run('sh', ['-c', host.install.check]).status === 0, `host ${host.name}`, `\`${host.install.check}\` failed`);

  for (const agent of agents) {
    const config = existsSync(agent.hooks) ? readJson(agent.hooks) : {};
    const hooked = hasGate(agent, config);
    const fix = (path) => (isLink(path) && !existsSync(path) ? 'it is a symlink to a missing target' : 'run `npx ratified init`');
    report(hooked, `${agent.name}: hook in ${show(agent.hooks)}`, fix(agent.hooks));
    if (hooksOff(agent, config)) report(false, `${agent.name}: hooks are on`, `remove disableAllHooks from ${show(agent.hooks)}`);
    if (hooked && agent.bin === 'codex') console.log('     Codex runs it only after you trust it. This cannot be checked here: look in /hooks');
    report(linkedSkills(agent) || existsSync(join(agent.skills, 'review-loop', 'SKILL.md')), `${agent.name}: skills`, fix(agent.skills));
    const text = existsSync(agent.instructions) ? readFileSync(agent.instructions, 'utf8') : '';
    const told = /\.ratified|ratified:start|agent-workflow/.test(text) && !namesOldRoot(text) && !findBlock(text).broken;
    report(told, `${agent.name}: instructions in ${show(agent.instructions)}`, fix(agent.instructions));
  }

  const [base, local] = ['roles.toml', 'roles.local.toml'].map((f) => join(ROOT, 'bin', f)).map((p) => (existsSync(p) ? readToml(p) : {}));
  const roleAgents = new Set(['orchestrator', 'planner', 'investigator', 'builder', 'reviewer']
    .map((role) => local[role]?.agent ?? base[role]?.agent).filter(Boolean));
  for (const name of roleAgents) {
    report(onPath(name === 'antigravity' ? 'agy' : name), `${name} on PATH (roles.toml uses it)`, 'install it, or change the role in roles.local.toml');
  }
  return failed ? 1 : 0;
}

const USAGE = `Usage:
  npx ratified init [--host <name>] [--dry-run] [--force]   install, or repair an install
  npx ratified@latest update [--dry-run] [--force]          move to the newest version
  npx ratified doctor                                       check the install
  npx ratified demo [--fast] [--keep]                       watch the gate block and allow pushes, with fake agents

  --host      the app that starts workers: orca (default) or t3
  --dry-run   print every change and write nothing
  --force     replace files you edited, after saving a copy of each
  --fast      demo: print without pauses
  --keep      demo: keep the temporary repo and ticket folder to look at`;

function main() {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      host: { type: 'string' }, 'dry-run': { type: 'boolean' }, force: { type: 'boolean' },
      fast: { type: 'boolean' }, keep: { type: 'boolean' },
      help: { type: 'boolean', short: 'h' }, version: { type: 'boolean', short: 'v' },
    },
  });
  const [command, ...extra] = positionals;
  if (values.version) return console.log(VERSION);
  if (values.help) return console.log(USAGE);
  const demoOnly = (values.fast || values.keep) && command !== 'demo';
  if (extra.length || !['init', 'update', 'doctor', 'demo'].includes(command) || demoOnly
      || (values.host !== undefined && command !== 'init')) {
    console.error(USAGE);
    return 2;
  }
  if (process.platform === 'win32') throw new Stop('Windows is not supported directly. Run this inside WSL');
  if (command === 'demo') {
    const live = process.stdout.isTTY && !process.env.CI;
    return demo({ pause: live && !values.fast ? 400 : 0, keep: values.keep, color: live && !process.env.NO_COLOR });
  }
  return command === 'doctor' ? doctor() : sync(command, values);
}

try {
  process.exitCode = await main() ?? 0;
} catch (e) {
  if (!(e instanceof Stop || e instanceof DemoError) && !e.code?.startsWith?.('ERR_PARSE_ARGS')) throw e;
  console.error(`ratified: ${e.message}`);
  process.exitCode = 1;
}
