import { readFileSync } from 'node:fs'
import { assert, test } from 'orca/testing'
import { checkLaunch, checkPrompt, parseRoles } from './worker'

// A fixed copy of the shipped roles.toml, so local edits to it can't change the tests.
const roles = parseRoles(`
[builder]  # a comment
agent = "claude"
model = "claude-opus-5-5"
effort = "medium"
efforts = ["high"]

[review_controller]
agent = "claude"
model = "claude-opus-5-5"
effort = "medium"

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
  assert.deepEqual(Object.keys(shipped), ['orchestrator', 'planner', 'investigator', 'builder', 'review_controller', 'reviewer'])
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

test("only review_controller's agent runs the review controller; a reviewer brief passes", () => {
  assert.ok(checkPrompt('codex', 'Run the review-loop skill as the review controller for one round.', roles))
  assert.equal(checkPrompt('claude', 'Run the review-loop skill as the review controller for one round.', roles), null)
  assert.equal(checkPrompt('codex', 'Review this diff and report findings to the controller.', roles), null)
  assert.equal(checkPrompt('codex', 'You are the controller.', {}), null)
})
