# Contributing

This repo is a published playbook that I use for my own ticket work. Issues and small pull requests are welcome. Open an issue first for a large change to the workflow, so we can agree on it before you write it.

## Prerequisites

- Python 3.11 or newer. The scripts use only the standard library.
- ruff 0.17.6 for lint: `pip install ruff==0.17.6`. The version must match `required-version` in `ruff.toml`.
- Node 20 or newer, only for the installer in `cli/`. It has no dependencies, so there is no `npm install`.

There is no install or build step. Clone the repo and run the commands below from its root.

## Checks to run before a pull request

```sh
ruff check .
python3 -I bin/test_tools.py
python3 -I bin/test_fieldrefs.py
python3 -I bin/review-gate.py test
python3 -I bin/test_pipeline.py
python3 -I bin/probe.py test
python3 -I adapters/orca/due.py test
python3 -B -m unittest discover -s eval/tests
python3 -B eval/run.py preflight
npm test
```

The `bin/` and adapter checks print `ok`. [TESTING.md](TESTING.md) says what each check covers, how the tests stay off your real setup, and how to add one. CI runs the Python checks on Python 3.11 and the newest stable Python, and `npm test` on Node 20 and 24.

Do not run the live eval commands (`--live`). They need signed-in agents and spend subscription usage.

## Rules

- Standard library only. Do not add third-party dependencies.
- Do not fix the code under `eval/cases/`. Those bugs are planted on purpose.
- Keep client names, ticket folders and other private data out of the repo. Put personal config in gitignored `bin/*.local.toml` files.
- Enable the pre-commit leak guard with `git config core.hooksPath .githooks` and list private patterns in a local `.leak-patterns` file.

[AGENTS.md](AGENTS.md) has the full conventions. It applies to people as well as agents.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/) with an optional scope, for example `feat(eval): ...`, `fix: ...` or `docs: ...`. The body says why. The pull request title follows the same format, because it becomes the squash commit.

## Releases

[release-please](https://github.com/googleapis/release-please) reads the commits on `main` and keeps a release pull request open. When the maintainer merges it, `.github/workflows/release.yml` stages the new version on npm. The version goes live when the maintainer approves it on npm with two-factor authentication. Do not change the version in `package.json` by hand.

## Review

The maintainer reviews each pull request. CI must pass before a merge. Expect a reply within a week.

## Security

Report vulnerabilities privately. See [SECURITY.md](SECURITY.md).
