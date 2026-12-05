import { assert, test } from 'orca/testing'
import { checkLaunch, checkPrompt } from './worker'

test('codex: off-policy model, effort or tier is denied', () => {
  assert.ok('deny' in (checkLaunch('codex', 'codex -m gpt-6.1-terra') ?? {}))
  assert.ok('deny' in (checkLaunch('codex', 'codex -c model_reasoning_effort="high"') ?? {}))
  assert.ok('deny' in (checkLaunch('codex', 'codex -c service_tier="fast" -m gpt-6.2-sol') ?? {}))
})

test('the quoted args Orca really sends are parsed', () => {
  const real = "codex '-c' 'disable_paste_burst=true' '-m' 'gpt-6.1-terra' '-c' 'model_reasoning_effort=medium'"
  assert.ok('deny' in (checkLaunch('codex', real) ?? {}))
  assert.equal(checkLaunch('codex', real.replace('6.1-terra', '6.2-sol')), null)
  assert.equal(checkLaunch('claude', "claude '--effort' 'medium' '--model' 'claude-opus-5-5'"), null)
})

test('codex: missing model and effort are added; on-policy passes', () => {
  assert.deepEqual(checkLaunch('codex', 'codex'), { command: 'codex -m gpt-6.2-sol -c model_reasoning_effort="medium"' })
  assert.equal(checkLaunch('codex', 'codex --model gpt-6.2-sol -c model_reasoning_effort=medium'), null)
})

test('claude: missing effort becomes medium, even behind the account router env', () => {
  assert.deepEqual(checkLaunch('claude', "env -u X CLAUDE_CONFIG_DIR='/h' claude --model claude-opus-5-5"), {
    command: "env -u X CLAUDE_CONFIG_DIR='/h' claude --effort medium --model claude-opus-5-5"
  })
  assert.equal(checkLaunch('claude', 'claude --effort=high'), null)
  assert.equal(checkLaunch('gemini', 'gemini'), null)
})

test('codex never runs the review controller; its reviewer brief passes', () => {
  assert.ok(checkPrompt('codex', 'Run the review-loop skill as the review controller for one round.'))
  assert.equal(checkPrompt('claude', 'Run the review-loop skill as the review controller for one round.'), null)
  assert.equal(checkPrompt('codex', 'Review this diff and report findings to the controller.'), null)
})
