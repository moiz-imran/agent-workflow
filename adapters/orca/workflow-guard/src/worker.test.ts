import { readFileSync } from 'node:fs'
import { assert, test } from 'orca/testing'
import { checkLaunch as launch, parseRoles, type Roles } from './worker'

const NONE = '/no/such/worker-settings.json'
const checkLaunch = (agent: string, command: string, r: Roles) => launch(agent, command, r, NONE)

// A fixed copy of the shipped roles.toml, so local edits to it can't change the tests.
const roles = parseRoles(`
[builder]  # a comment
agent = "claude"
model = "claude-opus-5-5"
effort = "medium"
efforts = ["high"]

[reviewer]
agent = "codex"
model = "gpt-6.2-sol"
effort = "medium"
efforts = ["low"]
`)

test('roles.toml is parsed', () => {
  assert.deepEqual(roles.reviewer, { agent: 'codex', model: 'gpt-6.2-sol', effort: 'medium', efforts: ['low'] })
  assert.equal(roles.builder.efforts?.[0], 'high')
  const shipped = parseRoles(readFileSync(new URL('../../../../bin/roles.toml', import.meta.url), 'utf8'))
  assert.deepEqual(Object.keys(shipped), ['orchestrator', 'planner', 'investigator', 'builder', 'reviewer'])
})

test('roles.local.toml overlay merges sections, clears empty effort and extends efforts', () => {
  const merged = parseRoles(
    '[planner]\nagent = "codex"\nmodel = "m1"\neffort = "medium"\nefforts = ["low"]\n',
    '[planner]\nmodel = "m2"\neffort = ""\nefforts = ["low", "high"]\n'
  )
  assert.deepEqual(merged.planner, { agent: 'codex', model: 'm2', efforts: ['low', 'high'] })
})

test('effort is optional: a role without one parses, and no effort flag is added', () => {
  const noEffort = parseRoles('[builder]\nagent = "claude"\nmodel = "claude-opus-5-5"\n')
  assert.deepEqual(noEffort.builder, { agent: 'claude', model: 'claude-opus-5-5' })
  assert.equal(checkLaunch('claude', 'claude --model claude-opus-5-5', noEffort), null)
})

test('codex: a model, effort or tier outside roles.toml is denied', () => {
  assert.ok('deny' in (checkLaunch('codex', 'codex -m gpt-6.1-terra', roles) ?? {}))
  assert.ok('deny' in (checkLaunch('codex', 'codex -c model_reasoning_effort="high"', roles) ?? {}))
  assert.ok('deny' in (checkLaunch('codex', 'codex -c service_tier="fast" -m gpt-6.2-sol', roles) ?? {}))
  assert.equal(checkLaunch('codex', 'codex -m gpt-6.2-sol -c model_reasoning_effort=low', roles), null)
})

test('the quoted args Orca really sends are parsed', () => {
  const real = "codex '-c' 'disable_paste_burst=true' '-m' 'gpt-6.1-terra' '-c' 'model_reasoning_effort=medium'"
  assert.ok('deny' in (checkLaunch('codex', real, roles) ?? {}))
  assert.equal(checkLaunch('codex', real.replace('6.1-terra', '6.2-sol'), roles), null)
  assert.equal(checkLaunch('claude', "claude '--effort' 'medium' '--model' 'claude-opus-5-5'", roles), null)
})

test('missing model and effort are added from roles.toml', () => {
  assert.deepEqual(checkLaunch('codex', 'codex', roles), { command: 'codex -m gpt-6.2-sol -c model_reasoning_effort="medium"' })
  assert.deepEqual(checkLaunch('claude', "env -u X CLAUDE_CONFIG_DIR='/h' claude --model claude-opus-5-5", roles), {
    command: "env -u X CLAUDE_CONFIG_DIR='/h' claude --effort medium --model claude-opus-5-5"
  })
  assert.equal(checkLaunch('claude', 'claude --model claude-opus-5-5 --effort=high', roles), null)
  assert.ok('deny' in (checkLaunch('claude', 'claude --model claude-opus-5-5 --effort max', roles) ?? {}))
})

test('an agent with no role is left alone; two models for one agent must be named', () => {
  assert.equal(checkLaunch('gemini', 'gemini', roles), null)
  const two = { ...roles, investigator: { agent: 'codex', model: 'gpt-6.2-terra', effort: 'medium' } }
  assert.ok('deny' in (checkLaunch('codex', 'codex', two) ?? {}))
  assert.deepEqual(checkLaunch('codex', 'codex -m gpt-6.2-terra', two), {
    command: 'codex -c model_reasoning_effort="medium" -m gpt-6.2-terra'
  })
})

test('claude: the lean worker settings are added once, only when the file exists', () => {
  const m = "claude '--model' 'claude-opus-5-5' '--effort' 'medium'"
  assert.deepEqual(launch('claude', m, roles, '/'), { command: `claude --settings '/' ${m.slice(7)}` })
  assert.deepEqual(launch('claude', 'claude', roles, '/'), { command: "claude --model claude-opus-5-5 --effort medium --settings '/'" })
  assert.equal(launch('claude', `${m} '--settings' '/x.json'`, roles, '/'), null)
  assert.equal(launch('codex', 'codex -m gpt-6.2-sol -c model_reasoning_effort=medium', roles, '/'), null)
})

test('any agent can take a role: antigravity runs as agy, and effort is optional', () => {
  const g = { builder: { agent: 'antigravity', model: 'gemini-4-carbon', effort: 'high' } }
  assert.deepEqual(parseRoles('[builder]\nagent = "antigravity"\nmodel = "gemini-4-carbon"\n'), {
    builder: { agent: 'antigravity', model: 'gemini-4-carbon' }
  })
  assert.deepEqual(checkLaunch('antigravity', 'agy', g), { command: 'agy --model gemini-4-carbon --effort high' })
  assert.ok('deny' in (checkLaunch('antigravity', "agy '--model' 'gemini-4-neon'", g) ?? {}))
  assert.ok('deny' in (checkLaunch('antigravity', "agy '--model' 'gemini-4-carbon' '--effort' 'low'", g) ?? {}))
  const noEffort = { builder: { agent: 'antigravity', model: 'gemini-4-carbon' } }
  assert.deepEqual(checkLaunch('antigravity', 'agy', noEffort), { command: 'agy --model gemini-4-carbon' })
  assert.equal(checkLaunch('antigravity', "agy '--model' 'gemini-4-carbon' '--effort' 'low'", noEffort), null)
})
