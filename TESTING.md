# Testing ratified

Every test runs offline. No agent is called, nothing is installed into your real home folder, and no network is needed except for `npm pack` reading the local package. The Python tests use only the standard library, and the installer tests use only Node's built-in `node:test`.

## Prerequisites

| Tool | Why |
|---|---|
| Python 3.11 or newer | The scripts read TOML with `tomllib`. CI runs 3.11 and the newest stable release. |
| Node 20 or newer | `npm test`. CI runs Node 20 and 24. There is no `npm install`. |
| git | Every test builds throwaway repos with real commits. |
| rsync | `review-gate.py test` runs the archive step, which copies ticket folders with `rsync`. Without it that check fails with `FileNotFoundError: 'rsync'`. |
| ruff 0.17.6 | Lint. `pip install ruff==0.17.6`. The version must match `required-version` in `ruff.toml`. |

## Run the tests

Run every command from the repository root. This is the same list as [CONTRIBUTING.md](CONTRIBUTING.md#checks-to-run-before-a-pull-request) and the `check` and `cli` jobs in `.github/workflows/ci.yml`.

| Command | Passes when it prints | Covers |
|---|---|---|
| `ruff check .` | `All checks passed!` | Lint for all Python outside `eval/cases/`, with the fixed rule list in `ruff.toml`. |
| `python3 -I bin/test_tools.py` | `ok` | `checks.py`, `round.py`, `outcomes.py`, `corpus-diff.py`, `raises.py`, `ticket.py`, `usage.py` and the brief and pytest checks of the `review-gate.py` hook. |
| `python3 -I bin/test_fieldrefs.py` | `ok` | `fieldrefs.py`: whole-word field matches and caller hops by `--depth`. |
| `python3 -I bin/review-gate.py test` | `ok` | The gate hook itself: which commands are gated, receipts, the rebase, stacked-branch and trivial-delta passes, release picks, overrides, the archive and the review tour file. Rendering `review.html` and `pr.md` with `guide` has no test. |
| `python3 -I bin/test_pipeline.py` | `ok` | `pipeline.py`: one ticket walked through every phase (ticket text, plan, map, plan review, build, review rounds, triage, repair, slices) on a throwaway repo, and `roles.toml` staying readable by the Workflow Guard. |
| `python3 -I bin/probe.py test` | `probe.py: ok` | `probe.py`: case selection from outcomes rows and finding matches. |
| `python3 -I adapters/orca/due.py test` | `ok` | The Orca automation prechecks in `adapters/orca/due.py`. |
| `python3 -B -m unittest discover -s eval/tests` | `OK` | The eval harness with fake agents (`eval/tests/test_eval.py`) and its statistics (`eval/tests/test_stats.py`). It takes a few minutes. |
| `python3 -B eval/run.py preflight` | exit code 0 | The eval cases load and the offline setup works. |
| `npm test` | `fail 0` | `cli/test.mjs`: packs the real npm tarball, runs `init`, `update`, `doctor` and `demo` from it against temporary home folders, and checks what the tarball holds. |

`python3 -I` keeps your environment and the current folder off the import path, as the hooks run in real use. The eval commands use `-B` so they leave no `__pycache__` folders behind.

To run one eval test, name it: `python3 -B -m unittest eval.tests.test_eval.EvalTests.test_gate_scenarios`. The `bin/` checks are single scripts and run whole.

## What the tests do not cover

- **Live agents.** The eval tests always resolve the Claude and Codex commands to `eval/fake_agent.py`, and `test_no_real_agents` fails if they don't. The fake agents drive the real installed `pipeline.py`, `checks.py`, `round.py`, `ticket.py` and the push gate, so the scripts are tested for real, but the scores say nothing about agent ability. Live runs (`preflight --live`, `run --live`, `judge --live`) spend subscription usage and are run by hand. See [eval/README.md](eval/README.md).
- **Hosts.** Nothing starts Claude Code, Codex, T3 Code, Orca or Antigravity. The hook is tested by calling its functions and by piping JSON to it.
- **The architecture docs.** `architecture/` is checked by the `archdocs` skill in the Pages workflow (`.github/workflows/pages.yml`), not by CI. To run it locally, see [architecture/README.md](architecture/README.md).
- **The static pages.** `deck/` and `stack/` have no tests.

## How the tests stay off your real setup

| What | How |
|---|---|
| Repos | Each test makes its own repo in a temporary folder, commits with `-c user.name=t -c user.email=t@t`, and fakes `origin` refs with `git update-ref`. |
| Ticket folders | The scripts read `/tmp/<ticket>`. The tests use ids that hold the process id (`TEST-TOOLS-<pid>`, `TST-<pid>`) and delete the folder at the end. A failed run can leave one behind. |
| Receipts, `~/.ratified` and the archive | `review-gate.py test` points `ROOT`, `RECEIPTS` and `SCRATCH` at temporary folders while it runs, so it never writes a real receipt or `gate-overrides.log` line. |
| Home folder | `npm test` sets `HOME` to a new temporary folder for every case and clears `CLAUDE_CONFIG_DIR` and `CODEX_HOME`. Never run `cli/index.mjs init` or `update` against your real home to test it. |
| Checks cache | `checks.py` caches base runs in `/tmp/agent-checks-cache`, keyed by repo and commit. The test repos are new commits, so they never match a real entry. |
| Eval trials | Each trial gets a temporary HOME and a `.eval-trial` marker in its ticket folder, so a real gate hook's archive skips it. |

## Add a test

1. Find the check that already covers the script you changed, in the table above. Add your case there rather than starting a new file.
2. Build the input in the test: a temporary repo, a ledger or an outcomes row written inline. Do not read anything from `~/.ratified`, `/tmp` folders the test did not make, or `eval/cases/` fixtures unless the test is about the eval.
3. Write the check in the file's own style:
   - `bin/test_tools.py`, `bin/test_fieldrefs.py`, `bin/test_pipeline.py`: plain `assert` statements inside `main()`, with the value as the message (`assert got == want, got`). Put a one-line comment above each group that says what it proves. Call a script as a user would through the `tool()` helper, or import it with `sys.path.insert(0, str(BIN))` to test one function.
   - `bin/review-gate.py`, `bin/probe.py`, `adapters/orca/due.py`: these keep their checks inside the script, under the `test` argument (`selftest()` in `review-gate.py`). Add to that function. Swap any global path, such as `RECEIPTS`, to a temporary folder and put it back afterwards.
   - `eval/tests/`: a `test_*` method on a `unittest.TestCase`. Use `self.root`, the per-test temporary folder.
   - `cli/test.mjs`: a `test('<what it proves>', ...)` case with `node:assert/strict`. Get a temporary home with `home()` and run the packed CLI through it.
4. Run the check and see it fail without your code change, then pass with it.
5. Run the whole list under [Run the tests](#run-the-tests) before you open a pull request.
6. A new script with its own self-check needs three more lines: the command in the `check` job of `.github/workflows/ci.yml`, in the checks list in `CONTRIBUTING.md`, and in the Commands table in `AGENTS.md`. Add it to the table on this page too.

Test files are not shipped. `package.json` leaves out `bin/test_*.py`, and the `cli/test.mjs` case "the tarball holds no private, ignored or test files" fails if one gets in.
