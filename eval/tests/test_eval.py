"""Offline harness checks; agent entry points must always resolve to fake_agent.py."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import run as harness
import worker


def options():
    return argparse.Namespace(live=False, max_worker_calls=12, codex_effort='medium',
                              codex_model=None, claude_model='fake', claude_effort='medium',
                              max_turns=10, minutes=1, quality_cmd=None)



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
        self.assertIsNone(harness.claude_result('{"type": "assistant"}'))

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
        for bad in ('single', 'baseline@x', 'review-only'):
            with self.assertRaises(argparse.ArgumentTypeError):
                harness.parse_arm(bad)
        self.assertEqual(harness.TRIAL_DIR.match('task-a-workflow@.-2').groups(), ('task-a', 'workflow@.', '2'))
        self.assertEqual(harness.TRIAL_DIR.match('task-a-baseline-1').groups(), ('task-a', 'baseline', '1'))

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
        checks = load_toml(home / 'agent-workflow' / 'bin' / 'checks.toml')
        self.assertEqual(checks[case['id']], case['checks'])

    def test_arm_prompts(self):
        for name in ('baseline.md', 'workflow.md'):
            text = harness.system_prompt(name, options(), TICKET='EVAL-1')
            self.assertNotIn('__', text)
            self.assertIn('Limits:', text)
        self.assertIn('EVAL-1', harness.system_prompt('workflow.md', options(), TICKET='EVAL-1'))

    def test_push_without_receipt_is_blocked(self):
        case = harness.load_cases(['task-invoice-po'])[0]
        shutil.copytree(case['dir'] / 'fake', self.root / 'case')
        (self.root / 'case' / 'config.json').write_text('{"mode":"push_without_receipt"}')
        row = harness.task_trial(case, 'workflow@.', self.root, options())
        self.assertNotEqual(row['status'], 'ok')  # the gate hook refused the push
        self.assertFalse(row['pushed'])
        self.assertEqual(row['facts']['review_rounds'], 0)

    def test_end_to_end(self):
        result = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'run', '--arm', 'baseline', '--arm', 'workflow@.',
                                 '--repeats', '1', '--output', str(self.root)], check=False, capture_output=True, text=True)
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
        judged = subprocess.run([sys.executable, '-B', str(EVAL / 'run.py'), 'judge', '--arms', 'baseline', 'workflow@.',
                                 str(output.parent)], check=False, capture_output=True, text=True)
        self.assertEqual(judged.returncode, 0, judged.stderr)
        verdicts = [json.loads(line) for line in
                    (output.parent / 'judge-baseline-vs-workflow@.' / 'judge.jsonl').read_text().splitlines()]
        self.assertTrue(verdicts and all(v['prefer'] == 'tie' for v in verdicts), verdicts)

    def test_unblind(self):
        v = {'A': [{'severity': 'blocking'}], 'B': [], 'prefer': 'A', 'why': 'x'}
        self.assertEqual(harness.unblind(v, 'fwd')['prefer'], 'baseline')
        self.assertEqual(harness.unblind(v, 'rev')['prefer'], 'workflow')
        self.assertEqual(harness.unblind(v, 'rev')['workflow'], v['A'])
        self.assertEqual(harness.unblind(dict(v, prefer='?'), 'fwd')['prefer'], 'tie')
        self.assertEqual(harness.parse_verdict('noise {"A": [], "B": [], "prefer": "B"} end')['prefer'], 'B')
        self.assertIsNone(harness.parse_verdict('{"A": "x"}'))
        self.assertIsNone(harness.parse_verdict('no json'))
