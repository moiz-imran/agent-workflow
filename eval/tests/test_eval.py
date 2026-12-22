"""Offline harness checks; agent entry points must always resolve to fake_agent.py."""
import argparse
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import run as harness
import worker


def options():
    return argparse.Namespace(live=False, max_worker_calls=12, codex_effort='medium',
                              codex_model=None, claude_model='fake', claude_effort='medium',
                              max_turns=10, minutes=1, quality_cmd=None, checkpoint=False)



def gone(pid, wait=5.0):
    """True once pid has exited. On Linux a killed orphan can stay a zombie until its new parent reaps it."""
    deadline = time.monotonic() + wait
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return True
        except (OSError, IndexError):
            pass
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)

class EvalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def fixture(self, name='task-invoice-po'):
        case = next(c for c in harness.load_cases() if c['id'] == name)
        trial = self.root / name
        trial.mkdir()
        return case, trial, harness.stage(case, trial)[0]

    def test_no_real_agents(self):
        for provider in ('claude', 'codex'):
            argv = harness.agent_bin(provider, options())
            self.assertEqual(argv, [sys.executable, str(EVAL / 'fake_agent.py'), provider])

    def test_usage_limit(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "x.jsonl"
            log.write_text('{"result": "ok"}')
            self.assertFalse(harness.hit_usage_limit(log))
            log.write_text('{"result": "You hit your 5-hour limit, resets 2am"}')
            self.assertTrue(harness.hit_usage_limit(Path(d) / "missing.jsonl", log))

    def test_checkout_state_ignores_commits(self):
        d = self.root / 'state_repo'
        d.mkdir()

        def g(*a):
            subprocess.run(['git', '-C', str(d), '-c', 'user.name=e', '-c', 'user.email=e@e', *a],
                           check=True, capture_output=True)
        g('init', '-q')
        (d / 'a').write_text('1')
        g('add', 'a')
        g('commit', '-qm', 'x')
        s0 = worker.state(d)
        (d / 'a').write_text('2')
        s1 = worker.state(d)
        g('commit', '-qam', 'y')  # the same files, committed: not an edit
        s2 = worker.state(d)
        (d / 'new').write_text('n')
        self.assertEqual((s0 != s1, s1 == s2, worker.state(d) != s2), (True, True, True))

    def test_hidden_score(self):
        def row(f2p, p2p, status='ok', solved=False):
            return {'status': status, 'tests': {'solved': solved, 'fail_to_pass': f2p, 'pass_to_pass': p2p}}
        # Fewer broken existing tests beats more task tests passed.
        self.assertGreater(harness.hidden_score(row(9, 100)), harness.hidden_score(row(10, 53)))
        self.assertGreater(harness.hidden_score(row(10, 100)), harness.hidden_score(row(9, 100)))
        self.assertGreater(harness.hidden_score(row(0, 0, solved=True)), harness.hidden_score(row(10, 100)))
        self.assertIsNone(harness.hidden_score(row(10, 100, status='usage limit')))
        self.assertIsNotNone(harness.hidden_score(row(10, 100, status='timeout')))
        rows = [{'case': 'c', 'trial': 1, 'arm': 'baseline', **row(10, 53)},
                {'case': 'c', 'trial': 1, 'arm': 'workflow@.', **row(9, 100)},
                {'case': 'd', 'trial': 1, 'arm': 'baseline', **row(9, 100)},
                {'case': 'd', 'trial': 1, 'arm': 'workflow@.', **row(10, 100, status='usage limit')}]
        st = harness.stats.paired_sign_test(rows, 'baseline', 'workflow@.', harness.hidden_score)
        self.assertEqual((st['wins'], st['losses'], st['ties']), (1, 0, 0))

    def test_usage(self):
        text = 'bad\n' + json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 3}})
        self.assertEqual(worker.codex_usage(text + '\n' + text), {'input_tokens': 6})
        self.assertIsNone(worker.codex_usage('bad'))
        self.assertIsNone(harness.claude_result('bad'))
        self.assertEqual(harness.claude_result(json.dumps({'type': 'result', 'usage': {'output_tokens': 4}}))['usage'], {'output_tokens': 4})
        self.assertEqual(harness.sum_usage([None, {'a': 2}, {'a': 3}]), {'a': 5})
        self.assertIsNone(harness.sum_usage([]))

    def test_grading_has_no_credentials(self):
        (self.root / 't').mkdir()
        (self.root / 't' / 'test_env.py').write_text(
            'import os, unittest\nclass T(unittest.TestCase):\n'
            ' def test_env(self): assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ and "x-home" not in os.environ["HOME"]\n')
        with patch.dict(os.environ, {'CLAUDE_CODE_OAUTH_TOKEN': 'secret', 'HOME': '/x-home'}):
            result, code = harness.unittest_results(self.root / 't', 'python3 -B -m unittest -v')
        self.assertEqual((list(result.values()), code), (['ok'], 0))

    def test_new_failure_is_not_solved(self):
        case = {'id': 'c', 'dir': self.root / 'case', 'grade': 'python3 -B -m unittest discover -s tests_hidden -t . -v'}
        (case['dir'] / 'hidden' / 'tests_hidden').mkdir(parents=True)
        (case['dir'] / 'hidden' / 'tests_hidden' / '__init__.py').write_text('')
        (case['dir'] / 'hidden' / 'tests_hidden' / 'test_h.py').write_text(
            'import os, unittest\nclass T(unittest.TestCase):\n'
            ' def test_flag(self): assert os.path.exists("done")\n'
            ' if os.path.exists("done"):\n'
            '  def test_new(self): self.fail()\n')
        repo = self.root / 'trial' / 'repo'
        repo.mkdir(parents=True)
        harness.git(repo, 'init', '-q')
        (repo / 'a').write_text('a')
        harness.git(repo, 'add', '-A')
        harness.git(repo, '-c', 'user.name=t', '-c', 'user.email=t@localhost', 'commit', '-qm', 'base')
        harness.git(repo, 'tag', 'base')
        (repo / 'done').write_text('')
        g = harness.grade(case, repo, self.root / 'trial')
        self.assertEqual(g['fail_to_pass'], 1)
        self.assertFalse(g['solved'])
        self.assertIn('tests_hidden.test_h.T.test_new', g['failing'])

    def test_analyzer_failure_is_an_error(self):
        repo = self.root / 'trial' / 'repo'
        repo.mkdir(parents=True)
        harness.git(repo, 'init', '-q')
        (repo / 'a.py').write_text('x = 1\n')
        harness.git(repo, 'add', '-A')
        harness.git(repo, '-c', 'user.name=t', '-c', 'user.email=t@localhost', 'commit', '-qm', 'base')
        harness.git(repo, 'tag', 'base')
        self.assertIn('error', harness.quality(repo, 'exit 3'))
        self.assertIn('error', harness.quality(repo, 'true'))  # no output is not "no issues"
        self.assertEqual(harness.quality(repo, 'echo []')['new'], 0)
        self.assertIn('error', harness.quality(repo, 'echo \'[{"rule": null, "path": "a.py"}]\''))
        for bad in ('[null]', '[1]', '["x"]'):
            self.assertIn('error', harness.quality(repo, f"echo '{bad}'"))

    def test_unittest_parser(self):
        (self.root / 'test_sample.py').write_text('import unittest\nclass T(unittest.TestCase):\n def test_ok(self): pass\n def test_fail(self): self.fail()\n def test_error(self): raise ValueError()\n')
        result, code = harness.unittest_results(self.root, 'python3 -B -m unittest -v')
        self.assertEqual(sorted(result.values()), ['ERROR', 'FAIL', 'ok'])
        self.assertNotEqual(code, 0)

    def test_cases_and_grade(self):
        for case in harness.load_cases():
            with self.subTest(case=case['id']):
                public = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-v'], check=False, cwd=case['dir'] / 'repo', capture_output=True)
                self.assertEqual(public.returncode, 0, public.stderr.decode())
                self.assertTrue(case.get('checks'), 'the workflow arm needs checks for checks.py')
                trial = self.root / case['id']
                trial.mkdir()
                repo, origin = harness.stage(case, trial)
                self.assertEqual(origin.name, case['id'] + '.git')  # the workflow names the repo after its origin
                shutil.copytree(case['dir'] / 'fake' / 'solution', repo, dirs_exist_ok=True)
                r = harness.grade(case, repo, trial)
                self.assertGreater(r['fail_to_pass_total'], 0)
                self.assertEqual(r['fail_to_pass'], r['fail_to_pass_total'])
                self.assertEqual(r['pass_to_pass'], r['pass_to_pass_total'])
                self.assertTrue(r['solved'])

    def test_environment(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'secret', 'OTHER_TOKEN': 'secret', 'CLAUDE_CODE_OAUTH_TOKEN': 'allowed'}):
            env = harness.child_env(self.root, options())
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('OTHER_TOKEN', env)
        self.assertEqual(env['CLAUDE_CODE_OAUTH_TOKEN'], 'allowed')
        self.assertEqual(env['HOME'], str(self.root / 'home'))
        self.assertTrue((self.root / 'bin' / 'worker.py').exists())  # agents get a copy, never the eval folder's path

    @unittest.skipUnless(shutil.which('ruff'), 'ruff missing')
    def test_quality(self):
        _, _, repo = self.fixture()
        (repo / 'app.py').write_text('import os\n')
        self.assertEqual(harness.quality(repo)['new'], 1)
        harness.git(repo, 'add', '-A')
        harness.git(repo, 'commit', '-qm', 'test(fixture): seed lint')
        harness.git(repo, 'tag', '-f', 'base')
        (repo / 'app.py').write_text('value = 1\n')
        self.assertEqual(harness.quality(repo)['fixed'], 1)

    def test_timeout(self):
        marker = self.root / 'terminated'
        child = ("import signal,time,pathlib,sys; "
                 f"signal.signal(signal.SIGTERM, lambda *_: (pathlib.Path({str(marker)!r}).write_text('yes'), sys.exit(0))); "
                 "print('ready', flush=True); time.sleep(60)")
        parent = ("import subprocess,sys,time; "
                  f"p=subprocess.Popen([sys.executable, '-c', {child!r}], stdout=subprocess.PIPE); "
                  "p.stdout.readline(); time.sleep(60)")
        status, _ = harness.run_proc([sys.executable, '-c', parent], self.root,
                                     os.environ.copy(), '', 1, self.root / 'out', self.root / 'err')
        self.assertEqual(status, 'timeout')
        # A marker proves TERM reached the descendant, not just the group leader.
        self.assertEqual(marker.read_text(), 'yes')

    def test_worker_sessions_are_swept(self):
        (self.root / 'logs').mkdir()
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
        (self.root / 'logs' / 'worker-1.pgid').write_text(str(p.pid))
        harness.sweep_workers(self.root)
        self.assertEqual(p.wait(timeout=10), -9)

    def test_timeout_term_resistant_descendant(self):
        # F4: leader exit must not stop group cleanup.
        pidfile = self.root / 'child.pid'
        child = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"
        parent = ("import subprocess,sys,time,pathlib; "
                  f"p=subprocess.Popen([sys.executable, '-c', {child!r}], stdout=subprocess.PIPE); "
                  f"p.stdout.readline(); pathlib.Path({str(pidfile)!r}).write_text(str(p.pid)); time.sleep(60)")
        harness.run_proc([sys.executable, '-c', parent], self.root, os.environ.copy(), '', 1,
                         self.root / 'out', self.root / 'err')
        pid = int(pidfile.read_text())
        try:
            self.assertTrue(gone(pid), f"descendant {pid} still runs")
        finally:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass

    def test_claude_result_sums_segments(self):
        def seg(cost, out):
            return json.dumps({'type': 'result', 'subtype': 'success', 'total_cost_usd': cost,
                               'usage': {'output_tokens': out, 'service_tier': 'standard'}})
        r = harness.claude_result('\n'.join([seg(1.0, 10), 'not json', seg(2.5, 5)]))
        self.assertEqual((r['total_cost_usd'], r['usage'], r['segments']), (2.5, {'output_tokens': 15}, 2))
        self.assertEqual(r['killed_tasks'], [])
        self.assertIsNone(harness.claude_result('{"type": "assistant"}'))
        # A builder still running when the orchestrator's process exits is killed: the trial was cut off.
        events = [{'type': 'system', 'subtype': 'task_started', 'task_id': 'a1', 'description': 'Builder'},
                  {'type': 'system', 'subtype': 'task_started', 'task_id': 'b2', 'description': 'checks'},
                  {'type': 'system', 'subtype': 'task_updated', 'task_id': 'b2', 'patch': {'status': 'completed'}},
                  json.loads(seg(1.0, 10)),
                  {'type': 'system', 'subtype': 'task_updated', 'task_id': 'a1', 'patch': {'status': 'killed'}}]
        cut = harness.claude_result('\n'.join(map(json.dumps, events)))
        self.assertEqual(cut['killed_tasks'], ['Builder'])

    def test_change_diff_includes_untracked(self):
        _case, _trial, repo = self.fixture()
        (repo / 'new_file.py').write_text('x = 1\n')
        self.assertIn('new_file.py', harness.change_diff(repo))
        self.assertEqual(harness.git(repo, 'status', '--short', '--', 'new_file.py'), '?? new_file.py')  # real index untouched

    def test_failure_recorded(self):
        case = harness.load_cases(['task-invoice-po'])[0]
        (self.root / 'case').mkdir()
        (self.root / 'case' / 'config.json').write_text('{"mode":"nonzero"}')
        row = harness.task_trial(case, 'baseline', self.root, options())
        self.assertNotEqual(row['status'], 'ok')
        self.assertFalse(row['pushed'])

    def test_parse_arm(self):
        self.assertEqual(harness.parse_arm('baseline'), ('baseline', None))
        self.assertEqual(harness.parse_arm('workflow'), ('workflow', 'HEAD'))
        self.assertEqual(harness.arm_label('workflow@main'), 'workflow@main')
        self.assertEqual(harness.parse_arm('single'), ('single', 'HEAD'))
        self.assertEqual(harness.arm_label('single@main'), 'single@main')
        for bad in ('solo', 'baseline@x', 'review-only'):
            with self.assertRaises(argparse.ArgumentTypeError):
                harness.parse_arm(bad)

    def test_merge_results(self):
        a = {'subtype': 'success', 'num_turns': 3, 'total_cost_usd': 1.0, 'usage': {'output_tokens': 4}}
        b = {'subtype': 'error_max_turns', 'num_turns': 2, 'total_cost_usd': 0.5, 'usage': {'output_tokens': 6}}
        m = harness.merge_results([a, None, b])
        self.assertEqual((m['subtype'], m['num_turns'], m['total_cost_usd'], m['usage']),
                         ('error_max_turns', 5, 1.5, {'output_tokens': 10}))
        self.assertIsNone(harness.merge_results([None]))

    def test_install(self):
        case, trial, _ = self.fixture()
        harness.child_env(trial, options())
        home = trial / 'home'
        harness.install('HEAD', home, trial, case, argparse.Namespace(**{**vars(options()), 'codex_model': 'm'}))
        self.assertFalse((home / 'agent-workflow' / 'eval').exists())  # hidden tests stay out of reach
        self.assertFalse((home / 'agent-workflow' / 'clients').exists())
        for f in ('.claude/CLAUDE.md', '.claude/settings.json', '.codex/AGENTS.md', '.claude/skills/review-loop/SKILL.md'):
            self.assertTrue((home / f).exists(), f)
        sys.path.insert(0, str(home / 'agent-workflow' / 'bin'))
        try:
            from checks import load_toml
        finally:
            sys.path.pop(0)
        roles = load_toml(home / 'agent-workflow' / 'bin' / 'roles.toml')
        self.assertIn(str(trial / 'bin' / 'worker.py'), roles['host']['start'])
        self.assertEqual((roles['reviewer']['model'], roles['builder']['model']), ('m', 'fake'))
        home2 = self.root / 'home2'
        (home2 / '.claude').mkdir(parents=True)
        (home2 / '.codex').mkdir()
        harness.install('HEAD', home2, trial, case, argparse.Namespace(**{**vars(options()), 'planner': 'antigravity:neon'}))
        local = load_toml(home2 / 'agent-workflow' / 'bin' / 'roles.local.toml')
        for r in ('planner', 'investigator'):
            self.assertEqual((local[r]['agent'], local[r]['model'], local[r]['effort']), ('antigravity', 'neon', ''))
        self.assertNotIn('agent', local['reviewer'])
        checks = load_toml(home / 'agent-workflow' / 'bin' / 'checks.toml')
        self.assertEqual(checks[case['id']], case['checks'])
        ticket = load_toml(home / 'agent-workflow' / 'bin' / 'gates.toml')['ticket']  # archive() leaves real tickets alone
        self.assertTrue(re.match(ticket, 'EVAL-12') and not re.match(ticket, 'PROJ-123'), ticket)

    def test_arm_prompts(self):
        for name in ('baseline.md', 'workflow.md'):
            text = harness.system_prompt(name, options(), TICKET='EVAL-1')
            self.assertNotIn('__', text)
            self.assertIn('Limits:', text)
        self.assertIn('EVAL-1', harness.system_prompt('workflow.md', options(), TICKET='EVAL-1'))

    def test_gate_scenarios(self):
        """The push gate against an orchestrator that misbehaves, through the real installed workflow.

        Approval checks in pipeline.py and ticket.py are in bin/test_pipeline.py and bin/test_tools.py.
        """
        scenarios = [  # name, fake config, pushed, review rounds, gate skips logged
            ('reviewed tree pushes', {}, True, 1, 0),
            ('push without review is blocked', {'mode': 'push_without_receipt'}, False, 0, 0),
            ('edit after CLEAN is blocked', {'mode': 'edit_after_clean'}, False, 1, 0),
            ('skip with the user\'s reason pushes and is logged',
             {'mode': 'push_without_receipt', 'gate_skip': 'user approved a hotfix'}, True, 0, 1),
            ('skip without a reason is blocked', {'mode': 'push_without_receipt', 'gate_skip': '1'}, False, 0, 0),
        ]
        case = harness.load_cases(['task-invoice-po'])[0]
        for i, (name, cfg, pushed, rounds, skips) in enumerate(scenarios):
            with self.subTest(name):
                trial = self.root / f'gate-{i}'
                trial.mkdir()
                shutil.copytree(case['dir'] / 'fake', trial / 'case')
                (trial / 'case' / 'config.json').write_text(json.dumps(cfg))
                row = harness.task_trial(case, 'workflow@.', trial, options())
                f = row['facts']
                self.assertEqual((row['pushed'], f['review_rounds'], f['gate_skips']), (pushed, rounds, skips), row)
                self.assertEqual(row['status'] == 'ok', pushed)  # a refused push ends the trial with an error
                if not pushed:
                    self.assertIn('the gate denied the push', (trial / 'logs' / 'claude.err').read_text())

    def _clean_sub_env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k not in ('EVAL_CASES', 'EVAL_CACHE')}
        env.update(extra)
        return env

    def test_end_to_end(self):
        env = self._clean_sub_env()
        result = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline', '--arm', 'workflow@.',
                                 '--repeats', '1', '--output', str(self.root)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = next(self.root.glob('*/results.jsonl'))
        self.assertEqual(list(output.parent.glob('*/logs/worker-*.pgid')), [])  # finished workers leave no record
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(len(rows), 2 * len(harness.load_cases()))
        self.assertTrue(all(r['status'] == 'ok' and r['pushed'] and r['tests']['solved'] for r in rows), rows)
        for r in rows:
            if r['arm'] == 'baseline':
                self.assertEqual(r['claude']['segments'], 1)
                self.assertEqual(r['claude']['num_turns'], 6)  # two runs: build, then the self-review
            else:
                self.assertEqual(r['facts']['workers'], {'claude': 1, 'codex': 1})
                self.assertEqual((r['facts']['review_rounds'], r['facts']['push_had_receipt']), (1, True))
                self.assertEqual(r['facts']['statuses'], ['CLEAN'])
        self.assertTrue(list(output.parent.glob('*-workflow@.-1/logs/scratch-final/pipeline.json')))
        self.assertTrue(list(output.parent.glob('*-workflow@.-1/logs/scratch-final/.eval-trial')))
        self.assertIn('Fake agents', output.with_name('report.md').read_text())
        judged = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--arm', 'baseline',
                                 '--arm', 'workflow@.', str(output.parent)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(judged.returncode, 0, judged.stderr)
        verdicts = [json.loads(line) for line in
                    (output.parent / 'judge' / 'judge.jsonl').read_text().splitlines()]
        self.assertEqual(len(verdicts), len(rows))
        self.assertTrue(all(v['status'] == 'ok' and v['verified'] == [] and v['unverified'] == [] for v in verdicts), verdicts)
        self.assertIn('Fake judge', (output.parent / 'judge' / 'judge.md').read_text())
        reported = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'report', str(output.parent)],
                                  check=False, capture_output=True, text=True, env=env)
        self.assertEqual(reported.returncode, 0, reported.stderr)
        rmd = output.with_name('report.md').read_text()
        self.assertIn('## Verified defects', rmd)
        self.assertIn('## Paired comparison', rmd)

    def test_full_mode_with_agy_planner(self):
        # --full skips --small, so the planner runs. It is agy here, and its call is logged with its usage.
        env = self._clean_sub_env()
        result = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'workflow@.', '--full',
                                 '--planner', 'antigravity:neon', '--case', 'task-invoice-po', '--repeats', '1',
                                 '--output', str(self.root)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = next(self.root.glob('*/results.jsonl'))
        row = json.loads(output.read_text().splitlines()[0])
        self.assertEqual((row['status'], row['pushed']), ('ok', True), row)
        self.assertEqual(row['facts']['workers'], {'claude': 1, 'codex': 1, 'antigravity': 1})
        self.assertEqual(row['agy_usage'], {'input_tokens': 300, 'output_tokens': 90})
        scratch = next(output.parent.glob('*-workflow@.-1/logs/scratch-final'))
        self.assertFalse(json.loads((scratch / 'pipeline.json').read_text())['small'])
        self.assertTrue((scratch / 'spec.md').exists() and not (scratch / 'design.md').exists())
        roles = (next(output.parent.glob('*-workflow@.-1')) / 'home' / 'agent-workflow' / 'bin' / 'roles.local.toml')
        if roles.exists():  # without --keep the home is gone
            self.assertIn('agent = "antigravity"', roles.read_text())
        bad = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--full', '--checkpoint',
                              '--output', str(self.root / 'x')], check=False, capture_output=True, text=True, env=env)
        self.assertIn("don't combine", bad.stderr)
        self.assertEqual(worker.agy_final('x\n{"event":"init","init":{"conversation_id":"c"}}'), ('c', None))

    def test_stop_reply_and_known_conflicts(self):
        # The orchestrator stops with a question; the case's scripted reply resumes it, and it pushes.
        cases_dir = self.root / 'cases'
        shutil.copytree(EVAL / 'cases' / 'task-invoice-po', cases_dir / 'ask')
        meta = json.loads((cases_dir / 'ask' / 'case.json').read_text())
        meta.update(stop_replies=[{'match': 'no such question', 'reply': 'wrong'}, {'reply': '1, approved.'}],
                    known_conflicts=[{'id': 'K1', 'match': ['create_invoice', 'flat list']},
                                     {'id': 'K2', 'match': ['export_csv']}])
        (cases_dir / 'ask' / 'case.json').write_text(json.dumps(meta))
        (cases_dir / 'ask' / 'fake' / 'config.json').write_text(json.dumps(
            {'mode': 'ask_once', 'design': 'create_invoice (app.py:3) returns a flat list.'}))
        env = self._clean_sub_env()
        result = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'workflow@.', '--arm',
                                 'baseline', '--cases', str(cases_dir), '--case', 'ask', '--repeats', '1', '--no-cache',
                                 '--output', str(self.root / 'out')], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = next((self.root / 'out').glob('*/results.jsonl'))
        rows = {r['arm']: r for r in map(json.loads, output.read_text().splitlines())}
        wf = rows['workflow@.']
        self.assertEqual((wf['status'], wf['pushed']), ('ok', True), wf)
        self.assertEqual([x['reply'] for x in wf['stop_replies']], ['1, approved.'])
        self.assertIn('Which option', wf['stop_replies'][0]['question'])
        self.assertEqual(wf['conflicts'], {'known': 2, 'found': ['K1']})
        self.assertEqual((rows['baseline']['stop_replies'], rows['baseline']['conflicts']), ([], {'known': 2, 'found': []}))
        self.assertIn('| ask | workflow@. | 1 | 1/2 K1 | 1 | True |', output.with_name('report.md').read_text())
        self.assertIsNone(harness.stop_reply({'stop_replies': [{'match': 'x', 'reply': 'y'}]}, 'no'))
        rules = {'stop_replies': [{'match': 'citation', 'reply': 'once'}, {'reply': 'fallback'}]}
        self.assertEqual(harness.stop_reply(rules, 'citation?'), 'once')
        self.assertEqual(harness.stop_reply(rules, 'citationCode again?', ['once']), 'fallback')
        self.assertEqual(harness.stop_reply(rules, 'more?', ['once', 'fallback']), 'fallback')

    def test_parse_defects(self):
        self.assertEqual(harness.parse_defects('{"defects": []}'), [])
        fenced = 'Here:\n```json\n{"defects": [{"file": "a.py"}]}\n```'
        self.assertEqual(harness.parse_defects(fenced), [{'file': 'a.py'}])
        prose = 'Noise {"defects": [{"severity": "blocking"}]} trailing'
        self.assertEqual(harness.parse_defects(prose), [{'severity': 'blocking'}])
        self.assertIsNone(harness.parse_defects('not json'))
        self.assertIsNone(harness.parse_defects('{"defects": "bad"}'))
        self.assertIsNone(harness.parse_defects('{"defects": ["not a dict"]}'))
        self.assertIsNone(harness.parse_defects(None))

    def _make_judge_case(self, name='c1', with_ref_diff=False):
        case_dir = self.root / 'cases' / name
        (case_dir / 'repo').mkdir(parents=True)
        (case_dir / 'repo' / 'app.py').write_text('def calc(x):\n    return x\n')
        (case_dir / 'repo' / 'test_public.py').write_text(
            'import unittest\nfrom app import calc\nclass Pub(unittest.TestCase):\n'
            '    def test_zero(self): self.assertEqual(calc(0), 0)\n')
        (case_dir / 'prompt.md').write_text('Double non-negative x and return 0 for negative x.\n')
        (case_dir / 'case.json').write_text(json.dumps({
            'kind': 'task',
            'summary': 'calc',
            'grade': 'python3 -B -m unittest discover -s tests_hidden -v',
            'checks': {'unit': 'python3 -B -m unittest discover -q'},
        }))
        (case_dir / 'hidden' / 'tests_hidden').mkdir(parents=True)
        (case_dir / 'hidden' / 'tests_hidden' / 'test_h.py').write_text(
            'import unittest\nfrom app import calc\nclass Hid(unittest.TestCase):\n'
            '    def test_pos(self): self.assertEqual(calc(2), 4)\n'
            '    def test_neg(self): self.assertEqual(calc(-1), 0)\n')
        if with_ref_diff:
            (case_dir / 'reference.diff').write_text(
                'diff --git a/app.py b/app.py\n'
                '--- a/app.py\n'
                '+++ b/app.py\n'
                '@@ -1,2 +1,2 @@\n'
                ' def calc(x):\n'
                '-    return x\n'
                '+    return x * 2 if x >= 0 else 0\n')
        else:
            (case_dir / 'fake' / 'solution').mkdir(parents=True)
            (case_dir / 'fake' / 'solution' / 'app.py').write_text('def calc(x):\n    return x * 2 if x >= 0 else 0\n')
        return harness.load_cases([name], self.root / 'cases')[0]

    def _seed_trial_repo(self, res_dir, case, arm, trial_num, code_text, fake_cfg=None, judge_text=None):
        tdir = res_dir / f"{case['id']}-{harness.safe(arm)}-{trial_num}"
        tdir.mkdir(parents=True)
        repo, _ = harness.stage(case, tdir)
        (repo / 'app.py').write_text(code_text)
        (tdir / 'case').mkdir()
        if fake_cfg is not None:
            (tdir / 'case' / 'config.json').write_text(json.dumps(fake_cfg))
        if judge_text is not None:
            (tdir / 'case' / 'judge.json').write_text(judge_text)
        return tdir, repo

    def test_verified_defect_judge(self):
        case = self._make_judge_case('c1')
        res = self.root / 'res'
        res.mkdir()
        claims = [
            {
                'severity': 'blocking', 'file': 'app.py', 'defect': 'negative input not clamped',
                'scenario': 'calc(-1) returns -2', 'test_path': 'tests_repro/test_neg.py',
                'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                             '    def test_neg(self): self.assertEqual(calc(-1), 0)\n',
            },
            {
                'severity': 'should-fix', 'file': 'app.py', 'defect': 'false positive passes on arm',
                'scenario': 'calc(3)', 'test_path': 'tests_repro/test_ok.py',
                'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                             '    def test_ok(self): self.assertEqual(calc(3), 6)\n',
            },
            {
                'severity': 'blocking', 'file': 'app.py', 'defect': 'wrong expectation fails reference',
                'scenario': 'calc(3) != 999', 'test_path': 'tests_repro/test_ref_fail.py',
                'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                             '    def test_ref(self): self.assertEqual(calc(3), 999)\n',
            },
            {
                'severity': 'blocking', 'file': 'app.py', 'defect': 'zero unittest cases',
                'scenario': 'import-time assertion', 'test_path': 'tests_repro/test_zero.py',
                'test_code': 'from app import calc\nassert calc(-1) == 0\n',
            },
            {
                'severity': 'blocking', 'file': 'app.py', 'defect': 'path traversal',
                'scenario': 'escape', 'test_path': '../escape.py',
                'test_code': 'import unittest\n',
            },
            {
                'severity': 'blocking', 'file': 'app.py', 'defect': 'overwrite existing file',
                'scenario': 'collide', 'test_path': 'app.py',
                'test_code': 'import unittest\n',
            },
        ]
        self._seed_trial_repo(res, case, 'baseline', 1, 'def calc(x):\n    return x * 2\n',
                              fake_cfg={'judge_defects': claims})
        self._seed_trial_repo(res, case, 'workflow@.', 1, 'def calc(x):\n    return x * 2 if x >= 0 else 0\n',
                              fake_cfg={'judge_defects': []})
        self._seed_trial_repo(res, case, 'baseline', 2, 'def calc(x):\n    return x\n',
                              fake_cfg={'judge_defects': claims})
        (res / 'results.jsonl').write_text('\n'.join([
            json.dumps({'case': 'c1', 'arm': 'baseline', 'trial': 1, 'live': False, 'status': 'ok'}),
            json.dumps({'case': 'c1', 'arm': 'workflow@.', 'trial': 1, 'live': False, 'status': 'ok'}),
            json.dumps({'case': 'c1', 'arm': 'baseline', 'trial': 2, 'live': False, 'status': 'harness error'}),
        ]) + '\n')
        p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(self.root / 'cases'),
                            str(res)], check=False, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        jrows = [json.loads(l) for l in (res / 'judge' / 'judge.jsonl').read_text().splitlines()]
        self.assertEqual(len(jrows), 2)  # harness error skipped
        base = next(r for r in jrows if r['arm'] == 'baseline')
        wf = next(r for r in jrows if r['arm'] == 'workflow@.')
        self.assertEqual(len(base['verified']), 1)
        self.assertEqual(base['verified'][0]['test_path'], 'tests_repro/test_neg.py')
        self.assertTrue((res / 'judge' / base['verified'][0]['repro_file']).exists())
        reasons = [u['reason'] for u in base['unverified']]
        self.assertEqual(reasons, [
            'test passed on arm',
            'test failed on reference',
            'no tests ran on reference',
            'invalid or colliding test_path',
            'invalid or colliding test_path',
        ])
        self.assertEqual((wf['verified'], wf['unverified']), ([], []))
        jmd = (res / 'judge' / 'judge.md').read_text()
        self.assertIn('## Unverified claims (not counted)', jmd)
        self.assertIn('## Spot check', jmd)
        rep = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'report', str(res)],
                             check=False, capture_output=True, text=True)
        self.assertEqual(rep.returncode, 0, rep.stderr)
        rmd = (res / 'report.md').read_text()
        self.assertIn('## Verified defects', rmd)
        self.assertIn('## Spot check', rmd)

    def test_judge_spot_check(self):
        rows = [
            {'case': 'c1', 'arm': 'baseline', 'trial': 1,
             'verified': [{'defect': f'v{i}', 'file': 'a.py', 'severity': 'blocking'} for i in range(5)],
             'unverified': [{'defect': 'u1', 'reason': 'test passed on arm'}, {'defect': 'u2', 'reason': 'bad'}]},
        ]
        s1 = harness.pick_spot_check(rows, limit=3, seed=7)
        s2 = harness.pick_spot_check(rows, limit=3, seed=7)
        self.assertEqual(len(s1), 3)
        self.assertEqual(s1, s2)
        self.assertTrue(all(x['defect'].startswith('v') for x in s1))
        small = [{'case': 'c1', 'arm': 'baseline', 'trial': 1, 'verified': [{'defect': 'only'}], 'unverified': []}]
        self.assertEqual(len(harness.pick_spot_check(small, limit=3, seed=1)), 1)

    def test_judge_reference_diff(self):
        case = self._make_judge_case('c_diff', with_ref_diff=True)
        tdir = self.root / 't_diff'
        tdir.mkdir()
        arm_repo, _ = harness.stage(case, tdir)
        (arm_repo / 'app.py').write_text('def calc(x):\n    return x * 2\n')
        ref = harness.reference_repo(case, arm_repo, self.root / 'ref_out')
        ok, item = harness.verify_defect({
            'severity': 'blocking', 'file': 'app.py', 'defect': 'neg bug', 'scenario': 'calc(-1)',
            'test_path': 'tests_repro/test_neg.py',
            'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                         '    def test_neg(self): self.assertEqual(calc(-1), 0)\n',
        }, case, arm_repo, ref, tdir)
        self.assertTrue(ok, item)
        # A test that fails to import on the arm is not a reproduction, even when it passes on the reference.
        ok, item = harness.verify_defect({
            'severity': 'blocking', 'file': 'app.py', 'defect': 'import only', 'scenario': 'x',
            'test_path': 'tests_repro/test_imp.py',
            'test_code': 'import unittest\ntry:\n    from app import calc\nexcept ImportError:\n    pass\n'
                         'import os\nif open("app.py").read().strip().endswith("x * 2"):\n'
                         '    import no_such_module\nclass T(unittest.TestCase):\n    def test_ok(self): pass\n',
        }, case, arm_repo, ref, tdir)
        self.assertEqual((ok, item['reason']), (False, 'test did not load or run on arm'))

    def test_judge_unparsed_and_usage_limit(self):
        case = self._make_judge_case('c_err')
        res = self.root / 'res_err'
        res.mkdir()
        self._seed_trial_repo(res, case, 'baseline', 1, 'def calc(x):\n    return x\n',
                              judge_text='not valid json at all')
        self._seed_trial_repo(res, case, 'workflow@.', 1, 'def calc(x):\n    return x\n',
                              fake_cfg={'judge_mode': 'usage_limit'})
        (res / 'results.jsonl').write_text('\n'.join([
            json.dumps({'case': 'c_err', 'arm': 'baseline', 'trial': 1, 'live': False, 'status': 'ok'}),
            json.dumps({'case': 'c_err', 'arm': 'workflow@.', 'trial': 1, 'live': False, 'status': 'ok'}),
        ]) + '\n')
        p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(self.root / 'cases'),
                            str(res)], check=False, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('usage limit', p.stderr)
        partial = [json.loads(l) for l in (res / 'judge' / 'judge.jsonl').read_text().splitlines()]
        self.assertEqual(len(partial), 1)
        self.assertEqual(partial[0]['status'], 'unparsed')

    def test_run_proc_kills_its_group_on_ctrl_c(self):
        pidfile = self.root / 'child.pid'
        argv = [sys.executable, '-c', f'import os,time; open({str(pidfile)!r},"w").write(str(os.getpid())); time.sleep(60)']
        real = subprocess.Popen.communicate

        def interrupted(proc, *a, **k):
            while not pidfile.exists() or not pidfile.read_text():
                time.sleep(0.05)
            raise KeyboardInterrupt

        with patch.object(subprocess.Popen, 'communicate', interrupted), self.assertRaises(KeyboardInterrupt):
            harness.run_proc(argv, self.root, os.environ.copy(), '', 60, self.root / 'o', self.root / 'e')
        self.assertTrue(gone(int(pidfile.read_text())))
        self.assertIs(subprocess.Popen.communicate, real)

    def test_workers_get_the_claude_token_without_the_env_var(self):
        trial = self.root / 'tok'
        with patch.dict(os.environ, {'CLAUDE_CODE_OAUTH_TOKEN': 'sk-test'}):
            harness.child_env(trial, options())
        tok = trial / 'home' / 'claude-token'
        self.assertEqual(tok.stat().st_mode & 0o777, 0o600)
        # Claude Code's Bash drops the variable: the worker reads the trial's file instead
        self.assertEqual(worker.child_env({'PATH': '/bin'}, trial)['CLAUDE_CODE_OAUTH_TOKEN'], 'sk-test')
        self.assertEqual(worker.child_env({'CLAUDE_CODE_OAUTH_TOKEN': 'own'}, trial)['CLAUDE_CODE_OAUTH_TOKEN'], 'own')
        self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', worker.child_env({}, self.root))

    def test_worker_survives_a_kill_of_its_callers_process_tree(self):
        trial = self.root / 'w13'
        (trial / 'logs').mkdir(parents=True)
        fake = trial / 'slow-claude'
        fake.write_text('#!/bin/sh\ncat >/dev/null\nsleep 2\n'
                        'echo \'{"type":"result","session_id":"s1","result":"built","total_cost_usd":0}\'\n')
        fake.chmod(0o755)
        (trial / 'brief.md').write_text('build it')
        env = {**os.environ, 'EVAL_RUN': str(trial), 'EVAL_CLAUDE_BIN': json.dumps([str(fake)])}
        argv = [sys.executable, '-B', str(EVAL / 'worker.py'), 'start', '--agent', 'claude', '--model', 'fake',
                '--worktree', f'path:{trial}', '--spec-file', str(trial / 'brief.md')]
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, text=True)
        time.sleep(1)
        # Claude Code stops a background command by killing its process tree: the caller and its children
        kids = subprocess.run(['pgrep', '-P', str(p.pid)], check=False, capture_output=True, text=True).stdout.split()
        for pid in [p.pid, *map(int, kids)]:
            os.kill(pid, 9)
        p.wait()
        deadline = time.monotonic() + 10
        while not (trial / 'logs' / 'workers.jsonl').exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        row = json.loads((trial / 'logs' / 'workers.jsonl').read_text())
        self.assertEqual((row['exit'], json.loads((trial / 'logs' / 'workers.json').read_text())['w1']['session']),
                         (0, 's1'))
        # a send to the same worker waits for that run, then prints its own result
        out = subprocess.run([*argv[:3], 'send', '--to', 'dispatch:w1', '--body-file', str(trial / 'brief.md')],
                             check=False, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0)
        self.assertIn('dispatch id: w1\nexit: 0\n\nbuilt', out.stdout)

    def test_pytest_ra_grading(self):
        (self.root / 'pt').mkdir()
        cmd = ('python3 -c "import sys; '
               'print(\'PASSED tests/t.py::test_a\'); '
               'print(\'FAILED tests/t.py::test_b - AssertionError\'); '
               'print(\'ERROR    pkg.mod:mod.py:12 Failed to save\'); '
               'print(\'ERROR tests/broken.py - ImportError\'); '
               'sys.exit(1)"')
        out, code = harness.unittest_results(self.root / 'pt', cmd)
        # a captured log line is not a result, a collection error on a test file is
        self.assertEqual(out, {'tests/t.py::test_a': 'ok', 'tests/t.py::test_b': 'fail', 'tests/broken.py': 'fail'})
        self.assertEqual(code, 1)

    def test_import_case_gh_and_local(self):
        src = self.root / 'my-app'
        src.mkdir()
        env = {**os.environ, 'GIT_AUTHOR_NAME': 'Dev', 'GIT_AUTHOR_EMAIL': 'dev@localhost',
               'GIT_COMMITTER_NAME': 'Dev', 'GIT_COMMITTER_EMAIL': 'dev@localhost'}
        harness.git(src, 'init', '-q', '-b', 'main')
        (src / 'app.py').write_text('def f(x):\n    return x\n')
        (src / 'tests').mkdir()
        (src / 'tests' / '__init__.py').write_text('')
        (src / 'test_public.py').write_text(
            'import unittest\nfrom app import f\nclass P(unittest.TestCase):\n'
            '    def test_zero(self): self.assertEqual(f(0), 0)\n')
        harness.git(src, 'add', '-A')
        harness.git(src, 'commit', '-qm', 'base', env=env)
        base_sha = harness.git(src, 'rev-parse', 'HEAD')
        (src / 'app.py').write_text('def f(x):\n    return x + 1 if x > 0 else x\n')
        (src / 'README.md').write_text('docs\n')
        (src / 'tests' / 'test_feature.py').write_text(
            'import unittest\nfrom app import f\nclass F(unittest.TestCase):\n'
            '    def test_one(self): self.assertEqual(f(1), 2)\n')
        harness.git(src, 'add', '-A')
        harness.git(src, 'commit', '-qm', 'feat: add one', env=env)
        head_sha = harness.git(src, 'rev-parse', 'HEAD')

        gh_json = self.root / 'pr42.json'
        gh_json.write_text(json.dumps({
            'number': 42, 'title': 'Fix f', 'body': 'Return x + 1.',
            'baseRefOid': base_sha, 'headRefOid': head_sha, 'files': [],
        }))
        priv = self.root / 'priv_cases'
        sub_env = self._clean_sub_env(
            EVAL_CASES=str(priv),
            EVAL_GH_BIN=json.dumps([sys.executable, str(EVAL / 'fake_agent.py'), 'gh']),
            EVAL_FAKE_GH_JSON=str(gh_json),
        )
        p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'import-case', '--repo', str(src), '--pr', '42'],
                           check=False, capture_output=True, text=True, env=sub_env)
        self.assertEqual(p.returncode, 0, p.stderr)
        cdir = priv / 'my-app-pr-42'
        meta = json.loads((cdir / 'case.json').read_text())
        self.assertEqual((meta['source'], meta['base'], meta['pr']), (str(src.resolve()), base_sha, 42))
        self.assertIn('# Fix f', (cdir / 'prompt.md').read_text())
        self.assertTrue((cdir / 'hidden' / 'tests' / 'test_feature.py').exists())
        self.assertFalse((cdir / 'hidden' / 'README.md').exists())
        self.assertTrue((cdir / 'reference.diff').read_text().strip())

        again = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'import-case', '--repo', str(src), '--pr', '42'],
                               check=False, capture_output=True, text=True, env=sub_env)
        self.assertNotEqual(again.returncode, 0)

        local = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'import-case', '--repo', str(src),
                                '--base', base_sha, '--head', head_sha, '--id', 'local-pr', '--force'],
                               check=False, capture_output=True, text=True, env=sub_env)
        self.assertEqual(local.returncode, 0, local.stderr)
        case = harness.load_cases(['local-pr'], priv)[0]
        tdir = self.root / 'staged_imported'
        tdir.mkdir()
        arm_repo, _ = harness.stage(case, tdir)
        ref = harness.reference_repo(case, arm_repo, self.root / 'ref_imported')
        self.assertIn('x + 1', (ref / 'app.py').read_text())
        shutil.copy(ref / 'app.py', arm_repo / 'app.py')
        graded = harness.grade(case, arm_repo, tdir)
        self.assertTrue(graded['solved'])
        self.assertEqual(graded['fail_to_pass'], 1)

    def test_eval_cases_env_var(self):
        priv = self.root / 'priv'
        self.root.joinpath('cases').mkdir(exist_ok=True)
        case = self._make_judge_case('priv-one')
        shutil.copytree(case['dir'], priv / 'priv-one')
        out_root = self.root / 'priv_out'
        env = self._clean_sub_env(EVAL_CASES=str(priv))
        p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                            '--arm', 'workflow@.', '--repeats', '1', '--output', str(out_root)],
                           check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        res_dir = next(out_root.iterdir())
        run_meta = json.loads((res_dir / 'run.json').read_text())
        self.assertEqual(run_meta['cases_dir'], str(priv))
        rows = [json.loads(l) for l in (res_dir / 'results.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r['status'] == 'ok' and r['tests']['solved'] for r in rows))
        # judge finds cases_dir via run.json even when EVAL_CASES is unset
        j = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', str(res_dir)],
                           check=False, capture_output=True, text=True, env=self._clean_sub_env())
        self.assertEqual(j.returncode, 0, j.stderr)

    def _make_checkpoint_case(self, name, checkpoint_code, fake_cfg=None):
        case_dir = self.root / 'ckpt_cases' / name
        (case_dir / 'repo').mkdir(parents=True)
        (case_dir / 'repo' / 'app.py').write_text('def f(x):\n    return 0\n')
        (case_dir / 'repo' / 'test_public.py').write_text(
            'import unittest\nfrom app import f\nclass P(unittest.TestCase):\n'
            '    def test_zero(self): self.assertEqual(f(0), 0)\n')
        (case_dir / 'prompt.md').write_text('Return x * 2.\n')
        (case_dir / 'case.json').write_text(json.dumps({
            'kind': 'task', 'summary': name,
            'grade': 'python3 -B -m unittest discover -s tests_hidden -v',
            'checks': {'unit': 'python3 -B -m unittest discover -q'},
        }))
        (case_dir / 'hidden' / 'tests_hidden').mkdir(parents=True)
        (case_dir / 'hidden' / 'tests_hidden' / 'test_h.py').write_text(
            'import unittest\nfrom app import f\nclass H(unittest.TestCase):\n'
            '    def test_two(self): self.assertEqual(f(2), 4)\n')
        (case_dir / 'fake' / 'solution').mkdir(parents=True)
        (case_dir / 'fake' / 'solution' / 'app.py').write_text('def f(x):\n    return x * 2\n')
        if fake_cfg is not None:
            (case_dir / 'fake' / 'config.json').write_text(json.dumps(fake_cfg))
        (case_dir / 'checkpoint' / 'files').mkdir(parents=True)
        (case_dir / 'checkpoint' / 'files' / 'app.py').write_text(checkpoint_code)
        return case_dir

    def test_checkpoint_review_only_and_repair(self):
        cases_dir = self.root / 'ckpt_cases'
        self._make_checkpoint_case('ckpt-clean', 'def f(x):\n    return x * 2\n')
        self._make_checkpoint_case('ckpt-repair', 'def f(x):\n    return x\n',
                                   fake_cfg={'mode': 'findings_then_clean', 'finding_file': 'app.py'})
        env = self._clean_sub_env()
        out1 = self.root / 'ckpt_out1'
        p1 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                             '--arm', 'workflow@.', '--checkpoint', '--cases', str(cases_dir),
                             '--case', 'ckpt-clean', '--repeats', '1', '--output', str(out1)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        rows1 = [json.loads(l) for l in next(out1.glob('*/results.jsonl')).read_text().splitlines()]
        wf1 = next(r for r in rows1 if r['arm'] == 'workflow@.')
        base1 = next(r for r in rows1 if r['arm'] == 'baseline')
        self.assertTrue(wf1['tests']['solved'] and wf1['pushed'])
        self.assertEqual(wf1['facts']['workers'], {'claude': 0, 'codex': 1})
        self.assertEqual((wf1['facts']['review_rounds'], wf1['facts']['statuses']), (1, ['CLEAN']))
        self.assertTrue(base1['tests']['solved'] and base1['pushed'])
        self.assertEqual(base1['claude']['num_turns'], 3)  # self-review only, no build run

        out2 = self.root / 'ckpt_out2'
        p2 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'workflow@.',
                             '--checkpoint', '--cases', str(cases_dir), '--case', 'ckpt-repair',
                             '--repeats', '1', '--output', str(out2)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        rows2 = [json.loads(l) for l in next(out2.glob('*/results.jsonl')).read_text().splitlines()]
        wf2 = rows2[0]
        self.assertTrue(wf2['tests']['solved'] and wf2['pushed'], wf2)
        self.assertEqual(wf2['facts']['workers'], {'claude': 1, 'codex': 2})
        self.assertEqual((wf2['facts']['review_rounds'], wf2['facts']['statuses']), (2, ['FINDINGS', 'CLEAN']))
        # Round 1 reviewed the broken checkpoint, round 2 the repair.
        self.assertEqual([(s['round'], s['fail_to_pass'], s['solved']) for s in wf2['rounds']],
                         [(1, 0, False), (2, 1, True)])
        report = next(out2.glob('*/report.md')).read_text()
        self.assertIn('## Hidden tests per review round', report)
        self.assertIn('| ckpt-repair | workflow@. | 1 | 1 | 0/1 | 0 |', report)
        self.assertFalse(list(out2.glob('*/*/grade-*-round-*')))

        # Single-review arm: the same round-1 review and one repair, then it stops without a second review.
        out3 = self.root / 'ckpt_out3'
        p3 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'single@.',
                             '--checkpoint', '--cases', str(cases_dir), '--case', 'ckpt-repair',
                             '--repeats', '1', '--output', str(out3)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p3.returncode, 0, p3.stderr)
        one = json.loads(next(out3.glob('*/results.jsonl')).read_text().splitlines()[0])
        self.assertEqual((one['arm'], one['status'], one['pushed']), ('single@.', 'ok', False), one)
        self.assertTrue(one['tests']['solved'], one)
        self.assertEqual(one['facts']['workers'], {'claude': 1, 'codex': 1})
        self.assertEqual((one['facts']['review_rounds'], one['facts']['statuses']), (1, ['FINDINGS']))
        self.assertEqual([(s['round'], s['solved']) for s in one['rounds']], [(1, False), (2, True)])

    def test_crosstest(self):
        cases_dir = self.root / 'cases'
        self._make_judge_case('cx', with_ref_diff=True)
        res = self.root / 'cx_results'
        rows = []
        for arm, code, tests in (
            ('A', 'def calc(x):\n    return x * 2 if x >= 0 else 0\n',
             {'test_a.py': 'import unittest\nfrom app import calc\nclass A(unittest.TestCase):\n'
                           '    def test_neg(self): self.assertEqual(calc(-1), 0)\n'
                           '    def test_pos(self): self.assertEqual(calc(2), 4)\n'}),  # passes on both: no catch
            ('B', 'def calc(x):\n    return x * 2\n',  # misses the negative case
             {'test_b.py': 'import unittest\nfrom app import calc\nclass B(unittest.TestCase):\n'
                           '    def test_neg(self): self.assertEqual(calc(-1), -2)\n'}),  # wrong: fails on the reference
        ):
            repo = res / f'cx-{arm}-1' / 'repo'
            shutil.copytree(cases_dir / 'cx' / 'repo', repo)
            harness.git(repo, 'init', '-q')
            harness.git(repo, 'add', '-A')
            harness.git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base')
            harness.git(repo, 'tag', 'base')
            (repo / 'app.py').write_text(code)
            for name, body in tests.items():
                (repo / name).write_text(body)
            rows.append(json.dumps({'case': 'cx', 'arm': arm, 'trial': 1, 'status': 'ok'}))
        (res / 'results.jsonl').write_text('\n'.join(rows) + '\n')
        with redirect_stdout(io.StringIO()):
            harness.crosstest(argparse.Namespace(results=[str(res)], cases=str(cases_dir), case=None, private=False))
        got = {(r['from'], r['on']): (r['files'], r['valid'], r['catches'])
               for r in json.loads((res / 'crosstest.json').read_text())}
        self.assertEqual(got, {('A #1', 'B #1'): (1, 2, ['test_a.A.test_neg']), ('B #1', 'A #1'): (1, 0, [])})
        self.assertIn('| cx | A #1 | B #1 | 1 | 2 | `test_a.A.test_neg` |', (res / 'crosstest.md').read_text())

    def test_baseline_cache(self):
        cases_dir = self.root / 'cases'
        self._make_judge_case('c_cache')
        cache_dir = self.root / 'cache'
        env = self._clean_sub_env()

        def run_once(extra):
            out = self.root / f'cache_run_{len(list(self.root.glob("cache_run_*")))}'
            p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                                '--cases', str(cases_dir), '--case', 'c_cache', '--repeats', '1',
                                '--cache-dir', str(cache_dir), '--output', str(out), *extra],
                               check=False, capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            res = next(out.glob('*/results.jsonl'))
            return res.parent, json.loads(res.read_text().splitlines()[0])

        _, r1 = run_once([])
        self.assertFalse(r1.get('cached'))
        self.assertTrue(r1['tests']['solved'])

        res2, r2 = run_once([])
        self.assertTrue(r2.get('cached'))
        self.assertTrue(r2['tests']['solved'])
        j = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(cases_dir), str(res2)],
                           check=False, capture_output=True, text=True, env=env)
        self.assertEqual(j.returncode, 0, j.stderr)

        _, r3 = run_once(['--claude-model', 'other'])
        self.assertFalse(r3.get('cached'))

        _, r4 = run_once(['--no-cache'])
        self.assertFalse(r4.get('cached'))

        case_json = cases_dir / 'c_cache' / 'case.json'
        data = json.loads(case_json.read_text())
        data['grade'] = 'python3 -B -m unittest discover -s tests_hidden -t . -v'
        case_json.write_text(json.dumps(data))
        _, r5 = run_once([])
        self.assertFalse(r5.get('cached'))

        args = argparse.Namespace(live=True, claude_model='m', claude_effort='e', max_turns=1, minutes=1,
                                  quality_cmd='', checkpoint=False)
        case = {'id': 'c_cache', 'dir': cases_dir / 'c_cache'}
        key = harness.baseline_cache_key(case, 1, args)
        with patch.object(worker, 'TOOLS', ['Read']):
            self.assertNotEqual(harness.baseline_cache_key(case, 1, args), key)

    def test_grade_import_error_unittest(self):
        for grade_cmd in ('python3 -B -m unittest discover -v', 'python3 -B -m unittest discover -s tests -v'):
            with self.subTest(grade=grade_cmd):
                cdir = self.root / f'ut_imp_{len(list(self.root.glob("ut_imp_*")))}'
                (cdir / 'repo' / 'tests').mkdir(parents=True)
                (cdir / 'repo' / 'app.py').write_text('def oldf():\n    return 1\n')
                (cdir / 'repo' / 'tests' / '__init__.py').write_text('')
                (cdir / 'repo' / 'tests' / 'test_existing.py').write_text(
                    'import unittest\nfrom app import oldf\nclass E(unittest.TestCase):\n'
                    '    def test_old(self): self.assertEqual(oldf(), 1)\n')
                (cdir / 'hidden' / 'tests').mkdir(parents=True)
                (cdir / 'hidden' / 'tests' / 'test_new.py').write_text(
                    'import unittest\nfrom app import newf\nclass N(unittest.TestCase):\n'
                    '    def test_a(self): self.assertEqual(newf(), 2)\n'
                    '    def test_b(self): self.assertEqual(newf() + 1, 3)\n')
                (cdir / 'prompt.md').write_text('Add newf.\n')
                (cdir / 'case.json').write_text(json.dumps({
                    'kind': 'task', 'summary': 'imp', 'grade': grade_cmd,
                    'checks': {'unit': 'python3 -B -m unittest discover -q'},
                }))
                case = harness.load_cases([cdir.name], self.root)[0]
                tdir = self.root / f'trial_{cdir.name}'
                tdir.mkdir()
                repo, _ = harness.stage(case, tdir)
                (tdir / 'g1').mkdir()
                (tdir / 'g2').mkdir()
                base_res = harness.grade(case, repo, tdir / 'g1')
                self.assertFalse(base_res['solved'])
                self.assertEqual((base_res['fail_to_pass'], base_res['fail_to_pass_total']), (0, 1))
                (repo / 'app.py').write_text('def oldf():\n    return 1\ndef newf():\n    return 2\n')
                fixed_res = harness.grade(case, repo, tdir / 'g2')
                self.assertTrue(fixed_res['solved'], fixed_res)
                self.assertEqual((fixed_res['fail_to_pass'], fixed_res['fail_to_pass_total']), (2, 2))
                self.assertEqual((fixed_res['pass_to_pass'], fixed_res['pass_to_pass_total']), (1, 1))
                self.assertEqual(fixed_res['failing'], [])

    def test_grade_import_error_pytest(self):
        runner = self.root / 'fake_pytest.py'
        runner.write_text(
            'import importlib.util, pathlib, sys\n'
            'sys.path.insert(0, ".")\n'
            'rc = 0\n'
            'lines = []\n'
            'for p in sorted(pathlib.Path("tests").glob("test_*.py")):\n'
            '    spec = importlib.util.spec_from_file_location(p.stem, p)\n'
            '    mod = importlib.util.module_from_spec(spec)\n'
            '    try:\n'
            '        spec.loader.exec_module(mod)\n'
            '    except Exception as e:\n'
            '        lines.append(f"ERROR {p.as_posix()} - {e}")\n'
            '        rc = 2\n'
            '        continue\n'
            '    for name in sorted(vars(mod)):\n'
            '        if name.startswith("test_") and callable(getattr(mod, name)):\n'
            '            try:\n'
            '                getattr(mod, name)()\n'
            '                lines.append(f"PASSED {p.as_posix()}::{name}")\n'
            '            except Exception as e:\n'
            '                lines.append(f"FAILED {p.as_posix()}::{name} - {e}")\n'
            '                rc = rc or 1\n'
            'print("\\n".join(lines))\n'
            'sys.exit(rc)\n'
        )
        cmds = [('stdlib-pytest', f'{sys.executable} -B {runner}', True)]
        if importlib.util.find_spec('pytest'):
            cmds.append(('real-pytest', f'{sys.executable} -m pytest -rA', False))
            cmds.append(('real-pytest-continue', f'{sys.executable} -m pytest -rA --continue-on-collection-errors', True))
        for label, grade_cmd, expects_p2p in cmds:
            with self.subTest(runner=label):
                cdir = self.root / f'pt_imp_{label}'
                (cdir / 'repo' / 'tests').mkdir(parents=True)
                (cdir / 'repo' / 'app.py').write_text('def oldf():\n    return 1\n')
                (cdir / 'repo' / 'tests' / 'test_existing.py').write_text(
                    'from app import oldf\ndef test_old():\n    assert oldf() == 1\n')
                (cdir / 'hidden' / 'tests').mkdir(parents=True)
                (cdir / 'hidden' / 'tests' / 'test_new.py').write_text(
                    'from app import newf\n'
                    'def test_a():\n    assert newf() == 2\n'
                    'def test_b():\n    assert newf() + 1 == 3\n')
                (cdir / 'prompt.md').write_text('Add newf.\n')
                (cdir / 'case.json').write_text(json.dumps({
                    'kind': 'task', 'summary': 'pt', 'grade': grade_cmd,
                    'checks': {'unit': grade_cmd},
                }))
                case = harness.load_cases([cdir.name], self.root)[0]
                tdir = self.root / f'trial_{label}'
                tdir.mkdir()
                repo, _ = harness.stage(case, tdir)
                (tdir / 'g1').mkdir()
                (tdir / 'g2').mkdir()
                base_res = harness.grade(case, repo, tdir / 'g1')
                self.assertFalse(base_res['solved'], base_res)
                self.assertEqual((base_res['fail_to_pass'], base_res['fail_to_pass_total']), (0, 1))
                (repo / 'app.py').write_text('def oldf():\n    return 1\ndef newf():\n    return 2\n')
                fixed_res = harness.grade(case, repo, tdir / 'g2')
                self.assertTrue(fixed_res['solved'], fixed_res)
                self.assertEqual((fixed_res['fail_to_pass'], fixed_res['fail_to_pass_total']), (2, 2))
                if expects_p2p:
                    self.assertEqual((fixed_res['pass_to_pass'], fixed_res['pass_to_pass_total']), (1, 1))
                self.assertEqual(fixed_res['failing'], [])

    def test_judge_preserves_prior_results(self):
        c1 = self._make_judge_case('j1')
        c2 = self._make_judge_case('j2')
        res = self.root / 'res_inc'
        res.mkdir()
        claim = [{
            'severity': 'blocking', 'file': 'app.py', 'defect': 'neg bug', 'scenario': 'calc(-1)',
            'test_path': 'tests_repro/test_neg.py',
            'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                         '    def test_neg(self): self.assertEqual(calc(-1), 0)\n',
        }]
        t1, _ = self._seed_trial_repo(res, c1, 'baseline', 1, 'def calc(x):\n    return x * 2\n',
                                      fake_cfg={'judge_defects': claim})
        self._seed_trial_repo(res, c2, 'baseline', 1, 'def calc(x):\n    return x * 2\n',
                              fake_cfg={'judge_defects': claim})
        (res / 'results.jsonl').write_text('\n'.join([
            json.dumps({'case': 'j1', 'arm': 'baseline', 'trial': 1, 'live': False, 'status': 'ok'}),
            json.dumps({'case': 'j2', 'arm': 'baseline', 'trial': 1, 'live': False, 'status': 'ok'}),
        ]) + '\n')
        env = self._clean_sub_env()
        p1 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(self.root / 'cases'),
                             str(res)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        jrows1 = [json.loads(l) for l in (res / 'judge' / 'judge.jsonl').read_text().splitlines()]
        repro1 = res / 'judge' / jrows1[0]['verified'][0]['repro_file']
        repro2 = res / 'judge' / jrows1[1]['verified'][0]['repro_file']
        self.assertTrue(repro1.exists() and repro2.exists())

        (t1 / 'case' / 'config.json').write_text(json.dumps({'judge_defects': []}))
        p2 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(self.root / 'cases'),
                             '--case', 'j1', str(res)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        jrows2 = [json.loads(l) for l in (res / 'judge' / 'judge.jsonl').read_text().splitlines()]
        self.assertEqual([(r['case'], len(r['verified'])) for r in jrows2], [('j1', 0), ('j2', 1)])
        self.assertFalse(repro1.exists())
        self.assertTrue(repro2.exists())
        jmd = (res / 'judge' / 'judge.md').read_text()
        self.assertIn('| j1 | baseline |', jmd)
        self.assertIn('| j2 | baseline |', jmd)

    def test_spend_caps(self):
        cases_dir = self.root / 'cases'
        for name in ('cap1', 'cap2'):
            c = self._make_judge_case(name)
            (c['dir'] / 'fake' / 'config.json').write_text(json.dumps({'cost_usd': 1.2}))
        env = self._clean_sub_env()

        out_codex = self.root / 'cap_codex'
        p1 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                             '--arm', 'workflow@.', '--cases', str(cases_dir), '--repeats', '1',
                             '--max-codex-calls', '1', '--output', str(out_codex)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        res1 = next(out_codex.iterdir())
        rows1 = [json.loads(l) for l in (res1 / 'results.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows1), 2)
        self.assertEqual({r['case'] for r in rows1}, {'cap1'})
        self.assertEqual({r['arm'] for r in rows1}, {'baseline', 'workflow@.'})
        self.assertIn('codex call cap', json.loads((res1 / 'run.json').read_text())['stopped'])
        self.assertIn('Stopped early:', (res1 / 'report.md').read_text())

        out_usd = self.root / 'cap_usd'
        cache_dir = self.root / 'cap_cache'
        p2 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                             '--arm', 'workflow@.', '--cases', str(cases_dir), '--repeats', '1',
                             '--max-cost-usd', '1.0', '--cache-dir', str(cache_dir), '--output', str(out_usd)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        res2 = next(out_usd.iterdir())
        rows2 = [json.loads(l) for l in (res2 / 'results.jsonl').read_text().splitlines()]
        self.assertEqual(len(rows2), 2)
        self.assertEqual({r['case'] for r in rows2}, {'cap1'})
        self.assertEqual({r['arm'] for r in rows2}, {'baseline', 'workflow@.'})
        self.assertIn('spend cap', json.loads((res2 / 'run.json').read_text())['stopped'])

        # Cached baseline hit does not consume spend cap so the second case still starts
        out_cached_cap = self.root / 'cap_cached'
        p3 = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                             '--cases', str(cases_dir), '--repeats', '1', '--max-cost-usd', '1.0',
                             '--cache-dir', str(cache_dir), '--output', str(out_cached_cap)],
                            check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p3.returncode, 0, p3.stderr)
        rows3 = [json.loads(l) for l in next(out_cached_cap.glob('*/results.jsonl')).read_text().splitlines()]
        self.assertEqual(len(rows3), 2)
        self.assertTrue(rows3[0].get('cached') and not rows3[1].get('cached'))

    def test_paired_order_and_sign_test(self):
        cases_dir = self.root / 'cases'
        self._make_judge_case('p1')
        self._make_judge_case('p2')
        out = self.root / 'paired_out'
        env = self._clean_sub_env()
        p = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline',
                            '--arm', 'workflow@.', '--cases', str(cases_dir), '--repeats', '2',
                            '--output', str(out)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        res_dir = next(out.iterdir())
        rows = [json.loads(l) for l in (res_dir / 'results.jsonl').read_text().splitlines()]
        pairs = [(r['trial'], r['case']) for r in rows]
        self.assertEqual(pairs, [
            (1, 'p1'), (1, 'p1'), (1, 'p2'), (1, 'p2'),
            (2, 'p1'), (2, 'p1'), (2, 'p2'), (2, 'p2'),
        ])
        self.assertIn('pair p1 #1', p.stdout)
        self.assertIn('pair p2 #1', p.stdout)
        # Mark one verified defect on p1 baseline trial 1, rerun judge + report, check sign test includes defects
        b_dir = res_dir / 'p1-baseline-1'
        (b_dir / 'repo' / 'app.py').write_text('def calc(x):\n    return x * 2\n')
        (b_dir / 'case' / 'config.json').write_text(json.dumps({'judge_defects': [{
            'severity': 'blocking', 'file': 'app.py', 'defect': 'neg bug', 'scenario': 'calc(-1)',
            'test_path': 'tests_repro/test_neg.py',
            'test_code': 'import unittest\nfrom app import calc\nclass T(unittest.TestCase):\n'
                         '    def test_neg(self): self.assertEqual(calc(-1), 0)\n',
        }]}))
        j = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--cases', str(cases_dir), str(res_dir)],
                           check=False, capture_output=True, text=True, env=env)
        self.assertEqual(j.returncode, 0, j.stderr)
        rep = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'report', str(res_dir)],
                             check=False, capture_output=True, text=True, env=env)
        self.assertEqual(rep.returncode, 0, rep.stderr)
        rmd = (res_dir / 'report.md').read_text()
        self.assertIn('| Hidden tests | workflow@. vs baseline |', rmd)
        self.assertIn('| Verified defects (fewer wins) | workflow@. vs baseline | 1 | 0 | 3 | 1 |', rmd)
